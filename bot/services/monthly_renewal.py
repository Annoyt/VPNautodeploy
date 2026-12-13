"""The calendar of the monthly renewal (cron 00:00 UTC on the 1st,
``NotificationService._reset_demo_quota_sync``, §74).

- **The next renewal**: 00:00 UTC on the 1st of the next month.
- **A demo key's expiry**: ``DEMO_EXPIRY_MARGIN_DAYS`` after the next
  renewal, whenever in the month the renewal ran. Until 2026-12 it was
  "the run + 30 days" (PR #101: + 35). A renewal on the 1st of a 31-day
  month then ran out on the 31st, a day before the next one: the
  renewal of 2026-12-01 left 86 demo keys expiring on 2026-12-31 around
  00:03 UTC, and the panel turns a key off at its expiry.
- **A missed renewal**: the scheduler keeps its jobs in memory, so a
  bot that was down at 00:00 on the 1st skipped the month. At start the
  bot runs it once (``catch_up_due``).

All in UTC: the cron fires on UTC, and the panel compares expiryTime
(ms since the epoch) with its own clock. A naive datetime is read as
UTC, the way the bot writes its own (``datetime.utcnow()``).
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

# How long a demo key outlives the next renewal. This is the time to
# put a late or missed run right (the catch-up at start, an admin)
# before the panel turns demo keys off.
DEMO_EXPIRY_MARGIN_DAYS = 7

# app_settings: the month ('YYYY-MM') of the last catch-up run, at most
# one a month. The month whose renewal went through is
# NotificationService.QUOTA_RESET_KEY.
CATCH_UP_KEY = 'quota_reset_catch_up'


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(when: datetime) -> datetime:
    """``when`` as an aware UTC datetime; a naive one is taken as UTC."""
    if when.tzinfo is None:
        return when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc)


def month_key(when: datetime) -> str:
    """'YYYY-MM' of ``when`` in UTC: the month a renewal is for."""
    return as_utc(when).strftime('%Y-%m')


def next_renewal(when: datetime) -> datetime:
    """00:00 UTC on the 1st of the month after ``when``'s."""
    when = as_utc(when)
    if when.month == 12:
        return datetime(when.year + 1, 1, 1, tzinfo=timezone.utc)
    return datetime(when.year, when.month + 1, 1, tzinfo=timezone.utc)


def demo_key_expiry(when: datetime) -> datetime:
    """The expiry a renewal run at ``when`` gives a demo key: 00:00 UTC
    on the 8th of the next month. Every run in a month gives the same
    date: the one on the 1st, a catch-up later in the month, an admin's."""
    return next_renewal(when) + timedelta(days=DEMO_EXPIRY_MARGIN_DAYS)


def demo_key_expiry_ms(when: datetime) -> int:
    """``demo_key_expiry`` as the panel's expiryTime: ms since the epoch."""
    return int(demo_key_expiry(when).timestamp() * 1000)


def demo_days(config) -> int:
    """DEMO_DAYS of the config: 30 when unset or unreadable, 0 or less
    for no expiry."""
    try:
        return int(getattr(config, 'DEMO_DAYS', 30))
    except (TypeError, ValueError):
        return 30


def demo_grant_expiry_ms(days: int, now: Optional[datetime] = None) -> int:
    """The panel's expiryTime for a demo key granted at ``now`` (a new
    key, a lost one put back): ``days`` (DEMO_DAYS) from then, and never
    before the date the next renewal writes (``demo_key_expiry``). With
    the days alone, a key granted on the 1st of a 31-day month after the
    renewal ran out on the 31st, hours before the next one. 0, no
    expiry, when ``days`` is 0 or less."""
    if days <= 0:
        return 0
    now = as_utc(now or utc_now())
    until = max(now + timedelta(days=days), demo_key_expiry(now))
    return int(until.timestamp() * 1000)


def catch_up_due(when: datetime, done: Optional[str],
                 tried: Optional[str]) -> bool:
    """Does the month of ``when`` need its renewal run now?

    ``done`` is the month whose renewal went through (it renewed
    someone, or there were no demo users); ``tried`` is the month of
    the last catch-up. Due when neither is this month: at most one
    catch-up a month, because every run zeroes the counters of the paid
    users again.

    Nothing on record at all is not due. The record starts with this
    code, and the renewal of the month it arrives in ran before it; the
    caller records that month as tried, so a renewal missed after it is
    caught up.
    """
    if done is None and tried is None:
        return False
    month = month_key(when)
    # 'YYYY-MM' strings sort like the months they name.
    return (done or '') < month and (tried or '') < month
