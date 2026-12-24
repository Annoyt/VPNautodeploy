"""What the bot knows of the users who go past the panel (AGENTS.md §81).

The server straight on exit is a unit (§77): the panel neither counts its
traffic nor lists its users. Until 2026-12-24 a payer who lived on it was
«offline» in /onlines and in his own failure report, his app's quota card
stood still, one failed minute of the agent took the server out of the
profile for six hours, and nothing paged when the unit died. Pinned here:

* the unit's public half is the one it last RAN with, and one failed round
  of the agent keeps the server;
* this month's traffic through the units is added to the panel's wherever
  the user reads it, and nobody is told «access paused» for it;
* /onlines, a report's facts and the /sos answer see the unit's users;
* a silent agent and a unit that is not up page once, and recover.

Level 2: real sqlite, the real report endpoint's store; the panel and
Telegram are fakes.
"""

import time
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.handlers.admin.ops import AdminOpsMixin
from bot.handlers.callbacks.user import MyKeyAnswerHandler
from bot.models.user import User
from bot.services import exit_direct, sos, units, user_status
from bot.services.alert_manager import AlertManager, build_default_checks
from bot.services.notifications import NotificationService
from bot.services.ssh_exit import username_for

from . import test_inbound_drop as inbound_drop
from .test_exit_direct import EXIT, NEKO, PBK, PUBLIC
from .test_server_first_profile import UUID, _config

pytestmark = pytest.mark.filterwarnings("ignore:Database\\..*is deprecated:DeprecationWarning")

GB = 1024 ** 3
OTHER = '11111111-2222-4333-8444-555555555555'
LABEL, OTHER_LABEL = username_for(UUID), username_for(OTHER)
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    for chat_id, uuid, email in (('1', UUID, 'u1@x'), ('2', OTHER, 'u2@x')):
        d._users.save(User(chat_id=chat_id, username=f'u{chat_id}', status='paid', uuid=uuid,
                           email=email, quota_gb=100.0, lang='ru', last_asn='AS8359'))
    d.set_setting(units.TESTERS_KEY, 'paid')
    return d


def report(db, now=None, state='running', public=PUBLIC, online=(), rows=(), day_ts=None,
           unit='rt1'):
    """What the agent on exit posts every minute: ``online`` is {label: last_seen},
    ``rows`` is [(label, up, down)] of one batch of ``day_ts``."""
    now = time.time() if now is None else now
    ts = int(day_ts if day_ts is not None else now)
    body = {'node': 'exit',
            'units': [{'name': unit, 'state': state, 'port': 19461, 'public': public,
                       'users': 2}] if state else [],
            'online': [{'unit': unit, 'label': label,
                        'ips': [{'ip': '198.51.100.7', 'last_seen': seen}]}
                       for label, seen in dict(online).items()],
            'traffic': [{'id': f'{abs(hash((ts, tuple(rows)))):016x}'[:16], 'ts': ts,
                         'rows': [{'unit': unit, 'label': lab, 'up': up, 'down': down}
                                  for lab, up, down in rows]}] if rows else []}
    return units.store_report(db, body, now=now)


class TestThePublicHalf:

    def test_one_failed_round_keeps_the_server(self, db):
        report(db)
        report(db, state='error')
        assert units.running_public(db, 'exit', 'rt1')['pbk'] == PBK
        got = exit_direct.server_for(db, _config(**EXIT), SimpleNamespace(uuid=UUID))
        assert got['public_key'] == PBK

    @pytest.mark.parametrize('state', ['error', 'spec-failed'])
    def test_a_spec_that_did_not_come_up_leaves_the_old_keys(self, db, state):
        """The agent reports the new spec's half while the previous config runs."""
        report(db)
        report(db, state=state, public={**PUBLIC, 'pbk': 'N' * 43, 'sids': ['ffff']})
        got = units.running_public(db, 'exit', 'rt1')
        assert (got['pbk'], got['sids']) == (PBK, PUBLIC['sids'])
        report(db, public={**PUBLIC, 'pbk': 'N' * 43})      # it came up at last
        assert units.running_public(db, 'exit', 'rt1')['pbk'] == 'N' * 43

    @pytest.mark.parametrize('state', ['stopped', 'orphan', 'absent'])
    def test_a_unit_that_is_not_up_is_no_server(self, db, state):
        report(db)
        report(db, state=state)
        assert units.running_public(db, 'exit', 'rt1') is None
        report(db)
        assert units.running_public(db, 'exit', 'rt1')['pbk'] == PBK

    def test_a_unit_that_never_ran_has_no_half(self, db):
        report(db, state='error')
        assert units.running_public(db, 'exit', 'rt1') is None


