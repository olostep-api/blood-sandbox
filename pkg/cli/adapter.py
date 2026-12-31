"""Host-only presentation and import adapter, embedded after snapshot.py."""

from contextlib import contextmanager
import base64
import json
import os
import re
import subprocess
import sys


COMMANDS = {
    'help': '[COMMAND]',
    'doctor': '[--languages LIST] [--browser]',
    'create': '--name ID [--ttl TIME] [--languages LIST] [--browser]',
    'run': '[--languages LIST] [--browser] (FILE | --lang LANG - | -- COMMAND [ARGS...])',
    'exec': 'ID (FILE | --lang LANG - | -- COMMAND [ARGS...])',
    'write': 'ID NAME < text',
    'read': 'ID NAME',
    'ls': '',
    'inspect': 'ID',
    'destroy': 'ID',
    'scrape': 'URL [--no-js] [-o PAGE.md] [--screenshot PAGE.png] [--html-only] [--allow-host HOST ... | --allow-all-hosts]',
    'map': 'URL [--no-js] [--limit N] [--max-depth N] [--concurrency N] [--delay-ms N] [--timeout SEC] [--max-download-mib N] [-o links.txt] [--allow-host HOST ... | --allow-all-hosts]',
    'crawl': 'URL [--no-js] [--limit N] [--max-depth N] [--concurrency N] [--delay-ms N] [--timeout SEC] [--max-download-mib N] [--resume DIR] [--pdf] [--pdf-pages N] [-o pages.jsonl] [--allow-host HOST ... | --allow-all-hosts]',
    'pdf': 'FILE|URL|- [--pages 1-3,7] [--text] [--no-ocr] [--timeout SEC] [-o PAGE.md] [--allow-host HOST ... | --allow-all-hosts]',
    'browser': ("screenshot|markdown (URL [--allow-host HOST_OR_*.DOMAIN ... | --allow-all-hosts] "
                '[--html-only] | - | --session ID --file NAME) '
                '[--no-js] [-o PATH] [--viewport WxH] [--max-html-mib N] [--screenshot PNG (markdown URL or stdin only)]'),
}


@contextmanager
def runner(args, **streams):
    # One short host-only phase message. Never parse a guest stream for status.
    reader, writer = os.pipe()
    with os.fdopen(reader, 'rb') as phase:
        with os.fdopen(writer, 'wb'):
            proc = subprocess.Popen([sys.argv[1], *args], stdout=subprocess.PIPE, **streams,
                                    pass_fds=(writer,), env={'PATH': '/usr/bin:/bin',
                                                            'BLOOD_SANDBOX_STATUS_FD': str(writer)})
        with proc:
            yield proc, phase


def invoke(args, data=None):
    with runner(args, stdin=None if data is None else subprocess.PIPE, stderr=subprocess.PIPE) as (proc, phase):
        out, err = proc.communicate(data)
        if proc.returncode < 0:
            return 125, 'setup', out, err + b'sandbox: runner interrupted\n'
        kind = phase.read(32).decode('ascii') or ('setup' if proc.returncode else 'control')
        return proc.returncode, kind, out, err


def save_artifact(path, data):
    # Exclusive creation: never follow an existing symlink or overwrite a file.
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as dest:
        dest.write(data)


