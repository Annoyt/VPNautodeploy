"""scripts/deploy_to_entry.sh over a link that drops (2026-12-24).

A NEW ssh connection to entry hangs or is closed about every second time, an
open one holds. The script used to build the image from whatever rsync had
delivered before a cut, and ran the rebuild inside the ssh session, where a
cut could stop it between removing the old container and starting the new one.

The script runs for real from a throwaway git checkout, and what it runs on
entry runs for real too, in a directory that stands for entry: the shell
commands, setsid, flock, tail and deploy_entry_bot.sh. ``ssh`` is a fake that
cuts the link where a test says and does to the remote command what sshd does:
it is not killed, it loses its output and fails at its next write. ``rsync``
copies through that ssh; ``docker`` and ``curl`` answer for entry's. Nothing
reaches a server. How the fake behaves was checked against a real ssh, sshd
and rsync over a proxy that drops connections.
"""

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]

FAKE_SSH = r'''#!/usr/bin/env python3
import json, os, re, shutil, signal, subprocess, sys, threading, time
from pathlib import Path


def interrupted(*_):
    """ssh takes the signal for itself and then exits as after a cut."""
    time.sleep(0.2)                             # the rest of the pipeline is dead by now
    os._exit(255)


for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
    signal.signal(s, interrupted)
st, entry = Path(os.environ['FAKE_STATE']), os.environ['FAKE_ENTRY']
plan = json.loads((st / 'plan.json').read_text())
args, opts, flags, ask = sys.argv[1:], {}, '', None
while args[0].startswith('-'):
    a = args.pop(0)
    if a == '-o':
        key, _, value = args.pop(0).partition('=')
        opts.setdefault(key, value)             # ssh keeps the first value it reads
    elif a == '-O':
        ask = args.pop(0)
    else:
        flags += a[1:]
assert args[0] == 'entry', args
cmd = ' '.join(args[1:])
sock = Path(opts.get('ControlPath', '/nonexistent/socket'))
remote = None


def lines(name):
    return (st / name).read_text().splitlines() if (st / name).exists() else []


def log(name, line):
    with open(st / name, 'a') as f:
        f.write(line.replace('\n', ' ') + '\n')


def lose(message):
    print(message, file=sys.stderr, flush=True)
    sys.exit(255)


def hang(why):
    """Real ssh would sit here until somebody presses Ctrl-C."""
    log('hung.log', why)
    lose('fake ssh: hangs for ever: ' + why)


def alive():
    return sock.exists() and sock.read_text().startswith('alive')


def close():
    sock.unlink()
    (st / 'open').unlink()


def dial():
    """A new connection: the plan's next fate."""
    fate = (plan['dials'][len(lines('dials.log')):] or [plan['then']])[0]
    log('dials.log', fate)
    if fate == 'hang':
        if 'FAKE_LIMIT' not in os.environ:
            hang('a dial with no time limit')
        sys.exit(124)                           # what timeout(1) makes of it
    if fate == 'slow':
        log('slow.log', str(os.getpid()))
        time.sleep(40)                          # and then it does connect
    if fate == 'hostkey' and opts.get('BatchMode') != 'yes':
        hang('a question about the host key')
    if fate == 'jump' and opts.get('ControlPersist') != 'no':
        fate = 'mute'                           # ssh sends its words to /dev/null then
    if fate not in ('ok', 'slow'):
        lose({'close': 'kex_exchange_identification: Connection closed by remote host',
              'denied': 'root@entry: Permission denied (publickey).',
              'jump': 'root@jump: Permission denied (publickey).\n'
                      'Connection closed by UNKNOWN port 65535',
              'mute': 'Connection closed by UNKNOWN port 65535',
              'hostkey': 'Host key verification failed.',
              'toomany': 'Received disconnect from 192.0.2.9 port 22:2: Too many authentication '
                         'failures'}[fate])


def cut():
    """The link is gone, and the connection with it; the remote command stays."""
    if alive() and 'ServerAliveInterval' not in sock.read_text():
        hang('a dead link nobody asks about')
    if alive():
        close()
        if plan['stale']:
            sock.write_text('dead')
    if remote:
        remote.stdout.close()
    if plan['reboot']:
        for pid in Path(entry, 'run').glob('*/pid'):
            os.killpg(int(pid.read_text()), signal.SIGKILL)
        if plan['reboot'] == 'reboot':
            shutil.rmtree(entry + '/run')
            os.mkdir(entry + '/run')
    (st / 'go').touch()
    lose('Connection to entry closed by remote host.')


if ask:
    if not alive():
        lose('Control socket connect: No such file or directory')
    log('control.log', ask)
    if ask == 'exit' or len(lines('control.log')) == plan['dies_after_check']:
        close()
    sys.exit(0)
if 'N' in flags:
    dial()
    if sock.exists():
        print('ControlSocket already exists, disabling multiplexing', file=sys.stderr)
    else:
        sock.write_text('alive ' + ' '.join(opts))
        (st / 'open').touch()
    sys.exit(0)
if not alive():
    if opts.get('ProxyCommand') == 'false':
        lose('Connection closed by UNKNOWN port 65535')
    dial()                                      # a connection of its own
log('commands.log', cmd)

# The first cut meant for this command: 'before' it runs, 'after' it has run
# (the answer is lost), after 'N files' of rsync, or right after a text of its
# output, wherever that text shows up.
where = None
for i, (match, at) in enumerate(plan['cuts']):
    if re.search(match, cmd) and not (st / f'cut-{i}').exists():
        where, spent = at, st / f'cut-{i}'
        break
if where == 'before':
    spent.touch()
    cut()
if cmd.startswith('rsync --server '):
    root, *paths = cmd.split()[2:]
    checkout, files = Path(os.environ['CHECKOUT']), []
    for p in paths:
        found = [checkout / p] if (checkout / p).is_file() else (checkout / p).rglob('*')
        files += sorted(f for f in found if f.is_file() and f not in files)
    for n, f in enumerate(files):
        if where == f'{n} files':
            spent.touch()
            cut()
        rel = f.relative_to(checkout)
        Path(entry + root, rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, entry + root + str(rel))
        print(rel, flush=True)
    sys.exit(0)

here = re.sub(r'/opt/vpn-bot\b|/run/', lambda m: entry + m.group(), cmd)
remote = subprocess.Popen(['sh', '-c', here], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True,
                          env={**os.environ, 'PATH': os.environ['ENTRY_PATH']})
complaints = threading.Thread(target=lambda: [os.write(2, line) for line in remote.stderr], daemon=True)
complaints.start()
if where == 'after':
    remote.stdout.read()
    remote.wait()
    spent.touch()
    cut()
seen, sent = b'', 0
while True:
    at = -1 if where is None else seen.find(where.encode())
    if at >= 0:
        os.write(1, seen[sent:at + len(where.encode())])
        spent.touch()
        cut()
    os.write(1, seen[sent:])
    sent = len(seen)
    chunk = os.read(remote.stdout.fileno(), 65536)
    if not chunk:
        break
    seen += chunk
rc = remote.wait()
complaints.join()                               # sshd too waits for whoever holds the output
try:
    # What a command leaves behind in its session dies with the terminal, if
    # the operator's config asks for one (RequestTTY).
    os.killpg(remote.pid, signal.SIGHUP)
except ProcessLookupError:
    pass
sys.exit(rc if rc >= 0 else 255)
'''

