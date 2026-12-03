"""Units on the nodes, the bot's side: ``bot/services/units.py`` and
``GET /api/units/users``, ``POST /api/units/report``, ``GET /api/admin/units``
(IMPROVEMENT_PLAN G1; the agent on the node is scripts/unit_agent.py).

Level 2: a REAL sqlite (Database in tmp_path) and the real WebAppServer
through aiohttp's test client. Pinned: the exit's token on both node routes;
the unit names; who is listed (the testers whose status holds a key, uuids
well formed, lowercased, once each, sorted by label); a read error answers
503, never an empty list; what a report stores; a batch counts once, by its
id, on the UTC day of its ts; a report replaces the addresses of the units
it names and no others; bad rows are skipped and counted, a malformed report
is a 400 with nothing stored, a failed store keeps nothing of the report;
the body limit; the dashboard's summary carries no uuid, label or address;
the tables go into backups.
"""

import importlib.util
import json
import logging
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import quote

import pytest
from aiohttp.test_utils import TestClient, TestServer

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.services import units
from bot.services.ssh_exit import username_for
from bot.utils.admin_token import make_admin_token

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

TOKEN = 'unit-report-token'
BOT_TOKEN = 'units-test-bot-token'
ADMIN = '42'

U_PAID = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'
U_DEMO = '0f9e8d7c-6b5a-4c3d-8e2f-1a0b9c8d7e6f'
U_TICKET = '22222222-2222-4333-8444-555555555555'
U_BANNED = '66666666-2222-4333-8444-555555555555'
U_NEW = '77777777-2222-4333-8444-555555555555'
U_UPPER = 'AAAAAAAA-2222-4333-8444-555555555555'
U_OTHER = '99999999-2222-4333-8444-555555555555'
U_NOBODY = '12345678-1234-4234-8234-123456789abc'
UUIDS = (U_PAID, U_DEMO, U_TICKET, U_BANNED, U_NEW, U_UPPER, U_OTHER, U_NOBODY)

ROWS = [
    # chat_id, status, uuid
    ('101', 'paid', U_PAID),
    ('102', 'demo', U_DEMO),
    ('103', 'support_topic', U_TICKET),
    ('104', 'banned', U_BANNED),
    ('105', 'new', U_NEW),
    ('106', 'paid', 'not-a-uuid'),
    ('107', 'paid', None),
    ('108', 'paid', U_PAID.upper()),   # the same key as 101 to xray: listed once
    ('109', 'demo', U_UPPER),          # listed lowercased
    ('201', 'paid', U_OTHER),          # not a tester
]
TESTERS = '101, 102 103,104\n105,,106 107 108 109 999'
LISTED = sorted([U_PAID, U_DEMO, U_TICKET, U_UPPER.lower()], key=username_for)

L_PAID, L_DEMO, L_NOBODY = (username_for(u) for u in (U_PAID, U_DEMO, U_NOBODY))

# 20:00 UTC on 2 December is 03:00 on the 3rd in Tomsk: the day is UTC's
NOW = datetime(2026, 12, 2, 20, 0, 0, tzinfo=timezone.utc).timestamp()
TS = int(NOW) - 60
DAY = '2026-12-02'
MIDNIGHT = int(datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp())
IMAGE = ('ghcr.io/xtls/xray-core:26.6.22@sha256:'
         '7ec1ff2ea903a1e0999ada29557eadec1447588a59fd3afae64b46f9ae4b7953')
PUBLIC = {'pbk': 'pub-key', 'sids': ['ab'], 'sni': ['dl.google.com'], 'port': 8601}
TABLES = ('unit_status', 'unit_traffic', 'unit_presence', 'unit_report_batches')


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    with d._connect() as conn:
        conn.executemany(
            "INSERT INTO users (chat_id, username, status, uuid) VALUES (?, ?, ?, ?)",
            [(cid, f'u{cid}', status, uuid) for cid, status, uuid in ROWS])
        conn.commit()
    d.set_setting(units.TESTERS_KEY, TESTERS)
    return d


def make_config(**over):
    cfg = dict(BOT_TOKEN=BOT_TOKEN, WEBAPP_URL='https://dash.example.com',
               DPI_REPORT_TOKEN=TOKEN, is_admin=lambda uid: str(uid) == ADMIN)
    cfg.update(over)
    return SimpleNamespace(**cfg)


@pytest.fixture
def srv(db):
    return WebAppServer(make_config(), db, xui_service=Mock())


@pytest.fixture
def clock(monkeypatch):
    """The units module's clock, fixed at NOW (the handlers pass no ``now``)."""
    monkeypatch.setattr(units, 'time', SimpleNamespace(time=lambda: NOW))


# ------------------------------------------------------------- helpers ----

def bid(n):
    return f'{n:032x}'


def status(name='reality-a', **over):
    st = {'name': name, 'kind': 'vless-reality', 'state': 'running', 'image': IMAGE,
          'started_at': '2026-12-02T19:00:00.123456789Z', 'port': 8601,
          'public': dict(PUBLIC), 'users': 2, 'mem_kb': 23456,
          'config_hash': 'c0ffee0123456789'}
    st.update(over)
    return st


