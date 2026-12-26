"""After the monthly renewal everybody is let into stls again (§87).

3x-ui 3.4.0 on exit drops a client from the running Shadowsocks inbound on
every edit, and the renewal edits them all. The user sync on exit brings them
back; the healthcheck on entry says in its report whether it is alive. Where it
is not, the bot restarts xray through the panel once the renewal is over.

``DropPanel`` is the monthly renewal's ``RacePanel`` with a running xray beside
its records. What the real panel does: tests/integration/test_user_sync_stand.py.
"""

import json
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest

from bot.core.database import Database
from bot.services.exit_users import REPORT_MAX_AGE, user_sync_alive
from bot.services.notifications import NotificationService
from tests.integration.test_monthly_renew_race import (
    SS, RacePanel, _config, _xui, admin_texts, seed)

NOW = datetime(2027, 1, 1, 0, 10)


class DropPanel(RacePanel):
    """``running``: whom xray's Shadowsocks inbound lets in. An edit drops the
    client; a restart reads everybody who is on from the records."""

    def __init__(self, emails=(), answers=()):
        super().__init__()
        for email in emails:
            self.has(email)
        self.running = set(emails)
        self.answers = list(answers)        # what the next restarts say; then True

    async def update_client(self, email, body, inbound_ids, **kw):
        done = await super().update_client(email, body, inbound_ids, **kw)
        self.running.discard(email)
        return done

    async def restart_xray(self):
        self.calls.append(('restart', None))
        answer = self.answers.pop(0) if self.answers else True
        if isinstance(answer, Exception):
            raise answer
        if answer:
            self.running = {e for e, c in self.inbounds[SS].items() if c['enable']}
        return answer

    @property
    def restarts(self):
        return self.calls.count(('restart', None))


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def report(db, user_sync='alive', age=timedelta(minutes=3), raw=None, now=None):
    """One healthcheck report, as WebAppServer._store_healthcheck writes it."""
    ts = ((now or datetime.utcnow()) - age).isoformat()
    body = raw if raw is not None else json.dumps({'user_sync': user_sync, 'findings': []})
    with db._connect() as conn:
        conn.execute("INSERT INTO healthcheck_reports (ts, exit_code, verdict, report_json) "
                     "VALUES (?, 0, 'ok', ?)", (ts, body))
        conn.commit()


def renew(db, panel, *, service=None, build=None):
    """The cron job of the 1st, the panel's client faked and nothing else."""
    svc = service or NotificationService(Mock(), db, _config(db.db_path))
    slept = []
    with patch('bot.services.xui_service.XUIService',
               **(build or {'return_value': _xui(panel, svc.config)})), \
            patch('time.sleep', slept.append):
        try:
            svc._monthly_renewal_job_sync()
        finally:
            svc.slept = slept
    return svc


def notices(svc):
    """What the admins read about xray (not the renewal's own messages)."""
    return [t for t in admin_texts(svc) if '§87' in t]


class TestTheSyncIsAlive:
    """bot/services/exit_users.py: what the newest report that looked says,
    and only a fresh one."""

    def test_a_fresh_report_that_says_so(self, db):
        report(db, now=NOW)
        assert user_sync_alive(db.db_path, NOW) is True

    @pytest.mark.parametrize('said', ['silent', 'absent', None])
    def test_anything_else_is_not_alive(self, db, said):
        report(db, said, now=NOW)
        assert user_sync_alive(db.db_path, NOW) is False

    @pytest.mark.parametrize('raw', ['{}', '[]', 'null', '{"user_sync": ', ''])
    def test_a_report_without_the_field_is_not_alive(self, db, raw):
        """An older healthcheck on entry, or one that did not read."""
        report(db, raw=raw, now=NOW)
        assert user_sync_alive(db.db_path, NOW) is False

    def test_two_missed_runs_of_the_healthcheck_are_too_old(self, db):
        report(db, age=REPORT_MAX_AGE, now=NOW)
        assert user_sync_alive(db.db_path, NOW) is True
        assert user_sync_alive(db.db_path, NOW + timedelta(seconds=1)) is False

    def test_the_newest_report_is_the_one_asked(self, db):
        report(db, 'alive', age=timedelta(minutes=16), now=NOW)
        report(db, 'silent', age=timedelta(minutes=1), now=NOW)
        assert user_sync_alive(db.db_path, NOW) is False

    @pytest.mark.parametrize('before, age, alive', [
        ('alive', 20, True), ('silent', 20, False), (None, 20, False), ('alive', 36, False)])
    def test_a_look_that_failed_leaves_the_one_before(self, db, before, age, alive):
        """The newest run did not reach exit: that says nothing of the sync,
        and a restart would cut everybody off for nothing."""
        report(db, before, age=timedelta(minutes=age), now=NOW)
        report(db, None, age=timedelta(minutes=5), now=NOW)
        assert user_sync_alive(db.db_path, NOW) is alive

    @pytest.mark.parametrize('path', ['', '/nonexistent/bot.db', None])
    def test_no_reports_at_all(self, db, path):
        assert user_sync_alive(db.db_path, NOW) is False
        assert user_sync_alive(path, NOW) is False


