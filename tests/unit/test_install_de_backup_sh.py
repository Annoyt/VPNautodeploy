"""scripts/install_de_backup.sh and systemd/nekovpn-de-backup* — the spare
entrance of stls on DE and the job on exit that keeps its list of people
(AGENTS.md §71).

The installer runs for real with ``systemctl`` faked and ``install`` wrapped to
drop the owner a test cannot set; ``docker`` and ``ssh`` are tripwires, they
only have to be there. What is pinned: DE's address is in one file and a new
one changes nothing else; nothing is trusted on first use; nothing but a plain
address, key line or path gets into the ssh config; on DE only its own files
are written; taking the job off leaves no state file, by which the healthcheck
tells "taken off" from "broken".
"""

import fnmatch
import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_de_backup_apply import load as load_apply
from tests.unit.test_de_backup_push import push_mod
from tests.unit.test_install_revssh_sh import KEY_LINE, KEY_LINE_2
from tests.unit.test_install_unit_agent_sh import FAKE_INSTALL, FAKE_SYSTEMCTL, TRIPWIRE
from tests.unit.test_service_backup import RUNBOOK as RESTORE, sb

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_de_backup.sh'
PUSH, APPLY = REPO / 'scripts' / 'de_backup_push.py', REPO / 'scripts' / 'de_backup_apply.py'
SERVICE = REPO / 'systemd' / 'nekovpn-de-backup-push.service'
TIMER = REPO / 'systemd' / 'nekovpn-de-backup-push.timer'
SPARE = REPO / 'systemd' / 'nekovpn-de-backup.service'
ADDR, ADDR_2 = '203.0.113.5', '203.0.113.77'
FORCED = 'command="/usr/local/sbin/nekovpn-de-backup-apply"'


