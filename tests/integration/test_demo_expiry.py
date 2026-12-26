"""A demo key's expiry by the calendar, the catch-up of a missed monthly
renewal, and the move of the demo keys the renewal of 2026-12-01 left
expiring on 2026-12-31 (§74).

Real sqlite bot.db, the real XUIService and NotificationService, and the
fake panel of test_monthly_renew_race on a fixed clock: its traffic job
turns a client off at its quota or at its expiry by that clock, after
every call the bot makes.
"""

import importlib.util
import io
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest

from bot.core.database import Database
from bot.services import monthly_renewal as mr
from bot.services.notifications import NotificationService

from .test_monthly_renew_race import (
    FLOW, GB, RacePanel, _config, _xui, admin_texts, run_job, seed,
    user_texts,
)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
_spec = importlib.util.spec_from_file_location(
    'demo_expiry', os.path.join(ROOT, 'scripts', 'demo_expiry.py'))
de = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(de)

UTC = timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC)


def ms(when):
    return int(when.timestamp() * 1000)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


class TestTheRenewalsExpiry:
    """The renewal gives every demo key 00:00 UTC on the 8th of next month."""

    @pytest.mark.parametrize('run, renewal, expiry', [
        (utc(2026, 11, 1, 0, 3, 39), utc(2026, 12, 1), utc(2026, 12, 8)),
        (utc(2026, 12, 1, 0, 3, 39), utc(2027, 1, 1), utc(2027, 1, 8)),
        (utc(2027, 2, 1, 0, 3, 39), utc(2027, 3, 1), utc(2027, 3, 8)),
        (utc(2028, 2, 1, 0, 3, 39), utc(2028, 3, 1), utc(2028, 3, 8)),
    ], ids=['30-day month', '31-day month', 'February', 'leap February'])
    def test_the_key_stays_on_until_the_next_renewal(self, db, run, renewal,
                                                      expiry):
        seed(db, 1)
        panel = RacePanel(clock=run)
        panel.has('user_1@x', used=1 * GB, expiry=ms(run + timedelta(days=7)))

        run_job(db, panel, now=run)

        assert panel.state('user_1@x')['expiry'] == ms(expiry)
        # The last second before the next renewal: still on. With
        # "+ 30 days" the key of a 31-day month was off from the 31st.
        panel.clock = renewal - timedelta(seconds=1)
        panel.tick()
        assert panel.state('user_1@x')['enable'] is True
        # The next renewal, on time: on, and a month further.
        panel.clock = renewal + timedelta(minutes=3)
        run_job(db, panel, now=panel.clock)
        state = panel.state('user_1@x')
        assert state['enable'] is True and state['flow'] == FLOW
        assert state['expiry'] == ms(mr.demo_key_expiry(renewal))

    def test_without_a_renewal_the_key_goes_off_on_the_8th(self, db):
        """The margin is a week: a missed renewal not put right by then
        turns the demo keys off."""
        run = utc(2026, 12, 1, 0, 3, 39)
        seed(db, 1)
        panel = RacePanel(clock=run)
        panel.has('user_1@x')
        run_job(db, panel, now=run)

        panel.clock = utc(2027, 1, 7, 23, 59, 59)
        panel.tick()
        assert panel.state('user_1@x')['enable'] is True
        panel.clock = utc(2027, 1, 8)
        panel.tick()
        assert panel.state('user_1@x')['enable'] is False

    def test_a_run_late_in_the_month_writes_the_same_date(self, db):
        seed(db, 1)
        run = utc(2026, 12, 20, 15, 0)
        panel = RacePanel(clock=run)
        panel.has('user_1@x')

        run_job(db, panel, now=run)

        assert panel.state('user_1@x')['expiry'] == ms(utc(2027, 1, 8))


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, func, trigger=None, **kw):
        self.jobs.append(dict(kw, func=func, trigger=trigger))


