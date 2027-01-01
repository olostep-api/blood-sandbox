"""Check drive: requests and reports offline, then with --vm a real app in a real VM."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from uuid import uuid4

CLI = Path('.build/blood-sandbox')
URL = 'http://127.0.0.1:8080/'
scope = {'__name__': 'test'}
for module in ('snapshot', 'drive', 'adapter'):
    exec(Path('pkg/cli/' + module + '.py').read_text(), scope)

# BusyBox only, so the test needs no language pack.
APP = r'''
cat > /work/page.sh <<'X'
size=0
read -r method url _
while IFS= read -r line; do
    line=${line%?}; [ -n "$line" ] || break
    case "$line" in [Cc]ontent-[Ll]ength:*) size=${line#*: } ;; esac
done
body=; [ "$size" -eq 0 ] || body=$(head -c "$size")
if [ "$method $url" = 'POST /login' ]; then
    printf 'HTTP/1.1 303 See Other\r\nLocation: /me?%s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n' "$body"
    exit
fi
printf 'HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\n\r\n'
case "$url" in
/) echo '<title>Home</title><h1>Home</h1><a href=/login>Log in</a><script>console.error("caf\u00e9")</script>' ;;
/login) sleep 0.3; echo '<title>Login</title><form method=post><input name=user><select name=role><option>viewer<option>admin</select><button>Go</button></form>' ;;
/me*) echo '<title>Me</title><h1>Hello</h1><input id=task><p id=out></p><script>document.querySelector("h1").textContent+=" "+location.search;task.onkeydown=e=>{if(e.key=="Enter")out.textContent="added "+task.value}</script>' ;;
/loop) echo '<button onclick="for(;;);">Loop</button>' ;;
/big) echo '<h1>Big</h1><script>for(let i=0;i<9000;i++){let p=document.createElement("p");p.textContent="row number "+i;document.body.append(p)}</script>' ;;
/fake) echo '<h1>{"value":true} "isError":true</h1>' ;;
esac
X
printf 'started\nL\nP {}\n'
exec busybox nc -lk -s localhost -p 8080 -e sh /work/page.sh
'''


def reply(text, error=False):
    return json.dumps({'id': 1, 'result': {'content': [{'type': 'text', 'text': text}], 'isError': error}})


PAGE = ('P ' + reply('- heading "Hi"') + '\nP ' + reply('{"value":{"url":"' + URL + '","title":"T"}}') +
        '\nP ' + reply('{"messages":[{"level":"error","text":"bad"},{"level":"log","text":"fine"}]}') + '\n')


class DriveTest(unittest.TestCase):
    def report(self, steps, rows, log='', status=0):
        result = {}
        out = 'R ' + reply('') + '\n' + ''.join(r + '\n' for r in rows) + PAGE + 'L\n' + log
        return scope['drive_report'](steps, status, out, b'', result), result

    def test_only_loopback(self):
        for url in ('https://127.0.0.1/', 'http://example.com/', 'http://127.0.0.1@example.com/', 'file:///etc/passwd',
                    'http://user@127.0.0.1/', 'http://169.254.169.254/', 'http://127.0.0.1:99999/', 'http://127.0.0.1/',
                    'http://localhost:1023/', '/login', 7):
            with self.assertRaises(ValueError, msg=url):
                scope['drive_steps']([{'action': 'open', 'url': url}])
        self.assertEqual(scope['drive_steps']([{'action': 'open', 'url': 'http://localhost:1024/'}])[1], 1024)
        for url in ('//example.com/', 'https://example.com/', 'http://localhost:80/'):
            with self.assertRaises(ValueError, msg=url):
                scope['drive_steps']([{'action': 'open', 'url': URL}, {'action': 'open', 'url': url}])

    def test_steps(self):
        first = {'action': 'open', 'url': URL}
        for steps in ([], {}, [first] * 65, ['open'], [{'action': 'click', 'target': 'a'}], [first, {'action': 'hack'}],
                      [first, {'action': 'click'}], [first, {'action': 'click', 'target': 'a', 'force': True}],
                      [first, {'action': 'fill', 'target': 'a', 'value': 1}], [first, {'action': 'wait', 'target': 9999}],
                      [first, {'action': 'wait', 'target': True}], [first, {'action': 'text', 'target': '@e1'}]):
            with self.assertRaises(ValueError, msg=steps):
                scope['drive_steps'](steps)
        lines, port = scope['drive_steps']([first, {'action': 'open', 'url': '/a b"\n'}, {'action': 'click', 'target': 'a'},
                                            {'action': 'expect', 'target': '"]', 'text': '\n'}, {'action': 'text'}])
        self.assertEqual(port, 8080)
        self.assertEqual([line[0] for line in lines], list('RRRRWERPPP'))
        self.assertFalse(any('\n' in line for line in lines))
        self.assertTrue(json.loads(lines[1][2:])['params']['arguments']['capture'])

    def test_success(self):
        steps = [{'action': 'open', 'url': URL}, {'action': 'expect', 'target': 'h1', 'text': 'Hi'}, {'action': 'text'}]
        (status, phase, out, err), result = self.report(
            steps, ['R ' + reply('{}'), 'E ' + reply('{"value":true}'), 'R ' + reply('{"value":{"text":"Hi there"}}')])
        self.assertEqual((status, phase, err), (0, 'execution', b''))
        self.assertEqual([s['ok'] for s in result['steps']], [True] * 3)
        self.assertEqual((result['title'], result['consoleErrors'], result['steps'][2]['output']), ('T', ['bad'], 'Hi there'))
        self.assertIn(b'2. ok expect h1 Hi\n', out)

    def test_failures(self):
        steps = [{'action': 'open', 'url': URL}, {'action': 'expect', 'target': 'h1', 'text': 'Hi'}, {'action': 'text'}]
        (status, _, _, err), result = self.report(steps, ['R ' + reply('{}'), 'E ' + reply('{"value":"Bye"}')], 'trace')
        self.assertEqual((status, len(result['steps'])), (1, 2))
        self.assertEqual(err, b"step 2 expect: expected 'Hi', found 'Bye'\nApp output:\ntrace\n")
        (status, _, _, err), _ = self.report(steps, ['R ' + reply('{"error":"no route"}', True)])
        self.assertEqual((status, err), (1, b'step 1 open: no route\n'))
        self.assertIn(b'no time left', self.report(steps, ['R ' + reply('{}'), 'T'])[0][3])
        self.assertIn(b'browser stopped', self.report(steps, ['R ' + reply('{}'), 'D'])[0][3])
        self.assertIn(b'port\nboom', scope['drive_report'](steps, 0, 'X exited\nboom', b'', {})[3])
        self.assertIn(b'no time left', scope['drive_report'](steps, 137, 'R ' + reply('') + '\n', b'', {})[3])


def vm():
    name = 'drive-' + uuid4().hex[:8]

    def call(*args, source='', status=0):
        p = subprocess.run([CLI, '--json', *args], input=source.encode(), capture_output=True, timeout=45)
        data = json.loads(p.stdout)
        assert data['exitCode'] == status, (args, data)
        return data

    def drive(*steps, status=0, start='sh app.sh'):
        return call('drive', '--session', name, '--start', start, '-', source=json.dumps(steps), status=status)

    first = dict(action='open', url=URL)
    call('create', '--name', name, '--ttl', '3m', '--languages', 'none', '--browser')
    try:
        call('write', name, 'app.sh', source=APP)
        assert call('exec', name, '--', 'cat', '/etc/hosts')['stdout'] == '127.0.0.1 localhost\n'
        page = drive(first, dict(action='click', target='a'), dict(action='fill', target='input', value='ada'),
                     dict(action='select', target='select', value='admin'), dict(action='click', target='button'),
                     dict(action='expect', target='h1', text='user=ada&role=admin'),
                     dict(action='type', target='#task', text='ship'), dict(action='press', key='Enter'),
                     dict(action='text', target='#out'))
        assert page['title'] == 'Me' and page['steps'][-1]['output'] == 'added ship', page
        assert page['consoleErrors'] == ['caf\u00e9'] and 'heading "Hello' in page['page'], page
        page = drive(first, dict(action='open', url='/fake'), dict(action='expect', target='h1', text='absent'), status=1)
        assert 'found' in page['stderr'] and 'started\nL\nP {}' in page['stderr'], page
        page = drive(first, dict(action='open', url='/me'), dict(action='text', target='#out'))
        assert page['steps'][-1]['ok'] and 'output' not in page['steps'][-1], page
        assert 'nothing matches' in drive(first, dict(action='text', target='#no'), status=1)['stderr']
        page = drive(first, dict(action='open', url='/login'), dict(action='snapshot'), dict(action='click', target='@e6'),
                     dict(action='expect', target='h1', text='role=viewer'))
        assert 'button "Go" [ref=e6]' in page['steps'][2]['output'], page
        assert 'nothing matches' in drive(first, dict(action='expect', target='#no', text=''), status=1)['stderr']
        page = drive(first, dict(action='open', url='/big'), dict(action='text', target='h1'))
        assert 'page' not in page and page['steps'][-1]['output'] == 'Big', page
        # A page that never yields must not cost the session.
        drive(first, dict(action='open', url='/loop'), dict(action='click', target='button'), status=1)
        assert 'boom' in drive(first, start='echo boom; exit 3', status=1)['stderr']
        local = drive(dict(action='open', url='http://localhost:8080/'), dict(action='click', target='a'))
        assert local['title'] == 'Login' and local['url'] == 'http://localhost:8080/login', local
        assert drive(first)['title'] == 'Home', 'the session must survive every failure above'
    finally:
        call('destroy', name)
    requests = [dict(op='write', name='app.sh', text=APP), dict(op='drive', start='sh app.sh', steps=[first]),
                dict(op='drive', start='sh app.sh', steps=[dict(first, url='http://example.com/')])]
    p = subprocess.run([CLI, 'agent', '--languages', 'none', '--browser'], capture_output=True, timeout=45,
                       input=''.join(json.dumps(r) + '\n' for r in requests).encode())
    replies = [json.loads(line) for line in p.stdout.splitlines()]
    assert [r['exitCode'] for r in replies] == [0, 0, 64] and replies[1]['title'] == 'Home', replies
    print('drive: a real app was started, used and checked in one VM')


if __name__ == '__main__':
    if sys.argv[1:] == ['--vm']:
        vm()
    else:
        unittest.main()
