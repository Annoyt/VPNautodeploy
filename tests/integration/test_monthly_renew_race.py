"""The monthly renewal against a panel that turns clients off between
the bot's calls (2026-12-01).

The demo pass used to write the new quota (``enable: true``) first and
zero the counters after it. A user who had spent November's 5 GB then
stood enabled with November's counters for 7 seconds, and the panel's
traffic job turned them off in that gap. The panel's own rewrite also
dropped the client's flow on the Reality inbound, and the reset after
it did not turn them back on. The job counted the user renewed and sent
"traffic refreshed"; they were cut off for 11 hours. The same run's
quota alerts read November's counters at 00:02 and told three users
their December traffic was spent.

``RacePanel`` runs that traffic job after EVERY call the bot makes, the
worst case: whatever the bot leaves in a state the job objects to, the
job acts on. Every test here runs the real XUIService and
NotificationService against it, on a real sqlite bot.db.
"""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from bot.core.database import Database
from bot.models import User
from bot.services.notifications import NotificationService
from bot.services.xui_service import XUIService

GB = 1024 ** 3
REALITY, WS, SS, WS2 = 1, 4, 5, 6
FLOW = 'xtls-rprx-vision'
# Last month's renewal: still ahead (tick turns off expired clients).
OLD_EXPIRY = int((datetime.utcnow() + timedelta(days=30)).timestamp() * 1000)


class RacePanel:
    """The exit panel as it behaved on 2026-12-01.

    - A client lives on four inbounds; ``flow`` only on Reality,
      ``password`` only on Shadowsocks. An update rebuilds the client on
      every inbound from one body and sets the traffic row's enable,
      quota and expiry from it.
    - A reset zeroes the counters and leaves ``enable`` as it was.
    - The traffic job (``tick``, after every call) turns off an enabled
      client at its quota or past its expiry, and rewrites it without a
      flow, as the panel did at 00:03:43.
    - ``lost_resets[email] = n``: the next n resets of that client are
      undone by the traffic job writing the old counters back.
    """

    def __init__(self):
        self.inbounds = {REALITY: {}, WS: {}, SS: {}, WS2: {}}
        self.rows = {}
        self.lost_resets = {}
        self.calls = []

    def has(self, email, *, used=0, total=5 * GB, enable=True,
            expiry=OLD_EXPIRY):
        common = {'email': email, 'id': 'uuid-' + email, 'limitIp': 2,
                  'totalGB': total, 'expiryTime': expiry, 'enable': enable}
        self.inbounds[REALITY][email] = dict(common, flow=FLOW)
        self.inbounds[WS][email] = dict(common)
        self.inbounds[SS][email] = dict(common, password='pw-' + email)
        self.inbounds[WS2][email] = dict(common)
        self.rows[email] = {'email': email, 'up': 0, 'down': used,
                            'total': total, 'enable': enable,
                            'expiryTime': expiry}

    def tick(self):
        now_ms = int(datetime.utcnow().timestamp() * 1000)
        for email, row in self.rows.items():
            spent = row['total'] and row['up'] + row['down'] >= row['total']
            expired = row['expiryTime'] and row['expiryTime'] <= now_ms
            if row['enable'] and (spent or expired):
                row['enable'] = False
                for clients in self.inbounds.values():
                    if email in clients:
                        clients[email]['enable'] = False
                        clients[email].pop('flow', None)

    # --- the slice of XUIAPIClient the bot calls ---

    def _inbound(self, iid):
        clients = list(self.inbounds[iid].values())
        return {'id': iid, 'settings': json.dumps({'clients': clients}),
                'clientStats': [dict(self.rows[c['email']]) for c in clients]}

    async def get_inbound(self, iid):
        return self._inbound(int(iid)) if int(iid) in self.inbounds else None

    async def get_inbounds(self):
        # The fork's list leaves the Reality inbound out.
        return [self._inbound(i) for i in (WS, SS, WS2)]

    async def get_client_traffic(self, email):
        row = self.rows.get(email)
        if row is None:
            return None
        return dict(row, expiry_time=row['expiryTime'])

    async def update_client(self, email, body, inbound_ids, **kw):
        self.calls.append(('update', email))
        body = dict(body)
        for iid in inbound_ids:
            if email in self.inbounds[int(iid)]:
                self.inbounds[int(iid)][email] = dict(body)
        row = self.rows[email]
        row.update(enable=bool(body.get('enable')),
                   total=int(body.get('totalGB') or 0),
                   expiryTime=int(body.get('expiryTime') or 0))
        self.tick()
        return True

    async def add_client(self, inbound_ids, client):
        self.calls.append(('add', client.get('email')))
        return False

    async def reset_client_traffic(self, email):
        self.calls.append(('reset', email))
        row = self.rows[email]
        before = (row['up'], row['down'])
        row['up'] = row['down'] = 0
        if self.lost_resets.get(email):
            self.lost_resets[email] -= 1
            row['up'], row['down'] = before
        self.tick()
        return True

    # --- what the panel shows ---

    def state(self, email):
        row = self.rows[email]
        return {'enable': row['enable'],
                'used': row['up'] + row['down'],
                'total': row['total'],
                'expiry': row['expiryTime'],
                'flow': self.inbounds[REALITY][email].get('flow'),
                'password': self.inbounds[SS][email].get('password')}


