"""A sync call to the panel closes the session it opened
(XUIService._run_sync).

Every sync wrapper of XUIService runs its call in an event loop of its own
(asyncio.run, on a worker thread when a loop is already running there).
The aiohttp session the call opens belongs to that loop and can serve no
later call: the next call makes its own and logs in again. Until
2026-12-03 nobody closed it, and when the service was freed aiohttp
logged two ERROR lines on the asyncio logger, «Unclosed client session»
and «Unclosed connector». On entry the traffic mirror
(NotificationService._sync_traffic_to_botdb_sync) printed that pair every
10 minutes, about 144 a day, and scripts/demo_expiry.py ended its output
with it.

Real XUIService, XUIAPIClient and aiohttp, over HTTP to a fake 3x-ui
panel. Like the real panel, it keeps connections alive: aiohttp reports
«Unclosed connector» only for a connection left in its pool. The bot.db
is a real sqlite file, with the users columns the job uses as prod's
table has them (traffic_up / traffic_down are not in the repo's
CREATE TABLE, AGENTS.md §5).
"""

import asyncio
import gc
import json
import logging
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

import aiohttp
import pytest

from bot.services.notifications import NotificationService
from bot.services.xui_service import XUIService

GB = 1024 ** 3
BASE = '/this_is_fine'
API = f'{BASE}/panel/api/inbounds'
# What one read of every client's counters asks the panel: the landing
# page (CSRF token and cookie), the login, the inbound list.
ONE_READ = [('GET', f'{BASE}/'), ('POST', f'{BASE}/login'), ('GET', f'{API}/list')]


def stat(email, up, down, total):
    return {'email': email, 'up': up, 'down': down, 'total': total,
            'enable': True, 'expiryTime': 0}


# Two inbounds, as on exit: a key is on several, with the same row on each.
INBOUNDS = [
    {'id': 1, 'clientStats': [stat('a@x', int(1.5 * GB), int(0.25 * GB), 10 * GB),
                              stat('b@x', 0, 0, 0)]},
    {'id': 2, 'clientStats': [stat('a@x', int(1.5 * GB), int(0.25 * GB), 10 * GB),
                              stat('c@x', 3 * GB, 4 * GB, 100 * GB)]},
]


class FakePanel:
    """The exit's 3x-ui, as much of it as a read of the counters needs,
    over HTTP/1.1 with keep-alive. ``requests`` is what it was asked, in
    order."""

    def __init__(self, inbounds):
        self.inbounds = inbounds
        self.requests = []
        panel = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def _answer(self, body, content_type='application/json', cookie=False):
                raw = body.encode()
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(raw)))
                if cookie:
                    self.send_header('Set-Cookie', '3x-ui=session; Path=/')
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                panel.requests.append(('GET', self.path))
                if self.path == f'{BASE}/':
                    return self._answer('<meta name="csrf-token" content="csrf-1">',
                                        'text/html', cookie=True)
                if self.path == f'{API}/list':
                    return self._answer(json.dumps(
                        {'success': True, 'obj': panel.inbounds}))
                self.send_error(404)

            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                panel.requests.append(('POST', self.path))
                if self.path == f'{BASE}/login':
                    return self._answer(json.dumps({'success': True}))
                self.send_error(404)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever,
                         kwargs={'poll_interval': 0.05}, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def panel():
    p = FakePanel(INBOUNDS)
    yield p
    p.stop()


def config(panel, tmp_path):
    return SimpleNamespace(
        DB_PATH=str(tmp_path / 'bot.db'),
        XUI_API_URL=panel.url,
        XUI_DB_PATH=str(tmp_path / 'no-x-ui.db'),   # API mode, as on entry
        XUI_USERNAME='u', XUI_PASSWORD='p',
        XUI_BASE_PATH=BASE, XUI_API_PATH=API,
    )


def unclosed(caplog):
    """What the asyncio logger said about sessions left open. The service
    is freed by then; collect so that a session in a cycle is reported
    now, in this test, and not in whichever test runs next."""
    gc.collect()
    return [r.getMessage().splitlines()[0] for r in caplog.records
            if r.name == 'asyncio' and 'Unclosed' in r.getMessage()]


# Users as the job finds them: on the panel or not, active or not.
USERS = [
    ('1', 'a@x', 'demo'),
    ('2', 'b@x', 'paid'),
    ('3', 'gone@x', 'demo'),      # not on the panel
    ('4', 'c@x', 'banned'),       # on the panel, not active
]
BEFORE = (7.0, 7.0, None)         # traffic_up, traffic_down, last_traffic_update


def bot_db(path):
    conn = sqlite3.connect(path)
    conn.execute('CREATE TABLE users (chat_id TEXT PRIMARY KEY, email TEXT, '
                 'status TEXT, traffic_up REAL DEFAULT 0, '
                 'traffic_down REAL DEFAULT 0, last_traffic_update TEXT)')
    conn.executemany('INSERT INTO users VALUES (?, ?, ?, ?, ?, ?)',
                     [u + BEFORE for u in USERS])
    conn.commit()
    conn.close()


def users_after(path):
    conn = sqlite3.connect(path)
    rows = conn.execute('SELECT email, traffic_up, traffic_down, '
                        'last_traffic_update FROM users').fetchall()
    conn.close()
    return {email: tuple(rest) for email, *rest in rows}


def run_job(cfg, times=1):
    """Run the mirror ``times`` times, as the scheduler does; return what
    each run handed to the quota alerts (nothing when it stopped early)."""
    svc = NotificationService(Mock(), Mock(), cfg)
    with patch.object(svc, '_send_quota_threshold_alerts') as alerts:
        for _ in range(times):
            svc._sync_traffic_to_botdb_sync()
    return [c.args for c in alerts.call_args_list]


