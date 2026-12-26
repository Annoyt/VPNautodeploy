"""The site's weather from OpenWeather: Settings → «Погода для сайта», and
``GET /api/site/weather/<lat>/<lon>`` for the site on entry
(bot/services/site_weather.py; docs/flows/13-site-weather.md; AGENTS.md §90).

On a real sqlite, over real HTTP: OpenWeather is a server on a local port
that answers in the shapes of its documentation (December 2026), and the
routes are the real WebAppServer's. What is pinned:
  * the key goes to OpenWeather and nowhere else: not into an answer, an
    exception, a log line (urllib3's own included), the database;
  * One Call's ``next`` and ``prev`` links, which carry the key, never reach
    the page; nor does the name of the nearest town;
  * a new key that is not switched on yet is kept and turns on by itself; a
    working one is never replaced by one that is refused;
  * One Call stops at 900 calls a day, across restarts, and the free
    endpoints go on;
  * whatever goes wrong the page gets a plain status, never an address.
"""

import json
import logging
import os
import re
import socket
import sqlite3
import stat
import threading
import time
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qsl, quote, urlsplit

import aiohttp
import pytest
from aiohttp import web

from bot.config import secret_store
from bot.core.database import Database
from bot.core.web_server import SITE_WEATHER_MAX_WAITING, WebAppServer
from bot.services import site_weather as sw
from bot.utils.admin_token import make_admin_token
from bot.utils.token_envelope import seal

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

BOT_TOKEN = '7000000001:AAE' + 'm' * 32
# Not real keys: the shape of one.
KEY = 'c0ffee00' * 4
KEY_2 = 'facade11' * 4
ADMIN = '42'
T0 = 1_766_570_400.0                     # 2025-12-24 10:00 UTC
PLACE = ('64.1', '-21.9')
ALERT_ID = 'urn:oid:2.49.0.1.352/a b'    # as an id may look: colons, a slash, a space

LINK = 'https://api.openweathermap.org/data/4.0/onecall/timeline/1h?lat=64.1&lon=-21.9&appid={}'


def free_weather(**over):
    return {
        'coord': {'lon': -21.9, 'lat': 64.1}, 'base': 'stations', 'dt': int(T0) - 120,
        'weather': [{'id': 601, 'main': 'Snow', 'description': 'snow', 'icon': '13d'}],
        'main': {'temp': -2.4, 'feels_like': -8.1, 'temp_min': -3, 'temp_max': -2,
                 'pressure': 1009, 'humidity': 86},
        'visibility': 3400, 'wind': {'speed': 5.1, 'deg': 210, 'gust': 9.3},
        'snow': {'1h': 0.6}, 'clouds': {'all': 100},
        'sys': {'type': 2, 'id': 83, 'country': 'IS', 'sunrise': 1766575320, 'sunset': 1766590140},
        'timezone': 0, 'id': 3413829, 'name': 'Reykjavik', 'cod': 200, **over}


def free_forecast(steps):
    return {'cod': '200', 'message': 0, 'cnt': steps,
            'list': [{'dt': int(T0) + 10800 * (i + 1), 'dt_txt': '2025-12-24 12:00:00',
                      'main': {'temp': -1.0 - i, 'pressure': 1010, 'humidity': 80},
                      'weather': [{'id': 804, 'main': 'Clouds', 'description': 'x', 'icon': '04d'}],
                      'clouds': {'all': 90}, 'wind': {'speed': 4, 'deg': 200, 'gust': 7},
                      'visibility': 10000, 'pop': 0.2, 'rain': {'3h': 1.5}, 'sys': {'pod': 'd'}}
                     for i in range(steps)],
            'city': {'id': 3413829, 'name': 'Reykjavik', 'country': 'IS', 'timezone': 0}}


def one_call_record(dt, **over):
    return {'dt': dt, 'temp': -2.0, 'feels_like': -8.0, 'pressure': 1009, 'humidity': 86,
            'dew_point': -4.1, 'uvi': 0.3, 'clouds': 100, 'visibility': 3400, 'wind_speed': 5.0,
            'wind_deg': 210, 'wind_gust': 9.0, 'snow': {'1h': 0.5},
            'weather': [{'id': 601, 'main': 'Snow', 'description': 'snow', 'icon': '13d'}], **over}


