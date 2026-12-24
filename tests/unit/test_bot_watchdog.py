"""scripts/bot_watchdog.py — the bot's watchdog on DE (IMPROVEMENT_PLAN G8
step 1; AGENTS.md §83; docs/flows/11-monitoring-dpi.md, parts 9 and 10).

What is pinned here, with the bot and Telegram replaced by fakes (the real
bot listener is in tests/integration/test_bot_watchdog_stand.py):
  * the verdict: «the bot is alive, one path is down» is not «nothing
    answers», and a bot that says Telegram stopped answering it is mute;
  * a verdict is said once, after it held for two runs in a row (three for
    a recovery); runs far apart are not in a row; nothing repeats;
  * the state is a file: a restart neither loses an open incident nor
    raises it again;
  * a message Telegram did not take changes nothing, and a run says only
    what it sees itself: this host's own network loss raises no alarm;
  * the settings (token, chat, topic) come from the bot over the pinned
    path alone, the key in a header; root's manual file wins;
  * the token reaches no log line and no reason; the pinned certificate is
    the only trust anchor of its path; proxy variables are ignored.
"""

import http.server
import importlib.util
import json
import logging
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'bot_watchdog.py'

_spec = importlib.util.spec_from_file_location('bot_watchdog', SCRIPT)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)

# Not a real token: the shape of one, and a marker a leak would show.
TOKEN = '123456789:TEST-watchdog-token-MARKER-not-a-real-one'
KEY = 'ab' * 32
T0 = 1_766_570_400.0            # 2025-12-24 10:00:00 UTC
MIN = 60.0

OK = {'ok': True, 'reason': '', 'version': '0fe4ad8', 'tg_age': None}


def fail(reason='HTTP 522: Cloudflare не достучался до exit'):
    return {'ok': False, 'reason': reason, 'version': None, 'tg_age': None}


def alive(age=None):
    return {**OK, 'tg_age': age}


def paths_doc(**over):
    doc = {'paths': [
        {'name': 'exit', 'label': 'через exit', 'url': 'https://sub.example.test:2096/health'},
        {'name': 'de', 'label': 'через туннель DE', 'url': 'https://127.0.0.1:18448/health',
         'kind': 'tunnel', 'tls_name': 'entry-hop.invalid', 'ca_file': '/nonexistent/pin.pem',
         'settings': True},
    ]}
    doc.update(over)
    return doc


class Box:
    """One watchdog on a tmp dir: scripted answers per path, a fake Telegram
    that records what it was sent, and a clock the test moves."""

    def __init__(self, tmp_path, settings=True):
        self.dir = tmp_path
        self.state_dir = tmp_path / 'state'
        self.state_dir.mkdir()
        self.now = T0
        self.answers = {'exit': dict(OK), 'de': dict(OK)}
        self.sent = []
        self.telegram = 'ok'          # 'ok' | 'refuse' | 'offline'
        self.bot = None               # the settings the bot would hand out
        self.asked = []
        self.key_file = tmp_path / 'key'
        self.manual = tmp_path / 'manual-settings.json'
        if settings:
            self.put_settings(version=1)
            # the hello of that version was said long ago
            self.write_state({**wd.fresh_state(), 'hello_version': 1})

    def cfg(self):
        """A new process reads its config again."""
        cfg = wd.parse_config(paths_doc(state_dir=str(self.state_dir),
                                        key_file=str(self.key_file),
                                        manual_settings=str(self.manual)))
        return cfg

    def put_settings(self, **over):
        doc = {'version': 1, 'chat_id': -1001234567890, 'thread_id': 77, 'token': TOKEN}
        doc.update(over)
        (self.state_dir / 'settings.json').write_text(json.dumps(doc))

    def state(self):
        return json.loads((self.state_dir / 'state.json').read_text())

    def write_state(self, state):
        (self.state_dir / 'state.json').write_text(json.dumps(state))

    def _probe(self, path, now=None):
        return dict(self.answers[path['name']])

    def _post(self, end, target, **kw):
        if self.telegram == 'offline':
            raise TimeoutError('timed out')
        payload = json.loads(kw['body'])
        if self.telegram == 'refuse':
            return 403, json.dumps({'ok': False, 'description': 'Forbidden: bot is not a '
                                    'member of the supergroup chat'}).encode()
        self.sent.append({'target': target, **payload})
        return 200, b'{"ok": true, "result": {}}'

    def _get(self, path, target, **kw):
        self.asked.append((path['name'], target, dict(kw.get('headers') or {})))
        if self.bot is None:
            return 404, b''
        return 200, json.dumps(self.bot).encode()

    def run(self, minutes=1, **answers):
        """One run ``minutes`` after the last, with these answers."""
        self.answers.update(answers)
        self.now += minutes * MIN
        rc = wd.run_once(self.cfg(), self.now, probe_one=self._probe, get=self._get,
                         post=self._post)
        assert rc == 0
        return self

    def texts(self):
        return [m['text'] for m in self.sent]


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


# ---------------------------------------------------------------- the config

