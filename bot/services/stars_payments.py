"""Stars payments: one grant per charge.

Telegram can deliver the same ``successful_payment`` twice. The polling loop
confirms a batch of updates only with its next request for updates, so a bot
that stops in between (a deploy, a crash) gets the batch again when it
starts. Every delivery used to extend the subscription by the months bought:
the charge id (``telegram_payment_charge_id``) went only into the audit line.

``stars_payments`` holds one row per charge id. The row is written BEFORE the
grant, with the paid-until date this payment gives at its first delivery
(``billing.extended_paid_until``):

* a charge seen for the first time (``NEW``): the row, the grant, then
  ``granted_at``;
* a charge with ``granted_at`` (``DUPLICATE``): granted already, so nothing
  is done again: no grant, no message to the payer, no line for the admin;
* a charge without ``granted_at`` (``RESUMED``): its first delivery stopped
  between the row and the end of the grant. The grant runs again with the
  row's date. ``grant_paid_access`` writes absolute values, so running it
  twice with one date grants once.

The table goes into the daily backup with the rest of bot.db (it is not in
``BOT_DB_LEFT_OUT``, scripts/service_backup.py): it is the record of what was
paid, and a refund (``refundStarPayment``) needs the charge id.

A ledger that cannot be read or written never costs the payer the payment:
the grant runs as it did before the ledger, without the check
(``UNRECORDED``), and so does a payment without a charge id.
"""

import logging
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

TABLE = 'stars_payments'

CREATE_SQL = (
    'CREATE TABLE IF NOT EXISTS stars_payments ('
    ' charge_id TEXT PRIMARY KEY,'      # successful_payment.telegram_payment_charge_id
    ' chat_id TEXT NOT NULL,'
    ' months INTEGER NOT NULL,'
    ' stars INTEGER NOT NULL,'
    ' paid_until TEXT NOT NULL,'        # naive UTC ISO, the date this payment gives
    ' received_at TEXT NOT NULL,'       # naive UTC ISO, the first delivery
    ' granted_at TEXT'                  # NULL until grant_paid_access returned
    ')'
)

NEW = 'new'
RESUMED = 'resumed'
DUPLICATE = 'duplicate'
UNRECORDED = 'unrecorded'


@dataclass(frozen=True)
class Charge:
    """What to do with one delivery of a payment: ``state`` and the
    paid-until date to grant (the first delivery's for a charge seen
    before)."""
    state: str
    paid_until: datetime


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ensure_table(db) -> None:
    with closing(db._connect()) as conn:
        conn.execute(CREATE_SQL)
        conn.commit()


def _parse(value):
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def begin(db, charge_id, chat_id, months: int, stars: int,
          paid_until: datetime) -> Charge:
    """Record this delivery of a charge before the grant; the answer says
    whether to grant and with which date. ``paid_until`` is the date the
    payment gives if this is its first delivery. Never raises."""
    if not charge_id:
        logger.warning(
            f"stars_payments: a payment of {chat_id} has no charge id, "
            f"granted without the once-per-charge check")
        return Charge(UNRECORDED, paid_until)
    try:
        with closing(db._connect()) as conn:
            conn.execute(CREATE_SQL)
            inserted = conn.execute(
                'INSERT OR IGNORE INTO stars_payments (charge_id, chat_id, months,'
                ' stars, paid_until, received_at) VALUES (?, ?, ?, ?, ?, ?)',
                (str(charge_id), str(chat_id), int(months), int(stars or 0),
                 paid_until.isoformat(), _utcnow().isoformat(timespec='seconds')),
            ).rowcount
            conn.commit()
            if inserted == 1:
                return Charge(NEW, paid_until)
            row = conn.execute(
                'SELECT paid_until, granted_at FROM stars_payments'
                ' WHERE charge_id = ?', (str(charge_id),)).fetchone()
    except Exception as e:
        logger.error(f"stars_payments: the ledger failed for {chat_id}, "
                     f"granted without the once-per-charge check: {e}")
        return Charge(UNRECORDED, paid_until)
    if row is None:
        return Charge(UNRECORDED, paid_until)
    stored = _parse(row[0]) or paid_until
    if row[1]:
        return Charge(DUPLICATE, stored)
    return Charge(RESUMED, stored)


def finish(db, charge_id) -> bool:
    """Mark the charge granted. Never raises."""
    if not charge_id:
        return False
    try:
        with closing(db._connect()) as conn:
            done = conn.execute(
                'UPDATE stars_payments SET granted_at = ?'
                ' WHERE charge_id = ? AND granted_at IS NULL',
                (_utcnow().isoformat(timespec='seconds'), str(charge_id)),
            ).rowcount
            conn.commit()
            return done == 1
    except Exception as e:
        logger.error(f"stars_payments: could not mark a charge granted: {e}")
        return False
