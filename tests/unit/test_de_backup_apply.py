"""scripts/de_backup_apply.py — DE takes the list of people for its spare
entrance of stls (AGENTS.md §71; docs/flows/11-monitoring-dpi.md, part 12).

``systemctl``, ``hostname`` and xray are programs that write down what they
were asked and answer what the test says; whether the spare listens is a real
socket. The real xray and the real sshd are in
tests/integration/test_de_backup_stand.py.
"""

import importlib.util
import io
import json
import os
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.unit.test_de_backup_push import push_mod
from tests.unit.test_xray_user_sync import AES128, AES256, PanelDb, key

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'de_backup_apply.py'
# Made up. An address of the documentation ranges would not count as public.
ADDRESSES = '198.51.99.7 10.0.0.1 172.17.0.1 172.18.0.1 2a0e:97c0::a \n'
OWN = ['198.51.99.7', '2a0e:97c0::a']

FAKE = r'''#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_STATE/calls"
case "$(basename "$0")" in
  hostname) cat "$FAKE_STATE/addresses" ;;
  systemctl) [ -f "$FAKE_STATE/dies" ] || touch "$FAKE_STATE/up" ;;
  xray) cp "$4" "$FAKE_STATE/tried.json"; cat "$FAKE_STATE/xray_says" 2>/dev/null ;;
esac
exit "$(cat "$FAKE_STATE/rc_$(basename "$0")" 2>/dev/null || echo 0)"
'''