class TestConfig:

    def test_a_config_as_the_installer_writes_it(self):
        cfg = wd.parse_config(paths_doc())
        exit_, de = cfg['paths']
        assert (exit_['name'], exit_['kind'], exit_['host'], exit_['port'], exit_['target']) == (
            'exit', 'public', 'sub.example.test', 2096, '/health')
        assert (de['kind'], de['tls_name'], de['settings']) == ('tunnel', 'entry-hop.invalid', True)
        assert (de['host'], de['port'], de['scheme']) == ('127.0.0.1', 18448, 'https')
        assert cfg['telegram_api'] == {'scheme': 'https', 'host': 'api.telegram.org',
                                       'port': 443, 'target': '/'}

    def test_the_label_defaults_to_the_name(self):
        cfg = wd.parse_config({'paths': [{'name': 'exit', 'url': 'https://a.test/health'}]})
        assert cfg['paths'][0]['label'] == 'exit'

    @pytest.mark.parametrize('doc, said', [
        ([], 'not an object'),
        ({'paths': []}, 'a list of 1..4'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/'}] * 5}, 'a list of 1..4'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/'}], 'pahts': 1}, 'unknown keys'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/', 'tlsname': 'x'}]}, 'unknown keys'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/'},
                    {'name': 'a', 'url': 'https://b.test/'}]}, 'unique'),
        ({'paths': [{'name': 'Exit', 'url': 'https://a.test/'}]}, 'unique'),
        ({'paths': [{'name': 'a', 'url': 'ftp://a.test/'}]}, 'not a plain http(s) URL'),
        ({'paths': [{'name': 'a', 'url': 'https://user:pw@a.test/'}]}, 'not a plain http(s) URL'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test:port/'}]}, 'not a URL'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/', 'kind': 'vpn'}]}, 'kind'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/', 'label': 'two\nlines'}]}, 'label'),
        ({'paths': [{'name': 'a', 'url': 'http://127.0.0.1/', 'ca_file': '/x.pem'}]},
         'only with an https url'),
        ({'paths': [{'name': 'a', 'url': 'https://a.test/'}], 'state_dir': 'relative'},
         'an absolute path'),
    ])
    def test_a_typo_is_refused(self, doc, said):
        with pytest.raises(wd.ConfigError, match=said.replace('(', r'\(').replace(')', r'\)')):
            wd.parse_config(doc)

    @pytest.mark.parametrize('url', ['http://sub.example.test/health', 'http://10.0.0.1:8080/',
                                     'http://127.0.0.1.evil.test/', 'http://127.evil.test/'])
    def test_plain_http_goes_to_loopback_only(self, url):
        with pytest.raises(wd.ConfigError, match='plain http to another host'):
            wd.parse_config({'paths': [{'name': 'a', 'url': url}]})
        with pytest.raises(wd.ConfigError, match='plain http to another host'):
            wd.parse_config(paths_doc(telegram_api=url))

    @pytest.mark.parametrize('url', ['http://127.0.0.1:8080/health', 'http://localhost/health',
                                     'http://[::1]:8080/health'])
    def test_plain_http_to_loopback_is_allowed(self, url):
        assert wd.parse_config({'paths': [{'name': 'a', 'url': url}]})['paths'][0]['scheme'] == 'http'

    def test_the_settings_never_ride_a_public_chain(self):
        # through Cloudflare the key and the token would be read in the middle
        with pytest.raises(wd.ConfigError, match='only over a pinned path'):
            wd.parse_config({'paths': [{'name': 'exit', 'url': 'https://sub.example.test/health',
                                        'settings': True}]})
        doc = paths_doc()
        doc['paths'][0].update(settings=True, ca_file='/x.pem')
        with pytest.raises(wd.ConfigError, match='at most one'):
            wd.parse_config(doc)

    def test_the_units_directories_are_the_defaults(self, tmp_path, monkeypatch):
        conf = tmp_path / 'config.json'
        conf.write_text(json.dumps(paths_doc()))
        monkeypatch.setenv('CREDENTIALS_DIRECTORY', '/run/credentials/unit')
        monkeypatch.setenv('STATE_DIRECTORY', '/var/lib/one:/var/lib/two')
        cfg = wd.load_config(str(conf))
        assert cfg['state_dir'] == '/var/lib/one'
        assert cfg['key_file'] == '/run/credentials/unit/key'
        assert cfg['manual_settings'] == '/run/credentials/unit/manual-settings'

    def test_by_hand_root_reads_the_files_next_to_the_config(self, tmp_path, monkeypatch):
        conf = tmp_path / 'config.json'
        conf.write_text(json.dumps(paths_doc()))
        monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
        monkeypatch.delenv('STATE_DIRECTORY', raising=False)
        cfg = wd.load_config(str(conf))
        assert cfg['state_dir'] == '/var/lib/nekovpn-bot-watchdog'
        assert cfg['key_file'] == str(tmp_path / 'key')
        assert cfg['manual_settings'] == str(tmp_path / 'manual-settings.json')

    def test_what_the_config_names_wins(self, tmp_path, monkeypatch):
        conf = tmp_path / 'config.json'
        conf.write_text(json.dumps(paths_doc(state_dir='/a', key_file='/b', manual_settings='/c')))
        monkeypatch.setenv('CREDENTIALS_DIRECTORY', '/run/credentials/unit')
        monkeypatch.setenv('STATE_DIRECTORY', '/var/lib/one')
        cfg = wd.load_config(str(conf))
        assert (cfg['state_dir'], cfg['key_file'], cfg['manual_settings']) == ('/a', '/b', '/c')

    def test_a_missing_or_broken_file_is_a_config_error(self, tmp_path):
        with pytest.raises(wd.ConfigError):
            wd.load_config(str(tmp_path / 'none.json'))
        (tmp_path / 'bad.json').write_text('{not json')
        with pytest.raises(wd.ConfigError, match='not JSON'):
            wd.load_config(str(tmp_path / 'bad.json'))


# ------------------------------------------------------- one answer, one path

class TestReadHealth:

    def body(self, **over):
        doc = {'status': 'healthy', 'service': 'vpn-bot', 'database': 'connected',
               'version': '0fe4ad8'}
        doc.update(over)
        return json.dumps(doc).encode()

    def test_the_bots_answer_today(self):
        assert wd.read_health(200, self.body()) == OK

    def test_the_telegram_field(self):
        assert wd.read_health(200, self.body(telegram={'ok_age_s': 12.5}))['tg_age'] == 12.5
        assert wd.read_health(200, self.body(telegram={'ok_age_s': 0}))['tg_age'] == 0.0

    @pytest.mark.parametrize('telegram', [None, 'down', {}, {'ok_age_s': None},
                                          {'ok_age_s': '600'}, {'ok_age_s': True},
                                          {'ok_age_s': -5}, {'ok_age_s': float('inf')}])
    def test_an_age_that_is_not_one_is_no_age(self, telegram):
        raw = self.body(telegram=telegram).replace(b'Infinity', b'1e999')
        assert wd.read_health(200, raw) == OK

    def test_the_version_is_the_sha_of_the_deploy_stamp(self):
        # scripts/deploy_to_entry.sh writes "<sha> <time>" into bot/version.txt
        stamp = '0fe4ad8 2026-12-23T12:00:00Z'
        assert wd.read_health(200, self.body(version=stamp))['version'] == '0fe4ad8'
        assert wd.read_health(200, self.body(version='0fe4ad8-dirty x'))['version'] == '0fe4ad8-dirty'
        assert wd.read_health(200, self.body(version='dev'))['version'] == 'dev'

    def test_a_version_that_is_not_one_is_dropped(self):
        for odd in ('<b>x</b>', 7, '', '   ', 'x' * 41, None):
            assert wd.read_health(200, self.body(version=odd))['version'] is None

    def test_the_bot_saying_unhealthy_is_not_an_answer(self):
        a = wd.read_health(503, json.dumps({'status': 'unhealthy', 'error': 'x'}).encode())
        assert a == fail('бот отвечает «unhealthy» (HTTP 503)')
        assert not wd.read_health(200, self.body(status='starting'))['ok']
        # and the word alone is not enough: an error status with a kind body
        assert wd.read_health(503, self.body()) == fail('бот отвечает «healthy» (HTTP 503)')
        assert wd.read_health(200, self.body(status='<b>'))['reason'] == 'бот отвечает «?» (HTTP 200)'

    @pytest.mark.parametrize('status, kind, said', [
        (522, 'public', 'HTTP 522: Cloudflare не достучался до exit'),
        (521, 'public', 'HTTP 521: Cloudflare не достучался до exit'),
        (502, 'public', 'HTTP 502: exit жив, до бота не достучался'),
        (504, 'public', 'HTTP 504: exit жив, до бота не достучался'),
        (404, 'public', 'HTTP 404'),
        (502, 'tunnel', 'HTTP 502'),
    ])
    def test_a_proxys_error_page_names_who_gave_up(self, status, kind, said):
        assert wd.read_health(status, b'<html>error</html>', kind) == fail(said)

    def test_200_with_something_else_is_not_health(self):
        for body in (b'<html>welcome</html>', b'[]', b'{"status": 1}', b'\xff\xfe',
                     b'{"status": "healthy", "pad": "' + b'x' * wd.MAX_BODY + b'"}'):
            assert wd.read_health(200, body) == fail('ответ не похож на /health')


