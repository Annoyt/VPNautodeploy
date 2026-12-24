"""scripts/install_revssh.sh and systemd/nekovpn-revssh*.service — the reverse
SSH tunnels to entry, on exit and on DE (AGENTS.md §64, §70, §80).

The installer runs for real (bash, python3, install, grep) with ``systemctl``
replaced by a fake that keeps its state in files and ``install`` by a wrapper
that only drops the owner a test cannot set. What is pinned: entry's address
is written in one file and a re-run with a new one changes nothing else; the
host key is pinned under an alias, so a new address keeps it, and nothing is
trusted on first use; nothing but a plain address, host name, key line or
path can reach the ssh config; the units carry the forwards the rest of the
service expects (§64, §70, §71) and name no address of entry; a tunnel that
does not stay up fails the install.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_revssh.sh'
SYSTEMD = REPO / 'systemd'
EXIT_UNITS = ('nekovpn-revssh.service', 'nekovpn-revssh-ctl.service')
DE_UNITS = ('nekovpn-revssh-de.service',)
KEY_LINE = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHRlc3Qta2V5LW5vdC1hLXJlYWwtb25lLXRlc3Q='
KEY_LINE_2 = 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFub3RoZXItdGVzdC1rZXktbm90LXJlYWwtdGVzdA=='

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
st = Path(os.environ['FAKE_STATE'])
args = sys.argv[1:]
with open(st / 'calls.log', 'a') as f:
    f.write(json.dumps(['systemctl'] + args) + '\n')
if args[:1] == ['is-active']:
    bad = (st / 'inactive').read_text().split() if (st / 'inactive').exists() else []
    print('activating' if args[-1] in bad else 'active')
elif args[:1] == ['show']:
    unit = args[-1]
    f = st / f'pids-{unit}'
    pids = f.read_text().split() if f.exists() else ['4242']
    if len(pids) > 1:
        f.write_text(' '.join(pids[1:]))
    print(pids[0])
'''

# The real install, minus -o/-g: a test does not run as root everywhere.
FAKE_INSTALL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.path.join(os.environ['FAKE_STATE'], 'calls.log'), 'a') as f:
    f.write(json.dumps(['install'] + args) + '\n')
keep, skip = [], False
for a in args:
    if skip:
        skip = False
    elif a in ('-o', '-g'):
        skip = True
    else:
        keep.append(a)
os.execv(os.environ['REAL_INSTALL'], ['install'] + keep)
'''

# What `ss -Hltn "sport = :N"` prints: the listeners a test says there are.
FAKE_SS = r'''#!/bin/sh
cat "$FAKE_STATE/ss.out" 2>/dev/null
exit 0
'''

FAKE_ID = r'''#!/bin/sh
[ "$1" = "-u" ] && { cat "$FAKE_STATE/uid" 2>/dev/null || echo 0; exit 0; }
exec /usr/bin/id "$@"
'''

# Tripwires: nothing the installer runs may reach the machine's power state,
# ssh itself, docker, the firewall or the host's users (AGENTS.md §51: a
# ";reboot" in a test env rebooted the developer's laptop twice).
TRIPWIRES = ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'telinit', 'kill', 'pkill',
             'killall', 'docker', 'iptables', 'nft', 'ufw', 'useradd', 'userdel', 'adduser',
             'deluser', 'chpasswd', 'curl', 'ssh', 'scp', 'ssh-keyscan', 'ssh-keygen')
FAKE_TRIPWIRE = r'''#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_STATE/tripwire.log"
exit 1
'''


class Env:
    def __init__(self, root: Path):
        self.root = root
        self.bin = root / 'bin'
        self.state = root / 'state'
        self.lib = root / 'lib' / 'nekovpn-revssh'
        self.conf = root / 'etc' / 'nekovpn-revssh'
        self.units = root / 'units'
        self.key = root / 'keys' / 'tunnel_key'
        for d in (self.bin, self.state, self.units, self.key.parent):
            d.mkdir(parents=True)
        self.key.write_text('not a key, a test file\n')
        for name, body in (('systemctl', FAKE_SYSTEMCTL), ('install', FAKE_INSTALL),
                           ('id', FAKE_ID), ('ss', FAKE_SS),
                           *((t, FAKE_TRIPWIRE) for t in TRIPWIRES)):
            p = self.bin / name
            p.write_text(body)
            p.chmod(0o755)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith('REVSSH_')}
        env.update(PATH=f'{self.bin}:{env["PATH"]}', FAKE_STATE=str(self.state),
                   REAL_INSTALL=shutil.which('install'), SYSTEMCTL='systemctl',
                   REVSSH_LIB_DIR=str(self.lib), REVSSH_CONF_DIR=str(self.conf),
                   REVSSH_UNIT_DIR=str(self.units), REVSSH_WAIT_S='0', **extra)
        return env

    def run(self, *args, script=SCRIPT, key=True, **extra):
        argv = list(args) + (['--key', str(self.key)] if key else [])
        return subprocess.run(['bash', str(script), *argv], env=self.env(**extra),
                              capture_output=True, text=True, timeout=60)

    def calls(self, tool=None):
        p = self.state / 'calls.log'
        calls = [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
        return [c for c in calls if tool is None or c[0] == tool]

    def set(self, name, text):
        (self.state / name).write_text(text)

    def ssh_config(self):
        return (self.conf / 'ssh_config').read_text()

    def option(self, name):
        found = re.findall(rf'^\s+{name} (.+)$', self.ssh_config(), re.M)
        assert len(found) == 1, (name, found)
        return found[0]


@pytest.fixture
def env(tmp_path):
    if shutil.which('install') is None:
        pytest.skip('install (coreutils) is not installed')
    e = Env(tmp_path)
    yield e
    tripped = e.state / 'tripwire.log'
    assert not tripped.exists(), f'the installer ran {tripped.read_text()!r}'
    for call in e.calls('systemctl'):
        assert not set(call[1:]) & {'reboot', 'poweroff', 'halt', 'kexec', 'suspend',
                                     'hibernate'}, call


def exec_args(unit: str):
    """The ssh argv of a unit's ExecStart."""
    text = (SYSTEMD / unit).read_text()
    line = re.search(r'^ExecStart=(.+)$', text, re.M).group(1)
    return shlex.split(line)


