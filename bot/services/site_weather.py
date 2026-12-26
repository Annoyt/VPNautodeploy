"""The weather of the site on entry, from OpenWeather (Settings → «Погода для сайта»).

A browser that opens https://radar.nekoweather.xyz/ sees a site with live
weather (docs/runbooks/entry_new_address.md, section 7). The page takes it
from open sources by itself. OpenWeather wants a key, and a key in a page is
everybody's: so the owner types it into the dashboard, it stays with the bot,
and the page asks the bot, through entry's nginx
(docs/flows/13-site-weather.md; AGENTS.md §90).

The key:

1. The page of the dashboard seals it (bot/utils/token_envelope.py), as it
   seals the bot token (§54).
2. ``apply`` asks OpenWeather about it. OpenWeather switches a new key on
   within two hours, and until then answers as it does to a typo: 401. So a
   refused key is kept and tried again by itself, unless it would replace
   one that works.
3. It lives in ``secrets/openweather.json`` (bot/config/secret_store.py).

OpenWeather takes the key only in the request's address, next to the place a
visitor looks from. No exception and no log line here carries that address:
requests puts it into its messages, urllib3 into its records (``_NoAddress``).
One Call's answers carry it too, in their ``next`` and ``prev`` links, so what
goes to the page is picked by name (``_pick``).

The weather: One Call 4.0 when the key's account has that subscription (the
hours ahead, storm warnings; the first thousand calls of a day are free, and
the bot stops short of them), else the free endpoints (the weather now, a
forecast in steps of three hours). Whatever fails, the page has Open-Meteo's
weather, which it asks for at the same time.
"""

import json
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional, Tuple
from urllib.parse import quote

import requests
import urllib3

from bot.config import secret_store
from bot.utils.token_envelope import ChallengeStore, EnvelopeError

logger = logging.getLogger(__name__)

API = 'https://api.openweathermap.org'
WEATHER = '/data/2.5/weather'
FORECAST = '/data/2.5/forecast'
ONE_CALL = '/data/4.0/onecall/'
USER_AGENT = 'cloud-kittens/1.0'

KEY_RE = secret_store.OPENWEATHER_KEY_RE
# A place as the page sends it, in steps of 0.1° (about 10 km): neighbours
# share one answer, and nobody learns where exactly a visitor is.
PLACE_RE = re.compile(r'(-?[0-9]{1,2}(?:\.[0-9])?)/(-?[0-9]{1,3}(?:\.[0-9])?)')
# Where a key is tried: London. Not a place any visitor sent.
CHECK_PLACE = ('51.5', '-0.1')

# One answer to the page, all of its requests and retries together. The page
# shows Open-Meteo's weather meanwhile, so there is no use in waiting longer.
ANSWER_S = 8.0
CONNECT_S = 2.5
READ_S = 5.0
# OpenWeather has eight addresses, and DNS puts another one first each time:
# a second try often reaches one that answers.
ATTEMPTS = 3
MAX_ANSWER = 256 * 1024

# OpenWeather's own limits: 60 calls a minute with a free key; One Call's
# first 1000 calls of a (UTC) day are free, and each one after that costs.
FREE_PER_MINUTE = 50
ONE_CALL_DAY_CAP = 900
CALLS_KEY = 'site_weather_calls'     # app_settings: {"day", "n"}

LIMIT_WORDS = 'лимит запросов ключа исчерпан'

RETRY_REFUSED_S = 600                # a refused key: a new one needs time
# After One Call said no, how long the free endpoints answer alone.
ONE_CALL_PAUSE_S = {'refused': 6 * 3600, 'limit': 3600, 'error': 600}
# The dashboard asks OpenWeather again when its last word is older than this.
STATUS_FRESH_S = 60

HOURS = 9                            # of One Call's hours, as many go to the page
STEPS = 4                            # of the free forecast's, three hours each
ALERTS_MAX = 3
ALERT_KEEP_S = 6 * 3600
ALERT_KEEP_MAX = 64

