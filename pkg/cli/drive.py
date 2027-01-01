"""Use a web app inside its session: start it, act on its pages, report what they show."""

DRIVE_FIELDS = {
    'open': ('url',), 'click': ('target',), 'fill': ('target', 'value'), 'type': ('target', 'text'),
    'press': ('key',), 'select': ('target', 'value'), 'hover': ('target',), 'back': (), 'forward': (),
    'reload': (), 'wait': ('target',), 'expect': ('target', 'text'), 'text': (), 'eval': ('expression',),
    'snapshot': (), 'network': (),
}
DRIVE_STEPS = 64
DRIVE_STEP_MS = 3000
DRIVE_LOG = 4000

# One command, because the guest ends every process when a command returns. Each
# line on fd 3 is one request; Bloodwright answers in order. A line starts with:
#   R  run once and stop at the first failure
#   E  repeat until the page answers true (a page may still be loading)
#   W  like E, but carry on if it never does
# Every reply is one line of JSON, so page text cannot forge a line of its own.
DRIVE_GUEST = r'''
now() { read -r up _ < /proc/uptime; now=${up%.*}; }
dir=$(busybox mktemp -d /tmp/drive.XXXXXX)
sh -c "$1" > "$dir/app" 2>&1 < /dev/null &
app=$!
now; begin=$now
until busybox nc -z -w 1 127.0.0.1 "$2" 2> /dev/null; do
    now
    if ! kill -0 "$app" 2> /dev/null; then echo 'X exited'; head -c "$4" "$dir/app"; exit 0; fi
    if [ $((now - begin)) -ge 6 ]; then echo 'X silent'; head -c "$4" "$dir/app"; exit 0; fi
    sleep 0.05
done
busybox mkfifo "$dir/in" "$dir/out"
bloodwright mcp --native < "$dir/in" > "$dir/out" 2> /dev/null &
exec 3> "$dir/in" 4< "$dir/out"
trap '' PIPE
total=0
ask() {
    printf '%s\n' "$1" >&3 && IFS= read -r reply <&4 || return 1
    # Leave room under the 1 MiB output limit, which would end the session.
    if [ $((total + ${#reply})) -gt 200000 ]; then
        reply='{"result":{"isError":true,"content":[{"text":"too much output; read a smaller part of the page"}]}}'
    fi
}
printf '%s\n' "$3" > "$dir/steps"
failed=
while IFS= read -r line; do
    kind=${line%% *}; body=${line#* }
    if [ "$kind" = P ]; then ask "$body" && printf 'P %s\n' "$reply"; continue; fi
    [ -z "$failed" ] || continue
    now
    if [ $((now - begin)) -ge 10 ]; then echo 'T'; failed=1; continue; fi
    if [ "$kind" = R ]; then
        ask "$body" || { echo 'D'; failed=1; continue; }
        total=$((total + ${#reply})); printf 'R %s\n' "$reply"
        case "$reply" in *'"isError":true'*|*'"error":{'*) failed=1 ;; esac
        continue
    fi
    tries=0
    while :; do
        [ "$kind" = E ] || sleep 0.05
        ask "$body" || { echo 'D'; failed=1; break; }
        case "$reply" in *'{\"value\":true}'*) break ;; esac
        tries=$((tries + 1))
        [ "$tries" -lt 60 ] || break
        [ "$kind" = W ] || sleep 0.05
    done
    if [ "$kind" = E ] && [ -z "$failed" ]; then
        printf 'E %s\n' "$reply"
        case "$reply" in *'{\"value\":true}'*) ;; *) failed=1 ;; esac
    fi
done < "$dir/steps"
echo L
tail=$(busybox tail -c "$4" "$dir/app"); printf '%s' "$tail"
'''


def drive_url(url, base):
    from urllib.parse import urljoin, urlsplit

    if not isinstance(url, str):
        raise ValueError('open needs a url')
    url = urljoin(base, url) if base else url
    try:
        parts = urlsplit(url)
        port = parts.port or 80
    except ValueError:
        raise ValueError('invalid url: ' + url)
    if parts.scheme != 'http' or parts.hostname not in ('127.0.0.1', 'localhost') or parts.username is not None:
        raise ValueError('open accepts http://127.0.0.1:PORT/ or http://localhost:PORT/ only: '
                         'the VM has no internet access')
    if port < 1024:
        raise ValueError('open needs a port from 1024 up: the app does not run as root')
    return url, port


