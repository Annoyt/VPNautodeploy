"""NekoVPN straight to exit, past entry (AGENTS.md §81): a unit's server in the
app's profile, behind the server-first front on exit.

On 2026-12-23 every living user hung on one port of entry, whose address is
filtered from Russia; exit's own address passes connections in which the
server speaks first. What is pinned: only an app that can wait for the
server, only a user the unit carries (the agent's own list), only while the
unit runs, and only with all three settings get the server; where it stands
in each group; that it carries UDP, so calls have a server; that whatever
goes wrong costs this one server and never the profile; and that without it
the profile is byte for byte what it was.

Level 2: real sqlite, the real handler; the network and the panel are fakes.
"""

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.models.user import User
from bot.services import exit_direct, units
from bot.services.ssh_exit import username_for
from bot.services.subscription import SubscriptionService

from .test_server_first_profile import MARKER, SF, UUID, _config, _group, _names, _text

pytestmark = pytest.mark.filterwarnings("ignore:Database\\..*is deprecated:DeprecationWarning")

REPO = Path(__file__).resolve().parents[2]
EXIT = dict(SF, SF_EXIT_HOST='203.0.113.40', SF_EXIT_PORT='10022', SF_EXIT_UNIT='rt1')
PBK = 'A' * 42 + '8'
PUBLIC = {'pbk': PBK, 'sids': ['aabbccdd', '0011223344556677'], 'sni': ['www.google.com'],
          'dest': 'www.google.com:443', 'flow': 'xtls-rprx-vision', 'network': 'tcp',
          'security': 'reality', 'port': 19461}
NEKO = 'NekoVPN/v0.9.5-neko.2 clash-verge Platform/android'
OTHER = '11111111-2222-4333-8444-555555555555'


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    d._users.save(User(chat_id='1', username='u1', status='paid', uuid=UUID,
                       email='u1@x', quota_gb=100.0, lang='ru'))
    d.set_setting(units.TESTERS_KEY, '1')
    return d


def report(db, state='running', public=PUBLIC, unit='rt1'):
    """What the agent on exit posts every minute."""
    units.store_report(db, {'node': 'exit', 'online': [], 'traffic': [],
                            'units': [{'name': unit, 'state': state, 'port': 19461,
                                       'public': public, 'users': 1}]})


def user(uuid=UUID, chat_id='1', **kw):
    return SimpleNamespace(uuid=uuid, chat_id=chat_id, email='u1@x', status='paid', lang='ru',
                           subscription_expiry=None, previous_state=None, **kw)


class TestWhoTheUnitCarries:

    ROWS = [   # chat_id, status, uuid, paid until, previous state
        ('10', 'paid', '10000000-0000-4000-8000-000000000010', '2099-01-01T00:00:00', None),
        ('11', 'paid', '10000000-0000-4000-8000-000000000011', None, None),
        ('12', 'paid', '10000000-0000-4000-8000-000000000012', '2020-01-01T00:00:00', None),
        ('13', 'support_topic', '10000000-0000-4000-8000-000000000013', None, 'paid'),
        ('14', 'support_topic', '10000000-0000-4000-8000-000000000014', None, 'demo'),
        ('15', 'demo', '10000000-0000-4000-8000-000000000015', None, None),
        ('16', 'demo', '10000000-0000-4000-8000-000000000016', None, None),
    ]

    def _db(self, tmp_path, testers):
        d = Database(str(tmp_path / 'bot.db'))
        with d._connect() as conn:
            conn.executemany("INSERT INTO users (chat_id, status, uuid, subscription_expiry, "
                             "previous_state) VALUES (?, ?, ?, ?, ?)",
                             [(c, s, u, e, p) for c, s, u, e, p in self.ROWS])
            conn.commit()
        d.set_setting(units.TESTERS_KEY, testers)
        return d

    @pytest.mark.parametrize('testers, carried', [
        ('paid', {'10', '11', '13'}),            # not the lapsed payer, not a demo's ticket
        ('15, paid', {'10', '11', '13', '15'}),  # a tester stays beside them
        ('12 paid', {'10', '11', '12', '13'}),   # named by hand: the date is not looked at
        ('15', {'15'}),
        ('PAID', set()), ('', set()),
    ])
    def test_the_word_paid_adds_every_payer_within_the_date(self, tmp_path, testers, carried):
        d = self._db(tmp_path, testers)
        uuids = {c: u for c, _s, u, _e, _p in self.ROWS}
        got = {u['uuid'] for u in units.users_payload(d, ['rt1'])['units']['rt1']['users']}
        assert got == {uuids[c] for c in carried}
        # the profile asks the same list
        for c, u in uuids.items():
            assert units.carries(d, SimpleNamespace(uuid=u)) is (c in carried)
        assert units.carries(d, SimpleNamespace(uuid=None)) is False


