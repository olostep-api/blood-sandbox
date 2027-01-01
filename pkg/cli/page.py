"""Blood Browser's DevTools pipe, carried exclusively over the disposable VM stream."""
import base64
import json
import queue
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor


# The native stream has a 15 s deadline. Keep an independent backstop for
# transport stalls inside a system call, with time for ordinary VM teardown.
RENDER_WATCHDOG = 20


# A 1x1 transparent PNG. Text output keeps image links but not their pixels.
# An answer, unlike a failure, does not trigger the page's onerror fallback.
BLANK_IMAGE = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4'
    '2mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==')


# Without image downloads the load event can come before scripts finish building
# the page. Wait until the DOM stays unchanged for a moment, within a limit.
SETTLE_QUIET = 0.25
SETTLE_LIMIT = 2
PAGE_SETTLE = """new Promise(done => {
  let quiet;
  const end = () => { watch.disconnect(); done(true); };
  const watch = new MutationObserver(() => { clearTimeout(quiet); quiet = setTimeout(end, QUIET); });
  watch.observe(document, {subtree: true, childList: true, characterData: true, attributes: true});
  quiet = setTimeout(end, QUIET);
  setTimeout(end, LIMIT);
})"""


class BrowserLimit(Exception):
    pass


class Browser:
    """One DevTools pipe per VM. Fetch interception IDs are local to each tab."""

    def __init__(self, proc, pool, context, allowed, no_js):
        self.proc = proc
        self.pool = pool
        self.allowed = allowed
        self.context = context
        self.deadline = time.monotonic() + 12
        self.no_js = no_js
        self.cache = context.crawl.cache if context.crawl else AssetCache()
        if context.crawl:
            self.deadline = min(self.deadline, context.crawl.deadline)
        self.received = self.frames = 0
        self.serial = 0
        self.remaining = 50 * MIB
        self.writer = threading.Lock()
        self.targets = threading.Lock()
        self.root = queue.Queue()
        self.sessions = {None: self.root}
        self.closed = threading.Event()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def has_capacity(self):
        # Leave headroom to drain in-flight tabs. Hard limits are enforced
        # separately on both sides of the pipe, including for a single page.
        return self.remaining > 26 * MIB and self.received < 3 * MIB and self.frames < 3000

    def read(self):
        # Drain the bounded runner even on malformed frames or while a tab
        # writes a large response. The reader must never wait on a writer.
        try:
            pending = bytearray()
            while True:
                chunk = self.proc.stdout.read1(65536)
                if not chunk:
                    break
                self.received += len(chunk)
                frames = chunk.split(b'\0')
                for frame in frames[:-1]:
                    self.frames += 1
                    if self.frames > 4096:
                        raise ValueError
                    pending.extend(frame)
                    msg = json.loads(pending)
                    inbox = self.sessions.get(msg.get('sessionId'))
                    if inbox is not None:
                        inbox.put(msg)
                    pending = bytearray()
                pending.extend(frames[-1])
        except (ValueError, OSError, TypeError, AttributeError, RecursionError):
            pass
        finally:
            self.closed.set()
            for inbox in list(self.sessions.values()):
                inbox.put(None)
            while self.proc.stdout.read1(65536):
                pass

    def send(self, session, method, **params):
        with self.writer:
            if self.closed.is_set():
                raise ValueError
            self.serial += 1
            msg = dict(id=self.serial, method=method, params=params)
            if session:
                msg['sessionId'] = session
            data = json.dumps(msg, separators=(',', ':')).encode() + b'\0'
            if len(data) > self.remaining:
                raise BrowserLimit('browser input exceeds 50 MiB; lower --limit')
            self.remaining -= len(data)
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
            return self.serial

    def target(self, method, **params):
        # Only target management is serialized. Navigation, browser events,
        # document fetches and extraction are independent across tabs.
        with self.targets:
            serial = self.send(None, 'Target.' + method, **params)
            while True:
                msg = self.root.get()
                if msg is None or 'error' in msg:
                    raise ValueError
                if msg.get('id') == serial:
                    return msg['result']

    def visit(self, opt, url, limit, result, check_page=None, links=False):
        # Overlap host HTTPS with boot / tab preparation. No guest sockets.
        document = self.pool.submit(_fetch, url, limit, self.allowed, 'html', context=self.context,
                                    deadline=self.deadline, check_page=check_page)
        page = Page(self, pixels=opt.action == 'screenshot' or bool(opt.screenshot))
        try:
            page.prepare(opt)
            try:
                data, final = document.result()
                if not data or b'\0' in data:
                    raise ValueError('expected nonempty HTML without NUL')
            except ValueError as error:
                raise _SnapshotError(str(error)) from None
            policy = self.allowed if self.allowed is not None else {final.hostname}
            page.broker = AssetBroker(policy, self.context, self.deadline, no_js=self.no_js, cache=self.cache)
            result.update(assets=page.stats, url=final.geturl())
            return page.capture(data, result['url'], opt, result, links)
        finally:
            if page.broker:
                page.broker.close()
            if page.session:
                self.sessions.pop(page.session, None)
            if page.frame and self.context.crawl and not self.closed.is_set():
                self.target('closeTarget', targetId=page.frame)

    def close(self):
        try:
            self.proc.stdin.close()
        except BrokenPipeError:
            pass
        self.reader.join()
        return self.proc.wait()