def drive_steps(steps):
    """Check the steps and turn them into guest request lines."""
    if not isinstance(steps, list) or not 1 <= len(steps) <= DRIVE_STEPS:
        raise ValueError(f'expected 1-{DRIVE_STEPS} steps')
    lines, base, port = [], '', None

    def call(kind, tool, **arguments):
        lines.append(f'{kind} ' + json.dumps(dict(jsonrpc='2.0', id=len(lines) + 1, method='tools/call',
                                                  params=dict(name='browser_' + tool, arguments=arguments))))

    lines.append('R ' + json.dumps(dict(jsonrpc='2.0', id=0, method='initialize', params=dict(
        protocolVersion='2025-06-18', capabilities={}, clientInfo=dict(name='blood-sandbox', version='1')))))
    for number, step in enumerate(steps, 1):
        if not isinstance(step, dict) or step.get('action') not in DRIVE_FIELDS:
            raise ValueError(f'step {number}: expected an action: ' + ', '.join(DRIVE_FIELDS))
        action = step['action']
        needed = DRIVE_FIELDS[action]
        extra = step.keys() - {'action', *needed} - ({'target'} if action in ('press', 'text') else set())
        missing = [name for name in needed if name not in step]
        if missing or extra:
            raise ValueError(f'step {number}: {action} takes ' + (', '.join(needed) or 'no fields'))
        fields = {name: value for name, value in step.items() if name != 'action'}
        if not all(isinstance(v, str) or (action == 'wait' and type(v) is int and 0 <= v <= DRIVE_STEP_MS)
                   for v in fields.values()):
            raise ValueError(f'step {number}: expected text fields')
        if action == 'open':
            fields['url'], opened = drive_url(fields['url'], base)
            if not base:
                base, port = fields['url'], opened
                fields['capture'] = True
        elif not base:
            raise ValueError('step 1: start with an open step')
        if action in ('expect', 'text') and fields.get('target', '').startswith('@'):
            raise ValueError(f'step {number}: {action} takes a CSS selector')
        if action == 'text':
            # Bloodwright waits 30 seconds for an empty element to become visible.
            target = json.dumps(fields.get('target', 'body'))
            call('R', 'eval', expression=f'(e=>e&&{{text:e.value??e.innerText??e.textContent}})'
                                         f'(document.querySelector({target}))')
            continue
        if action == 'expect':
            target, text = json.dumps(fields['target']), json.dumps(fields['text'])
            call('E', 'eval', expression=f'(e=>!e?"nothing matches":(e.value??e.innerText??e.textContent)'
                                         f'.includes({text})||(e.value??e.innerText??e.textContent).slice(0,200))'
                                         f'(document.querySelector({target}))')
            continue
        if action not in ('eval', 'snapshot', 'network'):
            fields['timeout'] = DRIVE_STEP_MS
        call('R', action, **fields)
        if action in ('click', 'press'):
            # A click can start a page load. Let it begin, then finish.
            call('W', 'eval', expression='document.readyState==="complete"')
    call('P', 'snapshot')
    call('P', 'eval', expression='({url:location.href,title:document.title})')
    call('P', 'console')
    return lines, port


def drive_reply(line):
    """Return (ok, text) from one Bloodwright reply."""
    reply = json.loads(line)
    if 'error' in reply:
        return False, str(reply['error'].get('message', 'request failed'))
    result = reply['result']
    text = ''.join(item.get('text', '') for item in result.get('content', []))
    if result.get('isError'):
        try:
            text = json.loads(text)['error']
        except (ValueError, LookupError, TypeError):
            pass
        return False, str(text)
    return True, text