class OpenWeather(ThreadingHTTPServer):
    """api.openweathermap.org on a local port. ``keys``: accepted;
    ``subscribed``: with One Call; ``say``: path -> what to answer instead,
    a list used up one by one, or one answer for every request."""

    daemon_threads = True

    def __init__(self):
        super().__init__(('127.0.0.1', 0), _Handler)
        self.keys, self.subscribed, self.say = {KEY}, set(), {}
        self.alerts = []
        self.asked = []                  # (path, params without the key, key)
        self.agents = set()
        threading.Thread(target=self.serve_forever, args=(0.01,), daemon=True).start()

    def handle_error(self, request, client_address):
        pass                             # a client that left before the end is no news

    @property
    def url(self):
        return f'http://127.0.0.1:{self.server_address[1]}'

    def paths(self):
        return [path for path, _, _ in self.asked]

    def answer(self, path, params, key):
        said = self.say.get(path)
        if isinstance(said, list):
            said = said.pop(0) if said else None
        if said is not None:
            return said
        if key not in self.keys:
            return 401, {'cod': 401, 'message': 'Invalid API key.'}
        if path == sw.WEATHER:
            return 200, free_weather()
        if path == sw.FORECAST:
            return 200, free_forecast(int(params['cnt']))
        if key not in self.subscribed:
            return 401, {'cod': 401, 'message': 'Please note that using One Call 4.0 requires a '
                                                'separate subscription.'}
        top = {'lat': 64.1, 'lon': -21.9, 'timezone': 'Atlantic/Reykjavik', 'timezone_offset': 0}
        if path == sw.ONE_CALL + 'current':
            now = one_call_record(int(T0) - 60, sunrise=1766575320, sunset=1766590140,
                                  secret=LINK.format(key))
            if self.alerts:
                now['alerts'] = list(self.alerts)
            return 200, {**top, 'data': [now]}
        if path == sw.ONE_CALL + 'timeline/1h':
            return 200, {**top, 'next': LINK.format(key), 'prev': LINK.format(key),
                         'data': [one_call_record(int(T0) + 3600 * i, pop=0.4) for i in range(20)]}
        if path.startswith(sw.ONE_CALL + 'alert/'):
            return 200, {'id': path, 'sender_name': 'Vedurstofa', 'event': '', 'start': int(T0),
                         'end': int(T0) + 7200, 'tags': ['Thunderstorm'],
                         'description': [{'language': 'EN', 'description': 'long text ' * 500}]}
        return 404, {'cod': '404', 'message': 'Internal error'}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        parts = urlsplit(self.path)
        params = dict(parse_qsl(parts.query))
        key = params.pop('appid', '')
        self.server.asked.append((parts.path, params, key))
        self.server.agents.add(self.headers['User-Agent'])
        said = self.server.answer(parts.path, params, key)
        if callable(said):
            said(self)
            return
        status, body = said
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        if status == 302:
            self.send_header('Location', self.server.url + sw.WEATHER)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def sky(monkeypatch):
    server = OpenWeather()
    monkeypatch.setattr(sw, 'API', server.url)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def site(db, clock, sky):
    return sw.SiteWeather(db, clock=clock)


def give(site, key=KEY):
    return site.apply(ADMIN, seal(site.challenge(), key.encode()))


def soon(seconds=5.0):
    return time.monotonic() + seconds


def key_file(db):
    return os.path.join(os.path.dirname(db.db_path), 'secrets', 'openweather.json')


def kept(db):
    try:
        with open(key_file(db), encoding='utf-8') as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def everything_in_the_database(db) -> str:
    conn = sqlite3.connect(db.db_path)
    try:
        return '\n'.join(repr(row) for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            for row in conn.execute(f'SELECT * FROM "{name}"'))
    finally:
        conn.close()


def audit(db):
    conn = sqlite3.connect(db.db_path)
    try:
        return conn.execute('SELECT admin_id, action, target_id, details '
                            'FROM admin_actions ORDER BY id').fetchall()
    finally:
        conn.close()


# --------------------------------------------------------------- one request