def forwards(unit: str):
    args = exec_args(unit)
    return [(args[i], args[i + 1]) for i, a in enumerate(args) if a in ('-R', '-L')]


class TestUnits:
    """The forwards the rest of the service expects (§64, §70, §71), and no address of entry."""

    def test_exit_users_tunnel_carries_users_only(self):
        assert forwards('nekovpn-revssh.service') == [
            ('-R', '127.0.0.1:19441:127.0.0.1:443'),     # Reality; haproxy and the reach check
            ('-R', '127.0.0.1:19442:127.0.0.1:8444'),    # stls: shadow-tls --server
            ('-R', '127.0.0.1:19422:127.0.0.1:22022'),   # ssh-exit behind ssh-relay
            ('-R', '127.0.0.1:19460:127.0.0.1:19460'),   # hy2 over wstunnel
        ]

    def test_exit_control_tunnel_carries_control_only(self):
        assert forwards('nekovpn-revssh-ctl.service') == [
            ('-R', '127.0.0.1:19426:127.0.0.1:2026'),    # the panel (XUI_API_URL)
            ('-R', '127.0.0.1:19888:127.0.0.1:8888'),    # tinyproxy: the bot's Telegram
            ('-R', '127.0.0.1:19423:127.0.0.1:22'),      # exit's sshd
            ('-L', '127.0.0.1:18448:127.0.0.1:8448'),    # the hop to the bot (§53)
        ]
        text = (SYSTEMD / 'nekovpn-revssh-ctl.service').read_text()
        # the hop's REDIRECT: exit dials HOP_TLS_IP:8448, the address on the hop's certificate
        assert re.search(r'^ExecStartPre=.*-d 130\.49\.146\.10/32 -p tcp --dport 8448 .*'
                         r'--comment nekovpn-revssh-hop -j REDIRECT --to-ports 18448', text, re.M)

    def test_de_tunnel_listens_on_its_four_docker_bridge_ports(self):
        # entry's sshd lets nekovpn-de listen on exactly these (PermitListen, §70)
        # and open exactly the bot's HTTPS listener (PermitOpen, §83)
        assert forwards('nekovpn-revssh-de.service') == [
            ('-R', '172.17.0.1:19988:127.0.0.1:8888'),
            ('-R', '172.17.0.1:19526:127.0.0.1:2026'),
            ('-R', '172.17.0.1:19541:127.0.0.1:443'),
            ('-R', '172.17.0.1:19544:127.0.0.1:18444'),
            ('-L', '127.0.0.1:18448:127.0.0.1:8448'),    # the watchdog's path to the bot (§83)
        ]

    def test_both_hops_end_at_the_bots_https_listener_and_stay_on_loopback(self):
        # exit's and DE's: the same listener, the same pin (§53); neither is
        # reachable from outside the host that holds it
        for unit in ('nekovpn-revssh-ctl.service', 'nekovpn-revssh-de.service'):
            local = [spec for flag, spec in forwards(unit) if flag == '-L']
            assert local == ['127.0.0.1:18448:127.0.0.1:8448'], unit

    @pytest.mark.parametrize('unit', EXIT_UNITS + DE_UNITS)
    def test_every_unit_dials_the_alias_through_the_one_config(self, unit):
        args = exec_args(unit)
        assert args[:4] == ['/usr/bin/ssh', '-F', '/etc/nekovpn-revssh/ssh_config', '-N']
        assert args[-1] == 'entry-node'
        text = (SYSTEMD / unit).read_text()
        assert 'Restart=always' in text and re.search(r'^MemoryMax=\d+M$', text, re.M)
        # no address of entry in a unit: it lives in ssh_config only
        for line in text.splitlines():
            if line.startswith(('ExecStart=', 'ExecStartPre=')):
                ips = set(re.findall(r'\b\d{1,3}(?:\.\d{1,3}){3}\b', line))
                assert ips <= {'127.0.0.1', '172.17.0.1', '130.49.146.10'}, (unit, ips)

    @pytest.mark.parametrize('unit', EXIT_UNITS)
    def test_exit_units_keep_the_open_file_limit(self, unit):
        assert 'LimitNOFILE=65536:524288' in (SYSTEMD / unit).read_text()


