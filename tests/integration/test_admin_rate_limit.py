"""The dashboard's rate limit is each admin's own (2026-12-23, AGENTS.md §82).

Until then a request was counted before its credentials were read, and by
``request.remote``. Every dashboard request reaches the bot over one hop
(exit's Caddy, the tunnel's forward, entry's docker proxy), so all of them
came from one address: 60 requests a minute without credentials, from anyone
who knew the dashboard's address, left every admin a 429 on the lists and on
every action, and the admins spent one budget between them.

The real WebAppServer runs on the runner the bot serves it with, on
127.0.0.1 and a free port, so every caller here has one peer address, as on
entry. The limiter is the real one; each test starts with an empty one.
"""

import socket
from contextlib import asynccontextmanager
from unittest.mock import Mock
from urllib.parse import quote

import aiohttp
import pytest
from aiohttp import web

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.utils.admin_token import make_admin_token

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

BOT_TOKEN = 'rate-limit-bot-token'
OTHER_BOT_TOKEN = 'another-bots-token'
ADMIN, OTHER_ADMIN, NOT_AN_ADMIN = '42', '43', '7'
LIMIT = 60                                  # requests a minute, per admin
USERS = '/api/admin/users'                  # a list under the limit
OUTSIDE = '/api/admin/client_health'        # an admin route the limit leaves out
PREVIEW = {'text': 'hi', 'audience': 'active', 'confirm': False}
REFUSED = {'error': 'Rate limit exceeded', 'remaining': 0, 'retry_after': 60}

# Every route under the limit; the other admin routes check the credentials
# alone.
LIMITED = [
    ('GET', '/api/admin/users'),
    ('GET', '/api/admin/health'),
    ('GET', '/api/admin/stats'),
    ('POST', '/api/admin/users/1/action'),
    ('POST', '/api/admin/broadcast'),
    ('POST', '/api/admin/plans'),
    ('POST', '/api/admin/reminders'),
    ('POST', '/api/admin/reminders/send'),
    ('POST', '/api/admin/alerts/1/ack'),
    ('POST', '/api/admin/failure_reports/1/ack'),
    ('POST', '/api/admin/bot_token/challenge'),
    ('POST', '/api/admin/bot_token/apply'),
    ('POST', '/api/admin/watchdog/challenge'),
    ('POST', '/api/admin/watchdog/apply'),
    ('POST', '/api/admin/openweather/challenge'),
    ('POST', '/api/admin/openweather/apply'),
    ('POST', '/api/admin/openweather/clear'),
]


@pytest.fixture(autouse=True)
def fresh_admin_rate_limit(monkeypatch):
    """One admin limiter per process: these tests spend whole budgets and
    must neither find nor leave a count."""
    from bot.utils import rate_limit
    monkeypatch.setattr(rate_limit, '_admin_rate_limiter', rate_limit.RateLimiter())


@pytest.fixture
def srv(tmp_path):
    config = Mock()
    config.BOT_TOKEN = BOT_TOKEN
    config.is_admin = lambda uid: str(uid) in (ADMIN, OTHER_ADMIN)
    return WebAppServer(config, Database(str(tmp_path / 'bot.db')), xui_service=Mock())


@asynccontextmanager
async def serve(server):
    runner = server.make_runner()
    await runner.setup()
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    site = web.SockSite(runner, sock)
    await site.start()
    try:
        async with aiohttp.ClientSession(f'http://127.0.0.1:{sock.getsockname()[1]}') as s:
            yield s
    finally:
        await runner.cleanup()


def nekoadmin(**creds):
    """The header the dashboard sends (authHeader in app.js)."""
    return {'Authorization': 'NekoAdmin ' + '&'.join(
        f'{k}={quote(v, safe="")}' for k, v in creds.items())}


def admin(who):
    return nekoadmin(admin_token=make_admin_token(BOT_TOKEN, who))


@pytest.fixture
def strangers(signed_init_data):
    """What a request that is no admin's may carry: one set of headers for
    each kind."""
    return [
        {},                                                                  # nothing
        nekoadmin(admin_token='garbage'),
        nekoadmin(admin_token=make_admin_token(OTHER_BOT_TOKEN, ADMIN)),      # another bot's
        nekoadmin(admin_token=make_admin_token(BOT_TOKEN, ADMIN, ttl_seconds=-60)),  # expired
        nekoadmin(admin_token=make_admin_token(BOT_TOKEN, NOT_AN_ADMIN)),     # a user's
        nekoadmin(initData=signed_init_data(BOT_TOKEN, NOT_AN_ADMIN)),        # a user's Mini App
        nekoadmin(initData=signed_init_data(OTHER_BOT_TOKEN, ADMIN)),
    ]


