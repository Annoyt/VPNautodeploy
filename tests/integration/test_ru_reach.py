"""The healthcheck's look from Russia (IMPROVEMENT_PLAN G6, the check point
outside our servers; AGENTS.md §80).

The probes run on entry and stayed green while entry's address was filtered
from Russia (2026-12-15 on). Globalping's probes in Russia see what a user
sees: on 2026-12-17 and 12-19 all 12 of them timed out in the TLS handshake
to radar:8443 while DE answered all 12. With RU_REACH_TARGETS in the bot's
.env, every run asks 6 of them for an HTTPS HEAD to each target and pages
``entry_ru:<host>:<port>`` when two thirds or more time out.

Level 2: the healthcheck loaded by its path; Globalping replaced by a fake
that answers in the API's shapes (results as read on 2026-12-19); the real
pager over real sqlite for the bot's side. No network.
"""

import importlib.util
from pathlib import Path

import pytest

from bot.core.database import Database

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

REPO = Path(__file__).resolve().parents[2]
RADAR = ('radar.nekoweather.xyz', 8443, '/health')

OK = {'status': 'finished', 'statusCode': 200, 'rawOutput': 'HTTP/1.1 200\n'}
TLS_TIMEOUT = {'status': 'failed', 'statusCode': None,
               'rawOutput': 'Request timed out during the TLS handshake.'}
CONNECT_TIMEOUT = {'status': 'failed', 'rawOutput': 'Request timed out while trying to connect.'}
SLOW = {'status': 'failed', 'rawOutput': 'Request timed out while waiting for the first response byte.'}
ALERT = {'status': 'failed', 'rawOutput': '0093CCB0E0740000:error:0A000438:SSL routines:ssl3_read_bytes:tlsv1 alert'}
RUNNING = {'status': 'in-progress'}


def _hc():
    path = REPO / 'scripts' / 'protocol_healthcheck.py'
    spec = importlib.util.spec_from_file_location('protocol_healthcheck_ru', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def measurement(*results, status='finished'):
    return {'id': 'm1', 'status': status,
            'results': [{'probe': {'country': 'RU', 'asn': 9123}, 'result': r} for r in results]}


class FakeGlobalping:
    """POST starts a measurement; each GET returns the next of ``polls``."""

    def __init__(self, polls, fail_post=False):
        self.polls = list(polls)
        self.fail_post = fail_post
        self.calls = []

    def __call__(self, url, body=None, timeout=20):
        self.calls.append((url, body))
        if body is not None:
            if self.fail_post:
                raise OSError('429 Too Many Requests')
            return {'id': f'm{len(self.calls)}', 'probesCount': 6}
        return self.polls.pop(0)


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, s):
        self.t += s

    def __call__(self):
        return self.t


class TestTargets:

    def test_the_setting_is_parsed_strictly(self):
        hc = _hc()
        assert hc.parse_ru_targets('radar.nekoweather.xyz:8443/health, 212.60.153.208:443') == [
            ('radar.nekoweather.xyz', 8443, '/health'), ('212.60.153.208', 443, '/')]
        assert hc.parse_ru_targets('') == [] and hc.parse_ru_targets(None) == []
        # no port, a bad port, a scheme, spaces inside, a query, a second line
        assert hc.parse_ru_targets('radar.nekoweather.xyz,host:0,host:70000,https://h:443,'
                                   'a b:1,h:443/?x=1,h:443\nevil:1') == []
        assert hc.parse_ru_targets('RADAR.nekoweather.xyz:8443,radar.nekoweather.xyz:8443') == [
            ('radar.nekoweather.xyz', 8443, '/')]
        assert hc.RU_REACH_MAX == 3
        assert len(hc.parse_ru_targets('a.b:1,a.b:2,a.b:3,a.b:4')) == 3

    def test_the_key(self):
        hc = _hc()
        assert hc.ru_reach_key(RADAR) == 'entry_ru:radar.nekoweather.xyz:8443'

    def test_the_env_carries_them(self, tmp_path, monkeypatch):
        hc = _hc()
        env = tmp_path / '.env'
        env.write_text('SUB_PUBLIC_URL=https://radar.nekoweather.xyz:8443\n'
                       'RU_REACH_TARGETS=radar.nekoweather.xyz:8443/health\n')
        monkeypatch.setattr(hc, 'BOT_ENV', str(env))
        got = hc.collect_env()
        assert got['ok'] is True and got['ru_reach'] == [RADAR]
        env.write_text('SUB_PUBLIC_URL=https://radar.nekoweather.xyz:8443\n')
        assert hc.collect_env()['ru_reach'] == []