class TestInstall:

    def test_exit_gets_the_copy_the_config_the_pin_and_both_units(self, env):
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 0, r.stderr
        sf = env.lib / 'sf.py'
        assert sf.read_bytes() == (REPO / 'scripts' / 'sf_proxycommand.py').read_bytes()
        assert oct(sf.stat().st_mode & 0o777) == '0o644'
        assert not (env.lib / 'sf.py.new').exists()
        assert env.option('HostName') == '203.0.113.7'
        assert env.option('User') == 'root'
        assert env.option('IdentityFile') == str(env.key)
        assert env.option('HostKeyAlias') == 'entry-node'
        assert env.option('UserKnownHostsFile') == f'{env.conf}/known_hosts'
        assert env.option('GlobalKnownHostsFile') == '/dev/null'
        assert env.option('StrictHostKeyChecking') == 'yes'
        assert env.option('ProxyCommand') == f'/usr/bin/python3 -I {env.lib}/sf.py %h %p'
        assert env.option('BatchMode') == 'yes' and env.option('ExitOnForwardFailure') == 'yes'
        assert re.search(r'^Host entry-node$', env.ssh_config(), re.M)
        assert (env.conf / 'known_hosts').read_text() == f'entry-node {KEY_LINE}\n'
        for u in EXIT_UNITS:
            assert (env.units / u).read_bytes() == (SYSTEMD / u).read_bytes()
        assert not (env.units / DE_UNITS[0]).exists()
        for call in env.calls('install'):
            if '-o' in call:
                assert call[call.index('-o') + 1] == 'root' and call[call.index('-g') + 1] == 'root'
        calls = [c[1:] for c in env.calls('systemctl')]
        assert calls[:5] == [['daemon-reload'],
                             ['enable', EXIT_UNITS[0]], ['restart', EXIT_UNITS[0]],
                             ['enable', EXIT_UNITS[1]], ['restart', EXIT_UNITS[1]]]
        assert 'entry-node = 203.0.113.7' in r.stdout

    def test_de_dials_as_its_own_account(self, env):
        r = env.run('--role', 'de', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 0, r.stderr
        assert env.option('User') == 'nekovpn-de'
        assert (env.units / DE_UNITS[0]).read_bytes() == (SYSTEMD / DE_UNITS[0]).read_bytes()
        assert not any((env.units / u).exists() for u in EXIT_UNITS)
        assert ['restart', DE_UNITS[0]] in [c[1:] for c in env.calls('systemctl')]

    def test_de_does_not_take_a_port_something_else_holds(self, env):
        # DE hosts other people's services. With ExitOnForwardFailure a taken
        # port keeps the whole tunnel down: the bot's second Telegram proxy,
        # the stls backup, the DE panel.
        env.set('ss.out', 'LISTEN 0 128 127.0.0.1:18448 0.0.0.0:*\n')
        r = env.run('--role', 'de', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 1 and 'port 18448 on this host is taken' in r.stderr
        assert not env.conf.exists() and not env.lib.exists()
        assert not (env.units / DE_UNITS[0]).exists() and env.calls('systemctl') == []

    def test_the_tunnels_own_forward_is_not_somebody_else(self, env):
        assert env.run('--role', 'de', '--entry', '203.0.113.7', '--host-key', KEY_LINE).returncode == 0
        # the installed unit holds the port now: a re-run finds its own listener
        env.set('ss.out', 'LISTEN 0 128 127.0.0.1:18448 0.0.0.0:*\n')
        r = env.run('--role', 'de', '--entry', '198.51.100.20')
        assert r.returncode == 0, r.stderr
        r = env.run('--role', 'exit', '--entry', '203.0.113.7')
        assert r.returncode == 1 and 'nekovpn-revssh-ctl.service needs it' in r.stderr

    def test_an_older_unit_without_the_forward_gets_it_when_the_port_is_free(self, env):
        # the hand-made unit that runs on DE today: the four -R and no -L
        old = (SYSTEMD / DE_UNITS[0]).read_text().replace(
            ' -L 127.0.0.1:18448:127.0.0.1:8448', '')
        assert not re.search(r'^ExecStart=.* -L ', old, re.M)
        (env.units / DE_UNITS[0]).write_text(old)
        r = env.run('--role', 'de', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 0, r.stderr
        assert (env.units / DE_UNITS[0]).read_bytes() == (SYSTEMD / DE_UNITS[0]).read_bytes()

    def test_a_new_address_changes_the_address_only_and_keeps_the_pin(self, env):
        assert env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE).returncode == 0
        before = env.ssh_config()
        r = env.run('--role', 'exit', '--entry', '198.51.100.20')
        assert r.returncode == 0, r.stderr
        assert env.ssh_config() == before.replace('HostName 203.0.113.7', 'HostName 198.51.100.20')
        assert (env.conf / 'known_hosts').read_text() == f'entry-node {KEY_LINE}\n'

    def test_a_new_host_key_replaces_the_pin(self, env):
        assert env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE).returncode == 0
        assert env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE_2).returncode == 0
        assert (env.conf / 'known_hosts').read_text() == f'entry-node {KEY_LINE_2}\n'

    def test_a_host_name_is_an_address_too(self, env):
        r = env.run('--role', 'exit', '--entry', 'radar.nekoweather.xyz', '--host-key', KEY_LINE)
        assert r.returncode == 0, r.stderr
        assert env.option('HostName') == 'radar.nekoweather.xyz'

    def test_nothing_is_trusted_on_first_use(self, env):
        r = env.run('--role', 'exit', '--entry', '203.0.113.7')
        assert r.returncode == 1
        assert 'no host key of entry is pinned' in r.stderr
        assert not (env.conf / 'ssh_config').exists() and env.calls('systemctl') == []

    @pytest.mark.parametrize('entry', [
        '203.0.113.7\n    ProxyCommand /bin/false',     # a second line in the config
        '203.0.113.7 -oProxyCommand=x',                # a second token
        '-oProxyCommand=x', '.', 'host_name', 'a..b;reboot', '', 'x' * 254,
    ])
    def test_only_an_address_or_a_host_name_reaches_the_config(self, env, entry):
        r = env.run('--role', 'exit', '--entry', entry, '--host-key', KEY_LINE)
        assert r.returncode in (1, 2), r.stdout
        assert not (env.conf / 'ssh_config').exists() and env.calls('systemctl') == []

    @pytest.mark.parametrize('key_line', [
        'ssh-ed25519', 'ssh-ed25519 AAAA comment', 'ssh-dss AAAA', 'ssh-ed25519 AAAA\nentry-node x',
        'entry-node ssh-ed25519 AAAA',
    ])
    def test_only_a_key_line_reaches_the_pin(self, env, key_line):
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', key_line)
        assert r.returncode == 1 and '--host-key' in r.stderr
        assert not (env.conf / 'known_hosts').exists()

    def test_a_missing_key_file_fails_before_anything_is_written(self, env):
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE, '--key',
                    str(env.root / 'nope'), key=False)
        assert r.returncode == 1 and 'no key file' in r.stderr
        assert not env.conf.exists()

    @pytest.mark.parametrize('args', [
        [], ['--role', 'entry', '--entry', '203.0.113.7'], ['--role', 'exit'],
        ['--role', 'exit', '--entry'], ['--role', 'exit', '--entry', '203.0.113.7', '--enable'],
    ])
    def test_bad_arguments_print_the_usage(self, env, args):
        r = env.run(*args, key=False)
        assert r.returncode == 2 and 'usage:' in r.stderr

    def test_not_root_is_refused(self, env):
        env.set('uid', '1000')
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 1 and 'run as root' in r.stderr

    @pytest.mark.parametrize('unit, pids, inactive', [
        ('nekovpn-revssh.service', '0 0', ''),              # never up
        ('nekovpn-revssh-ctl.service', '4242 4300', ''),   # died and came back between the looks
        ('nekovpn-revssh.service', '4242 4242', 'nekovpn-revssh.service'),   # restarting
    ])
    def test_a_tunnel_that_does_not_stay_up_fails_the_install(self, env, unit, pids, inactive):
        env.set(f'pids-{unit}', pids)
        env.set('inactive', inactive)
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE)
        assert r.returncode == 1
        assert f'does not stay up: {unit}' in r.stderr

    def test_a_copy_that_does_not_compile_is_not_installed(self, env, tmp_path):
        tree = tmp_path / 'checkout'
        (tree / 'scripts').mkdir(parents=True)
        (tree / 'systemd').mkdir()
        shutil.copy(SCRIPT, tree / 'scripts' / 'install_revssh.sh')
        (tree / 'scripts' / 'sf_proxycommand.py').write_text('def broken(:\n')
        for u in EXIT_UNITS:
            shutil.copy(SYSTEMD / u, tree / 'systemd' / u)
        r = env.run('--role', 'exit', '--entry', '203.0.113.7', '--host-key', KEY_LINE,
                    script=tree / 'scripts' / 'install_revssh.sh')
        assert r.returncode == 1 and 'does not compile' in r.stderr
        assert not (env.lib / 'sf.py').exists()


