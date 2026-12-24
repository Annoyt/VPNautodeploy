"""tests/conftest.py: a test that fails on a timeout says how long the run
waited for memory while it ran.

A nested pytest runs tests that fail on purpose, with the real conftest.py
and a stand-in for the kernel's memory.pressure.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]

INNER = r'''
import asyncio
import subprocess
from pathlib import Path

import conftest

PRESSURE = Path(__file__).with_name('pressure')
conftest.MEMORY_PRESSURE = PRESSURE


def stalled(seconds):    # in all, as the kernel writes it
    PRESSURE.write_text(
        'some avg10=0.00 avg60=0.00 avg300=0.00 total=999000000\n'
        f'full avg10=0.00 avg60=0.00 avg300=0.00 total={int(seconds * 1e6)}\n')


stalled(100)


def test_limit_ran_out_in_a_stall():
    stalled(157.5)
    subprocess.run(['sleep', '60'], timeout=0.1)


def test_limit_ran_out_without_a_stall():
    asyncio.run(asyncio.wait_for(asyncio.sleep(60), 0.1))


def test_failed_on_something_else():
    stalled(300)
    assert not 'a timeout'


def test_no_count_from_the_kernel():
    PRESSURE.unlink()
    subprocess.run(['sleep', '60'], timeout=0.1)
'''


@pytest.fixture(scope='module')
def reports(tmp_path_factory):
    """{test name: its failure as pytest prints it}"""
    root = tmp_path_factory.mktemp('timeout-report')
    (root / 'test_inner.py').write_text(INNER)
    env = {k: v for k, v in os.environ.items() if not k.startswith('PYTEST_')}
    env['PYTHONPATH'] = os.pathsep.join([str(TESTS.parent), str(TESTS)])
    r = subprocess.run([sys.executable, '-m', 'pytest', '-p', 'conftest', '-p', 'no:cacheprovider',
                        'test_inner.py'], cwd=root, env=env, capture_output=True, text=True, timeout=60)
    assert '4 failed' in r.stdout, r.stdout + r.stderr
    parts = re.split(r'^_+ (test_\w+) _+$', r.stdout.partition('short test summary')[0], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def test_a_timeout_in_a_stall_names_it(reports):
    # what this test waited, not the counter's total
    assert re.search(r'^This run waited for memory for 57\.5 s of the \d+\.\d s since this test began',
                     reports['test_limit_ran_out_in_a_stall'], re.M)


def test_a_timeout_without_a_stall_says_so(reports):
    assert 'waited for memory for 0.0 s of' in reports['test_limit_ran_out_without_a_stall']


@pytest.mark.parametrize('name', ['test_failed_on_something_else', 'test_no_count_from_the_kernel'])
def test_the_other_failures_stay_as_they_were(reports, name):
    assert 'waited for memory' not in reports[name]


def test_the_counter_is_the_runs_own_cgroup(tmp_path):
    import conftest

    cgroup, root = tmp_path / 'cgroup', tmp_path / 'root'
    machine = Path('/proc/pressure/memory')
    for path in ('user.slice/run.scope', ''):     # a desktop session; a container sees itself as /
        cgroup.write_text(f'0::/{path}\n')
        assert conftest._pressure_file(cgroup, root) == machine      # no counter there
        own = root / path / 'memory.pressure'
        own.parent.mkdir(parents=True, exist_ok=True)
        own.touch()
        assert conftest._pressure_file(cgroup, root) == own
    cgroup.write_text('4:memory:/user.slice\n')                      # cgroup v1
    assert conftest._pressure_file(cgroup, root) == machine
    assert conftest._pressure_file(tmp_path / 'absent', root) == machine