class TestSummary:

    def test_answered_blocked_and_neither(self):
        hc = _hc()
        got = hc.summarize_ru_reach(measurement(OK, TLS_TIMEOUT, CONNECT_TIMEOUT, SLOW, ALERT, RUNNING))
        assert got == {'probes': 5, 'answered': 1, 'blocked': 2, 'broken': 0, 'status': None}

    def test_the_mornings_of_2026_12_17_and_19(self):
        hc = _hc()
        assert hc.summarize_ru_reach(measurement(*[TLS_TIMEOUT] * 6)) == {
            'probes': 6, 'answered': 0, 'blocked': 6, 'broken': 0, 'status': None}
        # DE the same minute: every probe got an answer
        assert hc.summarize_ru_reach(measurement(*[OK] * 6)) == {
            'probes': 6, 'answered': 6, 'blocked': 0, 'broken': 0, 'status': None}

    @pytest.mark.parametrize('code', [200, 301, 404, 499])
    def test_a_status_the_bot_or_its_web_server_gives_is_an_answer(self, code):
        hc = _hc()
        got = hc.summarize_ru_reach(measurement(dict(OK, statusCode=code)))
        assert (got['answered'], got['broken'], got['status']) == (1, 0, None)

    @pytest.mark.parametrize('code', [500, 502, 522, 526, 530])
    def test_a_fronts_error_is_not_an_answer(self, code):
        """Until 2026-12-24 a 522 (Cloudflare: the server behind it is dead)
        read as "answered", so a dead mirror said nothing."""
        hc = _hc()
        got = hc.summarize_ru_reach(measurement(dict(OK, statusCode=code)))
        assert (got['answered'], got['blocked'], got['broken'], got['status']) == (0, 0, 1, code)

    def test_the_error_seen_most_is_named(self):
        hc = _hc()
        got = hc.summarize_ru_reach(measurement(*[dict(OK, statusCode=c)
                                                  for c in (502, 522, 522, 526, 526, 522)]))
        assert (got['broken'], got['status']) == (6, 522)

    def test_junk(self):
        hc = _hc()
        nothing = {'probes': 0, 'answered': 0, 'blocked': 0, 'broken': 0, 'status': None}
        assert hc.summarize_ru_reach(None) == nothing
        assert hc.summarize_ru_reach({'results': [None, {}, {'result': None}]}) == nothing


