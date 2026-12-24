"""Pytest configuration and shared fixtures"""

import json
import os
import sqlite3
import tempfile
from pathlib import Path
from time import monotonic

import pytest
import pytest_asyncio

# Configure pytest-asyncio
pytest_plugins = ('pytest_asyncio',)


def _pressure_file(cgroup='/proc/self/cgroup', root='/sys/fs/cgroup'):
    """Where the kernel counts how long processes wait for memory. This run's
    own cgroup feels both a machine and a container that ran out of it; a
    kernel without cgroup v2 counts the whole machine only."""
    try:
        path = Path(cgroup).read_text().rpartition('0::/')[2].strip()
        own = Path(root, path, 'memory.pressure')
        if own.is_file():
            return own
    except OSError:
        pass
    return Path('/proc/pressure/memory')


MEMORY_PRESSURE = _pressure_file()
_test_began = pytest.StashKey()


def _memory_stall():
    """Seconds, on a counter that only grows, in which every process there
    that had work waited for memory (the "full" line); None if not counted."""
    try:
        for line in MEMORY_PRESSURE.read_text().splitlines():
            if line.startswith('full '):
                return int(line.rpartition('total=')[2]) / 1e6
    except (OSError, ValueError):
        pass
    return None


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    item.stash[_test_began] = monotonic(), _memory_stall()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """A test that fails on a timeout says how long the run waited for memory
    meanwhile. A process that takes all the memory stops every other one for
    minutes, and the limit runs out in a test whose code is fine: on
    2026-12-23 a two-minute stall used up a 60 s limit."""
    report = yield
    if call.excinfo and 'Timeout' in type(call.excinfo.value).__name__:
        began, before = item.stash[_test_began]
        now = _memory_stall()
        if before is not None and now is not None:
            report.sections.append(('memory', (
                f'This run waited for memory for {now - before:.1f} s of the {monotonic() - began:.1f} s'
                f' since this test began ({MEMORY_PRESSURE}).\n'
                'Close to the time limit: the machine or the container ran out of memory, the code may'
                ' be fine. Close to 0: look for what the code waits for.')))
    return report


@pytest.fixture(autouse=True)
def _fresh_lockdown_front_cache():
    """lockdown.fronted_passes keeps its answer per (db, ASN) for 5 min, and
    object ids are reused between tests."""
    from bot.services import lockdown
    lockdown._fronted_cache.clear()
    yield
    lockdown._fronted_cache.clear()


@pytest.fixture(autouse=True)
def _no_renew_settle(monkeypatch):
    """The monthly renewal waits RENEW_SETTLE_S for the panel's traffic
    job before it re-reads the clients; no test waits for a real panel."""
    from bot.services.notifications import NotificationService
    monkeypatch.setattr(NotificationService, 'RENEW_SETTLE_S', 0)


@pytest.fixture(autouse=True)
def _fresh_hy2_auth_memory():
    """hy2 auth's remembered rows are process-wide
    (bot/services/hy2_auth_rows.py): a key one test let in must not be let
    in from memory by the next test's broken db."""
    from bot.services import hy2_auth_rows
    hy2_auth_rows.clear()
    yield
    hy2_auth_rows.clear()


@pytest.fixture(autouse=True)
def _fresh_telegram_seen():
    """When the Bot API last answered is process-wide
    (bot/core/telegram_client.py, TG_API_SEEN), and /health reports it: a
    client one test drove must not make the next test's bot say how long
    ago Telegram answered it."""
    from bot.core import telegram_client
    telegram_client.TG_API_SEEN.update(first_try=None, last_ok=None)
    yield
    telegram_client.TG_API_SEEN.update(first_try=None, last_ok=None)


