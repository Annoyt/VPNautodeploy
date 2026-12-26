"""scripts/xray_user_sync.py — the users the panel's xray lost come back
(AGENTS.md §87; docs/flows/11-monitoring-dpi.md, part 11).

The panel's records are a real sqlite file with 3x-ui 3.4.0's tables (the
columns the script reads); the running xray is a fake that holds a set of
names per inbound. What the real panel and the real xray do is in
tests/integration/test_user_sync_stand.py (docker).
"""

import base64
import importlib.util
import json
import logging
import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'xray_user_sync.py'
NOW = 1_800_000_000
SS = 'inbound-8444'
AES128, AES256 = '2022-blake3-aes-128-gcm', '2022-blake3-aes-256-gcm'


def _load():
    spec = importlib.util.spec_from_file_location('xray_user_sync_test', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync_mod = _load()


def key(n: int, size: int = 16) -> str:
    return base64.b64encode(bytes([n % 256]) * size).decode()


class PanelDb:
    """x-ui.db as far as the script reads it."""

    def __init__(self, path):
        self.path = path
        with self.open() as db:
            db.executescript('''
                CREATE TABLE inbounds (id INTEGER PRIMARY KEY, enable NUMERIC, tag TEXT,
                                       protocol TEXT, settings TEXT, node_id INTEGER,
                                       port INTEGER);
                CREATE TABLE clients (id INTEGER PRIMARY KEY, email TEXT, password TEXT,
                                      enable NUMERIC, total_gb INTEGER, expiry_time INTEGER);
                CREATE TABLE client_inbounds (client_id INTEGER, inbound_id INTEGER);
                CREATE TABLE client_traffics (id INTEGER PRIMARY KEY, enable NUMERIC, email TEXT,
                                              up INTEGER, down INTEGER, expiry_time INTEGER,
                                              total INTEGER);
            ''')
        self.inbound(1, 'inbound-443', 'vless', {'decryption': 'none'}, port=443)
        self.inbound(5, SS, 'shadowsocks', {'method': AES128, 'password': key(255)}, port=8444)

    def open(self):
        return sqlite3.connect(self.path)

    def run(self, sql, *args):
        with self.open() as db:
            db.execute(sql, args)

    def inbound(self, id_, tag, protocol, settings, enable=1, node_id=None, port=None):
        self.run('INSERT INTO inbounds VALUES (?,?,?,?,?,?,?)', id_, enable, tag, protocol,
                 json.dumps(settings), node_id, port)

    def client(self, n, *, inbounds=(1, 5), enable=1, on=1, up=0, down=0, total=0,
               expiry=0, password=None, traffic=True):
        email = f'user_{n}@panel.test'
        self.run('INSERT INTO clients VALUES (?,?,?,?,?,?)', n, email,
                 key(n) if password is None else password, enable, total, expiry)
        for i in inbounds:
            self.run('INSERT INTO client_inbounds VALUES (?,?)', n, i)
        if traffic:
            self.run('INSERT INTO client_traffics VALUES (?,?,?,?,?,?,?)', n, on, email, up,
                     down, expiry, total)
        return email


class FakeXray:
    """The running xray: who each inbound lets in. ``before_look`` runs ahead
    of the n-th ``users`` call: what the panel does meanwhile."""

    def __init__(self, **inbounds):
        self.inbounds = {t.replace('_', '-'): set(u) for t, u in inbounds.items()}
        self.calls, self.looks, self.before_look = [], 0, {}
        self.down = False

    def users(self, tag):
        self.looks += 1
        if self.looks in self.before_look:
            self.before_look[self.looks]()
        if self.down:
            raise sync_mod.Trouble('xray api inbounduser: connection refused')
        return set(self.inbounds[tag])

    def add(self, tag, method, users):
        self.calls.append(('add', tag, method, dict(users)))
        self.inbounds[tag] |= set(users)

    def remove(self, tag, email):
        self.calls.append(('remove', tag, email))
        was_in = email in self.inbounds[tag]
        self.inbounds[tag].discard(email)
        return was_in


class Box:
    def __init__(self, tmp_path):
        self.db = PanelDb(str(tmp_path / 'x-ui.db'))
        self.state_dir = tmp_path / 'state'
        self.state_dir.mkdir()
        self.xray = FakeXray(inbound_443=(), inbound_8444=())
        self.now, self.slept = NOW, []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def make(self):
        return sync_mod.Sync({'USER_SYNC_DB': self.db.path,
                              'USER_SYNC_STATE_DIR': str(self.state_dir)},
                             xray=self.xray, clock=lambda: self.now, sleep=self.sleep)

    def sync(self):
        return self.make().sync()

    def state(self):
        return json.loads((self.state_dir / 'state.json').read_text())

    def let_in(self, *emails):
        self.xray.inbounds[SS] |= set(emails)

    def added(self):
        return [sorted(c[3]) for c in self.xray.calls if c[0] == 'add']


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


label = sync_mod.label_for


class TestTheLostComeBack:
    def test_a_quiet_minute_touches_nothing(self, box):
        box.let_in(box.db.client(1), box.db.client(2))
        assert box.sync() == 0
        assert box.xray.calls == [] and box.slept == []
        s = box.state()
        assert (s['ok'], s['lost'], s['wanted'], s['extra']) == (True, {}, 2, 0)
        assert s['looked_at'] == s['at'] == NOW

    def test_the_lost_one_is_added_with_the_panels_key(self, box):
        """24.12.2026: a new term in the panel, and the payer was out of stls
        for seven hours."""
        a, b = box.db.client(1), box.db.client(2)
        box.let_in(b)
        assert box.sync() == 0
        assert box.xray.calls == [('add', SS, AES128, {a: key(1)})]
        assert box.xray.inbounds[SS] == {a, b}
        s = box.state()
        assert (s['lost'], s['back'], s['back_at']) == ({}, 1, NOW + sync_mod.SETTLE_S)

    def test_everybody_lost_comes_back_in_one_call(self, box):
        """The 1st of the month: the renewal edits every key (§87, the stand)."""
        everyone = [box.db.client(n) for n in range(1, 91)]
        assert box.sync() == 0
        assert box.added() == [sorted(everyone)]
        assert box.state()['back'] == 90

    def test_out_for_a_moment_is_not_lost(self, box):
        """The panel's own edit: out and back within the settle time."""
        a = box.db.client(1)
        box.xray.before_look[2] = lambda: box.let_in(a)
        assert box.sync() == 0
        assert box.xray.calls == [] and box.slept == [sync_mod.SETTLE_S]
        assert box.state()['lost'] == {}

    def test_a_key_that_ran_out_is_not_brought_back(self, box):
        """The panel takes it out of xray first and marks the record second."""
        a, b = box.db.client(1), box.db.client(2)
        box.let_in(b)
        box.xray.before_look[2] = lambda: box.db.run(
            'UPDATE client_traffics SET enable = 0 WHERE email = ?', a)
        assert box.sync() == 0
        assert box.xray.calls == [] and box.xray.inbounds[SS] == {b}

    def test_lost_after_the_first_look_waits_for_its_own_second_look(self, box):
        """Missing once is not enough, whoever else is being brought back."""
        a, b = box.db.client(1), box.db.client(2)
        box.let_in(b)
        box.xray.before_look[2] = lambda: box.xray.inbounds[SS].discard(b)
        assert box.sync() == 1
        assert box.added() == [[a]]
        assert box.state()['lost'] == {label(b): NOW + sync_mod.SETTLE_S}
        assert box.sync() == 0
        assert box.added() == [[a], [b]]

    def test_turned_off_while_it_was_being_added(self, box, caplog):
        a, b = box.db.client(1), box.db.client(2)
        real_add = box.xray.add

        def add(tag, method, users):
            real_add(tag, method, users)
            box.db.run('UPDATE clients SET enable = 0 WHERE email = ?', a)
        box.xray.add = add
        caplog.set_level(logging.INFO)
        assert box.sync() == 0
        assert box.xray.inbounds[SS] == {b}
        assert ('remove', SS, a) in box.xray.calls
        assert box.state()['back'] == 1
        assert f'{label(a)} was turned off or given a new key meanwhile, taken out again' in caplog.text

    def test_the_panel_was_quicker_to_take_it_out(self, box, caplog):
        a = box.db.client(1)

        def add(tag, method, users):
            box.db.run('UPDATE clients SET enable = 0 WHERE email = ?', a)
        box.xray.add = add
        caplog.set_level(logging.INFO)
        assert box.sync() == 0
        assert 'meanwhile, the panel took it out' in caplog.text

    def test_given_a_new_key_while_it_was_being_added(self, box):
        """xray would go on taking the old key and refusing the new one, and by
        its names nobody would be missing."""
        a = box.db.client(1)
        real_add = box.xray.add

        def add(tag, method, users):
            real_add(tag, method, users)
            box.db.run('UPDATE clients SET password = ? WHERE email = ?', key(9), a)
        box.xray.add = add
        assert box.sync() == 1
        assert box.xray.inbounds[SS] == set() and box.state()['back'] is None
        box.xray.add = real_add
        assert box.sync() == 0
        assert box.xray.calls[-1] == ('add', SS, AES128, {a: key(9)})

    def test_it_removes_nobody_it_did_not_add(self, box):
        a, b = box.db.client(1), box.db.client(2, enable=0)
        box.let_in(b, 'stranger@panel.test')
        assert box.sync() == 0
        assert [c[0] for c in box.xray.calls] == ['add']
        assert box.xray.inbounds[SS] == {a, b, 'stranger@panel.test'}
        assert box.state()['extra'] == 2


class TestWhoIsWanted:
    def users(self, box):
        return sync_mod.wanted(box.db.path, NOW)

    def test_the_panels_rule(self, box):
        """GetXrayConfig: attached, on in ``clients``, not off in
        ``client_traffics``; and not what the panel is about to turn off."""
        keep = {box.db.client(1), box.db.client(2, traffic=False),
                box.db.client(3, up=4, down=5, total=10, expiry=(NOW + 60) * 1000),
                box.db.client(4, expiry=-86_400_000)}      # its term starts at first use
        box.db.client(5, enable=0)
        box.db.client(6, on=0)
        box.db.client(7, inbounds=(1,))
        box.db.client(8, up=4, down=6, total=10)
        box.db.client(9, expiry=(NOW - 1) * 1000)
        assert set(self.users(box)[SS]['users']) == keep

    def test_only_shadowsocks_2022_of_this_node(self, box):
        """The other protocols take the panel's edit; another node's inbound is
        not in this xray, an inbound turned off is not in any."""
        box.db.inbound(6, 'inbound-6', 'shadowsocks', {'method': 'aes-256-gcm'})
        box.db.inbound(7, 'inbound-7', 'shadowsocks', {'method': AES128}, enable=0)
        box.db.inbound(8, 'inbound-8', 'shadowsocks', {'method': AES128}, node_id=2)
        box.db.inbound(9, 'inbound-9', 'shadowsocks', {'method': AES256})
        box.db.client(1, inbounds=(1, 5, 6, 7, 8, 9))
        assert set(self.users(box)) == {SS, 'inbound-9'}

    def test_the_database_is_only_read(self, box):
        box.db.client(1)
        before = Path(box.db.path).read_bytes()
        os.chmod(box.db.path, 0o400)
        assert box.sync() == 0
        assert Path(box.db.path).read_bytes() == before


class TestWhatCannotBeDone:
    def test_xray_that_does_not_answer(self, box):
        """Nothing is added blindly; what was known stays known."""
        a = box.db.client(1, password='')
        assert box.sync() == 1
        first = box.state()
        assert first['lost'] == {label(a): NOW + sync_mod.SETTLE_S}
        box.now += 60
        box.xray.down = True
        assert box.sync() == 1
        s = box.state()
        assert s['ok'] is False and 'connection refused' in s['error']
        assert (s['lost'], s['looked_at']) == (first['lost'], first['looked_at'])
        assert s['at'] == box.now and box.xray.calls == []

    @pytest.mark.parametrize('spoil', [
        lambda db: os.unlink(db.path),
        lambda db: db.run('DROP TABLE client_inbounds'),
        lambda db: Path(db.path).write_bytes(b'not a database, long enough to be read as one' * 40),
        lambda db: db.run("UPDATE inbounds SET settings = '{\"password\": \"s3cr3t-key' WHERE id = 5"),
    ])
    def test_a_database_that_does_not_read(self, box, spoil, caplog):
        box.db.client(1)
        spoil(box.db)
        assert box.sync() == 1
        s = box.state()
        assert s['ok'] is False and s['error'].startswith("the panel's database does not")
        assert box.xray.calls == [] and 's3cr3t' not in caplog.text + json.dumps(s)
        assert not Path(box.db.path).exists() or Path(box.db.path).stat().st_size

    @pytest.mark.parametrize('method, a_key, fits', [
        (AES128, key(7, 16), True), (AES128, key(7, 15), False), (AES128, key(7, 32), True),
        (AES256, key(7, 32), True), (AES256, key(7, 31), False), (AES256, key(7, 16), False),
        (AES128, '', False), (AES256, 'not base64!', False)])
    def test_which_key_xray_takes(self, method, a_key, fits):
        """A longer one it shortens itself (xray 26.6.22 on the stand)."""
        assert sync_mod.key_fits(method, a_key) is fits

    @pytest.mark.parametrize('bad', ['', 'not base64!', key(7, 15)])
    def test_a_key_that_does_not_fit_holds_nobody_else_up(self, box, bad):
        """Sent along, it would leave everybody added with it or after it
        listed and not let in."""
        a, b = box.db.client(1, password=bad), box.db.client(2)
        assert box.sync() == 1
        assert box.added() == [[b]]
        assert box.state()['lost'] == {label(a): NOW + sync_mod.SETTLE_S}

    def test_how_long_somebody_is_lost(self, box):
        """The healthcheck pages by the time since the first miss."""
        a = box.db.client(1, password='')
        box.sync()
        since = box.state()['lost'][label(a)]
        for _ in range(3):
            box.now += 60
            box.sync()
        assert box.state()['lost'] == {label(a): since}
        box.db.run('UPDATE clients SET password = ? WHERE email = ?', key(1), a)
        assert box.sync() == 0
        assert box.state()['lost'] == {}


FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read() if '-i' in sys.argv else None
with open(os.environ['FAKE_LOG'], 'a') as f:
    f.write(json.dumps({'argv': sys.argv[1:], 'stdin': stdin}) + '\n')
answer = json.load(open(os.environ['FAKE_ANSWER']))
print(answer.get('out', ''))
print(answer.get('err', ''), file=sys.stderr)
sys.exit(answer.get('rc', 0))
'''


@pytest.fixture
def docker(tmp_path, monkeypatch):
    exe = tmp_path / 'docker'
    exe.write_text(FAKE_DOCKER.replace('/usr/bin/env python3', sys.executable))
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv('FAKE_LOG', str(tmp_path / 'log'))
    monkeypatch.setenv('FAKE_ANSWER', str(tmp_path / 'answer'))

    class Docker:
        xray = sync_mod.Xray(docker=str(exe))

        def answers(self, **kw):
            (tmp_path / 'answer').write_text(json.dumps(kw))

        def calls(self):
            return [json.loads(l) for l in (tmp_path / 'log').read_text().splitlines()]
    d = Docker()
    d.answers()
    return d


class TestTheXrayCalls:
    BASE = ['exec', '3x-ui', '/app/bin/xray-linux-amd64', 'api']

    def test_who_is_in(self, docker):
        docker.answers(out=json.dumps({'users': [{'email': 'a@x', 'account': {}}, {'email': 'b@x'}]}))
        assert docker.xray.users(SS) == {'a@x', 'b@x'}
        assert docker.calls()[0]['argv'] == self.BASE + [
            'inbounduser', '--server=127.0.0.1:62789', '-tag=inbound-8444']

    @pytest.mark.parametrize('out', ['', '{}', '{"users": []}'])
    def test_nobody_is_in(self, docker, out):
        docker.answers(out=out)
        assert docker.xray.users(SS) == set()

    @pytest.mark.parametrize('answer', [
        {'rc': 1, 'err': 'failed to get inbound user: handler not found: inbound-8444'},
        {'out': 'not json'}, {'out': '{"users": [{"name": "a"}]}'}, {'out': '[1]'}])
    def test_an_answer_that_does_not_read_is_not_an_empty_inbound(self, docker, answer):
        docker.answers(**answer)
        with pytest.raises(sync_mod.Trouble):
            docker.xray.users(SS)

    @pytest.mark.parametrize('method,size', [(AES128, 16), (AES256, 32)])
    def test_adding(self, docker, method, size):
        """Keys and names go through stdin, never the command line."""
        docker.xray.add(SS, method, {'a@x': key(1), 'b@x': key(2)})
        call, = docker.calls()
        assert call['argv'] == ['exec', '-i'] + self.BASE[1:] + [
            'adu', '--server=127.0.0.1:62789', 'stdin:']
        inbound, = json.loads(call['stdin'])['inbounds']
        assert (inbound['tag'], inbound['protocol']) == (SS, 'shadowsocks')
        assert inbound['settings']['clients'] == [{'email': 'a@x', 'password': key(1)},
                                                  {'email': 'b@x', 'password': key(2)}]
        assert inbound['settings']['method'] == method
        assert base64.b64decode(inbound['settings']['password']) == bytes(size)

    @pytest.mark.parametrize('said, was_in', [
        ('Removed 1 user(s) in total.', True),
        ('proxy/shadowsocks_2022: User a@x not found.\nRemoved 0 user(s) in total.', False)])
    def test_removing(self, docker, said, was_in):
        """xray exits 0 either way."""
        docker.answers(out='remove user: a@x\n' + said)
        assert docker.xray.remove(SS, 'a@x') is was_in
        assert docker.calls()[0]['argv'] == self.BASE + [
            'rmu', '--server=127.0.0.1:62789', '-tag=inbound-8444', 'a@x']

    def test_a_refusal_does_not_quote_the_user(self, docker):
        docker.answers(rc=1, err='failed to add a@x key=AAAA')
        for call in (lambda: docker.xray.add(SS, AES128, {'a@x': key(1)}),
                     lambda: docker.xray.remove(SS, 'a@x')):
            with pytest.raises(sync_mod.Trouble) as e:
                call()
            assert 'a@x' not in str(e.value) and 'exit 1' in str(e.value)

    def test_the_database_is_where_the_container_has_it(self, docker):
        """After the panel moved, a fixed path would go on reading the old
        file, and bring back users turned off since."""
        docker.answers(out='/srv/panel')
        assert docker.xray.database() == '/srv/panel/x-ui.db'
        [call] = docker.calls()
        assert call['argv'][:2] == ['inspect', '-f'] and call['argv'][3:] == ['3x-ui']
        assert '/etc/x-ui' in call['argv'][2]

    @pytest.mark.parametrize('answer, why', [
        ({'rc': 1, 'err': 'Error: No such object: 3x-ui'}, 'No such object'),
        ({'out': ''}, 'nothing is mounted')])
    def test_no_database_to_be_found(self, docker, answer, why):
        docker.answers(**answer)
        with pytest.raises(sync_mod.Trouble, match=why):
            docker.xray.database()

    def test_no_docker_at_all(self):
        with pytest.raises(sync_mod.Trouble):
            sync_mod.Xray(docker='/nonexistent/docker').users(SS)


class TestTheRun:
    def test_the_database_is_asked_of_docker_once_a_run(self, box):
        a = box.db.client(1)
        asked = []
        box.xray.database = lambda: asked.append(1) or box.db.path
        run = sync_mod.Sync({'USER_SYNC_STATE_DIR': str(box.state_dir)}, xray=box.xray,
                            clock=lambda: box.now, sleep=box.sleep)
        assert run.sync() == 0
        assert a in box.xray.inbounds[SS] and asked == [1]

    def test_no_name_and_no_key_in_the_log_or_the_state(self, box, caplog):
        caplog.set_level(logging.INFO)
        a, b = box.db.client(1), box.db.client(2, password='')
        box.sync()
        said = caplog.text + (box.state_dir / 'state.json').read_text()
        assert 'brought back 1' in said and label(b) in said
        for secret in (a, b, key(1), 'panel.test'):
            assert secret not in said
        assert stat.S_IMODE((box.state_dir / 'state.json').stat().st_mode) == 0o600

    def test_one_run_at_a_time(self, box, monkeypatch):
        import fcntl
        monkeypatch.setattr(sync_mod.Sync, 'sync', lambda self: pytest.fail('ran under the lock'))
        with open(box.state_dir / 'lock', 'w') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            assert sync_mod.main(['sync'], {'USER_SYNC_DB': box.db.path,
                                            'USER_SYNC_STATE_DIR': str(box.state_dir)}) == 0

    def test_a_run_by_hand_before_the_timers_first(self, box, monkeypatch):
        """systemd makes the state directory for the timer, nobody for a hand."""
        monkeypatch.setattr(sync_mod.Sync, 'sync', lambda self: 0)
        new = box.state_dir / 'not' / 'yet'
        assert sync_mod.main(['sync'], {'USER_SYNC_DB': box.db.path,
                                        'USER_SYNC_STATE_DIR': str(new)}) == 0
        assert stat.S_IMODE(new.stat().st_mode) == 0o700

    def test_status_looks_and_changes_nothing(self, box, capsys):
        a, b = box.db.client(1), box.db.client(2)
        box.let_in(b)
        assert box.make().status(names=False) == 1
        out = capsys.readouterr().out
        assert 'last look: never' in out and label(a) in out and a not in out
        assert box.make().status(names=True) == 1
        assert a in capsys.readouterr().out
        assert box.xray.calls == [] and not (box.state_dir / 'state.json').exists()
        box.let_in(a)
        assert box.make().status(names=False) == 0

    def test_status_says_who_and_why(self, box, capsys):
        """A key to issue anew, and somebody deleted on the panel's own page,
        whom xray goes on letting in (§87)."""
        a, b, gone = box.db.client(1, password=''), box.db.client(2), 'gone@panel.test'
        box.let_in(gone)
        assert box.make().status(names=True) == 1
        out = capsys.readouterr().out
        assert 'does not let in 2, lets in 1 it should not' in out
        assert f'  not let in: {a} (the key in the panel does not fit)\n' in out
        assert f'  not let in: {b}\n' in out and f'  should not be in: {gone}\n' in out
        box.make().status(names=False)
        out = capsys.readouterr().out
        assert f'  should not be in: {label(gone)}\n' in out and 'panel.test' not in out

    def test_a_spoiled_state_file_is_a_fresh_start(self, box):
        box.let_in(box.db.client(1))
        for text in ('', '[]', '{"lost": 5}'):
            (box.state_dir / 'state.json').write_text(text)
            assert box.sync() == 0
            assert box.state()['lost'] == {}
