"""Stars payments: one grant per charge (bot/services/stars_payments.py).

Telegram delivers a ``successful_payment`` again when the bot stopped before
it asked for the next batch of updates (a deploy, a crash): the polling loop
confirms a batch only with its next getUpdates. Every delivery used to
extend the subscription again: the charge id only went into the audit line.

Real sqlite (the repo's schema through Database), the real PaymentHandler,
PollingService, billing.grant_paid_access and StateMachine. Telegram is a
Mock (or a fake getUpdates), and there is no panel (``bot.services`` has no
'xui'). The clock of the paid-until rule is fixed (``billing._utcnow``).
"""

import importlib.util
import os
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest

from bot.core.database import Database
from bot.core.polling import PollingService
from bot.handlers.payments import PaymentHandler
from bot.models.user import User
from bot.services import billing, stars_payments

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

NOW = datetime(2026, 12, 1, 12, 0, 0)
CHAT = '424242'
ADMIN = '1652899'
UUID = '6c3f2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6'


@pytest.fixture
def clock(monkeypatch):
    """The paid-until rule's clock; ``clock.now`` may be moved."""
    class Clock:
        now = NOW
    monkeypatch.setattr(billing, '_utcnow', lambda: Clock.now)
    return Clock


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def _handler(db):
    config = Mock()
    config.SUPER_ADMIN_ID = ADMIN
    config.FORUM_ENABLED = False
    config.PAID_TRAFFIC_GB = 100
    config.PAID_LIMIT_IP = 5
    bot = Mock()
    bot.services = {}                       # no panel
    bot.send_message = Mock(return_value={'message_id': 1})
    return PaymentHandler(bot, db, config)


def _seed(db, status='demo', paid_until=None):
    db.save_user(User(
        chat_id=CHAT, username='payer', status=status, uuid=UUID,
        email='user_payer_1@nekovo.ru', quota_gb=10.0, lang='ru',
        subscription_expiry=paid_until.isoformat() if paid_until else None))


def _payment(charge='charge-1', months=1, stars=100):
    return {
        'message_id': 9,
        'chat': {'id': int(CHAT), 'type': 'private'},
        'from': {'id': int(CHAT)},
        'successful_payment': {
            'currency': 'XTR',
            'total_amount': stars,
            'invoice_payload': f'sub:{CHAT}:{months}',
            'telegram_payment_charge_id': charge,
            'provider_payment_charge_id': '',
        },
    }


def _paid_until(db):
    return datetime.fromisoformat(db.get_user(CHAT).subscription_expiry)


def _sent(handler, chat_id, text):
    return [c for c in handler.bot.send_message.call_args_list
            if c.kwargs.get('chat_id') == chat_id and text in c.kwargs.get('text', '')]


def _audit_lines(db):
    with db._connect() as conn:
        return conn.execute(
            "SELECT details FROM admin_actions WHERE action = 'payment_stars'").fetchall()


def _ledger(db):
    stars_payments.ensure_table(db)
    with db._connect() as conn:
        return [tuple(r) for r in conn.execute(
            'SELECT charge_id, chat_id, months, stars, paid_until, granted_at'
            ' FROM stars_payments ORDER BY received_at, charge_id')]


class FakeTelegram:
    """getUpdates as Telegram serves it: an update stays until a request
    with a higher offset confirms it."""

    def __init__(self, updates):
        self.pending = list(updates)
        self.delivered = 0
        self.service = None

    def get_updates(self, offset=None, limit=100, timeout=30, allowed_updates=None):
        if offset is not None:
            self.pending = [u for u in self.pending if u['update_id'] >= offset]
        batch = self.pending[:limit]
        if not batch:                 # nothing to deliver: end this process
            self.service.running = False
            return [], None
        self.delivered += len(batch)
        return batch, max(u['update_id'] for u in batch) + 1