class TestAsk:

    WHERE = {'lat': '64.1', 'lon': '-21.9', 'units': 'metric'}

    def ask(self, **kw):
        kw.setdefault('deadline', soon())
        return sw.ask(sw.WEATHER, self.WHERE, KEY, **kw)

    def test_what_is_sent(self, sky, monkeypatch):
        # HTTPS_PROXY in the bot's container is its way to Telegram, not for this
        for name in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY'):
            monkeypatch.setenv(name, 'http://127.0.0.1:9')
        monkeypatch.setenv('NO_PROXY', '')
        monkeypatch.setenv('no_proxy', '')
        assert self.ask()['main']['temp'] == -2.4
        assert sky.asked == [(sw.WEATHER, self.WHERE, KEY)]
        assert sky.agents == {'cloud-kittens/1.0'}

    @pytest.mark.parametrize('status, raises', [
        (401, sw.Refused), (403, sw.Refused), (429, sw.TooMany),
        (400, sw.NoAnswer), (404, sw.NoAnswer), (302, sw.NoAnswer)])
    def test_a_word_of_openweathers_is_final(self, sky, status, raises):
        sky.say[sw.WEATHER] = (status, {'cod': status, 'message': 'x'})
        with pytest.raises(raises, match=f'^HTTP {status}$'):
            self.ask()
        assert len(sky.asked) == 1

    def test_a_server_error_is_asked_again(self, sky):
        calls = []
        sky.say[sw.WEATHER] = [(502, b'<html>'), (500, b'')]
        assert self.ask(on_call=lambda: calls.append(1))['name'] == 'Reykjavik'
        assert len(sky.asked) == 3 == len(calls)
        sky.say[sw.WEATHER] = (503, b'')
        with pytest.raises(sw.NoAnswer, match='^HTTP 503$'):
            self.ask()

    def test_a_silent_server(self, sky, monkeypatch):
        monkeypatch.setattr(sw, 'READ_S', 0.1)
        sky.say[sw.WEATHER] = lambda handler: time.sleep(0.3)
        with pytest.raises(sw.NoAnswer, match='^ReadTimeout$'):
            self.ask()
        assert len(sky.asked) == sw.ATTEMPTS

    def test_nobody_there(self, sky, monkeypatch):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))     # bound, not listening: refused
            monkeypatch.setattr(sw, 'API', f'http://127.0.0.1:{s.getsockname()[1]}')
            with pytest.raises(sw.NoAnswer, match='^ConnectionError$'):
                self.ask()

    def test_past_the_deadline_nothing_is_asked(self, sky):
        with pytest.raises(sw.NoAnswer, match='не хватило времени'):
            self.ask(deadline=time.monotonic())
        assert sky.asked == []

    def test_an_answer_that_never_ends(self, sky):
        def trickle(handler):
            handler.send_response(200)
            handler.end_headers()
            for _ in range(100):
                handler.wfile.write(b' ' * 20000)
                handler.wfile.flush()
                time.sleep(0.02)
        sky.say[sw.WEATHER] = trickle
        started = time.monotonic()
        with pytest.raises(sw.NoAnswer, match='слишком долго'):
            self.ask(deadline=soon(0.15))
        assert time.monotonic() - started < 1
        with pytest.raises(sw.NoAnswer, match='слишком большой'):
            self.ask()

    @pytest.mark.parametrize('raw, why', [
        (b'<html>hello</html>', 'не JSON'), (b'', 'не JSON'), (b'{"temp": NaN}', 'не JSON'),
        (b'[' * 100_000, 'не JSON'), (b'"\xff"', 'не JSON'), (b'[1, 2]', 'не о погоде')])
    def test_what_is_not_weather(self, sky, raw, why):
        sky.say[sw.WEATHER] = (200, raw)
        with pytest.raises(sw.NoAnswer, match=why):
            self.ask()

    def test_the_key_and_the_place_stay_out_of_every_log(self, sky, caplog):
        """urllib3 writes a request's address at DEBUG, and at WARNING, which
        the bot does log, when it cannot parse a header of the answer."""
        def bad_header(handler):
            raw = json.dumps(free_weather()).encode()
            handler.wfile.write(b'HTTP/1.1 200 OK\r\nno colon in this header\r\n\r\n' + raw)
            handler.close_connection = True
        sky.say[sw.WEATHER] = [bad_header, (500, b'')]
        with caplog.at_level(logging.DEBUG):
            self.ask()
            self.ask()
        assert len(sky.asked) == 3
        assert 'Starting new HTTP connection' in caplog.text      # urllib3 was heard
        assert KEY not in caplog.text and '64.1' not in caplog.text and 'appid' not in caplog.text


# ------------------------------------------------------------------ the key

class TestApply:

    def test_a_good_key_is_checked_and_kept(self, site, sky, db):
        assert give(site) == (200, {'ok': True, 'accepted': True, 'one_call': 'refused'})
        # tried at one place that no visitor sent
        assert [(p, q['lat'], q['lon'], k) for p, q, k in sky.asked] == [
            (sw.WEATHER, *sw.CHECK_PLACE, KEY), (sw.ONE_CALL + 'current', *sw.CHECK_PLACE, KEY)]
        assert kept(db) == {'v': 1, 'key': KEY, 'set_at': '2025-12-24T10:00:00Z',
                            'set_by': ADMIN, 'accepted_at': '2025-12-24T10:00:00Z'}
        sky.subscribed.add(KEY)
        assert give(site)[1]['one_call'] == 'ok'

    def test_the_key_is_in_its_file_and_nowhere_else(self, site, db, caplog):
        with caplog.at_level(logging.DEBUG):
            status, body = give(site)
            shown = site.status()
            site.answer(*PLACE)
        assert status == 200
        path = key_file(db)
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(os.path.dirname(path)).st_mode) == 0o700
        for text in (caplog.text, json.dumps(body), json.dumps(shown),
                     everything_in_the_database(db)):
            assert KEY not in text and KEY[4:] not in text
        assert shown['key'] == KEY[:4]
        assert audit(db) == [(ADMIN, 'openweather_key_set', 'openweather',
                              'c0ff…; accepted; One Call: refused')]

    def test_a_key_with_spaces_around_it(self, site, db):
        assert give(site, f'  {KEY}\n')[0] == 200 and kept(db)['key'] == KEY

    @pytest.mark.parametrize('text', ['not a key', KEY[:15], KEY * 3, BOT_TOKEN, 'ключ' * 8,
                                      KEY + '&q=London'])
    def test_what_is_not_a_key(self, site, sky, db, text):
        status, body = give(site, text)
        assert (status, body['error']) == (400, 'format')
        assert sky.asked == [] and kept(db) is None

    def test_an_envelope_opens_once(self, site, sky, db):
        envelope = seal(site.challenge(), KEY.encode())
        assert site.apply(ADMIN, envelope)[0] == 200
        for bad in (envelope, 'not a dict', {}, {**seal(site.challenge(), KEY.encode()), 'tag': 'AA'}):
            status, body = site.apply(ADMIN, bad)
            assert (status, body['error']) == (400, 'envelope')

    def test_a_key_that_is_not_active_yet_waits(self, site, sky, db):
        sky.keys.clear()
        assert give(site) == (200, {'ok': True, 'accepted': False, 'one_call': ''})
        assert kept(db)['key'] == KEY and kept(db)['accepted_at'] is None
        assert sky.paths() == [sw.WEATHER]          # One Call has nothing to add
        s = site.status()
        assert (s['state'], s['accepted_at'], s['one_call']) == ('refused', None, '')
        assert audit(db)[-1][3] == 'c0ff…; not accepted yet; One Call: not asked'

    def test_a_working_key_is_not_changed_for_a_refused_one(self, site, sky, db):
        give(site)
        before = kept(db)
        status, body = give(site, KEY_2)
        assert (status, body['error']) == (409, 'refused') and 'прежний' in body['message']
        assert kept(db) == before and site.answer(*PLACE)[0] == 200
        # OpenWeather is asked about the old one now, not trusted from before
        sky.keys.clear()
        assert give(site, KEY_2)[0] == 200 and kept(db)['key'] == KEY_2

    def test_the_old_key_counts_as_good_when_openweather_goes_silent(self, site, sky, db):
        give(site)
        sky.say[sw.WEATHER] = [(401, {}), (500, b''), (500, b''), (500, b'')]
        assert give(site, KEY_2)[0] == 409 and kept(db)['key'] == KEY
        # but one that was never accepted has nothing to keep
        site.clear(ADMIN)
        sky.say[sw.WEATHER] = [(401, {}), (401, {}), (500, b''), (500, b''), (500, b'')]
        assert give(site)[1]['accepted'] is False
        assert give(site, KEY_2)[0] == 200 and kept(db)['key'] == KEY_2

    @pytest.mark.parametrize('said, words', [((500, b''), 'HTTP 500'), ((429, {}), 'лимит')])
    def test_no_answer_changes_nothing(self, site, sky, db, said, words):
        sky.say[sw.WEATHER] = said
        status, body = give(site)
        assert (status, body['error']) == (503, 'unreachable') and words in body['message']
        assert kept(db) is None and site.status() == {'configured': False, 'asked_age_s': None}

    def test_one_change_at_a_time(self, site, db):
        assert site._applying.acquire(blocking=False)
        try:
            assert give(site)[1]['error'] == 'busy'
        finally:
            site._applying.release()
        assert kept(db) is None and give(site)[0] == 200

    def test_a_disk_that_does_not_take_it(self, site, sky, db, monkeypatch):
        give(site)

        def full(*args):
            raise OSError(28, 'No space left on device')
        monkeypatch.setattr(secret_store, 'write_secret', full)
        sky.keys.add(KEY_2)
        status, body = give(site, KEY_2)
        assert (status, body['error']) == (500, 'write')
        assert kept(db)['key'] == KEY and site.status()['key'] == KEY[:4]