FAKE_RSYNC = r'''#!/usr/bin/env python3
import json, os, shlex, subprocess, sys
from pathlib import Path

st = Path(os.environ['FAKE_STATE'])
plan = json.loads((st / 'plan.json').read_text())
with open(st / 'rsync.log', 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\n')
args, rsh = sys.argv[1:], ['ssh']
if '-e' in args:
    i = args.index('-e')
    rsh = shlex.split(args[i + 1])
    del args[i:i + 2]
*paths, target = [a for a in args if not a.startswith('-')]
host, _, root = target.partition(':')
p = subprocess.run([*rsh, host, 'rsync', '--server', root, *paths], stdout=subprocess.PIPE, text=True)
print('.d..t...... bot/')
for name in p.stdout.splitlines():
    print('<f+++++++++ ' + name)
sys.stdout.flush()
code = plan['rsync_cut'] if p.returncode == 255 else plan['rsync_error'] or p.returncode
if code:
    print(f'rsync error: code {code}', file=sys.stderr)
sys.exit(code)
'''

# `compose up` takes the old container away before the new one is there, as
# the real one does.
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path

st, entry = Path(os.environ['FAKE_STATE']), Path(os.environ['FAKE_ENTRY'])
plan = json.loads((st / 'plan.json').read_text())
what = ' '.join(sys.argv[1:])
image, container = entry / 'image', entry / 'container'