class Box:
    def __init__(self, tmp_path):
        self.path = tmp_path
        for name in ('bin', 'fake', 'units', 'sbin'):
            (tmp_path / name).mkdir()
        for name, body in (('systemctl', FAKE_SYSTEMCTL), ('install', FAKE_INSTALL),
                           ('docker', TRIPWIRE), ('ssh', TRIPWIRE), ('reboot', TRIPWIRE)):
            self.program(name, body)
        self.key = tmp_path / 'push_key'
        self.key.write_text('not a key, a test file\n')
        self.xray = tmp_path / 'xray'
        self.xray.write_text('#!/bin/sh\n')
        self.xray.chmod(0o755)
        self.env = dict(
            os.environ, PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}',
            FAKE_STATE=str(tmp_path / 'fake'), REAL_INSTALL=shutil.which('install'),
            DE_BACKUP_ALLOW_NONROOT='1', SYSTEMCTL=str(tmp_path / 'bin' / 'systemctl'),
            DE_BACKUP_CONF_DIR=str(tmp_path / 'conf'), DE_BACKUP_BIN_DIR=str(tmp_path / 'sbin'),
            DE_BACKUP_UNIT_DIR=str(tmp_path / 'units'), DE_BACKUP_STATE_DIR=str(tmp_path / 'state'),
            DE_BACKUP_AUTH_KEYS=str(tmp_path / 'authorized_keys'), DE_BACKUP_XRAY=str(self.xray))

    def program(self, name, body):
        (self.path / 'bin' / name).write_text(body)
        (self.path / 'bin' / name).chmod(0o755)

    def run(self, *args, script=SCRIPT):
        return subprocess.run(['bash', str(script), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def exit(self, *args):
        return self.run('--role', 'exit', *args)

    def first(self, *args):
        r = self.exit('--de', ADDR, '--host-key', KEY_LINE, '--key', str(self.key), *args)
        assert r.returncode == 0, r.stderr
        return r

    def calls(self, what):
        log = self.path / 'fake' / 'calls.log'
        lines = log.read_text().splitlines() if log.exists() else []
        return [c[1:] for c in map(json.loads, lines) if c[0] == what]

    def written(self):
        """Everything it could have written, by content."""
        return {str(f.relative_to(self.path)): f.read_bytes()
                for d in ('conf', 'units', 'sbin', 'state') if (self.path / d).is_dir()
                for f in sorted((self.path / d).iterdir())}


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    assert not (tmp_path / 'fake' / 'tripwire.log').exists()


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class TestOnExit:
    def test_the_first_install(self, box):
        r = box.first()
        copy = box.path / 'sbin' / 'nekovpn-de-backup-push'
        assert copy.read_bytes() == PUSH.read_bytes() and mode(copy) == 0o755
        assert sorted(box.written()) == [
            'conf/known_hosts', 'conf/ssh_config', 'sbin/nekovpn-de-backup-push',
            'units/nekovpn-de-backup-push.service', 'units/nekovpn-de-backup-push.timer']
        for unit in (SERVICE, TIMER):
            assert (box.path / 'units' / unit.name).read_bytes() == unit.read_bytes()
        assert (box.path / 'conf' / 'known_hosts').read_text() == f'de-node {KEY_LINE}\n'
        assert box.calls('systemctl') == [['daemon-reload']] and 'left as it was' in r.stdout
        for args in box.calls('install'):
            assert args[args.index('-o') + 1] == args[args.index('-g') + 1] == 'root'

    def test_what_ssh_makes_of_the_config(self, box):
        """The real ssh reads it; nothing is dialled (-G)."""
        ssh = shutil.which('ssh')
        if not ssh:
            pytest.skip('needs an ssh client')
        box.first()
        out = subprocess.run([ssh, '-G', '-F', str(box.path / 'conf' / 'ssh_config'), push_mod.DE],
                             capture_output=True, text=True, timeout=30)
        assert out.returncode == 0, out.stderr
        said = dict(l.split(' ', 1) for l in out.stdout.splitlines() if ' ' in l)
        assert {k: said[k] for k in (
            'hostname', 'user', 'identityfile', 'identitiesonly', 'hostkeyalias', 'batchmode',
            'userknownhostsfile', 'globalknownhostsfile', 'updatehostkeys', 'connecttimeout')} == {
            'hostname': ADDR, 'user': 'root', 'identityfile': str(box.key), 'identitiesonly': 'yes',
            'hostkeyalias': 'de-node', 'batchmode': 'yes',
            'userknownhostsfile': f'{box.path}/conf/known_hosts', 'globalknownhostsfile': '/dev/null',
            'updatehostkeys': 'false', 'connecttimeout': '15'}
        assert said['stricthostkeychecking'] in ('true', 'yes')

    def test_an_update_keeps_the_address_and_the_pin(self, box):
        box.first()
        before = box.written()
        (box.path / 'sbin' / 'nekovpn-de-backup-push').write_text('an older one')
        assert box.exit().returncode == 0
        assert box.written() == before

    def test_de_moved(self, box):
        """21 December 2026. Its host key is the same, its address is in one
        place."""
        box.first()
        before = box.written()
        assert box.exit('--de', ADDR_2, '--key', str(box.key)).returncode == 0
        now = box.written()
        assert now.pop('conf/ssh_config') == before.pop('conf/ssh_config').replace(
            ADDR.encode(), ADDR_2.encode())
        assert now == before

    def test_de_has_a_new_host_key(self, box):
        box.first()
        assert box.exit('--host-key', KEY_LINE_2).returncode == 0
        assert (box.path / 'conf' / 'known_hosts').read_text() == f'de-node {KEY_LINE_2}\n'
        assert f'HostName {ADDR}\n' in (box.path / 'conf' / 'ssh_config').read_text()

    @pytest.mark.parametrize('pinned', [None, f'{ADDR} {KEY_LINE}\n'])
    def test_nothing_is_trusted_on_first_use(self, box, pinned):
        """The second is exit as it was: a pin under DE's old address."""
        if pinned:
            (box.path / 'conf').mkdir()
            (box.path / 'conf' / 'known_hosts').write_text(pinned)
        before = box.written()
        r = box.exit('--de', ADDR, '--key', str(box.key))
        assert r.returncode == 1 and 'give --host-key' in r.stderr
        assert box.written() == before and box.calls('systemctl') == []

    def test_the_address_has_to_be_given_once(self, box):
        r = box.exit('--host-key', KEY_LINE)
        assert r.returncode == 1 and 'give --de' in r.stderr and box.written() == {}

    @pytest.mark.parametrize('flag, value', [
        *(('--de', v) for v in ('a b', '-oProxyCommand=x', '203.0.113.5\n    ProxyCommand x',
                                'x' * 254, 'root@203.0.113.5')),
        *(('--host-key', v) for v in ('AAAA', f'{KEY_LINE} comment', f'{KEY_LINE}\nde-node {KEY_LINE_2}',
                                      f'@cert-authority {KEY_LINE}')),
        *(('--key', v) for v in ('push_key', '/root/a key', '/no/such/file', '/a\n    ProxyCommand x')),
    ])
    def test_what_does_not_belong_in_an_ssh_config(self, box, flag, value):
        good = {'--de': ADDR, '--host-key': KEY_LINE, '--key': str(box.key)}
        r = box.exit(*(a for pair in dict(good, **{flag: value}).items() for a in pair))
        assert r.returncode == 1 and (flag in r.stderr or 'no key file' in r.stderr)
        assert box.written() == {} and box.calls('systemctl') == []

    @pytest.mark.parametrize('name', ['a key', 'key\n    ProxyCommand x', 'key"'])
    def test_a_key_file_with_such_a_name(self, box, name):
        key = box.path / name
        key.write_text('not a key, a test file\n')
        r = box.exit('--de', ADDR, '--host-key', KEY_LINE, '--key', str(key))
        assert r.returncode == 1 and '--key is not a plain absolute path' in r.stderr
        assert box.written() == {}

    def test_a_key_alone_would_be_dropped_without_a_word(self, box):
        box.first()
        r = box.exit('--key', str(box.key))
        assert r.returncode == 1 and '--key goes with --de' in r.stderr

    def test_enable_starts_the_timer(self, box):
        box.first('--enable')
        assert box.calls('systemctl') == [
            ['daemon-reload'], ['enable', '--now', 'nekovpn-de-backup-push.timer']]

    def test_taken_off_is_not_broken(self, box):
        (box.path / 'state').mkdir()
        (box.path / 'state' / 'state.json').write_text('{}')
        r = box.exit('--disable')
        assert r.returncode == 0, r.stderr
        assert box.calls('systemctl') == [['disable', '--now', 'nekovpn-de-backup-push.timer'],
                                          ['stop', 'nekovpn-de-backup-push.service'],
                                          ['reset-failed', 'nekovpn-de-backup-push.service']]
        assert list(box.written()) == ['state/lock']

    def test_disable_where_it_never_ran(self, box):
        assert box.exit('--disable').returncode == 0 and box.written() == {}

    def test_disable_waits_for_a_run_by_hand(self, box):
        """It would write its state file after the removal."""
        import fcntl
        state = box.path / 'state'
        state.mkdir()
        (state / 'state.json').write_text('{}')
        with open(state / 'lock', 'w') as run:
            fcntl.flock(run, fcntl.LOCK_EX)
            off = subprocess.Popen(['bash', str(SCRIPT), '--role', 'exit', '--disable'],
                                   env=box.env, stdout=subprocess.DEVNULL)
            with pytest.raises(subprocess.TimeoutExpired):
                off.wait(0.7)
            assert (state / 'state.json').exists()
        assert off.wait(30) == 0 and not (state / 'state.json').exists()


AUTHORIZED = '''ssh-ed25519 AAAAsomebody-elses admin
restrict,{options}{forced} ssh-ed25519 AAAAtest-key exit-de-backup-push
command="/usr/bin/other" ssh-ed25519 AAAAanother other
'''


class TestOnDe:
    def test_its_own_files_and_nothing_else(self, box):
        """DE hosts other people's services."""
        (box.path / 'units' / 'musicbot.service').write_text('theirs')
        (box.path / 'sbin' / 'theirs').write_text('theirs')
        (box.path / 'authorized_keys').write_text(AUTHORIZED.format(options='', forced=FORCED))
        (box.path / 'conf').mkdir()
        (box.path / 'conf' / 'config.json').write_text('the list it has')
        before = box.written()
        r = box.run('--role', 'de')
        assert r.returncode == 0, r.stderr
        now = box.written()
        assert now.pop('sbin/nekovpn-de-backup-apply') == APPLY.read_bytes()
        assert now.pop('units/nekovpn-de-backup.service') == SPARE.read_bytes()
        assert now == before and mode(box.path / 'sbin' / 'nekovpn-de-backup-apply') == 0o755
        # The spare is not restarted: that would cut whoever is on it.
        assert box.calls('systemctl') == [['daemon-reload'], ['enable', 'nekovpn-de-backup.service']]

    @pytest.mark.parametrize('body, said', [
        (AUTHORIZED.format(options='from="203.0.113.9",', forced=FORCED), 'let in with from="203.0.113.9"'),
        (AUTHORIZED.format(options='', forced=FORCED), 'let in with no from='),
        ('ssh-ed25519 AAAAsomebody-elses admin\n', 'has no line for exit\'s push key'),
        (None, 'has no line for exit\'s push key')])
    def test_who_may_bring_the_list_is_only_read(self, box, body, said):
        keys = box.path / 'authorized_keys'
        if body is not None:
            keys.write_text(body)
        r = box.run('--role', 'de')
        assert r.returncode == 0 and said in r.stdout
        assert (keys.read_text() if keys.exists() else None) == body

    def test_without_the_panels_xray(self, box):
        box.xray.unlink()
        r = box.run('--role', 'de')
        assert r.returncode == 1 and 'no xray at' in r.stderr and box.written() == {}

    def test_a_host_that_does_not_say_its_addresses(self, box):
        """busybox's hostname has no -I; every list would be refused."""
        box.program('hostname', '#!/bin/sh\nexit 1\n')
        r = box.run('--role', 'de')
        assert r.returncode == 1 and 'hostname -I' in r.stderr and box.written() == {}


@pytest.mark.parametrize('args', [
    [], ['--role'], ['--role', 'entry'], ['--role', 'exit', '--start'], ['--enable'],
    ['--role', 'de', '--enable'], ['--role', 'de', '--de', ADDR], ['--role', 'de', '--disable']])
def test_what_it_does_not_understand(box, args):
    r = box.run(*args)
    assert r.returncode == 2 and 'usage:' in r.stderr and box.written() == {}


@pytest.mark.parametrize('role, script', [('exit', PUSH), ('de', APPLY)])
def test_a_script_that_does_not_compile_is_not_installed(box, tmp_path, role, script):
    src = tmp_path / 'src'
    (src / 'scripts').mkdir(parents=True)
    shutil.copytree(REPO / 'systemd', src / 'systemd')
    shutil.copy(SCRIPT, src / 'scripts')
    (src / 'scripts' / script.name).write_text('def broken(:\n')
    r = box.run('--role', role, script=src / 'scripts' / SCRIPT.name)
    assert r.returncode == 1 and 'does not compile' in r.stderr and box.written() == {}


@pytest.mark.parametrize('role', ['exit', 'de'])
def test_only_root(box, role):
    box.program('id', '#!/bin/sh\necho 1000\n')
    box.env.pop('DE_BACKUP_ALLOW_NONROOT')
    r = box.run('--role', role)
    assert r.returncode == 1 and 'run as root' in r.stderr and box.written() == {}


class TestTheUnits:
    def test_the_job(self):
        service, timer = SERVICE.read_text(), TIMER.read_text()
        assert 'ExecStart=/usr/local/sbin/nekovpn-de-backup-push push\n' in service
        assert 'Type=oneshot' in service and 'WantedBy=timers.target' in timer
        assert 'OnUnitActiveSec=5min' in timer
        limits = push_mod.DOCKER_TIMEOUT_S + push_mod.DB_TIMEOUT_S + push_mod.SSH_TIMEOUT_S
        assert limits < int(re.search(r'^TimeoutStartSec=(\d+)$', service, re.M).group(1))
        state = re.search(r'^StateDirectory=(\S+)$', service, re.M).group(1)
        assert push_mod.Push({}).state_dir == f'/var/lib/{state}'

    def test_the_spare(self):
        """What the script writes is what the unit runs and the tunnel ends in."""
        spare, mod = SPARE.read_text(), load_apply()
        assert f'ExecStart={mod.XRAY} run -c {mod.CFG}\n' in spare
        assert f'ConditionPathExists={mod.CFG}\n' in spare and SPARE.stem == mod.UNIT
        tunnel = (REPO / 'systemd' / 'nekovpn-revssh-de.service').read_text()
        assert f'-R 172.17.0.1:19544:127.0.0.1:{mod.PORT} ' in tunnel


def test_a_restore_of_exit_starts_it():
    """DE's address and its pin come from the daily backup (§58). Before the
    panel is up there is no list to send."""
    assert any(fnmatch.fnmatch('/etc/nekovpn-de-backup', i.path) for i in sb.EXIT_ITEMS)
    steps = RESTORE.read_text(encoding='utf-8').split('**exit:**', 1)[1].split('**entry:**', 1)[0]
    in_archive = sb.RESTORE_ORDER.split('**exit**', 1)[1].split('**entry**', 1)[0]
    for text in (steps, in_archive):
        assert text.index('docker compose up -d 3x-ui') < text.index('install_de_backup.sh --role exit --enable')