def _one_bot_process(telegram, handler):
    """A bot process: it polls, handles the batch, and stops before it asks
    for the next one (a deploy restarts the container), so Telegram never
    hears the batch was handled."""
    service = PollingService(telegram, None)
    telegram.service = service

    def processor(update):
        handler.handle(update)
        service.running = False

    service.processor = processor
    service.start()


class TestOneGrantPerCharge:

    def test_a_payment_redelivered_after_a_restart_is_granted_once(self, db, clock):
        _seed(db, status='paid', paid_until=NOW + timedelta(days=10))
        handler = _handler(db)
        telegram = FakeTelegram([{'update_id': 7001, 'message': _payment('charge-1')}])

        _one_bot_process(telegram, handler)
        _one_bot_process(telegram, handler)     # the next start: the same update

        assert telegram.delivered == 2
        assert _paid_until(db) == NOW + timedelta(days=40)
        assert len(_sent(handler, CHAT, 'Подписка активирована')) == 1
        assert len(_sent(handler, ADMIN, 'продлил подписку')) == 1
        assert len(_audit_lines(db)) == 1

    def test_the_second_delivery_does_nothing(self, db, clock):
        _seed(db)
        handler = _handler(db)
        handler._on_successful_payment(_payment('charge-1', months=3, stars=270))
        first = db.get_user(CHAT)
        handler.bot.send_message.reset_mock()

        clock.now = NOW + timedelta(hours=1)
        handler._on_successful_payment(_payment('charge-1', months=3, stars=270))

        again = db.get_user(CHAT)
        assert again.subscription_expiry == first.subscription_expiry
        assert (again.status, again.quota_gb) == ('paid', 100.0)
        handler.bot.send_message.assert_not_called()
        [row] = _ledger(db)
        assert row[:5] == ('charge-1', CHAT, 3, 270, (NOW + timedelta(days=90)).isoformat())
        assert row[5]                            # granted_at

    def test_two_charges_are_two_payments(self, db, clock):
        _seed(db)
        handler = _handler(db)
        handler._on_successful_payment(_payment('charge-1', months=1))
        handler._on_successful_payment(_payment('charge-2', months=3, stars=270))
        assert _paid_until(db) == NOW + timedelta(days=30 + 90)
        assert len(_sent(handler, CHAT, 'Подписка активирована')) == 2
        assert [row[0] for row in _ledger(db)] == ['charge-1', 'charge-2']


class TestAGrantCutShort:
    """The ledger row is written before the grant; ``granted_at`` after it."""

    def test_stopped_before_the_grant_finishes_with_the_first_date(
            self, db, clock, monkeypatch):
        _seed(db)                                 # demo, no date: 30 days from now
        handler = _handler(db)
        real = billing.grant_paid_access
        calls = []

        def stops_the_first_time(*args, **kwargs):
            calls.append(args)
            if len(calls) == 1:
                raise RuntimeError('the bot stopped here')
            return real(*args, **kwargs)

        monkeypatch.setattr(billing, 'grant_paid_access', stops_the_first_time)
        with pytest.raises(RuntimeError):
            handler._on_successful_payment(_payment('charge-1'))
        assert db.get_user(CHAT).status == 'demo'
        handler.bot.send_message.assert_not_called()

        clock.now = NOW + timedelta(hours=2)     # delivered again after the restart
        handler._on_successful_payment(_payment('charge-1'))

        assert _paid_until(db) == NOW + timedelta(days=30)   # the first delivery's date
        assert db.get_user(CHAT).status == 'paid'
        assert len(_sent(handler, CHAT, 'Подписка активирована')) == 1
        assert _ledger(db)[0][5]

    def test_stopped_after_the_grant_is_not_granted_again(self, db, clock, monkeypatch):
        _seed(db, status='paid', paid_until=NOW + timedelta(days=10))
        handler = _handler(db)
        real_finish = stars_payments.finish

        def stops_once(db_, charge_id):
            monkeypatch.setattr(stars_payments, 'finish', real_finish)
            raise RuntimeError('the bot stopped here')

        monkeypatch.setattr(stars_payments, 'finish', stops_once)
        with pytest.raises(RuntimeError):
            handler._on_successful_payment(_payment('charge-1'))
        assert _paid_until(db) == NOW + timedelta(days=40)

        handler._on_successful_payment(_payment('charge-1'))
        assert _paid_until(db) == NOW + timedelta(days=40)
        assert _ledger(db)[0][5]

    def test_a_later_date_is_never_lowered(self, db, clock, monkeypatch):
        # The first delivery stopped before its grant; something else moved
        # the date on before the redelivery. The resumed grant keeps it.
        _seed(db)
        handler = _handler(db)
        real = billing.grant_paid_access

        def stops_once(*args, **kwargs):
            monkeypatch.setattr(billing, 'grant_paid_access', real)
            raise RuntimeError('the bot stopped here')

        monkeypatch.setattr(billing, 'grant_paid_access', stops_once)
        with pytest.raises(RuntimeError):
            handler._on_successful_payment(_payment('charge-1'))
        user = db.get_user(CHAT)
        user.subscription_expiry = (NOW + timedelta(days=200)).isoformat()
        db.save_user(user)

        handler._on_successful_payment(_payment('charge-1'))
        assert _paid_until(db) == NOW + timedelta(days=200)


