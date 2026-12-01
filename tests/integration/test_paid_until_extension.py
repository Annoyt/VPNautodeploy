"""Every grant of paid time counts from the paid-until date while it is still
ahead, in UTC (``billing.extended_paid_until``): a Stars payment, the
admin's /approve_payment and the dashboard's «⭐ Paid».

/approve_payment used to set now + 30 days by the server's clock: a payer
who renewed early lost the days they had left, and a server clock off UTC
moved the date by its offset.

Real sqlite (Database, the repo's schema), the real handlers,
grant_paid_access and StateMachine; Telegram and the panel are Mocks.
"""

import time
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.handlers.admin.users import AdminUsersMixin
from bot.handlers.payments import PaymentHandler
from bot.models.user import User
from bot.services import billing

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

NOW = datetime(2026, 12, 1, 12, 0, 0)
CHAT = '515151'


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(billing, '_utcnow', lambda: NOW)


def _config():
    config = Mock()
    config.SUPER_ADMIN_ID = '1652899'
    config.FORUM_ENABLED = False
    config.PAID_TRAFFIC_GB = 100
    config.BOT_TOKEN = 'test_token'
    return config


def _bot():
    bot = Mock()
    bot.services = {}                       # no panel
    bot.send_message = Mock(return_value={'message_id': 1})
    return bot


def _seed(db, status='paid', paid_until=None):
    db.save_user(User(
        chat_id=CHAT, username='payer', status=status, quota_gb=10.0, lang='ru',
        subscription_expiry=paid_until.isoformat() if paid_until else None))


def _stars(db):
    PaymentHandler(_bot(), db, _config())._on_successful_payment({
        'chat': {'id': int(CHAT)},
        'successful_payment': {
            'currency': 'XTR', 'total_amount': 100,
            'invoice_payload': f'sub:{CHAT}:1',
            'telegram_payment_charge_id': 'charge-1',
        },
    })


def _approve_payment(db):
    bot = _bot()
    AdminUsersMixin(bot, db, _config()).approve_payment('admin_chat', [CHAT])
    return bot


async def _dashboard(db):
    server = WebAppServer(_config(), db, xui_service=Mock())
    server.notification_service = Mock()

    async def body():
        return {'action': 'grant_paid'}
    request = Mock()
    request.match_info = {'chat_id': CHAT}
    request.json = body
    with patch.object(server, '_validate_admin_with_rate_limit',
                      return_value=({'id': 1652899}, None)):
        response = await server.handle_user_action(request)
    assert response.status == 200


async def _grant(surface, db):
    if surface == 'stars':
        _stars(db)
    elif surface == 'approve_payment':
        _approve_payment(db)
    else:
        await _dashboard(db)


def _paid_until(db):
    return datetime.fromisoformat(db.get_user(CHAT).subscription_expiry)


SURFACES = ('stars', 'approve_payment', 'dashboard')


class TestOneRule:

    @pytest.mark.asyncio
    @pytest.mark.parametrize('surface', SURFACES)
    async def test_the_days_left_are_kept(self, surface, db, clock):
        _seed(db, paid_until=NOW + timedelta(days=10))
        await _grant(surface, db)
        assert _paid_until(db) == NOW + timedelta(days=40)
        assert db.get_user(CHAT).status == 'paid'

    @pytest.mark.asyncio
    @pytest.mark.parametrize('surface', SURFACES)
    async def test_after_the_date_from_now(self, surface, db, clock):
        _seed(db, paid_until=NOW - timedelta(days=5))
        await _grant(surface, db)
        assert _paid_until(db) == NOW + timedelta(days=30)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('surface', SURFACES)
    async def test_a_first_grant_from_now(self, surface, db, clock):
        _seed(db, status='demo')
        await _grant(surface, db)
        assert _paid_until(db) == NOW + timedelta(days=30)

    @pytest.mark.asyncio
    @pytest.mark.parametrize('surface', SURFACES)
    async def test_a_date_with_a_zone(self, surface, db, clock):
        _seed(db)
        user = db.get_user(CHAT)
        user.subscription_expiry = '2026-12-11T15:00:00+03:00'      # 12:00 UTC
        db.save_user(user)
        await _grant(surface, db)
        assert _paid_until(db) == NOW + timedelta(days=40)


class TestApprovePayment:

    def test_the_row_and_the_admins_line_carry_the_date(self, db, clock):
        _seed(db, paid_until=NOW + timedelta(days=10))
        bot = _approve_payment(db)
        until = (NOW + timedelta(days=40)).isoformat()
        with db._connect() as conn:
            rows = [tuple(r) for r in conn.execute(
                'SELECT plan_type, expires_at FROM subscriptions WHERE chat_id = ?', (CHAT,))]
        assert rows == [('monthly', until)]
        texts = [c.kwargs.get('text', '') for c in bot.send_message.call_args_list]
        assert any('подтверждена. Подписка до 2027-01-10.' in t for t in texts)


@pytest.fixture
def server_clock_utc_plus_5(monkeypatch):
    """The server's local clock five hours ahead of UTC (POSIX TZ)."""
    monkeypatch.setenv('TZ', 'EKT-5')
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


class TestUtc:

    def test_approve_payment_counts_in_utc(self, db, server_clock_utc_plus_5):
        assert datetime.now() - datetime.now(timezone.utc).replace(tzinfo=None) \
            > timedelta(hours=4)
        _seed(db, status='demo')
        before = datetime.now(timezone.utc).replace(tzinfo=None)
        _approve_payment(db)
        after = datetime.now(timezone.utc).replace(tzinfo=None)
        assert before + timedelta(days=30) <= _paid_until(db) <= after + timedelta(days=30)