class TestWhy:

    @pytest.mark.parametrize('exc, public, tunnel', [
        (socket.gaierror(-2, 'Name or service not known'), 'имя не находится', 'имя не находится'),
        (ssl.SSLCertVerificationError('certificate verify failed'), 'сертификат не тот',
         'сертификат не тот'),
        (TimeoutError('timed out'), 'таймаут', 'таймаут: порт туннеля открыт, ответа нет'),
        (ConnectionRefusedError(111, 'Connection refused'), 'порт закрыт',
         'порт закрыт: туннель не поднят'),
        (ConnectionResetError(104, 'reset'), 'соединение оборвано',
         'соединение оборвано: порт туннеля открыт, порт бота за ним закрыт'),
        (ssl.SSLEOFError('EOF occurred in violation of protocol'), 'соединение оборвано',
         'соединение оборвано: порт туннеля открыт, порт бота за ним закрыт'),
        (ssl.SSLError('wrong version number'), 'ошибка TLS', 'ошибка TLS'),
        (OSError(101, 'Network is unreachable'), 'нет связи: Network is unreachable',
         'нет связи: Network is unreachable'),
        (ValueError('boom'), 'ошибка: ValueError', 'ошибка: ValueError'),
    ])
    def test_each_failure_in_the_owners_words(self, exc, public, tunnel):
        assert wd.why(exc, 'public') == public
        assert wd.why(exc, 'tunnel') == tunnel


# ------------------------------------------------------------- the verdict

class TestVerdict:

    def test_every_path_answers(self):
        assert wd.verdict({'exit': alive(), 'de': alive()}) == 'ok'

    def test_alive_with_one_path_down_names_the_path(self):
        assert wd.verdict({'exit': fail(), 'de': alive()}) == 'partial:exit'
        assert wd.verdict({'exit': alive(), 'de': fail()}) == 'partial:de'

    def test_nothing_answers(self):
        assert wd.verdict({'exit': fail(), 'de': fail()}) == 'down'

    def test_the_bot_alive_but_mute(self):
        assert wd.verdict({'exit': alive(600), 'de': alive(601)}) == 'mute:'
        assert wd.verdict({'exit': fail(), 'de': alive(wd.MUTE_AFTER_S)}) == 'mute:exit'

    def test_not_mute_below_the_threshold_or_while_any_path_says_fresh(self):
        assert wd.verdict({'exit': alive(wd.MUTE_AFTER_S - 1), 'de': alive(5)}) == 'ok'
        # two answers a moment apart: the fresher one is the truth
        assert wd.verdict({'exit': alive(600), 'de': alive(2)}) == 'ok'

    def test_a_bot_without_the_field_is_never_mute(self):
        assert wd.verdict({'exit': alive(None), 'de': alive(None)}) == 'ok'
        assert wd.verdict({'exit': fail(), 'de': alive(None)}) == 'partial:exit'

    def test_three_paths(self):
        assert wd.verdict({'a': fail(), 'b': alive(), 'c': fail()}) == 'partial:a,c'


class TestStreak:

    def feed(self, state, now, **answers):
        return wd.advance(state, answers, now)

    def test_a_failure_is_due_on_its_second_run_in_a_row(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail(), de=alive())
        assert wd.due(s) is None
        self.feed(s, T0 + MIN, exit=fail(), de=alive())
        assert wd.due(s) == 'partial:exit'

    def test_a_recovery_takes_three(self):
        s = wd.fresh_state()
        s['announced'] = {'key': 'down', 'ts': T0, 'incident_since': T0}
        for i in range(2):
            self.feed(s, T0 + i * MIN, exit=alive(), de=alive())
            assert wd.due(s) is None
        self.feed(s, T0 + 2 * MIN, exit=alive(), de=alive())
        assert wd.due(s) == 'ok'

    def test_what_was_already_said_is_never_due(self):
        s = wd.fresh_state()
        for i in range(10):
            self.feed(s, T0 + i * MIN, exit=alive(), de=alive())
            assert wd.due(s) is None

    def test_a_blip_starts_the_count_again(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail(), de=alive())
        self.feed(s, T0 + MIN, exit=alive(), de=alive())
        self.feed(s, T0 + 2 * MIN, exit=fail(), de=alive())
        assert s['candidate']['runs'] == 1 and wd.due(s) is None

    def test_another_path_failing_is_another_verdict(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail(), de=alive())
        self.feed(s, T0 + MIN, exit=alive(), de=fail())
        assert s['candidate'] == {'key': 'partial:de', 'runs': 1, 'first_ts': T0 + MIN,
                                  'last_ts': T0 + MIN}

    def test_two_failures_hours_apart_are_not_two_in_a_row(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail(), de=fail())
        self.feed(s, T0 + 2 * 3600, exit=fail(), de=fail())
        assert s['candidate']['runs'] == 1 and wd.due(s) is None
        self.feed(s, T0 + 2 * 3600 + wd.STREAK_GAP_S, exit=fail(), de=fail())
        assert wd.due(s) == 'down'              # the gap itself is still in a row

    def test_a_clock_that_went_back_starts_the_count_again(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail(), de=fail())
        self.feed(s, T0 - 30, exit=fail(), de=fail())
        assert s['candidate']['runs'] == 1

    def test_each_path_remembers_since_when(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=fail('HTTP 522'), de=alive())
        self.feed(s, T0 + MIN, exit=fail('таймаут'), de=alive())
        assert s['paths']['exit'] == {'ok': False, 'since': T0, 'reason': 'таймаут',
                                      'version': None}
        self.feed(s, T0 + 2 * MIN, exit=alive(), de=alive())
        assert s['paths']['exit']['since'] == T0 + 2 * MIN
        assert s['paths']['de']['since'] == T0

    def test_a_path_gone_from_the_config_is_gone_from_the_state(self):
        s = wd.fresh_state()
        self.feed(s, T0, exit=alive(), de=alive())
        wd.advance(s, {'de': alive()}, T0 + MIN)
        assert list(s['paths']) == ['de']


class TestWords:

    def test_the_clock_is_utc_with_the_date_on_another_day(self):
        assert wd.clock(T0 + 5 * MIN, T0 + 3600) == '10:05 UTC'
        assert wd.clock(T0, T0 + 24 * 3600) == '24.12 10:00 UTC'
        # the minutes just after midnight read the evening with its date
        assert wd.clock(T0 + 13 * 3600 + 50 * MIN, T0 + 14 * 3600 + 5 * MIN) == '24.12 23:50 UTC'

    @pytest.mark.parametrize('seconds, said', [
        (0, 'меньше минуты'), (59, 'меньше минуты'), (60, '1 мин'), (37 * 60, '37 мин'),
        (3600, '1 ч 00 мин'), (2 * 3600 + 5 * 60, '2 ч 05 мин'), (14 * 3600 + 49 * 60, '14 ч 49 мин'),
        (27 * 3600, '1 д 3 ч'), (-5, 'меньше минуты'),
    ])
    def test_how_long_it_lasted(self, seconds, said):
        assert wd.lasted(seconds) == said


# ---------------------------------------------------------------- whole runs