def row(label, up, down, unit='reality-a'):
    return {'unit': unit, 'label': label, 'up': up, 'down': down}


def batch(n, ts, *rows):
    return {'id': bid(n), 'ts': ts, 'rows': list(rows)}


def online(label, *ips, unit='reality-a'):
    return {'unit': unit, 'label': label,
            'ips': [{'ip': ip, 'last_seen': seen} for ip, seen in ips]}


def report(units_=(), online_=(), traffic=(), node='exit'):
    return {'node': node, 'units': list(units_), 'online': list(online_),
            'traffic': list(traffic)}


def store(db, payload, now=NOW):
    return units.store_report(db, payload, now=now)


ORDER = {'unit_status': 'node, unit', 'unit_traffic': 'day, node, unit, label',
         'unit_presence': 'node, unit, label', 'unit_report_batches': 'id'}


def table(db, name):
    units.ensure_tables(db)
    conn = db._connect()
    try:
        return [dict(r) for r in conn.execute(f'SELECT * FROM {name} ORDER BY {ORDER[name]}')]
    finally:
        conn.close()


def traffic_of(db):
    return [(r['day'], r['node'], r['unit'], r['label'], r['chat_id'], r['up'], r['down'])
            for r in table(db, 'unit_traffic')]


def presence_of(db):
    return {(r['node'], r['unit'], r['label']): r for r in table(db, 'unit_presence')}


def ips_of(presence_row):
    return json.loads(presence_row['ips_json'])


def nothing_stored(db):
    return all(table(db, name) == [] for name in TABLES)


async def get_users(srv, params, token=TOKEN):
    headers = {} if token is None else {'X-DPI-Token': token}
    async with TestClient(TestServer(srv.app)) as client:
        resp = await client.get('/api/units/users', params=params, headers=headers)
        return resp.status, await resp.json(), resp.headers


async def post_report(srv, body, token=TOKEN):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['X-DPI-Token'] = token
    async with TestClient(TestServer(srv.app)) as client:
        resp = await client.post('/api/units/report', data=data, headers=headers)
        return resp.status, await resp.json()


def nekoadmin(**creds):
    """The header the dashboard sends (authHeader in app.js)."""
    return {'Authorization': 'NekoAdmin ' + '&'.join(
        f'{k}={quote(v, safe="")}' for k, v in creds.items())}


async def get_admin(srv, headers=None):
    async with TestClient(TestServer(srv.app)) as client:
        resp = await client.get('/api/admin/units', headers=headers or {})
        return resp.status, await resp.text()


# --------------------------------------------------------------- routes ----

def test_the_routes(srv):
    routes = {(r.method, r.resource.canonical) for r in srv.app.router.routes()}
    assert {('GET', '/api/units/users'), ('POST', '/api/units/report'),
            ('GET', '/api/admin/units')} <= routes


class TestToken:

    @pytest.mark.asyncio
    @pytest.mark.parametrize('token', [None, '', 'nope', TOKEN + 'x'])
    async def test_the_node_routes_need_the_exit_token(self, srv, db, token):
        status_, body, _ = await get_users(srv, [('unit', 'reality-a')], token=token)
        assert (status_, body) == (403, {'ok': False})
        status_, body = await post_report(
            srv, report([status()], traffic=[batch(1, TS, row(L_PAID, 1, 1))]), token=token)
        assert (status_, body) == (403, {'ok': False})
        assert nothing_stored(db)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('handler', ['handle_units_users', 'handle_units_report'])
    async def test_a_non_ascii_token_is_403_not_500(self, srv, handler):
        req = Mock()
        req.headers = {'X-DPI-Token': 'тук'}
        assert (await getattr(srv, handler)(req)).status == 403

    @pytest.mark.asyncio
    async def test_no_token_configured_opens_nothing(self, db):
        server = WebAppServer(make_config(DPI_REPORT_TOKEN=''), db, xui_service=Mock())
        for handler in (server.handle_units_users, server.handle_units_report):
            req = Mock()
            req.headers = {'X-DPI-Token': ''}
            assert (await handler(req)).status == 403


# ---------------------------------------------------------- unit names ----

class TestUnitNames:

    def test_the_rule(self):
        assert units.unit_names(['reality-a']) == ['reality-a']
        assert units.unit_names(['a', 'b-2', 'a']) == ['a', 'b-2']          # once each
        assert units.unit_names(['a' + 'b' * 31]) == ['a' + 'b' * 31]       # 32 characters
        sixteen = [f'u{i}' for i in range(16)]
        assert units.unit_names(sixteen) == sixteen
        for bad in ([], sixteen + ['u16'], [''], ['Reality'], ['1st'], ['-a'], ['a_b'],
                    ['a.b'], ['a,b'], ['a b'], ['a\n'], ['a' * 33], ['ок'], [None]):
            assert units.unit_names(bad) is None, bad

    @pytest.mark.asyncio
    @pytest.mark.parametrize('params', [
        [], [('unit', '')], [('unit', 'Reality')], [('unit', 'a\n')], [('unit', 'a,b')],
        [('unit', 'ok'), ('unit', 'bad_name')], [('unit', f'u{i}') for i in range(17)],
        [('units', 'reality-a')],
    ])
    async def test_a_bad_list_is_400(self, srv, params):
        status_, body, _ = await get_users(srv, params)
        assert status_ == 400
        assert body['ok'] is False and 'units' not in body
        assert body['error'].startswith('unit: 1-16 names')


