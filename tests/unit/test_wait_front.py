"""The waiting front's files and its installer (AGENTS.md §86, 2026-12-24):
scripts/wait_front/, systemd/nekovpn-wait-front.service and
scripts/install_wait_front.sh.

The files: the ports, the first line and the services behind the front are
written down in five places, and the front works only when all agree.

The installer runs for real (bash, awk, sed, grep) with the host's tools
replaced by fakes that keep their state in files. What is pinned: nothing is
changed unless both files are valid and both services are up; the front is
reloaded, not restarted, when it runs; one that does not speak first is taken
out again; haproxy, shadow-tls and the firewall's other tables are never
touched. The front itself, in a node of its own with entry's haproxy and nft:
tests/integration/test_wait_front_stand.py.
"""

import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_wait_front.sh'
UNIT = REPO / 'systemd' / 'nekovpn-wait-front.service'
SRC = REPO / 'scripts' / 'wait_front'
FILES = ('haproxy.cfg', 'speak_first.lua', 'redirect.nft')
HELLO = bytes.fromhex('15030100020170')


def _healthcheck():
    path = REPO / 'scripts' / 'protocol_healthcheck.py'
    spec = importlib.util.spec_from_file_location('protocol_healthcheck_wf', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sections():
    """haproxy.cfg as {'frontend wait_stls': [line, ...]}, comments left out."""
    out, name = {}, None
    for raw in (SRC / 'haproxy.cfg').read_text().splitlines():
        text = raw.split('#', 1)[0].rstrip()
        if not text:
            continue
        if not text[0].isspace():
            name = text
            out[name] = []
        else:
            out[name].append(text.strip())
    return out


def _rules():
    return [r.strip() for r in (SRC / 'redirect.nft').read_text().splitlines()
            if r.strip() and not r.strip().startswith('#')]


def _redirects():
    return {int(m[1]): int(m[2]) for r in _rules()
            if (m := re.search(r'tcp dport (\d+) counter redirect to :(\d+)$', r))}


class TestTheFilesAgree:

    def test_the_ports(self):
        hc = _healthcheck()
        ports = _redirects()
        assert ports == {443: 2453, 8443: 2454} == dict(hc.WAIT_FRONT_PORTS)
        binds = sorted(line.split(':')[1] for name, body in _sections().items()
                       if name.startswith('frontend') for line in body if line.startswith('bind '))
        assert binds == ['2453', '2454']
        routes = re.search(r'^ROUTES=\((.*)\)$', SCRIPT.read_text(), re.M)[1]
        assert re.findall(r'"(\d+) (\d+) (\d+)"', routes) == [('443', '2453', '443'),
                                                             ('8443', '2454', '12443')]

    def test_where_the_front_leads(self):
        s = _sections()
        assert 'default_backend stls' in s['frontend wait_stls']
        assert s['backend stls'] == ['server local 127.0.0.1:443']
        assert 'default_backend https' in s['frontend wait_https']
        # haproxy's accept-proxy bind (§62): the user's address goes along
        assert s['backend https'] == ['server local 127.0.0.1:12443 send-proxy-v2']

    def test_a_dead_client_is_let_go_and_a_silent_one_is_logged(self):
        body = '\n'.join(_sections()['defaults'])
        for wanted in ('timeout connect 5s', 'timeout client-fin 60s', 'timeout server-fin 60s',
                       'option clitcpka', 'clitcpka-idle 300s', 'log global', 'option tcplog'):
            assert wanted in body.splitlines(), wanted
        # rsyslog files it by the program's name beside the main haproxy's lines
        assert 'log /dev/log local0' in _sections()['global']
        assert not any('log-tag' in r for r in _sections()['global'])

    def test_the_first_line(self):
        lua = (SRC / 'speak_first.lua').read_text()
        said = re.search(r'HELLO = "([^"]+)"', lua)[1]
        assert bytes(int(h, 16) for h in re.findall(r'\\x([0-9a-f]{2})', said)) == HELLO
        assert _healthcheck().WAIT_FRONT_HELLO == HELLO
        assert f"bytes.fromhex('{HELLO.hex()}')" in SCRIPT.read_text()

    def test_the_order_of_the_rules(self):
        """The first line leaves before anything is asked of the client and
        once; the service hears of a client only when it has sent something."""
        for name in ('frontend wait_stls', 'frontend wait_https'):
            content = [r for r in _sections()[name] if r.startswith('tcp-request content')]
            assert content == [
                'tcp-request content lua.speak_first if !{ var(sess.spoke) -m found }',
                'tcp-request content set-var(sess.spoke) int(1)',
                'tcp-request content set-log-level silent if { req.len gt 0 }',
                'tcp-request content accept if { req.len gt 0 }',
                'tcp-request content reject'], name
            assert 'tcp-request inspect-delay 20s' in _sections()[name]
        assert 'core.register_action("speak_first", { "tcp-req" }' in (SRC / 'speak_first.lua').read_text()

    def test_clients_are_held_on_the_fronts_ports_only(self):
        own = '{ 2453, 2454 }'
        held = [r for r in _rules() if 'window' in r]
        assert held == [f'tcp sport {own} tcp flags & (syn | ack) == (syn | ack) '
                        'tcp window set 0 counter']
        shut = [r for r in _rules() if 'reject' in r]
        assert shut == [f'iifname != "lo" tcp dport {own} ct original proto-dst != {{ 443, 8443 }} '
                        'reject with tcp reset']
        # loading it twice is loading it once: the table is made, dropped, made
        assert _rules()[:3] == ['table inet nekovpn_wait_front', 'delete table inet nekovpn_wait_front',
                                'table inet nekovpn_wait_front {']
        # an open connection stays where it is, tracked before or not
        first = 'tcp flags & (fin | syn | rst | ack) != syn accept'
        to_front = _rules()[_rules().index('chain to_front {'):_rules().index('chain own_ports {')]
        assert [r for r in to_front if 'accept' in r or 'redirect' in r][1] == first
        assert to_front.index(first) < min(i for i, r in enumerate(to_front) if 'redirect to' in r)
        # before docker's nat chains (-100)
        assert to_front[1] == 'type nat hook prerouting priority -110; policy accept;'
        # The node's own programs keep reaching the services without the front,
        # and a container's way to somebody else's 443 is not turned to it.
        turned = [r for r in _rules() if 'redirect to' in r]
        assert len(turned) == 2 and all(
            r.startswith('meta nfproto ipv4 iifname != "lo" fib daddr type local tcp dport ') for r in turned)

    def test_the_redirect_lives_as_long_as_the_front(self):
        unit = UNIT.read_text()
        lines = [x for x in unit.splitlines() if x and not x.startswith('#')]
        assert 'Type=notify' in lines and 'Restart=always' in lines
        assert 'ExecStartPost=+/usr/sbin/nft -f /etc/nekovpn-wait-front/redirect.nft' in lines
        assert 'ExecStopPost=-+/usr/sbin/nft delete table inet nekovpn_wait_front' in lines
        assert [x for x in lines if x.startswith('ExecReload=')] == [
            'ExecReload=/usr/sbin/haproxy -c -q -f /etc/nekovpn-wait-front/haproxy.cfg',
            'ExecReload=+/usr/sbin/nft -f /etc/nekovpn-wait-front/redirect.nft',
            'ExecReload=/bin/kill -USR2 $MAINPID']
        for wanted in ('DynamicUser=yes', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
                       'ProtectSystem=strict', 'StartLimitIntervalSec=0', 'WantedBy=multi-user.target'):
            assert wanted in lines, wanted


FAKES = {
    # state/active: what is-active says; state/broken: a start that does not take
    'systemctl': r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
st = Path(os.environ['FAKE_STATE']); args = sys.argv[1:]
with open(st / 'calls.log', 'a') as f: f.write(json.dumps(['systemctl'] + args) + '\n')
act = st / 'active'
if args[0] == 'is-active':
    now = act.read_text().strip() if act.exists() else 'inactive'
    print(now); sys.exit(now != 'active')
if args[0] in ('start', 'reload'):
    if (st / 'broken').exists(): act.write_text('failed'); sys.exit(1)
    act.write_text('active'); (st / 'table').write_text((st / 'rules').read_text())
if args[:2] == ['disable', '--now']:
    act.write_text('inactive'); (st / 'table').unlink(missing_ok=True)
''',
    'nft': r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
st = Path(os.environ['FAKE_STATE']); args = sys.argv[1:]
with open(st / 'calls.log', 'a') as f: f.write(json.dumps(['nft'] + args) + '\n')
table = st / 'table'
if args[:2] == ['-c', '-f']: sys.exit((st / 'bad_nft').exists())
if args[:3] == ['list', 'table', 'inet']:
    if not table.exists(): print('Error: No such file or directory', file=sys.stderr); sys.exit(1)
    print(table.read_text())
if args[:3] == ['delete', 'table', 'inet']: table.unlink(missing_ok=True)
''',
    'haproxy': r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
st = Path(os.environ['FAKE_STATE']); args = sys.argv[1:]
with open(st / 'calls.log', 'a') as f: f.write(json.dumps(['haproxy'] + args) + '\n')
if args == ['-vv']: print('HAProxy version 2.8.30\n  OPTIONS = USE_OPENSSL=1 ' + ('' if (st / 'no_lua').exists() else 'USE_LUA=1') + ' USE_SYSTEMD=1')
if args[:3] == ['-c', '-q', '-f']:
    cfg = Path(args[3]).read_text()
    lua = [x.split()[1] for x in cfg.splitlines() if x.strip().startswith('lua-load')]
    sys.exit((st / 'bad_cfg').exists() or not lua or not Path(lua[0]).exists())
''',
    'ss': r'''#!/usr/bin/env python3
import os, re, sys
from pathlib import Path
port = re.search(r'sport = :(\d+)', ' '.join(sys.argv)).group(1)
for addr in (Path(os.environ['FAKE_STATE']) / 'listen').read_text().split():
    if addr.rsplit(':', 1)[1] == port: print(f'LISTEN 0      4096      {addr}      0.0.0.0:*')
''',
    # the look at a port: state/mute lists the ports that do not speak first,
    # state/dead those with nothing behind them, state/dead_once only the next time
    'python3': r'''#!/bin/sh
[ "$1 $2" = "-I -" ] || exec "$REAL_PYTHON" "$@"
cat > "$FAKE_STATE/looked.py"
if grep -qx "$3" "$FAKE_STATE/mute" 2>/dev/null; then echo silent
elif grep -qx "$3" "$FAKE_STATE/dead" 2>/dev/null; then echo dead
elif grep -qx "$3" "$FAKE_STATE/dead_once" 2>/dev/null; then : > "$FAKE_STATE/dead_once"; echo dead
else echo ok; fi
''',
    'install': r'''#!/usr/bin/env python3
import os, sys
keep, skip = [], False
for a in sys.argv[1:]:
    if skip: skip = False
    elif a in ('-o', '-g'): skip = True
    else: keep.append(a)
os.execv(os.environ['REAL_INSTALL'], ['install'] + keep)
''',
    'id': '#!/bin/sh\ncat "$FAKE_STATE/uid" 2>/dev/null || echo 0\n',
}
TRIPWIRES = ('reboot', 'shutdown', 'poweroff', 'halt', 'kill', 'pkill', 'killall', 'shadow-tls',
             'docker', 'iptables', 'ip', 'ufw', 'useradd', 'curl', 'ssh')
MAIN_CFG = 'frontend xray_in\n    bind *:8443\n    bind 127.0.0.1:12443 accept-proxy\n    mode tcp\n'
UP = '0.0.0.0:443 0.0.0.0:8443 127.0.0.1:12443 127.0.0.1:18443'


class Host:
    def __init__(self, root: Path):
        self.bin, self.state = root / 'bin', root / 'state'
        self.etc, self.units, self.main = root / 'etc' / 'nekovpn-wait-front', root / 'units', root / 'haproxy.cfg'
        for d in (self.bin, self.state, self.units, root / 'etc'):
            d.mkdir()
        for name, body in {**FAKES, **dict.fromkeys(
                TRIPWIRES, '#!/bin/sh\necho "$(basename "$0") $*" >> "$FAKE_STATE/tripwire.log"\nexit 1\n')}.items():
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.set('listen', UP)
        self.set('rules', (SRC / 'redirect.nft').read_text())
        self.main.write_text(MAIN_CFG)

    def set(self, name, text=''):
        (self.state / name).write_text(text)

    def run(self, *args, script=SCRIPT):
        env = {**os.environ, 'PATH': f'{self.bin}:{os.environ["PATH"]}', 'FAKE_STATE': str(self.state),
               'REAL_INSTALL': shutil.which('install'), 'REAL_PYTHON': shutil.which('python3'),
               'WF_ETC_DIR': str(self.etc), 'WF_UNIT_DIR': str(self.units),
               'WF_MAIN_CFG': str(self.main), 'WF_WAIT_S': '0'}
        r = subprocess.run(['bash', str(script), *args], env=env, capture_output=True, text=True, timeout=60)
        assert not (self.state / 'tripwire.log').exists(), (self.state / 'tripwire.log').read_text()
        return r

    def calls(self, tool):
        log = self.state / 'calls.log'
        rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        return [r[1:] for r in rows if r[0] == tool]

    def changed(self):
        """What a refusal must not leave behind."""
        done = [c for c in self.calls('systemctl') if c[0] != 'is-active']
        done += [c for c in self.calls('nft') if c[0] not in ('-c', 'list')]
        return done + sorted(p.name for p in self.units.iterdir()) + ([str(self.etc)] if self.etc.exists() else [])


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


class TestInstall:

    def test_a_first_install(self, host):
        r = host.run()
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == 'installed: the front speaks first on 443 and 8443'
        for name in FILES:
            assert (host.etc / name).read_bytes() == (SRC / name).read_bytes()
        assert sorted(p.name for p in host.etc.iterdir()) == sorted(FILES)
        assert (host.units / UNIT.name).read_bytes() == UNIT.read_bytes()
        unit = UNIT.name
        assert [c for c in host.calls('systemctl') if c[0] != 'is-active'] == [
            ['daemon-reload'], ['enable', unit], ['start', unit]]
        assert all(c[1] == unit for c in host.calls('systemctl') if c[0] == 'is-active')
        # the rules are loaded by the unit, never by the installer
        assert all(c[0] in ('-c', 'list') for c in host.calls('nft'))

    def test_an_update_reloads_and_drops_nobody(self, host):
        host.set('active', 'active')
        host.set('listen', UP + ' 0.0.0.0:2453 0.0.0.0:2454')     # the front's own listeners
        r = host.run()
        assert r.returncode == 0, r.stderr
        done = [c[0] for c in host.calls('systemctl') if c[0] != 'is-active']
        assert done == ['daemon-reload', 'enable', 'reload']

    @pytest.mark.parametrize('break_it,words', [
        (lambda h: h.set('uid', '1000'), 'run as root'),
        (lambda h: h.set('no_lua'), 'without Lua'),
        (lambda h: h.set('bad_cfg'), 'haproxy.cfg is not valid'),
        (lambda h: h.set('bad_nft'), 'redirect.nft is not valid'),
        (lambda h: h.set('listen', '0.0.0.0:8443 127.0.0.1:12443'), 'nothing listens on 127.0.0.1:443'),
        (lambda h: h.set('listen', '0.0.0.0:443 0.0.0.0:8443'), 'nothing listens on 127.0.0.1:12443'),
        (lambda h: h.set('listen', UP.replace('0.0.0.0:443', '10.0.0.1:443')), 'nothing listens on 127.0.0.1:443'),
        (lambda h: h.main.write_text(MAIN_CFG.replace(' accept-proxy', '')), "no 'bind 127.0.0.1:12443 accept-proxy'"),
        (lambda h: h.main.write_text(MAIN_CFG.replace('accept-proxy', 'interface lo')),
         "no 'bind 127.0.0.1:12443 accept-proxy'"),
        (lambda h: h.main.unlink(), "no 'bind 127.0.0.1:12443 accept-proxy'"),
        (lambda h: h.set('listen', UP + ' 0.0.0.0:2454'), 'port 2454 is taken'),
    ])
    def test_a_refusal_changes_nothing(self, host, break_it, words):
        break_it(host)
        r = host.run()
        assert r.returncode == 1 and words in r.stderr, r.stderr
        assert host.changed() == []

    def test_a_missing_file_is_refused(self, host, tmp_path):
        copy = tmp_path / 'copy'
        shutil.copytree(SRC, copy / 'scripts' / 'wait_front')
        (copy / 'systemd').mkdir()
        shutil.copy(SCRIPT, copy / 'scripts')
        r = host.run(script=copy / 'scripts' / SCRIPT.name)       # no unit in this copy
        assert r.returncode == 1 and f'missing: {copy}/systemd/{UNIT.name}' in r.stderr
        shutil.copy(UNIT, copy / 'systemd')
        (copy / 'scripts' / 'wait_front' / 'speak_first.lua').unlink()
        r = host.run(script=copy / 'scripts' / SCRIPT.name)
        assert r.returncode == 1 and 'missing: ' in r.stderr and 'speak_first.lua' in r.stderr
        assert host.changed() == []

    @pytest.mark.parametrize('break_it,words', [
        (lambda h: h.set('broken'), 'is not running'),
        (lambda h: h.set('mute', '2453\n'), 'port 2453 does not speak first'),
        (lambda h: h.set('dead', '2454\n'), 'port 2454 speaks first, but nothing answers TLS behind it'),
        (lambda h: h.set('rules', (SRC / 'redirect.nft').read_text().replace('dport 8443', 'dport 9')),
         'port 8443 is not sent to the front'),
        (lambda h: h.set('rules', (SRC / 'redirect.nft').read_text().replace('tcp window set 0', '')),
         'clients are not held back'),
    ])
    def test_a_front_that_does_not_work_is_taken_out(self, host, break_it, words):
        break_it(host)
        r = host.run()
        assert r.returncode == 1 and 'stopped again' in r.stderr
        assert r.stderr.count(words) == 1                # said once, however often it looked
        assert host.calls('systemctl')[-1] == ['disable', '--now', UNIT.name]
        # the table goes even if the unit's own ExecStopPost never ran
        assert host.calls('nft')[-1] == ['delete', 'table', 'inet', 'nekovpn_wait_front']
        assert not (host.state / 'table').exists()


    def test_one_bad_look_does_not_stop_a_front_that_carries_users(self, host):
        host.set('active', 'active')
        host.set('dead_once', '2453\n')
        r = host.run()
        assert (r.returncode, r.stderr) == (0, '')
        assert ['disable', '--now', UNIT.name] not in host.calls('systemctl')


class TestCheckAndRemove:

    def test_check_says_and_changes_nothing(self, host):
        r = host.run('--check')
        assert r.returncode == 1 and 'is not running' in r.stderr
        assert host.changed() == []
        assert host.run().returncode == 0
        r = host.run('--check')
        assert (r.returncode, r.stdout.strip()) == (0, 'the front speaks first on 443 and 8443')
        host.set('mute', '2453\n2454\n')
        before = host.changed()
        r = host.run('--check')
        assert r.returncode == 1 and r.stderr.count('does not speak first') == 2
        assert host.changed() == before

    def test_the_look_is_at_the_first_line(self, host):
        """The program the check feeds to python3 is the one the stand proves:
        on loopback, first a client that says nothing, then a TLS handshake."""
        host.run()
        looked = (host.state / 'looked.py').read_text()
        assert "at = ('127.0.0.1', int(sys.argv[1]))" in looked and 'send' not in looked
        assert looked.index('.recv(') < looked.index('got == want') < looked.index('wrap_socket(')

    def test_remove_takes_out_what_it_installed(self, host):
        assert host.run().returncode == 0
        (host.etc / 'note.txt').write_text("the operator's")
        r = host.run('--remove')
        assert r.returncode == 0 and r.stdout.startswith('removed: 443 and 8443 lead straight')
        assert [p.name for p in host.etc.iterdir()] == ['note.txt']
        assert not list(host.units.iterdir()) and not (host.state / 'table').exists()
        assert host.calls('systemctl')[-2:] == [['disable', '--now', UNIT.name], ['daemon-reload']]
        (host.etc / 'note.txt').unlink()
        assert host.run('--remove').returncode == 0 and not host.etc.exists()    # and twice is fine

    def test_anything_else_is_usage(self, host):
        r = host.run('--exit')
        assert r.returncode == 2 and 'usage:' in r.stderr
        assert host.changed() == []