class TestRuns:

    def test_all_is_well_and_nothing_is_said(self, box):
        for _ in range(5):
            box.run()
        assert box.sent == []
        assert box.state()['candidate']['key'] == 'ok'

    def test_nothing_answers_is_said_once_then_the_recovery(self, box):
        box.run(exit=fail(), de=fail('порт закрыт: туннель не поднят'))
        assert box.sent == []                       # one run is not a verdict
        box.run()
        assert len(box.sent) == 1
        text = box.sent[0]['text']
        assert text.splitlines() == [
            '🔴 Бот не отвечает ни по одному пути.',
            '• через exit: не отвечает с 10:01 UTC — HTTP 522: Cloudflare не достучался до exit',
            '• через туннель DE: не отвечает с 10:01 UTC — порт закрыт: туннель не поднят',
        ]
        for _ in range(40):                         # no repeat: not a minute later, not ever
            box.run()
        assert len(box.sent) == 1
        box.run(exit=dict(OK), de=dict(OK)).run()
        assert len(box.sent) == 1                   # two good runs are not a recovery yet
        box.run()
        assert box.texts()[1].splitlines() == [
            '✅ Бот снова отвечает по всем путям. Сбой длился 42 мин.',
            '• через exit: отвечает',
            '• через туннель DE: отвечает',
        ]
        for _ in range(10):
            box.run()
        assert len(box.sent) == 2

    def test_alive_with_one_path_down_reads_differently(self, box):
        box.run(exit=fail()).run()
        assert box.texts() == ['\n'.join([
            '🟡 Бот жив, но один путь к нему лежит.',
            '• через exit: не отвечает с 10:01 UTC — HTTP 522: Cloudflare не достучался до exit',
            '• через туннель DE: отвечает',
        ])]

    def test_every_change_of_the_verdict_is_one_message(self, box):
        box.run(exit=fail()).run()                              # exit goes
        box.run(de=fail('таймаут')).run()                       # then DE's tunnel too
        box.run(de=dict(OK)).run()                              # the tunnel is back
        box.run(exit=dict(OK)).run().run()                      # and exit
        heads = [t.splitlines()[0] for t in box.texts()]
        assert heads == [
            '🟡 Бот жив, но один путь к нему лежит.',
            '🔴 Бот не отвечает ни по одному пути.',
            '🟡 Бот снова отвечает, но один путь к нему ещё лежит.',
            '✅ Бот снова отвечает по всем путям. Сбой длился 6 мин.',
        ]
        # the path that never came back keeps the minute it went
        assert '• через exit: не отвечает с 10:01 UTC' in box.texts()[2]

    def test_the_bot_alive_but_mute(self, box):
        box.run(exit=alive(400), de=alive(401)).run()
        assert box.texts()[0].splitlines() == [
            '🟠 Бот отвечает, но до Telegram не доходит уже 6 мин. '
            'Его тревоги сейчас не приходят.',
            '• через exit: отвечает',
            '• через туннель DE: отвечает',
        ]
        box.run(exit=alive(3), de=alive(3)).run().run()
        assert box.texts()[1].startswith(
            '✅ Бот снова доходит до Telegram и отвечает по всем путям. Сбой длился 2 мин.')

    def test_mute_with_a_path_down_and_the_way_out_of_it(self, box):
        box.run(exit=fail(), de=alive(900)).run()
        assert box.texts()[0].splitlines()[:2] == [
            '🟠 Бот отвечает, но до Telegram не доходит уже 15 мин. '
            'Его тревоги сейчас не приходят.',
            '• через exit: не отвечает с 10:01 UTC — HTTP 522: Cloudflare не достучался до exit',
        ]
        # Telegram is back for the bot, the path is not: said as it is
        box.run(de=alive(4)).run()
        assert box.texts()[1].splitlines()[0] == (
            '🟡 Бот снова доходит до Telegram, но один путь к нему лежит.')
        box.run(exit=fail(), de=fail()).run()
        assert box.texts()[2].splitlines()[0] == '🔴 Бот не отвечает ни по одному пути.'

    def test_three_paths_two_down(self, tmp_path):
        state = wd.fresh_state()
        paths = wd.parse_config({'paths': [
            {'name': n, 'label': f'путь {n}', 'url': f'https://{n}.test/health'}
            for n in ('a', 'b', 'c')]})['paths']
        answers = {'a': fail('таймаут'), 'b': alive(), 'c': fail('таймаут')}
        key = wd.advance(state, answers, T0)
        assert wd.compose(state, key, paths, T0).splitlines() == [
            '🟡 Бот жив, но 2 пути к нему лежат.',
            '• путь a: не отвечает с 10:00 UTC — таймаут',
            '• путь b: отвечает',
            '• путь c: не отвечает с 10:00 UTC — таймаут',
        ]

    def test_it_goes_to_the_topic_with_the_watchdog_bots_token(self, box):
        box.run(exit=fail(), de=fail()).run()
        sent = box.sent[0]
        assert sent['target'] == f'/bot{TOKEN}/sendMessage'
        assert (sent['chat_id'], sent['message_thread_id']) == (-1001234567890, 77)
        assert sent['link_preview_options'] == {'is_disabled': True}

    def test_a_group_without_topics_gets_no_thread(self, box):
        box.put_settings(thread_id=None)
        box.run(exit=fail(), de=fail()).run()
        assert 'message_thread_id' not in box.sent[0]

    def test_a_reboot_neither_loses_the_incident_nor_raises_it_again(self, box):
        box.run(exit=fail(), de=fail()).run()
        assert len(box.sent) == 1
        # DE reboots: every run below is a new process on the same state
        # file, and the first one comes ten minutes later
        box.run(minutes=10)
        for _ in range(5):
            box.run()
        assert len(box.sent) == 1
        box.run(exit=dict(OK), de=dict(OK)).run().run()
        assert box.texts()[1].startswith('✅ Бот снова отвечает по всем путям. Сбой длился 17 мин.')

    def test_a_reboot_in_the_middle_of_a_count_starts_it_again(self, box):
        box.run(exit=fail(), de=fail())
        box.run(minutes=10)                        # not in a row with the run before
        assert box.sent == []
        box.run()
        assert len(box.sent) == 1

    def test_a_message_telegram_did_not_take_is_said_on_the_next_run(self, box):
        box.telegram = 'refuse'
        box.run(exit=fail(), de=fail()).run().run()
        assert box.sent == [] and box.state()['announced']['key'] == 'ok'
        box.telegram = 'ok'
        box.run()
        assert len(box.sent) == 1 and box.state()['announced']['key'] == 'down'
        assert '• через exit: не отвечает с 10:01 UTC' in box.sent[0]['text']

    def test_this_hosts_own_network_loss_raises_nothing(self, box):
        # DE without a network: nothing answers, and Telegram does not either
        box.telegram = 'offline'
        box.run(exit=fail('нет связи: Network is unreachable'),
                de=fail('нет связи: Network is unreachable'))
        for _ in range(6):
            box.run()
        # the network is back, and the bot was fine all along
        box.telegram = 'ok'
        box.run(exit=dict(OK), de=dict(OK))
        for _ in range(6):
            box.run()
        assert box.sent == []
        assert box.state()['announced'] == {'key': 'ok', 'ts': 0, 'incident_since': None}

    def test_only_what_this_run_saw_is_ever_said(self, box):
        # a failure nobody was told of, then another verdict: the first one
        # is not said late
        box.telegram = 'offline'
        box.run(exit=fail(), de=fail()).run().run()
        box.telegram = 'ok'
        box.run(de=dict(OK))                        # the first run of «one path down»
        assert box.sent == []
        box.run()
        assert [t.splitlines()[0] for t in box.texts()] == [
            '🟡 Бот жив, но один путь к нему лежит.']

    def test_a_damaged_state_file_starts_fresh(self, box):
        box.run(exit=fail(), de=fail()).run()
        (box.state_dir / 'state.json').write_text('{"v": 1, "paths": ')
        box.run().run()
        assert len(box.sent) == 3                  # the hello again, then the incident again
        assert box.state()['announced']['key'] == 'down'

    def test_a_state_of_another_version_starts_fresh(self, box):
        box.write_state({'v': 99, 'announced': 'down'})
        box.run()
        assert box.state()['v'] == wd.STATE_VERSION
        # the same shape under another version number is still not ours
        box.write_state({**wd.fresh_state(), 'v': wd.STATE_VERSION + 1, 'hello_version': 1,
                         'announced': {'key': 'down', 'ts': T0, 'incident_since': T0}})
        box.run().run().run()
        assert box.state()['announced'] == {'key': 'ok', 'ts': 0, 'incident_since': None}
        assert [t.splitlines()[0] for t in box.texts()] == [
            '🛡 Сторож бота подключён: пишу с DE в этот топик.'] * 2

    def test_the_state_is_private_and_written_whole(self, box):
        box.run()
        path = box.state_dir / 'state.json'
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert sorted(p.name for p in box.state_dir.iterdir()) == ['settings.json', 'state.json']

    def test_no_state_directory_is_an_error_not_a_guess(self, tmp_path):
        cfg = wd.parse_config(paths_doc(state_dir=str(tmp_path / 'missing')))
        assert wd.run_once(cfg, T0, probe_one=lambda p, now=None: dict(OK)) == 2


