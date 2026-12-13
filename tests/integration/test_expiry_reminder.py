"""The expiry reminder a day before the end reaches every payer.

The hourly reminder (``NotificationService.check_expiring_subscriptions``)
reads ``Database.get_expiring_subscriptions``. That read only the active
subscriptions rows, and a Stars payment created none: ``grant_paid_access``
updated an active row, and only /approve_payment and the dashboard's grant
create one. A payer who paid only with Stars was never reminded.

Now ``grant_paid_access`` creates the row for a payer who has none, and the
reminder also finds a payer without a row by the paid-until date in users:
whoever paid with Stars before that has no row until their next payment.

Real sqlite (Database, the repo's schema), the real PaymentHandler,
grant_paid_access and NotificationService; Telegram is a Mock. The window is
SQLite's own clock (``datetime('now')``, UTC), so dates here are set from
the real UTC time.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from bot.core.database import Database
from bot.handlers.payments import PaymentHandler
from bot.models.user import User
from bot.services import billing
from bot.services.notifications import NotificationService

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

REMINDER = 'истекает через 24 часа'


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def _seed(db, chat_id, status='demo', paid_until=None):
    db.save_user(User(
        chat_id=chat_id, username=f'u{chat_id}', status=status, quota_gb=10.0,
        lang='ru', subscription_expiry=paid_until.isoformat() if paid_until else None))


def _pay(db, chat_id, charge, months=1):
    config = Mock()
    config.SUPER_ADMIN_ID = '1652899'
    config.FORUM_ENABLED = False
    config.PAID_TRAFFIC_GB = 100
    bot = Mock()
    bot.services = {}
    PaymentHandler(bot, db, config)._on_successful_payment({
        'chat': {'id': int(chat_id)},
        'successful_payment': {
            'currency': 'XTR', 'total_amount': 100 * months,
            'invoice_payload': f'sub:{chat_id}:{months}',
            'telegram_payment_charge_id': charge,
        },
    })


def _rows(db, chat_id):
    with db._connect() as conn:
        return [tuple(r) for r in conn.execute(
            'SELECT plan_type, expires_at, is_active FROM subscriptions'
            ' WHERE chat_id = ? ORDER BY id', (chat_id,))]


async def _remind(db):
    """One run of the hourly job; the chat ids it reminded."""
    bot = Mock()
    await NotificationService(bot, db, Mock()).check_expiring_subscriptions()
    return [c.kwargs['chat_id'] for c in bot.send_message.call_args_list
            if REMINDER in c.kwargs.get('text', '')]


class TestTheRow:

    def test_a_stars_payment_creates_the_row(self, db):
        _seed(db, '101')
        _pay(db, '101', 'charge-1')
        user = db.get_user('101')
        assert _rows(db, '101') == [('stars', user.subscription_expiry, 1)]

    def test_the_next_payment_moves_it(self, db):
        _seed(db, '101')
        _pay(db, '101', 'charge-1')
        _pay(db, '101', 'charge-2', months=3)
        user = db.get_user('101')
        assert _rows(db, '101') == [('stars', user.subscription_expiry, 1)]

    def test_an_admins_row_is_kept(self, db):
        _seed(db, '101', status='paid', paid_until=_utcnow() + timedelta(days=3))
        db.create_subscription('101', plan_type='monthly',
                               end_date=db.get_user('101').subscription_expiry)
        _pay(db, '101', 'charge-1')
        user = db.get_user('101')
        assert _rows(db, '101') == [('monthly', user.subscription_expiry, 1)]


class TestTheReminder:

    @pytest.mark.asyncio
    async def test_a_stars_payer_is_reminded_a_day_before(self, db, monkeypatch):
        # Paid 30 days ago minus 12 hours: the month ends in 12 hours.
        paid_at = _utcnow() - timedelta(days=30) + timedelta(hours=12)
        monkeypatch.setattr(billing, '_utcnow', lambda: paid_at)
        _seed(db, '101')
        _pay(db, '101', 'charge-1')

        assert await _remind(db) == ['101']
        assert await _remind(db) == []          # once a day

    @pytest.mark.asyncio
    async def test_a_payer_without_a_row_is_reminded(self, db):
        # Paid with Stars before the row existed: only users knows the date.
        _seed(db, '102', status='paid', paid_until=_utcnow() + timedelta(hours=12))
        assert _rows(db, '102') == []
        assert await _remind(db) == ['102']

    @pytest.mark.asyncio
    async def test_a_payers_open_ticket_is_reminded(self, db):
        _seed(db, '103', status='support_topic', paid_until=_utcnow() + timedelta(hours=6))
        assert await _remind(db) == ['103']

    @pytest.mark.asyncio
    async def test_who_is_not_reminded(self, db):
        soon = _utcnow() + timedelta(hours=12)
        _seed(db, '201', status='demo', paid_until=soon)        # not a payer
        _seed(db, '202', status='banned', paid_until=soon)
        _seed(db, '203', status='paid', paid_until=_utcnow() - timedelta(hours=1))
        _seed(db, '204', status='paid', paid_until=_utcnow() + timedelta(days=3))
        _seed(db, '205', status='paid')                         # no date
        assert await _remind(db) == []

    def test_a_payer_with_a_row_is_listed_once(self, db):
        soon = _utcnow() + timedelta(hours=12)
        _seed(db, '104', status='paid', paid_until=soon)
        db.create_subscription('104', plan_type='monthly', end_date=soon.isoformat())
        assert [r['chat_id'] for r in db.get_expiring_subscriptions(hours=24)] == ['104']

    def test_the_row_decides_for_its_holder(self, db):
        # Whoever has an active row is read by the row, as before.
        _seed(db, '105', status='paid', paid_until=_utcnow() + timedelta(hours=12))
        db.create_subscription('105', plan_type='monthly',
                               end_date=(_utcnow() + timedelta(days=20)).isoformat())
        assert db.get_expiring_subscriptions(hours=24) == []