def log(line):
    with open(st / 'docker.log', 'a') as f:
        f.write(line + '\n')


def say(line):
    print(line, flush=True)
    if plan['hold'] and plan['hold'] in line:
        for _ in range(1200):
            if (st / 'go').exists():
                return
            time.sleep(0.05)
        sys.exit('fake docker: nobody let it go on')


log(what)
if what == 'compose build vpn-bot':
    version = Path('bot/version.txt').read_text().strip()
    for n in (1, 2, 3):
        say(f'#{n} building')
    if plan['build_rc']:
        print('failed to solve: a layer', file=sys.stderr)
        sys.exit(plan['build_rc'])
    image.write_text(version)
    say('vpn-bot  Built')
elif what == 'compose up -d --no-deps vpn-bot':
    say('Container vpn-bot  Recreate')
    container.unlink(missing_ok=True)
    say('Container vpn-bot  Recreated')
    say('Container vpn-bot  Starting')
    container.write_text(image.read_text())
    say('Container vpn-bot  Started')
elif what.startswith('inspect '):
    if not container.exists():
        sys.exit(1)
    print('healthy')
elif what.endswith('hop_tls.py check'):
    print(json.dumps(plan['hop']))
    sys.exit(1 if plan['hop']['state'] == 'fail' else 0)
elif what.endswith('verify_panel_client_fields.py'):
    print(plan['audit'])
    sys.exit(plan['audit_rc'])
else:
    sys.exit(f'fake docker: unexpected {what}')
log('end of ' + what)
'''

FAKE_CURL = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

plan = json.loads(Path(os.environ['FAKE_STATE'], 'plan.json').read_text())
container = Path(os.environ['FAKE_ENTRY'], 'container')
if sys.argv[-1] != 'http://127.0.0.1:8080/health':
    sys.exit(f'fake curl: unexpected {sys.argv[1:]}')
if not container.exists() or not plan['status']:
    sys.exit(7)                                 # connection refused
print(json.dumps({'status': plan['status'], 'service': 'vpn-bot',
                  'version': plan['serves'] or container.read_text()}))
'''

# The deploy's own pauses and limits cost the tests nothing; a dial that has a
# limit says so to the fake ssh, and timeout(1) takes it out of the terminal's
# process group. entry's tail looks after its --pid more often.
FAKE_TIMEOUT = '#!/bin/sh\nexport FAKE_LIMIT="$1"\nshift\nexec setsid "$@"\n'
FAKE_SLEEP = '#!/bin/sh\nexit 0\n'
QUICK_TAIL = '#!/bin/sh\nexec {tail} -s 0.05 "$@"\n'

CLEAN = {
    'dials': [], 'then': 'ok',        # the fate of each new connection, and of the rest
    'dies_after_check': 0,            # the connection goes right after this good -O check
    'cuts': [], 'stale': False, 'reboot': None,
    'rsync_cut': 12, 'rsync_error': 0,
    'hold': None,                     # docker stops after this text until the cut (or `go`)
    'build_rc': 0,
    'status': 'healthy', 'serves': None,
    'hop': {'state': 'off', 'reason': 'no certificate'},
    'audit': 'OK: 376 client records on 4 inbounds', 'audit_rc': 0,
}

# What deploy_entry_bot.sh prints over the fake docker.
REBUILD = '''==> Building vpn-bot image
#1 building
#2 building
#3 building
vpn-bot  Built
==> Starting vpn-bot (--no-deps: 3x-ui is never touched by this script)
Container vpn-bot  Recreate
Container vpn-bot  Recreated
Container vpn-bot  Starting
Container vpn-bot  Started
==> Waiting for health
  check 1: healthy
==> vpn-bot is healthy
'''