@pytest.fixture(autouse=True)
def _hermetic_geoip(monkeypatch, tmp_path_factory):
    """GeoIP never downloads anything and never reads /var/lib in tests.

    bot/services/geoip.py fetches the db-ip mmdb into
    /var/lib/vpn-bot/geoip on the first lookup whenever maxminddb is
    importable, and requirements.txt installs it. A dev box without
    maxminddb answered every lookup with a quiet None; a clean venv (CI)
    failed the /onlines tests with PermissionError('/var/lib/vpn-bot'),
    and where that dir is writable they went to download.db-ip.com
    mid-test (country ~3 MB, city up to ~150 MB). Point the module at a
    directory that never exists and make the download a no-op: every
    lookup is None — what prod answers while its DB is missing. A test
    that needs a country patches bot.services.geoip.lookup itself.
    """
    from bot.services import geoip

    absent = tmp_path_factory.getbasetemp() / 'geoip-absent'
    monkeypatch.setattr(geoip, '_DB_DIR', str(absent))
    for attr in ('_DB_PATH', '_ASN_DB_PATH', '_CITY_DB_PATH'):
        name = os.path.basename(getattr(geoip, attr))
        monkeypatch.setattr(geoip, attr, str(absent / name))
    monkeypatch.setattr(geoip, '_download_db', lambda *a, **kw: False)
    # Fresh readers and caches: a lookup cached as a miss by one test
    # must not answer for a later test that fakes a reader.
    for attr in ('_reader', '_asn_reader', '_city_reader'):
        monkeypatch.setattr(geoip, attr, None)
    for attr in ('_cache', '_asn_cache', '_city_cache'):
        monkeypatch.setattr(geoip, attr, {})


@pytest.fixture(autouse=True)
def _fresh_fallback_membership_cache():
    """FallbackNodeService keeps its panel-membership cache and its panel
    skip window on the class — one per process, as in prod, where /sub
    builds a new service per request. A check cached, or a panel found
    dead, by one test must not answer for the next."""
    from bot.services.fallback_node import FallbackNodeService

    FallbackNodeService._ensure_cache.clear()
    FallbackNodeService._drop_cache.clear()
    FallbackNodeService._panel_skip_until = 0.0
    yield
    FallbackNodeService._ensure_cache.clear()
    FallbackNodeService._drop_cache.clear()
    FallbackNodeService._panel_skip_until = 0.0


@pytest.fixture(autouse=True)
def _fresh_user_status_skip_window():
    """bot/services/user_status.py skips the panel for a minute after a
    timeout, once per process, as in prod. A panel found slow by one test
    must not hide the traffic from the next."""
    from bot.services import user_status

    user_status._skip_until = 0.0
    yield
    user_status._skip_until = 0.0


@pytest.fixture
def mock_xui_db():
    """Create temporary X-UI database with test inbound"""
    with tempfile.NamedTemporaryFile(suffix='.db', delete=False) as f:
        db_path = f.name
    
    conn = sqlite3.connect(db_path)
    c = conn.cursor()
    
    # inbounds table
    c.execute('''
        CREATE TABLE inbounds (
            id INTEGER PRIMARY KEY,
            protocol TEXT,
            port INTEGER,
            settings TEXT
        )
    ''')
    
    # Insert test VLESS inbound
    settings = json.dumps({
        'clients': [
            {
                'id': 'test-client-uuid',
                'email': 'test_client@nekovo.ru',
                'flow': 'xtls-rprx-vision',
                'enable': True
            }
        ]
    })
    c.execute(
        "INSERT INTO inbounds (id, protocol, port, settings) VALUES (?, ?, ?, ?)",
        (1, 'vless', 443, settings)
    )
    
    # client_traffics table
    c.execute('''
        CREATE TABLE client_traffics (
            id INTEGER PRIMARY KEY,
            email TEXT,
            up INTEGER DEFAULT 0,
            down INTEGER DEFAULT 0,
            total INTEGER DEFAULT 0
        )
    ''')
    
    # Insert test traffic data
    c.execute(
        "INSERT INTO client_traffics (email, up, down, total) VALUES (?, ?, ?, ?)",
        ('test_client@nekovo.ru', 1024**3, 2 * 1024**3, 3 * 1024**3)
    )
    
    conn.commit()
    conn.close()
    
    yield db_path
    
    # Cleanup
    os.unlink(db_path)