def _config(db_path):
    return SimpleNamespace(
        DB_PATH=db_path,
        XUI_API_URL='http://panel.invalid:2026', XUI_USERNAME='admin',
        XUI_PASSWORD='pw', XUI_BASE_PATH='/p', XUI_API_PATH='/p/panel/api/inbounds',
        XUI_DB_PATH='/nonexistent/x-ui.db',
        INBOUND_ID=REALITY, WS_INBOUND_ID=WS, SS_INBOUND_ID=SS,
        WS2_INBOUND_ID=WS2, SS_USER_SALT='',
        DEMO_TRAFFIC_GB=10, DEMO_OTHER_TRAFFIC_GB=5, DEMO_DAYS=30,
        BOT_TOKEN='test_token', WEBAPP_URL='https://dash.example.com',
        SUB_MIRROR_URLS='', FORUM_GROUP_ID=-100, TOPIC_AI=77,
    )


def _xui(panel, cfg):
    xui = XUIService(cfg)
    assert xui.db is None, 'API-only, like entry'
    xui.api = panel
    return xui


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def seed(db, chat_id, status='demo'):
    db._users.save(User(
        chat_id=str(chat_id), username=f'u{chat_id}', status=status,
        uuid=f'0f9e8d7c-6b5a-4f3e-8d2c-{int(chat_id):012d}',
        email=f'user_{chat_id}@x', quota_gb=5.0))


def run_job(db, panel):
    cfg = _config(db.db_path)
    svc = NotificationService(Mock(), db, cfg)
    with patch('bot.services.xui_service.XUIService',
               return_value=_xui(panel, cfg)), patch('time.sleep'):
        svc._reset_demo_quota_sync()
    return svc


def user_texts(svc):
    return {c.kwargs['chat_id']: c.kwargs['text']
            for c in svc.bot.send_message.call_args_list
            if c.kwargs.get('message_thread_id') is None}


def admin_texts(svc):
    return [c.kwargs['text'] for c in svc.bot.send_message.call_args_list
            if c.kwargs.get('message_thread_id') == 77]