class TestTheServer:

    def test_from_the_settings_and_what_the_unit_reported(self, db):
        report(db)
        got = exit_direct.server_for(db, _config(**EXIT), user())
        assert got == {'host': '203.0.113.40', 'port': 10022, 'sni': 'www.google.com',
                       'public_key': PBK, 'short_id': got['short_id'],
                       'flow': 'xtls-rprx-vision'}
        assert got['short_id'] in PUBLIC['sids']

    def test_a_users_short_id_never_changes_and_users_differ(self, db):
        report(db)
        cfg = _config(**EXIT)
        mine = {exit_direct.server_for(db, cfg, user(uuid=u))['short_id']
                for u in (UUID, UUID, UUID.upper())}
        assert len(mine) == 1
        db.set_setting(units.TESTERS_KEY, 'paid')
        seen = set()
        for i in range(12):
            u = f'2000000{i:x}-0000-4000-8000-000000000000'
            db._users.save(User(chat_id=f'9{i}', username=None, status='paid', uuid=u, email=f'e{i}@x'))
            seen.add(exit_direct.server_for(db, cfg, user(uuid=u))['short_id'])
        assert seen == set(PUBLIC['sids'])

    @pytest.mark.parametrize('over', [
        {'SF_EXIT_HOST': ''}, {'SF_EXIT_PORT': ''}, {'SF_EXIT_UNIT': ''},
        {'SF_EXIT_PORT': '0'}, {'SF_EXIT_PORT': '70000'}, {'SF_EXIT_PORT': 'ssh'},
        {'SF_EXIT_HOST': 'a b'}, {'SF_EXIT_HOST': '-x'}, {'SF_EXIT_UNIT': 'RT 1'},
    ])
    def test_a_setting_missing_or_unusable_is_no_server(self, db, over):
        report(db)
        assert exit_direct.server_for(db, _config(**{**EXIT, **over}), user()) is None

    def test_nobody_the_unit_does_not_carry(self, db):
        report(db)
        assert exit_direct.server_for(db, _config(**EXIT), user(uuid=OTHER, chat_id='2')) is None
        db.set_setting(units.TESTERS_KEY, '')
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None

    @pytest.mark.parametrize('state', ['stopped', 'orphan', 'removed', 'absent'])
    def test_a_unit_that_does_not_run_is_no_server(self, db, state):
        report(db, state=state)
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None

    def test_another_unit_is_not_this_one(self, db):
        report(db, unit='rt2')
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None

    def test_before_the_first_report_there_are_no_tables(self, db):
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None

    @pytest.mark.parametrize('broken', [
        {'pbk': 'short'}, {'pbk': None}, {'sids': []}, {'sids': ['zz']}, {'sids': 'aabb'},
        {'sni': []}, {'sni': ['a b']}, {'sni': 'www.google.com'}, {'security': 'tls'},
        {'network': 'grpc'}, {'flow': 'other'},
    ])
    def test_an_unusable_public_half_is_no_server(self, db, broken):
        report(db, public={**PUBLIC, **broken})
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None

    def test_a_read_that_fails_costs_the_server_not_the_profile(self, db, monkeypatch):
        report(db)

        def broken(*_a):
            raise RuntimeError('database is locked')
        monkeypatch.setattr(units, 'carries', broken)
        assert exit_direct.server_for(db, _config(**EXIT), user()) is None


SERVER = {'host': '203.0.113.40', 'port': 10022, 'sni': 'www.google.com', 'public_key': PBK,
          'short_id': 'aabbccdd', 'flow': 'xtls-rprx-vision'}


def clash(protocols=('stls', 'hy2'), config=None, **kw):
    kw.setdefault('server_first', True)
    kw.setdefault('exit_server', SERVER)
    return json.loads(_text(protocols, config or _config(**EXIT), **kw))


