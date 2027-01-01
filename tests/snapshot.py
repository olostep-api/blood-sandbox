"""Exercise the embedded importer and real HTTP parser with no network access."""
import gzip
import io
import json
import os
from pathlib import Path
import runpy
import socket
import ssl
import threading
import unittest
from unittest.mock import call, patch

cli = Path(__file__).resolve().parents[1] / 'pkg/cli'
snapshot = runpy.run_path(str(cli / 'snapshot.py'))
assets = runpy.run_path(str(cli / 'assets.py'), init_globals=snapshot)
web = runpy.run_path(str(cli / 'web.py'), init_globals=snapshot)
crawler = runpy.run_path(str(cli / 'crawl.py'), init_globals=assets)
fetch_html = snapshot['fetch_html']
snapshot_hosts = snapshot['snapshot_hosts']
PUBLIC = '93.184.216.34'
HTML = b'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n'
OK = HTML + b'Content-Length: 4\r\n\r\ntest'


def answers(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in ips]


def redirect(location):
    return b'HTTP/1.1 302 Found\r\nSet-Cookie: secret=1\r\nLocation: ' + location + b'\r\n\r\n'


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        def mock(name, **kwargs):
            p = patch(name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        self.dns = mock('socket.getaddrinfo', return_value=answers(PUBLIC))
        self.raw = mock('socket.socket').return_value.__enter__.return_value
        self.wrap = mock('ssl.SSLContext.wrap_socket', autospec=True)
        self.tls = self.wrap.return_value.__enter__.return_value
        self.reply(OK)

    def reply(self, *responses):
        bodies = iter(responses)

        def send(_):
            self.tls.recv_into.side_effect = io.BytesIO(next(bodies)).readinto

        self.tls.sendall.side_effect = send

    def test_pinned_tls_and_minimal_request(self):
        with patch.dict(os.environ, HTTPS_PROXY='http://localhost', SSL_CERT_FILE='/missing'):
            self.assertEqual(fetch_html('Example.COM/path?q=1#hidden', 4), b'test')
        self.dns.assert_called_once_with('example.com.', 443, socket.AF_INET, socket.SOCK_STREAM)
        self.raw.connect.assert_called_once_with((PUBLIC, 443))
        ctx, raw = self.wrap.call_args.args
        self.assertIs(raw, self.raw)
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(self.wrap.call_args.kwargs, {'server_hostname': 'example.com'})
        self.tls.sendall.assert_called_once_with(
            b'GET /path?q=1 HTTP/1.1\r\nHost: example.com\r\nUser-Agent: BloodSandbox/1.0\r\n'
            b'Accept: text/html\r\nAccept-Encoding: gzip\r\nConnection: close\r\n\r\n')

    def test_crawl_rechecks_redirects_before_dns_even_with_all_hosts(self):
        allowed = snapshot_hosts(None, True)
        scope = web['CrawlScope'](allowed)
        scope.host = 'example.com'
        self.reply(b'HTTP/1.1 404 Not Found\r\n\r\n', redirect(b'https://other.org/page'))
        with self.assertRaisesRegex(ValueError, 'leaves crawl host'):
            snapshot['_fetch']('example.com/start', 1024, allowed, 'html', check_page=scope.check)
        self.assertEqual([c.args[0] for c in self.dns.call_args_list], ['example.com.', 'example.com.'])
        self.assertIn(b'GET /robots.txt ', self.tls.sendall.call_args_list[0].args[0])
        self.assertIn(b'User-Agent: BloodSandbox/', self.tls.sendall.call_args.args[0])

    def test_crawl_budget_counts_headers_and_spans_connections(self):
        from types import SimpleNamespace
        budget = crawler['CrawlBudget'](SimpleNamespace(timeout=60, max_download_mib=1))
        budget.remaining = 2 * len(OK) - 1
        self.reply(OK, OK)
        for i in range(2):
            context = snapshot['SnapshotPool'](keep=False)
            context.crawl = budget
            if not i:
                snapshot['_fetch']('example.com/start', 4, None, 'html', context=context)
                self.assertEqual(budget.remaining, len(OK) - 1)
            else:
                with self.assertRaisesRegex(ValueError, 'download limit'):
                    snapshot['_fetch']('example.com/next', 4, None, 'html', context=context)
        self.assertEqual(budget.failure()[:2], (125, 'truncated'))
        budget.deadline = 0
        self.assertEqual(budget.failure()[:2], (124, 'timeout'))

    def test_crawl_pacing_includes_redirects(self):
        scope = web['CrawlScope'](None, delay=0.25)
        scope.rules['example.com'] = []
        with patch('time.monotonic', return_value=10), patch('time.sleep') as wait:
            scope.check(snapshot['_snapshot_url']('example.com/start'), 12, None)
            scope.check(snapshot['_snapshot_url']('example.com/next'), 12, None)
            wait.assert_called_once_with(0.25)
            with self.assertRaisesRegex(ValueError, 'pacing'):
                scope.check(snapshot['_snapshot_url']('example.com/end'), 10.1, None)

    def test_keep_alive_is_scoped_to_checked_host_and_address(self):
        pool = snapshot['SnapshotPool']()
        self.addCleanup(pool.close)
        self.tls.pending.return_value = 0
        self.dns.side_effect = [answers(PUBLIC)] * 3 + [answers('8.8.8.8'), answers('127.0.0.1')]
        self.reply(OK, OK, OK, OK)
        with patch('select.select', return_value=([], [], [])):
            for url in ('example.com', 'example.com/a', 'other.org', 'other.org/b'):
                self.assertEqual(snapshot['_fetch'](url, 4, None, 'html', context=pool)[0], b'test')
            with self.assertRaisesRegex(ValueError, 'not public'):
                snapshot['_fetch']('other.org', 4, None, 'html', context=pool)
        self.assertEqual(self.dns.call_count, 5)
        self.assertEqual(self.tls.sendall.call_count, 4)
        self.assertEqual(self.wrap.call_count, 3)
        self.assertEqual(self.raw.connect.call_args.args[0], ('8.8.8.8', 443))

    def test_no_reuse_after_close_incomplete_or_stale_socket(self):
        pool = snapshot['SnapshotPool']()
        self.addCleanup(pool.close)
        self.tls.pending.return_value = 0
        self.reply(OK.replace(b'Content-Length', b'Connection: close\r\nContent-Length'), OK[:-1], OK, OK)
        with patch('select.select', return_value=([self.tls], [], [])):
            for i in range(4):
                if i == 1:
                    with self.assertRaisesRegex(ValueError, 'incomplete'):
                        snapshot['_fetch']('example.com', 4, None, 'html', context=pool)
                else:
                    snapshot['_fetch']('example.com', 4, None, 'html', context=pool)
        self.assertEqual(self.wrap.call_count, 4)

    def test_only_fresh_public_immutable_assets_are_cached(self):
        url = 'https://example.com/main.css'
        for extra in (b'', b'Cache-Control: private\r\n', b'Cache-Control: no-store\r\n',
                      b'Age: 3599\r\n', b'Set-Cookie: secret=1\r\n', b'Vary: *\r\n'):
            with self.subTest(extra=extra):
                broker = assets['AssetBroker']({'example.com'}, None, float('inf'))
                first = OK.replace(b'text/html', b'text/css').replace(
                    b'Content-Length', b'Cache-Control: public, immutable, max-age=3600\r\n' + extra + b'Content-Length')
                self.reply(first, first.replace(b'test', b'next'))
                self.assertEqual(broker.get(url, 'css')[0], b'test')
                self.assertEqual(broker.get(url, 'css')[0], b'next' if extra else b'test')

    def test_crawl_checks_robots_including_redirects(self):
        scope = web['CrawlScope'](None)
        robots = HTML.replace(b'text/html', b'text/plain') + b'\r\nUser-agent: *\nDisallow: /docs/*/blocked$\n'
        self.reply(robots, redirect(b'/docs/a/blocked'))
        with self.assertRaisesRegex(ValueError, 'excluded'):
            snapshot['_fetch']('example.com/start', 1024, None, 'html', check_page=scope.check)
        self.assertEqual(self.dns.call_count, 2)
        self.reply(b'HTTP/1.1 503 Unavailable\r\n\r\n')
        with self.assertRaisesRegex(ValueError, 'verify robots'):
            snapshot['_fetch']('other.org', 1024, None, 'html', check_page=scope.check)
        self.assertEqual(self.dns.call_count, 3)

    def test_links_are_scoped_on_the_host(self):
        links = web['page_links']('https://example.com/', [
            'https://example.com/#here', 'https://example.com/a#section',
            'https://EXAMPLE.COM:443/a', 'https://example.com.evil.org', 'https://example.com@other.org',
            'javascript:alert(1)', None, 'https://example.com/b?q=1', 'https://example.com/slides.pdf'])
        self.assertEqual(links, ['https://example.com/a', 'https://example.com/b?q=1'])

    def test_reject_before_dns(self):
        for url in ('http://example.com', 'file:///etc/passwd', 'https:///example.com',
                    'a:b@example.com', 'https://@example.com', 'example.com:80', 'localhost',
                    '127.0.0.1', '127.1', '2130706433', '0x7f000001', '[::ffff:127.0.0.1]',
                    '[2002:7f00:1::]', 'thing.local', 'example.com\\@host.org',
                    'example.com/\r\nX:test', 'example.com/\x00', 'example.com/%0d%0a',
                    'example.com/%zz', 'example.com/' + 'a' * 4096):
            with self.subTest(url=url), self.assertRaises(ValueError):
                fetch_html(url, 10)
        for limit in (0, -1, True, 2**40):
            with self.assertRaises(ValueError):
                fetch_html('example.com', limit)
        self.dns.assert_not_called()
        self.raw.connect.assert_not_called()

    def test_no_connections_to_mixed_or_special_addresses(self):
        for ip in ('0.1.2.3', '10.0.0.1', '100.64.0.1', '127.0.0.1', '169.254.169.254',
                   '172.16.0.1', '192.168.1.1', '192.0.0.8', '192.88.99.1', '198.18.1.1',
                   '203.0.113.1', '224.0.0.1', '240.0.0.1', '168.63.129.16', '::1'):
            self.dns.return_value = answers(PUBLIC, ip)
            with self.subTest(ip=ip), self.assertRaises(ValueError):
                fetch_html('example.com', 4)
        self.raw.connect.assert_not_called()

    def test_redirects_validate_again_without_cookies(self):
        self.reply(redirect(b'../next'), redirect(b'https://example.org/'), OK)
        self.assertEqual(fetch_html('https://example.com/a/b', 4), b'test')
        self.assertEqual([c.args[0] for c in self.dns.call_args_list],
                         ['example.com.', 'example.com.', 'example.org.'])
        requests = [c.args[0] for c in self.tls.sendall.call_args_list]
        self.assertIn(b'GET /next ', requests[1])
        self.assertIn(b'Host: example.org', requests[2])
        self.assertNotIn(b'secret', b''.join(requests))

    def test_exact_allowlist_before_dns(self):
        for bad in ('', '*', '*.', '*.com', '*example.com', 'www.*.example.com', '*.*.example.com',
                    '*.example.com/path', '*.example.local', 'https://example.com', 'example.com/path',
                    'example.com:443', 'example.com.', 'example.com,other.org', '127.0.0.1'):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                snapshot_hosts([bad])
        for hosts in ([], ['example.org'], ['example.com'], ['com.example.com']):
            with self.subTest(hosts=hosts), self.assertRaisesRegex(ValueError, 'allowlist'):
                fetch_html('www.example.com', 4, snapshot_hosts(hosts))
        self.dns.assert_not_called()
        self.raw.connect.assert_not_called()

    def test_subdomains_need_a_label_boundary_and_do_not_include_apex(self):
        policy = snapshot_hosts(['*.Example.COM', 'other.org'])
        for name in ('example.com', 'notexample.com', 'example.com.other.org', 'cdn.other.org'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'allowlist'):
                fetch_html(name, 4, policy)
        self.dns.assert_not_called()
        self.reply(redirect(b'//img.cdn.example.com'), redirect(b'//other.org'), OK)
        self.assertEqual(fetch_html('www.example.com', 4, policy), b'test')
        self.reply(redirect(b'//example.com'))
        with self.assertRaisesRegex(ValueError, 'allowlist'):
            fetch_html('cdn.example.com', 4, policy)

    def test_all_hosts_preserves_transport_checks_on_redirects(self):
        policy = snapshot_hosts(None, True)
        with self.assertRaisesRegex(ValueError, 'not both'):
            snapshot_hosts(['example.com'], True)
        self.reply(redirect(b'//unrelated.org/foreign.css'), OK.replace(b'text/html', b'text/css'))
        body, _ = snapshot['_fetch']('cdn.example.com/file.css', 4, policy, 'css')
        self.assertEqual(body, b'test')
        self.raw.connect.reset_mock()
        self.dns.side_effect = [answers(PUBLIC), answers('169.254.169.254')]
        self.reply(redirect(b'//other.org/file.css'))
        with self.assertRaisesRegex(ValueError, 'not public'):
            snapshot['_fetch']('cdn.example.com/file.css', 4, policy, 'css')
        self.raw.connect.assert_called_once_with((PUBLIC, 443))

    def test_allowlist_checks_each_redirect(self):
        allowed = snapshot_hosts(['Example.COM', 'www.example.com'])
        self.reply(redirect(b'https://www.example.com/quote'), redirect(b'/same'), OK)
        self.assertEqual(fetch_html('example.com/quote', 4, allowed), b'test')
        self.dns.reset_mock()
        self.reply(redirect(b'//www.example.com/quote'), redirect(b'//www.example.com.other.org'))
        with self.assertRaisesRegex(ValueError, 'allowlist'):
            fetch_html('example.com', 4, allowed)
        self.assertEqual([c.args[0] for c in self.dns.call_args_list], ['example.com.', 'www.example.com.'])

    def test_redirect_to_rebound_address(self):
        self.dns.side_effect = [answers(PUBLIC), answers('127.0.0.1')]
        self.reply(redirect(b'/next'))
        with self.assertRaisesRegex(ValueError, 'not public'):
            fetch_html('example.com', 4, snapshot_hosts(['example.com']))
        self.assertEqual(self.raw.connect.call_args_list, [call((PUBLIC, 443))])

    def test_asset_redirect_and_mime_policy(self):
        self.reply(redirect(b'https://cdn.example.com/style.css'))
        with self.assertRaisesRegex(ValueError, 'allowlist'):
            snapshot['_fetch']('example.com/style.css', 4, {'example.com'}, 'css')
        self.dns.assert_called_once()
        self.reply(OK)
        with self.assertRaisesRegex(ValueError, 'asset type'):
            snapshot['_fetch']('example.com/script.js', 4, {'example.com'}, 'js')
        self.reply(OK.replace(b'text/html', b'text/javascript'))
        body, _ = snapshot['_fetch']('example.com/script.js', 4, {'example.com'}, 'js')
        self.assertEqual(body, b'test')

    def test_clear_default_limit_errors(self):
        self.reply(HTML + b'Content-Length: 10485761\r\n\r\n')
        with self.assertRaisesRegex(ValueError, '10 MiB.*--max-html-mib'):
            fetch_html('example.com', snapshot['HTML_LIMIT'])

    def test_unsafe_redirects_and_loops(self):
        for location in (b'http://example.com', b'//user@example.org', b'//127.0.0.1',
                         b'file:///etc/passwd', b'https:///oops', b'/foo\r\nLocation: /bar'):
            self.reply(redirect(location), OK)
            self.dns.reset_mock()
            with self.subTest(location=location), self.assertRaises(ValueError):
                fetch_html('example.com', 4)
            self.dns.assert_called_once()
        self.reply(*([redirect(b'/again')] * 4))
        self.dns.reset_mock()
        with self.assertRaisesRegex(ValueError, 'redirect'):
            fetch_html('example.com', 4)
        self.assertEqual(self.dns.call_count, 4)

    def test_body_limits_and_framing(self):
        chunked = HTML + b'Transfer-Encoding: chunked\r\n\r\n4\r\ntest\r\n0\r\n\r\n'
        self.reply(chunked)
        self.assertEqual(fetch_html('example.com', 4), b'test')
        for response in (chunked, OK, HTML + b'\r\ntest', HTML + b'Content-Length: 3\r\n\r\nab',
                         HTML + b'Content-Encoding: gzip\r\n\r\nabc', HTML + b'\r\n',
                         HTML + b'Transfer-Encoding: gzip\r\n\r\nabc',
                         HTML.replace(b'text/html', b'text/plain') + b'\r\nabc',
                         HTML.replace(b'200', b'404') + b'\r\nabc'):
            self.reply(response)
            with self.subTest(response=response), self.assertRaises(ValueError):
                fetch_html('example.com', 3)

    def test_gzip_body_obeys_the_plain_size_limit(self):
        def packed(body, extra=b''):
            data = gzip.compress(body) + extra
            return HTML + b'Content-Encoding: gzip\r\nContent-Length: %d\r\n\r\n' % len(data) + data

        self.reply(packed(b'test' * 50))
        self.assertEqual(fetch_html('example.com', 200), b'test' * 50)
        bomb = packed(bytes(1 << 20))
        self.assertLess(len(bomb), 2048)
        for response, error in ((packed(b'test' * 50 + b'!'), '--max-html-mib'), (bomb, '--max-html-mib'),
                                (packed(b''), 'empty'), (packed(b'test', b'more'), 'invalid compressed'),
                                (packed(b'test', gzip.compress(b'more')), 'invalid compressed'),
                                (HTML + b'Content-Encoding: gzip\r\n\r\n' + gzip.compress(b'test')[:-3],
                                 'invalid compressed'),
                                (HTML + b'Content-Encoding: gzip\r\n\r\nplain', 'invalid compressed'),
                                (HTML + b'Content-Encoding: br\r\n\r\nplain', 'unsupported response'),
                                (HTML + b'Content-Encoding: gzip, gzip\r\n\r\nplain', 'unsupported response')):
            self.reply(response)
            with self.subTest(response=response[:120]), self.assertRaisesRegex(ValueError, error):
                fetch_html('example.com', 200)

    def test_gzip_assets_charge_their_plain_size(self):
        body = b'a{}' * 1000
        data = gzip.compress(body)
        broker = assets['AssetBroker']({'example.com'}, None, float('inf'))
        response = (HTML.replace(b'text/html', b'text/css') +
                    b'Content-Encoding: gzip\r\nContent-Length: %d\r\n\r\n' % len(data) + data)
        self.reply(response, response)
        self.assertEqual(broker.get('https://example.com/a.css', 'css')[0], body)
        headers = len(response) - len(data)
        self.assertEqual(assets['ASSET_BUDGET'] - broker.remaining, len(body) + headers)
        broker.remaining = len(body)
        with self.assertRaisesRegex(ValueError, 'budget'):
            broker.get('https://example.com/b.css', 'css')

    def test_refused_page_reports_its_status(self):
        for status in (b'403', b'404', b'429', b'503'):
            self.reply(HTML.replace(b'200 OK', status + b' secret reason') + b'\r\nprivate body')
            with self.subTest(status=status), self.assertRaises(ValueError) as error:
                fetch_html('example.com/?private', 99)
            self.assertEqual(str(error.exception), 'the site returned HTTP ' + status.decode())

    def test_errors_hide_private_data(self):
        self.wrap.side_effect = ssl.SSLError('sensitive')
        with self.assertRaises(ValueError) as error:
            fetch_html('example.com/?sensitive', 4)
        self.assertNotIn('sensitive', str(error.exception))
        self.tls.sendall.assert_not_called()

    def test_dns_deadline(self):
        release = threading.Event()
        self.dns.side_effect = lambda *args: release.wait(1) and answers(PUBLIC)
        try:
            with patch('time.monotonic', side_effect=[0, 9.99]), self.assertRaisesRegex(ValueError, 'timed out'):
                fetch_html('example.com', 4)
        finally:
            release.set()
        self.raw.connect.assert_not_called()

    def test_trickling_body_does_not_extend_deadline(self):
        now = [0]
        body = io.BytesIO(OK)

        def trickle(buffer):
            now[0] += 1
            return body.readinto(memoryview(buffer)[:8])

        self.tls.sendall.side_effect = None
        self.tls.recv_into.side_effect = trickle
        with patch('time.monotonic', side_effect=lambda: now[0]), self.assertRaisesRegex(ValueError, 'timed out'):
            fetch_html('example.com', 4)


class AssetTest(unittest.TestCase):
    def setUp(self):
        self.stats = dict(loaded=0, blocked=0, skipped=0)
        self.broker = assets['AssetBroker']({'www.example.com'}, None, float('inf'))

    def admit(self, url='https://www.example.com/style.css', resource='Stylesheet', **request):
        request.setdefault('method', 'GET')
        return self.broker.admit(dict(resourceType=resource, request=dict(url=url, **request)), self.stats)

    def test_browser_requests_are_untrusted(self):
        for resource in ('Fetch', 'XHR', 'Document', 'Media', 'WebSocket', 'Other'):
            self.assertIsNone(self.admit(resource=resource))
        for request in (dict(method='POST'), dict(method='HEAD'), dict(hasPostData=True), dict(postData='x')):
            self.assertIsNone(self.admit(**request))
        for url in ('http://www.example.com', 'www.example.com', 'file:///work',
                    'https://www.example.com.other.org', 'https://www.example.com:8443',
                    'https://www.example.com@localhost/', 'https://10.0.0.1'):
            self.assertIsNone(self.admit(url=url))
        self.assertEqual(self.broker.requests, 0)
        self.assertEqual(self.stats['blocked'], 17)

    def test_allowlist_and_no_guest_headers(self):
        url = 'https://images.cdn.example.com/a.svg'
        self.assertIsNone(self.admit(url, 'Image'))
        self.broker.allowed = snapshot_hosts(['*.example.com'])
        self.assertIsNone(self.admit('https://example.com/', 'Image'))
        self.assertEqual(self.admit(url + '#fragment', 'Image', headers={'Cookie': 'secret'}), (url, 'image'))
        self.broker.allowed = snapshot_hosts(None, True)
        self.assertEqual(self.admit('https://other.org/app.js', 'Script'), ('https://other.org/app.js', 'js'))
        self.assertIsNone(self.admit('https://localhost/', 'Image'))

    def test_asset_count_and_shared_byte_limit(self):
        for _ in range(assets['ASSET_COUNT']):
            self.assertIsNotNone(self.admit())
        self.assertIsNone(self.admit())
        self.assertEqual(self.stats['skipped'], 1)
        self.broker.consume(assets['ASSET_BUDGET'] - 2)
        self.broker.consume(2)
        with self.assertRaisesRegex(ValueError, 'budget'):
            self.broker.get('https://www.example.com/font.woff', 'font')
        with self.assertRaisesRegex(ValueError, 'budget'):
            self.broker.consume(1)

    def test_deadline_prevents_dns(self):
        self.broker.deadline = 0
        with patch('socket.getaddrinfo') as dns, self.assertRaisesRegex(ValueError, 'timed out'):
            self.broker.get(*self.admit())
        dns.assert_not_called()


class PixelTest(unittest.TestCase):
    """Text output answers image requests locally. Screenshots download them."""

    def request(self, resource, *, pixels, url='https://www.example.com/file'):
        from types import SimpleNamespace
        ns = {'__name__': 'blood_adapter'}
        for name in ('snapshot', 'assets', 'markdown', 'page'):
            exec(compile((cli / f'{name}.py').read_text(), name, 'exec'), ns)
        sent, jobs = [], []
        pool = SimpleNamespace(submit=lambda *job: jobs.append(job[1:]) or SimpleNamespace(
            add_done_callback=lambda done: None))
        browser = SimpleNamespace(pool=pool, send=lambda session, method, **params: sent.append((method, params)))
        page = ns['Page'](browser, pixels=pixels)
        page.broker = ns['AssetBroker']({'www.example.com'}, None, float('inf'))
        page.navigating = True
        page.request(dict(requestId='1', resourceType=resource, request=dict(url=url, method='GET')))
        return sent, jobs, page

    def test_text_output_does_not_download_images_or_fonts(self):
        for url in ('https://www.example.com/a.png', 'https://other.org/a.png'):
            sent, jobs, page = self.request('Image', pixels=False, url=url)
            self.assertEqual([(m, p['responseCode']) for m, p in sent], [('Fetch.fulfillRequest', 200)])
            self.assertEqual(page.stats, dict(loaded=0, blocked=0, skipped=0))
            self.assertEqual((jobs, page.broker.requests), ([], 0))
        sent, jobs, page = self.request('Font', pixels=False)
        self.assertEqual([m for m, _ in sent], ['Fetch.failRequest'])
        self.assertEqual((jobs, page.broker.requests), ([], 0))

    def test_only_pages_with_blank_images_wait_to_settle(self):
        event = dict(method='Page.loadEventFired')
        for resource, pixels, loaded in (('Image', False, False), ('Script', False, True), ('Image', True, True)):
            _, _, page = self.request(resource, pixels=pixels)
            page.browser.no_js = False
            page.inbox.put(event)
            page.pump()
            self.assertEqual(page.loaded, loaded, (resource, pixels))
        _, _, page = self.request('Image', pixels=False)
        page.browser.no_js = True
        page.inbox.put(event)
        page.pump()
        self.assertTrue(page.loaded, 'nothing to wait for without scripts')

    def test_settling_waits_for_pending_scripts_within_a_limit(self):
        _, _, page = self.request('Script', pixels=False)
        page.browser.deadline = float('inf')
        calls = []

        def call(method, **params):
            calls.append(params['expression'])
            if len(calls) == 2:
                page.pending = 0

        page.call = call
        self.assertEqual(page.pending, 1)
        page.settle(dict(executionContextId=1))
        self.assertEqual((len(calls), page.loaded), (2, True))
        self.assertNotIn('LIMIT', calls[0])
        page.pending, page.loaded, page.browser.deadline = 1, False, 0
        page.settle(dict(executionContextId=1))
        self.assertEqual((len(calls), page.loaded), (2, True), 'no time left')

    def test_screenshots_download_images_and_fonts(self):
        for resource, kind in (('Image', 'image'), ('Font', 'font')):
            sent, jobs, _ = self.request(resource, pixels=True)
            self.assertEqual((sent, jobs), ([], [('https://www.example.com/file', kind)]))

    def test_text_output_still_loads_styles_and_scripts(self):
        for resource, kind in (('Stylesheet', 'css'), ('Script', 'js')):
            sent, jobs, _ = self.request(resource, pixels=False)
            self.assertEqual((sent, jobs), ([], [('https://www.example.com/file', kind)]))


class CrawlOrderTest(unittest.TestCase):
    """A slow page must not idle the other tabs, and output keeps discovery order."""

    def test_free_tab_passes_a_slow_sibling(self):
        from types import SimpleNamespace
        ns = {'__name__': 'blood_adapter'}
        for name in ('snapshot', 'assets', 'markdown', 'page', 'web', 'crawl'):
            exec(compile((cli / f'{name}.py').read_text(), name, 'exec'), ns)
        site = 'https://example.com'
        children = [f'{site}/p{i}' for i in range(1, 7)]
        release, started, lock, passed = threading.Event(), [], threading.Lock(), []

        class Browser:
            def has_capacity(self):
                return True

            def visit(self, opt, url, limit, page, check_page=None, links=False):
                parts = ns['_snapshot_url'](url)
                check_page(parts, None, None)
                with lock:
                    started.append(parts.path)
                    if len(started) == 5:  # /p1 is still loading: 3 pages passed it.
                        release.set()
                if parts.path == '/p1':
                    passed.append(release.wait(5))
                page.update(url=url, assets={}, links=children if parts.path == '/' else [])
                return parts.path.encode(), None

        opt = SimpleNamespace(source=site + '/', max_depth=1, limit=7, concurrency=2, delay_ms=0,
                              resume=None, timeout=60, max_download_mib=1, output='-')
        crawl = ns['Crawl'](opt, 1 << 20, None, None)
        crawl.scope.rules['example.com'] = []
        crawl.batch(Browser())
        self.assertEqual(passed, [True], 'other tabs waited behind the slow page')
        urls = [json.loads(line)['url'] for line in bytes(crawl.out).splitlines()]
        self.assertEqual(urls, [site + '/'] + children)


class CrawlRecoveryTest(unittest.TestCase):
    """A crashed tab retires its VM; unfinished pages retry in order with fewer tabs."""

    site = 'https://example.com'

    def crawl(self, crash, *, tabs=4, pages=8, redirect=None):
        # crash(path, attempt) -> True to fail that visit like a dead DevTools pipe.
        # Other pages in the same VM hang until the VM is killed, as observed when
        # Blood Browser runs out of memory.
        from types import SimpleNamespace
        ns = {'__name__': 'blood_adapter'}
        for name in ('snapshot', 'assets', 'markdown', 'page', 'web', 'crawl'):
            exec(compile((cli / f'{name}.py').read_text(), name, 'exec'), ns)
        children = [f'{self.site}/p{i}' for i in range(1, pages + 1)]
        seen, vms, lock = {}, [], threading.Lock()

        class Proc:
            def __init__(self):
                self.killed = threading.Event()

            def kill(self):
                self.killed.set()

        class Browser:
            def __init__(self):
                self.proc = Proc()

            def has_capacity(self):
                return True

            def visit(self, opt, url, limit, page, check_page=None, links=False):
                parts = ns['_snapshot_url'](url)
                with lock:
                    attempt = seen[parts.path] = seen.get(parts.path, 0) + 1
                check_page(parts, None, None)
                if redirect and parts.path == redirect[0]:
                    target = ns['_snapshot_url'](self_site + redirect[1])
                    check_page(target, None, None)
                    parts = target
                if crash(parts.path, attempt):
                    raise ValueError
                if parts.path != '/' and self.proc.killed.wait(0.05):
                    raise ValueError  # sibling of a crash: the pipe closed under it
                page.update(url=parts.geturl(), assets={}, links=children if parts.path == '/' else [])
                return parts.path.encode(), None

        self_site = self.site

        def run_browser(opt, allowed, operation, crawl=None):
            browser = Browser()
            vms.append(browser)
            try:
                operation(browser)
            except ns['_SnapshotError'] as error:  # as run_browser does
                return 125, 'fetch', b'', (str(error) + '\n').encode(), b''
            if browser.proc.killed.is_set():
                return 125, 'artifact', b'', b'browser capture failed\n', b''
            return 0, 'execution', b'', b'', b''

        ns['run_browser'] = run_browser
        opt = SimpleNamespace(source=self.site + '/', max_depth=1, limit=pages + 1, concurrency=tabs,
                              delay_ms=0, resume=None, timeout=60, max_download_mib=1, output='-')
        crawl = ns['Crawl'](opt, 1 << 20, None, None)
        crawl.scope.rules['example.com'] = []
        result = {}
        status = crawl.run(result)
        rows = [json.loads(line) for line in bytes(crawl.out).splitlines()]
        return status, result, rows, seen, crawl

    def test_crash_retries_unfinished_pages_in_order(self):
        status, result, rows, seen, crawl = self.crawl(lambda path, attempt: path == '/p2' and attempt == 1)
        self.assertEqual(status[0], 0, status)
        self.assertEqual([r['url'] for r in rows], [self.site + '/'] + [f'{self.site}/p{i}' for i in range(1, 9)])
        self.assertFalse([r for r in rows if 'error' in r], 'a retried page must not read as already visited')
        self.assertEqual((result['vmFailures'], result['concurrency'], result['failed']), (1, 2, 0))
        self.assertEqual(seen['/p2'], 2)

    def test_page_that_always_crashes_becomes_an_error_row(self):
        status, result, rows, seen, _ = self.crawl(lambda path, attempt: path == '/p3')
        self.assertEqual(status[0], 0, status)
        self.assertEqual([r['url'] for r in rows], [self.site + '/'] + [f'{self.site}/p{i}' for i in range(1, 9)])
        bad = [r for r in rows if 'error' in r]
        self.assertEqual([(r['url'], r['error']) for r in bad],
                         [(self.site + '/p3', 'browser VM failed 3 times on this page')])
        self.assertEqual((result['failed'], result['vmFailures'], seen['/p3']), (1, 3, 3))
        self.assertEqual(result['concurrency'], 1)

    def test_seed_that_always_crashes_fails_the_crawl(self):
        status, _, rows, seen, _ = self.crawl(lambda path, attempt: path == '/')
        self.assertEqual(status[:2], (125, 'fetch'))
        self.assertEqual((rows, seen['/']), ([], 3))

    def test_retry_releases_redirect_targets(self):
        # /p2 redirects to /landing and crashes once. The retry must not be
        # rejected because the failed attempt already marked /landing visited.
        status, result, rows, seen, _ = self.crawl(
            lambda path, attempt: path == '/landing' and attempt == 1, redirect=('/p2', '/landing'))
        self.assertEqual(status[0], 0, status)
        self.assertIn(self.site + '/landing', [r['url'] for r in rows])
        self.assertFalse([r for r in rows if 'error' in r])


if __name__ == '__main__':
    unittest.main()