def load():
    spec = importlib.util.spec_from_file_location('de_backup_apply_test', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class De:
    """DE with the script on it. ``up`` is a file: the spare listens while it
    is there, and only a restart that works makes it."""

    def __init__(self, tmp_path, monkeypatch, capsys):
        self.path, self.capsys = tmp_path, capsys
        self.mod = mod = load()
        (tmp_path / 'bin').mkdir()
        (tmp_path / 'etc').mkdir()
        for name in ('hostname', 'systemctl', 'xray'):
            (tmp_path / 'bin' / name).write_text(FAKE)
            (tmp_path / 'bin' / name).chmod(0o755)
        self.set(addresses=ADDRESSES)
        mod.DIR, mod.CFG = str(tmp_path / 'etc'), str(tmp_path / 'etc' / 'config.json')
        mod.XRAY, mod.UP_WITHIN_S = str(tmp_path / 'bin' / 'xray'), 0.3
        mod.ENV = {'PATH': f'{tmp_path / "bin"}:/usr/bin:/bin', 'FAKE_STATE': str(tmp_path)}
        mod.listens = (tmp_path / 'up').exists
        self.monkeypatch = monkeypatch

    def set(self, **files):
        for name, body in files.items():
            (self.path / name).write_text(body)

    def take(self, doc):
        """(exit code, the one line said)."""
        raw = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        self.monkeypatch.setattr(sys, 'stdin', SimpleNamespace(buffer=io.BytesIO(raw)))
        try:
            rc = self.mod.main()
        except SystemExit as e:
            rc = e.code
        [said] = self.capsys.readouterr().out.splitlines()
        return rc, said

    @property
    def cfg(self):
        return self.path / 'etc' / 'config.json'

    def config(self):
        return json.loads(self.cfg.read_text())

    def calls(self, what):
        log = self.path / 'calls'
        return [l for l in (log.read_text().splitlines() if log.exists() else []) if l.startswith(what)]


@pytest.fixture
def de(tmp_path, monkeypatch, capsys):
    return De(tmp_path, monkeypatch, capsys)


def people(*numbers, method=AES128, size=16):
    return {'method': method, 'password': key(255, size),
            'clients': [{'email': f'n{n:012d}', 'password': key(n, size)} for n in numbers]}


def spoiled(**client):
    """Two people, the second with this instead."""
    doc = people(1, 2)
    doc['clients'][1].update(client)
    return doc


class TestTheList:
    def test_the_first_list(self, de):
        assert de.take(people(1, 2)) == (0, 'installed 2 clients, backup active')
        [inbound] = de.config()['inbounds']
        assert (inbound['listen'], inbound['port'], inbound['protocol']) == ('127.0.0.1', 18444, 'shadowsocks')
        assert inbound['settings'] == {'method': AES128, 'password': key(255), 'network': 'tcp,udp',
                                       'clients': people(1, 2)['clients']}
        assert de.calls('systemctl') == ['systemctl restart nekovpn-de-backup']
        assert stat.S_IMODE(de.cfg.stat().st_mode) == 0o600
        # what was tried is what was put in place, and nothing else is left there
        assert (de.path / 'tried.json').read_bytes() == de.cfg.read_bytes()
        assert os.listdir(de.path / 'etc') == ['config.json']

    def test_the_same_list_restarts_nothing(self, de):
        """A restart cuts whoever is on the spare."""
        de.take(people(1, 2))
        before = de.cfg.stat()
        assert de.take(people(1, 2)) == (0, 'unchanged, 2 clients, backup active')
        assert (de.cfg.stat().st_ino, de.cfg.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
        assert len(de.calls('systemctl')) == len(de.calls('xray')) == 1

    def test_an_edit_is_taken(self, de):
        de.take(people(1, 2))
        assert de.take(people(1, 3)) == (0, 'installed 2 clients, backup active')
        assert de.config()['inbounds'][0]['settings']['clients'] == people(1, 3)['clients']
        assert len(de.calls('systemctl')) == 2

    def test_keys_of_32_bytes(self, de):
        assert de.take(people(1, method=AES256, size=32))[0] == 0
        assert de.take(people(1, method=AES256))[1] == 'refused: server key'

    def test_what_exit_does_not_decide(self, de):
        """Whatever else the list says, only its people and keys are used."""
        doc = people(1)
        doc.update(listen='0.0.0.0', port=1, outbounds=[], routing={'rules': []})
        doc['clients'][0]['level'] = 9
        assert de.take(doc)[0] == 0
        there = de.config()
        assert de.take(people(1)) == (0, 'unchanged, 1 clients, backup active')
        assert there['inbounds'][0]['listen'] == '127.0.0.1'
        assert [o['protocol'] for o in there['outbounds']] == ['freedom', 'blackhole']
        assert there['routing']['rules'] == [
            {'type': 'field', 'port': '62789,11111,8081', 'outboundTag': 'blocked'},
            {'type': 'field', 'ip': ['geoip:private'], 'outboundTag': 'blocked'},
            {'type': 'field', 'protocol': ['bittorrent'], 'outboundTag': 'blocked'}]


class TestItsOwnAddresses:
    """Asked of the host at every list, IPv6 too: a move of DE leaves
    nothing open."""

    def closed(self, de):
        return de.config()['outbounds'][0]['settings'].get('finalRules')

    def test_are_asked_of_the_host(self, de):
        de.take(people(1))
        assert self.closed(de) == [{'action': 'block', 'ip': OWN}]
        assert de.calls('hostname') == ['hostname -I']

    def test_a_move_is_in_the_next_list(self, de):
        de.take(people(1))
        de.set(addresses=ADDRESSES.replace('198.51.99.7', '198.51.99.8'))
        assert de.take(people(1)) == (0, 'installed 1 clients, backup active')
        assert self.closed(de)[0]['ip'] == ['198.51.99.8', '2a0e:97c0::a']

    def test_other_peoples_containers_restart_nothing(self, de):
        """Docker's networks come and go on DE; private addresses are closed
        by geoip:private and by freedom itself."""
        de.take(people(1))
        de.set(addresses='2a0e:97c0::a 172.19.0.1 198.51.99.7\n')
        assert de.take(people(1)) == (0, 'unchanged, 1 clients, backup active')

    def test_a_host_with_private_ones_only(self, de):
        """No rule at all: one with an empty list is not a rule about nothing."""
        de.set(addresses='10.0.0.1\n')
        assert de.take(people(1))[0] == 0 and self.closed(de) is None

    @pytest.mark.parametrize('files', [
        {'rc_hostname': '1'}, {'addresses': '\n'}, {'addresses': 'hostname: invalid option\n'}])
    def test_that_do_not_read_open_nothing(self, de, files):
        de.set(**files)
        assert de.take(people(1)) == (1, "refused: this host's own addresses do not read")
        assert not de.cfg.exists() and de.calls('systemctl') == []


class TestARefusal:
    """All or nothing: the spare goes on with the list it has."""

    CASES = {
        'not json': [b'{"method": ', b''],
        'method': [[1], 'text', {}, dict(people(1), method='aes-128-gcm'), dict(people(1), method=None)],
        'server key': [dict(people(1), password=k) for k in ('', None, key(1, 15), key(1, 17), 'KEY-MARKER')],
        'client list': [dict(people(), clients=c) for c in ([], None, {'a': 1})] + [people(*range(5001))],
        'client name': [spoiled(email=e) for e in (
            None, 7, '', 'a b', 'имя', 'a"b', 'x' * 129, 'n000000000001', 'name\n')]
        + [dict(people(1), clients=['KEY-MARKER'])],
        'client key': [spoiled(password=k) for k in (
            None, 5, '', key(2, 15), key(2, 17), key(2, 32), 'KEY-MARKER', 'ключ')],
    }

    @pytest.mark.parametrize('why, doc', [(w, d) for w, docs in CASES.items() for d in docs])
    def test_what_is_wrong_and_nothing_more(self, de, why, doc):
        de.take(people(1))
        before, restarts = de.cfg.read_bytes(), de.calls('systemctl')
        assert de.take(doc) == (1, f'refused: {why}')
        assert de.cfg.read_bytes() == before and de.calls('systemctl') == restarts

    def test_xray_does_not_take_the_config(self, de):
        de.take(people(1))
        before = de.cfg.read_bytes()
        de.set(rc_xray='23', xray_says='Xray 26.6.22\nFailed to start: main: bad config\n')
        assert de.take(people(2)) == (1, 'refused: xray -test: Failed to start: main: bad config')
        assert de.cfg.read_bytes() == before and os.listdir(de.path / 'etc') == ['config.json']
        assert len(de.calls('systemctl')) == 1


class TestTheSpareItself:
    def test_one_that_dies_at_its_start(self, de):
        """systemd calls it active at every try; exit must not take the list
        for delivered."""
        de.set(dies='')
        assert de.take(people(1)) == (1, 'installed 1 clients, backup down')
        assert de.take(people(1)) == (1, 'unchanged, 1 clients, backup down')

    def test_one_that_is_down_is_started(self, de):
        de.take(people(1))
        (de.path / 'up').unlink()
        assert de.take(people(1)) == (0, 'unchanged, 1 clients, backup active')
        assert len(de.calls('systemctl')) == 2

    def test_one_that_takes_a_second_to_come_up(self, de):
        de.set(dies='')
        de.mod.UP_WITHIN_S = 5
        threading.Timer(0.6, lambda: de.set(up='')).start()
        assert de.take(people(1)) == (0, 'installed 1 clients, backup active')

    def test_listening_is_a_connection(self):
        mod = load()
        with socket.create_server(('127.0.0.1', 0)) as s:
            mod.PORT = s.getsockname()[1]
            assert mod.listens() is True
        assert mod.listens() is False


def test_what_exit_sends_de_takes(de, tmp_path):
    """The two scripts together: a real list of push, its answer back."""
    db = PanelDb(str(tmp_path / 'x-ui.db'))
    for n in (1, 2, 3):
        db.client(n)
    db.run("UPDATE clients SET email = 'имя с пробелом' WHERE id = 2")      # DE would refuse such a name
    db.run("UPDATE clients SET password = '' WHERE id = 3")
    payload, left_out = push_mod.people(db.path, 1_800_000_000)
    assert left_out == ['user_3@panel.test']
    rc, said = de.take(payload)
    assert (rc, said) == (0, 'installed 2 clients, backup active')
    ssh = tmp_path / 'bin' / 'ssh'
    ssh.write_text(f'#!/bin/sh\ncat >/dev/null\necho "{said}"\n')
    ssh.chmod(0o755)
    de.monkeypatch.setenv('PATH', f'{tmp_path / "bin"}:{os.environ["PATH"]}')
    assert push_mod.send(payload, str(tmp_path)) == said


def test_as_sshd_runs_it():
    """The file itself, as a program: its first line, with this Python. It
    refuses before it looks at the host."""
    assert SCRIPT.read_text().startswith('#!/usr/bin/python3 -I\n')
    r = subprocess.run([sys.executable, '-I', str(SCRIPT)], input=b'nonsense', capture_output=True, timeout=30)
    assert (r.returncode, r.stdout, r.stderr) == (1, b'refused: not json\n', b'')
