"""Sequential JSON Lines operations confined to one automatically owned VM."""

OPERATIONS = {
    'exec': {'argv': ['id', '-u']},
    'run': {'language': 'python', 'source': 'print(42)'},
    'write': {'name': 'page.html', 'text': '<h1>42</h1>'},
    'read': {'name': 'page.html'},
    'browser': {'action': 'markdown', 'name': 'page.html'},
    'drive': {'start': 'python3 app.py', 'steps': [{'action': 'open', 'url': 'http://127.0.0.1:8000/'},
                                                   {'action': 'click', 'target': 'button'},
                                                   {'action': 'expect', 'target': '#status', 'text': 'Saved'}]},
}


def operation(vm, request, result):
    # No arbitrary host CLI forwarding. In particular, requests cannot select
    # other sessions, open host files, import URLs or save to host paths.
    if not isinstance(request, dict) or not isinstance(request.get('op'), str):
        raise ValueError('expected an object with op')
    op = request.pop('op')
    if op not in OPERATIONS or request.keys() != OPERATIONS[op].keys():
        raise ValueError('unknown operation or fields; see --json help')
    if op == 'exec':
        argv = request['argv']
        if (not isinstance(argv, list) or not 1 <= len(argv) <= 64 or
                not all(isinstance(s, str) for s in argv) or
                sum(len(s.encode()) + 1 for s in argv) > 16384):
            raise ValueError('expected 1-64 arguments within 16384 bytes')
        return invoke(['exec', vm, '--', *argv], b'')
    if op == 'drive':
        return drive(vm, request['start'], request['steps'], result)
    if not all(isinstance(s, str) for s in request.values()):
        raise ValueError('expected string fields')
    if op == 'run':
        return invoke(['exec', vm, '--lang', request['language'], '-'], request['source'].encode())
    name = request['name']
    if op == 'browser':
        if request['action'] not in ('screenshot', 'markdown') or not name or name.startswith('-'):
            raise ValueError('expected screenshot or markdown and a workspace filename')
        return browser([request['action'], '--session', vm, '--file', name], result)
    return invoke([op, vm, name], request.get('text', '').encode())


def agent(options):
    import signal

    def stop(sig, _frame):
        raise SystemExit(128 + sig)

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    vm = 'agent-' + os.urandom(12).hex()
    started = invoke(['create', '--name', vm, *options], b'')
    if started[0] or started[2] != (vm + '\n').encode():
        emit({}, (started[0] or 64, 'setup', b'', started[3] or b'invalid agent options\n'))
        return started[0] or 64
    try:
        # No greeting: exactly one response per input line, in order.
        while True:
            line = sys.stdin.buffer.readline(131073)
            if not line:
                break
            if len(line) > 131072:
                emit({}, (64, 'setup', b'', b'request exceeds 128 KiB\n'))
                return 64
            result = {}
            try:
                outcome = operation(vm, json.loads(line.decode()), result)
            except (ValueError, OSError, RecursionError) as e:
                outcome = failure(e)
            emit(result, outcome)
            if outcome[1] in ('timeout', 'truncated') or (outcome[1] == 'setup' and outcome[0] == 125):
                return outcome[0]
    finally:
        stopped = invoke(['destroy', vm], b'')
        if stopped[0]:
            print('agent: check cleanup with blood-sandbox ls', file=sys.stderr)
    return stopped[0]