class TestRenewOrder:

    def test_a_client_that_spent_last_month_comes_back_on(self, db):
        """THE regression: written first, this client is turned off by
        the panel before the reset, and the reset leaves it off."""
        panel = RacePanel()
        panel.has('user_1@x', used=6 * GB, enable=False)
        xui = _xui(panel, _config(db.db_path))

        assert xui.renew_client_sync('user_1@x', 1801267200000,
                                     total_bytes=5 * GB) is True

        assert panel.state('user_1@x') == {
            'enable': True, 'used': 0, 'total': 5 * GB,
            'expiry': 1801267200000, 'flow': FLOW,
            'password': 'pw-user_1@x'}
        assert panel.calls == [('reset', 'user_1@x'), ('update', 'user_1@x')]

    def test_the_recheck_sees_what_the_panel_shows(self, db):
        panel = RacePanel()
        panel.has('ok@x')
        panel.has('off@x', enable=False)
        panel.has('spent@x', used=5 * GB)
        panel.has('small@x', total=1 * GB)
        panel.has('old@x', expiry=123)
        panel.has('noflow@x')
        panel.inbounds[REALITY]['noflow@x'].pop('flow')
        panel.inbounds[REALITY].pop('ok@x')      # not on Reality: no flow wanted
        panel.tick = lambda: None                # the panel as it is now
        xui = _xui(panel, _config(db.db_path))
        want = {'total': 5 * GB, 'expiry': OLD_EXPIRY}

        problems = xui.renewal_problems_sync(
            {e: want for e in ('ok@x', 'off@x', 'spent@x', 'small@x',
                               'old@x', 'noflow@x', 'ghost@x')})

        assert problems == {
            'off@x': 'disabled',
            'spent@x': 'at its quota',
            'small@x': f'quota {GB} instead of {5 * GB}',
            'old@x': 'another expiry',
            'noflow@x': 'no flow on the Reality inbound',
            'ghost@x': 'no traffic row',
        }
        assert xui.renewal_problems_sync({'spent@x': {}}) == {
            'spent@x': 'at its quota'}

    def test_a_panel_that_cannot_be_read_is_not_all_right(self, db):
        panel = RacePanel()
        panel.has('ok@x')
        xui = _xui(panel, _config(db.db_path))

        async def nothing(*a):
            return []

        async def gone(*a):
            return None

        panel.get_inbounds = nothing
        assert xui.renewal_problems_sync({'ok@x': {}}) is None
        panel.get_inbounds = RacePanel.get_inbounds.__get__(panel)
        panel.get_inbound = gone
        assert xui.renewal_problems_sync({'ok@x': {}}) is None