async def status(session, method, path, **kw):
    async with session.request(method, path, **kw) as resp:
        await resp.read()
        return resp.status


async def knock(session, strangers, times):
    """``times`` requests without an admin's credentials, every kind in
    turn, each naming another client the way Caddy would; their statuses."""
    seen = []
    for i in range(times):
        headers = {**strangers[i % len(strangers)],
                   'X-Forwarded-For': f'203.0.113.{i % 250 + 1}'}
        seen.append(await status(session, 'GET', USERS, headers=headers))
    return seen


async def spend(session, who):
    """The whole budget of ``who``: LIMIT requests, each answered."""
    for n in range(LIMIT):
        assert await status(session, 'GET', USERS, headers=admin(who)) == 200, \
            f'request {n + 1} of admin {who}'


class TestWithoutAnAdminsCredentials:

    @pytest.mark.asyncio
    async def test_such_requests_do_not_spend_an_admins_budget(self, srv, strangers):
        async with serve(srv) as s:
            assert await knock(s, strangers, LIMIT) == [401] * LIMIT
            # the admin still gets the actions and the lists, and the whole
            # budget: some of those requests named this admin (another bot's
            # token, an expired one), and none was counted as theirs
            assert await status(s, 'POST', '/api/admin/broadcast', headers=admin(ADMIN),
                                json=PREVIEW) == 200
            for n in range(LIMIT - 1):
                assert await status(s, 'GET', USERS, headers=admin(ADMIN)) == 200, n
            assert await status(s, 'GET', USERS, headers=admin(ADMIN)) == 429

    @pytest.mark.asyncio
    async def test_they_are_refused_the_same_however_many_come(self, srv, strangers):
        async with serve(srv) as s:
            assert await knock(s, strangers, 2 * LIMIT) == [401] * (2 * LIMIT)

    @pytest.mark.asyncio
    async def test_an_admin_over_the_limit_changes_nothing_for_them(self, srv, strangers):
        async with serve(srv) as s:
            await spend(s, ADMIN)
            assert await status(s, 'GET', USERS, headers=admin(ADMIN)) == 429
            assert await knock(s, strangers, len(strangers)) == [401] * len(strangers)


class TestEachAdminsOwn:

    @pytest.mark.asyncio
    async def test_the_request_over_the_limit_is_refused(self, srv):
        async with serve(srv) as s:
            await spend(s, ADMIN)
            async with s.get(USERS, headers=admin(ADMIN)) as resp:
                assert resp.status == 429
                assert await resp.json() == REFUSED
            async with s.post('/api/admin/broadcast', headers=admin(ADMIN),
                              json=PREVIEW) as resp:
                assert resp.status == 429
                assert await resp.json() == REFUSED

    @pytest.mark.asyncio
    async def test_one_admins_requests_do_not_spend_anothers(self, srv):
        async with serve(srv) as s:
            await spend(s, ADMIN)
            assert await status(s, 'GET', USERS, headers=admin(ADMIN)) == 429
            # the other admin has a whole budget, and it is counted too
            await spend(s, OTHER_ADMIN)
            assert await status(s, 'GET', USERS, headers=admin(OTHER_ADMIN)) == 429

    @pytest.mark.asyncio
    async def test_initdata_and_the_admin_token_are_one_admin(self, srv, signed_init_data):
        # initData carries the id as a number, the token as a string
        by_token = admin(ADMIN)
        by_init = nekoadmin(initData=signed_init_data(BOT_TOKEN, ADMIN))
        async with serve(srv) as s:
            for n in range(LIMIT):
                assert await status(s, 'GET', USERS, headers=(by_token, by_init)[n % 2]) == 200
            assert await status(s, 'GET', USERS, headers=by_init) == 429
            assert await status(s, 'GET', USERS, headers=by_token) == 429


class TestWhatTheLimitCovers:

    @pytest.mark.asyncio
    async def test_every_limited_route_refuses_an_admin_over_the_limit(self, srv):
        async with serve(srv) as s:
            await spend(s, ADMIN)
            for method, path in LIMITED:
                assert await status(s, method, path, headers=admin(ADMIN)) == 429, (method, path)
                assert await status(s, method, path) == 401, (method, path)

    @pytest.mark.asyncio
    async def test_the_other_admin_routes_spend_nothing(self, srv):
        async with serve(srv) as s:
            for _ in range(LIMIT + 1):
                assert await status(s, 'GET', OUTSIDE, headers=admin(ADMIN)) == 200
            assert await status(s, 'GET', USERS, headers=admin(ADMIN)) == 200