class Stand:
    """A checkout, the directory that stands for entry, and the link."""

    def __init__(self, root):
        self.co, self.entry, self.state, self.tmp = (
            root / d for d in ('checkout', 'entry', 'state', 'tmp'))
        client_bin, entry_bin = root / 'bin', root / 'entry-bin'
        for d in (self.co / 'bot', self.co / 'scripts', self.co / 'systemd', self.entry / 'run',
                  self.entry / 'opt' / 'vpn-bot' / 'bot', self.state, self.tmp, client_bin, entry_bin):
            d.mkdir(parents=True)
        for d, name, body in ((client_bin, 'ssh', FAKE_SSH), (client_bin, 'rsync', FAKE_RSYNC),
                              (client_bin, 'timeout', FAKE_TIMEOUT), (client_bin, 'sleep', FAKE_SLEEP),
                              (entry_bin, 'docker', FAKE_DOCKER), (entry_bin, 'curl', FAKE_CURL),
                              (entry_bin, 'tail', QUICK_TAIL.format(tail=shutil.which('tail')))):
            (d / name).write_text(body)
            (d / name).chmod(0o755)
        # what the last deploy left on entry
        (self.entry / 'container').write_text('old 2026-12-01T00:00:00Z')
        (self.entry / 'opt/vpn-bot/bot/version.txt').write_text('old 2026-12-01T00:00:00Z\n')
        for d in (self.co, self.entry / 'opt' / 'vpn-bot'):
            (d / 'scripts').mkdir(exist_ok=True)
            shutil.copy(REPO / 'scripts' / 'deploy_entry_bot.sh', d / 'scripts')
        shutil.copy(REPO / 'scripts' / 'deploy_to_entry.sh', self.co / 'scripts')
        (self.co / 'bot' / 'x.py').write_text('x = 1\n')
        (self.co / 'systemd' / 'x.service').write_text('[Service]\n')
        (self.co / '.gitignore').write_text('bot/version.txt\n')
        self.git('init', '-q')
        self.commit()
        path = os.environ['PATH']
        self.env = {**os.environ, 'PATH': f'{client_bin}:{path}', 'ENTRY_PATH': f'{entry_bin}:{path}',
                    'FAKE_STATE': str(self.state), 'FAKE_ENTRY': str(self.entry),
                    'CHECKOUT': str(self.co), 'TMPDIR': str(self.tmp)}

    def git(self, *args):
        subprocess.run(['git', '-C', str(self.co), '-c', 'user.name=t', '-c', 'user.email=t@t',
                        *args], check=True)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-q', '--allow-empty', '-m', 'a commit')

    def start(self, *args, **plan):
        assert not set(plan) - set(CLEAN), plan
        (self.state / 'plan.json').write_text(json.dumps({**CLEAN, **plan}))
        return subprocess.Popen(
            ['bash', str(self.co / 'scripts' / 'deploy_to_entry.sh'), *args], env=self.env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))

    def finish(self, p):
        try:
            out, err = p.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            out, err = p.communicate()
            pytest.fail(f'the deploy hangs\n--- stdout\n{out}\n--- stderr\n{err}')
        return SimpleNamespace(rc=p.returncode, out=out, err=err)

    def run(self, *args, **plan):
        return self.finish(self.start(*args, **plan))

    def log(self, name):
        f = self.state / name
        return f.read_text().splitlines() if f.exists() else []

    def ran(self, text):
        """How many times a command with this text reached entry."""
        return sum(text in c for c in self.log('commands.log'))

    def docker(self, what):
        return self.log('docker.log').count(what)

    def go(self):
        (self.state / 'go').touch()

    def settle(self):
        """Wait for a rebuild that outlived its deploy."""
        for f in (self.entry / 'run').glob('*/pid'):
            for _ in range(1200):
                if not alive(int(f.read_text())):
                    break
                time.sleep(0.05)

    @property
    def stamp(self):
        return (self.co / 'bot' / 'version.txt').read_text().strip()

    @property
    def container(self):
        f = self.entry / 'container'
        return f.read_text() if f.exists() else None

    @property
    def jobs(self):
        """What the rebuilds left in entry's /run."""
        return sorted((self.entry / 'run').glob('vpn-bot-deploy.*/'))

    def went_live(self, r, dials=None):
        """A deploy that passed: the new version, one rebuild, nothing left behind."""
        assert self.container == self.stamp, r.out + r.err
        assert r.rc == 0 and 'is live' in r.out, r.out + r.err
        assert (self.docker(BUILD), self.docker(UP)) == (1, 1)
        assert self.log('hung.log') == []
        if dials is not None:
            assert len(self.log('dials.log')) == dials
        assert self.jobs == []
        self.left_nothing_here()

    def left_nothing_here(self):
        assert list(self.tmp.iterdir()) == []
        assert not (self.state / 'open').exists()   # nor a connection in the background


BUILD, UP = 'compose build vpn-bot', 'compose up -d --no-deps vpn-bot'


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.fixture
def stand(tmp_path):
    for tool in ('git', 'setsid', 'flock', 'tail'):
        if shutil.which(tool) is None:
            pytest.skip(f'{tool} is not installed')
    s = Stand(tmp_path)
    yield s
    s.go()
    s.settle()