class Page:
    def __init__(self, browser, pixels):
        self.browser = browser
        self.pixels = pixels
        self.broker = None
        self.stats = dict(loaded=0, blocked=0, skipped=0)
        self.inbox = queue.Queue()
        self.frame = self.session = None
        self.navigating = False
        self.redirects = {}
        self.loaded = False
        self.blanked = False
        self.pending = 0
        self.document = None

    def send(self, method, **params):
        return self.browser.send(self.session, method, **params)

    def deny(self, key):
        self.send('Fetch.failRequest', requestId=key, errorReason='BlockedByClient')

    def fulfill(self, key, body, mime):
        self.send('Fetch.fulfillRequest', requestId=key, responseCode=200,
                  responseHeaders=[dict(name='Content-Type', value=mime)],
                  body=base64.b64encode(body).decode('ascii'))

    def request(self, event):
        key = event['requestId']
        if not isinstance(key, str) or not 0 < len(key) <= 128:
            raise ValueError
        if not self.navigating:
            raise ValueError
        if self.document is not None:
            # Only the first navigation gets the already validated document.
            if event['resourceType'] != 'Document' or event['request']['method'] != 'GET':
                raise ValueError
            self.fulfill(key, self.document, 'text/html')
            self.document = None
            return
        if self.loaded:
            return self.deny(key)
        if not self.pixels and event['resourceType'] == 'Image':
            self.blanked = True
            return self.fulfill(key, BLANK_IMAGE, 'image/png')
        if not self.pixels and event['resourceType'] == 'Font':
            return self.deny(key)
        asset = self.broker.admit(event, self.stats)
        if not asset:
            return self.deny(key)
        if asset in self.redirects:
            self.fulfill(key, *self.redirects.pop(asset))
            self.stats['loaded'] += 1
            return
        self.pending += 1
        job = self.browser.pool.submit(self.broker.get, *asset)
        job.add_done_callback(lambda done: self.inbox.put((key, asset, done)))

    def respond(self, key, asset, job):
        self.pending -= 1
        if self.loaded:
            return
        try:
            body, final, mime = job.result()
        except _SnapshotBlocked:
            self.stats['blocked'] += 1
            return self.deny(key)
        except ValueError:
            self.stats['skipped'] += 1
            return self.deny(key)
        url, kind = asset
        target = final._replace(fragment='').geturl()
        if target != url:
            # Preserve the base for relative imports without a second download.
            self.redirects[target, kind] = body, mime
            self.send('Fetch.fulfillRequest', requestId=key, responseCode=302,
                      responseHeaders=[dict(name='Location', value=target)], body='')
        else:
            self.fulfill(key, body, mime)
            self.stats['loaded'] += 1

    def pump(self, wait_for=None):
        while True:
            msg = self.inbox.get()
            if msg is None:
                raise ValueError
            if isinstance(msg, tuple):
                self.respond(*msg)
                continue
            if 'error' in msg:
                raise ValueError
            if wait_for is not None and msg.get('id') == wait_for:
                return msg['result']
            if msg.get('method') == 'Fetch.requestPaused':
                self.request(msg['params'])
            elif msg.get('method') == 'Page.loadEventFired' and self.navigating and self.document is None:
                # Keep serving styles and scripts while a page settles.
                self.loaded = not self.blanked or self.browser.no_js
                if wait_for is None:
                    return

    def call(self, method, **params):
        return self.pump(self.send(method, **params))

    def prepare(self, opt):
        self.frame = self.browser.target('createTarget', url='about:blank')['targetId']
        session = self.browser.target('attachToTarget', targetId=self.frame, flatten=True)['sessionId']
        # Never displace another tab's reader, even on a malformed reply.
        if not isinstance(session, str) or not session:
            raise ValueError
        if self.browser.sessions.setdefault(session, self.inbox) is not self.inbox:
            raise ValueError
        self.session = session
        self.call('Page.enable')
        if opt.no_js:
            self.call('Emulation.setScriptExecutionDisabled', value=True)
        w, h = map(int, opt.viewport.split('x'))
        self.call('Emulation.setDeviceMetricsOverride', width=w, height=h, deviceScaleFactor=1, mobile=False)
        self.call('Fetch.enable', patterns=[{'urlPattern': '*'}])

    def evaluate(self, world, expression):
        result = self.call('Runtime.evaluate', expression=expression, returnByValue=True,
                           contextId=world['executionContextId'])
        return result['result']['value']

    def settle(self, world):
        end = min(time.monotonic() + SETTLE_LIMIT, self.browser.deadline)
        while (left := end - time.monotonic()) > 0:
            script = PAGE_SETTLE.replace('QUIET', str(int(SETTLE_QUIET * 1000))).replace('LIMIT', str(int(left * 1000)))
            self.call('Runtime.evaluate', expression=script, awaitPromise=True, returnByValue=True,
                      contextId=world['executionContextId'])
            if not self.pending:
                break
        self.loaded = True

    def capture(self, document, url, opt, result, links):
        self.navigating = True
        self.document = document
        self.send('Page.navigate', url=url)
        self.pump()
        text = png = b''
        if opt.action != 'screenshot':
            world = self.call('Page.createIsolatedWorld', frameId=self.frame, worldName='sandbox')
            if not self.loaded:
                self.settle(world)
            if opt.action == 'map' or links:
                result['links'] = page_links(url, self.evaluate(world, PAGE_LINKS))
            if opt.action != 'map':
                text = self.evaluate(world, PAGE_MARKDOWN).encode('utf-8')
        if self.pixels:
            png = base64.b64decode(self.call('Page.captureScreenshot', format='png')['data'], validate=True)
        return text, png


