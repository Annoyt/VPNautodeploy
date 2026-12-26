"""scripts/de_backup_push.py — whom DE lets into stls while exit is down
(AGENTS.md §71; docs/flows/11-monitoring-dpi.md, part 12).

The panel's records are a real sqlite file with 3x-ui 3.4.0's tables
(``PanelDb``); ``docker`` and ``ssh`` are programs first in PATH that write
down what they were given and answer what the test says. The real panel, the
real ssh and the real xray are in tests/integration/test_de_backup_stand.py.
"""

import fcntl
import importlib.util
import json
import logging
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.test_xray_user_sync import AES128, AES256, PanelDb, key, sync_mod

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'de_backup_push.py'


def load():
    spec = importlib.util.spec_from_file_location('de_backup_push_test', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


push_mod = load()
STLS = 5                               # PanelDb's inbound on port 8444
NOW = 1_800_000_000
LONG_AGO, FAR = 1_000, 4_102_444_800_000        # ms: 1970, 2100

FAKE_DOCKER = r'''#!/bin/sh
echo "$*" >> "$FAKE_STATE/docker"
[ "$1 $2 $4" = "inspect -f 3x-ui" ] || exit 1
cat "$FAKE_STATE/mount" 2>/dev/null || { echo "Error: No such object: 3x-ui" >&2; exit 1; }
'''
# Only what a test wrote as the answer; stdin is the list.
FAKE_SSH = r'''#!/bin/sh
echo "$*" >> "$FAKE_STATE/ssh"
cat > "$FAKE_STATE/list.json"
[ -f "$FAKE_STATE/hangs" ] && exec sleep 30
cat "$FAKE_STATE/says" 2>/dev/null
cat "$FAKE_STATE/complains" >&2 2>/dev/null
exit "$(cat "$FAKE_STATE/rc" 2>/dev/null || echo 0)"
'''


class Exit:
    def __init__(self, tmp_path, monkeypatch, caplog):
        self.path, self.caplog = tmp_path, caplog
        for name in ('bin', 'x-ui', 'conf'):
            (tmp_path / name).mkdir()
        for name, body in (('docker', FAKE_DOCKER), ('ssh', FAKE_SSH)):
            (tmp_path / 'bin' / name).write_text(body)
            (tmp_path / 'bin' / name).chmod(0o755)
        monkeypatch.setenv('PATH', f'{tmp_path / "bin"}:{os.environ["PATH"]}')
        monkeypatch.setenv('FAKE_STATE', str(tmp_path))
        self.set(mount=str(tmp_path / 'x-ui') + '\n', says='unchanged, 2 clients, backup active\n')
        self.db = PanelDb(str(tmp_path / 'x-ui' / 'x-ui.db'))
        self.env = {'DE_PUSH_CONF_DIR': str(tmp_path / 'conf'),
                    'DE_PUSH_STATE_DIR': str(tmp_path / 'state')}
        caplog.set_level(logging.INFO)

    def set(self, **files):
        for name, body in files.items():
            (self.path / name).write_text(body)

    def run(self, *args):
        return push_mod.main(list(args) or ['push'], self.env)

    def list(self):
        """What went to DE; None if nothing did."""
        sent = self.path / 'list.json'
        return json.loads(sent.read_text()) if sent.exists() else None

    def sent(self):
        return {c['email']: c['password'] for c in self.list()['clients']}

    def state(self):
        return json.loads((self.path / 'state' / 'state.json').read_text())


@pytest.fixture
def exit_(tmp_path, monkeypatch, caplog):
    return Exit(tmp_path, monkeypatch, caplog)


label = push_mod.label_for


class TestTheList:
    def test_the_key_of_the_inbound_and_the_people_on_it(self, exit_):
        a, b = exit_.db.client(1), exit_.db.client(2)
        assert exit_.run() == 0
        assert exit_.list() == {
            'method': AES128, 'password': key(255),
            'clients': sorted(({'email': label(a), 'password': key(1)},
                               {'email': label(b), 'password': key(2)}), key=lambda c: c['email'])}
        assert (exit_.path / 'ssh').read_text() == f'-F {exit_.path}/conf/ssh_config -T de-node\n'
        assert 'sent 2; DE: unchanged, 2 clients, backup active' in exit_.caplog.text

    def test_an_edit_in_the_panel_is_in_the_next_list(self, exit_):
        """The task: a new person, a new key and a key turned off get to DE
        without xray having been restarted."""
        a, b = exit_.db.client(1), exit_.db.client(2)
        exit_.run()
        c = exit_.db.client(3)
        exit_.db.run('UPDATE clients SET password = ? WHERE id = 1', key(77))
        exit_.db.run('UPDATE clients SET enable = 0 WHERE id = 2')
        exit_.run()
        assert exit_.sent() == {label(a): key(77), label(c): key(3)}

    def test_whom_the_panel_puts_into_xray(self, exit_):
        """The rule of the user sync, word for word: DE must not let in whom
        exit turned off, nor leave out whom it lets in."""
        exit_.db.client(1)
        exit_.db.client(2, enable=0)
        exit_.db.client(3, on=0)
        exit_.db.client(4, up=600, down=400, total=1000)
        exit_.db.client(5, up=600, down=399, total=1000)
        exit_.db.client(6, expiry=LONG_AGO)
        exit_.db.client(7, expiry=FAR)
        exit_.db.client(8, traffic=False)
        exit_.db.client(9, inbounds=(1,))
        exit_.run()
        assert set(exit_.sent()) == {label(f'user_{n}@panel.test') for n in (1, 5, 7, 8)}
        assert push_mod.WANTED_SQL == sync_mod.WANTED_SQL
        assert push_mod.DB_MOUNT == sync_mod.DB_MOUNT
        assert label('user_1@panel.test') == sync_mod.label_for('user_1@panel.test')

    def test_only_the_inbound_stls_ends_in(self, exit_):
        exit_.db.inbound(6, 'inbound-900', 'shadowsocks', {'method': AES256, 'password': key(9, 32)},
                         port=900)
        exit_.db.inbound(7, 'node', 'shadowsocks', {'method': AES256}, node_id=2, port=8444)
        exit_.db.inbound(8, 'off', 'shadowsocks', {'method': AES256}, enable=0, port=8444)
        a = exit_.db.client(1)
        exit_.db.client(2, inbounds=(6, 7, 8))
        exit_.run()
        assert exit_.list()['password'] == key(255) and set(exit_.sent()) == {label(a)}

    def test_one_order_whatever_the_panels(self, exit_):
        """Another order is another config on DE, and a restart of the spare."""
        by_label = sorted(range(1, 6), key=lambda n: label(f'user_{n}@panel.test'))
        for n in reversed(by_label):
            exit_.db.client(n)
        exit_.run()
        first = (exit_.path / 'list.json').read_bytes()
        assert [c['password'] for c in json.loads(first)['clients']] == [key(n) for n in by_label]
        exit_.db.run('DELETE FROM client_inbounds')
        for n in by_label[2:] + by_label[:2]:
            exit_.db.run('INSERT INTO client_inbounds VALUES (?, 5)', n)
        exit_.run()
        assert (exit_.path / 'list.json').read_bytes() == first

    def test_the_database_is_only_read(self, exit_):
        exit_.db.client(1)
        before = Path(exit_.db.path).read_bytes()
        exit_.run()
        assert Path(exit_.db.path).read_bytes() == before


class TestAKeyThatDoesNotFit:
    """DE refuses the whole list for one of them."""

    @pytest.mark.parametrize('bad', ['', None, key(2, 15), key(2, 17), key(2, 32), 'not base64!', 'ключ'])
    def test_is_left_out_and_counted(self, exit_, bad, capsys):
        a, b = exit_.db.client(1), exit_.db.client(2)
        exit_.db.run('UPDATE clients SET password = ? WHERE id = 2', bad)
        assert exit_.run() == 0
        assert exit_.sent() == {label(a): key(1)}
        assert '1 left out' in exit_.caplog.text
        assert (exit_.state()['people'], exit_.state()['left_out']) == (1, 1)
        assert b not in exit_.caplog.text and (not bad or bad not in exit_.caplog.text)
        assert exit_.run('status') == 0 and label(b) in capsys.readouterr().out
        assert exit_.run('status', '--names') == 0 and b in capsys.readouterr().out

    def test_the_length_is_the_methods(self, exit_):
        exit_.db.run('UPDATE inbounds SET settings = ? WHERE id = ?',
                     json.dumps({'method': AES256, 'password': key(9, 32)}), STLS)
        a = exit_.db.client(1, password=key(1, 32))
        exit_.db.client(2)
        exit_.run()
        assert exit_.sent() == {label(a): key(1, 32)}

    def test_nobody_is_left(self, exit_):
        """An empty list would put everybody out of DE."""
        exit_.db.client(1, password='')
        assert exit_.run() == 1 and exit_.list() is None
        assert '1 on, and the keys of 1 do not fit' in exit_.state()['error']

    def test_a_client_without_a_name(self, exit_):
        a = exit_.db.client(1)
        exit_.db.client(2)
        exit_.db.run('UPDATE clients SET email = NULL WHERE id = 2')
        assert exit_.run() == 0 and set(exit_.sent()) == {label(a)}


class TestWhatFails:
    """DE goes on with the list it has, and the state file says why."""

    @pytest.fixture(autouse=True)
    def once_it_worked(self, exit_):
        exit_.db.client(1)
        assert exit_.run() == 0
        self.before = exit_.state()
        (exit_.path / 'list.json').unlink()

    def failed(self, exit_, why):
        assert exit_.run() == 1
        state = exit_.state()
        assert why in state['error'] and why in exit_.caplog.text and state['ok'] is False
        assert (state['sent_at'], state['people']) == (self.before['sent_at'], 1)

    @pytest.mark.parametrize('sql, why', [
        ('DROP TABLE clients', 'does not read: no such table'),
        ('UPDATE inbounds SET enable = 0', 'has 0 Shadowsocks inbounds on port 8444 turned on'),
        ('UPDATE inbounds SET port = 8444, protocol = \'shadowsocks\'', 'has 2 Shadowsocks inbounds'),
        ('DELETE FROM client_inbounds', 'has 0 on'),
        ("UPDATE inbounds SET settings = '{\"password\": \"KEY-MARKER'", 'not those of Shadowsocks-2022'),
        ("UPDATE inbounds SET settings = '{\"method\": \"aes-256-gcm\", \"password\": \"x\"}'",
         'not those of Shadowsocks-2022'),
        ("UPDATE inbounds SET settings = '{\"method\": \"%s\"}'" % AES128, 'not those of Shadowsocks-2022'),
        ('UPDATE inbounds SET settings = NULL', 'not those of Shadowsocks-2022'),
    ])
    def test_the_panel_cannot_be_read(self, exit_, sql, why):
        exit_.db.run(sql)
        self.failed(exit_, why)
        assert exit_.list() is None and 'KEY-MARKER' not in exit_.caplog.text

    def test_no_database_to_be_found(self, exit_):
        os.unlink(exit_.db.path)
        self.failed(exit_, 'unable to open')
        assert not os.path.exists(exit_.db.path)      # not made by looking
        (exit_.path / 'mount').write_text('\n')
        self.failed(exit_, 'nothing is mounted at /etc/x-ui')
        (exit_.path / 'mount').unlink()
        self.failed(exit_, 'No such object: 3x-ui')
        assert exit_.list() is None

    @pytest.mark.parametrize('answer, why', [
        # 21 December 2026, for five days; 19 December, until from= was changed
        (dict(rc='255', says='', complains='ssh: connect to host 203.0.113.5 port 22: No route to host\n'),
         'DE: ssh: connect to host 203.0.113.5 port 22: No route to host'),
        (dict(rc='255', says='', complains='root@203.0.113.5: Permission denied (publickey).\n'),
         'DE: root@203.0.113.5: Permission denied (publickey).'),
        (dict(rc='1', says='refused: client key\n'), 'DE: refused: client key'),
        (dict(rc='1', says='installed 1 clients, backup down\n'), 'backup down'),
        (dict(rc='0', says='installed 1 clients, backup failed\n'), 'backup failed'),
        (dict(rc='0', says='Welcome to Debian\n'), 'DE: Welcome to Debian'),
        (dict(rc='7', says=''), 'DE: ssh exit 7'),
    ])
    def test_de_does_not_take_it(self, exit_, answer, why):
        exit_.set(**answer)
        self.failed(exit_, why)

    def test_de_does_not_answer(self, exit_, monkeypatch):
        exit_.set(hangs='')
        monkeypatch.setattr(push_mod, 'SSH_TIMEOUT_S', 0.3)
        self.failed(exit_, 'DE: no answer in 0.3 s')

    def test_the_next_one_that_works_clears_it(self, exit_):
        exit_.set(rc='255')
        exit_.run()
        exit_.set(rc='0')
        assert exit_.run() == 0
        assert (exit_.state()['ok'], exit_.state()['error']) == (True, '')


class TestTheState:
    def run_at(self, exit_, now):
        return push_mod.Push(exit_.env, clock=lambda: now)

    def test_since_when_de_waits(self, exit_):
        """The healthcheck counts from the last list DE took, and before there
        was one from the first run."""
        exit_.db.client(1)
        os.makedirs(exit_.env['DE_PUSH_STATE_DIR'])
        exit_.set(rc='255')
        for now in (NOW, NOW + 300):
            assert self.run_at(exit_, now).push() == 1
        assert [exit_.state()[k] for k in ('at', 'first_at', 'sent_at')] == [NOW + 300, NOW, None]
        exit_.set(rc='0')
        assert self.run_at(exit_, NOW + 600).push() == 0
        assert [exit_.state()[k] for k in ('at', 'first_at', 'sent_at')] == [NOW + 600, NOW, NOW + 600]

    def test_no_name_and_no_key_in_the_log_or_the_state(self, exit_):
        exit_.db.client(1)
        exit_.db.client(2, password=key(2, 15))
        exit_.run()
        exit_.set(rc='1', says='refused: client key\n')
        exit_.run()
        path = exit_.path / 'state' / 'state.json'
        written = exit_.caplog.text + path.read_text() + (exit_.path / 'ssh').read_text()
        for secret in ('panel.test', key(1), key(2, 15), key(255)):
            assert secret not in written
        assert 'panel.test' not in (exit_.path / 'list.json').read_text()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

    def test_a_spoiled_state_file_is_a_fresh_start(self, exit_):
        exit_.db.client(1)
        exit_.run()
        (exit_.path / 'state' / 'state.json').write_text('{"sent_at": ')
        assert exit_.run() == 0 and exit_.state()['ok'] is True

    def test_one_run_at_a_time(self, exit_):
        exit_.db.client(1)
        exit_.run()
        (exit_.path / 'list.json').unlink()
        with open(exit_.path / 'state' / 'lock', 'w') as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            assert exit_.run() == 0
        assert exit_.list() is None and 'another run holds the lock' in exit_.caplog.text

    def test_status_looks_and_sends_nothing(self, exit_, capsys):
        exit_.db.client(1)
        assert exit_.run('status') == 0
        said = capsys.readouterr().out
        assert 'has not taken a list yet' in said and 'the panel has 1 on now, 0 left out' in said
        assert exit_.list() is None and not (exit_.path / 'state').exists()

    def test_status_says_what_went_wrong(self, exit_, capsys):
        exit_.db.client(1)
        exit_.run()
        exit_.set(rc='1', says='refused: method\n')
        exit_.run()
        assert exit_.run('status') == 0
        said = capsys.readouterr().out
        at = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(exit_.state()['sent_at']))
        assert f'DE took the last list at {at}: 1 people' in said
        assert 'the last run failed: DE: refused: method' in said
        os.unlink(exit_.db.path)
        assert exit_.run('status') == 2 and 'cannot look' in capsys.readouterr().err


def test_as_the_timer_runs_it(exit_):
    """The file itself, as a program: its first line, with this Python."""
    assert SCRIPT.read_text().startswith('#!/usr/bin/python3 -I\n')
    exit_.db.client(1)
    r = subprocess.run([sys.executable, '-I', str(SCRIPT), 'push'], capture_output=True, text=True, timeout=60,
                       env={**os.environ, **exit_.env, 'DE_PUSH_CONTAINER': '3x-ui'})
    assert r.returncode == 0, r.stderr
    assert r.stderr.splitlines() == ['INFO sent 1; DE: unchanged, 2 clients, backup active']