class TestTheProfile:

    def test_the_proxy(self):
        proxy = next(p for p in clash()['proxies'] if p['name'] == 'u1-exit-sf')
        assert proxy == {
            'name': 'u1-exit-sf', 'type': 'vless', 'server': '203.0.113.40', 'port': 10022,
            'uuid': UUID, 'network': 'tcp', 'udp': True, 'tls': True,
            'servername': 'www.google.com', 'client-fingerprint': proxy['client-fingerprint'],
            'flow': 'xtls-rprx-vision', 'packet-encoding': 'xudp',
            'reality-opts': {'public-key': PBK, 'short-id': 'aabbccdd'}, MARKER: True}

    def test_next_after_the_fronts_twins(self):
        # the profile of the living users on 2026-12-23
        assert _names(clash()) == ['u1-stls-sf', 'u1-exit-sf', 'u1-stls', 'u1-hy2']
        for name in ('Cascade', 'Auto'):
            assert _group(clash(), name)['proxies'] == ['u1-stls-sf', 'u1-exit-sf', 'u1-stls', 'u1-hy2']
        assert _group(clash(), 'VPN')['proxies'] == [
            'Cascade', 'Auto', 'stls-sf → Cascade', 'exit-sf → Cascade', 'stls → Cascade',
            'hy2 → Cascade']
        assert _names(clash(('reality', 'stls'))) == [
            'u1-reality-sf', 'u1-reality', 'u1-stls-sf', 'u1-exit-sf', 'u1-stls']
        # no twin at all: nothing of entry's passes, so it leads
        assert _names(clash(('hy2',))) == ['u1-exit-sf', 'u1-hy2']

    def test_calls_have_a_server_again(self):
        # ShadowTLS carries no UDP: before this, calls had dead hy2 alone
        assert _group(clash(exit_server=None), 'Calls')['proxies'] == ['u1-hy2']
        assert _group(clash(), 'Calls')['proxies'] == ['u1-hy2', 'u1-exit-sf']
        assert _group(clash(('hy2', 'reality', 'stls')), 'Calls')['proxies'] == [
            'u1-hy2', 'u1-exit-sf', 'u1-reality-sf', 'u1-reality']
        only_stls = clash(('stls',))
        assert _group(only_stls, 'Calls')['proxies'] == ['u1-exit-sf']
        assert 'NETWORK,UDP,Calls' in only_stls['rules']

    def test_no_demotion_and_no_telemetry_names_it(self):
        got = clash(demoted={'stls', 'hy2'})
        assert _group(got, 'Cascade')['proxies'] == ['u1-stls-sf', 'u1-exit-sf']
        assert _group(got, 'Calls')['proxies'] == ['u1-exit-sf', 'u1-hy2']
        assert 'p-exit-sf' not in got['proxy-providers']
        assert set(clash()['proxy-providers']) == set(clash(exit_server=None)['proxy-providers'])

    def test_without_it_the_profile_is_what_it_was(self):
        before = _text(('stls', 'hy2'), _config(**SF), server_first=True)
        assert _text(('stls', 'hy2'), _config(**EXIT), server_first=True) == before
        assert _text(('stls', 'hy2'), _config(**EXIT), server_first=True, exit_server=None) == before

    def test_nothing_to_deliver_stays_nothing(self):
        assert clash(())['proxies'] == []