def service(db):
    svc = NotificationService(Mock(), db, _config(db.db_path))
    svc.scheduler = FakeScheduler()
    return svc


def catch_up(svc, panel, now):
    with patch('bot.services.xui_service.XUIService',
               return_value=_xui(panel, svc.config)), patch('time.sleep'):
        return svc._catch_up_monthly_renewal_sync(now)


class TestMissedRenewal:
    """The scheduler keeps its jobs in memory: a bot that was down at
    00:00 UTC on the 1st skipped the month. At start it runs it once."""

    def test_a_bot_down_at_midnight_renews_the_month_at_start(self, db):
        for chat_id in (1, 2):
            seed(db, chat_id)
        db.set_setting('quota_reset_month', '2026-12')
        db.set_setting(mr.CATCH_UP_KEY, '2026-12')
        start = utc(2027, 1, 1, 8, 0)
        panel = RacePanel(clock=start)
        # December's renewal: on until the 8th, December's counters.
        panel.has('user_1@x', used=6 * GB, expiry=ms(utc(2027, 1, 8)))
        panel.has('user_2@x', used=2 * GB, expiry=ms(utc(2027, 1, 8)))
        panel.tick()                       # user 1 spent December: off
        svc = service(db)

        assert svc._plan_monthly_catch_up(start) is True
        [job] = svc.scheduler.jobs
        assert job['func'] == svc._catch_up_monthly_renewal_sync
        assert job['trigger'] == 'date'
        assert job['id'] == 'demo_quota_reset_catch_up'
        assert job['run_date'] == start + timedelta(
            seconds=NotificationService.CATCH_UP_DELAY_S)

        panel.clock = job['run_date']
        assert catch_up(svc, panel, job['run_date']) is True

        for chat_id in '12':
            state = panel.state(f'user_{chat_id}@x')
            assert state['enable'] is True and state['used'] == 0
            assert state['expiry'] == ms(utc(2027, 2, 8))
            assert state['flow'] == FLOW
            assert 'обновлён' in user_texts(svc)[chat_id]
        assert db.get_setting('quota_reset_month') == '2027-01'
        assert db.get_setting(mr.CATCH_UP_KEY) == '2027-01'
        started, xray, went = admin_texts(svc)
        assert '2027-01' in started and '2026-12' in started
        assert '§87' in xray        # test_renewal_exit_users.py
        assert went.startswith('✅')

    def test_a_bot_down_for_a_week_turns_the_keys_back_on(self, db):
        seed(db, 1)
        db.set_setting('quota_reset_month', '2026-12')
        start = utc(2027, 1, 9, 12, 0)
        panel = RacePanel(clock=start)
        panel.has('user_1@x', used=1 * GB, expiry=ms(utc(2027, 1, 8)))
        panel.tick()
        assert panel.state('user_1@x')['enable'] is False   # out on the 8th
        svc = service(db)

        assert svc._plan_monthly_catch_up(start) is True
        assert catch_up(svc, panel, start + timedelta(minutes=2)) is True

        state = panel.state('user_1@x')
        assert state['enable'] is True and state['flow'] == FLOW
        assert state['expiry'] == ms(utc(2027, 2, 8))

    def test_one_catch_up_a_month(self, db):
        """Every run zeroes the paid users' counters again: a catch-up
        that renewed nobody is not repeated by the next start."""
        seed(db, 1)
        seed(db, 2, status='paid')
        db.set_setting('quota_reset_month', '2026-12')
        start = utc(2027, 1, 1, 8, 0)
        panel = RacePanel(clock=start)        # the demo client is not there
        panel.has('user_2@x', used=50 * GB, total=100 * GB)
        svc = service(db)

        assert svc._plan_monthly_catch_up(start) is True
        assert catch_up(svc, panel, start) is False

        assert db.get_setting('quota_reset_month') == '2026-12'
        assert db.get_setting(mr.CATCH_UP_KEY) == '2027-01'
        assert admin_texts(svc)[-1].startswith('⚠️')
        assert '§74' in admin_texts(svc)[-1]
        calls = list(panel.calls)

        later = start + timedelta(hours=3)
        restarted = service(db)
        assert restarted._plan_monthly_catch_up(later) is False
        assert restarted.scheduler.jobs == []
        assert catch_up(restarted, panel, later) is False
        assert panel.calls == calls

    def test_a_month_that_went_through_is_left_alone(self, db):
        db.set_setting('quota_reset_month', '2027-01')
        svc = service(db)
        assert svc._plan_monthly_catch_up(utc(2027, 1, 1, 8, 0)) is False
        assert svc.scheduler.jobs == []

    def test_the_first_start_records_its_month(self, db):
        """No record yet: the code is new here, and this month's renewal
        ran before it. The next month is caught up if missed."""
        svc = service(db)
        assert svc._plan_monthly_catch_up(utc(2026, 12, 2, 10, 0)) is False
        assert svc.scheduler.jobs == []
        assert db.get_setting(mr.CATCH_UP_KEY) == '2026-12'

        assert svc._plan_monthly_catch_up(utc(2027, 1, 1, 8, 0)) is True

    def test_the_catch_up_waits_for_a_run_under_way(self, db):
        """The bot started just before midnight: the cron run of the 1st
        holds the lock. The catch-up waits, sees the month went through
        and does nothing."""
        seed(db, 1)
        db.set_setting('quota_reset_month', '2026-12')
        now = utc(2027, 1, 1, 0, 1)
        panel = RacePanel(clock=now)
        panel.has('user_1@x')
        svc = service(db)
        result = []

        with svc._renewal_lock:
            waiting = threading.Thread(
                target=lambda: result.append(catch_up(svc, panel, now)))
            waiting.start()
            waiting.join(0.3)
            assert waiting.is_alive()
            db.set_setting('quota_reset_month', '2027-01')   # the run went through
        waiting.join(10)

        assert result == [False]
        assert panel.calls == []
        assert db.get_setting(mr.CATCH_UP_KEY) is None

    def test_the_cron_run_waits_for_a_catch_up_under_way(self, db):
        svc = service(db)
        ran = []
        svc._renew_month_sync = lambda now=None: ran.append(now)

        with svc._renewal_lock:
            waiting = threading.Thread(target=svc._monthly_renewal_job_sync)
            waiting.start()
            waiting.join(0.3)
            assert waiting.is_alive() and ran == []
        waiting.join(10)

        assert ran == [None]