def test_ssh_itself_reads_the_config_as_meant(env):
    """`ssh -G` resolves the written config without connecting anywhere."""
    ssh = shutil.which('ssh', path='/usr/bin:/bin:/usr/local/bin')
    if ssh is None:
        pytest.skip('no OpenSSH client here')
    assert env.run('--role', 'de', '--entry', '203.0.113.7', '--host-key', KEY_LINE).returncode == 0
    out = subprocess.run([ssh, '-G', '-F', str(env.conf / 'ssh_config'), 'entry-node'],
                         capture_output=True, text=True, timeout=20, env={'PATH': '/usr/bin:/bin'})
    assert out.returncode == 0, out.stderr
    got = {}
    for line in out.stdout.splitlines():
        k, _, v = line.partition(' ')
        got.setdefault(k, v)
    assert got['hostname'] == '203.0.113.7'
    assert got['user'] == 'nekovpn-de'
    assert got['hostkeyalias'] == 'entry-node'
    assert got['stricthostkeychecking'] in ('true', 'yes')
    assert got['batchmode'] == 'yes' and got['exitonforwardfailure'] == 'yes'
    assert got['userknownhostsfile'] == f'{env.conf}/known_hosts'
    assert got['proxycommand'] == f'/usr/bin/python3 -I {env.lib}/sf.py %h %p'
    assert got['serveraliveinterval'] == '15' and got['serveralivecountmax'] == '3'
    assert got['identityfile'] == str(env.key)
