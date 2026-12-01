"""A demo key's first expiry reaches the next monthly renewal (§74).

A new key got DEMO_DAYS (30): granted on the 1st of a 31-day month after
the renewal, it ran out on the 31st, hours before the next renewal. Now
every demo grant gets ``monthly_renewal.demo_grant_expiry_ms``: DEMO_DAYS
and never before the 8th of next month, the date the renewal writes.
The grants: a new Telegram key, a key for a mail request, a lost key put
back. A paid grant keeps its own date.

Real sqlite bot.db; the panel is a fake. The clock is fixed through
``monthly_renewal.utc_now``.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from bot.core.database import Database
from bot.handlers.admin.ops import AdminOpsMixin
from bot.handlers.callbacks.user import GetKeyHandler
from bot.models.user import User
from bot.services.billing import tier_client_values

from .test_limit_ip import FakePanel, config
from .test_monthly_renew_race import RacePanel, run_job

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

UTC = timezone.utc
DAY_MS = 86_400_000


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def ms(when):
    return int(when.timestamp() * 1000)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def at(when):
    return patch('bot.services.monthly_renewal.utc_now', return_value=when)


def new_telegram_key(db, panel, chat_id, when, **over):
    GetKeyHandler._inflight_chat_ids.clear()
    db._users.save(User(chat_id=chat_id, username=f'u{chat_id}', status='demo'))
    bot = Mock()
    bot.services = {'xui': panel}
    handler = GetKeyHandler(bot, db, config(**over))
    with at(when), patch.object(handler, '_send_key_to_user',
                                new_callable=AsyncMock):
        asyncio.run(handler._process_key_request(chat_id))
    return panel.added[-1]


def mail_key(db, panel, address, when, status='demo'):
    handler = AdminOpsMixin.__new__(AdminOpsMixin)
    handler.bot = SimpleNamespace(services={'xui': panel})
    handler.db = db
    handler.config = config()
    with at(when):
        handler._provision_email_user(address, 5, 30, status=status)
    return panel.added[-1]


class TestNewTelegramKey:

    @pytest.mark.parametrize('when, expiry', [
        (utc(2026, 12, 1, 14, 0), utc(2027, 1, 8)),          # was 12-31 14:00
        (utc(2026, 12, 15, 10, 0), utc(2027, 1, 14, 10, 0)),  # 30 days are later
        (utc(2027, 2, 1, 10, 0), utc(2027, 3, 8)),
    ])
    def test_demo_days_and_past_the_next_renewal(self, db, when, expiry):
        client = new_telegram_key(db, FakePanel(), '41', when)
        assert client['expiryTime'] == ms(expiry)

    def test_no_demo_days_is_still_no_expiry(self, db):
        client = new_telegram_key(db, FakePanel(), '42', utc(2026, 12, 1, 14, 0),
                                  DEMO_DAYS=0)
        assert client['expiryTime'] == 0

    def test_it_is_still_on_when_the_renewal_comes(self, db):
        """The whole way: a key granted on 1 December after the renewal,
        the panel's traffic job on New Year's Eve, then the renewal."""
        client = new_telegram_key(db, FakePanel(), '43', utc(2026, 12, 1, 14, 0))
        panel = RacePanel(clock=utc(2026, 12, 31, 23, 59, 59))
        panel.has(client['email'], expiry=client['expiryTime'])
        panel.tick()
        assert panel.state(client['email'])['enable'] is True

        panel.clock = utc(2027, 1, 1, 0, 3, 39)
        run_job(db, panel, now=panel.clock)

        state = panel.state(client['email'])
        assert state['enable'] is True and state['expiry'] == ms(utc(2027, 2, 8))


class TestMailRequestKey:
    """The approve button on a mail request (`mailreq`) grants a demo key
    through ``_provision_email_user(..., 30, status='demo')``."""

    def test_a_new_one_reaches_the_next_renewal(self, db):
        client = mail_key(db, FakePanel(), 'a@example.com', utc(2026, 12, 1, 14, 0))
        assert client['expiryTime'] == ms(utc(2027, 1, 8))

    def test_a_reissue_too(self, db):
        panel = FakePanel()
        mail_key(db, panel, 'b@example.com', utc(2026, 12, 1, 14, 0))
        again = mail_key(db, panel, 'b@example.com', utc(2026, 12, 1, 15, 0))
        assert again['expiryTime'] == ms(utc(2027, 1, 8))

    def test_a_paid_grant_keeps_its_days(self, db):
        """/addmail: the admin's days, counted from now; the demo rule
        does not touch it even on the 1st."""
        before = datetime.now(UTC)
        client = mail_key(db, FakePanel(), 'c@example.com',
                          utc(2026, 12, 1, 14, 0), status='paid')
        after = datetime.now(UTC)
        assert ms(before) + 30 * DAY_MS <= client['expiryTime'] <= ms(after) + 30 * DAY_MS


class TestLostKeyPutBack:

    def user(self, status='demo', **extra):
        return User(chat_id='51', username='u51', status=status, quota_gb=5.0,
                    uuid='0f9e8d7c-6b5a-4f3e-8d2c-000000000051',
                    email='user_51@x', **extra)

    @pytest.mark.parametrize('now, expiry', [
        (datetime(2026, 12, 1, 14, 0), utc(2027, 1, 8)),
        (datetime(2027, 2, 20, 10, 0), utc(2027, 3, 22, 10, 0)),
    ])
    def test_a_demo_key_gets_the_date_of_a_new_one(self, now, expiry):
        values = tier_client_values(self.user(), config(), now=now)
        assert values['expiryTime'] == ms(expiry)

    def test_now_by_default(self):
        with at(utc(2026, 12, 1, 14, 0)):
            values = tier_client_values(self.user(), config())
        assert values['expiryTime'] == ms(utc(2027, 1, 8))

    def test_a_payer_keeps_the_paid_until_date(self):
        until = '2027-03-01T23:59:00'
        values = tier_client_values(
            self.user(status='paid', subscription_expiry=until), config(),
            now=datetime(2026, 12, 1, 14, 0))
        assert values['expiryTime'] == int(datetime.fromisoformat(until).timestamp() * 1000)