# --------------------------------------------------------- who is listed ----

class TestWhoIsListed:

    def test_the_testers_with_a_key(self, db):
        payload = units.users_payload(db, ['reality-a', 'hy2-a'])
        assert set(payload) == {'units'}
        assert set(payload['units']) == {'reality-a', 'hy2-a'}
        for unit in payload['units'].values():
            assert unit == {'audience': 'testers',
                            'users': [{'uuid': u, 'label': username_for(u)} for u in LISTED]}
        labels = [u['label'] for u in payload['units']['reality-a']['users']]
        assert labels == sorted(labels)

    @pytest.mark.asyncio
    async def test_over_http(self, srv):
        status_, body, headers = await get_users(
            srv, [('unit', 'reality-a'), ('unit', 'hy2-a'), ('unit', 'reality-a')])
        assert status_ == 200
        assert headers['Cache-Control'] == 'no-store'
        assert body['ok'] is True
        assert list(body['units']) == ['reality-a', 'hy2-a']
        for unit in body['units'].values():
            assert unit['audience'] == 'testers'
            assert [u['uuid'] for u in unit['users']] == LISTED
            assert all(u['label'] == username_for(u['uuid']) for u in unit['users'])

    def test_the_status_decides(self, db):
        with db._connect() as conn:
            conn.execute("UPDATE users SET status = 'banned' WHERE chat_id = '101'")
            conn.execute("UPDATE users SET status = 'paid' WHERE chat_id IN ('104', '105')")
            conn.commit()
        listed = {u['uuid'] for u in units.users_payload(db, ['a'])['units']['a']['users']}
        # 108 holds 101's key in capitals, still paid: the key stays listed
        assert listed == {U_PAID, U_DEMO, U_TICKET, U_UPPER.lower(), U_BANNED, U_NEW}
        with db._connect() as conn:
            conn.execute("UPDATE users SET status = 'banned' WHERE chat_id = '108'")
            conn.commit()
        listed = {u['uuid'] for u in units.users_payload(db, ['a'])['units']['a']['users']}
        assert U_PAID not in listed

    @pytest.mark.parametrize('stored', ['', '   ', ',', None])
    def test_no_testers_is_an_empty_list(self, db, stored):
        if stored is None:
            with db._connect() as conn:
                conn.execute("DELETE FROM app_settings WHERE key = ?", (units.TESTERS_KEY,))
                conn.commit()
        else:
            db.set_setting(units.TESTERS_KEY, stored)
        assert units.users_payload(db, ['a']) == {
            'units': {'a': {'audience': 'testers', 'users': []}}}

    def test_a_json_list_reads_the_same(self, db):
        db.set_setting(units.TESTERS_KEY, json.dumps([r[0] for r in ROWS[:9]] + ['999']))
        users = units.users_payload(db, ['a'])['units']['a']['users']
        assert [u['uuid'] for u in users] == LISTED
        assert units.parse_testers('["1", "2"] 3,4') == {'1', '2', '3', '4'}


class TestReadErrors:

    def test_a_broken_settings_table_raises(self, db):
        with db._connect() as conn:
            conn.execute("DROP TABLE app_settings")
            conn.commit()
        # the tolerant reader takes the failed read for "no setting"...
        assert db.get_setting(units.TESTERS_KEY) is None
        # ...which would list nobody: this one raises instead
        with pytest.raises(sqlite3.Error):
            units.users_payload(db, ['a'])

    @pytest.mark.asyncio
    @pytest.mark.parametrize('breakage', [
        "DROP TABLE app_settings", "ALTER TABLE users RENAME TO users_gone"])
    async def test_a_read_error_is_503_never_an_empty_list(self, srv, db, breakage):
        with db._connect() as conn:
            conn.execute(breakage)
            conn.commit()
        status_, body, _ = await get_users(srv, [('unit', 'reality-a')])
        assert (status_, body) == (503, {'ok': False})


# --------------------------------------------------------------- report ----