class TestTheMonthsTraffic:

    def test_the_calendar_month_in_utc_and_both_ways_apart(self, db):
        report(db, now=NOW, rows=[(LABEL, 1, 10), (OTHER_LABEL, 7, 0)])
        first = datetime(2026, 12, 1, 0, 0, 1, tzinfo=timezone.utc).timestamp()
        report(db, now=NOW, day_ts=first, rows=[(LABEL, 2, 20)])
        report(db, now=NOW, day_ts=first - 2, rows=[(LABEL, 500, 500)])       # November
        assert units.month_traffic(db, now=NOW) == {'1': (3, 30), '2': (7, 0)}
        assert units.month_traffic(db, now=first - 2) == {'1': (503, 530), '2': (7, 0)}

    def test_two_units_add_up_and_a_label_of_nobody_is_left_out(self, db):
        report(db, now=NOW, rows=[(LABEL, 1, 1), ('n' + '0' * 12, 9, 9)])
        report(db, now=NOW, unit='rt2', rows=[(LABEL, 2, 2)])
        assert units.month_traffic(db, now=NOW) == {'1': (3, 3)}

    def test_before_the_first_report_there_is_nothing(self, db):
        assert units.month_traffic(db) == {}
        assert units.seen_since(db, 0) == {}

    def test_added_to_the_panels_answer(self, db):
        report(db, rows=[(LABEL, 5, 50)])
        panel = {'upload': 1, 'download': 2, 'total': 100, 'enable': True}
        assert units.counted(db, 1, panel) == {'upload': 6, 'download': 52, 'total': 100,
                                               'enable': True}
        assert panel == {'upload': 1, 'download': 2, 'total': 100, 'enable': True}
        assert units.counted(db, '2', panel) is panel          # nothing went that way

    @pytest.mark.parametrize('answer', [None, {}])
    def test_no_answer_of_the_panel_stays_none(self, db, answer):
        """A figure of the unit alone would read as the whole."""
        report(db, rows=[(LABEL, 5, 50)])
        assert units.counted(db, '1', answer) is answer

    def test_a_failed_read_shows_the_panels(self, db, monkeypatch):
        monkeypatch.setattr(db, '_connect', Mock(side_effect=RuntimeError('locked')))
        panel = {'upload': 1, 'download': 2}
        assert units.counted(db, '1', panel) is panel