class TestAfterTheRenewal:
    USERS = ('user_1@x', 'user_2@x', 'user_3@x')

    @pytest.fixture
    def panel(self, db):
        seed(db, 1)
        seed(db, 2)
        seed(db, 3, status='paid')
        return DropPanel(self.USERS)

    def test_without_the_sync_xray_is_restarted_after_the_last_edit(self, db, panel):
        svc = renew(db, panel)

        assert panel.running == set(self.USERS)
        assert panel.restarts == 1
        assert panel.calls[-1] == ('restart', None)
        [text] = notices(svc)
        assert text.startswith('♻️') and 'перезапущен' in text

    def test_a_live_sync_is_left_to_bring_them_back(self, db, panel):
        report(db)
        svc = renew(db, panel)

        assert panel.restarts == 0
        assert notices(svc) == []
        assert panel.running == set(), 'the sync on exit is not part of this test'

    @pytest.mark.parametrize('said, age', [
        ('silent', timedelta(minutes=3)), ('absent', timedelta(minutes=3)),
        ('alive', timedelta(minutes=50))])
    def test_a_sync_not_seen_alive_is_not_counted_on(self, db, panel, said, age):
        report(db, said, age=age)
        renew(db, panel)
        assert panel.restarts == 1 and panel.running == set(self.USERS)

    def test_a_renewal_that_broke_off_halfway(self, db, panel):
        """Those it did edit are out of stls all the same."""
        svc = NotificationService(Mock(), db, _config(db.db_path))
        whole = svc._reset_demo_quota_sync

        def breaks(now=None):
            whole(now)
            raise RuntimeError('bot.db is locked')

        svc._reset_demo_quota_sync = breaks
        with pytest.raises(RuntimeError, match='locked'):
            renew(db, panel, service=svc)
        assert panel.restarts == 1 and panel.running == set(self.USERS)

    def test_a_panel_that_refuses_twice(self, db, panel):
        panel.answers = [False, False]
        svc = renew(db, panel)
        assert panel.restarts == 3 and panel.running == set(self.USERS)
        assert svc.slept[-2:] == [svc.XRAY_RESTART_PAUSE_S] * 2
        [text] = notices(svc)
        assert text.startswith('♻️')

    @pytest.mark.parametrize('answers, asked', [
        ([False] * 3, 3),
        ([RuntimeError('no route to exit')], 1)])
    def test_a_restart_that_did_not_happen_is_told(self, db, panel, answers, asked):
        panel.answers = answers
        svc = renew(db, panel)
        assert panel.restarts == asked and panel.running == set()
        [text] = notices(svc)
        assert text.startswith('⚠️') and 'Перезапустите Xray в панели' in text

    def test_the_catch_up_does_the_same(self, db, panel):
        db.set_setting('quota_reset_month', '2026-11')
        svc = NotificationService(Mock(), db, _config(db.db_path))
        with patch('bot.services.xui_service.XUIService',
                   return_value=_xui(panel, svc.config)), patch('time.sleep'):
            assert svc._catch_up_monthly_renewal_sync() is True
        assert panel.restarts == 1 and panel.running == set(self.USERS)

    def test_a_local_panel_is_not_this_ones_business(self, db):
        """Without the panel's API the renewal writes x-ui.db and reloads xray
        itself."""
        svc = NotificationService(Mock(), db, _config(db.db_path))
        local = Mock(api=None)
        with patch('bot.services.xui_service.XUIService', return_value=local):
            svc._after_renewal_sync()
        assert local._run_sync.called is False
        assert notices(svc) == []
