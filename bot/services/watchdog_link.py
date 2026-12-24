"""The bot's half of its watchdog's settings (Settings → «Сторож бота»).

The watchdog (scripts/bot_watchdog.py, a timer on DE; AGENTS.md §83,
docs/flows/11-monitoring-dpi.md part 10) pages the owner through a SEPARATE
bot when this one goes silent. The owner does not type that bot's token into
a server's terminal: it goes in here, through the dashboard, and the
watchdog fetches it.

How the token travels:

1. The page seals it (bot/utils/token_envelope.py), as it seals the main
   bot's own token (§54).
2. ``apply`` checks it: a bot token, of ANOTHER bot (the main bot's token
   must never leave entry, and a watchdog that speaks with it says nothing
   when it is revoked), accepted by Telegram (getMe through the bot's
   proxies), and able to post: a test line goes to the topic with it, so a
   bot that was not added to the forum is found here and not at the first
   outage.
3. What is not secret is kept in ``app_settings``: the chat, the topic, the
   watchdog bot's name, the fingerprint of the watchdog's key, a version
   number. The token itself is held in this process's memory only, for
   PENDING_TTL_S at most: it reaches neither entry's disk nor the backup.
4. The watchdog asks ``GET /api/watchdog/settings?have=<version>`` every
   minute with its key in the Authorization header (``handout``). The key
   was made on DE and never leaves it; the owner pasted its sha256 here. A
   request that came through a proxy (exit's Caddy, Cloudflare) is refused
   whatever its key: there the token would be read in the middle.
5. While the watchdog holds an older version it is given the new one: the
   chat, the topic and the token together. A version never travels without
   its token: once the token is gone from here (nobody came in time, the
   bot restarted), there is nothing to hand out until the owner enters it
   again. So when the watchdog names a version back, it holds that
   version's token: the copy here is dropped and the record says when it
   was taken, also after a restart in between.

Every change comes with the token: the bot does not keep it, so it cannot
test a new topic without it, and a reinstalled DE has neither key nor token.
"""

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Optional, Tuple

import requests

from bot.config.secret_store import bot_id_of
from bot.services.bot_token import TokenCheck, check_token
from bot.utils.token_envelope import ChallengeStore, EnvelopeError

logger = logging.getLogger(__name__)

SETTING_KEY = 'watchdog_link'
RECORD_VERSION = 1
# The watchdog asks every minute; a quarter of an hour covers a tunnel that
# was down when the owner pressed the button.
PENDING_TTL_S = 900
AUTH_SCHEME = 'nekowatchdog'
# Headers a reverse proxy adds. A request the watchdog sends through DE's
# tunnel carries none of them.
PROXY_HEADERS = ('X-Forwarded-For', 'Forwarded', 'X-Real-IP', 'CF-Connecting-IP', 'CF-Ray', 'Via')
POST_TIMEOUT_S = 10
POST_ATTEMPTS = 2  # per proxy
TEST_TEXT = ('🛡 Проверка: бот-сторож может писать в этот топик. '
             'Сторож на DE заберёт токен сам и напишет сюда, что подключён.')
_FINGERPRINT_RE = re.compile(r'[0-9a-f]{64}')


def fingerprint_of(key: str) -> str:
    """The sha256 of the watchdog's key as its file holds it: the same
    function as ``fingerprint`` in scripts/bot_watchdog.py (a test keeps
    the two equal)."""
    return hashlib.sha256(key.encode('utf-8', 'replace')).hexdigest()


def _proxy_label(entry: Optional[str]) -> str:
    if entry is None:
        return 'env'
    if entry == 'direct':
        return 'direct'
    return entry.split('@')[-1]