class TestStatus:

    def test_without_a_key(self, site, sky):
        assert site.status() == {'configured': False, 'asked_age_s': None}
        assert sky.asked == []

    def test_what_it_shows(self, site, sky, clock):
        give(site)
        site.answer(*PLACE)
        clock.now += 30
        asked = len(sky.asked)
        assert site.status() == {
            'configured': True, 'key': 'c0ff', 'set_at': '2025-12-24T10:00:00Z', 'set_by': ADMIN,
            'accepted_at': '2025-12-24T10:00:00Z', 'state': 'ok', 'detail': '',
            'one_call': 'refused', 'calls_today': 1, 'calls_cap': 900, 'asked_age_s': 30}
        assert len(sky.asked) == asked           # half a minute old: not asked again

    def test_an_old_word_is_asked_for_again(self, site, sky, clock):
        give(site)
        clock.now += 3600
        sky.keys.clear()
        s = site.status()
        assert (s['state'], s['accepted_at'], s['one_call']) == (
            'refused', '2025-12-24T10:00:00Z', '')
        clock.now += 61
        sky.say[sw.WEATHER] = (500, b'')
        s = site.status()
        assert (s['state'], s['detail']) == ('unreachable', 'HTTP 500')

    def test_a_new_subscription_is_seen_at_once(self, site, sky, clock):
        give(site)
        assert site.status()['one_call'] == 'refused'
        sky.subscribed.add(KEY)
        clock.now += 61                          # the site itself would wait for hours
        assert site.status()['one_call'] == 'ok'
        assert site.answer(*PLACE)[1]['api'] == '4.0'

    def test_after_a_restart_it_asks(self, db, clock, sky, site):
        give(site)
        second = sw.SiteWeather(db, clock=clock)
        s = second.status()
        assert (s['configured'], s['state'], s['calls_today']) == (True, 'ok', 2)

    @pytest.mark.parametrize('junk', ['not json', '[]', '{}', '{"key": 5}', '{"key": "short"}'])
    def test_a_file_that_is_not_ours_is_no_key(self, db, clock, sky, junk):
        os.makedirs(os.path.dirname(key_file(db)), exist_ok=True)
        with open(key_file(db), 'w') as fh:
            fh.write(junk)
        site = sw.SiteWeather(db, clock=clock)
        assert site.status()['configured'] is False and site.answer(*PLACE) == (404, None)
        assert give(site)[0] == 200