class TestTheHandler:

    def _server(self, db, monkeypatch, asn=None, **over):
        from bot.services import geoip
        monkeypatch.setattr(geoip, 'lookup', lambda ip: ('RU', 'Russia') if asn else None)
        monkeypatch.setattr(geoip, 'lookup_asn', lambda ip: (asn, 'org') if asn else None)
        monkeypatch.setattr(geoip, 'lookup_city', lambda ip: None)
        srv = WebAppServer(_config(**{**EXIT, **over}), db, xui_service=Mock())
        srv.xui.get_client_traffic = AsyncMock(return_value={})
        srv._schedule_fallback_provisioning = Mock()
        srv._schedule_neko_app = Mock()
        return srv

    async def _fetch(self, srv, ua=NEKO, fmt='clash', ip='198.51.100.7'):
        req = Mock()
        req.match_info = {'token': srv.subscription.derive_token(UUID)}
        req.rel_url = SimpleNamespace(query={'format': fmt} if fmt else {})
        req.headers = {'User-Agent': ua, 'X-Forwarded-For': ip}
        req.remote = ''
        return (await srv.handle_subscription(req)).text

    @pytest.mark.asyncio
    @pytest.mark.parametrize('ua, gets', [
        (NEKO, True),
        ('NekoVPN/v0.9.2-neko.5 clash-verge Platform/android', True),
        ('NekoVPN/v0.9.2-neko.4 clash-verge Platform/android', False),   # cannot drop the banner
        ('FlClash/v0.9.5 clash-verge Platform/android', False),
        ('', False),
    ])
    async def test_only_an_app_that_waits_for_the_server(self, db, monkeypatch, ua, gets):
        report(db)
        body = await self._fetch(self._server(db, monkeypatch), ua)
        assert ('u1-exit-sf' in body) is gets
        assert ('203.0.113.40' in body) is gets       # exit's address goes to nobody else

    @pytest.mark.asyncio
    async def test_entrys_front_switched_off_does_not_take_it_along(self, db, monkeypatch):
        """It shares nothing with entry. Until 2026-12-24 it was offered only
        while entry's front served something: with the front switched off, or
        entry on an address that needs none, every payer would have lost it
        at the next refresh."""
        report(db)
        srv = self._server(db, monkeypatch, SF_REALITY_PORT='', SF_STLS_PORT='')
        marked = [p['name'] for p in json.loads(await self._fetch(srv))['proxies'] if p.get(MARKER)]
        assert marked == ['u1-exit-sf']
        old = await self._fetch(srv, 'NekoVPN/v0.9.2-neko.4 clash-verge Platform/android')
        assert '203.0.113.40' not in old

    @pytest.mark.asyncio
    async def test_a_user_the_unit_does_not_carry_never_sees_exits_address(self, db, monkeypatch):
        report(db)
        db.set_setting(units.TESTERS_KEY, '777')
        assert '203.0.113.40' not in await self._fetch(self._server(db, monkeypatch))

    @pytest.mark.asyncio
    async def test_the_other_forms_never_carry_it(self, db, monkeypatch):
        report(db)
        srv = self._server(db, monkeypatch)
        for fmt in (None, 'xray', 'links', 'clash-proxies'):
            body = await self._fetch(srv, fmt=fmt)
            assert body and '203.0.113.40' not in body, fmt

    @pytest.mark.asyncio
    @pytest.mark.parametrize('ip, recorded', [('203.0.113.40', ''), ('198.51.100.7', 'AS8359')])
    async def test_a_refresh_through_the_tunnel_is_not_the_users_network(self, db, monkeypatch,
                                                                       ip, recorded):
        # exit's address changed on 2026-12-19; EXIT_NODE_IP still names the old one
        srv = self._server(db, monkeypatch, asn='AS8359', EXIT_NODE_IP='203.0.113.99')
        await self._fetch(srv, ip=ip)
        assert (db._users.get_by_id('1').last_asn or '') == recorded


def test_the_label_the_agent_uses_is_the_users(db):
    """The unit knows the profile's uuid under the label its traffic comes back with."""
    listed = units.users_payload(db, ['rt1'])['units']['rt1']['users']
    assert listed == [{'uuid': UUID, 'label': username_for(UUID)}]


def test_compose_passes_the_settings():
    text = (REPO / 'docker-compose.yml').read_text()
    for name in ('SF_EXIT_HOST', 'SF_EXIT_PORT', 'SF_EXIT_UNIT'):
        assert re.search(rf'^\s+- {name}=\$\{{{name}:-\}}$', text, re.M), name


def test_the_example_front_leads_to_the_runbooks_unit():
    """exit's example route, the runbook's unit and the bot's settings name one port each."""
    conf = (REPO / 'systemd' / 'nekovpn-sf-front-exit.conf.example').read_text()
    listen, target = re.search(r'^route = 0\.0\.0\.0:(\d+) 172\.17\.0\.1:(\d+) proxy-v2$', conf, re.M).groups()
    runbook = (REPO / 'docs' / 'runbooks' / 'unit_agent.md').read_text()
    assert f'--name rt1 --port {target} --publish 172.17.0.1 ' in runbook
    assert f'SF_EXIT_PORT={listen}' in runbook
    assert f'SF_EXIT_PORT={listen}' in (REPO / '.env.example').read_text()
    assert SubscriptionService.SERVER_FIRST_MARKER == MARKER