def run_browser(opt, allowed, operation, *, crawl=None):
    try:
        initial = _snapshot_url(opt.source)
        if allowed is not None and initial.hostname not in allowed:
            raise _SnapshotBlocked('snapshot host not on allowlist')
    except ValueError as error:
        return 125, 'fetch', b'', (str(error) + '\n').encode(), b''
    cmd = ['__render', 'sh', '-ec',
           'exec blood-browser serve --cdp --remote-debugging-pipe --no-first-page 3<&0 4>&1']
    from contextlib import closing
    workers = max(6, opt.concurrency) if crawl else 6
    with closing(SnapshotPool()) as context, ThreadPoolExecutor(max_workers=workers) as pool:
        context.crawl = crawl
        with runner(cmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as (proc, phase):
            expired = threading.Event()

            def abort():
                expired.set()
                proc.kill()

            timeout = RENDER_WATCHDOG
            if crawl:
                timeout = min(timeout, max(0, crawl.deadline - time.monotonic()))
            watchdog = threading.Timer(timeout, abort)
            browser = Browser(proc, pool, context, allowed, opt.no_js)
            watchdog.start()
            try:
                text, png = operation(browser)
            except _SnapshotError as error:
                return 125, 'fetch', b'', (str(error) + '\n').encode(), b''
            except BrowserLimit as error:
                return 125, 'truncated', b'', (str(error) + '\n').encode(), b''
            except (ValueError, OSError, LookupError, AttributeError, TypeError, RecursionError):
                text = png = None
            finally:
                try:
                    status = browser.close()
                finally:
                    watchdog.cancel()
                    watchdog.join()
            stage = phase.read(32)
            if stage == b'truncated':
                return 125, 'truncated', b'', b'browser protocol exceeds 8 MiB\n', b''
            if stage == b'timeout' or expired.is_set():
                return 124, 'timeout', b'', b'browser deadline exceeded\n', b''
            if stage != b'execution':
                return 125, 'setup', b'', b'browser VM failed\n', b''
            if status or text is None:
                return 125, 'artifact', b'', b'browser capture failed\n', b''
            return 0, 'execution', text, b'', png


def live_page(opt, limit, allowed, result):
    return run_browser(opt, allowed, lambda browser: browser.visit(opt, opt.source, limit, result))