class TestClear:

    def test_the_key_is_gone(self, site, db, sky):
        give(site)
        assert site.clear(ADMIN) == (200, {'ok': True, 'removed': True})
        assert not os.path.exists(key_file(db))
        assert site.status() == {'configured': False, 'asked_age_s': None}
        assert site.answer(*PLACE) == (404, None)
        assert audit(db)[-1] == (ADMIN, 'openweather_key_removed', 'openweather', '')

    def test_nothing_to_remove(self, site, db):
        assert site.clear(ADMIN) == (200, {'ok': True, 'removed': False})
        assert audit(db) == []

    def test_an_answer_on_its_way_does_not_bring_the_key_back(self, site, sky, db):
        """The first good answer writes ``accepted_at`` into the key's file."""
        sky.keys.clear()
        give(site)
        sky.keys.add(KEY)
        site._said = None                        # the ten minutes are over

        def cleared_meanwhile(handler):
            site.clear(ADMIN)
            raw = json.dumps(free_weather()).encode()
            handler.send_response(200)
            handler.send_header('Content-Length', str(len(raw)))
            handler.end_headers()
            handler.wfile.write(raw)
        sky.say[sw.WEATHER] = cleared_meanwhile
        assert site.answer(*PLACE)[0] == 200
        assert kept(db) is None and site.status()['configured'] is False


# -------------------------------------------------------------- the weather

