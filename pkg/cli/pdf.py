"""PDF to Markdown. The host only moves bytes; the file is parsed inside the VM."""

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