class TestCollector:

    def test_one_measurement_per_target_as_a_user_would_ask(self):
        hc = _hc()
        gp = FakeGlobalping([measurement(status='in-progress'), measurement(*[TLS_TIMEOUT] * 6)])
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=gp, sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': {'probes': 6, 'answered': 0, 'blocked': 6, 'broken': 0, 'status': None}}
        url, body = gp.calls[0]
        assert url == 'https://api.globalping.io/v1/measurements'
        assert body == {'type': 'http', 'target': 'radar.nekoweather.xyz',
                        'locations': [{'country': 'RU', 'tags': ['eyeball-network'], 'limit': 6}],
                        'measurementOptions': {'protocol': 'HTTPS', 'port': 8443,
                                               'request': {'method': 'HEAD', 'path': '/health'}}}
        assert [c[0] for c in gp.calls[1:]] == ['https://api.globalping.io/v1/measurements/m1'] * 2
        assert clock.t == 2 * hc.RU_REACH_POLL_S

    def test_a_measurement_that_never_finishes_is_not_looked(self):
        hc = _hc()
        polls = [measurement(status='in-progress')] * 100
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=FakeGlobalping(polls), sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': None}
        assert hc.RU_REACH_WAIT_S <= clock.t <= hc.RU_REACH_WAIT_S + hc.RU_REACH_POLL_S

    def test_globalping_refusing_is_not_looked_and_the_next_target_still_goes(self):
        hc = _hc()
        de = ('212.60.153.208', 443, '/')

        class Mixed(FakeGlobalping):
            def __call__(self, url, body=None, timeout=20):
                if body is not None and body['target'] == 'radar.nekoweather.xyz':
                    raise OSError('429')
                return super().__call__(url, body, timeout)
        clock = Clock()
        got = hc.collect_ru_reach([RADAR, de], request=Mixed([measurement(*[OK] * 6)]),
                                  sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': None,
                       'entry_ru:212.60.153.208:443': {'probes': 6, 'answered': 6, 'blocked': 0, 'broken': 0, 'status': None}}

    def test_a_request_that_fails_is_tried_again(self):
        """2026-12-19: one in three of entry's connections to the API hung in
        the TLS handshake; the first run lost radar's measurement to one poll."""
        hc = _hc()

        class Flaky(FakeGlobalping):
            def __init__(self, polls, fail):
                super().__init__(polls)
                self.fail = list(fail)      # one flag per call: raise or answer

            def __call__(self, url, body=None, timeout=20):
                assert timeout == hc.RU_REACH_REQUEST_S
                if self.fail and self.fail.pop(0):
                    self.calls.append((url, body))
                    raise OSError('The handshake operation timed out')
                return super().__call__(url, body, timeout)
        # the start fails once, then a poll fails, then junk, then it is done
        gp = Flaky([measurement(status='in-progress'), ['junk'], measurement(*[TLS_TIMEOUT] * 6)],
                   fail=[True, False, False, True, False, False])
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=gp, sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': {'probes': 6, 'answered': 0, 'blocked': 6, 'broken': 0, 'status': None}}
        assert [c[1] is not None for c in gp.calls] == [True, True, False, False, False, False]
        assert hc.RU_REACH_REQUEST_S == 8 and hc.RU_REACH_WAIT_S == 60

    def test_a_start_that_never_succeeds_is_not_looked(self):
        hc = _hc()
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=FakeGlobalping([], fail_post=True),
                                  sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': None}
        assert hc.RU_REACH_WAIT_S <= clock.t <= hc.RU_REACH_WAIT_S + hc.RU_REACH_POLL_S

    @pytest.mark.parametrize('second, broken', [([OK] * 6, 0), ([dict(OK, statusCode=502)] * 6, 6)])
    def test_an_error_is_looked_at_once_more(self, second, broken):
        """A deploy restarts the bot, the six probes ask in that second, and
        each gets 502: one such look paged the owner."""
        hc = _hc()
        gp = FakeGlobalping([measurement(*[dict(OK, statusCode=502)] * 6), measurement(*second)])
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=gp, sleep=clock.sleep, clock=clock)
        assert got['entry_ru:radar.nekoweather.xyz:8443']['broken'] == broken
        assert [c[1] is not None for c in gp.calls] == [True, False, True, False]
        assert clock.t == 2 * hc.RU_REACH_POLL_S + hc.RU_REACH_AGAIN_S < hc.RU_REACH_WAIT_S

    def test_the_second_look_keeps_to_the_same_wait(self):
        hc = _hc()
        gp = FakeGlobalping([measurement(*[dict(OK, statusCode=502)] * 6)]
                            + [measurement(status='in-progress')] * 100)
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=gp, sleep=clock.sleep, clock=clock)
        assert got == {'entry_ru:radar.nekoweather.xyz:8443': None}
        assert clock.t <= hc.RU_REACH_WAIT_S + hc.RU_REACH_POLL_S

    def test_a_filtered_address_is_looked_at_once(self):
        hc = _hc()
        gp = FakeGlobalping([measurement(*[TLS_TIMEOUT] * 5, dict(OK, statusCode=502))])
        clock = Clock()
        got = hc.collect_ru_reach([RADAR], request=gp, sleep=clock.sleep, clock=clock)
        assert got['entry_ru:radar.nekoweather.xyz:8443']['blocked'] == 5 and len(gp.calls) == 2

    def test_no_targets_asks_nothing(self):
        hc = _hc()
        gp = FakeGlobalping([])
        assert hc.collect_ru_reach([], request=gp) == {} and gp.calls == []
        assert hc.collect_ru_reach(None, request=gp) == {}

    def test_collect_all_runs_it_beside_the_layers(self, monkeypatch):
        hc = _hc()
        monkeypatch.setattr(hc, 'collect_env', lambda: {'ok': True, 'ru_reach': [RADAR]})
        monkeypatch.setattr(hc, 'collect_layer_a', lambda: {'ok': True})
        monkeypatch.setattr(hc, 'collect_layer_b', lambda env: {'ok': True})
        monkeypatch.setattr(hc, 'collect_layer_c', lambda sni: {'ok': True})
        monkeypatch.setattr(hc, 'collect_hy2_fresh', lambda: {'ok': True})
        seen = {'entry_ru:radar.nekoweather.xyz:8443': {'probes': 6, 'answered': 0, 'blocked': 6, 'broken': 0, 'status': None}}
        asked = []
        monkeypatch.setattr(hc, 'collect_ru_reach', lambda targets: asked.append(targets) or seen)
        layers = hc.collect_all('www.bing.com')
        assert asked == [[RADAR]] and layers['b']['ru_reach'] is seen

        monkeypatch.setattr(hc, 'collect_env', lambda: {'ok': False, 'error': 'no .env'})
        asked.clear()
        hc.collect_all('www.bing.com')
        assert asked == [[]]                    # an unread .env names no target


def env(*targets):
    return {'ok': True, 'ru_reach': list(targets)}


def seen(probes, answered, blocked, target=RADAR, broken=0, status=None):
    return {'ru_reach': {f'entry_ru:{target[0]}:{target[1]}':
                         {'probes': probes, 'answered': answered, 'blocked': blocked,
                          'broken': broken, 'status': status}}}