class TestAnswer:

    def test_a_free_key(self, site, sky):
        give(site)
        sky.asked.clear()
        status, body = site.answer(*PLACE)
        assert status == 200
        assert sky.asked == [
            (sw.WEATHER, {'lat': '64.1', 'lon': '-21.9', 'units': 'metric'}, KEY),
            (sw.FORECAST, {'lat': '64.1', 'lon': '-21.9', 'units': 'metric', 'cnt': '4'}, KEY)]
        assert (body['at'], body['api']) == (int(T0), '2.5')
        assert body['current'] == {
            'dt': int(T0) - 120, 'timezone': 0, 'visibility': 3400, 'snow': {'1h': 0.6},
            'weather': [{'id': 601, 'main': 'Snow', 'description': 'snow', 'icon': '13d'}],
            'main': free_weather()['main'], 'wind': {'speed': 5.1, 'deg': 210, 'gust': 9.3},
            'clouds': {'all': 100}, 'sys': {'sunrise': 1766575320, 'sunset': 1766590140}}
        assert len(body['forecast']['list']) == 4
        assert body['forecast']['list'][0]['rain'] == {'3h': 1.5}
        # neither the town nor the key
        assert 'Reykjavik' not in json.dumps(body) and KEY not in json.dumps(body)

    def test_one_call_with_its_alerts(self, site, sky, clock):
        sky.subscribed.add(KEY)
        sky.alerts = [ALERT_ID, 'second', 'third', 'fourth', 7]
        give(site)
        sky.asked.clear()
        status, body = site.answer(*PLACE)
        assert (status, body['api'], body['at']) == (200, '4.0', int(T0))
        assert sky.paths() == [sw.ONE_CALL + 'current', sw.ONE_CALL + 'timeline/1h',
                               sw.ONE_CALL + 'alert/' + quote(ALERT_ID, safe=''),
                               sw.ONE_CALL + 'alert/second', sw.ONE_CALL + 'alert/third']
        (now,) = body['current']['data']
        assert (now['temp'], now['uvi'], now['sunset'], now['wind_gust']) == (-2.0, 0.3, 1766590140, 9.0)
        assert body['current']['timezone_offset'] == 0
        assert len(body['hourly']['data']) == sw.HOURS and body['hourly']['data'][0]['pop'] == 0.4
        assert body['alerts'][0] == {'event': '', 'tags': ['Thunderstorm'], 'start': int(T0),
                                     'sender_name': 'Vedurstofa', 'end': int(T0) + 7200}
        # OpenWeather's own links to the next page carry the key
        text = json.dumps(body)
        assert KEY not in text and 'appid' not in text and 'long text' not in text
        # the warnings are remembered
        sky.asked.clear()
        site.answer(*PLACE)
        assert sky.paths() == [sw.ONE_CALL + 'current', sw.ONE_CALL + 'timeline/1h']
        clock.now += sw.ALERT_KEEP_S
        sky.asked.clear()
        site.answer(*PLACE)
        assert len(sky.asked) == 5

    def test_a_warning_that_does_not_come_is_left_out(self, site, sky):
        sky.subscribed.add(KEY)
        sky.alerts = ['gone', 'there']
        sky.say[sw.ONE_CALL + 'alert/gone'] = (404, {'cod': 404})
        give(site)
        status, body = site.answer(*PLACE)
        assert status == 200 and len(body['alerts']) == 1
        # wrapped in a list, as the other answers of 4.0 are, it is found too
        sky.say[sw.ONE_CALL + 'alert/gone'] = (200, {'data': [{'event': 'Wind', 'end': 5}]})
        assert site.answer(*PLACE)[1]['alerts'][0] == {'event': 'Wind', 'end': 5}

    def test_no_subscription_is_remembered(self, site, sky, clock):
        give(site)
        sky.asked.clear()
        for _ in range(3):
            assert site.answer(*PLACE)[1]['api'] == '2.5'
        assert set(sky.paths()) == {sw.WEATHER, sw.FORECAST}
        clock.now += sw.ONE_CALL_PAUSE_S['refused']
        sky.subscribed.add(KEY)
        assert site.answer(*PLACE)[1]['api'] == '4.0'

    @pytest.mark.parametrize('said, word', [((429, {}), 'limit'), ((500, b''), 'error'),
                                            ((200, {'data': []}), 'error'),
                                            ((200, {'data': [{'temp': '7'}]}), 'error')])
    def test_one_call_that_fails_gives_way_to_the_free_weather(self, site, sky, clock, said, word):
        sky.subscribed.add(KEY)
        give(site)
        sky.say[sw.ONE_CALL + 'current'] = said
        status, body = site.answer(*PLACE)
        assert (status, body['api']) == (200, '2.5')
        assert site.status()['one_call'] == word and site.status()['state'] == 'ok'
        sky.asked.clear()
        site.answer(*PLACE)
        assert sky.paths() == [sw.WEATHER, sw.FORECAST]         # it rests
        sky.say.clear()
        clock.now += sw.ONE_CALL_PAUSE_S[word]
        assert site.answer(*PLACE)[1]['api'] == '4.0'

    def test_the_days_cap_holds_across_a_restart(self, db, clock, sky, site, monkeypatch):
        monkeypatch.setattr(sw, 'ONE_CALL_DAY_CAP', 6)
        monkeypatch.setattr(sw, 'FREE_PER_MINUTE', 1000)
        sky.subscribed.add(KEY)
        give(site)                                              # one call
        assert [site.answer(*PLACE)[1]['api'] for _ in range(2)] == ['4.0'] * 2
        second = sw.SiteWeather(db, clock=clock)
        assert second.answer(*PLACE)[1]['api'] == '4.0'         # five so far, then seven
        assert [second.answer(*PLACE)[1]['api'] for _ in range(3)] == ['2.5'] * 3
        assert second.status()['calls_today'] == 7
        third = sw.SiteWeather(db, clock=clock)
        assert third.answer(*PLACE)[1]['api'] == '2.5'
        assert third.status()['one_call'] == ''                 # not asked: the day is spent
        clock.now += 14 * 3600                                  # past midnight UTC
        assert third.answer(*PLACE)[1]['api'] == '4.0'
        assert third.status()['calls_today'] == 2

    def test_a_retry_is_a_call_too(self, site, sky):
        sky.subscribed.add(KEY)
        give(site)
        sky.say[sw.ONE_CALL + 'current'] = [(502, b''), (502, b'')]
        assert site.answer(*PLACE)[1]['api'] == '4.0'
        assert site.status()['calls_today'] == 1 + 3 + 1

    @pytest.mark.parametrize('saved', ['junk', '[]', '{"day": "2025-12-24", "n": "x"}', 'null'])
    def test_a_count_that_does_not_read_starts_anew(self, db, clock, sky, saved):
        db.set_setting(sw.CALLS_KEY, saved)
        site = sw.SiteWeather(db, clock=clock)
        give(site)
        assert site.status()['calls_today'] == 1

    def test_the_minutes_cap(self, site, sky, clock):
        give(site)                                              # two calls
        answers = [site.answer(*PLACE)[0] for _ in range(30)]
        assert answers == [200] * 24 + [429] * 6                # 2 + 48 calls
        assert len(sky.asked) == 50
        clock.now += 60
        assert site.answer(*PLACE)[0] == 200
        assert site.status()['state'] == 'ok'

    def test_openweathers_own_limit(self, site, sky):
        give(site)
        sky.say[sw.WEATHER] = (429, {'cod': 429})
        assert site.answer(*PLACE) == (429, None)
        assert site.status()['detail'] == sw.LIMIT_WORDS

    def test_a_refused_key_is_left_alone_for_a_while(self, site, sky, clock, caplog):
        give(site)
        sky.keys.clear()
        with caplog.at_level(logging.INFO):
            assert site.answer(*PLACE) == (404, None)
            asked = len(sky.asked)
            for _ in range(5):
                assert site.answer(*PLACE) == (404, None)
        assert len(sky.asked) == asked
        assert caplog.text.count('nothing from OpenWeather (refused)') == 1
        clock.now += sw.RETRY_REFUSED_S
        assert site.answer(*PLACE) == (404, None) and len(sky.asked) > asked

    def test_a_waiting_key_turns_on_by_itself(self, site, sky, clock, db, caplog):
        sky.keys.clear()
        give(site)
        assert site.answer(*PLACE) == (404, None)
        clock.now += 1800
        sky.keys.add(KEY)
        sky.subscribed.add(KEY)
        with caplog.at_level(logging.INFO):
            assert site.answer(*PLACE)[1]['api'] == '4.0'       # its One Call as well
        assert kept(db)['accepted_at'] == '2025-12-24T10:30:00Z'
        assert site.status()['state'] == 'ok'
        # after a restart a key that stopped is told from one that waits
        sky.keys.clear()
        s = sw.SiteWeather(db, clock=clock).status()
        assert (s['state'], s['accepted_at']) == ('refused', '2025-12-24T10:30:00Z')

    @pytest.mark.parametrize('path, said', [
        (sw.WEATHER, (200, {'cod': 200})), (sw.WEATHER, (200, free_weather(main={'temp': None}))),
        (sw.WEATHER, (200, free_weather(main=[]))), (sw.FORECAST, (200, {'list': []})),
        (sw.FORECAST, (200, {'list': ['x']})), (sw.FORECAST, (500, b''))])
    def test_an_answer_of_another_shape_is_no_answer(self, site, sky, path, said):
        give(site)
        sky.say[path] = said
        assert site.answer(*PLACE) == (502, None)
        assert site.status()['state'] == 'unreachable'
        sky.say.clear()
        assert site.answer(*PLACE)[0] == 200 and site.status()['state'] == 'ok'

    def test_a_place_without_a_sunrise(self, site, sky):
        # far north in winter ``sys`` comes without them
        give(site)
        sky.say[sw.WEATHER] = (200, free_weather(sys=None))
        assert site.answer('78.2', '15.6')[1]['current']['sys'] == {}


