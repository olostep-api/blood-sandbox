"""PDF to Markdown. The host only moves bytes; the file is parsed inside the VM."""
from concurrent.futures import ThreadPoolExecutor
import json
import math
import re
import subprocess
import threading
import time

PDF_OUTPUT = 8 * MIB


def pdf_bytes(source, allowed, result):
    import stat

    if source.lower().startswith('https://'):
        result['input'] = 'https'
        return _fetch(source, PDF_LIMIT, allowed, 'pdf')[0]
    if '://' in source:
        raise ValueError('expected a PDF file, a public HTTPS URL or - for stdin')
    if allowed is not None:
        raise ValueError('--allow-host and --allow-all-hosts require a URL')
    if source == '-':
        result['input'] = 'stdin'
        return sys.stdin.buffer.read(PDF_LIMIT + 1)
    result['input'] = 'file'
    # Never wait on a FIFO or read a device.
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NONBLOCK), 'rb') as file:
        if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
            raise ValueError('expected a regular file')
        return file.read(PDF_LIMIT + 1)


def read_pdf(args, result):
    import argparse

    class Options(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError('invalid arguments; see blood-sandbox help pdf')

    parser = Options(add_help=False, allow_abbrev=False)
    parser.add_argument('source')
    parser.add_argument('--pages')
    parser.add_argument('--text', action='store_true')
    parser.add_argument('--no-ocr', action='store_true')
    parser.add_argument('--timeout', type=int, default=120)
    parser.add_argument('--allow-host', action='append')
    parser.add_argument('--allow-all-hosts', action='store_true')
    parser.add_argument('-o', '--output', default='-')
    opt = parser.parse_args(args)
    if not opt.source:
        raise ValueError('expected a PDF file, a public HTTPS URL or - for stdin')
    if opt.pages is not None and not re.fullmatch(r'[0-9]{1,6}(-[0-9]{1,6})?(,[0-9]{1,6}(-[0-9]{1,6})?){0,99}', opt.pages):
        raise ValueError('--pages expects numbers and ranges, such as 1-3,7')
    if not 1 <= opt.timeout <= 600:
        raise ValueError('pdf --timeout accepts 1-600')
    if opt.output != '-' and os.path.lexists(opt.output):
        raise ValueError('output already exists; choose a new file')
    allowed = snapshot_hosts(opt.allow_host, opt.allow_all_hosts)

    # A missing pack fails before any download.
    check = invoke(['__pdf', 'check'])
    if check[0]:
        return check
    try:
        data = pdf_bytes(opt.source, allowed, result)
    except ValueError as error:
        if result.get('input') != 'https':
            raise
        return 125, 'fetch', b'', (str(error) + '\n').encode()
    if len(data) > PDF_LIMIT:
        raise ValueError(f'PDF exceeds {PDF_LIMIT // MIB} MiB')
    # Readers accept a signature within the first kilobyte.
    if b'%PDF-' not in data[:1024]:
        raise ValueError('not a PDF')

    command = ['blood-pdf']
    if not opt.no_ocr:
        command += ['--ocr', '/tools/pdf']
    if opt.text:
        command.append('--text')
    if opt.pages:
        command += ['--pages', opt.pages]
    status, phase, out, err = invoke(['__pdf', str(opt.timeout), *command, '-'], data)
    if status:
        return status, phase, b'', err[:MIB]
    if len(out) > PDF_OUTPUT:
        return 125, 'truncated', b'', b'PDF output exceeds 8 MiB; choose fewer --pages\n'
    result['bytes'] = len(out)
    result['mediaType'] = 'text/plain' if opt.text else 'text/markdown'
    if opt.output != '-':
        save_artifact(opt.output, out)
        result['path'] = opt.output
        out = b''
    return status, phase, out, err[:MIB]


PDF_PAGES = 50
PDF_SECONDS = 300


class CrawlPdfs:
    """The PDFs of one crawl: a few downloads at a time, and one reader VM."""

    def __init__(self, crawl):
        self.crawl = crawl
        self.jobs = {}
        self.context = SnapshotPool()
        self.context.crawl = crawl.budget
        # Leave time to write the results. A PDF that doesn't fit gets an error
        # row. With --resume the crawl ends at its deadline, and a rerun retries it.
        self.deadline = crawl.budget.deadline - (0 if crawl.opt.resume else 3)
        self.pool = ThreadPoolExecutor(max_workers=min(4, crawl.opt.concurrency))
        self.reader = threading.Lock()
        self.proc = None
        self.stopped = False

    def owns(self, url):
        return url in self.jobs or is_pdf(_snapshot_url(url))

    def submit(self, url, depth):
        if url not in self.jobs:
            self.jobs[url] = self.pool.submit(self.read, url, depth)
        return self.jobs[url]

    def read(self, url, depth):
        row = dict(url=url, depth=depth, kind='pdf')
        try:
            data, final = _fetch(url, PDF_LIMIT, self.crawl.allowed, 'pdf', deadline=self.deadline,
                                 context=self.context, check_page=self.crawl.scope.check)
            if b'%PDF-' not in data[:1024]:
                raise ValueError('not a PDF')
            with self.reader:
                text = self.convert(data)
        except (ValueError, OSError) as error:
            late = time.monotonic() >= self.deadline
            return dict(row, error='no time left in the crawl to read this PDF' if late else str(error))
        return fit_row(dict(row, url=page_key(final), **text))

    def convert(self, data):
        seconds = min(PDF_SECONDS, math.ceil(self.deadline - time.monotonic()))
        if seconds < 1:
            raise ValueError
        first = self.crawl.opt.pdf_pages or PDF_PAGES
        with runner(['__pdf', str(seconds), 'blood-pdf', '--ocr', '/tools/pdf', '--first', str(first), '--stats', '-'],
                    stdin=subprocess.PIPE, stderr=subprocess.PIPE) as (proc, phase):
            self.proc = proc
            if self.stopped:
                proc.kill()
            out, err = proc.communicate(data)
            stage = phase.read(32)
        self.proc = None
        if proc.returncode:
            reason = re.search(rb'^bpdf: -: ([ -~]{1,200})', err, re.M)
            raise ValueError(f'PDF not read within {seconds} seconds' if stage == b'timeout' else
                             'PDF text exceeds the output limit' if stage == b'truncated' else
                             'could not read the PDF: ' + reason[1].decode() if stage == b'execution' and reason else
                             'could not read the PDF')
        row = dict(markdown=out.decode('utf-8', 'replace'))
        if pages := re.search(rb'^pages ([0-9]{1,9}),', err, re.M):
            row['pages'] = int(pages[1])
            if row['pages'] > first:
                row['truncated'] = True
        return row

    def stop(self):
        self.stopped = True
        if any(not job.done() for job in self.jobs.values()):
            # Only after a failure or an interrupt: end downloads and the reader VM.
            self.crawl.budget.remaining = -1
            if proc := self.proc:
                proc.kill()
        self.pool.shutdown(cancel_futures=True)
        self.context.close()


def fit_row(row):
    """Shorten the text until the JSON line fits, and say so."""
    while (size := len(json.dumps(row, ensure_ascii=False).encode())) >= MIB:
        text = row['markdown'][:int(len(row['markdown']) * MIB / size * 0.99)]
        row.update(markdown=text[:text.rfind('\n') + 1] or text, truncated=True)
    return row