class TestSchedulerWiring:
    """start_scheduler with the real APScheduler (CI installs it)."""

    def test_the_cron_is_utc_with_a_grace_and_a_missed_month_is_planned(self, db):
        pytest.importorskip('apscheduler')
        db.set_setting('quota_reset_month', '2020-01')       # long gone
        svc = NotificationService(Mock(), db, _config(db.db_path))
        svc.start_scheduler()
        try:
            job = svc.scheduler.get_job('demo_quota_reset')
            assert job.func == svc._monthly_renewal_job_sync
            assert job.misfire_grace_time == NotificationService.RENEWAL_MISFIRE_GRACE_S
            assert str(job.trigger.timezone) == 'UTC'
            fires = job.next_run_time.astimezone(UTC)
            assert (fires.day, fires.hour, fires.minute) == (1, 0, 0)
            catch = svc.scheduler.get_job('demo_quota_reset_catch_up')
            assert catch.func == svc._catch_up_monthly_renewal_sync
        finally:
            svc.scheduler.shutdown(wait=False)


NOW = utc(2026, 12, 2, 12, 0)             # the day after a deploy
DEC_31 = utc(2026, 12, 31, 0, 3, 39)      # what the renewal of 2026-12-01 wrote
JAN_8 = utc(2027, 1, 8)