@pytest.mark.parametrize('text, place', [
    ('64.1/-21.9', ('64.1', '-21.9')), ('0/0', ('0', '0')), ('-90/180', ('-90', '180')),
    ('90.0/-180.0', ('90.0', '-180.0')), ('90.1/0', None), ('0/180.1', None), ('64.12/0', None),
    ('64./0', None), ('+1/0', None), ('1e1/0', None), ('٣/0', None), ('/', None), ('1/2/3', None),
    ('1/2\n', None), ('', None)])
def test_place_of(text, place):
    assert sw.place_of(text) == place


# ---------------------------------------------------------------- over HTTP

def nekoadmin(who=ADMIN):
    return {'Authorization': 'NekoAdmin admin_token='
                             + quote(make_admin_token(BOT_TOKEN, who), safe='')}


@pytest.fixture(autouse=True)
def fresh_admin_rate_limit(monkeypatch):
    from bot.utils import rate_limit
    monkeypatch.setattr(rate_limit, '_admin_rate_limiter', rate_limit.RateLimiter())


@pytest.fixture
def srv(db, sky, clock):
    config = SimpleNamespace(BOT_TOKEN=BOT_TOKEN, is_admin=lambda uid: str(uid) == ADMIN)
    server = WebAppServer(config, db, xui_service=Mock())
    server.site_weather = sw.SiteWeather(db, clock=clock)
    return server


@asynccontextmanager
async def serve(server):
    runner = server.make_runner()
    await runner.setup()
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    site = web.SockSite(runner, sock)
    await site.start()
    try:
        async with aiohttp.ClientSession(f'http://127.0.0.1:{sock.getsockname()[1]}') as s:
            yield s
    finally:
        await runner.cleanup()


async def ask(session, method, path, **kw):
    async with session.request(method, path, **kw) as resp:
        raw = await resp.read()
        try:
            body = json.loads(raw)
        except ValueError:
            body = raw.decode()
        return resp.status, body, resp.headers


class TestTheDashboardsRoutes:

    BASE = '/api/admin/openweather'

    @pytest.mark.asyncio
    async def test_only_an_admin(self, srv, sky):
        async with serve(srv) as s:
            for method, path in (('GET', self.BASE), ('POST', self.BASE + '/challenge'),
                                 ('POST', self.BASE + '/apply'), ('POST', self.BASE + '/clear')):
                assert (await ask(s, method, path))[0] == 401
                assert (await ask(s, method, path, headers=nekoadmin('7')))[0] == 401
        assert sky.asked == []

    @pytest.mark.asyncio
    async def test_a_key_sealed_on_the_page_goes_all_the_way(self, srv, db):
        async with serve(srv) as s:
            assert (await ask(s, 'GET', self.BASE, headers=nekoadmin()))[1] == {
                'configured': False, 'asked_age_s': None}
            assert (await ask(s, 'GET', '/api/site/weather/64.1/-21.9'))[0] == 404
            _, challenge, headers = await ask(s, 'POST', self.BASE + '/challenge',
                                              headers=nekoadmin(), json={})
            assert headers['Cache-Control'] == 'no-store'
            status, body, headers = await ask(s, 'POST', self.BASE + '/apply', headers=nekoadmin(),
                                              json=seal(challenge, KEY.encode()))
            assert (status, body['accepted'], headers['Cache-Control']) == (200, True, 'no-store')
            status, shown, headers = await ask(s, 'GET', self.BASE, headers=nekoadmin())
            assert (shown['state'], shown['set_by'], shown['key']) == ('ok', ADMIN, KEY[:4])
            assert KEY not in json.dumps(shown) and headers['Cache-Control'] == 'no-store'
            assert (await ask(s, 'GET', '/api/site/weather/64.1/-21.9'))[0] == 200
            status, body, _ = await ask(s, 'POST', self.BASE + '/clear', headers=nekoadmin(), json={})
            assert (status, body) == (200, {'ok': True, 'removed': True})
            assert (await ask(s, 'GET', '/api/site/weather/64.1/-21.9'))[0] == 404
        assert kept(db) is None

    @pytest.mark.asyncio
    async def test_what_the_apply_route_refuses_before_the_service(self, srv, sky):
        path = self.BASE + '/apply'
        async with serve(srv) as s:
            assert (await ask(s, 'POST', path, headers=nekoadmin(), json={'ct': 'x' * 5000}))[0] == 413
            status, body, _ = await ask(s, 'POST', path, headers=nekoadmin(), data=b'{not json')
            assert (status, body['error']) == (400, 'invalid json')
            status, body, _ = await ask(s, 'POST', path, headers=nekoadmin(), json=[1, 2])
            assert (status, body['error']) == (400, 'envelope')
        assert sky.asked == []