def rebuild_output(r):
    return r.out.split('==> Remote rebuild (--no-deps)\n')[1].split('==> Smoke: /health')[0]


def read_until(p, line):
    """Read the deploy's output as it comes, up to a line."""
    out = ''
    for got in p.stdout:
        out += got
        if got.rstrip('\n') == line:
            return out
    pytest.fail(f'{line!r} was never shown\n{out}\n{p.stderr.read()}')


# ----------------------------------------------------------- the connection ---

class TestOneConnection:

    def test_it_carries_the_whole_deploy_and_is_closed(self, stand):
        r = stand.run()
        stand.went_live(r, dials=1)
        assert rebuild_output(r) == REBUILD
        assert r.err == ''

    def test_the_first_ones_may_die(self, stand):
        r = stand.run(dials=['hang', 'close', 'hang', 'close'])
        stand.went_live(r, dials=5)

    def test_a_dead_link_leaves_everything_as_it_was(self, stand):
        r = stand.run(then='close')
        assert r.rc != 0
        assert 3 <= len(stand.log('dials.log')) <= 20      # it gives up
        assert stand.log('commands.log') == stand.log('docker.log') == []
        assert 'Connection closed by remote host' in r.err
        assert 'Nothing was rebuilt' in r.err
        stand.left_nothing_here()

    @pytest.mark.parametrize('fate, why', [
        ('denied', 'root@entry: Permission denied'),
        ('jump', 'root@jump: Permission denied'),          # a host on the way to entry
        ('hostkey', 'Host key verification failed'),
        ('toomany', 'Too many authentication failures'),
    ])
    def test_a_refusal_is_not_asked_again(self, stand, fate, why):
        # sshd counts refused logins: a dozen of them bans the address
        r = stand.run(then=fate)
        assert r.rc != 0
        assert stand.log('dials.log') == [fate] and stand.log('hung.log') == []
        assert why in r.err and 'Nothing was rebuilt' in r.err
        assert stand.log('docker.log') == []

    def test_a_command_never_dials_by_itself(self, stand):
        # The connection dies between the check and the command: a command that
        # quietly opened one of its own would have no time limit there.
        r = stand.run(dies_after_check=2, dials=['ok', 'hang'])
        stand.went_live(r, dials=3)

    @pytest.mark.parametrize('kill, sig', [(os.killpg, signal.SIGINT), (os.kill, signal.SIGTERM)])
    def test_an_interrupted_dial_opens_nothing_later(self, stand, kill, sig):
        p = stand.start(dials=['slow'])
        for _ in range(600):
            if stand.log('slow.log'):
                break
            time.sleep(0.05)
        [dialler] = stand.log('slow.log')
        kill(p.pid, sig)
        p.wait(timeout=20)                                 # not when the dial is over
        r = stand.finish(p)
        assert r.rc != 0 and 'Nothing was rebuilt' in r.err
        for _ in range(200):
            if not alive(int(dialler)):
                break
            time.sleep(0.05)
        assert not alive(int(dialler))
        stand.left_nothing_here()

    def test_a_socket_left_by_a_dead_connection_is_no_obstacle(self, stand):
        r = stand.run(cuts=[['', '#2 building']], hold='#2 building', stale=True)
        stand.went_live(r, dials=2)


# ---------------------------------------------------------------- the files ---