def audit(db):
    with db._connect() as conn:
        return [tuple(row) for row in conn.execute(
            "SELECT target_id, details FROM admin_actions WHERE action = ? "
            "ORDER BY id", (de.ACTION,))]


class TestMovingDecembersKeys:
    """scripts/demo_expiry.py: the one-off move after the deploy."""

    @pytest.fixture
    def panel(self, db):
        for chat_id in (1, 2, 3, 4, 5, 6, 8):
            seed(db, chat_id)                                  # demo
        seed(db, 7, status='paid')
        seed(db, 9, status='support_topic')
        p = RacePanel(clock=NOW)
        p.has('user_1@x', used=1 * GB, expiry=ms(DEC_31))
        p.has('user_2@x', used=6 * GB, enable=False, expiry=ms(DEC_31))  # spent
        p.has('user_3@x', used=5 * GB, expiry=ms(DEC_31))      # at its quota
        p.has('user_4@x', used=1 * GB, expiry=0)               # no expiry
        p.has('user_5@x', used=1 * GB, expiry=ms(utc(2027, 1, 10)))
        # user 6: not on the panel
        p.has('user_7@x', used=1 * GB, total=100 * GB, expiry=ms(DEC_31))
        # Granted on 1 December after the renewal: DEMO_DAYS, 30.
        p.has('user_8@x', expiry=ms(utc(2026, 12, 31, 14, 0)))
        p.has('user_9@x', used=1 * GB, expiry=ms(DEC_31))
        return p

    def run(self, db, panel, *argv, now=NOW):
        out = io.StringIO()
        xui = _xui(panel, _config(db.db_path))
        code = de.main(list(argv), db=db, xui=xui, now=now, out=out)
        return code, out.getvalue()

    def states(self, panel):
        return {email: panel.state(email) for email in panel.rows}

    def test_dry_run_writes_nothing(self, db, panel):
        before = self.states(panel)

        code, out = self.run(db, panel)

        assert code == 0
        assert out.splitlines() == [
            '1: 2026-12-31 00:03 UTC -> 2027-01-08 00:00 UTC',
            '8: 2026-12-31 14:00 UTC -> 2027-01-08 00:00 UTC',
            'dry run: 7 demo keys, 2 to move to 2027-01-08 00:00 UTC; left as '
            'they are: already later 1, at its quota 1, no expiry 1, not on the '
            'panel 1, off 1; --apply to update',
        ]
        assert '@' not in out                   # chat ids, no addresses
        assert self.states(panel) == before
        assert panel.calls == [] and audit(db) == []

    def test_apply_moves_the_expiry_and_nothing_else(self, db, panel):
        before = self.states(panel)

        code, out = self.run(db, panel, '--apply')

        assert code == 0
        assert out.splitlines()[-1].endswith('; moved 2, not confirmed: none')
        for email in ('user_1@x', 'user_8@x'):
            assert panel.state(email) == dict(before[email], expiry=ms(JAN_8))
        for email in ('user_2@x', 'user_4@x', 'user_5@x', 'user_7@x', 'user_9@x'):
            assert panel.state(email) == before[email]
        # The panel's own traffic job turned the key at its quota off.
        assert ('update', 'user_3@x') not in panel.calls
        assert panel.state('user_3@x')['expiry'] == ms(DEC_31)
        assert panel.calls == [('update', 'user_1@x'), ('update', 'user_8@x')]
        assert audit(db) == [
            ('1', '2026-12-31 00:03 UTC->2027-01-08 00:00 UTC'),
            ('8', '2026-12-31 14:00 UTC->2027-01-08 00:00 UTC')]

    def test_without_the_move_new_years_eve_is_off(self, db, panel):
        panel.clock = utc(2026, 12, 31, 12, 0)
        panel.tick()
        assert panel.state('user_1@x')['enable'] is False
        assert panel.state('user_8@x')['enable'] is True     # until 14:00

    def test_with_the_move_the_keys_reach_the_renewal(self, db, panel):
        self.run(db, panel, '--apply')

        panel.clock = utc(2026, 12, 31, 23, 59, 59)
        panel.tick()
        assert panel.state('user_1@x')['enable'] is True
        assert panel.state('user_8@x')['enable'] is True
        panel.clock = utc(2027, 1, 1, 0, 3, 39)
        run_job(db, panel, now=panel.clock)
        assert panel.state('user_1@x')['expiry'] == ms(utc(2027, 2, 8))

    def test_a_second_run_moves_nothing(self, db, panel):
        self.run(db, panel, '--apply')
        calls = list(panel.calls)

        code, out = self.run(db, panel, '--apply')

        assert code == 0 and panel.calls == calls
        assert ', 0 to move to ' in out and 'already later 3' in out

    def test_a_refused_write_is_not_confirmed(self, db, panel):
        update = panel.update_client

        async def refuse_user_1(email, body, inbound_ids, **kw):
            if email == 'user_1@x':
                return False
            return await update(email, body, inbound_ids, **kw)

        panel.update_client = refuse_user_1

        code, out = self.run(db, panel, '--apply')

        assert code == 1
        assert out.splitlines()[-1].endswith('; moved 1, not confirmed: 1')
        assert panel.state('user_1@x')['expiry'] == ms(DEC_31)
        assert audit(db) == [('8', '2026-12-31 14:00 UTC->2027-01-08 00:00 UTC')]

    def test_a_write_the_panel_does_not_show_is_not_confirmed(self, db, panel):
        update = panel.update_client

        async def lose_user_1(email, body, inbound_ids, **kw):
            if email == 'user_1@x':
                return True                      # said yes, kept the old row
            return await update(email, body, inbound_ids, **kw)

        panel.update_client = lose_user_1

        code, out = self.run(db, panel, '--apply')

        assert code == 1
        assert out.splitlines()[-1].endswith('; moved 1, not confirmed: 1')
        assert audit(db) == [('8', '2026-12-31 14:00 UTC->2027-01-08 00:00 UTC')]

    def test_a_key_turned_off_meanwhile_stays_off(self, db, panel):
        """The move writes the expiry and nothing else: a key an admin
        turned off between the read and the write is not turned back on."""
        get_inbound = panel.get_inbound
        turned_off = []

        async def admin_turns_user_1_off(iid):
            if not turned_off:                    # once, at the write's read
                turned_off.append(iid)
                for clients in panel.inbounds.values():
                    if 'user_1@x' in clients:
                        clients['user_1@x']['enable'] = False
                panel.rows['user_1@x']['enable'] = False
            return await get_inbound(iid)

        panel.get_inbound = admin_turns_user_1_off

        self.run(db, panel, '--apply')

        state = panel.state('user_1@x')
        assert state['enable'] is False and state['expiry'] == ms(JAN_8)

    def test_not_while_the_renewal_runs(self, db, panel):
        during = utc(2027, 1, 1, 3, 0)
        code, out = self.run(db, panel, '--apply', now=during)
        assert code == 2 and 'run this later' in out
        assert panel.calls == []
        assert self.run(db, panel, now=during)[0] == 0      # a dry run is fine

    def test_an_unreadable_panel_changes_nothing(self, db, panel):
        async def nothing():
            return []

        panel.get_inbounds = nothing

        code, out = self.run(db, panel, '--apply')

        assert code == 1 and 'cannot be read' in out
        assert panel.calls == []


class TestRunAsAFile:
    """The documented call runs the file with no PYTHONPATH."""

    def test_from_a_bare_interpreter(self, tmp_path):
        env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
        env['DB_PATH'] = str(tmp_path / 'bot.db')
        env['XUI_API_URL'] = ''
        r = subprocess.run(
            [sys.executable, os.path.join('scripts', 'demo_expiry.py')],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
        assert r.returncode == 1, r.stderr
        assert 'the panel cannot be read; nothing changed' in r.stdout