class TestVerdict:

    def test_without_targets_nothing(self):
        hc = _hc()
        assert hc.ru_reach_verdict(seen(6, 0, 6), env()) == ([], [])
        assert hc.ru_reach_verdict({}, {}) == ([], [])

    def test_not_looked(self):
        hc = _hc()
        key = 'entry_ru:radar.nekoweather.xyz:8443'
        for b in ({}, {'ru_reach': None}, {'ru_reach': {key: None}}, {'ru_reach': {}},
                  seen(3, 0, 3), seen(6, 0, '6'), seen(True, 0, 6), seen(6, 0, 6, broken=None)):
            assert hc.ru_reach_verdict(b, env(RADAR)) == ([], [key]), b
        assert hc.RU_REACH_MIN_RESULTS == 4

    def test_two_thirds_page(self):
        hc = _hc()
        assert hc.ru_reach_verdict(seen(6, 3, 3), env(RADAR)) == ([], [])
        found, unjudged = hc.ru_reach_verdict(seen(6, 2, 4), env(RADAR))
        assert unjudged == [] and len(found) == 1
        f = found[0]
        assert (f['key'], f['layer'], f['severity']) == (
            'entry_ru:radar.nekoweather.xyz:8443', 'b', 'critical')
        assert f['title'] == ('из РФ не открывается radar.nekoweather.xyz:8443: TLS не завершился '
                              'у 4 из 6 проб Globalping, ответили 2 — адрес режут (§80)')
        assert f['next'] == hc.RU_REACH_NEXT
        assert hc.ru_reach_verdict(seen(4, 1, 3), env(RADAR))[0]       # 3 of 4

    def test_a_dead_server_behind_an_open_way_pages_with_its_error(self):
        hc = _hc()
        assert hc.ru_reach_verdict(seen(6, 3, 0, broken=3, status=522), env(RADAR)) == ([], [])
        [f], unjudged = hc.ru_reach_verdict(seen(6, 1, 1, broken=4, status=522), env(RADAR))
        assert unjudged == [] and f['severity'] == 'critical'
        assert f['key'] == 'entry_ru:radar.nekoweather.xyz:8443'
        assert f['title'] == ('из РФ radar.nekoweather.xyz:8443 отвечает ошибкой 522: 4 из 6 проб '
                              'Globalping, ответили 1 — дорога есть, бот за ней не отвечает (§81)')
        assert f['next'] == hc.RU_BROKEN_NEXT and 'caddy' in f['next']

    def test_half_filtered_and_half_dead_is_still_nobody_getting_through(self):
        hc = _hc()
        [f], _ = hc.ru_reach_verdict(seen(6, 2, 2, broken=2, status=502), env(RADAR))
        assert 'адрес режут' in f['title'] and f['next'] == hc.RU_REACH_NEXT

    def test_each_target_on_its_own(self):
        hc = _hc()
        de = ('212.60.153.208', 443, '/')
        b = {'ru_reach': {**seen(6, 0, 6)['ru_reach'], **seen(6, 6, 0, target=de)['ru_reach']}}
        found, unjudged = hc.ru_reach_verdict(b, env(RADAR, de))
        assert [f['key'] for f in found] == ['entry_ru:radar.nekoweather.xyz:8443'] and unjudged == []

    def test_the_report_carries_it(self):
        hc = _hc()
        layers = {'env': env(RADAR), 'a': {'ok': False}, 'c': {'ok': False},
                  'b': {'ok': True, 'services': {}, 'containers': {}, 'nat_prerouting': [],
                        'ssh_relay': {'port': None, 'state': None}, 'tunnels': [],
                        'front': {'window_min': 120, 'data': 10, 'zero': 0},
                        **seen(6, 0, 6)}}
        assert 'entry_ru:radar.nekoweather.xyz:8443' in [f['key'] for f in hc.findings_for(layers)]
        layers['b']['ru_reach'] = None
        assert 'entry_ru:radar.nekoweather.xyz:8443' in hc.unjudged_for(layers)


class TestTheBot:

    FOUND = {'key': 'entry_ru:radar.nekoweather.xyz:8443', 'severity': 'critical', 'layer': 'b',
             'title': 'из РФ не открывается radar.nekoweather.xyz:8443: TLS не завершился у 6 из 6 проб',
             'next': 'docs/runbooks/entry_new_address.md'}

    def test_it_reaches_telegram(self, tmp_path):
        from .test_adviser import _manager, _report, _texts
        db = Database(str(tmp_path / 'bot.db'))
        mgr = _manager(db)
        _report(db, findings=[self.FOUND])
        mgr.run_once()
        assert mgr._state['healthcheck:entry_ru:radar.nekoweather.xyz:8443'].open
        assert any('из РФ не открывается radar.nekoweather.xyz:8443' in t for t in _texts(mgr))