class TestReport:

    def test_a_report_is_stored(self, db):
        hy2 = status('hy2-a', kind='hy2', state='stopped', started_at='', port=None,
                     public=None, users=None, mem_kb=None, config_hash=None)
        result = store(db, report(
            [status(), hy2],
            [online(L_PAID, ('198.51.100.7', TS + 30), ('2001:db8::7', TS + 50))],
            [batch(1, TS, row(L_PAID, 1000, 5000), row(L_DEMO, 10, 20, unit='hy2-a'))]))
        assert result == {'acked': [bid(1)], 'skipped': 0}

        st = {r['unit']: r for r in table(db, 'unit_status')}
        assert {k: v for k, v in st['reality-a'].items() if k != 'public_json'} == {
            'node': 'exit', 'unit': 'reality-a', 'kind': 'vless-reality', 'state': 'running',
            'image': IMAGE, 'started_at': '2026-12-02T19:00:00.123456789Z', 'port': 8601,
            'users': 2, 'mem_kb': 23456, 'config_hash': 'c0ffee0123456789', 'updated_at': NOW}
        assert json.loads(st['reality-a']['public_json']) == PUBLIC
        assert {k: v for k, v in st['hy2-a'].items() if k not in ('node', 'unit')} == {
            'kind': 'hy2', 'state': 'stopped', 'image': IMAGE, 'started_at': None,
            'port': None, 'public_json': None, 'users': None, 'mem_kb': None,
            'config_hash': None, 'updated_at': NOW}

        [p] = presence_of(db).values()
        assert (p['node'], p['unit'], p['label'], p['chat_id']) == (
            'exit', 'reality-a', L_PAID, '101')
        assert ips_of(p) == [{'ip': '2001:db8::7', 'last_seen': TS + 50},   # latest first
                             {'ip': '198.51.100.7', 'last_seen': TS + 30}]
        assert (p['last_seen'], p['updated_at']) == (TS + 50, NOW)

        assert traffic_of(db) == [(DAY, 'exit', 'hy2-a', L_DEMO, '102', 10, 20),
                                  (DAY, 'exit', 'reality-a', L_PAID, '101', 1000, 5000)]
        assert table(db, 'unit_report_batches') == [{'id': bid(1), 'received_at': NOW}]

    @pytest.mark.asyncio
    async def test_over_http(self, srv, db, clock):
        body = report([status()], [online(L_PAID, ('198.51.100.7', TS))],
                      [batch(1, TS, row(L_PAID, 3, 4)), batch(2, TS, row(L_DEMO, 5, 6))])
        assert await post_report(srv, body) == (200, {'ok': True, 'acked': [bid(1), bid(2)],
                                                      'skipped': 0})
        assert [r['unit'] for r in table(db, 'unit_status')] == ['reality-a']
        assert len(presence_of(db)) == 1
        assert [t[3:] for t in traffic_of(db)] == [(L_DEMO, '102', 5, 6), (L_PAID, '101', 3, 4)]

    @pytest.mark.asyncio
    async def test_a_batch_counts_once(self, srv, db, clock):
        body = report(traffic=[batch(1, TS, row(L_PAID, 100, 200))])
        for _ in range(2):          # the answer was lost: the agent sends it again
            assert await post_report(srv, body) == (
                200, {'ok': True, 'acked': [bid(1)], 'skipped': 0})
        # twice in one report, next to one counted before
        twice = report(traffic=[batch(2, TS, row(L_PAID, 1, 2)), batch(2, TS, row(L_PAID, 1, 2)),
                                batch(1, TS, row(L_PAID, 100, 200))])
        assert store(db, twice)['acked'] == [bid(2), bid(1)]
        assert traffic_of(db) == [(DAY, 'exit', 'reality-a', L_PAID, '101', 101, 202)]

    def test_a_batch_id_is_kept_14_days(self, db):
        store(db, report(traffic=[batch(1, TS, row(L_PAID, 1, 1))]))
        store(db, report(traffic=[batch(1, TS, row(L_PAID, 1, 1))]), now=NOW + 14 * 86400)
        assert traffic_of(db)[0][5:] == (1, 1)
        store(db, report(traffic=[batch(2, TS, row(L_PAID, 1, 1))]), now=NOW + 14 * 86400 + 1)
        assert [r['id'] for r in table(db, 'unit_report_batches')] == [bid(2)]

    def test_the_utc_day_of_the_batch(self, db):
        store(db, report(traffic=[batch(1, MIDNIGHT - 1, row(L_PAID, 1, 1)),
                                  batch(2, MIDNIGHT, row(L_PAID, 10, 10)),
                                  batch(3, MIDNIGHT + 3600, row(L_PAID, 100, 100)),
                                  batch(4, TS - 86400, row(L_PAID, 7, 7))]))
        assert [(t[0], t[5], t[6]) for t in traffic_of(db)] == [
            ('2026-12-01', 7, 7), ('2026-12-02', 1, 1), ('2026-12-03', 110, 110)]

    def test_labels_resolve_to_chat_ids(self, db):
        store(db, report(traffic=[batch(1, TS, row(L_PAID, 1, 1), row(L_NOBODY, 2, 2),
                                        row(username_for(U_OTHER), 3, 3))]))
        # 108 holds 101's key in capitals: the lower chat_id of two live ones
        assert {t[3]: t[4] for t in traffic_of(db)} == {
            L_PAID: '101', L_NOBODY: None, username_for(U_OTHER): '201'}
        # ...and of the two, the one whose status holds a key
        with db._connect() as conn:
            conn.execute("UPDATE users SET status = 'banned' WHERE chat_id = '101'")
            conn.commit()
        store(db, report(traffic=[batch(2, TS, row(L_PAID, 1, 1))]))
        assert {t[3]: (t[4], t[5]) for t in traffic_of(db)}[L_PAID] == ('108', 2)
        # the key moves to a user who holds it alone: later rows follow it
        with db._connect() as conn:
            conn.execute("UPDATE users SET uuid = NULL WHERE chat_id IN ('101', '108')")
            conn.execute("UPDATE users SET uuid = ? WHERE chat_id = '107'", (U_PAID,))
            conn.commit()
        store(db, report(traffic=[batch(3, TS, row(L_PAID, 1, 1), row(L_NOBODY, 2, 2))]))
        assert {t[3]: (t[4], t[5]) for t in traffic_of(db)}[L_PAID] == ('107', 3)
        assert {t[3]: (t[4], t[5]) for t in traffic_of(db)}[L_NOBODY] == (None, 4)

    def test_bad_rows_are_skipped_and_counted(self, db):
        bad = ['a row', None, [], row(L_PAID, -1, 0), row(L_PAID, 0, -1), row(L_PAID, '5', 0),
               row(L_PAID, 1.5, 0), row(L_PAID, True, 0), row(L_PAID, None, 0),
               {'unit': 'reality-a', 'label': L_PAID, 'up': 1},
               row('nABCDEF012345', 1, 1), row('x' + L_PAID[1:], 1, 1), row(L_PAID + '0', 1, 1),
               row(U_PAID, 1, 1), row(L_PAID, 1, 1, unit='Reality'), row(L_PAID, 1, 1, unit=''),
               row(L_PAID, units.MAX_COUNTER + 1, 0)]
        good = [row(L_PAID, 7, 8), row(L_PAID, 0, units.MAX_COUNTER, unit='hy2-a')]
        result = store(db, report(traffic=[batch(1, TS, *bad[:9], *good, *bad[9:])]))
        assert result == {'acked': [bid(1)], 'skipped': len(bad)}
        assert [t[2:] for t in traffic_of(db)] == [
            ('hy2-a', L_PAID, '101', 0, units.MAX_COUNTER), ('reality-a', L_PAID, '101', 7, 8)]

    def test_a_batch_of_bad_rows_is_still_acked(self, db):
        # stored as what it is, nothing: the agent must not send it forever
        assert store(db, report(traffic=[batch(1, TS, row('bad', 1, 1))])) == {
            'acked': [bid(1)], 'skipped': 1}
        assert traffic_of(db) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize('body,error', [
        (b'{', 'the body: not JSON'),
        (b'\xff\xfe{}', 'the body: not JSON'),
        (b'[' * 100000 + b']' * 100000, 'the body: not JSON'),
        ([], 'the body: an object'),
        ({'units': [status()]}, 'node: '),
        (dict(report([status()]), node='Exit'), 'node: '),
        (dict(report([status()]), node=''), 'node: '),
        (dict(report([status()]), units={}), 'units: a list'),
        (dict(report([status()]), online='x'), 'online: a list'),
        (dict(report([status()]), traffic={'id': bid(1)}), 'traffic: a list'),
    ])
    async def test_a_malformed_report_is_400(self, srv, db, body, error):
        status_, answer = await post_report(srv, body)
        assert status_ == 400
        assert answer['ok'] is False and answer['error'].startswith(error)
        assert nothing_stored(db)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('bad,error', [
        ('a batch', 'traffic[1]: an object'),
        ({'ts': TS, 'rows': []}, 'traffic[1].id: '),
        (dict(batch(2, TS), id='xyz'), 'traffic[1].id: '),
        (dict(batch(2, TS), id='AB' * 16), 'traffic[1].id: '),
        (dict(batch(2, TS), id='a' * 15), 'traffic[1].id: '),
        (dict(batch(2, TS), id='a' * 65), 'traffic[1].id: '),
        (dict(batch(2, TS), id=12345678901234567890), 'traffic[1].id: '),
        (dict(batch(2, TS), ts=str(TS)), 'traffic[1].ts: '),
        (dict(batch(2, TS), ts=TS + 0.5), 'traffic[1].ts: '),
        (dict(batch(2, TS), ts=True), 'traffic[1].ts: '),
        (dict(batch(2, TS), ts=-1), 'traffic[1].ts: '),
        (dict(batch(2, TS), ts=TS * 1000), 'traffic[1].ts: '),      # milliseconds
        ({'id': bid(2), 'ts': TS}, 'traffic[1].rows: '),
        (dict(batch(2, TS), rows={'unit': 'a'}), 'traffic[1].rows: '),
    ])
    async def test_a_malformed_batch_refuses_the_whole_report(self, srv, db, bad, error):
        # a broken agent, never data: nothing of the report is kept, the
        # good batch next to it included
        body = report([status()], [online(L_PAID, ('198.51.100.7', TS))],
                      [batch(1, TS, row(L_PAID, 1, 1)), bad])
        status_, answer = await post_report(srv, body)
        assert status_ == 400
        assert answer['error'].startswith(error)
        assert nothing_stored(db)

    @pytest.mark.asyncio
    async def test_a_failed_store_keeps_nothing(self, srv, db, clock):
        # the second row of the batch fails: neither its first row, the batch
        # id, the unit's status nor its presence stay
        units.ensure_tables(db)
        with db._connect() as conn:
            conn.execute(
                "CREATE TRIGGER boom BEFORE INSERT ON unit_traffic "
                f"WHEN NEW.label = '{L_DEMO}' BEGIN SELECT RAISE(ABORT, 'boom'); END")
            conn.commit()
        body = report([status()], [online(L_PAID, ('198.51.100.7', TS))],
                      [batch(1, TS, row(L_PAID, 1, 1), row(L_DEMO, 2, 2))])
        assert await post_report(srv, body) == (500, {'ok': False})
        assert nothing_stored(db)
        with db._connect() as conn:
            conn.execute("DROP TRIGGER boom")
            conn.commit()
        assert (await post_report(srv, body))[1]['acked'] == [bid(1)]
        assert [t[5:] for t in traffic_of(db)] == [(2, 2), (1, 1)]

    @pytest.mark.asyncio
    async def test_the_body_limit(self, srv, db, clock):
        doc = json.dumps(report(traffic=[batch(1, TS, row(L_PAID, 1, 1))])).encode()
        exact = doc + b' ' * (units.MAX_REPORT_BYTES - len(doc))     # JSON allows the spaces

        async def chunked(raw):
            for i in range(0, len(raw), 65536):
                yield raw[i:i + 65536]

        async with TestClient(TestServer(srv.app)) as client:
            headers = {'X-DPI-Token': TOKEN, 'Content-Type': 'application/json'}
            for data, expected in ((exact + b' ', 413), (chunked(exact + b' '), 413),
                                   (exact, 200), (chunked(exact), 200)):
                resp = await client.post('/api/units/report', data=data, headers=headers)
                assert resp.status == expected
        assert traffic_of(db) == [(DAY, 'exit', 'reality-a', L_PAID, '101', 1, 1)]


