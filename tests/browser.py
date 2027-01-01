"""Check both the rendered fixture and the exact text via independent boots."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import struct
import subprocess
import threading
import time
import zlib
from unittest.mock import patch
from urllib.parse import urlsplit

OUT = Path('.build')


def render(kind):
    return subprocess.run(
        [OUT / 'blood-sandbox', 'run', '--languages', 'none', '--browser', '--', 'sh', '-ec',
         'exec blood-browser "$1" --viewport 760x300 --html "$(cat /offline.html)" -o -',
         'fixture', kind],
        capture_output=True, check=True, timeout=40,
    ).stdout


def validate(png):
    if not png.startswith(b'\x89PNG\r\n\x1a\n'):
        raise ValueError('missing PNG signature')
    pos = 8
    chunks = []
    while pos < len(png):
        size, tag = struct.unpack_from('>I4s', png, pos)
        end = pos + 8 + size
        if zlib.crc32(png[pos + 4:end]) != struct.unpack_from('>I', png, end)[0]:
            raise ValueError('bad chunk checksum')
        chunks.append(tag)
        if tag == b'IHDR' and struct.unpack_from('>II', png, pos + 8) != (760, 300):
            raise ValueError('wrong viewport')
        pos = end + 4
    if chunks[0] != b'IHDR' or b'IDAT' not in chunks or chunks[-1] != b'IEND':
        raise ValueError('incomplete PNG')


def duplex():
    # A tab can produce output while another tab's document is in transit.
    # The stream must drain the guest before it finishes consuming stdin.
    proc = subprocess.run(
        [OUT / 'blood-sandbox', '__render', 'sh', '-ec', 'head -c 1048576 /dev/zero; wc -c'],
        input=b'x' * 2097152, capture_output=True, check=True, timeout=10)
    assert proc.stdout == bytes(1048576) + b'2097152\n'


def asset_render():
    # Only the HTTPS transport is a fixture. Exercise the embedded adapter,
    # actual VM stream, browser requests, script execution and both artifacts.
    scope = {'__name__': 'test'}
    for module in ('snapshot', 'assets', 'markdown', 'page', 'web', 'crawl', 'agent', 'adapter'):
        exec(Path('pkg/cli/' + module + '.py').read_text(), scope)
    files = {
        'index.html': b'''<link rel="stylesheet" href="main.css">
            <h1>Missing</h1><img src="dot.svg"><script src="app.js"></script>''',
        'main.css': b'h1{color:rgb(12,34,56)}',
        'dot.svg': b'<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20"><rect width="40" height="20"/></svg>',
        'app.js': b'''window.addEventListener("load", function(){
            var h = document.querySelector("h1");
            h.textContent = getComputedStyle(h).color + " width=" + document.images[0].naturalWidth;
        });''',
    }

    requests = []

    def fetch(url, limit, allowed, kind, **opts):
        path = urlsplit(url).path.lstrip('/')
        requests.append(path)
        if opts.get('check_page'):
            opts['check_page'](urlsplit(url), None, opts['context'])
        if kind in ('robots', 'html'):
            return files[path], urlsplit(url)
        assert urlsplit(url).hostname in allowed and opts['with_type']
        final = 'https://example.com/styles/main.css' if path == 'main.css' else url
        mime = {'image': 'image/svg+xml', 'css': 'text/css', 'js': 'text/javascript'}[kind]
        return files[path], urlsplit(final), mime, final == url

    def render_page(action, *options):
        requests.clear()
        result = {}
        args = [action, 'https://example.com/index.html', '--viewport', '760x300', *options]
        with patch('subprocess.Popen', wraps=subprocess.Popen) as spawn:
            status, phase, out, err = scope['browser'](args, result)
            assert sum('__render' in call.args[0] for call in spawn.call_args_list) == 1
        if status:
            raise ValueError((status, phase, err, result))
        assert requests.count('index.html') == 1
        return out, result['assets']

    with patch.dict(scope, _fetch=fetch), patch('sys.argv', ['test', str(OUT / 'blood-sandbox')]), \
            tempfile.TemporaryDirectory() as temp:
        shot = Path(temp) / 'paired.png'
        text, stats = render_page('markdown', '--screenshot', str(shot))
        assert stats == dict(loaded=3, blocked=0, skipped=0), stats
        assert b'# rgb(12, 34, 56) width=40' in text and b'https://example.com/dot.svg' in text, text
        actual = shot.read_bytes()
        validate(actual)
        files['app.js'] = b'document.querySelector("h1").textContent = "rgb(12, 34, 56) width=40"'
        if actual != render_page('screenshot')[0]:
            raise ValueError('external JS did not see the expected CSS and image dimensions')
        assert b'# Missing' in render_page('markdown', '--no-js')[0] and 'app.js' not in requests

        files['main.css'] = b'@import "nested.css"; .unused{background:url(never.svg)}'
        files['styles/nested.css'] = b'h1{color:red}'
        files['dynamic.svg'] = files['dot.svg']
        files['index.html'] = b'''<link rel="stylesheet" href="main.css"><h1>Before</h1>
            <img src="https://other.org/blocked.svg"><p hidden>hidden words</p>
            <a href="/help">Docs</a><ul><li>One</li><li>Two</li></ul>
            <pre><code>hello()</code></pre><table><tr><th>name</th></tr><tr><td>test</td></tr></table>
            <script>
              fetch('/not-an-asset');
              let image = new Image(); image.src = '/dynamic.svg'; document.body.appendChild(image);
              window.addEventListener('load', () => {
                let h = document.querySelector('h1'); h.textContent = getComputedStyle(h).color;
              });
            </script>'''
        text, stats = render_page('markdown')
        # Text output keeps the image links without downloading the images.
        assert sorted(requests) == ['index.html', 'main.css', 'styles/nested.css'], requests
        assert stats['loaded'] == 2 and stats['blocked'] >= 1, stats
        assert b'https://example.com/dynamic.svg' in text and b'https://other.org/blocked.svg' in text, text
        render_page('screenshot')
        assert sorted(requests) == ['dynamic.svg', 'index.html', 'main.css', 'styles/nested.css'], requests
        for fragment in (b'# rgb(255, 0, 0)', b'[Docs](https://example.com/help)', b'- One\n- Two',
                         b'```\nhello()\n```', b'| name |\n| --- |\n| test |'):
            assert fragment in text, text
        assert b'hidden words' not in text
        # Images no longer hold back the load event, so late scripts need a moment.
        page = files['index.html']
        files['index.html'] = b'''<h1>Cards</h1><img src="/dynamic.svg"><div id="card">Guide</div><script>
            addEventListener('load', () => setTimeout(() => {
              let s = document.createElement('script'); s.src = '/late.js'; document.head.append(s);
            }, 100));</script>'''
        files['late.js'] = b'''let card = document.querySelector('#card');
            card.innerHTML = '<a href="/guide">Guide</a>';'''
        assert b'[Guide](https://example.com/guide)' in render_page('markdown')[0]
        files['late.js'] = b"setInterval(() => card.textContent += '.', 20)"
        begin = time.monotonic()
        assert b'Guide.' in render_page('markdown')[0]
        assert time.monotonic() - begin < 6, 'a page that never settles must not hold the job'
        files['index.html'] = page
        _, stats = render_page('markdown', '--html-only')
        assert requests == ['index.html'] and stats == dict(loaded=0, blocked=0, skipped=0)
        files['robots.txt'] = b'User-agent: *\nDisallow: /private\n'
        files['index.html'] = b'''<h1>Start</h1><a href="/first">First</a><a href="/first#x">Again</a>
            <a href="https://other.org/">Elsewhere</a><a rel="nofollow" href="/skip">Skip</a>
            <script>let a = document.createElement('a'); a.href = '/second'; document.body.appendChild(a)</script>'''
        files['first'] = b'<h1>First</h1><a href="/index.html">Back</a><a href="/private">No</a>'
        files['second'] = b'<h1>Second</h1><a href="/last">Next</a>'
        files['last'] = b'<h1>Last</h1>'
        url = 'https://example.com/index.html'
        runner = scope['runner']

        def stalled(cmd, **kwargs):
            # A renderer that never answers even the first target command.
            return runner(['__render', 'sh', '-ec', 'cat >/dev/null'], **kwargs)

        with patch.dict(scope, runner=stalled, RENDER_WATCHDOG=0.6):
            assert scope['dispatch'](['crawl', url], {})[:2] == (124, 'timeout')
        requests.clear()
        result = {}
        status, _, out, err = scope['dispatch'](['map', url, '--allow-all-hosts'], result)
        assert status == 0 and requests == ['index.html'], (err, requests)
        assert out.splitlines() == [b'https://example.com/first', b'https://example.com/second'], out
        assert scope['dispatch'](['map', url, '--no-js'], {})[2] == b'https://example.com/first\n'
        requests.clear()
        result = {}
        status, _, out, err = scope['dispatch'](['map', url, '--max-depth', '2'], result)
        assert not status and result['count'] == 4 and result['attempted'] == 3, (err, result)
        assert [urlsplit(s).path for s in out.decode().splitlines()] == ['/first', '/second', '/private', '/last']
        assert sorted(requests) == ['first', 'index.html', 'robots.txt', 'second']
        requests.clear()
        assert scope['dispatch'](['map', url, '--max-depth', '3', '--limit', '2'], {})[0] == 0
        assert requests == ['index.html', 'robots.txt']  # No visits after completing the map.
        result = {}
        output = Path(temp) / 'site.jsonl'
        args = ['crawl', url, '--max-depth', '2', '--limit', '5', '--allow-all-hosts', '-o', str(output)]
        requests.clear()
        with patch('subprocess.Popen', wraps=subprocess.Popen) as spawn:
            status, _, out, err = scope['dispatch'](args, result)
            assert sum('__render' in call.args[0] for call in spawn.call_args_list) == 1
        assert status == 0 and not out and result['failed'] == 1, (err, result)
        rows = list(map(json.loads, output.read_bytes().splitlines()))
        assert [r['depth'] for r in rows] == [0, 1, 1, 2, 2], rows
        assert [r['url'].split('/')[-1] for r in rows] == ['index.html', 'first', 'second', 'private', 'last']
        assert 'robots.txt' in rows[3]['error'] and rows[4]['markdown'] == '# Last\n'
        assert requests.count('robots.txt') == 1
        assert scope['dispatch'](['crawl', url, '--max-depth', '0'], {})[2].count(b'\n') == 1
        assert scope['dispatch'](['scrape', url], {})[2].startswith(b'# Start')
        assert len(scope['dispatch'](['crawl', url, '--no-js'], {})[2].splitlines()) == 2

        # Both children must be in flight after the first record was flushed.
        # Each tab runs its own JS even when the shared script was fetched once.
        children = threading.Barrier(2, timeout=3)
        flushed = threading.Event()

        class Stream(io.BytesIO):
            def flush(self):
                assert self.getvalue().endswith(b'\n')
                flushed.set()

        def parallel(url, *args, **kwargs):
            if urlsplit(url).path in ('/first', '/second'):
                assert flushed.is_set()
                children.wait()
            return fetch(url, *args, **kwargs)

        files['app.js'] = b'document.querySelector("h1").textContent += " rendered"'
        for name in ('index.html', 'first', 'second'):
            files[name] += b'<script src="/app.js"></script>'
        requests.clear()
        stream = Stream()
        result = {}
        with patch.dict(scope, _fetch=parallel):
            status, _, out, err = scope['dispatch'](['crawl', url, '--limit', '3'], result, stream)
        assert not status and not out and result['bytes'] == len(stream.getvalue()), (err, result)
        rows = list(map(json.loads, stream.getvalue().splitlines()))
        assert [r['markdown'].splitlines()[0] for r in rows] == [
            '# Start rendered', '# First rendered', '# Second rendered'], rows
        assert all(r['assets']['loaded'] == 1 for r in rows)
        assert sorted(requests) == ['app.js', 'first', 'index.html', 'robots.txt', 'second'], requests
        assert scope['dispatch'](['crawl', url, '--limit', '3'], {})[2] == stream.getvalue()
        assert requests.count('app.js') == 2  # Never reuse across jobs.
        requests.clear()
        assert len(scope['dispatch'](['crawl', url, '--limit', '2'], {})[2].splitlines()) == 2
        assert 'first' in requests and 'second' not in requests

        # Force VM turnover and interrupt after the first record. Resume must
        # recheck robots, retain BFS order and never load the seed again.
        checkpoint = Path(temp) / 'state'
        resumed = Path(temp) / 'continued.jsonl'
        opts = ['crawl', url, '--limit', '3', '-o', str(resumed), '--resume', str(checkpoint)]
        real_job = scope['run_browser']
        jobs = []

        def stop_after_seed(*args, **kwargs):
            if jobs:
                return 124, 'timeout', b'', b'interrupted\n', b''
            jobs.append(True)
            return real_job(*args, **kwargs)

        with patch.dict(scope, CRAWL_BATCH=1, run_browser=stop_after_seed):
            assert scope['dispatch'](opts, {})[:2] == (124, 'timeout')
        assert not resumed.exists()
        requests.clear()
        result = {}
        with patch.dict(scope, CRAWL_BATCH=1):
            assert scope['dispatch'](opts, result)[0] == 0
        assert result['vms'] == 2 and result['count'] == 3 and resumed.read_bytes() == stream.getvalue()
        assert sorted(requests) == ['app.js', 'first', 'robots.txt', 'second'], requests
        resumed.unlink()
        saved = checkpoint / '0000.json'
        saved.write_bytes(saved.read_bytes().replace(b'example.com/second', b'other.org/second'))
        requests.clear()
        try:
            scope['dispatch'](opts, {})
            raise AssertionError('accepted out-of-scope checkpoint')
        except ValueError as error:
            assert 'checkpoint' in str(error)
        assert not requests and not resumed.exists()

        files['index.html'] = b''.join(f'<a href="/item/{i}">Link</a>'.encode() for i in range(1001))
        links = scope['dispatch'](['map', url, '--limit', '1000'], {})[2].splitlines()
        assert len(links) == 1000 and links[-1].endswith(b'/999')

        files['index.html'] = b'<a href="/first">First</a>' + b'y' * 550000
        files['first'] = b'x' * 550000
        partial = Stream()
        assert scope['dispatch'](['crawl', url], {}, partial)[0] == 0
        assert len(partial.getvalue()) > 1048576 and len(partial.getvalue().splitlines()) == 2
        assert scope['dispatch'](['crawl', url], {})[:2] == (125, 'truncated')
        large = Path(temp) / 'large.jsonl'
        assert scope['dispatch'](['crawl', url, '-o', str(large)], {})[0] == 0
        assert large.read_bytes() == partial.getvalue() and large.stat().st_mode & 0o077 == 0
        files['first'] = b'x' * 1048577
        failed = Path(temp) / 'failed.jsonl'
        assert scope['dispatch'](['crawl', url, '-o', str(failed)], {})[:2] == (125, 'truncated')
        assert not failed.exists()
        files['index.html'] = b'<h1>Last</h1>'.rjust(16 * 1024 * 1024)
        assert render_page('markdown', '--max-html-mib', '16')[0] == b'# Last\n'
        files['index.html'] = b'<p>' + b'x' * 1048577 + b'</p>'
        assert scope['browser'](['markdown', 'https://example.com/index.html'], {})[:2] == (125, 'truncated')


if __name__ == '__main__':
    duplex()
    asset_render()
    markdown = render('markdown')
    if markdown.strip() != b'# Blood Sandbox\n\nRendered offline in a disposable Linux VM.':
        raise ValueError('wrong document')
    png = render('screenshot')
    validate(png)
    if png != render('screenshot'):
        raise ValueError('non-repeatable fixture')
    (OUT / 'offline.png').write_bytes(png)
    print('offline browser passed:', hashlib.sha256(png).hexdigest())
