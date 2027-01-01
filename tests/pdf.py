"""PDF command: offline adapter checks, and real pages in a VM with --vm."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

scope = {'__name__': 'test'}
for module in ('snapshot', 'pdf', 'adapter'):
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


if __name__ == '__main__':
    if sys.argv[1:] == ['--vm']:
        vm()
    else:
        unittest.main()