def browser(args, result, verb='browser', stream=None):
    import argparse

    class Options(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError('invalid arguments; see blood-sandbox help ' + verb)

    parser = Options(add_help=False, allow_abbrev=False)
    if verb == 'browser':
        parser.add_argument('action', choices=('markdown', 'screenshot'))
        parser.add_argument('source', nargs='?')
        parser.add_argument('--session')
        parser.add_argument('--file')
    else:
        parser.add_argument('source')
        parser.set_defaults(action='markdown' if verb == 'scrape' else verb, session=None, file=None)
    parser.set_defaults(pdf=False)
    parser.add_argument('--no-js', action='store_true')
    parser.add_argument('--allow-host', action='append')
    parser.add_argument('--allow-all-hosts', action='store_true')
    if verb in ('map', 'crawl'):
        parser.set_defaults(html_only=False, screenshot=None)
        parser.add_argument('--limit', type=int, default=100 if verb == 'map' else 5)
        parser.add_argument('--max-depth', type=int, default=1)
        parser.add_argument('--concurrency', type=int, default=3)
        parser.add_argument('--delay-ms', type=int, default=100)
        parser.add_argument('--timeout', type=int, default=600)
        parser.add_argument('--max-download-mib', type=int, default=512)
        if verb == 'crawl':
            parser.add_argument('--resume', metavar='DIR')
            parser.add_argument('--pdf', action='store_true')
            parser.add_argument('--pdf-pages', type=int)
    else:
        parser.add_argument('--html-only', action='store_true')
        parser.add_argument('--screenshot')
    parser.add_argument('--max-html-mib', default=str(HTML_LIMIT // MIB))
    parser.add_argument('--viewport', default='1280x720')
    parser.add_argument('-o', '--output', default='-')
    opt = parser.parse_args(args)
    if verb != 'browser' and opt.source in ('', '-'):
        raise ValueError(verb + ' requires a public HTTPS URL')
    if verb in ('map', 'crawl') and not 1 <= opt.limit <= 1000:
        raise ValueError(verb + ' --limit accepts 1-1000')
    if verb in ('map', 'crawl'):
        for flag, low, high in (('max_depth', 1 if verb == 'map' else 0, 10), ('concurrency', 1, 8), ('delay_ms', 0, 1000),
                                ('timeout', 1, 3600), ('max_download_mib', 1, 2048)):
            if not low <= getattr(opt, flag) <= high:
                raise ValueError(f"{verb} --{flag.replace('_', '-')} accepts {low}-{high}")
        if verb == 'crawl' and opt.resume is not None and (not opt.resume or opt.output == '-'):
            raise ValueError('crawl --resume DIR requires -o FILE')
        if verb == 'crawl' and opt.pdf_pages is not None and not (opt.pdf and 1 <= opt.pdf_pages <= 1000):
            raise ValueError('crawl --pdf-pages accepts 1-1000 and requires --pdf')
    if not re.fullmatch('[1-9][0-9]?', opt.max_html_mib) or int(opt.max_html_mib) * MIB > HTML_MAX:
        raise ValueError('--max-html-mib accepts 1-16 (default 10 MiB)')
    limit = int(opt.max_html_mib) * MIB
    allowed = snapshot_hosts(opt.allow_host, opt.allow_all_hosts)
    if (allowed is not None or opt.html_only) and (not opt.source or opt.source == '-'):
        raise ValueError('--allow-host, --allow-all-hosts and --html-only require a URL')
    if opt.screenshot is not None:
        if opt.action != 'markdown' or not opt.source or opt.screenshot in ('', '-'):
            raise ValueError('--screenshot requires markdown URL or stdin and a PNG path')
        if os.path.lexists(opt.screenshot) or (opt.output != '-' and
                os.path.realpath(opt.screenshot) == os.path.realpath(opt.output)):
            raise ValueError('choose a new, distinct screenshot path')
    if not re.fullmatch(r'[1-9]\d{0,3}x[1-9]\d{0,3}', opt.viewport, re.ASCII) or \
            max(map(int, opt.viewport.split('x'))) > 2048:
        raise ValueError('expected a viewport up to 2048x2048')
    if opt.output != '-' and os.path.lexists(opt.output):
        raise ValueError('output already exists; choose a new file')
    if opt.action == 'screenshot' and opt.output == '-' and not result and sys.stdout.isatty():
        raise ValueError('use -o page.png or redirect PNG output')

    if opt.source and opt.source != '-' and opt.session is None and opt.file is None:
        check = invoke(['doctor', '--languages', 'none', '--browser'])
        if not check[0] and opt.pdf:
            check = invoke(['__pdf', 'check'])
        if check[0]:
            return check
        result['input'] = 'https'
        if verb == 'map':
            return site_map(opt, limit, allowed, result)
        if verb == 'crawl':
            return site_crawl(opt, limit, allowed, result, stream if opt.output == '-' else None)
        if not opt.html_only:
            return save_page(opt, result, *live_page(opt, limit, allowed, result))
    return save_page(opt, result, *offline_page(opt, limit, allowed, result))


def offline_page(opt, limit, allowed, result):
    # Only the fixed script crosses argv. Page bytes travel through the VM stream.
    data = None
    if opt.session is not None or opt.file is not None:
        if (opt.source is not None or not opt.session or
                not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}', opt.file or '')):
            raise ValueError('expected --session ID --file NAME instead of a URL or -')
        prefix = ['exec', opt.session, '--']
        script = '''
            test -f "./$3" && test ! -L "./$3" || exit 1
            dir=$(busybox mktemp -d /tmp/page.XXXXXX)
            trap 'busybox rm -rf "$dir"' EXIT
            head -c "$(($4 + 1))" "./$3" > "$dir/index.html"
            test -s "$dir/index.html" || { echo "empty HTML document" >&2; exit 64; }
            test "$(wc -c < "$dir/index.html")" -le "$4" || { echo "$5" >&2; exit 64; }
            blood-browser "$1" ${6:+--no-js} --viewport "$2" "file://$dir/index.html" -o -
        '''
        result['input'] = 'workspace'
    else:
        if not opt.source:
            raise ValueError('supply a public HTTPS URL or - for HTML on stdin')
        if opt.source == '-':
            data = sys.stdin.buffer.read(limit + 1)
            if len(data) > limit:
                raise ValueError(html_limit_message(limit))
            result['input'] = 'stdin'
        else:
            try:
                data = fetch_html(opt.source, limit, allowed)
            except ValueError as e:
                return 125, 'fetch', b'', (str(e) + '\n').encode(), b''
            result['assets'] = dict(loaded=0, blocked=0, skipped=0)
        if not data or b'\0' in data:
            raise ValueError('expected nonempty HTML without NUL')
        prefix = ['__render']
        script = '''
            cat > index.html
            if test "$1" = render; then
                exec blood-browser render --outputs markdown,screenshot ${6:+--no-js} --viewport "$2" file:///work/index.html
            fi
            exec blood-browser "$1" ${6:+--no-js} --viewport "$2" file:///work/index.html -o -
        '''

    action = 'render' if opt.screenshot else opt.action
    status, phase, out, err = invoke([*prefix, 'sh', '-ec', script, 'render', action,
                                      opt.viewport, opt.file or '', str(limit), html_limit_message(limit),
                                      '1' if opt.no_js else ''], data)
    png = out if opt.action == 'screenshot' else b''
    if not status and opt.screenshot:
        try:
            bundle = json.loads(out)
            out = bundle['markdown'].encode('utf-8')
            png = base64.b64decode(bundle['screenshot']['base64'], validate=True)
        except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
            return 125, 'artifact', b'', b'invalid browser output\n', b''
    return status, phase, out, err, png


def save_page(opt, result, status, phase, out, err, png):
    if status:
        return status, phase, b'', err[:MIB]
    if max(len(out), len(png), len(err)) > MIB:
        return 125, 'truncated', b'', b'browser output exceeds 1 MiB per artifact\n'
    if opt.action == 'screenshot' or opt.screenshot:
        if not (png.startswith(b'\x89PNG\r\n\x1a\n') and png.endswith(b'IEND\xaeB`\x82')):
            return 125, 'artifact', b'', b'invalid PNG output\n'
        if opt.action == 'screenshot':
            out = png
        else:
            save_artifact(opt.screenshot, png)
            result['screenshot'] = {'path': opt.screenshot, 'bytes': len(png), 'mediaType': 'image/png'}
    result['bytes'] = len(out)
    result['mediaType'] = 'image/png' if opt.action == 'screenshot' else 'text/markdown'
    if opt.output != '-':
        save_artifact(opt.output, out)
        result['path'] = opt.output
        out = b''
    return status, phase, out, err


def dispatch(args, result, stream=None):
    if not args or args in (['help'], ['--help'], ['-h']):
        result.update(commands=COMMANDS, agent={'command': 'agent', 'format': 'jsonl', 'examples':
                                                [dict(op=key, **value) for key, value in OPERATIONS.items()]},
                      languages=['blood', 'python', 'javascript', 'typescript', 'bash'],
                      limits={'sourceBytes': 16383, 'writeBytes': 16128, 'htmlBytes': HTML_LIMIT,
                              'maxHtmlBytes': HTML_MAX, 'pdfBytes': PDF_LIMIT, 'assetBytes': ASSET_LIMIT,
                              'assetBudgetBytes': ASSET_BUDGET, 'assetCount': ASSET_COUNT,
                              'outputBytes': 1048576, 'commandSeconds': 15,
                              'crawlPages': 1000, 'crawlConcurrency': 8, 'mapLinks': 1000},
                      phases=['control', 'setup', 'fetch', 'compile', 'execution', 'timeout', 'truncated', 'artifact'])
        return 0, 'control', b'', b''
    verb = args[0]
    if verb not in COMMANDS or args[:2] == ['run', '--count']:
        raise ValueError('expected one operation from blood-sandbox --json help')
    if verb in ('browser', 'scrape', 'map', 'crawl') and args[1:] not in (['--help'], ['-h']):
        return browser(args[1:], result, verb, stream)
    if verb == 'pdf' and args[1:] not in (['--help'], ['-h']):
        return read_pdf(args[1:], result)
    code, phase, out, err = invoke(args)
    if not code and phase == 'control':
        if verb == 'ls':
            result['sessions'] = out.decode().splitlines()
        elif verb == 'create' and args[1:2] == ['--name']:
            result['session'] = out.decode().strip()
    return code, phase, out, err


def failure(error):
    code = 125 if isinstance(error, OSError) else 64
    return code, 'setup', b'', (str(error) + '\n').encode('utf-8', 'replace')


def emit(result, outcome):
    code, phase, out, err = outcome
    result.update(schema=1, guestNetwork='none', ok=code == 0, phase=phase, exitCode=code,
                  timedOut=phase == 'timeout', truncated=phase == 'truncated')
    for key, data in [('stdout', out), ('stderr', err)]:
        try:
            result[key] = data.decode('utf-8')
        except UnicodeDecodeError:
            result[key] = None
            result[key + 'Base64'] = base64.b64encode(data).decode('ascii')
    print(json.dumps(result, separators=(',', ':')), flush=True)


def main():
    args = sys.argv[2:]
    if args[:1] == ['playground']:
        return playground(args[1:])
    if args[:1] == ['agent']:
        return agent(args[1:])
    machine = args[:1] == ['--json'] or args[:2] in (['help', '--json'], ['--help', '--json'])
    if machine:
        args = args[1:] if args[0] == '--json' else ['help', *args[2:]]
    result = {'schema': 1, 'guestNetwork': 'none'} if machine else {}
    try:
        code, phase, out, err = dispatch(args, result, None if machine else sys.stdout.buffer)
    except (ValueError, OSError) as e:
        code, phase, out, err = failure(e)
    if machine:
        emit(result, (code, phase, out, err))
    else:
        sys.stdout.buffer.write(out)
        sys.stderr.buffer.write(err)
        if 'assets' in result:
            stats = result['assets']
            print('Assets: {loaded} loaded, {blocked} blocked, {skipped} skipped'.format(**stats), file=sys.stderr)
        if result.get('mapFailures'):
            print(f"Map: {result['mapFailures']} page requests failed", file=sys.stderr)
        if result.get('failed'):
            print(f"Crawl: {result['failed']} of {result['count']} pages failed; see JSON Lines", file=sys.stderr)
        if code == 0:
            for path in (result.get('path'), result.get('screenshot', {}).get('path')):
                if path:
                    print('Saved ' + path, file=sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