class TestWhereTheUserReadsIt:

    @pytest.mark.asyncio
    @pytest.mark.parametrize('panel, unit, shown', [
        (5 * GB, 5 * GB, 10 * GB),
        # 100 % reads as "the month's traffic is over", and the panel cuts
        # nobody for what it did not count
        (60 * GB, 45 * GB, 100 * GB - 1), (0, 100 * GB, 100 * GB - 1),
        (100 * GB, 5 * GB, 105 * GB), (100 * GB, 0, 100 * GB),        # the panel's own end
    ])
    async def test_the_apps_quota_card(self, db, monkeypatch, panel, unit, shown):
        from bot.services import geoip
        for name in ('lookup', 'lookup_asn', 'lookup_city'):
            monkeypatch.setattr(geoip, name, lambda ip: None)
        report(db, rows=[(LABEL, unit // 5, unit - unit // 5)])
        srv = WebAppServer(_config(**EXIT), db, xui_service=Mock())
        srv.xui.get_client_traffic = AsyncMock(
            return_value={'upload': panel // 5, 'download': panel - panel // 5, 'total': 100 * GB})
        srv._schedule_fallback_provisioning = Mock()
        srv._schedule_neko_app = Mock()
        req = Mock()
        req.match_info = {'token': srv.subscription.derive_token(UUID)}
        req.rel_url = SimpleNamespace(query={'format': 'clash'})
        req.headers = {'User-Agent': NEKO, 'X-Forwarded-For': '198.51.100.7'}
        req.remote = ''
        head = (await srv.handle_subscription(req)).headers['subscription-userinfo']
        assert f'download={shown};' in head and f'total={100 * GB}' in head

    def test_the_menu_and_the_traffic_screen(self, db, monkeypatch):
        report(db, rows=[(LABEL, 0, 5 * GB)])
        monkeypatch.setattr(user_status, 'read_traffic', lambda *a, **k: {
            'upload': 0, 'download': 2 * GB, 'total': 100 * GB})
        bot = Mock()
        cfg = SimpleNamespace(is_admin=lambda _c: False, ADMIN_IDS=[], SUPER_ADMIN_ID=None)
        NotificationService(bot, db, cfg).notify_main_menu('1')
        assert '7 ГБ из 100 ГБ' in bot.send_message.call_args.kwargs['text']


class TestTheWarnings:

    def _send(self, db, panel_gb, unit_gb, total_gb=100):
        sent = []
        svc = NotificationService(Mock(), db, SimpleNamespace())
        svc._deliver_user_notice = lambda cid, text, subject=None: sent.append((cid, text))
        svc._send_quota_threshold_alerts(
            {'u1@x': {'upload': 0, 'download': int(panel_gb * GB), 'total': total_gb * GB}},
            {'u1@x': ('1', 'paid')}, now=datetime(2026, 12, 24, 12),
            through_units={'1': int(unit_gb * GB)} if unit_gb is not None else None)
        return sent

    @pytest.mark.parametrize('panel, unit, says', [
        (50, 0, None), (50, 29, None), (50, 31, '81%'), (81, None, '81%'),
        (50, 60, '110%'),                         # spent, and nothing was switched off
    ])
    def test_both_count_for_the_first_one(self, db, panel, unit, says):
        sent = self._send(db, panel, unit)
        assert [cid for cid, _ in sent] == (['1'] if says else [])
        if says:
            assert f'Использовано {says} месячного трафика' in sent[0][1]
            assert 'приостановлен' not in sent[0][1]

    def test_only_the_panels_own_counter_says_paused(self, db):
        assert 'приостановлен' in self._send(db, 100, 0)[0][1]

    def test_the_mirror_job_reads_the_units(self, db):
        report(db, rows=[(LABEL, 1, 2)])
        svc = NotificationService(Mock(), db, SimpleNamespace())
        assert svc._month_through_units() == {'1': 3}
        svc.db = Mock(_connect=Mock(side_effect=RuntimeError('locked')))
        assert svc._month_through_units() == {}


class TestWhoIsOnline:

    def _handler(self, db):
        h = AdminOpsMixin.__new__(AdminOpsMixin)
        h.db = db
        h.bot = Mock()
        h.bot.services = {}
        h._get_thread_id = lambda _c: None
        return h

    def _onlines(self, db, monkeypatch):
        from bot.services import xray_log, xui_reload
        monkeypatch.setattr(xray_log, 'summarize_activity', lambda *a, **k: {})
        monkeypatch.setattr(xui_reload, 'get_tcp_stats', lambda *a, **k: {})
        h = self._handler(db)
        h.show_onlines('42', [])
        return h.bot.send_message.call_args.kwargs['text']

    def test_a_user_of_the_unit_alone_is_online(self, db, monkeypatch):
        now = time.time()
        report(db, online={LABEL: now - 130, OTHER_LABEL: now - units.ONLINE_WINDOW_S - 60})
        text = self._onlines(db, monkeypatch)
        assert 'Сейчас онлайн: 1' in text
        assert '(2 мин назад)' in text and exit_direct.LABEL in text

    def test_nobody_there(self, db, monkeypatch):
        report(db)
        assert 'никто не подключён' in self._onlines(db, monkeypatch)

    def test_the_unit_only_fills_a_gap(self, db):
        """The app checks every server it holds: a row of the unit is no
        proof that the traffic goes there."""
        now = time.time()
        report(db, online={LABEL: now, OTHER_LABEL: now})
        with db._connect() as conn:
            conn.execute("INSERT INTO user_presence (email, inbound_tag, proto, conns, seen_at) "
                         "VALUES ('u1@x', 'inbound-8445', 'ss2022', 3, ?)",
                         (datetime.utcnow().isoformat(),))
        assert self._handler(db)._protocol_by_email() == {
            'u1@x': 'ShadowTLS', 'u2@x': exit_direct.LABEL}

    def test_a_failed_read_leaves_the_rest(self, db, monkeypatch):
        monkeypatch.setattr(units, 'seen_since', Mock(side_effect=RuntimeError('locked')))
        assert self._handler(db)._protocol_by_email() == {}


class TestTheReportAndSos:

    def _facts(self, db):
        h = MyKeyAnswerHandler(Mock(), db, SimpleNamespace())
        h._panel_last_online = lambda _e: ('never', None)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return h._format_report_facts(h._report_facts('1', 'u1@x'), 'RU', 'AS8359', now)

    def test_the_operator_reads_when_the_unit_saw_them(self, db):
        report(db, online={LABEL: time.time() - 600})
        assert self._facts(db)[-1] == f'Protocols: {exit_direct.LABEL} 10 мин назад'

    def test_somebody_elses_row_is_not_theirs(self, db):
        report(db, online={OTHER_LABEL: time.time()})
        assert not [line for line in self._facts(db) if line.startswith('Protocols')]

    def test_others_in_the_network_work_through_it(self, db):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        report(db, online={LABEL: time.time() - 60, OTHER_LABEL: time.time() - 60})
        net = sos.network_signal(db, 'AS8359', '1', now)
        assert net['working'] == {exit_direct.PROTOCOL: 1}           # not the asker himself
        assert exit_direct.LABEL in sos._proto_list(net['working'])
        assert sos.network_signal(db, 'AS1', '1', now)['working'] == {}

    def test_an_old_row_is_not_the_last_hour(self, db):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        report(db, online={OTHER_LABEL: time.time() - 3700})
        assert sos.network_signal(db, 'AS8359', '1', now)['working'] == {}


class TestTheAlert:

    def _check(self, db, **over):
        cfg = _config(**{**EXIT, 'DB_PATH': db.db_path, **over})
        for c in build_default_checks(cfg, Mock()):
            if c.__name__ == 'check_exit_unit':
                return c
        raise AssertionError('check_exit_unit is not registered')

    def test_a_running_unit_and_an_agent_that_reports(self, db):
        report(db)
        assert self._check(db)() == ('unit:', [])

    def test_no_server_on_exit_is_nothing_to_watch(self, db):
        assert self._check(db, SF_EXIT_HOST='')() == ('unit:', [])

    @pytest.mark.parametrize('age_s, silent', [(540, False), (660, True), (7200, True)])
    def test_the_agent_is_silent(self, db, age_s, silent):
        report(db, now=time.time() - age_s)
        _prefix, alerts, *_judged = self._check(db)()
        assert [a.key for a in alerts] == (['unit:rt1:silent'] if silent else [])
        if silent:
            assert alerts[0].severity == 'critical' and alerts[0].repeat is False
            assert 'Работает ли юнит, неизвестно' in alerts[0].detail

    def test_never_reported(self, db):
        _prefix, alerts, _judged = self._check(db)()
        assert 'ни разу' in alerts[0].title and alerts[0].severity == 'critical'

    @pytest.mark.parametrize('state, severity', [
        ('stopped', 'critical'), ('orphan', 'critical'), ('error', 'warn'),
        ('spec-failed', 'warn')])
    def test_it_does_not_run(self, db, state, severity):
        report(db)
        report(db, state=state)
        _prefix, alerts = self._check(db)()
        key = 'unit:rt1:down' if severity == 'critical' else 'unit:rt1:state'
        assert [(a.key, a.severity) for a in alerts] == [(key, severity)]

    def test_a_failed_read_judges_nothing(self, db, monkeypatch):
        monkeypatch.setattr(units, 'health', Mock(side_effect=RuntimeError('locked')))
        assert self._check(db)() == ('unit:', [], frozenset())

    def _manager(self, db):
        bot = Mock()
        bot.send_message.return_value = {'message_id': 1}
        cfg = SimpleNamespace(TOPIC_AI=5, FORUM_GROUP_ID=-100, SUPER_ADMIN_ID=1)
        manager = AlertManager(bot, cfg, db=db)
        manager.register(self._check(db))
        return manager, lambda: [c.kwargs['text'] for c in bot.send_message.call_args_list]

    def test_three_minutes_page_once_and_the_recovery_is_told(self, db):
        manager, texts = self._manager(db)
        report(db, state='stopped')
        manager.run_once(); manager.run_once()
        assert texts() == []
        manager.run_once(); manager.run_once()
        assert len(texts()) == 1 and 'Юнит rt1 на exit: не работает' in texts()[0]
        report(db)
        for _ in range(6):
            manager.run_once()
        assert len(texts()) == 2 and 'Восстановилось' in texts()[1]

    def test_a_silent_agent_is_no_recovery(self, db):
        """The unit is down and exit goes quiet: nobody has seen it come back."""
        manager, texts = self._manager(db)
        report(db, state='stopped')
        for _ in range(4):
            manager.run_once()
        report(db, state='stopped', now=time.time() - 700)
        for _ in range(8):
            manager.run_once()
        assert len(texts()) == 2, texts()
        assert 'не работает' in texts()[0] and 'агент молчит' in texts()[1]
        report(db)                                       # both are over now
        for _ in range(6):
            manager.run_once()
        assert len(texts()) == 4 and all('Восстановилось' in t for t in texts()[2:])

    def test_a_unit_that_goes_down_after_a_failed_round_pages(self, db):
        """The warn stays in the dashboard; its two-hour cooldown is not the
        critical's."""
        manager, texts = self._manager(db)
        report(db)
        report(db, state='error')
        for _ in range(4):
            manager.run_once()
        assert texts() == []
        report(db, state='stopped')
        for _ in range(4):
            manager.run_once()
        assert len(texts()) == 1 and 'не работает' in texts()[0]


class TestTheDropAlertsText:

    def _detail(self, db):
        cfg = SimpleNamespace(DB_PATH=db.db_path, **EXIT)
        check = next(c for c in build_default_checks(cfg, Mock())
                     if c.__name__ == 'check_inbound_drop')
        alert, = [a for a in check()[1] if a.key == 'inbound_drop:ws']
        assert alert.severity == 'critical'
        return alert.detail

    def test_it_says_how_many_the_unit_saw(self, db):
        """The severity stays: the app checks every server it holds, so one
        payer on the unit must not soften a real block of the others."""
        inbound_drop.seed(db, quiet_h=8.5)
        assert 'прямо на exit' not in self._detail(db)
        report(db, online={LABEL: time.time() - 3600, OTHER_LABEL: time.time() - 9 * 3600})
        assert self._detail(db).endswith(
            'Сервер прямо на exit (§81) за эти часы видел 1 чел.: '
            'часть подключений могла уйти туда.')
