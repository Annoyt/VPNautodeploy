"""In-process dashboard server for browser E2E tests.

Runs the REAL WebAppServer (real Database on a temp sqlite, real
StateMachine, real admin_token auth) on a random localhost port in a
daemon thread. Only the outer world is mocked: no Telegram bot, no
x-ui panel, no notification sends.
"""

import asyncio
import socket
import threading
import time
from unittest.mock import AsyncMock, Mock

import pytest

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.models.user import User
from bot.utils.admin_token import make_admin_token

E2E_BOT_TOKEN = 'e2e_test_bot_token'
E2E_ADMIN_ID = '1652899'


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class E2EStack:
    admin_id = E2E_ADMIN_ID     # whom the token signs in; audit rows carry it

    def __init__(self, db, base_url, token, server):
        self.db = db
        self.base_url = base_url
        self.token = token
        # The running WebAppServer: a test may swap one of its services
        # for the length of the test (see test_dashboard_playwright.py,
        # the `notifications` fixture).
        self.server = server
        self._seq = 0

    def dashboard_url(self) -> str:
        return f"{self.base_url}/?admin_token={self.token}"

    def seed_user(self, status: str, **kw) -> str:
        """Create a uniquely-named user; returns its chat_id."""
        self._seq += 1
        chat_id = f"e2e_{status}_{self._seq}"
        self.db.save_user(User(
            chat_id=chat_id, username=chat_id, status=status,
            quota_gb=kw.pop('quota_gb', 10.0), **kw,
        ))
        return chat_id

    def wait_user(self, chat_id: str, timeout: float = 6.0, **expected):
        """Poll the DB until the user's row has every expected column value
        in one read; returns that row.

        Name every column the test is about, not the status alone. A
        dashboard action writes the user in more than one save: the status
        first, then the quota of a paid grant or the reject count. A test
        that waited for the status and then read the other column off the
        same row could read it between the two saves (CI, 2026-12-19).
        """
        deadline = time.monotonic() + timeout
        while True:
            u = self.db.get_user(chat_id)
            seen = None if u is None else {c: getattr(u, c) for c in expected}
            if seen == expected:
                return u
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        if seen is None:
            raise AssertionError(f"{chat_id}: no such user after {timeout}s")
        late = '; '.join(
            f"expected {col} {want!r}, still {seen[col]!r}"
            for col, want in expected.items() if seen[col] != want)
        raise AssertionError(f"{chat_id}: {late} after {timeout}s")

    def wait_status(self, chat_id: str, expected: str, timeout: float = 6.0):
        """Poll the DB until the user reaches the expected status."""
        return self.wait_user(chat_id, timeout=timeout, status=expected)


@pytest.fixture(autouse=True)
def _fresh_admin_budget(monkeypatch):
    """Every test starts with the whole admin rate-limit budget.

    The limiter counts 60 requests a minute per admin, in one place for the
    process, and every test of the stage, on every server a test starts,
    signs in as the same admin: left alone, they spend one budget. The
    stage had used 52 of the 60 by the end of the bot-token tests (measured
    2026-12-19, when the key was the caller's address: one budget for the
    stage just the same), so a test passed or failed by what ran before it.
    That day the pages of two failed tests, left open on the Users tab,
    re-read the list on every later user_update and took the rest: a third
    test's POST got a 429.

    A new limiter rather than a reset of one key: the key became the
    admin's id on 2026-12-23 (AGENTS.md §82), and the reset by the old key
    then reset nothing without an error: the stage spent 56 of the 60 by
    the end of one test and the next one's list got a 429.
    """
    from bot.utils import rate_limit
    monkeypatch.setattr(rate_limit, '_admin_rate_limiter', rate_limit.RateLimiter())


@pytest.fixture(scope='session')
def e2e_stack(tmp_path_factory):
    db = Database(str(tmp_path_factory.mktemp('e2e') / 'bot.db'))

    config = Mock()
    config.BOT_TOKEN = E2E_BOT_TOKEN
    config.PAID_TRAFFIC_GB = 100
    config.is_admin = lambda uid: str(uid) == E2E_ADMIN_ID

    # The panel stays out of the picture: no traffic for anyone. A bare
    # Mock answered a Mock for a user with a panel email, and the users
    # list failed on it (Mock + Mock).
    xui = Mock()
    xui.get_all_traffic = Mock(return_value={})
    xui.get_client_traffic = AsyncMock(return_value=None)
    server = WebAppServer(config, db, xui_service=xui)
    server.notification_service = Mock()
    base = serve_in_thread(server)
    token = make_admin_token(E2E_BOT_TOKEN, E2E_ADMIN_ID)
    return E2EStack(db, base, token, server)


def serve_in_thread(server, name='e2e-webapp') -> str:
    """Run ``server.app`` on 127.0.0.1 in a daemon thread; its base URL."""
    port = _free_port()

    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        from aiohttp import web
        runner = web.AppRunner(server.app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, '127.0.0.1', port)
        loop.run_until_complete(site.start())
        loop.run_forever()

    threading.Thread(target=_run, daemon=True, name=name).start()

    # Wait for the server to accept connections.
    import urllib.request
    base = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            urllib.request.urlopen(f"{base}/health", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError('e2e web server did not start')
    return base