@pytest.fixture
def mock_bot_db():
    """Create temporary bot database with migrations"""
    with tempfile.NamedTemporaryFile(suffix='.db', delete=False) as f:
        db_path = f.name
    
    from bot.core.database import Database
    db = Database(db_path)
    
    yield db
    
    # Cleanup
    os.unlink(db_path)


@pytest.fixture
def sample_user():
    """Create sample user for tests"""
    from bot.models import User
    
    return User(
        chat_id='123456789',
        username='testuser',
        uuid='test-uuid-123',
        email='test_user@nekovo.ru',
        status='demo',
        lang='ru',
        platform='android',
        support_topic_id=42
    )


@pytest.fixture
def sample_pending_user():
    """Create sample pending user for tests"""
    from bot.models import User
    
    return User(
        chat_id='987654321',
        username='pendinguser',
        status='pending_demo',
        lang='en'
    )


@pytest.fixture
def mock_config():
    """Create mock config for tests"""
    from unittest.mock import Mock
    
    config = Mock()
    config.BOT_TOKEN = 'test_token_123'
    config.DB_PATH = '/tmp/test.db'
    config.XUI_DB_PATH = '/tmp/test_xui.db'
    config.SUPER_ADMIN_ID = '1652899'
    config.FORUM_ENABLED = False
    config.FORUM_GROUP_ID = None
    config.DEMO_TRAFFIC_GB = 5
    config.DEMO_DAYS = 7
    config.ENTRY_NODE_IP = '203.0.113.20'
    config.REALITY_PUBLIC_KEY = 'test_pubkey_123456789'
    config.SNI_VALUE = 'www.microsoft.com'
    config.SID_VALUE = 'test_sid'
    config.MODE = 'PM'
    config.TOPIC_REQUESTS = 15
    config.TOPIC_SUPPORT = 17
    config.TOPIC_PAYMENTS = 16
    config.TOPIC_STATS = 18
    config.TOPIC_SOLVED = 37
    
    def mock_is_admin(user_id):
        return str(user_id) == config.SUPER_ADMIN_ID
    
    config.is_admin = mock_is_admin
    
    return config


@pytest.fixture
def mock_telegram_bot():
    """Create mock Telegram bot for tests"""
    from unittest.mock import Mock
    
    bot = Mock()
    bot.send_message = Mock(return_value={'message_id': 123})
    bot.send_message_to_topic = Mock(return_value={'message_id': 456})
    bot.answer_callback_query = Mock(return_value=True)
    bot.forward_message = Mock(return_value={'message_id': 789})
    bot.create_forum_topic = Mock(return_value=999)
    
    return bot


@pytest.fixture
def signed_init_data():
    """``sign(bot_token, user_id)``: Telegram Mini App initData for that
    user, signed the way Telegram signs it (core.telegram.org/bots/webapps,
    "Validating data received via the Mini App") — the raw query string
    the page finds in ``Telegram.WebApp.initData``."""
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode

    def sign(bot_token: str, user_id, **override) -> str:
        """``override``: a field's value instead of the default (e.g.
        ``auth_date=<epoch>``); None leaves the field out."""
        fields = {
            'query_id': 'AAHtestquery',
            'user': json.dumps({'id': int(user_id), 'first_name': 'Admin'},
                               separators=(',', ':')),
            'auth_date': str(int(time.time())),
        }
        for name, value in override.items():
            if value is None:
                fields.pop(name, None)
            else:
                fields[name] = str(value)
        check = '\n'.join(f'{k}={v}' for k, v in sorted(fields.items()))
        secret = hmac.new(b'WebAppData', bot_token.encode(), hashlib.sha256).digest()
        fields['hash'] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return urlencode(fields)

    return sign