class TestTheSitesRoute:

    PATH = '/api/site/weather/64.1/-21.9'
    NOWHERE = '/api/site/nothing'

    @pytest.mark.asyncio
    async def test_the_weather(self, srv):
        give(srv.site_weather)
        async with serve(srv) as s:
            status, body, headers = await ask(s, 'GET', self.PATH)
        assert (status, body['api'], body['current']['main']['temp']) == (200, '2.5', -2.4)
        assert headers['Content-Type'].startswith('application/json')
        assert srv.site_weather.status()['asked_age_s'] == 0

    @pytest.mark.asyncio
    async def test_without_a_key_there_is_no_such_route(self, srv, sky):
        async with serve(srv) as s:
            nowhere = (await ask(s, 'GET', self.NOWHERE))[:2]
            assert nowhere == (404, '404: Not Found')
            assert (await ask(s, 'GET', self.PATH))[:2] == nowhere
        assert sky.asked == []

    @pytest.mark.asyncio
    async def test_through_a_proxy_there_is_no_such_route(self, srv, sky):
        give(srv.site_weather)
        sky.asked.clear()
        async with serve(srv) as s:
            for name in ('X-Forwarded-For', 'Forwarded', 'X-Real-IP', 'CF-Connecting-IP', 'Via'):
                assert (await ask(s, 'GET', self.PATH, headers={name: '203.0.113.7'}))[:2] == (
                    404, '404: Not Found')
        assert sky.asked == [] and srv.site_weather.status()['asked_age_s'] is None

    @pytest.mark.asyncio
    async def test_what_is_not_a_place(self, srv, sky):
        give(srv.site_weather)
        sky.asked.clear()
        async with serve(srv) as s:
            for place in ('64.15/-21.94', '91/0', '0/181', 'a/b', '1/2%3Fappid=x', '64.1/-21.9/x',
                          '1/2%26q%3DLondon'):
                assert (await ask(s, 'GET', f'/api/site/weather/{place}'))[:2] == (
                    404, '404: Not Found'), place
        assert sky.asked == []

    @pytest.mark.asyncio
    async def test_what_the_page_is_told(self, srv, sky, monkeypatch):
        give(srv.site_weather)
        async with serve(srv) as s:
            sky.say[sw.WEATHER] = (500, b'')
            assert (await ask(s, 'GET', self.PATH))[:2] == (502, 'No answer')
            sky.say[sw.WEATHER] = (429, {})
            assert (await ask(s, 'GET', self.PATH))[:2] == (429, 'Too many requests')

            def broken(*args, **kw):
                raise RuntimeError(f'{KEY} at 64.1')
            monkeypatch.setattr(srv.site_weather, 'answer', broken)
            assert (await ask(s, 'GET', self.PATH))[:2] == (500, 'Error')

    @pytest.mark.asyncio
    async def test_no_trace_of_the_place_in_the_logs(self, srv, sky, caplog, monkeypatch):
        give(srv.site_weather)
        with caplog.at_level(logging.DEBUG):
            async with serve(srv) as s:
                assert (await ask(s, 'GET', self.PATH))[0] == 200
                sky.say[sw.FORECAST] = (500, b'')
                assert (await ask(s, 'GET', self.PATH))[0] == 502
                assert (await ask(s, 'GET', self.PATH + '9'))[0] == 404

                def broken(*args, **kw):
                    raise RuntimeError(f'{KEY} at 64.1')
                monkeypatch.setattr(srv.site_weather, 'answer', broken)
                assert (await ask(s, 'GET', self.PATH))[0] == 500
                assert (await ask(s, 'GET', '/health'))[0] in (200, 503)
        assert '/health' in caplog.text          # aiohttp's access log was heard
        assert 'request failed: RuntimeError' in caplog.text
        ours = re.sub(r'^.*(asyncio|aiosqlite).*$', '', caplog.text, flags=re.M)
        assert '64.1' not in ours and '21.9' not in ours and KEY not in ours

    @pytest.mark.asyncio
    async def test_a_queue_is_refused_at_once(self, srv, monkeypatch):
        import asyncio
        gate = threading.Event()

        def slow(*args, **kw):
            gate.wait(10)
            return 502, None
        monkeypatch.setattr(srv.site_weather, 'answer', slow)
        async with serve(srv) as s:
            waiting = [asyncio.create_task(ask(s, 'GET', self.PATH))
                       for _ in range(SITE_WEATHER_MAX_WAITING)]
            while srv._site_weather_waiting < SITE_WEATHER_MAX_WAITING:
                await asyncio.sleep(0.01)
            try:
                status, _, headers = await asyncio.wait_for(ask(s, 'GET', self.PATH), 5)
                assert (status, headers['Retry-After']) == (503, '10')
                assert (await ask(s, 'GET', '/health'))[0] in (200, 503)     # the bot goes on
            finally:
                gate.set()
            assert {r[0] for r in await asyncio.gather(*waiting)} == {502}
            assert srv._site_weather_waiting == 0

    @pytest.mark.asyncio
    async def test_only_get(self, srv):
        async with serve(srv) as s:
            for method in ('HEAD', 'POST', 'DELETE'):
                assert (await ask(s, method, self.PATH))[0] == 405