class TestThePaymentIsNeverLost:

    def test_a_payment_without_a_charge_id_is_granted(self, db, clock):
        _seed(db)
        handler = _handler(db)
        handler._on_successful_payment(_payment(charge=''))
        assert _paid_until(db) == NOW + timedelta(days=30)
        assert db.get_user(CHAT).status == 'paid'
        assert _ledger(db) == []

    def test_a_ledger_that_fails_never_costs_the_payment(self, db, clock):
        with db._connect() as conn:
            conn.execute('CREATE TABLE stars_payments (something_else TEXT)')
        _seed(db)
        handler = _handler(db)
        handler._on_successful_payment(_payment('charge-1'))
        assert _paid_until(db) == NOW + timedelta(days=30)
        assert len(_sent(handler, CHAT, 'Подписка активирована')) == 1

    def test_an_unknown_payer_writes_nothing(self, db, clock):
        handler = _handler(db)
        handler._on_successful_payment(_payment('charge-1'))
        assert db.get_user(CHAT) is None
        with db._connect() as conn:
            assert conn.execute("SELECT name FROM sqlite_master WHERE name = 'stars_payments'"
                                ).fetchone() is None


# ------------------------------------------------------------- backups ----

REPO = Path(__file__).resolve().parents[2]


def _service_backup():
    spec = importlib.util.spec_from_file_location(
        'service_backup', REPO / 'scripts' / 'service_backup.py')
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestBackups:
    """The ledger is the record of what was paid, and a refund needs the
    charge id: it goes into the daily backup with the rest of bot.db."""

    def test_the_ledger_is_kept_in_backups(self, db, clock, tmp_path):
        sb = _service_backup()
        assert stars_payments.TABLE not in sb.BOT_DB_LEFT_OUT

        _seed(db)
        _handler(db)._on_successful_payment(_payment('charge-1'))
        tmp = tmp_path / 'tmp'
        tmp.mkdir()
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        run = subprocess.run(
            [sys.executable, '-I', '-c', sb.SNAPSHOT_CODE, db.db_path],
            capture_output=True, env={**env, 'TMPDIR': str(tmp)}, timeout=60)
        assert run.returncode == 0, run.stderr.decode()
        copy = tmp_path / 'copy.db'
        copy.write_bytes(run.stdout[len(sb.DB_MAGIC):])
        conn = sqlite3.connect(copy)
        try:
            assert conn.execute('SELECT charge_id, chat_id FROM stars_payments'
                                ).fetchall() == [('charge-1', CHAT)]
        finally:
            conn.close()