class TestCaps:

    def test_batches_past_1440_come_again(self, db):
        batches = [batch(i, TS, row(L_PAID, 1, 1)) for i in range(units.MAX_BATCHES + 2)]
        result = store(db, report(traffic=batches))
        assert result['acked'] == [bid(i) for i in range(units.MAX_BATCHES)]
        assert traffic_of(db)[0][5] == units.MAX_BATCHES
        # the next report takes the rest
        assert store(db, report(traffic=batches[units.MAX_BATCHES:]))['acked'] == [
            bid(units.MAX_BATCHES), bid(units.MAX_BATCHES + 1)]
        assert traffic_of(db)[0][5] == units.MAX_BATCHES + 2

    def test_a_batch_over_5000_rows_is_not_stored_nor_acked(self, db):
        big = batch(2, TS, *[row(L_PAID, 1, 1)] * (units.MAX_ROWS + 1))
        result = store(db, report(traffic=[batch(1, TS, row(L_DEMO, 1, 1)), big,
                                           batch(3, TS, row(L_DEMO, 1, 1))]))
        assert result == {'acked': [bid(1), bid(3)], 'skipped': units.MAX_ROWS + 1}
        assert [t[3:] for t in traffic_of(db)] == [(L_DEMO, '102', 2, 2)]
        assert bid(2) not in {r['id'] for r in table(db, 'unit_report_batches')}
        # 5000 rows are a batch
        result = store(db, report(traffic=[batch(4, TS, *[row(L_PAID, 1, 1)] * units.MAX_ROWS)]))
        assert result == {'acked': [bid(4)], 'skipped': 0}

    def test_units_past_32_are_left_out(self, db):
        store(db, report([status(f'u{i}') for i in range(units.MAX_UNITS + 3)]))
        assert len(table(db, 'unit_status')) == units.MAX_UNITS

    def test_online_entries_past_5000_are_left_out(self, db):
        entries = [online(f'n{i:012x}', ('198.51.100.7', TS)) for i in range(units.MAX_ONLINE + 1)]
        store(db, report(online_=entries))
        assert len(presence_of(db)) == units.MAX_ONLINE
        assert ('exit', 'reality-a', f'n{units.MAX_ONLINE:012x}') not in presence_of(db)

    def test_the_16_latest_addresses_of_a_label(self, db):
        ips = [(f'198.51.100.{i}', TS + i) for i in range(20)]
        store(db, report(online_=[online(L_PAID, *ips)]))
        [p] = presence_of(db).values()
        assert [a['ip'] for a in ips_of(p)] == [f'198.51.100.{i}' for i in range(19, 3, -1)]
        assert p['last_seen'] == TS + 19


