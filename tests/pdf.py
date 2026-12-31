"""PDF command and crawl --pdf: offline adapter checks, and real pages in VMs with --vm."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

scope = {'__name__': 'test'}
for module in ('snapshot', 'assets', 'markdown', 'page', 'web', 'crawl', 'pdf', 'adapter'):
    exec(Path('pkg/cli/' + module + '.py').read_text(), scope)
read_pdf = scope['read_pdf']
SCAN = Path('tests/data/scan.pdf')


def text_pdf(words):
    # One page, one built-in font, with a correct cross-reference table.
    stream = b'BT /F1 24 Tf 72 700 Td (' + words + b') Tj ET'
    bodies = [b'<</Type/Catalog/Pages 2 0 R>>', b'<</Type/Pages/Kids[3 0 R]/Count 1>>',
              b'<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R'
              b'/Resources<</Font<</F1 5 0 R>>>>>>',
              b'<</Length %d>>stream\n%s\nendstream' % (len(stream), stream),
              b'<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>']
    out, offsets = b'%PDF-1.4\n', []
    for i, body in enumerate(bodies, 1):
        offsets.append(len(out))
        out += b'%d 0 obj%s\nendobj\n' % (i, body)
    table = b''.join(b'%010d 00000 n \n' % n for n in offsets)
    return (out + b'xref\n0 6\n0000000000 65535 f \n' + table +
            b'trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n' % len(out))


class PdfTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.reply = (0, 'execution', b'# Hi\n', b'')

        def invoke(args, data=None):
            self.calls.append((args, data))
            return (0, 'control', b'', b'') if args == ['__pdf', 'check'] else self.reply

        p = patch.dict(scope, invoke=invoke)
        p.start()
        self.addCleanup(p.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.file = self.dir / 'a.pdf'
        self.file.write_bytes(text_pdf(b'Hi'))

    def test_file(self):
        result = {}
        self.assertEqual(read_pdf([str(self.file)], result), (0, 'execution', b'# Hi\n', b''))
        self.assertEqual(result, {'input': 'file', 'bytes': 5, 'mediaType': 'text/markdown'})
        args, data = self.calls[-1]
        self.assertEqual(args, ['__pdf', '120', 'blood-pdf', '--ocr', '/tools/pdf', '-'])
        self.assertEqual(data, self.file.read_bytes())

    def test_options(self):
        out = self.dir / 'a.txt'
        result = {}
        read_pdf([str(self.file), '--pages', '1-3,7', '--text', '--no-ocr', '--timeout', '600', '-o', str(out)], result)
        self.assertEqual(self.calls[-1][0], ['__pdf', '600', 'blood-pdf', '--text', '--pages', '1-3,7', '-'])
        self.assertEqual((out.read_bytes(), result['path'], result['mediaType']), (b'# Hi\n', str(out), 'text/plain'))

    def test_rejected_before_the_vm(self):
        other = self.dir / 'page.html'
        other.write_bytes(b'<h1>no</h1>')
        big = self.dir / 'big.pdf'
        with big.open('wb') as file:
            file.write(b'%PDF-1.4')
            file.truncate(scope['PDF_LIMIT'] + 1)
        fifo = self.dir / 'fifo'
        os.mkfifo(fifo)
        path = str(self.file)
        for args in ([], [''], [path, 'extra'], [path, '--pages', '--ocr'], [path, '--pages', '1;id'],
                     [path, '--pages', ''], [path, '--timeout', '0'], [path, '--timeout', '601'],
                     [path, '-o', path], [path, '--allow-all-hosts'], ['http://example.com/a.pdf'],
                     ['file:///etc/passwd'], [str(other)], [str(big)], [str(fifo)]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                read_pdf(args, {})
        with self.assertRaises(OSError):
            read_pdf([str(self.dir / 'missing.pdf')], {})
        self.assertTrue(all(args == ['__pdf', 'check'] for args, _ in self.calls))

    def test_missing_pack_stops_the_download(self):
        missing = (125, 'setup', b'', b"missing runtime pack 'pdf'\n")
        with patch.dict(scope, invoke=lambda args, data=None: missing), patch.dict(scope, _fetch=self.fail):
            self.assertEqual(read_pdf(['https://example.com/a.pdf'], {}), missing)

    def test_url(self):
        seen = []

        def fetch(url, limit, allowed, kind):
            seen.append((url, limit, kind, 'cdn.example.com' in allowed, 'evil.com' in allowed))
            return self.file.read_bytes(), None

        with patch.dict(scope, _fetch=fetch):
            result = {}
            read_pdf(['https://example.com/a.pdf', '--allow-host', '*.example.com'], result)
        self.assertEqual(seen, [('https://example.com/a.pdf', 32 << 20, 'pdf', True, False)])
        self.assertEqual(result['input'], 'https')

        def blocked(*args):
            raise scope['_SnapshotBlocked']('snapshot host is not public')

        with patch.dict(scope, _fetch=blocked):
            self.assertEqual(read_pdf(['https://example.com/a.pdf'], {})[:2], (125, 'fetch'))

    def test_response_rules(self):
        from email.message import Message

        class Response(io.BytesIO):
            status = 200

            def __init__(self, data, kind):
                super().__init__(data)
                self.headers = Message()
                self.headers['Content-Type'] = kind

            def getheader(self, name, default=None):
                return self.headers.get(name, default)

        body = scope['_snapshot_body']
        for kind in ('application/pdf', 'application/octet-stream'):
            self.assertEqual(body(Response(b'%PDF-', kind), 9, 'pdf'), b'%PDF-')
        with self.assertRaisesRegex(ValueError, 'expected a PDF document'):
            body(Response(b'<h1>', 'text/html'), 9, 'pdf')
        with self.assertRaisesRegex(ValueError, 'PDF exceeds 1 MiB'):
            body(Response(bytes(scope['MIB'] + 1), 'application/pdf'), scope['MIB'], 'pdf')

    def test_failures_and_output_limit(self):
        self.reply = (124, 'timeout', b'half a page', b'sandbox: deadline exceeded\n')
        self.assertEqual(read_pdf([str(self.file)], {}), (124, 'timeout', b'', b'sandbox: deadline exceeded\n'))
        self.reply = (0, 'execution', bytes(scope['PDF_OUTPUT'] + 1), b'')
        self.assertEqual(read_pdf([str(self.file)], {})[:2], (125, 'truncated'))


SITE = 'https://example.com'


class CrawlPdfTest(unittest.TestCase):
    """PDFs keep their place in the output and never hold up the pages behind them."""

    def setUp(self):
        self.pages = {'/': ['/a', '/doc.pdf', '/b', '/get?id=1', '/c'], '/a': [], '/b': [], '/c': []}
        self.files = {'/doc.pdf': b'%PDF-1.4 doc', '/get?id=1': b'%PDF-1.4 get'}
        self.fetched, self.visited, self.commands, self.vms = [], [], [], 0
        self.read = lambda data: (0, b'execution', data[9:] + b'\n', b'pages 3, characters 9\n')
        self.crash = lambda path: False
        self.fetch_hook = lambda path: None
        test = self

        def fetch(url, limit, allowed, kind, *, deadline=None, context=None, check_page=None):
            parts = scope['_snapshot_url'](url)
            if kind == 'robots':
                return b'User-agent: *\nDisallow: /private', parts
            check_page(parts, deadline, context)
            path = url[len(SITE):]
            test.fetched.append(path)
            test.fetch_hook(path)
            if path not in test.files:
                raise scope['_SnapshotError']('expected a PDF document')
            return test.files[path], parts

        @contextmanager
        def runner(args, **streams):
            class Proc:
                def kill(self):
                    pass

                def communicate(self, data):
                    self.returncode, stage, out, err = test.read(data)
                    phase.write(stage)
                    phase.seek(0)
                    return out, err

            phase = io.BytesIO()
            test.commands.append(args)
            yield Proc(), phase

        class Browser:
            def __init__(self):
                self.proc = self
                self.killed = False

            def kill(self):
                self.killed = True

            def has_capacity(self):
                return True

            def visit(self, opt, url, limit, page, check_page=None, links=False):
                parts = scope['_snapshot_url'](url)
                check_page(parts, None, None)
                path = url[len(SITE):]
                test.visited.append(path)
                if test.crash(path):
                    raise ValueError
                if path in test.files:
                    raise scope['_SnapshotPdf']('expected an HTML document')
                found = scope['page_links'](url, [SITE + p for p in test.pages[path]], opt.pdf)
                page.update(url=url, assets={}, links=found if links else [])
                return path.encode(), None

        def run_browser(opt, allowed, operation, crawl=None):
            test.vms += 1
            browser = Browser()
            operation(browser)
            return (125, 'artifact', b'', b'failed\n', b'') if browser.killed else (0, 'execution', b'', b'', b'')

        p = patch.dict(scope, _fetch=fetch, runner=runner, run_browser=run_browser,
                       invoke=lambda args, data=None: (0, 'control', b'', b''))
        p.start()
        self.addCleanup(p.stop)

    def crawl(self, *args):
        stream, result = io.BytesIO(), {}
        status = scope['browser']([SITE + '/', '--limit', '20', '--delay-ms', '0', *args], result, 'crawl', stream)
        return status, result, [json.loads(line) for line in stream.getvalue().splitlines()]

    def test_pages_pass_a_slow_pdf_and_order_is_kept(self):
        def fetch(path):
            if path == '/doc.pdf':
                end = time.monotonic() + 5
                while '/c' not in self.visited and time.monotonic() < end:
                    time.sleep(0.01)
                self.assertIn('/c', self.visited, 'pages waited for the PDF')

        self.fetch_hook = fetch
        status, result, rows = self.crawl('--pdf')
        self.assertEqual(status, (0, 'execution', b'', b''))
        self.assertEqual([r['url'][len(SITE):] for r in rows], ['/', '/a', '/doc.pdf', '/b', '/get?id=1', '/c'])
        self.assertEqual(rows[2], dict(url=SITE + '/doc.pdf', depth=1, kind='pdf', markdown='doc\n', pages=3))
        self.assertEqual((rows[4]['kind'], rows[4]['markdown']), ('pdf', 'get\n'))
        self.assertEqual((result['count'], result['failed'], result['pdfs']), (6, 0, 2))
        self.assertNotIn('/doc.pdf', self.visited)
        self.assertEqual(self.commands[0][:1] + self.commands[0][2:],
                         ['__pdf', 'blood-pdf', '--ocr', '/tools/pdf', '--first', '50', '--stats', '-'])

    def test_off_by_default(self):
        status, result, rows = self.crawl()
        self.assertEqual([r['url'][len(SITE):] for r in rows], ['/', '/a', '/b', '/get?id=1', '/c'])
        self.assertEqual(rows[3]['error'], 'expected an HTML document')
        self.assertNotIn('pdfs', result)
        self.assertEqual((self.fetched, self.commands), ([], []))

    def test_bad_pdfs_become_error_rows(self):
        names = ['/page.pdf', '/not.pdf', '/locked.pdf', '/slow.pdf', '/huge.pdf', '/private/x.pdf', '/ok.pdf']
        self.pages['/'] = names
        self.files = {p: b'%PDF-1.4 ' + p.encode() for p in names if p != '/page.pdf'}
        self.files['/not.pdf'] = b'hello'
        replies = {b'locked': (1, b'execution', b'', b'bpdf: -: the file is password-protected\n'),
                   b'slow': (124, b'timeout', b'', b''), b'huge': (125, b'truncated', b'', b'')}
        self.read = lambda data: next((v for k, v in replies.items() if k in data), (0, b'execution', b'fine', b''))
        status, result, rows = self.crawl('--pdf', '--timeout', '60')
        self.assertEqual(status[0], 0)
        self.assertEqual([r.get('error') for r in rows[1:]],
                         ['expected a PDF document', 'not a PDF', 'could not read the PDF: the file is password-protected',
                          'PDF not read within 57 seconds', 'PDF text exceeds the output limit',
                          'page excluded by robots.txt', None])
        self.assertEqual((rows[-1]['markdown'], result['failed'], self.vms), ('fine', 6, 1))

    def test_long_text_and_page_limit_are_marked(self):
        self.pages['/'] = ['/doc.pdf']
        line = '"quoted" \u00e9\n'.encode()
        self.read = lambda data: (0, b'execution', line * 200000, b'pages 90, characters 9\n')
        status, _, rows = self.crawl('--pdf', '--pdf-pages', '40')
        row = rows[1]
        self.assertEqual((status[0], row['pages'], row['truncated']), (0, 90, True))
        self.assertTrue(row['markdown'].endswith('\n') and set(row['markdown'].splitlines()) == {'"quoted" \u00e9'})
        size = len(json.dumps(row, ensure_ascii=False).encode())
        self.assertTrue(0.9 * scope['MIB'] < size < scope['MIB'], size)
        self.assertIn('40', self.commands[0])

    def test_crashed_browser_does_not_read_a_pdf_twice(self):
        self.crash = lambda path: path == '/b' and self.visited.count('/b') == 1
        status, result, rows = self.crawl('--pdf')
        self.assertEqual(status[0], 0)
        self.assertEqual([r['url'][len(SITE):] for r in rows], ['/', '/a', '/doc.pdf', '/b', '/get?id=1', '/c'])
        self.assertFalse([r for r in rows if 'error' in r])
        self.assertEqual((self.fetched.count('/doc.pdf'), result['vmFailures']), (1, 1))

    def test_resume_keeps_finished_pdfs(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / 'state'
            state.mkdir(mode=0o700)
            args = ['--pdf', '--resume', str(state), '-o']
            self.assertEqual(self.crawl(*args, temp + '/one.jsonl')[0][0], 0)
            # As if the first run had stopped after the PDF.
            for path in sorted(state.glob('0*.json'))[3:]:
                path.unlink()
            self.fetched.clear()
            self.visited.clear()
            self.assertEqual(self.crawl(*args, temp + '/two.jsonl')[0][0], 0)
            self.assertEqual(Path(temp, 'one.jsonl').read_bytes(), Path(temp, 'two.jsonl').read_bytes())
            self.assertEqual((self.fetched, sorted(self.visited)), (['/get?id=1'], ['/b', '/c', '/get?id=1']))
            with self.assertRaisesRegex(ValueError, 'incompatible'):
                self.crawl('--resume', str(state), '-o', temp + '/three.jsonl')

    def test_time_left_for_the_pages(self):
        # The crawl still succeeds when a PDF needs more time than it has.
        def fetch(path):
            time.sleep(1.2)
            raise ValueError('snapshot request timed out')

        self.fetch_hook = fetch
        self.pages['/'] = ['/doc.pdf', '/a']
        status, result, rows = self.crawl('--pdf', '--timeout', '4')
        self.assertEqual((status[0], result['failed']), (0, 1))
        self.assertEqual(rows[1]['error'], 'no time left in the crawl to read this PDF')
        self.assertEqual(rows[2]['markdown'], '/a')

    def test_failure_stops_the_reader(self):
        # Stop the whole crawl while a PDF is still being read.
        started, killed = threading.Event(), threading.Event()

        def read(data):
            started.set()
            killed.wait(5)
            return -9, b'', b'', b''

        self.read = read
        crawl = scope['Crawl'](self.options(), 1 << 20, None, io.BytesIO())
        crawl.scope.host = 'example.com'
        crawl.record(SITE + '/doc.pdf', crawl.pdfs.submit(SITE + '/doc.pdf', 1), [])
        self.assertTrue(started.wait(5))
        crawl.pdfs.proc.kill = killed.set
        begin = time.monotonic()
        crawl.pdfs.stop()
        self.assertTrue(killed.is_set() and time.monotonic() - begin < 2)

    @staticmethod
    def options():
        from types import SimpleNamespace
        return SimpleNamespace(source=SITE + '/', max_depth=1, limit=9, concurrency=2, delay_ms=0, resume=None,
                               timeout=60, max_download_mib=1, output='-', pdf=True, pdf_pages=50)

    def test_links_and_options(self):
        links = [SITE + '/a.pdf', SITE + '/B.PDF?x=1', SITE + '/c.zip', 'https://cdn.example.com/d.pdf']
        self.assertEqual(scope['page_links'](SITE + '/', links), [])
        self.assertEqual(scope['page_links'](SITE + '/', links, True), links[:2])
        for args in (['--pdf-pages', '5'], ['--pdf', '--pdf-pages', '0'], ['--pdf', '--pdf-pages', '1001']):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, 'pdf-pages'):
                self.crawl(*args)
        with self.assertRaises(ValueError):
            scope['browser']([SITE, '--pdf'], {}, 'map')


def vm():
    cli = Path('.build/blood-sandbox')

    def run(*args, data=None, status=0):
        done = subprocess.run([cli, *args], input=data, capture_output=True, timeout=200)
        assert done.returncode == status, (args, done.returncode, done.stderr)
        return done

    assert run('pdf', '-', data=text_pdf(b'Read inside the VM')).stdout == b'Read inside the VM\n\n'
    start = time.monotonic()
    page = run('pdf', str(SCAN)).stdout.decode()
    seconds = time.monotonic() - start
    for words in ('SUPREME COURT OF THE UNITED STATES', 'LOPER BRIGHT ENTERPRISES', 'Administrative Procedure Act'):
        assert words in page, words
    skipped = run('pdf', str(SCAN), '--no-ocr')
    assert not skipped.stdout.strip() and b'they need OCR' in skipped.stderr
    answer = json.loads(run('--json', 'pdf', '-', data=text_pdf(b'One')).stdout)
    assert answer['ok'] and answer['stdout'] == 'One\n\n' and answer['guestNetwork'] == 'none'
    run('pdf', '-', data=b'%PDF-1.4 damaged', status=1)
    run('pdf', str(SCAN), '--timeout', '1', status=124)
    # Other programs keep the ordinary CPU limit.
    limit = run('__pdf', '30', 'sh', '-c', 'ulimit -t').stdout
    assert limit == b'8\n', limit
    print(f'pdf: text, scan ({seconds:.1f} s), limits and errors in fresh VMs')


def crawl_vm():
    # Real VMs for pages and PDFs. Only the HTTPS transport is a fixture.
    if subprocess.run(['.build/blood-sandbox', 'doctor', '--languages', 'none', '--browser'],
                      capture_output=True).returncode:
        return print('crawl --pdf: skipped, needs the browser pack (make build PACKS=browser,pdf)')
    names = ['one', 'scan.pdf', 'broken.pdf', 'two', 'download?id=7', 'three']
    files = {'': ''.join(f'<a href="/{n}">{n}</a> ' for n in names).encode(),
             'scan.pdf': SCAN.read_bytes(), 'broken.pdf': b'%PDF-1.4 damaged',
             'download?id=7': text_pdf(b'No extension')}
    files.update({n: f'<h1>Page {n}</h1>'.encode() for n in ('one', 'two', 'three')})

    def fetch(url, limit, allowed, kind, *, deadline=None, context=None, check_page=None, **_):
        parts = scope['_snapshot_url'](url)
        if kind == 'robots':
            return b'', parts
        check_page(parts, deadline, context)
        data = files[url.split('/', 3)[3]]
        if kind == 'html' and data.startswith(b'%PDF-'):
            raise scope['_SnapshotPdf']('expected an HTML document')
        return data, parts

    stream, result = io.BytesIO(), {}
    with patch.dict(scope, _fetch=fetch), patch.object(sys, 'argv', ['pdf.py', '.build/blood-sandbox']):
        status = scope['dispatch'](['crawl', SITE + '/', '--limit', '9', '--pdf', '--pdf-pages', '1'], result, stream)
    rows = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert status[0] == 0 and [r['url'] for r in rows] == [SITE + '/' + n for n in ['', *names]], (status, rows)
    page, scan, broken, _, download, _ = rows[1:]
    assert page['markdown'].strip() == '# Page one' and 'kind' not in page
    assert 'SUPREME COURT OF THE UNITED STATES' in scan['markdown'] and scan['kind'] == 'pdf', scan
    assert 'could not read the PDF' in broken['error'], broken
    assert download['markdown'] == 'No extension\n\n' and download['pages'] == 1, download
    assert (result['failed'], result['pdfs']) == (1, 3), result
    print('crawl --pdf: pages, a scan, a broken file and an address without .pdf in fresh VMs')


if __name__ == '__main__':
    if sys.argv[1:] == ['--vm']:
        vm()
        crawl_vm()
    else:
        unittest.main()