class TestTrafficMirror:
    """NotificationService._sync_traffic_to_botdb_sync, the 10-minute job
    whose runs printed the pair on entry (docs/flows/10, A8–A13)."""

    def test_a_run_leaves_no_session_open(self, panel, tmp_path, caplog):
        cfg = config(panel, tmp_path)
        bot_db(cfg.DB_PATH)

        with caplog.at_level(logging.ERROR, logger='asyncio'):
            run_job(cfg)
            assert unclosed(caplog) == []
        assert panel.requests == ONE_READ, 'the job must have read the panel'

    def test_a_run_reads_and_writes_what_it_did(self, panel, tmp_path):
        """One read of the panel per run, as before: each run's loop
        needs its own session and login. Every panel email gets its GB
        and the time; the rest of bot.db stays as it was. The alerts get
        the panel's counters and the active users."""
        cfg = config(panel, tmp_path)
        bot_db(cfg.DB_PATH)

        handed = run_job(cfg, times=2)

        assert panel.requests == ONE_READ * 2
        after = users_after(cfg.DB_PATH)
        assert after['a@x'][:2] == (1.5, 0.25)
        assert after['b@x'][:2] == (0.0, 0.0)
        assert after['c@x'][:2] == (3.0, 4.0)
        for email in ('a@x', 'b@x', 'c@x'):
            assert after[email][2], f'{email}: last_traffic_update not set'
        assert after['gone@x'] == BEFORE
        traffic = {'a@x': {'upload': int(1.5 * GB), 'download': int(0.25 * GB),
                           'total': 10 * GB},
                   'b@x': {'upload': 0, 'download': 0, 'total': 0},
                   'c@x': {'upload': 3 * GB, 'download': 4 * GB, 'total': 100 * GB}}
        active = {'a@x': ('1', 'demo'), 'b@x': ('2', 'paid'),
                  'gone@x': ('3', 'demo')}
        assert handed == [(traffic, active)] * 2

    def test_an_empty_panel_ends_the_run_with_nothing_written(
            self, tmp_path, caplog):
        empty = FakePanel([])
        try:
            cfg = config(empty, tmp_path)
            bot_db(cfg.DB_PATH)
            with caplog.at_level(logging.ERROR, logger='asyncio'):
                handed = run_job(cfg)
                assert unclosed(caplog) == []
            assert empty.requests == ONE_READ
        finally:
            empty.stop()
        assert handed == []
        assert all(row == BEFORE for row in users_after(cfg.DB_PATH).values())


class TestRunSync:
    """XUIService._run_sync, the bridge every sync wrapper goes through."""

    def test_a_call_from_a_running_loop_closes_its_session(
            self, panel, tmp_path, caplog):
        """With a loop already running (the web server's), the call runs
        on a worker thread, in a loop of its own there."""
        xui = XUIService(config(panel, tmp_path))

        async def handler():
            return xui.get_all_traffic()

        with caplog.at_level(logging.ERROR, logger='asyncio'):
            traffic = asyncio.run(handler())
            del xui
            assert unclosed(caplog) == []
        assert set(traffic) == {'a@x', 'b@x', 'c@x'}
        assert panel.requests == ONE_READ

    def test_the_read_of_demo_expiry_closes_its_session(
            self, panel, tmp_path, caplog):
        """scripts/demo_expiry.py reads every key through client_rows_sync
        and ended its output with the same pair."""
        xui = XUIService(config(panel, tmp_path))

        with caplog.at_level(logging.ERROR, logger='asyncio'):
            rows = xui.client_rows_sync()
            del xui
            assert unclosed(caplog) == []
        assert rows['c@x']['total'] == 100 * GB

    def test_a_call_that_fails_closes_its_session_too(
            self, panel, tmp_path, caplog):
        xui = XUIService(config(panel, tmp_path))

        async def read_then_fail():
            await xui.api.get_inbounds()
            raise ValueError('after the read')

        with caplog.at_level(logging.ERROR, logger='asyncio'):
            with pytest.raises(ValueError, match='after the read'):
                xui._run_sync(read_then_fail())
            del xui
            assert unclosed(caplog) == []
        assert panel.requests == ONE_READ

    def test_a_failed_close_keeps_the_result(self, panel, tmp_path, caplog,
                                            monkeypatch):
        real_close = aiohttp.ClientSession.close

        async def close_then_fail(session):
            await real_close(session)
            raise OSError('close failed')

        monkeypatch.setattr(aiohttp.ClientSession, 'close', close_then_fail)
        xui = XUIService(config(panel, tmp_path))

        with caplog.at_level(logging.WARNING, logger='bot.services.xui_service'):
            rows = xui.client_rows_sync()
        assert rows['c@x']['total'] == 100 * GB
        assert 'X-UI API session close failed: close failed' in caplog.text

    def test_a_session_of_another_loop_is_left_open(self, panel, tmp_path):
        """A service shared with the web server may hold a session of the
        web server's loop when the call ends: it is in use there, and
        closing it from the call's loop would cut that use short."""
        xui = XUIService(config(panel, tmp_path))
        other = asyncio.new_event_loop()

        async def open_session():
            return aiohttp.ClientSession()

        theirs = other.run_until_complete(open_session())
        try:
            async def call():
                xui.api.session = theirs    # the other loop's call, meanwhile
                return 'done'

            assert xui._run_sync(call()) == 'done'
            assert not theirs.closed
            assert xui.api.session is theirs
        finally:
            other.run_until_complete(theirs.close())
            other.close()