# ------------------------------------------------------------- presence ----

class TestPresence:

    def test_a_report_replaces_the_addresses_of_the_units_it_names(self, db):
        l1, l2, l3, l4 = (f'n{i:012x}' for i in range(1, 5))
        store(db, report([status('a'), status('b')],
                         [online(l1, ('198.51.100.1', TS), unit='a'),
                          online(l2, ('198.51.100.2', TS), unit='a'),
                          online(l3, ('198.51.100.3', TS), unit='b')]))
        later = NOW + 60
        store(db, report([status('a')], [online(l1, ('198.51.100.4', TS + 60), unit='a')]),
              now=later)
        p = presence_of(db)
        assert ips_of(p['exit', 'a', l1]) == [{'ip': '198.51.100.4', 'last_seen': TS + 60}]
        assert p['exit', 'a', l1]['last_seen'] == TS + 60
        # left out of the report: no addresses, its last_seen kept
        assert (ips_of(p['exit', 'a', l2]), p['exit', 'a', l2]['last_seen'],
                p['exit', 'a', l2]['updated_at']) == ([], TS, later)
        # b is not named in it: as it was
        assert (ips_of(p['exit', 'b', l3]), p['exit', 'b', l3]['updated_at']) == (
            [{'ip': '198.51.100.3', 'last_seen': TS}], NOW)

        # named in the online block alone, b is replaced as well
        store(db, report(online_=[online(l4, ('198.51.100.5', TS + 120), unit='b')]),
              now=NOW + 120)
        p = presence_of(db)
        assert ips_of(p['exit', 'b', l3]) == [] and p['exit', 'b', l3]['last_seen'] == TS
        assert ips_of(p['exit', 'b', l4]) == [{'ip': '198.51.100.5', 'last_seen': TS + 120}]

        # named in the units block, nobody online: every label of it is offline
        store(db, report([status('b')]), now=NOW + 180)
        p = presence_of(db)
        assert ips_of(p['exit', 'b', l4]) == [] and p['exit', 'b', l4]['last_seen'] == TS + 120

    def test_another_node_leaves_these_rows_alone(self, db):
        store(db, report([status('a')], [online(L_PAID, ('198.51.100.1', TS), unit='a')]))
        store(db, report([status('a')], [], node='exit-2'))
        p = presence_of(db)
        assert list(p) == [('exit', 'a', L_PAID)]
        assert ips_of(p['exit', 'a', L_PAID]) == [{'ip': '198.51.100.1', 'last_seen': TS}]
        assert {(r['node'], r['unit']) for r in table(db, 'unit_status')} == {
            ('exit', 'a'), ('exit-2', 'a')}

    def test_bad_addresses_are_dropped(self, db):
        entry = online(L_PAID, ('198.51.100.7', TS), ('not-an-ip', TS), ('999.1.1.1', TS),
                       ('01.2.3.4', TS), ('198.51.100.7:443', TS), ('', TS),
                       ('::ffff:203.0.113.9', TS + 5), ('fe80::1%eth0', TS),
                       ('2001:DB8::1', TS + 1), ('198.51.100.7', TS + 9))
        entry['ips'] += ['198.51.100.8', None, {'ip': 3325256711, 'last_seen': TS},
                         {'ip': '203.0.113.1'}, {'ip': '203.0.113.2', 'last_seen': str(TS)},
                         {'ip': '203.0.113.3', 'last_seen': -1},
                         {'ip': '203.0.113.4', 'last_seen': True},
                         {'ip': '203.0.113.5', 'last_seen': float('nan')},
                         {'ip': '203.0.113.6', 'last_seen': TS * 1000}]
        store(db, report(online_=[entry]))
        [p] = presence_of(db).values()
        assert ips_of(p) == [{'ip': '198.51.100.7', 'last_seen': TS + 9},
                             {'ip': '203.0.113.9', 'last_seen': TS + 5},
                             {'ip': '2001:db8::1', 'last_seen': TS + 1}]
        assert (p['last_seen'], p['chat_id']) == (TS + 9, '101')

    def test_entries_left_out(self, db):
        store(db, report(online_=[
            online(L_PAID, ('not-an-ip', TS)),                     # no valid address
            online(L_PAID, unit='hy2-a'),                          # none at all
            online('nABCDEF012345', ('198.51.100.1', TS)),
            online(U_PAID, ('198.51.100.1', TS)),
            online(L_PAID, ('198.51.100.1', TS), unit='Bad'),
            {'unit': 'reality-a', 'label': L_PAID, 'ips': {'ip': '198.51.100.1'}},
            'an entry',
            online(L_DEMO, ('198.51.100.2', TS)),
        ]))
        assert list(presence_of(db)) == [('exit', 'reality-a', L_DEMO)]