class TestNoSettingsYet:

    def test_without_a_token_it_counts_and_says_nothing(self, tmp_path, caplog):
        box = Box(tmp_path, settings=False)
        with caplog.at_level(logging.WARNING, logger='bot-watchdog'):
            box.run(exit=fail(), de=fail()).run().run()
        assert box.sent == []
        assert 'nothing to say it with' in caplog.text
        assert box.state()['announced']['key'] == 'ok'

    def test_once_the_token_is_there_it_says_what_it_sees_then(self, tmp_path):
        box = Box(tmp_path, settings=False)
        box.run(exit=fail(), de=fail()).run().run()
        box.put_settings(version=1)
        box.run()
        assert [t.splitlines()[0] for t in box.texts()] == [
            '🛡 Сторож бота подключён: пишу с DE в этот топик.',
            '🔴 Бот не отвечает ни по одному пути.',
        ]

    def test_the_hello_is_said_once_per_version(self, tmp_path):
        box = Box(tmp_path, settings=False)
        box.put_settings(version=3)
        box.run().run().run()
        assert box.texts() == ['\n'.join([
            '🛡 Сторож бота подключён: пишу с DE в этот топик.',
            '• через exit: отвечает, версия 0fe4ad8',
            '• через туннель DE: отвечает, версия 0fe4ad8',
        ])]
        box.put_settings(version=4, thread_id=5)
        box.run().run()
        assert len(box.sent) == 2 and box.sent[1]['message_thread_id'] == 5

    def test_a_hello_telegram_did_not_take_is_tried_again(self, tmp_path):
        box = Box(tmp_path, settings=False)
        box.put_settings(version=1)
        box.telegram = 'refuse'
        box.run()
        assert box.state()['hello_version'] is None
        box.telegram = 'ok'
        box.run()
        assert len(box.sent) == 1 and box.state()['hello_version'] == 1


# ----------------------------------------------- the settings from the bot

class TestSettingsFromTheBot:

    @pytest.fixture
    def fresh(self, tmp_path):
        box = Box(tmp_path, settings=False)
        box.key_file.write_text(KEY + '\n')
        return box

    def test_it_asks_over_the_pinned_path_with_the_key_in_a_header(self, fresh):
        fresh.run()
        assert fresh.asked == [('de', '/api/watchdog/settings?have=0',
                                {'Authorization': f'NekoWatchdog {KEY}',
                                 'Cache-Control': 'no-store'})]

    def test_new_settings_are_written_here_and_named_back(self, fresh):
        fresh.bot = {'version': 2, 'chat_id': -100777, 'thread_id': 9, 'token': TOKEN}
        fresh.run()
        path = fresh.state_dir / 'settings.json'
        assert json.loads(path.read_text()) == {'version': 2, 'chat_id': -100777,
                                                'thread_id': 9, 'token': TOKEN}
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        # the same run names the version it now holds: the bot forgets the token
        assert [a[1] for a in fresh.asked] == ['/api/watchdog/settings?have=0',
                                               '/api/watchdog/settings?have=2']
        # and the hello goes out with what just arrived
        assert fresh.sent[0]['chat_id'] == -100777 and fresh.sent[0]['message_thread_id'] == 9
        fresh.run()
        assert fresh.asked[-1][1] == '/api/watchdog/settings?have=2' and len(fresh.asked) == 3

    def test_a_new_topic_keeps_the_token_it_has(self, fresh):
        fresh.put_settings(version=2)
        fresh.bot = {'version': 3, 'chat_id': -1001234567890, 'thread_id': 500}
        fresh.run()
        assert json.loads((fresh.state_dir / 'settings.json').read_text()) == {
            'version': 3, 'chat_id': -1001234567890, 'thread_id': 500, 'token': TOKEN}

    def test_the_same_version_writes_nothing(self, fresh):
        fresh.put_settings(version=2)
        before = (fresh.state_dir / 'settings.json').stat().st_mtime_ns
        fresh.bot = {'version': 2, 'chat_id': -1, 'thread_id': 1, 'token': TOKEN}
        fresh.run()
        assert (fresh.state_dir / 'settings.json').stat().st_mtime_ns == before
        assert len(fresh.asked) == 1

    @pytest.mark.parametrize('bot', [
        {'version': 2},                                             # no chat
        {'version': 2, 'chat_id': 'x', 'token': TOKEN},
        {'version': 2, 'chat_id': -1, 'token': 'not-a-token'},
        {'version': 2, 'chat_id': -1, 'thread_id': 'x', 'token': TOKEN},
        {'version': True, 'chat_id': -1, 'token': TOKEN},
        {'chat_id': -1, 'token': TOKEN},
        ['not', 'an', 'object'],
    ])
    def test_an_answer_that_is_not_settings_is_not_kept(self, fresh, bot):
        fresh.bot = bot
        fresh.run()
        assert not (fresh.state_dir / 'settings.json').exists()
        assert len(fresh.asked) == 1            # and nothing is named back

    def test_settings_without_a_token_yet_are_kept_and_nothing_is_said(self, fresh):
        fresh.bot = {'version': 1, 'chat_id': -100777, 'thread_id': None}
        fresh.run(exit=fail(), de=dict(OK)).run().run()
        assert json.loads((fresh.state_dir / 'settings.json').read_text())['token'] is None
        assert fresh.sent == []

    def test_a_bot_that_does_not_know_the_route_is_quiet(self, fresh, caplog):
        with caplog.at_level(logging.INFO, logger='bot-watchdog'):
            fresh.run()                                             # the fake answers 404
        assert caplog.text == ''

    def test_a_refused_key_says_what_to_do(self, fresh, caplog):
        fresh._get = lambda path, target, **kw: (403, b'')
        with caplog.at_level(logging.WARNING, logger='bot-watchdog'):
            fresh.run()
        assert 'refused the watchdog\'s key' in caplog.text and KEY not in caplog.text

    def test_not_asked_while_that_path_does_not_answer(self, fresh):
        fresh.run(de=fail('порт закрыт: туннель не поднят'))
        assert fresh.asked == []

    def test_not_asked_without_a_key(self, fresh):
        fresh.key_file.unlink()
        fresh.run()
        fresh.key_file.write_text('not a key\n')
        fresh.run()
        assert fresh.asked == []

    def test_roots_manual_file_wins_and_the_bot_is_not_asked(self, fresh):
        fresh.put_settings(version=5, thread_id=1)
        fresh.manual.write_text(json.dumps({'chat_id': -100999, 'thread_id': 2, 'token': TOKEN}))
        fresh.bot = {'version': 9, 'chat_id': -1, 'thread_id': 3, 'token': TOKEN}
        fresh.run()
        assert fresh.asked == []
        assert (fresh.sent[0]['chat_id'], fresh.sent[0]['message_thread_id']) == (-100999, 2)

    def test_a_manual_file_without_a_token_does_not_win(self, fresh):
        fresh.put_settings(version=5)
        fresh.manual.write_text(json.dumps({'chat_id': -100999, 'thread_id': 2}))
        fresh.run()
        assert fresh.sent[0]['chat_id'] == -1001234567890
        assert fresh.asked != []                 # and the bot is still asked

    def test_an_empty_manual_file_is_no_settings(self, fresh, caplog):
        fresh.manual.write_text('{}')
        fresh.put_settings(version=1)
        with caplog.at_level(logging.WARNING, logger='bot-watchdog'):
            fresh.run()
        assert fresh.sent[0]['chat_id'] == -1001234567890
        assert caplog.text == ''

    @pytest.mark.parametrize('manual', [
        '{"chat_id": -100999, "token": "too-short"}', '{"token": "' + TOKEN + '"}', '[1, 2]',
        '{"chat_id": "x", "token": "' + TOKEN + '"}',
    ])
    def test_a_manual_file_that_is_not_settings_is_said_and_ignored(self, fresh, caplog, manual):
        fresh.manual.write_text(manual)
        fresh.put_settings(version=1)
        with caplog.at_level(logging.WARNING, logger='bot-watchdog'):
            fresh.run()
        assert 'manual settings file is not usable' in caplog.text
        assert 'MARKER' not in caplog.text
        assert fresh.sent[0]['chat_id'] == -1001234567890

    def test_the_fingerprint_is_the_sha256_of_the_key(self):
        import hashlib
        assert wd.fingerprint(KEY) == hashlib.sha256(KEY.encode()).hexdigest()
        assert wd.fingerprint(KEY) != KEY