class TestFiles:

    @pytest.mark.parametrize('code', [10, 12, 30, 35, 255])
    def test_a_cut_transfer_is_finished_first(self, stand, code):
        # The stamp goes first here, as it may in life: /health alone would
        # call a deploy without the code a good one.
        r = stand.run(cuts=[['rsync', '1 files']], rsync_cut=code)
        there = stand.entry / 'opt/vpn-bot'
        assert (there / 'bot/version.txt').read_text().strip() == stand.stamp
        for f in ('bot/x.py', 'scripts/deploy_to_entry.sh', 'systemd/x.service'):
            assert (there / f).exists() and (there / f).read_text() == (stand.co / f).read_text(), f
        stand.went_live(r, dials=2)
        assert len(stand.log('rsync.log')) == 2

    def test_nothing_is_built_from_a_part_of_them(self, stand):
        r = stand.run(cuts=[['rsync', '1 files']] * 50)
        assert stand.container == 'old 2026-12-01T00:00:00Z'
        assert stand.log('docker.log') == []
        assert r.rc != 0
        assert 2 <= len(stand.log('rsync.log')) <= 20      # it gives up
        assert 'Nothing was rebuilt' in r.err and '/opt/vpn-bot' in r.err
        stand.left_nothing_here()

    @pytest.mark.parametrize('code', [1, 11, 23, 24, 127])
    def test_an_error_that_is_no_cut_stops_the_deploy_at_once(self, stand, code):
        r = stand.run(rsync_error=code)
        assert stand.log('docker.log') == []
        assert r.rc != 0
        assert len(stand.log('rsync.log')) == 1
        assert f'code {code}' in r.err and 'Nothing was rebuilt' in r.err

    def test_a_subset_ships_with_the_version(self, stand):
        r = stand.run('bot/x.py')
        stand.went_live(r)
        assert '<f+++++++++ bot/x.py\n<f+++++++++ bot/version.txt\n' in r.out
        assert 'x.service' not in r.out
        assert '.d..t...... bot/' not in r.out             # directories only make noise


# -------------------------------------------------------------- the rebuild ---

class TestRebuild:

    @pytest.mark.parametrize('at', [
        '#2 bui',                       # in the middle of a line
        'vpn-bot  Built\n',
        'Container vpn-bot  Recreated',  # the old container is gone, the new one is not there
        '==> vpn-bot is healthy\n',      # nothing left to show
    ])
    def test_a_cut_does_not_stop_it(self, stand, at):
        r = stand.run(cuts=[['', at]], hold=at.strip())
        stand.went_live(r, dials=2)
        assert rebuild_output(r) == REBUILD                # no gap, nothing twice

    def test_cut_again_and_again(self, stand):
        r = stand.run(cuts=[['', t] for t in ('==> Building', '#1', '#3 building\n', 'Recreate', 'Started')],
                      dials=['ok', 'close', 'hang', 'ok', 'ok', 'hang', 'ok'])
        stand.went_live(r)
        assert rebuild_output(r) == REBUILD

    @pytest.mark.parametrize('when', ['before', 'after', ''])
    def test_a_cut_at_the_start_makes_one_rebuild(self, stand, when):
        # 'after': it did start, only the answer was lost
        r = stand.run(cuts=[['deploy_entry_bot.sh', when]])
        stand.went_live(r, dials=2)
        assert rebuild_output(r) == REBUILD

    def test_its_output_is_shown_while_it_runs(self, stand):
        p = stand.start(hold='#2 building')
        read_until(p, '#2 building')
        assert stand.docker('end of ' + BUILD) == 0
        stand.go()
        assert stand.finish(p).rc == 0

    def test_its_failure_is_the_deploys(self, stand):
        r = stand.run(build_rc=17)
        assert r.rc != 0
        assert 'failed to solve: a layer' in r.out + r.err
        assert stand.docker(BUILD) == 1 and stand.docker(UP) == 0
        assert stand.ran('/health') == 0 and 'is live' not in r.out
        assert 'rebuild failed' in r.err
        assert stand.jobs == []
        stand.left_nothing_here()

    @pytest.mark.parametrize('match, at, hold', [
        ('', 'Recreated', 'Recreated'),
        ('deploy_entry_bot.sh', 'after', None),            # nobody heard that it started
        ('/rc$', 'before', None),                          # nor how it ended
    ])
    def test_a_link_lost_for_good_leaves_it_running(self, stand, match, at, hold):
        r = stand.run(cuts=[[match, at]], hold=hold, dials=['ok'], then='close')
        stand.settle()
        assert stand.container == stand.stamp
        assert r.rc != 0 and 'is live' not in r.out
        [job] = stand.jobs
        assert f'/run/{job.name}/log' in r.err             # where to read the rest
        assert 'Nothing was rebuilt' not in r.err and 'no result' not in r.err
        assert (job / 'rc').read_text() == '0\n'
        assert (job / 'log').read_text() == REBUILD
        stand.left_nothing_here()

    @pytest.mark.parametrize('kill, sig', [
        (os.killpg, signal.SIGINT),                        # Ctrl-C goes to the whole group
        (os.killpg, signal.SIGHUP),
        (os.kill, signal.SIGTERM),
    ])
    def test_an_interrupted_deploy_leaves_it_running(self, stand, kill, sig):
        p = stand.start(hold='Recreated')
        read_until(p, 'Container vpn-bot  Recreated')
        kill(p.pid, sig)
        p.wait(timeout=60)
        stand.go()
        r = stand.finish(p)
        stand.settle()
        assert stand.container == stand.stamp
        assert r.rc != 0
        [job] = stand.jobs
        assert f'/run/{job.name}/log' in r.err and 'ERROR' not in r.err
        stand.left_nothing_here()

    def test_the_next_deploy_waits_for_the_one_left_behind(self, stand):
        p = stand.start(hold='#2 building')
        read_until(p, '#2 building')
        os.killpg(p.pid, signal.SIGTERM)
        stand.finish(p)
        first = stand.stamp
        stand.commit()
        p = stand.start(hold='#2 building')
        read_until(p, '==> Another rebuild is running on entry, waiting for it')
        assert stand.docker(BUILD) == 1
        stand.go()
        r = stand.finish(p)
        assert r.rc == 0, r.out + r.err
        assert stand.container == stand.stamp != first
        steps = [line for line in stand.log('docker.log') if 'compose' in line]
        assert steps == [BUILD, 'end of ' + BUILD, UP, 'end of ' + UP] * 2

    def test_one_that_cannot_be_started_is_said_so(self, stand):
        shutil.rmtree(stand.entry / 'run')                 # no room for the job on entry
        r = stand.run()
        assert r.rc != 0 and stand.log('docker.log') == []
        assert 'could not be started' in r.err and 'Nothing was rebuilt' in r.err
        stand.left_nothing_here()

    @pytest.mark.parametrize('how', ['reboot', 'killed'])
    def test_one_that_left_no_result_is_no_success(self, stand, how):
        r = stand.run(cuts=[['', '#2 building']], hold='#2 building', reboot=how)
        assert r.rc != 0 and 'is live' not in r.out
        assert 'no result' in r.err
        assert stand.ran('/health') == 0