# ------------------------------------------------------------ dashboard ----

class TestAdminSummary:

    def _fill(self, db):
        store(db, report(
            [status(), status('hy2-a', kind='hy2', users=1, public=None)],
            [online(L_PAID, ('198.51.100.7', TS + 50)),
             online(L_DEMO, ('198.51.100.8', NOW - units.ONLINE_WINDOW_S - 1)),
             online(L_DEMO, ('2001:db8::8', NOW - 5), unit='hy2-a')],
            [batch(1, TS, row(L_PAID, 100, 1000), row(L_DEMO, 1, 2)),
             batch(2, TS - 86400, row(L_PAID, 5000, 5000)),               # yesterday
             batch(3, TS, row(L_DEMO, 7, 9, unit='hy2-a'), row(L_NOBODY, 1, 1, unit='gone'))]))

    def test_per_unit(self, db):
        self._fill(db)
        common = {'node': 'exit', 'state': 'running', 'mem_kb': 23456, 'updated_at': NOW}
        assert units.admin_summary(db, now=NOW) == {'day': DAY, 'units': [
            {'unit': 'gone', 'node': 'exit', 'kind': None, 'state': None, 'users': None,
             'mem_kb': None, 'updated_at': None, 'public': None, 'online_now': 0,
             'today': {'up': 1, 'down': 1}},
            dict(common, unit='hy2-a', kind='hy2', users=1, public=None, online_now=1,
                 today={'up': 7, 'down': 9}),
            # L_DEMO's address is older than the window: not online now
            dict(common, unit='reality-a', kind='vless-reality', users=2, public=PUBLIC,
                 online_now=1, today={'up': 101, 'down': 1002}),
        ]}

    def test_a_unit_reported_with_nobody_online(self, db):
        self._fill(db)
        store(db, report([status()]), now=NOW + 1)
        got = {u['unit']: u for u in units.admin_summary(db, now=NOW + 1)['units']}
        assert got['reality-a']['online_now'] == 0
        assert got['hy2-a']['online_now'] == 1

    def test_nothing_reported_yet(self, db):
        assert units.admin_summary(db, now=NOW) == {'day': DAY, 'units': []}

    @pytest.mark.asyncio
    async def test_admin_only(self, srv, db, clock):
        self._fill(db)
        assert (await get_admin(srv))[0] == 401
        assert (await get_admin(srv, nekoadmin(admin_token='garbage')))[0] == 401
        assert (await get_admin(srv, nekoadmin(
            admin_token=make_admin_token(BOT_TOKEN, '7'))))[0] == 401
        status_, text = await get_admin(srv, nekoadmin(
            admin_token=make_admin_token(BOT_TOKEN, ADMIN)))
        assert status_ == 200
        assert json.loads(text) == units.admin_summary(db, now=NOW)

    @pytest.mark.asyncio
    async def test_no_uuid_label_or_address(self, srv, db, clock):
        self._fill(db)
        _, text = await get_admin(srv, nekoadmin(admin_token=make_admin_token(BOT_TOKEN, ADMIN)))
        for secret in (*UUIDS, *(username_for(u) for u in UUIDS), '198.51.100.', '2001:db8',
                       '"label"', '"uuid"', 'ips', 'chat_id', '"101"', '"102"'):
            assert secret not in text, secret
        assert {k for u in json.loads(text)['units'] for k in u} == {
            'node', 'unit', 'kind', 'state', 'users', 'mem_kb', 'updated_at', 'public',
            'online_now', 'today'}