def post_test(token: str, chat_id: int, thread_id: Optional[int], text: str = TEST_TEXT, *,
              timeout: float = POST_TIMEOUT_S, attempts: int = POST_ATTEMPTS) -> TokenCheck:
    """sendMessage with the watchdog bot's ``token`` through the
    TG_PROXY_URLS entries, in order (entry cannot reach Telegram itself).

    ``ok``: Telegram took the message. ``rejected``: Telegram answered and
    refused (the bot is not in the group, the topic does not exist, it may
    not write there, the token is wrong); ``detail`` is Telegram's own
    description. ``unreachable``: no entry got an answer. A request error
    is reported by its type only: requests puts the URL, and the token in
    it, into its messages.
    """
    pool = [p.strip() for p in os.environ.get('TG_PROXY_URLS', '').split(',') if p.strip()]
    entries = pool or [None]
    url = f'https://api.telegram.org/bot{token}/sendMessage'
    payload = {'chat_id': chat_id, 'text': text,
               'link_preview_options': {'is_disabled': True}}
    if thread_id:
        payload['message_thread_id'] = thread_id
    failures = []
    session = requests.Session()
    if pool:
        session.trust_env = False
    try:
        for entry in entries:
            kwargs = {'timeout': timeout}
            if entry is not None:
                kwargs['proxies'] = ({} if entry == 'direct'
                                     else {'http': entry, 'https': entry})
            why = 'нет ответа'
            for _ in range(max(1, attempts)):
                try:
                    r = session.post(url, json=payload, **kwargs)
                except requests.RequestException as e:
                    why = type(e).__name__
                    continue
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                if r.status_code == 200 and body.get('ok') is True:
                    return TokenCheck('ok')
                description = str(body.get('description') or f'HTTP {r.status_code}')
                description = description.replace(token, '[token]')[:160]
                if r.status_code in (400, 401, 403, 404):
                    return TokenCheck('rejected', detail=description)
                why = description
            failures.append(f'{why} через {_proxy_label(entry)}')
    finally:
        session.close()
    return TokenCheck('unreachable', detail='; '.join(failures) or 'нет ответа')


def _now_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _error(code: str, message: str) -> dict:
    return {'ok': False, 'error': code, 'message': message}


def _int_or_none(value) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r'-?[0-9]{1,20}', value.strip()):
        return int(value.strip())
    return None