class TestTheTokenStaysOutOfSight:

    def test_no_log_line_and_no_state_carries_it(self, tmp_path, caplog):
        box = Box(tmp_path)
        box.key_file.write_text(KEY + '\n')
        with caplog.at_level(logging.DEBUG):
            box.run(exit=fail(), de=fail()).run()
            box.telegram = 'refuse'
            box.run(exit=dict(OK), de=dict(OK)).run().run()
            box.telegram = 'offline'
            box.run()
        assert TOKEN not in caplog.text and 'MARKER' not in caplog.text
        assert KEY not in caplog.text
        assert 'MARKER' not in (box.state_dir / 'state.json').read_text()

    def test_telegrams_own_words_are_logged_without_it(self, tmp_path):
        box = Box(tmp_path)

        def post(end, target, **kw):
            return 401, json.dumps({'ok': False, 'description':
                                    f'Unauthorized: token {TOKEN} was revoked'}).encode()
        taken, why_not = wd.send(box.cfg()['telegram_api'],
                                 {'chat_id': 1, 'thread_id': None, 'token': TOKEN}, 'x', post)
        assert (taken, why_not) == (False, 'Telegram HTTP 401: Unauthorized: token [token] '
                                           'was revoked')

    def test_a_long_description_cannot_keep_half_of_it(self, tmp_path):
        # cut first and replace after, and the cut could fall inside the token
        box = Box(tmp_path)
        for pad in range(150, 201, 7):
            def post(end, target, pad=pad, **kw):
                return 400, json.dumps({'ok': False,
                                        'description': 'x' * pad + TOKEN + ' tail'}).encode()
            _taken, why_not = wd.send(box.cfg()['telegram_api'],
                                      {'chat_id': 1, 'thread_id': None, 'token': TOKEN}, 'x', post)
            assert 'TEST-watchdog' not in why_not and TOKEN[:12] not in why_not, pad

    def test_a_refusal_is_reported_with_telegrams_reason(self, tmp_path):
        box = Box(tmp_path)
        box.telegram = 'refuse'
        taken, why_not = wd.send(box.cfg()['telegram_api'],
                                 {'chat_id': 1, 'thread_id': None, 'token': TOKEN}, 'x', box._post)
        assert (taken, why_not) == (False, 'Telegram HTTP 403: Forbidden: bot is not a member '
                                           'of the supergroup chat')

    def test_200_without_ok_true_is_not_taken(self, tmp_path):
        box = Box(tmp_path)
        for body in (b'{"ok": false}', b'not json', b'{"ok": "true"}', b'[]'):
            taken, _ = wd.send(box.cfg()['telegram_api'],
                               {'chat_id': 1, 'thread_id': None, 'token': TOKEN}, 'x',
                               lambda *a, **kw: (200, body))
            assert taken is False


# ------------------------------------------------- real sockets on loopback

class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def _answer(self):
        length = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(length) if length else b''
        self.server.seen.append((self.command, self.path, dict(self.headers), body))
        status, payload = self.server.reply(self)
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


class Loopback:
    """A real HTTP(S) server on 127.0.0.1, port 0."""

    def __init__(self, reply=None, tls_dir=None):
        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        self.httpd.seen = self.seen = []
        self.httpd.reply = reply or (lambda h: (200, json.dumps(
            {'status': 'healthy', 'version': 'abc1234'}).encode()))
        if tls_dir:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(os.path.join(tls_dir, 'cert.pem'), os.path.join(tls_dir, 'key.pem'))
            self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


@pytest.fixture
def loopback():
    made = []

    def make(*args, **kw):
        made.append(Loopback(*args, **kw))
        return made[-1]
    yield make
    for s in made:
        s.close()


@pytest.fixture(scope='module')
def pins(tmp_path_factory):
    """Two hop certificates as the bot makes them (entry-hop.invalid)."""
    from bot.services import hop_tls
    root = tmp_path_factory.mktemp('pins')
    good, other = root / 'good', root / 'other'
    hop_tls.generate(str(good), '203.0.113.20')
    hop_tls.generate(str(other), '203.0.113.20')
    return good, other


def one_path(url, **over):
    return wd.parse_config({'paths': [{'name': 'p', 'url': url, **over}]})['paths'][0]


