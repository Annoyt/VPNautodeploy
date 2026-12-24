"""scripts/install_bot_watchdog.sh and systemd/nekovpn-bot-watchdog.{service,timer}
— the installer of the bot's watchdog on DE (IMPROVEMENT_PLAN G8 step 1;
AGENTS.md §83).

The installer runs for real (bash, python3, install, grep) with ``systemctl``
replaced by a fake that logs its calls, ``install`` by a wrapper that drops
the owner a test cannot set, and everything that could reach the host's power
state, its users, its firewall or the network by a tripwire. What is pinned:
the timer runs a root-owned copy with ``python3 -I`` as a user of its own;
the timer starts only with --enable, --disable only stops it; the config is
what the script itself accepts, and nothing is written when it is not; the
key is made once, root-only, and never printed: only its sha256 is; no token
is asked for; a private key is never taken for the pin; DE's other services
are never touched.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_bot_watchdog.sh'
WATCHDOG = REPO / 'scripts' / 'bot_watchdog.py'
SERVICE = REPO / 'systemd' / 'nekovpn-bot-watchdog.service'
TIMER = REPO / 'systemd' / 'nekovpn-bot-watchdog.timer'
URL = 'https://sub.example.test:2096/health'

_spec = importlib.util.spec_from_file_location('bot_watchdog_for_installer', WATCHDOG)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.path.join(os.environ['FAKE_STATE'], 'calls.log'), 'a') as f:
    f.write(json.dumps(['systemctl'] + args) + '\n')
if args == ['--version']:
    print('systemd %s (%s.12-1~deb12u1)' % ((os.environ.get('FAKE_SYSTEMD', '252'),) * 2))
    print('+PAM +AUDIT +SELINUX')
'''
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
# What listens on the tunnel's port, as `ss -Hltn "sport = :N"` prints it.
FAKE_SS = r'''#!/bin/sh
cat "$FAKE_STATE/ss.out" 2>/dev/null
exit 0
'''
# Nothing the installer runs may reach the machine's power state, its users,
# its firewall, docker (DE's other services) or the network (AGENTS.md §51).
TRIPWIRES = ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'kill', 'pkill', 'killall',
             'docker', 'iptables', 'nft', 'ufw', 'useradd', 'userdel', 'adduser', 'deluser',
             'apt', 'apt-get', 'dpkg', 'curl', 'wget', 'ssh', 'scp', 'openssl')
TRIPWIRE = r'''#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_STATE/tripwire.log"
exit 99
'''


@pytest.fixture(scope='module')
def pin_dir(tmp_path_factory):
    """A hop certificate as the bot makes it, with its key next to it."""
    from bot.services import hop_tls
    d = tmp_path_factory.mktemp('hop')
    hop_tls.generate(str(d), '203.0.113.20')
    return d


@pytest.fixture
def box(tmp_path, pin_dir):
    if shutil.which('install') is None:
        pytest.skip('install (coreutils) is not installed')
    bin_dir, state = tmp_path / 'bin', tmp_path / 'fake'
    bin_dir.mkdir()
    state.mkdir()
    for name, body in (('systemctl', FAKE_SYSTEMCTL), ('install', FAKE_INSTALL), ('ss', FAKE_SS),
                       *((t, TRIPWIRE) for t in TRIPWIRES)):
        p = bin_dir / name
        p.write_text(body)
        p.chmod(0o755)
    (state / 'ss.out').write_text('LISTEN 0 128 127.0.0.1:18448 0.0.0.0:*\n')
    for d in ('units', 'sbin'):
        (tmp_path / d).mkdir()
    base = {k: v for k, v in os.environ.items() if not k.startswith('BW_')}
    base.update(PATH=f'{bin_dir}:{os.environ["PATH"]}', FAKE_STATE=str(state),
                REAL_INSTALL=shutil.which('install'), BW_ALLOW_NONROOT='1',
                SYSTEMCTL=str(bin_dir / 'systemctl'),
                BW_LIB_DIR=str(tmp_path / 'lib'), BW_CONF_DIR=str(tmp_path / 'etc'),
                BW_UNIT_DIR=str(tmp_path / 'units'),
                BW_BIN=str(tmp_path / 'sbin' / 'nekovpn-bot-watchdog'))

    class Box:
        path = tmp_path
        lib, etc = tmp_path / 'lib', tmp_path / 'etc'
        pin = pin_dir / 'cert.pem'

        def run(self, *args, script=SCRIPT, **env):
            return subprocess.run(['bash', str(script), *args], env={**base, **env},
                                  capture_output=True, text=True, timeout=60)

        def install(self, *more, **env):
            return self.run('--exit-url', URL, '--pin', str(self.pin), *more, **env)

        def calls(self):
            log = state / 'calls.log'
            return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

        def systemctl(self):
            return [c[1:] for c in self.calls() if c[0] == 'systemctl' and c[1:] != ['--version']]

        def key(self):
            return (self.etc / 'key').read_text().strip()

    b = Box()
    b.state = state
    yield b
    tripped = state / 'tripwire.log'
    assert not tripped.exists(), f'the installer ran {tripped.read_text()!r}'


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


class TestInstall:

    def test_it_copies_the_script_and_does_not_start_the_timer(self, box):
        r = box.install()
        assert r.returncode == 0, r.stderr
        copy = box.lib / 'bot_watchdog.py'
        assert copy.read_bytes() == WATCHDOG.read_bytes() and mode(copy) == 0o644
        for unit in (SERVICE, TIMER):
            assert (box.path / 'units' / unit.name).read_bytes() == unit.read_bytes()
        assert box.systemctl() == [['daemon-reload']]
        assert 'is not started' in r.stdout
        # root owns everything it installs
        for c in box.calls():
            if c[0] == 'install':
                assert c[c.index('-o') + 1] == 'root' and c[c.index('-g') + 1] == 'root'

    def test_enable_starts_the_timer_disable_only_stops_it(self, box):
        assert box.install('--enable').returncode == 0
        assert box.systemctl() == [['daemon-reload'],
                                   ['enable', '--now', 'nekovpn-bot-watchdog.timer']]
        before = sorted(p.name for p in box.etc.iterdir()), len(box.calls())
        r = box.run('--disable')
        assert r.returncode == 0 and 'nothing else changed' in r.stdout
        assert [c[1:] for c in box.calls()[before[1]:]] == [
            ['disable', '--now', 'nekovpn-bot-watchdog.timer']]
        assert sorted(p.name for p in box.etc.iterdir()) == before[0]

    def test_the_config_is_what_the_script_reads(self, box):
        assert box.install().returncode == 0
        doc = json.loads((box.etc / 'config.json').read_text())
        assert doc == {'paths': [
            {'name': 'exit', 'label': 'через exit (зеркало Cloudflare)', 'kind': 'public',
             'url': URL},
            {'name': 'de', 'label': 'через туннель DE', 'kind': 'tunnel',
             'url': 'https://127.0.0.1:18448/health', 'tls_name': 'entry-hop.invalid',
             'ca_file': str(box.etc / 'entry-hop.pem'), 'settings': True},
        ]}
        cfg = wd.load_config(str(box.etc / 'config.json'))
        assert [p['name'] for p in cfg['paths']] == ['exit', 'de']
        assert mode(box.etc / 'config.json') == 0o644
        assert (box.etc / 'entry-hop.pem').read_bytes() == box.pin.read_bytes()
        # the path through the tunnel verifies with that pin, by the hop's name
        ctx = wd._context(cfg['paths'][1])
        assert ctx.check_hostname and cfg['paths'][1]['tls_name'] == 'entry-hop.invalid'

    def test_the_tunnel_port_is_the_units_forward(self, box):
        # the default must stay the -L of DE's tunnel unit
        unit = (REPO / 'systemd' / 'nekovpn-revssh-de.service').read_text()
        assert '-L 127.0.0.1:18448:127.0.0.1:8448' in unit
        assert box.install('--tunnel-port', '18449').returncode == 0
        doc = json.loads((box.etc / 'config.json').read_text())
        assert doc['paths'][1]['url'] == 'https://127.0.0.1:18449/health'

    def test_the_wrapper_runs_the_copy_by_hand_but_never_a_run(self, box):
        assert box.install().returncode == 0
        wrapper = box.path / 'sbin' / 'nekovpn-bot-watchdog'
        assert mode(wrapper) == 0o755
        text = wrapper.read_text()
        assert (f'exec /usr/bin/python3 -I {box.lib}/bot_watchdog.py "$1" '
                f'--config {box.etc}/config.json') in text
        # a run by hand would write the state as root, under the unit's user
        for word in ('run', '', 'reboot'):
            r = subprocess.run(['sh', str(wrapper), word], capture_output=True, text=True)
            assert r.returncode == 2 and 'usage' in r.stderr
        allowed = re.search(r'^\s+([a-z|-]+)\) ;;$', text, re.M).group(1).split('|')
        assert allowed == ['check', 'check-config', 'fingerprint', 'say-test', 'clear-manual']


class TestTheKey:

    def test_it_is_made_once_root_only_and_never_printed(self, box):
        r = box.install()
        assert r.returncode == 0, r.stderr
        key = box.key()
        assert re.fullmatch(r'[0-9a-f]{64}', key) and mode(box.etc / 'key') == 0o600
        assert key not in r.stdout + r.stderr
        printed = hashlib.sha256(key.encode()).hexdigest()
        assert printed in r.stdout.splitlines() and printed == wd.fingerprint(key)
        # no argv of anything the installer ran carried it
        assert key not in json.dumps(box.calls())

    def test_a_rerun_keeps_it(self, box):
        box.install()
        key = box.key()
        r = box.install('--enable')
        assert r.returncode == 0 and box.key() == key

    def test_two_hosts_get_two_keys(self, box, tmp_path):
        box.install()
        first = box.key()
        (box.etc / 'key').unlink()
        box.install()
        assert box.key() != first

    def test_fingerprint_prints_it_again_and_changes_nothing(self, box):
        box.install()
        n = len(box.calls())
        r = box.run('--fingerprint')
        assert r.returncode == 0
        assert r.stdout.strip() == wd.fingerprint(box.key())
        assert len(box.calls()) == n

    def test_fingerprint_without_an_install(self, box):
        r = box.run('--fingerprint')
        assert r.returncode == 1 and 'not installed' in r.stderr

    def test_no_token_is_asked_for_and_the_manual_file_starts_empty(self, box):
        r = box.install()
        manual = box.etc / 'manual-settings.json'
        assert json.loads(manual.read_text()) == {} and mode(manual) == 0o600
        assert r.returncode == 0, r.stderr
        # the installer never reads from the terminal and has no flag for one
        text = SCRIPT.read_text()
        assert not re.search(r'^\s*read\b', text, re.M) and '--token' not in text
        assert sorted(set(re.findall(r'^\s+(--[a-z-]+)\)', text, re.M))) == [
            '--disable', '--enable', '--exit-url', '--fingerprint', '--pin', '--tunnel-port']

    def test_a_manual_file_that_went_missing_is_put_back(self, box):
        # the unit loads it as a credential and does not start without it
        box.install()
        (box.etc / 'manual-settings.json').unlink()
        assert box.run().returncode == 0
        manual = box.etc / 'manual-settings.json'
        assert json.loads(manual.read_text()) == {} and mode(manual) == 0o600

    def test_roots_manual_settings_survive_a_rerun(self, box):
        box.install()
        manual = box.etc / 'manual-settings.json'
        manual.write_text('{"chat_id": -100777, "token": "kept"}')
        assert box.install().returncode == 0
        assert json.loads(manual.read_text()) == {'chat_id': -100777, 'token': 'kept'}


class TestWhatIsRefused:

    def nothing_written(self, box):
        assert not box.lib.exists() and not box.etc.exists()
        assert box.systemctl() == []

    def test_the_first_install_needs_both(self, box):
        assert box.run().returncode == 2
        assert box.run('--enable').returncode == 2
        r = box.run('--exit-url', URL)
        assert r.returncode == 1 and 'go together' in r.stderr
        self.nothing_written(box)

    @pytest.mark.parametrize('url', [
        'http://sub.example.test:2096/health',          # in clear
        'https://sub.example.test:2096/',               # not /health
        'https://sub.example.test:2096/health?x=1',
        'https://sub.example.test:2096/health;touch MARKER',
        'https://sub.example.test:2096/$(touch MARKER)/health',
        'https://user:pw@sub.example.test/health',
        'https://sub.example.test/a b/health',
        'https://sub.example.test/health\nX',
        '',
    ])
    def test_only_a_plain_https_health_url_reaches_the_config(self, box, url):
        r = box.run('--exit-url', url, '--pin', str(box.pin))
        assert r.returncode == 1, r.stdout
        self.nothing_written(box)
        assert not list(box.path.rglob('MARKER')) and not Path('MARKER').exists()

    @pytest.mark.parametrize('port', ['22', '80', '70000', '18448x', '-1', '1 2', ''])
    def test_only_a_plain_high_port(self, box, port):
        r = box.install('--tunnel-port', port)
        assert r.returncode in (1, 2)
        self.nothing_written(box)

    def test_a_private_key_is_never_taken_for_the_pin(self, box, pin_dir, tmp_path):
        r = box.run('--exit-url', URL, '--pin', str(pin_dir / 'key.pem'))
        assert r.returncode == 1 and 'not a PEM certificate' in r.stderr
        both = tmp_path / 'both.pem'
        both.write_bytes((pin_dir / 'cert.pem').read_bytes() + (pin_dir / 'key.pem').read_bytes())
        r = box.run('--exit-url', URL, '--pin', str(both))
        assert r.returncode == 1 and 'holds a private key' in r.stderr
        self.nothing_written(box)

    def test_a_pin_that_is_not_a_certificate(self, box, tmp_path):
        junk = tmp_path / 'junk.pem'
        junk.write_text('-----BEGIN CERTIFICATE-----\nbm90IGEgY2VydA==\n-----END CERTIFICATE-----\n')
        r = box.run('--exit-url', URL, '--pin', str(junk))
        assert r.returncode == 1 and 'does not load' in r.stderr
        r = box.run('--exit-url', URL, '--pin', str(tmp_path / 'missing.pem'))
        assert r.returncode == 1 and 'no such file' in r.stderr
        self.nothing_written(box)

    def test_a_script_that_does_not_compile_is_not_installed(self, box, tmp_path):
        src = tmp_path / 'src'
        (src / 'scripts').mkdir(parents=True)
        (src / 'systemd').mkdir()
        shutil.copy(SCRIPT, src / 'scripts' / SCRIPT.name)
        (src / 'scripts' / 'bot_watchdog.py').write_text('def broken(:\n')
        for unit in (SERVICE, TIMER):
            shutil.copy(unit, src / 'systemd' / unit.name)
        r = box.install(script=src / 'scripts' / SCRIPT.name)
        assert r.returncode == 1 and 'does not compile' in r.stderr
        self.nothing_written(box)

    def test_an_old_systemd_has_no_credentials(self, box):
        r = box.install(FAKE_SYSTEMD='245')
        assert r.returncode == 1 and 'older than 247' in r.stderr
        self.nothing_written(box)

    def test_not_root_is_refused(self, box):
        if os.geteuid() == 0:
            pytest.skip('the test itself runs as root')
        r = box.install(BW_ALLOW_NONROOT='0')
        assert r.returncode == 1 and 'run as root' in r.stderr
        self.nothing_written(box)

    def test_an_unknown_flag_is_refused(self, box):
        assert box.run('--start').returncode == 2
        assert box.run('--exit-url').returncode == 2
        self.nothing_written(box)


class TestUpdate:

    def test_a_rerun_without_arguments_keeps_the_config_and_the_pin(self, box):
        box.install('--tunnel-port', '18449')
        config = (box.etc / 'config.json').read_bytes()
        r = box.run('--enable')
        assert r.returncode == 0, r.stderr
        assert (box.etc / 'config.json').read_bytes() == config
        assert (box.etc / 'entry-hop.pem').read_bytes() == box.pin.read_bytes()
        assert box.systemctl()[-1] == ['enable', '--now', 'nekovpn-bot-watchdog.timer']

    def test_a_port_alone_is_not_dropped_without_a_word(self, box):
        box.install()
        config = (box.etc / 'config.json').read_bytes()
        n = len(box.calls())
        r = box.run('--tunnel-port', '18449')
        assert r.returncode == 1 and '--tunnel-port goes with --exit-url and --pin' in r.stderr
        assert (box.etc / 'config.json').read_bytes() == config
        assert [c for c in box.calls()[n:] if c[1:] != ['--version']] == []

    def test_a_config_the_new_script_would_refuse_stops_the_update(self, box):
        box.install()
        (box.etc / 'config.json').write_text(json.dumps({'paths': [], 'old_key': 1}))
        before = (box.lib / 'bot_watchdog.py').stat().st_mtime_ns
        n = len(box.systemctl())
        r = box.run()
        assert r.returncode == 1 and 'does not pass' in r.stderr
        # the copy the timer runs is left as it was
        assert (box.lib / 'bot_watchdog.py').stat().st_mtime_ns == before
        assert len(box.systemctl()) == n


class TestTheNote:

    def test_quiet_when_the_tunnel_carries_the_forward(self, box):
        r = box.install()
        assert 'nothing listens' not in r.stdout

    def test_said_when_nothing_listens_on_the_tunnels_port(self, box):
        (box.state / 'ss.out').write_text('')
        r = box.install()
        assert r.returncode == 0
        assert 'nothing listens on 127.0.0.1:18448' in r.stdout
        assert 'install_revssh.sh --role de' in r.stdout


class TestTheUnits:

    def test_the_timer_runs_the_root_owned_copy_every_minute(self):
        service, timer = SERVICE.read_text(), TIMER.read_text()
        assert ('ExecStart=/usr/bin/python3 -I /usr/local/lib/nekovpn-bot-watchdog/bot_watchdog.py '
                'run --config /etc/nekovpn-bot-watchdog/config.json') in service
        assert 'Type=oneshot' in service
        assert 'OnUnitActiveSec=60s' in timer and 'WantedBy=timers.target' in timer
        assert '/opt/vpn-bot' not in service        # DE has no copy of the repo

    def test_it_runs_as_nobody_with_its_state_and_two_credentials(self):
        service = SERVICE.read_text()
        for line in ('DynamicUser=yes', 'NoNewPrivileges=yes', 'CapabilityBoundingSet=',
                     'ProtectSystem=strict', 'ProtectHome=yes', 'PrivateTmp=yes',
                     'StateDirectory=nekovpn-bot-watchdog', 'StateDirectoryMode=0700',
                     'LoadCredential=key:/etc/nekovpn-bot-watchdog/key',
                     'LoadCredential=manual-settings:/etc/nekovpn-bot-watchdog/manual-settings.json',
                     'UMask=0077', 'MemoryMax=64M'):
            assert re.search(rf'^{re.escape(line)}$', service, re.M), line
        assert 'User=root' not in service and 'EnvironmentFile' not in service

    def test_the_run_fits_between_two_ticks(self):
        service = SERVICE.read_text()
        limit = int(re.search(r'^TimeoutStartSec=(\d+)$', service, re.M).group(1))
        most = wd.RUN_DEADLINE_S + 2 * wd.SETTINGS_DEADLINE_S + 2 * wd.SEND_DEADLINE_S
        assert most + 5 <= limit < 60

    def test_the_names_the_credentials_carry_are_the_scripts(self, tmp_path, monkeypatch):
        conf = tmp_path / 'config.json'
        conf.write_text(json.dumps({'paths': [{'name': 'a', 'url': 'https://a.test/health'}]}))
        monkeypatch.setenv('CREDENTIALS_DIRECTORY', '/run/credentials/x')
        cfg = wd.load_config(str(conf))
        names = re.findall(r'^LoadCredential=([\w-]+):', SERVICE.read_text(), re.M)
        assert sorted(names) == sorted(os.path.basename(cfg[k])
                                       for k in ('key_file', 'manual_settings'))