# --------------------------------------------------------------- the checks ---

class TestSmoke:

    @pytest.mark.parametrize('match, at', [
        ('/health', '{"status": "hea'), ('/health', 'after'),
        ('hop_tls.py', '{"state": '), ('hop_tls.py', 'before'),
        ('verify_panel', 'OK: 37'), ('verify_panel', 'after'),
    ])
    def test_a_cut_answer_is_thrown_away_and_asked_again(self, stand, match, at):
        r = stand.run(cuts=[[match, at]])
        stand.went_live(r, dials=2)
        assert '    off: no certificate\n' in r.out
        assert '==> Smoke: panel client fields\nOK: 376 client records on 4 inbounds\n' in r.out

    @pytest.mark.parametrize('rc, says', [
        (1, 'the panel holds unusable clients'),
        (2, 'could not run the panel audit (rc=2)'),
    ])
    def test_the_audits_verdict_is_an_answer(self, stand, rc, says):
        r = stand.run(audit='BROKEN: 80 problem(s)', audit_rc=rc)
        assert r.rc == 1
        assert says in r.err and 'BROKEN: 80 problem(s)' in r.out
        assert stand.ran('verify_panel') == 1 and 'is live' not in r.out

    @pytest.mark.parametrize('plan, says', [
        ({'serves': 'old 2026-12-01T00:00:00Z'}, "prod runs 'old 2026-12-01T00:00:00Z'"),
        ({'status': 'unhealthy'}, 'unhealthy'),
        ({'status': None}, '/health did not answer (code 7)'),
        ({'hop': {'state': 'fail', 'error': 'ConnectionRefusedError'}}, 'failed its check'),
        ({'hop': {'state': 'ok', 'version': 'old'}}, "answers 'old'"),
    ])
    def test_a_check_that_fails_fails_the_deploy(self, stand, plan, says):
        r = stand.run(**plan)
        assert r.rc != 0 and 'is live' not in r.out
        assert says in r.err

    @pytest.mark.parametrize('match', ['/health', 'hop_tls.py', 'verify_panel'])
    def test_a_check_that_could_not_be_asked_is_no_pass(self, stand, match):
        r = stand.run(cuts=[[match, 'before']], dials=['ok'], then='close')
        assert r.rc != 0 and 'is live' not in r.out
        assert 'the new container runs' in r.err and 'Nothing was rebuilt' not in r.err
        for verdict in ('not healthy', 'failed its check', 'the panel holds'):
            assert verdict not in r.err                    # nobody asked it
        assert stand.container == stand.stamp
        stand.left_nothing_here()