# -------------------------------------------------------- logs, backups ----

@pytest.mark.asyncio
async def test_the_logs_name_no_user(srv, db, caplog):
    caplog.set_level(logging.DEBUG)
    body = report([status()], [online(L_PAID, ('198.51.100.7', TS), ('bad-ip', TS))],
                  [batch(1, TS, row(L_PAID, 1, 1), row(U_PAID, 1, 1))])
    assert (await post_report(srv, body))[0] == 200
    assert (await post_report(srv, dict(body, node=U_PAID)))[0] == 400
    assert (await get_users(srv, [('unit', 'reality-a')]))[0] == 200
    assert (await get_users(srv, [('unit', 'reality-a')], token='wrong'))[0] == 403
    with db._connect() as conn:
        conn.execute("DROP TABLE app_settings")
        conn.commit()
    assert (await get_users(srv, [('unit', 'reality-a')]))[0] == 503
    text = '\n'.join(r.getMessage() for r in caplog.records)
    assert 'units report from exit: 1 traffic rows skipped' in text
    for secret in (*UUIDS, *(username_for(u) for u in UUIDS), U_PAID.upper(),
                   '198.51.100.', TOKEN):
        assert secret not in text, secret


def test_the_unit_tables_go_into_backups(tmp_path):
    # scripts/service_backup.py leaves out of the bot.db copy only the tables
    # of BOT_DB_LEFT_OUT: the units' traffic is the start of their billing
    script = Path(__file__).resolve().parents[2] / 'scripts' / 'service_backup.py'
    spec = importlib.util.spec_from_file_location('service_backup_units_test', script)
    sb = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = sb           # dataclasses look the module up while it loads
    try:
        spec.loader.exec_module(sb)
    finally:
        sys.modules.pop(spec.name, None)
    db = Database(str(tmp_path / 'bot.db'))
    units.ensure_tables(db)
    conn = db._connect()
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()
    assert set(TABLES) <= tables
    assert set(TABLES).isdisjoint(sb.BOT_DB_LEFT_OUT)
