"""scripts/install_user_sync.sh and systemd/nekovpn-user-sync.{service,timer}
— the user sync's installer on exit (AGENTS.md §87).

The installer runs for real with ``systemctl`` faked, ``install`` wrapped to
drop the owner a test cannot set, and ``docker`` a tripwire: it only has to be
there. What is pinned: the timer runs a root-owned copy with ``python3 -I``
and starts only with --enable; taking the sync off leaves no state file, by
which the healthcheck tells "taken off" from "broken".
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_install_unit_agent_sh import FAKE_INSTALL, FAKE_SYSTEMCTL, TRIPWIRE
from tests.unit.test_service_backup import RUNBOOK as RESTORE, sb

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_user_sync.sh'
SYNC = REPO / 'scripts' / 'xray_user_sync.py'
SERVICE = REPO / 'systemd' / 'nekovpn-user-sync.service'
TIMER = REPO / 'systemd' / 'nekovpn-user-sync.timer'


class Box:
    def __init__(self, tmp_path):
        self.path = tmp_path
        for name in ('bin', 'fake', 'units', 'sbin'):
            (tmp_path / name).mkdir()
        for name, body in (('systemctl', FAKE_SYSTEMCTL), ('install', FAKE_INSTALL),
                           ('docker', TRIPWIRE), ('reboot', TRIPWIRE)):
            (tmp_path / 'bin' / name).write_text(body)
            (tmp_path / 'bin' / name).chmod(0o755)
        self.env = dict(
            os.environ, PATH=f'{tmp_path / "bin"}:{os.environ["PATH"]}',
            FAKE_STATE=str(tmp_path / 'fake'), REAL_INSTALL=shutil.which('install'),
            USER_SYNC_ALLOW_NONROOT='1', SYSTEMCTL=str(tmp_path / 'bin' / 'systemctl'),
            USER_SYNC_LIB_DIR=str(tmp_path / 'lib'), USER_SYNC_UNIT_DIR=str(tmp_path / 'units'),
            USER_SYNC_STATE_DIR=str(tmp_path / 'state'),
            USER_SYNC_BIN=str(tmp_path / 'sbin' / 'nekovpn-user-sync'))

    def run(self, *args, script=SCRIPT):
        return subprocess.run(['bash', str(script), *args], env=self.env,
                              capture_output=True, text=True, timeout=60)

    def calls(self, what):
        log = self.path / 'fake' / 'calls.log'
        lines = log.read_text().splitlines() if log.exists() else []
        return [c[1:] for c in map(json.loads, lines) if c[0] == what]


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    assert not (tmp_path / 'fake' / 'tripwire.log').exists()


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_install_copies_the_script_and_does_not_start_the_timer(box):
    r = box.run()
    assert r.returncode == 0, r.stderr
    copy = box.path / 'lib' / 'xray_user_sync.py'
    assert copy.read_bytes() == SYNC.read_bytes() and mode(copy) == 0o644
    for unit in (SERVICE, TIMER):
        assert (box.path / 'units' / unit.name).read_bytes() == unit.read_bytes()
    assert box.calls('systemctl') == [['daemon-reload']] and 'not started' in r.stdout
    for args in box.calls('install'):
        assert args[args.index('-o') + 1] == args[args.index('-g') + 1] == 'root'


def test_the_command_runs_the_copy(box):
    assert box.run().returncode == 0
    wrapper = box.path / 'sbin' / 'nekovpn-user-sync'
    assert mode(wrapper) == 0o755
    assert f'exec /usr/bin/python3 -I {box.path}/lib/xray_user_sync.py "$@"' in wrapper.read_text()
    assert SERVICE.read_text().count(
        'ExecStart=/usr/bin/python3 -I /usr/local/lib/nekovpn-user-sync/xray_user_sync.py sync\n') == 1


def test_enable_starts_the_timer(box):
    assert box.run('--enable').returncode == 0
    assert box.calls('systemctl') == [
        ['daemon-reload'], ['enable', '--now', 'nekovpn-user-sync.timer']]


def test_taken_off_is_not_broken(box):
    state = box.path / 'state'
    state.mkdir()
    (state / 'state.json').write_text('{}')
    r = box.run('--disable')
    assert r.returncode == 0, r.stderr
    assert box.calls('systemctl') == [['disable', '--now', 'nekovpn-user-sync.timer'],
                                      ['stop', 'nekovpn-user-sync.service'],
                                      ['reset-failed', 'nekovpn-user-sync.service']]
    assert not (state / 'state.json').exists()
    assert not (box.path / 'lib').exists()


def test_disable_where_it_never_ran(box):
    assert box.run('--disable').returncode == 0
    assert not (box.path / 'state').exists()


def test_disable_stops_a_run_the_timer_has_just_started(box):
    """Python is still starting, the lock is free; its state file would come
    after the removal, and the healthcheck would warn for good."""
    state = box.path / 'state'
    state.mkdir()
    run = subprocess.Popen(['sh', '-c', f'sleep 1.5; echo {{}} > {state}/state.json'])
    (box.path / 'bin' / 'systemctl').write_text(
        f'#!/bin/sh\n[ "$*" = "stop nekovpn-user-sync.service" ] && kill {run.pid}\nexit 0\n')
    assert box.run('--disable').returncode == 0
    run.wait(10)
    assert not (state / 'state.json').exists()


def test_disable_waits_for_a_run_by_hand(box):
    """It would write its state file after the removal."""
    import fcntl
    state = box.path / 'state'
    state.mkdir()
    (state / 'state.json').write_text('{}')
    with open(state / 'lock', 'w') as run:
        fcntl.flock(run, fcntl.LOCK_EX)
        off = subprocess.Popen(['bash', str(SCRIPT), '--disable'], env=box.env,
                               stdout=subprocess.PIPE, text=True)
        with pytest.raises(subprocess.TimeoutExpired):
            off.wait(1)
        assert (state / 'state.json').exists()
    assert off.wait(30) == 0
    off.stdout.close()
    assert not (state / 'state.json').exists()


def test_a_script_that_does_not_compile_is_not_installed(box, tmp_path):
    src = tmp_path / 'src'
    (src / 'scripts').mkdir(parents=True)
    (src / 'systemd').mkdir()
    shutil.copy(SCRIPT, src / 'scripts')
    (src / 'scripts' / 'xray_user_sync.py').write_text('def broken(:\n')
    for unit in (SERVICE, TIMER):
        shutil.copy(unit, src / 'systemd')
    r = box.run(script=src / 'scripts' / SCRIPT.name)
    assert r.returncode == 1 and 'does not compile' in r.stderr
    assert not (box.path / 'lib').exists() and box.calls('systemctl') == []


def test_an_unknown_flag_is_refused(box):
    assert box.run('--start').returncode == 2


def test_the_units():
    service, timer = SERVICE.read_text(), TIMER.read_text()
    assert 'Type=oneshot' in service and 'After=docker.service' in service
    assert 'StateDirectory=nekovpn-user-sync\n' in service      # the script's default state dir
    assert '/opt/vpn-bot' not in service
    assert 'OnUnitActiveSec=60s' in timer and 'WantedBy=timers.target' in timer


def test_a_restore_of_exit_installs_it():
    """The daily backup has the units and not the program (§58): restored
    without the installer, the timer would fail every minute, and with no
    state file the healthcheck takes the sync for never installed."""
    assert not any('nekovpn-user-sync' in i.path for i in sb.EXIT_ITEMS)
    steps = RESTORE.read_text(encoding='utf-8').split('**exit:**', 1)[1].split('**entry:**', 1)[0]
    in_archive = sb.RESTORE_ORDER.split('**exit**', 1)[1].split('**entry**', 1)[0]
    for text in (steps, in_archive):
        assert text.index('docker compose up -d 3x-ui') < text.index('install_user_sync.sh --enable')