# What the page is given, by name. Not here on purpose: ``next`` and ``prev``
# (links with the key in them), the nearest town's name, the warnings' texts.
_ONE_CALL_FIELDS = (
    'dt', 'sunrise', 'sunset', 'temp', 'feels_like', 'pressure', 'humidity', 'dew_point', 'uvi',
    'clouds', 'visibility', 'wind_speed', 'wind_gust', 'wind_deg', 'rain', 'snow', 'weather', 'pop')
_FREE_FIELDS = ('dt', 'main', 'weather', 'wind', 'clouds', 'visibility', 'rain', 'snow', 'pop')
_ALERT_FIELDS = ('event', 'tags', 'sender_name', 'start', 'end')


class Refused(Exception):
    """401 or 403: OpenWeather does not take the key, or not for this."""


class TooMany(Exception):
    """429: the key's limit is used up."""


class NoAnswer(Exception):
    """No answer, or one that is not weather. Says what kind, never where."""


class _NoAddress(logging.Filter):
    """Drops urllib3's records that carry the address of a request made here.

    It writes the address at DEBUG for every request, and at WARNING when it
    cannot parse a header of the answer.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return 'appid=' not in record.getMessage()


_NO_ADDRESS = _NoAddress()
for _name in ('connection', 'connectionpool', 'poolmanager', 'util.retry'):
    logging.getLogger(f'urllib3.{_name}').addFilter(_NO_ADDRESS)


def _no_constant(name: str):
    raise ValueError(name)           # NaN and Infinity are not JSON to a browser


def _read(response, deadline: float) -> bytes:
    out = bytearray()
    for piece in response.iter_content(16384):
        out += piece
        if len(out) > MAX_ANSWER:
            raise NoAnswer('ответ слишком большой')
        if time.monotonic() > deadline:
            raise NoAnswer('ответ идёт слишком долго')
    return bytes(out)


def ask(path: str, params: dict, key: str, *, deadline: float,
        on_call: Callable = lambda: None) -> dict:
    """What OpenWeather answers at ``path``: a JSON object.

    ``deadline`` is on ``time.monotonic``'s clock; ``on_call`` is called
    before every request, a retry included. Raises Refused, TooMany or
    NoAnswer. Straight from entry: HTTPS_PROXY in the bot's environment is
    its way to Telegram.
    """
    why = 'не хватило времени'
    session = requests.Session()
    session.trust_env = False
    try:
        for _ in range(ATTEMPTS):
            left = deadline - time.monotonic()
            if left <= 0:
                break
            on_call()
            try:
                with session.get(API + path, params={**params, 'appid': key}, stream=True,
                                 allow_redirects=False, headers={'User-Agent': USER_AGENT},
                                 timeout=(min(CONNECT_S, left), min(READ_S, left))) as r:
                    status = r.status_code
                    raw = _read(r, deadline) if status == 200 else b''
            except (requests.RequestException, urllib3.exceptions.HTTPError) as e:
                why = type(e).__name__
                continue
            if status in (401, 403):
                raise Refused(f'HTTP {status}')
            if status == 429:
                raise TooMany(f'HTTP {status}')
            if status >= 500:
                why = f'HTTP {status}'
                continue
            if status != 200:
                raise NoAnswer(f'HTTP {status}')
            try:
                body = json.loads(raw, parse_constant=_no_constant)
            except (ValueError, RecursionError):
                raise NoAnswer('ответ не JSON') from None
            if not isinstance(body, dict):
                raise NoAnswer('ответ не о погоде')
            return body
    finally:
        session.close()
    raise NoAnswer(why)


@dataclass
class KeyCheck:
    """What OpenWeather said about a key. ``detail`` never carries the key."""
    status: str                      # 'ok' | 'refused' | 'unreachable'
    detail: str = ''
    one_call: str = ''               # '' not asked, 'ok', or a key of ONE_CALL_PAUSE_S


def place_of(text: str) -> Optional[Tuple[str, str]]:
    """``(lat, lon)`` as they go to OpenWeather, or None: not a place."""
    m = PLACE_RE.fullmatch(text)
    if m is None or abs(float(m[1])) > 90 or abs(float(m[2])) > 180:
        return None
    return m[1], m[2]


def _pick(obj: dict, names: tuple) -> dict:
    return {name: obj[name] for name in names if name in obj}


def _records(body: dict, name: str) -> list:
    """The records under ``name``; NoAnswer when there is not one."""
    found = body.get(name)
    found = [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []
    if not found:
        raise NoAnswer('ответ не о погоде')
    return found


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d')


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _error(code: str, message: str) -> dict:
    return {'ok': False, 'error': code, 'message': message}


class SiteWeather:
    """The key: what the dashboard shows of it, the one way to set it and to
    take it away. And the answers the site gets with it."""

    def __init__(self, db, *, ask: Callable = ask, clock: Callable = time.time,
                 challenges: Optional[ChallengeStore] = None):
        self.db = db
        self._ask = ask
        self._clock = clock
        self._challenges = challenges or ChallengeStore()
        self._applying = threading.Lock()     # one change at a time
        self._lock = threading.Lock()         # everything below
        self._loaded = False
        self._rec: Optional[dict] = None      # secrets/openweather.json
        # OpenWeather's last word about the key: ok, refused or unreachable
        self._said: Optional[KeyCheck] = None
        self._said_at = 0.0
        # One Call's last word: 'ok' or a key of ONE_CALL_PAUSE_S; '' none yet
        self._one_call = ''
        self._one_call_at = 0.0
        self._recent: deque = deque()         # when the last minute's calls were made
        self._calls: Optional[dict] = None    # One Call's calls of the day
        self._alerts: dict = {}               # id -> (until, what the page is given)
        self._asked_at: Optional[float] = None
        self._noted = 'ok'                    # what the log last said of OpenWeather

    @property
    def data_dir(self) -> str:
        return secret_store.data_dir_of(self.db.db_path)

    # ---- the key ----

    def _record(self) -> Optional[dict]:
        with self._lock:
            if not self._loaded:
                self._rec = secret_store.read_openweather_record(self.data_dir)
                self._loaded = True
            return self._rec

    def _heard(self, key: str, said: KeyCheck) -> None:
        """Keep OpenWeather's word about ``key``, if it is still the key. The
        first time it is accepted, that goes into its file: after a restart
        the dashboard still knows a key that stopped from one that waits."""
        now = self._clock()
        with self._lock:
            rec = self._rec
            if rec is None or rec['key'] != key:
                return
            self._said, self._said_at = said, now
            if said.status == 'refused':
                # One Call refuses a key that is not switched on yet as well:
                # that says nothing about the subscription
                self._one_call = ''
            elif said.one_call:
                self._one_call, self._one_call_at = said.one_call, now
            if said.status == 'ok' and not rec.get('accepted_at'):
                self._rec = {**rec, 'accepted_at': _iso(now)}
                try:
                    secret_store.write_openweather_record(self.data_dir, self._rec)
                except OSError as e:
                    logger.error(f"site weather: the key's file did not save ({type(e).__name__})")
            if said.status == self._noted:
                return               # a log line when it changed, not one per visitor
            self._noted = said.status
        if said.status == 'ok':
            logger.info("site weather: OpenWeather gives the weather again")
        else:
            logger.warning(f"site weather: nothing from OpenWeather ({said.status}"
                           f"{': ' + said.detail if said.detail else ''})")

    # ---- counting ----

    def _today(self, now: float) -> dict:
        """One Call's calls of this UTC day. Under the lock."""
        if self._calls is None:
            try:
                saved = json.loads(self.db.get_setting(CALLS_KEY) or '{}')
                self._calls = {'day': str(saved.get('day')), 'n': int(saved.get('n') or 0)}
            except (AttributeError, TypeError, ValueError):
                self._calls = {'day': '', 'n': 0}
        if self._calls['day'] != _day(now):
            self._calls = {'day': _day(now), 'n': 0}
        return self._calls

    def _get(self, path: str, params: dict, key: str, deadline: float) -> dict:
        def count():
            now = self._clock()
            with self._lock:
                self._recent.append(now)
                if path.startswith(ONE_CALL):
                    self._today(now)['n'] += 1
        return self._ask(path, params, key, deadline=deadline, on_call=count)

    def _save_calls(self) -> None:
        """Before the answer goes out: a restart must not start the day's
        count anew."""
        with self._lock:
            calls = json.dumps(self._today(self._clock()))
        self.db.set_setting(CALLS_KEY, calls)

    # ---- asking about a key ----

    def _check(self, key: str, *, one_call: bool, deadline: float) -> KeyCheck:
        lat, lon = CHECK_PLACE
        where = {'lat': lat, 'lon': lon, 'units': 'metric'}
        try:
            self._get(WEATHER, where, key, deadline)
        except Refused:
            return KeyCheck('refused')
        except TooMany:
            return KeyCheck('unreachable', detail=LIMIT_WORDS)
        except NoAnswer as e:
            return KeyCheck('unreachable', detail=str(e))
        check = KeyCheck('ok')
        if one_call:
            try:
                self._get(ONE_CALL + 'current', where, key, deadline)
                check.one_call = 'ok'
            except Refused:
                check.one_call = 'refused'
            except TooMany:
                check.one_call = 'limit'
            except NoAnswer:
                check.one_call = 'error'
            self._save_calls()
        return check

    def _one_call_is_due(self, now: float) -> bool:
        """One Call may be asked: it answered last time, or never said no, or
        said it long enough ago. Under the lock."""
        pause = ONE_CALL_PAUSE_S.get(self._one_call, 0)
        return now - self._one_call_at >= pause and self._today(now)['n'] < ONE_CALL_DAY_CAP

    # ---- the dashboard ----

    def status(self) -> dict:
        """What the block shows. Of the key, its first four characters."""
        rec = self._record()
        now = self._clock()
        if rec is not None:
            with self._lock:
                fresh = self._said is not None and now - self._said_at < STATUS_FRESH_S
                # not after a pause as the site does: the owner may have
                # subscribed a minute ago and is looking
                ask_one_call = self._one_call != 'ok' and self._today(now)['n'] < ONE_CALL_DAY_CAP
            if not fresh:
                self._heard(rec['key'], self._check(rec['key'], one_call=ask_one_call,
                                                    deadline=time.monotonic() + ANSWER_S))
        with self._lock:
            rec, said = self._rec, self._said
            asked, calls = self._asked_at, self._today(now)['n']
            one_call = self._one_call
        out = {
            'configured': rec is not None,
            'asked_age_s': max(0, int(now - asked)) if asked is not None else None,
        }
        if rec is not None and said is not None:
            out.update({
                'key': rec['key'][:4],
                'set_at': rec.get('set_at'),
                'set_by': rec.get('set_by'),
                'accepted_at': rec.get('accepted_at'),
                'state': said.status,
                'detail': said.detail,
                'one_call': one_call,
                'calls_today': calls,
                'calls_cap': ONE_CALL_DAY_CAP,
            })
        return out

    def challenge(self) -> dict:
        return self._challenges.new()

    def apply(self, admin_id: str, envelope) -> Tuple[int, dict]:
        """``(http_status, body)`` for a sealed key."""
        if not isinstance(envelope, dict):
            return 400, _error('envelope', 'Пустой запрос — обнови страницу.')
        if not self._applying.acquire(blocking=False):
            return 409, _error('busy', 'Предыдущая проверка ещё идёт — подожди несколько секунд.')
        try:
            return self._apply(str(admin_id), envelope)
        finally:
            self._applying.release()

    def _apply(self, admin_id: str, envelope: dict) -> Tuple[int, dict]:
        try:
            raw = self._challenges.open(envelope.get('id'), envelope.get('A'),
                                        envelope.get('ct'), envelope.get('tag'))
            key = raw.decode('utf-8').strip()
        except (EnvelopeError, UnicodeDecodeError) as e:
            why = e if isinstance(e, EnvelopeError) else type(e).__name__
            logger.warning(f"site weather: sealed key rejected ({why})")
            return 400, _error('envelope', 'Не удалось расшифровать ключ — '
                               'обнови страницу и вставь его ещё раз.')
        if not KEY_RE.fullmatch(key):
            return 400, _error('format', 'Это не похоже на ключ OpenWeather: '
                               'обычно это 32 знака, цифры и буквы a–f.')
        check = self._check(key, one_call=True, deadline=time.monotonic() + ANSWER_S)
        if check.status == 'unreachable':
            return 503, _error('unreachable', f'OpenWeather не ответил ({check.detail}). '
                               'Ничего не менял — попробуй ещё раз.')
        if check.status == 'refused' and self._other_key_works(key):
            return 409, _error('refused', (
                'OpenWeather не принимает этот ключ, а прежний работает — оставил прежний. '
                'Если ключ новый, вставь его позже: включают до двух часов.'))
        now = self._clock()
        accepted = check.status == 'ok'
        rec = {'v': 1, 'key': key, 'set_at': _iso(now), 'set_by': admin_id,
               'accepted_at': _iso(now) if accepted else None}
        with self._lock:
            try:
                secret_store.write_openweather_record(self.data_dir, rec)
            except OSError as e:
                logger.error(f"site weather: the key did not save ({type(e).__name__})")
                return 500, _error('write', f'Не смог сохранить ключ ({type(e).__name__}). '
                                   'Ничего не менял.')
            self._rec, self._loaded = rec, True
            self._said, self._said_at = check, now
            self._one_call, self._one_call_at = check.one_call, now
            self._noted = 'ok'
        word = 'accepted' if accepted else 'not accepted yet'
        self.db.log_admin_action(admin_id, 'openweather_key_set', 'openweather',
                                 f'{key[:4]}…; {word}; One Call: {check.one_call or "not asked"}')
        logger.info(f"site weather: OpenWeather key set from the dashboard by {admin_id} "
                    f"({word}; One Call: {check.one_call or 'not asked'})")
        return 200, {'ok': True, 'accepted': accepted, 'one_call': check.one_call}

    def _other_key_works(self, key: str) -> bool:
        """The bot holds another key, and that one is good: OpenWeather takes
        it now, or took it before and does not answer now."""
        rec = self._record()
        if rec is None or rec['key'] == key:
            return False
        check = self._check(rec['key'], one_call=False, deadline=time.monotonic() + ANSWER_S)
        if check.status == 'unreachable':
            return bool(rec.get('accepted_at'))
        return check.status == 'ok'

    def clear(self, admin_id: str) -> Tuple[int, dict]:
        """Forget the key: the site goes back to the weather it finds itself."""
        with self._lock:
            try:
                removed = secret_store.remove_openweather_record(self.data_dir)
            except OSError as e:
                logger.error(f"site weather: the key's file was not removed ({type(e).__name__})")
                return 500, _error('write', f'Не смог удалить ключ ({type(e).__name__}).')
            self._rec, self._loaded = None, True
            self._said, self._one_call = None, ''
            self._noted = 'ok'
        if removed:
            self.db.log_admin_action(str(admin_id), 'openweather_key_removed', 'openweather', '')
            logger.info(f"site weather: OpenWeather key removed from the dashboard by {admin_id}")
        return 200, {'ok': True, 'removed': removed}

    # ---- the site ----

    def answer(self, lat: str, lon: str, *,
               deadline: Optional[float] = None) -> Tuple[int, Optional[dict]]:
        """What ``GET /api/site/weather/<lat>/<lon>`` says: ``(status, body)``.

        404 without a key, or while OpenWeather refuses it: as if there were
        no such route, and the page does not ask again for an hour.
        429 past the minute's limit, 502 when OpenWeather gave no weather.
        """
        deadline = deadline if deadline is not None else time.monotonic() + ANSWER_S
        rec = self._record()
        now = self._clock()
        with self._lock:
            self._asked_at = now
            if rec is None or (self._said is not None and self._said.status == 'refused'
                               and now - self._said_at < RETRY_REFUSED_S):
                return 404, None
            while self._recent and now - self._recent[0] >= 60:
                self._recent.popleft()
            if len(self._recent) >= FREE_PER_MINUTE:
                return 429, None
            one_call = self._one_call_is_due(now)
        key, where = rec['key'], {'lat': lat, 'lon': lon, 'units': 'metric'}
        weather, word = None, ''
        if one_call:
            weather, word = self._from_one_call(key, where, deadline)
            self._save_calls()
        try:
            if weather is None:
                weather = self._from_free(key, where, deadline)
        except Refused:
            self._heard(key, KeyCheck('refused'))
            return 404, None
        except TooMany:
            self._heard(key, KeyCheck('unreachable', LIMIT_WORDS, word))
            return 429, None
        except NoAnswer as e:
            self._heard(key, KeyCheck('unreachable', str(e), word))
            return 502, None
        self._heard(key, KeyCheck('ok', one_call=word))
        return 200, {'at': int(now), **weather}

    def _from_one_call(self, key: str, where: dict, deadline: float) -> Tuple[Optional[dict], str]:
        """``(weather, 'ok')``, or None and a key of ONE_CALL_PAUSE_S."""
        try:
            current = self._get(ONE_CALL + 'current', where, key, deadline)
            hourly = self._get(ONE_CALL + 'timeline/1h', where, key, deadline)
            now, hours = _records(current, 'data')[0], _records(hourly, 'data')
            if not _is_number(now.get('temp')):
                raise NoAnswer('ответ не о погоде')
        except Refused:
            return None, 'refused'
        except TooMany:
            return None, 'limit'
        except NoAnswer as e:
            logger.warning(f"site weather: One Call gave nothing ({e}), the free endpoints answer")
            return None, 'error'
        return {
            'api': '4.0',
            'current': {'timezone_offset': current.get('timezone_offset'),
                        'data': [_pick(now, _ONE_CALL_FIELDS)]},
            'hourly': {'data': [_pick(h, _ONE_CALL_FIELDS) for h in hours[:HOURS]]},
            'alerts': self._alerts_of(now.get('alerts'), key, deadline),
        }, 'ok'

    def _alerts_of(self, ids, key: str, deadline: float) -> list:
        """The warnings by their ids. One that does not come is left out: the
        weather matters more, and the next answer asks for it again."""
        out = []
        ids = [i for i in ids if isinstance(i, str) and i] if isinstance(ids, list) else []
        for alert_id in ids[:ALERTS_MAX]:
            now = self._clock()
            with self._lock:
                until, alert = self._alerts.get(alert_id, (0, None))
            if now >= until:
                try:
                    body = self._get(ONE_CALL + 'alert/' + quote(alert_id, safe=''), {},
                                     key, deadline)
                    found = _records(body, 'data')[0] if 'data' in body else body
                except (Refused, TooMany, NoAnswer):
                    continue
                alert = _pick(found, _ALERT_FIELDS)
                with self._lock:
                    if len(self._alerts) >= ALERT_KEEP_MAX:
                        self._alerts.clear()
                    self._alerts[alert_id] = (now + ALERT_KEEP_S, alert)
            out.append(alert)
        return out

    def _from_free(self, key: str, where: dict, deadline: float) -> dict:
        now = self._get(WEATHER, where, key, deadline)
        forecast = self._get(FORECAST, {**where, 'cnt': STEPS}, key, deadline)
        main, sun = now.get('main'), now.get('sys')
        if not isinstance(main, dict) or not _is_number(main.get('temp')):
            raise NoAnswer('ответ не о погоде')
        return {
            'api': '2.5',
            'current': {**_pick(now, _FREE_FIELDS), 'timezone': now.get('timezone'),
                        'sys': _pick(sun if isinstance(sun, dict) else {}, ('sunrise', 'sunset'))},
            'forecast': {'list': [_pick(s, _FREE_FIELDS)
                                  for s in _records(forecast, 'list')[:STEPS]]},
        }