class TestOnTheWire:

    def test_a_plain_loopback_path(self, loopback):
        srv = loopback()
        a = wd.probe(one_path(f'http://127.0.0.1:{srv.port}/health', kind='tunnel'))
        assert a == {'ok': True, 'reason': '', 'version': 'abc1234', 'tg_age': None}
        method, path, headers, _ = srv.seen[0]
        assert (method, path) == ('GET', '/health')
        assert headers['User-Agent'] == 'nekovpn-bot-watchdog/1'

    def test_a_public_path_never_takes_a_cached_answer(self, loopback):
        srv = loopback()
        wd.probe(one_path(f'http://127.0.0.1:{srv.port}/health'), now=T0)
        wd.probe(one_path(f'http://127.0.0.1:{srv.port}/health?x=1'), now=T0 + 60)
        assert [s[1] for s in srv.seen] == [f'/health?_={int(T0)}', f'/health?x=1&_={int(T0) + 60}']
        assert srv.seen[0][2]['Cache-Control'] == 'no-cache'

    def test_the_hop_by_its_name_through_a_loopback_port(self, loopback, pins):
        good, _other = pins
        srv = loopback(tls_dir=str(good))
        path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                        tls_name='entry-hop.invalid', ca_file=str(good / 'cert.pem'))
        assert wd.probe(path)['ok'] is True
        assert srv.seen[0][1] == '/health'

    def test_another_certificate_gets_nothing(self, loopback, pins):
        good, other = pins
        srv = loopback(tls_dir=str(good))
        path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                        tls_name='entry-hop.invalid', ca_file=str(other / 'cert.pem'))
        assert wd.probe(path) == fail('сертификат не тот')
        assert srv.seen == []                   # refused before a byte of HTTP

    def test_a_pin_this_host_lost_is_said_as_that(self, loopback, pins, tmp_path):
        good, _other = pins
        srv = loopback(tls_dir=str(good))
        junk = tmp_path / 'junk.pem'
        junk.write_text('not a certificate\n')
        for pin in (tmp_path / 'missing.pem', junk):
            path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                            tls_name='entry-hop.invalid', ca_file=str(pin))
            assert wd.probe(path) == fail('закреплённый сертификат на DE не читается')
        assert srv.seen == []

    def test_the_name_is_checked_not_only_the_certificate(self, loopback, pins):
        good, _other = pins
        srv = loopback(tls_dir=str(good))
        path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                        tls_name='another.invalid', ca_file=str(good / 'cert.pem'))
        assert wd.probe(path) == fail('сертификат не тот')
        # and without a name the address dialled must be on it: 127.0.0.1 is not
        path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                        ca_file=str(good / 'cert.pem'))
        assert wd.probe(path) == fail('сертификат не тот')
        assert srv.seen == []

    def test_the_pin_is_the_only_trust_anchor(self, loopback, pins, monkeypatch):
        good, _other = pins
        srv = loopback(tls_dir=str(good))

        def system_cas(*a, **kw):
            raise AssertionError('the system CAs were trusted')
        monkeypatch.setattr(wd.ssl, 'create_default_context', system_cas)
        path = one_path(f'https://127.0.0.1:{srv.port}/health', kind='tunnel',
                        tls_name='entry-hop.invalid', ca_file=str(good / 'cert.pem'))
        assert wd.probe(path)['ok'] is True

    def test_a_public_path_trusts_the_systems_cas_and_not_our_pin(self, loopback, pins):
        good, _other = pins
        srv = loopback(tls_dir=str(good))
        assert wd.probe(one_path(f'https://127.0.0.1:{srv.port}/health')) == fail('сертификат не тот')
        assert srv.seen == []

    def test_proxy_variables_are_ignored(self, loopback, monkeypatch):
        srv = loopback()
        dead = socket.socket()
        dead.bind(('127.0.0.1', 0))             # bound, never listening: a proxy would fail
        for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy', 'ALL_PROXY'):
            monkeypatch.setenv(name, f'http://127.0.0.1:{dead.getsockname()[1]}')
        try:
            assert wd.probe(one_path(f'http://127.0.0.1:{srv.port}/health'))['ok'] is True
        finally:
            dead.close()

    def test_a_closed_port_on_a_tunnel_path_is_the_tunnel(self):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        a = wd.probe(one_path(f'http://127.0.0.1:{port}/health', kind='tunnel'))
        assert a == fail('порт закрыт: туннель не поднят')

    def test_a_port_that_accepts_and_says_nothing(self, monkeypatch):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            s.listen(1)
            port = s.getsockname()[1]
            path = one_path(f'http://127.0.0.1:{port}/health', kind='tunnel')
            a = wd.probe(path, get=lambda *a, **kw: wd.fetch(*a, **{**kw, 'timeout': 0.3}))
        assert a == fail('таймаут: порт туннеля открыт, ответа нет')

    def test_a_path_slower_than_the_run_did_not_answer(self):
        release = threading.Event()

        def slow(path, now=None):
            release.wait(5)
            return dict(OK)
        paths = wd.parse_config(paths_doc())['paths']
        answers = wd.probe_all(paths, lambda p, now=None: slow(p) if p['name'] == 'de' else dict(OK),
                               deadline=0.2)
        release.set()
        assert answers == {'exit': OK, 'de': fail('не ответил за 0 с')}

    def test_a_call_has_a_wall_clock_limit_of_its_own(self):
        # a server that drips one byte per socket timeout never trips it
        release = threading.Event()

        def drip(*args, **kw):
            release.wait(5)
            return 200, b'{"ok": true}'
        with pytest.raises(TimeoutError, match='no answer in 0.2 s'):
            wd.bounded(0.2, drip)
        release.set()
        assert wd.bounded(1, lambda: 7) == 7
        with pytest.raises(ConnectionRefusedError):
            wd.bounded(1, lambda: (_ for _ in ()).throw(ConnectionRefusedError(111, 'x')))

    def test_a_telegram_that_hangs_is_not_delivered_and_does_not_hold_the_run(self, tmp_path,
                                                                           monkeypatch):
        box = Box(tmp_path)
        release = threading.Event()
        monkeypatch.setattr(wd, 'SEND_DEADLINE_S', 0.2)

        def hang(end, target, **kw):
            release.wait(5)
            return 200, b'{"ok": true}'
        box._post = hang
        box.run(exit=fail(), de=fail()).run()
        release.set()
        state = box.state()
        assert state['announced']['key'] == 'ok'            # nothing was taken
        assert state['candidate'] == {'key': 'down', 'runs': 2, 'first_ts': T0 + MIN,
                                      'last_ts': T0 + 2 * MIN}

    def test_what_a_run_saw_is_stored_before_it_speaks(self, tmp_path):
        # the unit kills a run that outlives its limit: the streak must be
        # on disk by then
        box = Box(tmp_path)
        seen = []

        def post(end, target, **kw):
            seen.append(box.state()['candidate'])
            return 200, b'{"ok": true}'
        box._post = post
        box.run(exit=fail(), de=fail()).run()
        assert seen == [{'key': 'down', 'runs': 2, 'first_ts': T0 + MIN, 'last_ts': T0 + 2 * MIN}]

    def test_a_probe_that_crashes_is_a_failed_path_not_a_failed_run(self):
        def boom(path, now=None):
            raise RuntimeError('MARKER')
        answers = wd.probe_all(wd.parse_config(paths_doc())['paths'], boom)
        assert answers == {'exit': fail('ошибка: RuntimeError'), 'de': fail('ошибка: RuntimeError')}

    def test_send_posts_json_to_the_bot_api(self, loopback):
        srv = loopback(reply=lambda h: (200, b'{"ok": true, "result": {"message_id": 1}}'))
        api = wd.parse_config(paths_doc(telegram_api=f'http://127.0.0.1:{srv.port}'))['telegram_api']
        taken, why_not = wd.send(api, {'chat_id': -100777, 'thread_id': 9, 'token': TOKEN},
                                 'строка\nвторая')
        assert (taken, why_not) == (True, '')
        method, path, headers, body = srv.seen[0]
        assert (method, path) == ('POST', f'/bot{TOKEN}/sendMessage')
        assert headers['Content-Type'] == 'application/json'
        assert json.loads(body) == {'chat_id': -100777, 'message_thread_id': 9,
                                    'text': 'строка\nвторая',
                                    'link_preview_options': {'is_disabled': True}}

    def test_settings_asked_for_real(self, loopback, tmp_path):
        srv = loopback(reply=lambda h: (200, json.dumps(
            {'version': 4, 'chat_id': -100777, 'thread_id': None, 'token': TOKEN}).encode()))
        (tmp_path / 'state').mkdir()
        cfg = wd.parse_config({'paths': [{'name': 'de', 'kind': 'tunnel', 'settings': True,
                                          'url': f'http://127.0.0.1:{srv.port}/health'}],
                               'state_dir': str(tmp_path / 'state')})
        new, note = wd.pull_settings(cfg, None, KEY)
        assert note == 'new' and new['version'] == 4 and new['token'] == TOKEN
        assert [(s[0], s[1]) for s in srv.seen] == [('GET', '/api/watchdog/settings?have=0'),
                                                    ('GET', '/api/watchdog/settings?have=4')]
        assert all(s[2]['Authorization'] == f'NekoWatchdog {KEY}' for s in srv.seen)
        assert all(KEY not in s[1] for s in srv.seen)


