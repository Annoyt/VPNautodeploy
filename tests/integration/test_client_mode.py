"""How a user's NekoVPN app picks its server (bot/services/client_mode.py,
AGENTS.md §78): the ``neko_mode`` a download of the profile carries, kept per
user, shown on the dashboard's user card.

What is pinned:
  * only the modes the app sends are taken, anything else changes nothing;
  * a profile fetch by the NekoVPN app records it, in the same background
    bookkeeping as the app's version; another client, a provider refresh or
    a fetch without the parameter records nothing;
  * the card says what the mode means, and flags the one without a way out
    (a bare server from a profile older than §78).
"""

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from bot.services import client_mode

REPO = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The app's profile fetch as the demo-tier tests drive it.
tiers = _load('demo_tiers_for_client_mode', REPO / 'tests' / 'integration' / 'test_demo_tiers.py')

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

db = tiers.db
NOW = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)


def _modes(db):
    client_mode.ensure_table(db)
    with db._connect() as conn:
        return {r[0]: r[1] for r in conn.execute("SELECT chat_id, mode FROM client_modes")}


class TestParse:

    @pytest.mark.parametrize('raw, mode', [
        ('cascade', 'cascade'), ('auto', 'auto'), ('server', 'server'), ('zone', 'zone'),
        ('pick', 'pick'), ('pick:hy2', 'pick:hy2'), ('pick:stls-sf', 'pick:stls-sf'),
        (' Pick:HY2 ', 'pick:hy2'),
    ])
    def test_the_modes_the_app_sends(self, raw, mode):
        assert client_mode.parse(raw) == mode

    @pytest.mark.parametrize('raw', [
        None, '', 'manual', 'pick:', 'pick:hy2;drop', 'pick:' + 'a' * 33,
        'pick:hy2 → Cascade', 'cascade\nauto', 'x' * 41, 7, ['cascade'],
    ])
    def test_anything_else_is_nothing(self, raw):
        assert client_mode.parse(raw) is None


class TestKeep:

    def test_the_latest_report_wins(self, db):
        assert client_mode.of(db, '1') is None
        assert client_mode.record(db, '1', 'server', now=NOW) is True
        assert client_mode.record(db, '1', 'pick:hy2', now=NOW) is True
        assert client_mode.of(db, '1') == {
            'mode': 'pick:hy2', 'text': 'hy2 вручную, при сбое — Cascade',
            'way_out': True, 'updated_at': '2026-12-04T15:00:00Z'}

    def test_an_unreadable_report_changes_nothing(self, db):
        client_mode.record(db, '1', 'cascade', now=NOW)
        assert client_mode.record(db, '1', 'drop table', now=NOW) is False
        assert client_mode.record(db, '', 'auto', now=NOW) is False
        assert _modes(db) == {'1': 'cascade'}

    @pytest.mark.parametrize('mode, way_out', [
        ('cascade', True), ('auto', True), ('pick:hy2', True), ('pick', True),
        ('zone', True), ('server', False),
    ])
    def test_only_a_bare_server_has_no_way_out(self, db, mode, way_out):
        client_mode.record(db, '1', mode, now=NOW)
        got = client_mode.of(db, '1')
        assert got['way_out'] is way_out and got['text']


class TestTheAppsFetch:

    @pytest.mark.asyncio
    async def test_the_app_reports_its_mode_with_the_profile(self, db):
        user = tiers.seed(db, 1, status='paid', quota=100.0)
        srv = tiers._server(db, tiers.FakePanel())
        await tiers._sub(srv, user.uuid, tiers.NEKO_UA, {'format': 'clash', 'neko_mode': 'pick:hy2'})
        await tiers._flush(srv)
        assert _modes(db) == {'1': 'pick:hy2'}

    @pytest.mark.asyncio
    @pytest.mark.parametrize('ua, query', [
        # another client: the parameter is not ours to read
        ('FlClash/v0.8.80 clash-verge Platform/android', {'format': 'clash', 'neko_mode': 'auto'}),
        # a provider refresh is no profile fetch
        (tiers.NEKO_UA, {'format': 'clash-proxies', 'neko_mode': 'auto'}),
        # an older app says nothing
        (tiers.NEKO_UA, {'format': 'clash'}),
        # junk
        (tiers.NEKO_UA, {'format': 'clash', 'neko_mode': 'everything'}),
    ])
    async def test_nothing_else_is_recorded(self, db, ua, query):
        user = tiers.seed(db, 1, status='paid', quota=100.0)
        srv = tiers._server(db, tiers.FakePanel())
        await tiers._sub(srv, user.uuid, ua, query)
        await tiers._flush(srv)
        assert _modes(db) == {}


class TestTheUserCard:

    @pytest.fixture
    def server(self, db):
        from bot.core.web_server import WebAppServer
        config = Mock()
        config.BOT_TOKEN = 'test_token'
        xui = Mock()
        xui.get_client_traffic = AsyncMock(return_value=None)
        srv = WebAppServer(config, db, xui_service=xui)
        with patch.object(srv, '_validate_admin', return_value=True):
            yield srv

    @staticmethod
    def _request(chat_id):
        request = Mock()
        request.query = {}
        request.match_info = {'chat_id': chat_id}
        return request

    @pytest.mark.asyncio
    async def test_the_card_carries_the_mode(self, server, db):
        tiers.seed(db, 1, status='paid', quota=100.0)
        tiers.seed(db, 2, status='paid', quota=100.0)
        client_mode.record(db, '1', 'server', now=NOW)
        resp = await server.handle_admin_user_detail(self._request('1'))
        d = json.loads(resp.body)
        assert d['client_mode']['mode'] == 'server'
        assert d['client_mode']['way_out'] is False
        resp = await server.handle_admin_user_detail(self._request('2'))
        assert json.loads(resp.body)['client_mode'] is None

    def test_the_dashboard_shows_it(self):
        js = (REPO / 'bot' / 'webapp' / 'app.js').read_text()
        assert "['Выбор сервера', d.client_mode" in js
        assert 'd.client_mode.way_out' in js
