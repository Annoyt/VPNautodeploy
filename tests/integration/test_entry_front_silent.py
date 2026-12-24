"""The healthcheck's look at users' first bytes on entry's :8443 (AGENTS.md §80,
IMPROVEMENT_PLAN G6; 2026-12-15).

From about 10:00 UTC on 2026-12-15 the filter let the TCP handshake to entry
through and dropped the client's first payload. haproxy got no ClientHello,
learnt no SNI and handed every connection to its decoy, which sent nothing
back: about 2,800 such connections a day, none with data, against 100–190
with data an hour before. The probes run on entry and stayed green; the
first alert that saw it (``inbound_drop``) came hours later. Layer B now
reads haproxy's log (``collect_entry_front``) and pages
``entry_front:silent`` (``entry_front_verdict``).

Level 2: the healthcheck script loaded by its path; haproxy's log written in
the shape rsyslog writes it on entry; the real pager over real sqlite for the
bot's side.
"""

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from bot.core.database import Database

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 15, 12, 0, 0)


def _hc():
    path = REPO / 'scripts' / 'protocol_healthcheck.py'
    spec = importlib.util.spec_from_file_location('protocol_healthcheck_front', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def line(minutes_ago, client='9.9.9.9:51234', frontend='xray_in',
         backend='nginx_decoy/local', sent='0', stamp=None):
    """One haproxy tcplog line as rsyslog writes it on entry (RFC 3339 stamp)."""
    t = NOW - timedelta(minutes=minutes_ago)
    stamp = stamp or t.strftime('%Y-%m-%dT%H:%M:%S.123456+00:00')
    accept = t.strftime('[%d/%b/%Y:%H:%M:%S.123]')
    return (f'{stamp} nekoweather haproxy[3230161]: {client} {accept} {frontend} {backend} '
            f'1/-1/5001 {sent} CD 12/3/0/0/0 0/0')


class TestReader:

    def test_outside_connections_with_and_without_data(self):
        hc = _hc()
        lines = [
            line(5, sent='0'), line(6, client='149.112.112.112:4000', sent='0'),
            line(7, client='1.0.0.1:443', backend='exit_xray/exit', sent='6004'),
            line(8, client='[2a00:1450:4001::1]:5000', sent='0'),
            line(9, client='8.8.4.4:1', sent='+512'),           # logasap: bytes so far
            line(9, client='[::ffff:9.9.9.9]:6000', sent='0'),   # IPv4 on a v4v6 bind
        ]
        assert hc.parse_front_log(lines, NOW - timedelta(minutes=120)) == (2, 4, 6)

    def test_the_bot_the_probes_and_the_server_first_front_are_not_users(self):
        hc = _hc()
        lines = [line(1, client=c) for c in (
            '127.0.0.1:40000', '172.17.0.2:40000', '172.20.0.5:1', '10.0.0.7:2',
            '192.168.3.1:3', '[::1]:4', '[::ffff:127.0.0.1]:5', '169.254.1.1:6', 'nonsense:7',
            'no-port')]
        assert hc.parse_front_log(lines, NOW - timedelta(hours=2)) == (0, 0, 10)

    def test_other_frontends_and_the_window_edge(self):
        hc = _hc()
        since = NOW - timedelta(minutes=120)
        exact = since.strftime('%Y-%m-%dT%H:%M:%S.000000+00:00')
        lines = [line(10, frontend='bot_reach_tun', sent='0'), line(10, frontend='stls_out', sent='0'),
                 line(120, sent='0', stamp=exact), line(121, sent='0'), line(500, sent='5')]
        # exactly 120 min ago is in the window, 121 is not; every stamped line counts as read
        assert hc.parse_front_log(lines, since) == (0, 1, 5)

    def test_a_client_the_waiting_front_let_go_is_a_silent_one(self):
        """§86: with the front on, a client whose every byte was eaten never
        comes to the main haproxy; the front's own line stands for it. One cut
        in the middle of its ClientHello does come, and is in xray_in's lines."""
        hc = _hc()
        lines = [
            line(5, frontend='wait_https', backend='wait_https/<NOSRV>', sent='0'),
            line(5, frontend='wait_https', backend='wait_https/<NOSRV>', sent='0', client='127.0.0.1:1'),
            line(5, frontend='wait_stls', backend='wait_stls/<NOSRV>', sent='0'),    # :443
            line(6, sent='0'), line(7, sent='6004'),
        ]
        assert hc.parse_front_log(lines, NOW - timedelta(minutes=120)) == (1, 2, 5)

    def test_lines_it_does_not_understand(self):
        hc = _hc()
        since = NOW - timedelta(hours=2)
        lines = [
            '', 'garbage', 'Dec 15 11:59:00 nekoweather haproxy[1]: 9.9.9.9:1 [x] xray_in a/b 1/1/1 0 CD',
            line(1, stamp='2026-12-15T11:59:00'),                  # no offset: unknown time
            line(1, sent='lots'),                                   # stamped, bytes unreadable
            line(1).replace(' xray_in ', ' '),                      # no frontend field
            NOW.strftime('%Y-%m-%dT%H:%M:%S.000000+00:00') + ' nekoweather haproxy[1]: Loading success.',
        ]
        data, zero, stamped = hc.parse_front_log(lines, since)
        assert (data, zero) == (0, 0) and stamped == 2
        assert hc.parse_front_log([], since) == (0, 0, 0)
        assert hc.parse_front_log(None, since) == (0, 0, 0)

    def test_a_stamp_in_another_zone_is_read_as_utc(self):
        hc = _hc()
        t = NOW + timedelta(hours=7) - timedelta(minutes=30)       # Tomsk time, 30 min ago
        stamp = t.strftime('%Y-%m-%dT%H:%M:%S.000000+07:00')
        assert hc.parse_front_log([line(0, stamp=stamp)], NOW - timedelta(minutes=60)) == (0, 1, 1)
        assert hc.parse_front_log([line(0, stamp=stamp)], NOW - timedelta(minutes=20)) == (0, 0, 1)


class TestCollector:

    def test_the_rotated_log_and_the_current_one(self, tmp_path):
        hc = _hc()
        old, cur = tmp_path / 'haproxy.log.1', tmp_path / 'haproxy.log'
        old.write_text('\n'.join([line(100, sent='0'), line(90, sent='7')]) + '\n')
        cur.write_text('\n'.join([line(30, sent='0'), line(10, sent='0')]) + '\n')
        got = hc.collect_entry_front(paths=(str(old), str(cur)), now=NOW)
        assert got == {'window_min': 120, 'data': 1, 'zero': 3}
        assert hc.FRONT_LOGS == ('/var/log/haproxy.log.1', '/var/log/haproxy.log')
        assert hc.FRONT_NAMES == ('xray_in', 'wait_https') and hc.FRONT_WINDOW_MIN == 120

    def test_only_the_tail_is_read_and_a_cut_line_is_not_counted(self, tmp_path):
        hc = _hc()
        cur = tmp_path / 'haproxy.log'
        body = [line(5, sent='0') for _ in range(50)]
        cur.write_text('\n'.join(body) + '\n')
        size = len(body[0]) + 1
        got = hc.collect_entry_front(paths=(str(cur),), now=NOW, tail_bytes=size * 10 + 5)
        # ten whole lines and a piece of one more: the piece has no stamp
        assert got == {'window_min': 120, 'data': 0, 'zero': 10}

    def test_a_missing_rotated_log_is_fine(self, tmp_path):
        hc = _hc()
        cur = tmp_path / 'haproxy.log'
        cur.write_text(line(1, sent='0') + '\n')
        got = hc.collect_entry_front(paths=(str(tmp_path / 'none.1'), str(cur)), now=NOW)
        assert got == {'window_min': 120, 'data': 0, 'zero': 1}

    def test_nothing_readable_is_not_looked(self, tmp_path):
        hc = _hc()
        assert hc.collect_entry_front(paths=(str(tmp_path / 'a'), str(tmp_path / 'b')), now=NOW) is None

    def test_a_log_whose_stamps_it_cannot_read_is_not_looked(self, tmp_path):
        hc = _hc()
        cur = tmp_path / 'haproxy.log'
        cur.write_text('Dec 15 11:59:00 nekoweather haproxy[1]: 9.9.9.9:1 [x] xray_in a/b 1/1/1 0 CD 1 1\n')
        assert hc.collect_entry_front(paths=(str(cur),), now=NOW) is None

    def test_an_empty_log_is_a_quiet_hour(self, tmp_path):
        hc = _hc()
        cur = tmp_path / 'haproxy.log'
        cur.write_text('')
        assert hc.collect_entry_front(paths=(str(cur),), now=NOW) == {
            'window_min': 120, 'data': 0, 'zero': 0}

    def test_layer_b_carries_it(self, monkeypatch):
        hc = _hc()

        def fake_run(argv, timeout, stdin=None):
            if argv[:2] == ['systemctl', 'is-active']:
                return 0, 'active\n', ''
            if argv[:2] == ['docker', 'inspect']:
                return 0, 'running\n', ''
            if argv[:2] == ['iptables', '-t']:
                return 0, '-P PREROUTING ACCEPT\n', ''
            raise AssertionError(argv)
        monkeypatch.setattr(hc, '_run', fake_run)
        monkeypatch.setattr(hc, 'collect_ssh_relay', lambda: {'port': None, 'state': None})
        monkeypatch.setattr(hc, 'collect_entry_tunnels', lambda: [])
        seen = {'window_min': 120, 'data': 0, 'zero': 40}
        monkeypatch.setattr(hc, 'collect_entry_front', lambda: seen)
        b = hc.collect_layer_b()
        assert b['ok'] is True and b['front'] is seen

        def broken():
            raise RuntimeError('log rotated under us')
        monkeypatch.setattr(hc, 'collect_entry_front', broken)
        b = hc.collect_layer_b()
        assert b['ok'] is True and b['front'] is None


def front(data, zero):
    return {'front': {'window_min': 120, 'data': data, 'zero': zero}}


class TestVerdict:

    def test_not_looked_keeps_the_key(self):
        hc = _hc()
        assert hc.FRONT_KEY == 'entry_front:silent'
        for b in ({}, {'front': None}, {'front': 'x'}, {'front': {'data': None, 'zero': 3}},
                  {'front': {'data': 0, 'zero': '20'}}, {'front': {'data': -1, 'zero': 20}},
                  {'front': {'data': True, 'zero': 20}}):
            assert hc.entry_front_verdict(b) == ([], ['entry_front:silent']), b

    def test_a_normal_day_says_nothing(self):
        hc = _hc()
        # 10.12–14.12: about 4,000 with data a day, one or two empty
        assert hc.entry_front_verdict(front(350, 1)) == ([], [])
        assert hc.entry_front_verdict(front(0, 0)) == ([], [])     # a quiet night

    def test_the_threshold(self):
        hc = _hc()
        assert (hc.FRONT_SILENT_MIN, hc.FRONT_DATA_SHARE) == (15, 0.05)
        assert hc.entry_front_verdict(front(0, 14)) == ([], [])
        found, unjudged = hc.entry_front_verdict(front(0, 15))
        assert unjudged == [] and [f['key'] for f in found] == ['entry_front:silent']
        # fewer than 5 % with data: 1 of 21 pages, 1 of 20 does not
        assert hc.entry_front_verdict(front(1, 20))[0]
        assert hc.entry_front_verdict(front(1, 19)) == ([], [])
        assert hc.entry_front_verdict(front(50, 400)) == ([], [])   # degraded, not silent

    def test_the_morning_of_2026_12_15(self):
        hc = _hc()
        # 10:00–12:00 UTC: 1 with data and 22 empty, then 107 empty
        found, _ = hc.entry_front_verdict(front(1, 129))
        f = found[0]
        assert (f['key'], f['layer'], f['severity']) == ('entry_front:silent', 'b', 'critical')
        assert 'за 120 мин 129 подключений снаружи на :8443 без единого байта ответа' in f['title']
        assert 'с данными 1' in f['title'] and '§80' in f['title']
        assert f['next'] == hc.FRONT_NEXT and 'entry_new_address.md' in f['next']


class TestReport:

    def _layers(self, front_seen, b_ok=True):
        b = {'ok': b_ok, 'services': {'shadow-tls': 'active', 'haproxy': 'active'},
             'containers': {}, 'nat_prerouting': [],
             'ssh_relay': {'port': None, 'state': None}, 'tunnels': [], 'front': front_seen}
        return {'a': {'ok': False}, 'b': b, 'c': {'ok': False}}

    def test_findings_and_unjudged_while_layer_b_looked(self):
        hc = _hc()
        silent = {'window_min': 120, 'data': 0, 'zero': 300}
        assert 'entry_front:silent' in [f['key'] for f in hc.findings_for(self._layers(silent))]
        assert 'entry_front:silent' not in hc.unjudged_for(self._layers(silent))
        assert 'entry_front:silent' in hc.unjudged_for(self._layers(None))
        assert 'entry_front:silent' not in [f['key'] for f in hc.findings_for(self._layers(None))]
        # layer B could not look at all: the bot keeps B's keys by itself
        assert 'entry_front:silent' not in [f['key'] for f in hc.findings_for(self._layers(silent, b_ok=False))]
        assert 'entry_front:silent' not in hc.unjudged_for(self._layers(None, b_ok=False))

    def test_the_human_report_lists_it(self):
        hc = _hc()
        report = hc.assess(self._layers({'window_min': 120, 'data': 0, 'zero': 300}))
        assert 'entry_front:silent: entry: за 120 мин 300 подключений' in hc.render_human(report)


class TestTheBot:

    SILENT = {'key': 'entry_front:silent', 'severity': 'critical', 'layer': 'b',
              'title': 'entry: за 120 мин 300 подключений снаружи на :8443 без единого байта ответа',
              'next': 'docs/runbooks/entry_new_address.md'}

    def test_it_reaches_telegram(self, tmp_path):
        from .test_adviser import _manager, _report, _texts
        db = Database(str(tmp_path / 'bot.db'))
        mgr = _manager(db)
        _report(db, findings=[self.SILENT])
        mgr.run_once()
        assert mgr._state['healthcheck:entry_front:silent'].open
        assert any('300 подключений снаружи на :8443' in t for t in _texts(mgr))

    def test_kept_while_entry_could_not_look(self, tmp_path):
        from bot.services.alert_manager import RECOVERY_TICKS
        from .test_adviser import _judged, _manager, _report, _texts
        db = Database(str(tmp_path / 'bot.db'))
        mgr = _manager(db)
        _report(db, findings=[self.SILENT])
        mgr.run_once()
        no_entry = {'a': 'ok', 'b': 'FAILED: iptables: timed out', 'c': 'ok'}
        _report(db, minutes_ago=0, findings=[], layers=no_entry)
        for _ in range(RECOVERY_TICKS + 1):
            mgr.run_once()
        assert not any('Восстановилось' in t for t in _texts(mgr))
        assert mgr._state['healthcheck:entry_front:silent'].open
        assert not _judged(db, 'healthcheck:entry_front:silent')
        no_exit = {'a': 'ok', 'b': 'ok', 'c': 'FAILED: ssh: timed out'}
        _report(db, minutes_ago=0, findings=[], layers=no_exit)
        assert _judged(db, 'healthcheck:entry_front:silent')
