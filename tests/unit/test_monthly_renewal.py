"""The monthly renewal's calendar (bot/services/monthly_renewal.py, §74):
the next renewal, a demo key's expiry and the catch-up of a missed run.

Every test runs on a fixed clock. The renewal of 2026-12-01 gave demo
keys "now + 30 days": 2026-12-31 around 00:03 UTC, a day before the
next renewal.
"""

import time
from datetime import datetime, timedelta, timezone

import pytest

from bot.services import monthly_renewal as mr

UTC = timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC)


class TestNextRenewal:

    @pytest.mark.parametrize('when, renewal', [
        (utc(2026, 11, 1, 0, 3, 39), utc(2026, 12, 1)),     # 30-day month
        (utc(2026, 12, 1, 0, 3, 39), utc(2027, 1, 1)),      # 31 days, new year
        (utc(2026, 12, 31, 23, 59, 59), utc(2027, 1, 1)),
        (utc(2027, 1, 31, 12, 0), utc(2027, 2, 1)),
        (utc(2027, 2, 1, 0, 3, 39), utc(2027, 3, 1)),       # 28 days
        (utc(2028, 2, 29, 12, 0), utc(2028, 3, 1)),         # leap year
    ])
    def test_the_1st_of_the_next_month_at_midnight_utc(self, when, renewal):
        assert mr.next_renewal(when) == renewal

    def test_a_naive_time_is_utc(self):
        assert mr.next_renewal(datetime(2026, 12, 1, 0, 3)) == utc(2027, 1, 1)

    def test_another_zone_is_read_in_utc(self):
        # 03:00 on 1 January in Almaty is still 31 December in UTC.
        almaty = timezone(timedelta(hours=5))
        when = datetime(2027, 1, 1, 3, 0, tzinfo=almaty)
        assert mr.month_key(when) == '2026-12'
        assert mr.next_renewal(when) == utc(2027, 1, 1)


class TestDemoKeyExpiry:

    @pytest.mark.parametrize('run, expiry, ms', [
        (utc(2026, 11, 1, 0, 3, 39), utc(2026, 12, 8), 1796688000000),  # 30 days
        (utc(2026, 12, 1, 0, 3, 39), utc(2027, 1, 8), 1799366400000),   # 31 days
        (utc(2027, 2, 1, 0, 3, 39), utc(2027, 3, 8), 1804464000000),    # February
        (utc(2028, 2, 1, 0, 3, 39), utc(2028, 3, 8), 1836086400000),    # leap year
    ])
    def test_a_week_past_the_next_renewal(self, run, expiry, ms):
        assert mr.demo_key_expiry(run) == expiry
        assert mr.demo_key_expiry_ms(run) == ms

    def test_thirty_days_ran_out_before_the_next_renewal(self):
        """The bug, in numbers: the renewal of 2026-12-01 wrote the 31st."""
        run = utc(2026, 12, 1, 0, 3, 39)
        assert run + timedelta(days=30) < mr.next_renewal(run)
        assert mr.demo_key_expiry(run) > mr.next_renewal(run)

    def test_every_run_outlives_the_next_renewal_by_the_margin(self):
        margin = timedelta(days=mr.DEMO_EXPIRY_MARGIN_DAYS)
        when = utc(2026, 1, 1, 0, 3, 39)
        while when.year < 2029:
            assert mr.demo_key_expiry(when) - mr.next_renewal(when) == margin
            when += timedelta(hours=13)     # every hour of the day, in turn

    def test_a_run_late_in_the_month_gives_the_same_date(self):
        """A catch-up or an admin's run on the 20th: the key still runs
        to the 8th of next month, not 30 days from the run."""
        assert (mr.demo_key_expiry(utc(2026, 12, 20, 15, 0))
                == mr.demo_key_expiry(utc(2026, 12, 1, 0, 3)))

    def test_the_machines_zone_does_not_move_it(self, monkeypatch):
        """``datetime.utcnow().timestamp()`` reads the naive time in the
        machine's zone: 5 h early in Almaty. The panel compares UTC ms."""
        monkeypatch.setenv('TZ', 'Asia/Almaty')
        time.tzset()
        try:
            assert mr.demo_key_expiry_ms(datetime(2026, 12, 1, 0, 3)) == 1799366400000
        finally:
            monkeypatch.undo()
            time.tzset()


class TestDemoGrantExpiry:
    """A demo key granted mid-month (a new key, a mail request, a lost key
    put back): DEMO_DAYS, and never before the renewal's own date."""

    @pytest.mark.parametrize('granted, expiry', [
        # The bug: + 30 days ran out on 31 December at 14:00.
        (utc(2026, 12, 1, 14, 0), utc(2027, 1, 8)),
        (utc(2026, 12, 15, 10, 0), utc(2027, 1, 14, 10, 0)),   # + 30 is later
        (utc(2026, 11, 1, 10, 0), utc(2026, 12, 8)),            # 30-day month
        (utc(2027, 2, 1, 10, 0), utc(2027, 3, 8)),              # February
        (utc(2027, 2, 20, 10, 0), utc(2027, 3, 22, 10, 0)),
    ])
    def test_the_later_of_the_days_and_the_renewals_date(self, granted, expiry):
        assert mr.demo_grant_expiry_ms(30, granted) == int(expiry.timestamp() * 1000)

    @pytest.mark.parametrize('days', [0, -1])
    def test_no_days_is_no_expiry(self, days):
        assert mr.demo_grant_expiry_ms(days, utc(2026, 12, 1, 14, 0)) == 0

    def test_every_grant_reaches_the_next_renewal(self):
        when = utc(2026, 1, 1, 0, 3, 39)
        while when.year < 2029:
            for days in (7, 30):
                ms = mr.demo_grant_expiry_ms(days, when)
                assert ms > mr.next_renewal(when).timestamp() * 1000
                assert ms >= (when + timedelta(days=days)).timestamp() * 1000
            when += timedelta(hours=13)

    def test_now_by_default(self, monkeypatch):
        monkeypatch.setattr(mr, 'utc_now', lambda: utc(2026, 12, 1, 14, 0))
        assert mr.demo_grant_expiry_ms(30) == int(utc(2027, 1, 8).timestamp() * 1000)

    @pytest.mark.parametrize('value, days', [(None, 30), ('x', 30), (0, 0), ('14', 14)])
    def test_demo_days_of_the_config(self, value, days):
        from types import SimpleNamespace
        cfg = SimpleNamespace() if value is None else SimpleNamespace(DEMO_DAYS=value)
        assert mr.demo_days(cfg) == days


class TestCatchUpDue:
    JAN_1 = utc(2027, 1, 1, 8, 0)

    @pytest.mark.parametrize('done, tried, due', [
        ('2026-12', '2026-12', True),    # down at 00:00 on 1 January
        ('2026-12', None, True),
        (None, '2026-12', True),         # no renewal recorded since the start
        ('2027-01', '2026-12', False),   # January went through
        ('2026-12', '2027-01', False),   # January's catch-up was tried
        ('2027-02', None, False),        # the record is ahead of the clock
        (None, None, False),             # no record yet: this code is new here
    ])
    def test_this_month_once(self, done, tried, due):
        assert mr.catch_up_due(self.JAN_1, done, tried) is due

    def test_the_last_second_of_the_month_is_still_that_month(self):
        assert mr.catch_up_due(utc(2026, 12, 31, 23, 59, 59), '2026-12', '2026-11') is False
        assert mr.catch_up_due(utc(2027, 1, 1, 0, 0, 0), '2026-12', '2026-11') is True