class TestMonthlyJob:

    def test_every_demo_user_starts_the_month_on(self, db):
        for chat_id in (1, 2, 3):
            seed(db, chat_id)
        panel = RacePanel()
        panel.has('user_1@x', used=6 * GB, enable=False)   # spent November
        panel.has('user_2@x', used=4 * GB)                 # at 80 %
        panel.has('user_3@x', used=1 * GB)
        start_ms = int(datetime.utcnow().timestamp() * 1000)

        svc = run_job(db, panel)

        for chat_id in '123':
            state = panel.state(f'user_{chat_id}@x')
            assert state['enable'] is True and state['used'] == 0
            assert state['flow'] == FLOW
            assert 'обновлён' in user_texts(svc)[chat_id]
        assert admin_texts(svc) == []
        # Right the first time: the re-read had nothing to renew again.
        assert [c for c in panel.calls if c[0] == 'reset'] == [
            ('reset', f'user_{c}@x') for c in '123']
        # The next renewal is on the 1st: the expiry outlasts a 31-day
        # month (30 days ran out on 2026-12-31, a day before it).
        expiry = panel.state('user_1@x')['expiry']
        assert expiry - start_ms > 32 * 86400 * 1000
        assert db.get_setting('quota_reset_month') == \
            datetime.utcnow().strftime('%Y-%m')

    def test_the_recheck_renews_a_client_the_panel_turned_off_again(self, db):
        """The panel's traffic job can still write last month's counters
        back over a reset. The re-read finds the client off and renews
        it again."""
        seed(db, 1)
        panel = RacePanel()
        panel.has('user_1@x', used=6 * GB, enable=False)
        panel.lost_resets['user_1@x'] = 1

        svc = run_job(db, panel)

        state = panel.state('user_1@x')
        assert state['enable'] is True and state['used'] == 0
        assert state['flow'] == FLOW
        assert [c for c in panel.calls if c[0] == 'reset'] == [
            ('reset', 'user_1@x')] * 2
        assert 'обновлён' in user_texts(svc)['1']
        assert admin_texts(svc) == []

    def test_a_client_that_stays_off_is_told_to_the_admins(self, db):
        seed(db, 1)
        seed(db, 2)
        panel = RacePanel()
        panel.has('user_1@x', used=6 * GB, enable=False)
        panel.has('user_2@x')
        panel.lost_resets['user_1@x'] = 99

        svc = run_job(db, panel)

        assert panel.state('user_1@x')['enable'] is False
        texts = user_texts(svc)
        assert '1' not in texts and 'обновлён' in texts['2']
        [admin] = admin_texts(svc)
        assert '<code>1</code>: disabled' in admin
        assert '<code>2</code>' not in admin
        # Two renewals again, then it gives up.
        resets = [c for c in panel.calls if c == ('reset', 'user_1@x')]
        assert len(resets) == 1 + NotificationService.RENEW_RECHECKS

    def test_paid_users_get_the_same_order_and_recheck(self, db):
        seed(db, 1, status='paid')
        panel = RacePanel()
        panel.has('user_1@x', used=101 * GB, total=100 * GB, enable=False)

        svc = run_job(db, panel)

        state = panel.state('user_1@x')
        assert state['enable'] is True and state['used'] == 0
        assert state['total'] == 100 * GB and state['flow'] == FLOW
        assert 'обновлён' in user_texts(svc)['1']
        assert panel.calls == [('reset', 'user_1@x'), ('update', 'user_1@x')]

    def test_a_run_that_renewed_nobody_records_no_month(self, db):
        seed(db, 1)
        panel = RacePanel()                     # the client is not there

        run_job(db, panel)

        assert db.get_setting('quota_reset_month') is None


class TestQuotaAlertsWaitForTheRenewal:
    """2026-12-01 00:02:33: the alerts read November's counters while
    the renewal ran and told three users December was spent."""

    def alert(self, db, now, done=None):
        if done:
            db.set_setting('quota_reset_month', done)
        svc = NotificationService(Mock(), db, _config(db.db_path))
        svc._send_quota_threshold_alerts(
            {'user_1@x': {'upload': 0, 'download': 6 * GB, 'total': 5 * GB}},
            {'user_1@x': ('1', 'demo')}, now=now)
        return svc.bot.send_message.call_args_list

    def test_no_alert_before_this_months_renewal(self, db):
        assert self.alert(db, datetime(2026, 12, 1, 0, 2, 33), '2026-11') == []
        assert self.alert(db, datetime(2026, 12, 1, 0, 2, 33)) == []
        # Nothing marked: the real alert can still go out this month.
        assert not db.was_notified('1', 'quota100:2026-12', hours=45 * 24)

    def test_alerts_once_the_renewal_went_through(self, db):
        [sent] = self.alert(db, datetime(2026, 12, 1, 0, 12, 33), '2026-12')
        assert 'исчерпан' in sent.kwargs['text']

    @pytest.mark.parametrize('now', [datetime(2026, 12, 1, 6, 0),
                                     datetime(2026, 12, 2, 0, 2)])
    def test_after_the_hold_they_go_out_as_before(self, db, now):
        assert len(self.alert(db, now, '2026-11')) == 1


def test_the_expiry_check_uses_the_monthly_horizon():
    """A renewal on the 1st of a 31-day month must outlast the month."""
    run = datetime(2026, 12, 1, 0, 3, 39)
    expiry = run + timedelta(days=NotificationService.DEMO_RENEW_DAYS)
    assert expiry > datetime(2027, 1, 1, 0, 3, 39) + timedelta(days=1)