class WatchdogLink:
    """What the dashboard shows of the watchdog, the one way to give it a
    token, and what the watchdog is handed when it asks."""

    def __init__(self, config, db, *, check: Callable = check_token,
                 post: Callable = post_test, challenges: Optional[ChallengeStore] = None,
                 clock: Callable = time.time):
        self.config = config
        self.db = db
        self._check = check
        self._post = post
        self._challenges = challenges or ChallengeStore()
        self._clock = clock
        self._lock = threading.Lock()        # the fields below
        self._applying = threading.Lock()    # one change at a time
        self._pending: Optional[dict] = None  # token, version, until
        self._seen_at: Optional[float] = None
        self._seen_have = 0

    # ---- the record ----

    def _load(self) -> dict:
        """The saved record, or {} when there is none (or it is not ours)."""
        try:
            raw = self.db.get_setting(SETTING_KEY)
            rec = json.loads(raw) if isinstance(raw, str) and raw else None
        except (ValueError, TypeError):
            rec = None
        except Exception as e:  # noqa: BLE001: a Mock db, a locked sqlite
            logger.warning(f"watchdog link: the record did not load ({type(e).__name__})")
            rec = None
        if not isinstance(rec, dict) or rec.get('v') != RECORD_VERSION:
            return {}
        version, chat, fp = rec.get('version'), rec.get('chat_id'), rec.get('key_sha256')
        if (not isinstance(version, int) or isinstance(version, bool) or version < 1
                or not isinstance(chat, int) or isinstance(chat, bool)
                or not isinstance(fp, str) or not _FINGERPRINT_RE.fullmatch(fp)):
            return {}
        return rec

    def _save(self, rec: dict) -> bool:
        try:
            return bool(self.db.set_setting(SETTING_KEY, json.dumps(rec, ensure_ascii=False)))
        except Exception as e:  # noqa: BLE001
            logger.error(f"watchdog link: the record did not save ({type(e).__name__})")
            return False

    def _expire(self, now: float) -> None:
        """Drop a token nobody came for. Under the lock."""
        if self._pending is not None and now >= self._pending['until']:
            logger.warning("watchdog link: the watchdog did not fetch the token in "
                           f"{PENDING_TTL_S // 60} min; it is forgotten")
            self._pending = None

    def _main_bot_id(self) -> Optional[int]:
        return bot_id_of(getattr(self.config, 'BOT_TOKEN', None))

    def _forum_chat(self) -> Optional[int]:
        return _int_or_none(getattr(self.config, 'FORUM_GROUP_ID', None))

    def _default_thread(self) -> Optional[int]:
        thread = _int_or_none(getattr(self.config, 'TOPIC_AI', None))
        return thread if thread and thread > 0 else None

    # ---- the dashboard ----

    def status(self) -> dict:
        """What the block shows. Never the token, never the key; of the
        fingerprint, its first eight characters."""
        rec = self._load()
        now = self._clock()
        with self._lock:
            self._expire(now)
            pending, seen = self._pending, self._seen_at
        waiting = bool(rec and pending and pending['version'] == rec['version'])
        if not rec:
            token_state = 'none'
        elif rec.get('picked_at'):
            token_state = 'picked'
        elif waiting:
            token_state = 'waiting'
        else:
            token_state = 'lost'        # nobody came in time, or the bot restarted
        return {
            'configured': bool(rec),
            'bot_id': rec.get('bot_id'),
            'username': rec.get('username') or None,
            'chat_id': rec.get('chat_id'),
            'thread_id': rec.get('thread_id'),
            'version': rec.get('version', 0),
            'set_at': rec.get('set_at'),
            'set_by': rec.get('set_by'),
            'picked_at': rec.get('picked_at'),
            'token_state': token_state,
            'waits_s': max(0, int(pending['until'] - now)) if waiting else None,
            'fingerprint': (rec.get('key_sha256') or '')[:8] or None,
            'seen_age_s': max(0, int(now - seen)) if seen is not None else None,
            'main_bot_id': self._main_bot_id(),
            'default_chat_id': self._forum_chat(),
            'default_thread_id': self._default_thread(),
        }

    def challenge(self) -> dict:
        return self._challenges.new()

    def apply(self, admin_id: str, body) -> Tuple[int, dict]:
        """``(http_status, body)``. Nothing is kept unless every check passes."""
        if not isinstance(body, dict):
            return 400, _error('envelope', 'Пустой запрос — обнови страницу.')
        if not self._applying.acquire(blocking=False):
            return 409, _error('busy', 'Предыдущая проверка ещё идёт — подожди несколько секунд.')
        try:
            return self._apply(str(admin_id), body)
        finally:
            self._applying.release()

    def _apply(self, admin_id: str, body: dict) -> Tuple[int, dict]:
        try:
            raw = self._challenges.open(body.get('id'), body.get('A'),
                                        body.get('ct'), body.get('tag'))
            token = raw.decode('utf-8').strip()
        except (EnvelopeError, UnicodeDecodeError) as e:
            why = e if isinstance(e, EnvelopeError) else type(e).__name__
            logger.warning(f"watchdog link: sealed token rejected ({why})")
            return 400, _error('envelope', 'Не удалось расшифровать токен — '
                               'обнови страницу и вставь его ещё раз.')
        new_id = bot_id_of(token)
        if new_id is None:
            return 400, _error('format', 'Это не токен бота: он выглядит как '
                               '123456789:AAE… (цифры, двоеточие, 35 символов).')
        main = getattr(self.config, 'BOT_TOKEN', None)
        main_id = self._main_bot_id()
        if new_id == main_id or (isinstance(main, str)
                                 and hmac.compare_digest(token.encode(), main.encode())):
            return 409, _error('main_bot', (
                'Это токен основного бота. Сторожу нужен отдельный бот: когда основной '
                'молчит или его токен отозван, сторож должен писать своим. Заведи нового '
                'в @BotFather (/newbot) и добавь его в форум-группу.'))

        rec = self._load()
        given = body.get('fingerprint')
        if given is None or (isinstance(given, str) and not given.strip()):
            fp = rec.get('key_sha256')
            if not fp:
                return 400, _error('fingerprint', (
                    'Нужен отпечаток ключа сторожа: 64 знака, их печатает установщик на DE '
                    '(install_bot_watchdog.sh --fingerprint).'))
        else:
            fp = given.strip().lower() if isinstance(given, str) else ''
            if not _FINGERPRINT_RE.fullmatch(fp):
                return 400, _error('fingerprint', 'Отпечаток ключа — это 64 знака 0–9 и a–f. '
                                   'Сам ключ сюда вставлять не нужно.')

        chat_id = self._forum_chat()
        if chat_id is None:
            return 400, _error('no_forum', 'У бота не задана форум-группа (FORUM_GROUP_ID): '
                               'сторожу некуда писать.')
        given_thread = body.get('thread_id')
        if given_thread is None or given_thread == '':
            thread_id = self._default_thread()
        else:
            thread_id = _int_or_none(given_thread)
            if thread_id is None or thread_id < 0:
                return 400, _error('thread', 'Топик — это его номер (число) или пусто.')
            thread_id = thread_id or None

        check = self._check(token)
        if check.status == 'rejected':
            return 400, _error('rejected', f'Telegram не принял токен ({check.detail}). '
                               'Ничего не менял.')
        if check.status != 'ok':
            return 503, _error('unreachable', f'До Telegram не достучаться ({check.detail}). '
                               'Ничего не менял — попробуй ещё раз.')
        if check.bot.get('id') != new_id:
            return 409, _error('other_bot', 'Telegram говорит, что это токен другого бота. '
                               'Ничего не менял.')
        username = str(check.bot.get('username') or '')

        sent = self._post(token, chat_id, thread_id)
        if sent.status == 'rejected':
            where = f'топик {thread_id}' if thread_id else 'группу'
            return 409, _error('cannot_post', (
                f'Бот-сторож @{username} не смог написать в {where} ({sent.detail}). '
                'Добавь его в форум-группу и разреши писать в этот топик. Ничего не менял.'))
        if sent.status != 'ok':
            return 503, _error('unreachable', f'До Telegram не достучаться ({sent.detail}). '
                               'Ничего не менял — попробуй ещё раз.')

        now = self._clock()
        with self._lock:
            version = max(rec.get('version', 0), self._seen_have) + 1
        new = {
            'v': RECORD_VERSION,
            'version': version,
            'chat_id': chat_id,
            'thread_id': thread_id,
            'bot_id': new_id,
            'username': username,
            'key_sha256': fp,
            'set_at': _now_iso(now),
            'set_by': admin_id,
            'picked_at': None,
        }
        if not self._save(new):
            return 500, _error('write', 'Не смог сохранить настройки сторожа. Ничего не менял.')
        with self._lock:
            self._pending = {'token': token, 'version': version,
                             'until': now + PENDING_TTL_S}
        try:
            self.db.log_admin_action(admin_id, 'watchdog_token_set', f'bot:{new_id}',
                                     f'@{username}; topic {thread_id}; key {fp[:8]}')
        except Exception as e:  # noqa: BLE001
            logger.warning(f"watchdog link: audit row failed: {e}")
        logger.warning(f"watchdog bot set from the dashboard by {admin_id} "
                       f"(bot {new_id} @{username}, topic {thread_id}, version {version})")
        return 200, {'ok': True, 'bot': {'id': new_id, 'username': username},
                     'version': version, 'thread_id': thread_id, 'waits_s': PENDING_TTL_S}

    # ---- the watchdog ----

    def handout(self, key, have, *, proxied: bool) -> Tuple[int, Optional[dict]]:
        """What ``GET /api/watchdog/settings`` answers: ``(status, body)``.

        404 until a fingerprint was given here: as if there were no route.
        403 to a request that came through a proxy, and to any other key.
        """
        rec = self._load()
        if not rec:
            return 404, None
        if proxied:
            return 403, {'error': 'proxied'}
        if not isinstance(key, str) or not key or not hmac.compare_digest(
                fingerprint_of(key).encode(), rec['key_sha256'].encode()):
            return 403, {'error': 'key'}
        have = have if isinstance(have, int) and not isinstance(have, bool) and have > 0 else 0
        now = self._clock()
        version = rec['version']
        picked = lost = False
        with self._lock:
            self._seen_at = now
            self._seen_have = max(self._seen_have, have)
            self._expire(now)
            pending = self._pending
            if have >= version:
                body = {'version': version}
                if pending and pending['version'] <= have:
                    self._pending = None
                # It can name this version only if it was handed it, and a
                # version is handed out only with its token: it has written
                # the token down. True after a restart of this bot as well.
                picked = have == version and not rec.get('picked_at')
            elif pending and pending['version'] == version:
                body = {'version': version, 'chat_id': rec['chat_id'],
                        'thread_id': rec.get('thread_id'), 'token': pending['token']}
            else:
                # The token of the new version is gone from here: nothing to
                # hand out. The watchdog keeps what it has; the dashboard
                # asks the owner to enter the token again. That holds for a
                # watchdog that once took this version and lost its file
                # (DE reinstalled with its key kept) as well.
                body = {'version': have}
                lost = bool(rec.get('picked_at'))
        if lost:
            rec['picked_at'] = None
            self._save(rec)
            logger.warning(f"watchdog link: the watchdog asks with version {have} after it "
                           f"took {version}: it lost its settings; the token is needed again")
        if picked:
            rec['picked_at'] = _now_iso(now)
            self._save(rec)
            logger.warning(f"watchdog link: the watchdog took version {version}; "
                           "the token is forgotten here")
        return 200, body
