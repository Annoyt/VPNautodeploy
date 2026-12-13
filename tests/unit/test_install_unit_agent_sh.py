"""scripts/install_unit_agent.sh and systemd/nekovpn-unit-agent.{service,timer}
— the unit agent's installer on exit (IMPROVEMENT_PLAN G1; AGENTS.md §77).

The installer runs for real (bash, python3, install) with ``systemctl``
replaced by a fake that logs its calls, ``install`` by a wrapper that drops
the owner a test cannot set, and ``docker`` by a tripwire. What is pinned:
the timer runs a root-owned copy with ``python3 -I``, never the rsync target;
the timer starts only with --enable, --disable only stops it; nothing is
installed without the reporter's token, or from a script that does not
compile; the reporter's env file is read as data, never sourced; the
installer never runs docker (units come from ``new-unit`` and the sync).
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'install_unit_agent.sh'
SERVICE = REPO / 'systemd' / 'nekovpn-unit-agent.service'
TIMER = REPO / 'systemd' / 'nekovpn-unit-agent.timer'

FAKE_SYSTEMCTL = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.path.join(os.environ['FAKE_STATE'], 'calls.log'), 'a') as f:
    f.write(json.dumps(['systemctl'] + sys.argv[1:]) + '\n')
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
TRIPWIRE = r'''#!/bin/sh
echo "$0 $*" >> "$FAKE_STATE/tripwire.log"
exit 99
'''


@pytest.fixture
def box(tmp_path):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    state = tmp_path / 'fake'
    state.mkdir()
    for name, body in (('systemctl', FAKE_SYSTEMCTL), ('install', FAKE_INSTALL),
                       ('docker', TRIPWIRE), ('reboot', TRIPWIRE)):
        p = bin_dir / name
        p.write_text(body)
        p.chmod(0o755)
    dpi_env = tmp_path / 'exit-dpi.env'
    marker = tmp_path / 'sourced'
    # A harmless marker: it only appears if a shell sources the file.
    dpi_env.write_text(f'BOT_URL=https://130.49.146.10:8448\nDPI_REPORT_TOKEN=tok\n'
                       f'$(touch {marker})\n')
    env = dict(os.environ, PATH=f'{bin_dir}:{os.environ["PATH"]}', FAKE_STATE=str(state),
               REAL_INSTALL=shutil.which('install'), UNITS_ALLOW_NONROOT='1',
               SYSTEMCTL=str(bin_dir / 'systemctl'),
               UNITS_LIB_DIR=str(tmp_path / 'lib'), UNITS_UNIT_DIR=str(tmp_path / 'units'),
               UNITS_SPEC_DIR=str(tmp_path / 'spec'), UNITS_STATE_DIR=str(tmp_path / 'state'),
               UNITS_BIN=str(tmp_path / 'sbin' / 'nekovpn-unit-agent'),
               UNITS_DPI_ENV=str(dpi_env))
    (tmp_path / 'units').mkdir()
    (tmp_path / 'sbin').mkdir()

    class Box:
        path = tmp_path

        def run(self, *args, script=SCRIPT):
            return subprocess.run(['bash', str(script), *args], env=env,
                                  capture_output=True, text=True, timeout=60)

        def calls(self):
            log = state / 'calls.log'
            return [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

        def systemctl(self):
            return [c[1:] for c in self.calls() if c[0] == 'systemctl']

    b = Box()
    b.dpi_env, b.marker, b.state = dpi_env, marker, state
    yield b
    assert not (state / 'tripwire.log').exists(), (state / 'tripwire.log').read_text()
    assert not marker.exists(), 'the reporter env file was sourced'


def mode(p):
    return stat.S_IMODE(os.stat(p).st_mode)


def test_install_copies_the_agent_and_does_not_start_the_timer(box):
    r = box.run()
    assert r.returncode == 0, r.stderr
    lib = box.path / 'lib' / 'unit_agent.py'
    assert lib.read_bytes() == (REPO / 'scripts' / 'unit_agent.py').read_bytes()
    assert mode(lib) == 0o644
    wrapper = box.path / 'sbin' / 'nekovpn-unit-agent'
    assert mode(wrapper) == 0o755
    assert f'exec /usr/bin/python3 -I {box.path / "lib"}/unit_agent.py "$@"' in wrapper.read_text()
    assert mode(box.path / 'spec') == 0o700 and mode(box.path / 'state') == 0o711
    for unit in ('nekovpn-unit-agent.service', 'nekovpn-unit-agent.timer'):
        assert (box.path / 'units' / unit).read_bytes() == (REPO / 'systemd' / unit).read_bytes()
    assert box.systemctl() == [['daemon-reload']]
    # root owns everything it installs
    for c in box.calls():
        if c[0] == 'install':
            assert c[c.index('-o') + 1] == 'root' and c[c.index('-g') + 1] == 'root'
    assert 'not started' in r.stdout


def test_enable_starts_the_timer_disable_only_stops_it(box):
    assert box.run('--enable').returncode == 0
    assert box.systemctl() == [['daemon-reload'], ['enable', '--now', 'nekovpn-unit-agent.timer']]
    n = len(box.calls())
    r = box.run('--disable')
    assert r.returncode == 0
    assert [c[1:] for c in box.calls()[n:]] == [['disable', '--now', 'nekovpn-unit-agent.timer']]


@pytest.mark.parametrize('content', ['BOT_URL=https://x:8448\n', 'DPI_REPORT_TOKEN=\n', None])
def test_nothing_is_installed_without_the_reporters_token(box, content):
    if content is None:
        box.dpi_env.unlink()
    else:
        box.dpi_env.write_text(content)
    r = box.run()
    assert r.returncode == 1 and 'exit-dpi.env' in r.stderr
    assert not (box.path / 'lib').exists() and box.systemctl() == []


def test_a_script_that_does_not_compile_is_not_installed(box, tmp_path):
    src = tmp_path / 'src'
    (src / 'scripts').mkdir(parents=True)
    (src / 'systemd').mkdir()
    shutil.copy(SCRIPT, src / 'scripts' / 'install_unit_agent.sh')
    (src / 'scripts' / 'unit_agent.py').write_text('def broken(:\n')
    for unit in (SERVICE, TIMER):
        shutil.copy(unit, src / 'systemd' / unit.name)
    r = box.run(script=src / 'scripts' / 'install_unit_agent.sh')
    assert r.returncode == 1 and 'does not compile' in r.stderr
    assert not (box.path / 'lib').exists()


def test_an_unknown_flag_is_refused(box):
    assert box.run('--start').returncode == 2


def test_the_units_run_the_root_owned_copy_every_minute():
    service = SERVICE.read_text()
    assert ('ExecStart=/usr/bin/python3 -I /usr/local/lib/nekovpn-units/unit_agent.py sync'
            in service)
    assert 'EnvironmentFile=/etc/exit-dpi.env' in service
    assert '/opt/vpn-bot' not in service.replace('Documentation=file:///opt/vpn-bot', '')
    assert 'Type=oneshot' in service and 'After=docker.service' in service
    timer = TIMER.read_text()
    assert 'OnUnitActiveSec=60s' in timer and 'WantedBy=timers.target' in timer