def drive(session, start, steps, result):
    if not isinstance(start, str) or not start.strip() or '\0' in start:
        raise ValueError('expected a command that starts the app')
    lines, port = drive_steps(steps)
    # Stop just before the 15 second command limit, which would end the session. The
    # outer shell is needed: the first process of a command ignores a kill from inside.
    argv = ['sh', '-c', 'busybox timeout -s KILL 14 sh -c "$@"; exit $?', 'drive', DRIVE_GUEST, 'drive',
            start, str(port), '\n'.join(lines), str(DRIVE_LOG)]
    if sum(len(arg.encode()) + 1 for arg in argv) > 16384:
        raise ValueError('too many steps for one command; split them')
    status, phase, out, err = invoke(['exec', session, '--', *argv], b'')
    if phase != 'execution':
        return status, phase, out, err
    try:
        return drive_report(steps, status, out.decode('utf-8', 'replace'), err, result)
    except (ValueError, LookupError, TypeError, AttributeError, RecursionError):
        return 125, 'artifact', b'', b'invalid browser output\n'


def drive_report(steps, status, out, err, result):
    head, mark, log = out.partition('\nL\n')
    rows = head.split('\n')
    if rows[0].startswith('X '):
        why = 'exited before it' if rows[0] == 'X exited' else 'did not start in time: nothing'
        return 1, 'execution', b'', f'app {why} listened on that port\n{out[len(rows[0]) + 1:]}\n'.encode()
    if status == 127 and not mark:
        return status, 'execution', b'', err or b'create the session with --browser\n'
    replies = [row for row in rows if row[:2] in ('R ', 'E ')][1:]
    done, problem = [], ''
    for number, (step, row) in enumerate(zip(steps, replies), 1):
        ok, text = drive_reply(row[2:])
        action, record = step['action'], dict(step)
        if action == 'expect':
            seen = json.loads(text).get('value') if ok else text
            ok = seen is True
            text = '' if ok else f"expected {step['text']!r}, found {seen!r}"
        elif ok and action == 'text':
            found = json.loads(text).get('value')
            ok, text = (True, found['text']) if found else (False, 'nothing matches')
        elif ok and action in ('eval', 'network', 'select'):
            data = json.loads(text)
            text = json.dumps(data.get({'eval': 'value', 'network': 'requests', 'select': 'values'}[action]),
                              ensure_ascii=False)
        elif ok and action != 'snapshot':
            text = ''
        record.update(ok=ok, **({'output' if ok else 'error': text} if text else {}))
        done.append(record)
        if not ok:
            problem = f'step {number} {action}: {text}'
            break
    if not problem and len(done) < len(steps):
        problem = f'step {len(done) + 1} {steps[len(done)]["action"]}: ' + (
            'no time left; commands stop after 15 seconds' if 'T' in rows or not mark else 'the browser stopped')
    page = [drive_reply(row[2:]) for row in rows if row.startswith('P ')]
    text = []
    for number, record in enumerate(done, 1):
        words = [str(record[k]) for k in ('url', 'target', 'key', 'value', 'text', 'expression') if k in record]
        text.append(f"{number}. {'ok' if record['ok'] else 'FAILED'} {record['action']} {' '.join(words)}".rstrip())
        if record.get('output'):
            text.append(record['output'])
    if len(page) == 3 and page[1][0] and page[2][0]:
        where, console = json.loads(page[1][1])['value'], json.loads(page[2][1])['messages']
        errors = [m['text'] for m in console if m.get('level') == 'error'][:20]
        result.update(url=where['url'], title=where['title'], consoleErrors=errors)
        if page[0][0]:
            result['page'] = page[0][1]
        text += ['', f"{where['title'] or 'Untitled'} {where['url']}", page[0][1]]
        text += ['Console error: ' + e for e in errors]
    result.update(steps=done)
    if problem:
        problem += '\n' + (f'App output:\n{log}\n' if log.strip() else '')
    return int(bool(problem)), 'execution', ('\n'.join(text) + '\n').encode(), problem.encode()


def drive_command(args, result):
    import argparse

    class Options(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError('invalid arguments; see blood-sandbox help drive')

    parser = Options(add_help=False, allow_abbrev=False)
    parser.add_argument('source')
    parser.add_argument('--session', required=True)
    parser.add_argument('--start', required=True)
    opt = parser.parse_args(args)
    if opt.source == '-':
        data = sys.stdin.buffer.read(65537)
    else:
        with open(opt.source, 'rb') as file:
            data = file.read(65537)
    if len(data) > 65536:
        raise ValueError('steps exceed 64 KiB')
    try:
        steps = json.loads(data.decode())
    except (ValueError, RecursionError):
        raise ValueError('expected a JSON list of steps')
    return drive(opt.session, opt.start, steps, result)