# --------------------------------------------------- as the unit runs it

def run_cli(*args, env=None, timeout=60):
    return subprocess.run([sys.executable, '-I', str(SCRIPT), *args], capture_output=True,
                          text=True, timeout=timeout, env=env)


class TestAsTheUnitRunsIt:
    """``python3 -I``: no site-packages, no PYTHON* variables, the script's
    own directory not on the path."""

    @pytest.fixture
    def conf(self, tmp_path, loopback):
        bot = loopback()
        api = loopback(reply=lambda h: (200, b'{"ok": true}'))
        (tmp_path / 'state').mkdir()
        (tmp_path / 'key').write_text(KEY + '\n')
        doc = {'paths': [{'name': 'de', 'label': 'через туннель DE', 'kind': 'tunnel',
                          'url': f'http://127.0.0.1:{bot.port}/health'}],
               'state_dir': str(tmp_path / 'state'), 'key_file': str(tmp_path / 'key'),
               'manual_settings': str(tmp_path / 'manual.json'),
               'telegram_api': f'http://127.0.0.1:{api.port}'}
        path = tmp_path / 'config.json'
        path.write_text(json.dumps(doc))
        return path, bot, api

    def test_check_config(self, conf):
        r = run_cli('check-config', '--config', str(conf[0]))
        assert (r.returncode, r.stdout.strip()) == (0, 'ok: 1 paths (de)')

    def test_a_bad_config_is_exit_2_with_the_reason(self, tmp_path):
        bad = tmp_path / 'config.json'
        bad.write_text(json.dumps({'paths': [{'name': 'a', 'url': 'http://example.test/'}]}))
        r = run_cli('run', '--config', str(bad))
        assert r.returncode == 2 and 'plain http to another host' in r.stderr
        assert run_cli('run', '--config', str(tmp_path / 'none.json')).returncode == 2

    def test_fingerprint_prints_the_hash_never_the_key(self, conf):
        r = run_cli('fingerprint', '--config', str(conf[0]))
        assert r.returncode == 0 and r.stdout.strip() == wd.fingerprint(KEY)
        assert KEY not in r.stdout + r.stderr

    def test_check_looks_and_changes_nothing(self, conf):
        path, bot, api = conf
        r = run_cli('check', '--config', str(path))
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == ['de (через туннель DE): отвечает, версия abc1234',
                                         'вердикт: ok']
        assert not (path.parent / 'state' / 'state.json').exists() and api.seen == []

    def test_check_is_exit_1_when_a_path_is_down(self, conf, tmp_path):
        path, bot, _api = conf
        bot.close()
        r = run_cli('check', '--config', str(path))
        assert r.returncode == 1
        assert 'не отвечает — порт закрыт: туннель не поднят' in r.stdout
        assert 'вердикт: down' in r.stdout

    def test_run_writes_its_state_and_says_hello_once(self, conf):
        path, _bot, api = conf
        (path.parent / 'state' / 'settings.json').write_text(json.dumps(
            {'version': 1, 'chat_id': -100777, 'thread_id': 9, 'token': TOKEN}))
        for _ in range(2):
            r = run_cli('run', '--config', str(path))
            assert r.returncode == 0, r.stderr
            assert TOKEN not in r.stdout + r.stderr
        state = json.loads((path.parent / 'state' / 'state.json').read_text())
        assert state['candidate']['key'] == 'ok' and state['candidate']['runs'] == 2
        assert [json.loads(s[3])['text'].splitlines()[0] for s in api.seen] == [
            '🛡 Сторож бота подключён: пишу с DE в этот топик.']

    def test_say_test(self, conf):
        path, _bot, api = conf
        r = run_cli('say-test', '--config', str(path))
        assert r.returncode == 1 and 'no token and topic here yet' in r.stderr
        (path.parent / 'manual.json').write_text(json.dumps(
            {'chat_id': -100777, 'thread_id': None, 'token': TOKEN}))
        r = run_cli('say-test', '--config', str(path))
        assert (r.returncode, r.stdout.strip()) == (0, 'delivered')
        assert json.loads(api.seen[0][3])['text'] == (
            '🛡 Сторож бота: проверка связи с DE (настройки: manual).')

    def test_clear_manual_empties_the_file_and_never_removes_it(self, conf):
        # the unit loads it as a credential: without the file it does not start
        path, _bot, _api = conf
        manual = path.parent / 'manual.json'
        manual.write_text(json.dumps({'chat_id': -100777, 'thread_id': None, 'token': TOKEN}))
        r = run_cli('clear-manual', '--config', str(path))
        assert r.returncode == 0, r.stderr
        assert json.loads(manual.read_text()) == {}
        assert stat.S_IMODE(manual.stat().st_mode) == 0o600
        assert run_cli('say-test', '--config', str(path)).returncode == 1

    def test_an_unknown_command_and_a_config_without_a_value(self, conf):
        assert run_cli('reboot', '--config', str(conf[0])).returncode == 2
        assert run_cli('run', '--config').returncode == 2

    def test_the_default_config_is_the_units(self):
        assert wd.DEFAULT_CONFIG == '/etc/nekovpn-bot-watchdog/config.json'

    def test_it_imports_nothing_outside_the_standard_library(self):
        import ast
        tree = ast.parse(SCRIPT.read_text(encoding='utf-8'))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split('.')[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or '').split('.')[0])
        assert names <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)
