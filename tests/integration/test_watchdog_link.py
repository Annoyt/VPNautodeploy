"""The bot's half of its watchdog's settings: Settings → «Сторож бота»
(bot/services/watchdog_link.py; AGENTS.md §83; docs/flows/11-monitoring-dpi.md,
part 10).

On a real sqlite and, for the routes, the real WebAppServer on the runner the
bot serves it with. Telegram is two fakes (getMe, the test message). What is
pinned:
  * the token is taken only sealed, only of ANOTHER bot, only when Telegram
    accepts it and it can post to the topic; a refusal keeps nothing;
  * the token lives in the process's memory: no setting, no audit row, no
    log line, no status and no answer to the dashboard ever carries it;
  * the watchdog is handed a version only together with its token, to the
    right key only, never through a proxy; once it names the version back
    the token is gone from the bot, also after a restart in between;
  * /health says how long ago Telegram last answered the bot, and nothing
    in a process that never called Telegram.
"""

import hashlib
import importlib.util
import json
import logging
import socket
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import aiohttp
import pytest
from aiohttp import web

from bot.core import telegram_client
from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.services import watchdog_link as wl
from bot.services.bot_token import TokenCheck
from bot.utils.admin_token import make_admin_token
from bot.utils.token_envelope import seal

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

REPO = Path(__file__).resolve().parents[2]
# Not real tokens: the shape of one, and a marker a leak would show.
MAIN = '7000000001:AAE' + 'm' * 32
WATCH = '7000000002:AAE-watchdog-MARKER-not-a-real-token-x'
WATCH_2 = '7000000002:AAE-watchdog-MARKER-second-token-xxxx'
KEY = 'ab' * 32
FP = hashlib.sha256(KEY.encode()).hexdigest()
ADMIN = '42'
CHAT, TOPIC = -1001234567890, 77
T0 = 1_766_570_400.0


class Telegram:
    """getMe and the test message, as the two fakes the service takes."""

    def __init__(self):
        self.checked, self.posted = [], []
        self.check_answer = None
        self.post_answer = TokenCheck('ok')

    def check(self, token, **kw):
        self.checked.append(token)
        if self.check_answer is not None:
            return self.check_answer
        return TokenCheck('ok', {'id': int(token.split(':')[0]), 'username': 'neko_watch_bot',
                                 'first_name': 'Watch'})

    def post(self, token, chat_id, thread_id, text=wl.TEST_TEXT, **kw):
        self.posted.append((token, chat_id, thread_id, text))
        return self.post_answer


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def config():
    return SimpleNamespace(BOT_TOKEN=MAIN, FORUM_GROUP_ID=str(CHAT), TOPIC_AI=TOPIC,
                           is_admin=lambda uid: str(uid) == ADMIN)


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


@pytest.fixture
def tg():
    return Telegram()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def link(config, db, tg, clock):
    return wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)


def sealed(link, token, **extra):
    return {**seal(link.challenge(), token.encode()), **extra}


def give(link, token=WATCH, **extra):
    extra.setdefault('fingerprint', FP)
    return link.apply(ADMIN, sealed(link, token, **extra))


def stored(db):
    raw = db.get_setting(wl.SETTING_KEY)
    return json.loads(raw) if raw else None


def everything_on_disk(db) -> str:
    """Every value of every table, as text."""
    conn = sqlite3.connect(db.db_path)
    try:
        out = []
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            out += [repr(row) for row in conn.execute(f'SELECT * FROM "{name}"')]
        return '\n'.join(out)
    finally:
        conn.close()


# ------------------------------------------------------------ the dashboard

class TestApply:

    def test_a_good_token_is_checked_tried_and_held(self, link, db, tg):
        status, body = give(link)
        assert status == 200, body
        assert body == {'ok': True, 'bot': {'id': 7000000002, 'username': 'neko_watch_bot'},
                        'version': 1, 'thread_id': TOPIC, 'waits_s': wl.PENDING_TTL_S}
        assert tg.checked == [WATCH]
        assert tg.posted == [(WATCH, CHAT, TOPIC, wl.TEST_TEXT)]
        assert stored(db) == {
            'v': 1, 'version': 1, 'chat_id': CHAT, 'thread_id': TOPIC, 'bot_id': 7000000002,
            'username': 'neko_watch_bot', 'key_sha256': FP, 'set_at': '2025-12-24T10:00:00Z',
            'set_by': ADMIN, 'picked_at': None}
        s = link.status()
        assert (s['configured'], s['token_state'], s['waits_s']) == (True, 'waiting', 900)
        assert (s['username'], s['chat_id'], s['thread_id'], s['version']) == (
            'neko_watch_bot', CHAT, TOPIC, 1)
        assert s['fingerprint'] == FP[:8] and s['main_bot_id'] == 7000000001

    def test_the_token_reaches_no_disk_no_log_and_no_answer(self, link, db, caplog):
        with caplog.at_level(logging.DEBUG):
            status, body = give(link)
            link.status()
            link.handout('wrong-key', 0, proxied=False)
        assert status == 200
        for text in (everything_on_disk(db), caplog.text, json.dumps(body),
                     json.dumps(link.status())):
            assert 'MARKER' not in text and WATCH not in text
        # the audit row says who, which bot, which topic, and the key by its start
        conn = sqlite3.connect(db.db_path)
        rows = conn.execute("SELECT admin_id, action, target_id, details FROM admin_actions").fetchall()
        conn.close()
        assert rows == [(ADMIN, 'watchdog_token_set', 'bot:7000000002',
                         f'@neko_watch_bot; topic {TOPIC}; key {FP[:8]}')]
        # and neither the key nor the whole fingerprint is shown
        assert FP not in json.dumps(link.status()) and KEY not in everything_on_disk(db)

    @pytest.mark.parametrize('token', [MAIN, '7000000001:AAE' + 'z' * 32])
    def test_the_main_bots_token_is_refused_before_anything_is_asked(self, link, db, tg, token):
        status, body = give(link, token)
        assert (status, body['error']) == (409, 'main_bot')
        assert tg.checked == [] and tg.posted == [] and stored(db) is None
        assert link.status()['token_state'] == 'none'

    @pytest.mark.parametrize('token', ['not a token', '123:short', '7000000002:' + 'x' * 29, ''])
    def test_what_is_not_a_token(self, link, db, tg, token):
        if not token:
            status, body = link.apply(ADMIN, {'id': 'x', 'A': '2', 'ct': '', 'tag': ''})
        else:
            status, body = give(link, token)
        assert status == 400 and body['error'] in ('format', 'envelope')
        assert tg.checked == [] and stored(db) is None

    def test_an_envelope_opens_once(self, link, tg):
        body = sealed(link, WATCH, fingerprint=FP)
        assert link.apply(ADMIN, body)[0] == 200
        status, again = link.apply(ADMIN, body)
        assert (status, again['error']) == (400, 'envelope')
        assert link.apply(ADMIN, 'not a dict')[0] == 400
        assert link.apply(ADMIN, {**sealed(link, WATCH), 'tag': 'AAAA'})[0] == 400
        assert len(tg.checked) == 1

    def test_the_fingerprint_is_needed_once_and_kept(self, link, db):
        status, body = link.apply(ADMIN, sealed(link, WATCH))
        assert (status, body['error']) == (400, 'fingerprint')
        assert stored(db) is None
        assert give(link)[0] == 200
        # a later change without one keeps the one the bot has
        for blank in (None, '', '   '):
            assert link.apply(ADMIN, sealed(link, WATCH_2, fingerprint=blank))[0] == 200
        assert stored(db)['key_sha256'] == FP and stored(db)['version'] == 4

    @pytest.mark.parametrize('given, kept', [(FP.upper(), FP), (f'  {FP}\n', FP)])
    def test_a_fingerprint_is_taken_in_any_case_and_spacing(self, link, db, given, kept):
        assert give(link, fingerprint=given)[0] == 200
        assert stored(db)['key_sha256'] == kept

    @pytest.mark.parametrize('bad', [KEY[:-1], 'g' * 64, FP + 'ab', 12345, ['x']])
    def test_what_is_not_a_fingerprint(self, link, db, tg, bad):
        status, body = give(link, fingerprint=bad)
        assert (status, body['error']) == (400, 'fingerprint')
        assert tg.checked == [] and stored(db) is None

    @pytest.mark.parametrize('given, used', [(None, TOPIC), ('', TOPIC), (5, 5), ('412', 412),
                                             (0, None), ('0', None)])
    def test_the_topic(self, link, db, tg, given, used):
        status, body = give(link, thread_id=given)
        assert status == 200 and body['thread_id'] == used
        assert tg.posted[-1][1:3] == (CHAT, used) and stored(db)['thread_id'] == used

    @pytest.mark.parametrize('bad', ['five', -3, 1.5, True, '12a', [1]])
    def test_what_is_not_a_topic(self, link, db, tg, bad):
        status, body = give(link, thread_id=bad)
        assert (status, body['error']) == (400, 'thread')
        assert tg.checked == [] and stored(db) is None

    def test_a_bot_without_a_topic_of_its_own_writes_to_the_group(self, config, db, tg, clock):
        config.TOPIC_AI = 0
        link = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
        assert give(link)[1]['thread_id'] is None
        assert link.status()['default_thread_id'] is None

    @pytest.mark.parametrize('forum', [None, '', 'the-forum'])
    def test_no_forum_group_no_watchdog(self, config, db, tg, clock, forum):
        config.FORUM_GROUP_ID = forum
        link = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
        status, body = give(link)
        assert (status, body['error']) == (400, 'no_forum')
        assert tg.checked == [] and stored(db) is None

    @pytest.mark.parametrize('answer, status, error', [
        (TokenCheck('rejected', detail='Unauthorized'), 400, 'rejected'),
        (TokenCheck('unreachable', detail='ConnectTimeout через 172.17.0.1:19888'), 503,
         'unreachable'),
        (TokenCheck('ok', {'id': 7000000009, 'username': 'someone_else_bot'}), 409, 'other_bot'),
    ])
    def test_what_telegram_says_of_the_token(self, link, db, tg, answer, status, error):
        tg.check_answer = answer
        got, body = give(link)
        assert (got, body['error']) == (status, error)
        assert tg.posted == [] and stored(db) is None and link.status()['token_state'] == 'none'

    def test_a_bot_that_cannot_write_there_is_found_now(self, link, db, tg):
        tg.post_answer = TokenCheck('rejected', detail='Forbidden: bot is not a member of the '
                                                       'supergroup chat')
        status, body = give(link)
        assert (status, body['error']) == (409, 'cannot_post')
        assert '@neko_watch_bot' in body['message'] and 'not a member' in body['message']
        assert f'топик {TOPIC}' in body['message']
        assert stored(db) is None and link.status()['token_state'] == 'none'
        tg.post_answer = TokenCheck('unreachable', detail='ProxyError через env')
        assert give(link)[0] == 503 and stored(db) is None

    def test_a_refusal_keeps_what_was_there(self, link, db, tg):
        assert give(link)[0] == 200
        before = stored(db)
        tg.post_answer = TokenCheck('rejected', detail='Bad Request: message thread not found')
        assert give(link, WATCH_2, thread_id=999)[0] == 409
        assert stored(db) == before
        # and the token that waits is still the first one
        assert link.handout(KEY, 0, proxied=False)[1]['token'] == WATCH

    def test_every_change_is_a_new_version_that_waits_again(self, link, db, clock):
        assert give(link)[1]['version'] == 1
        link.handout(KEY, 0, proxied=False)
        link.handout(KEY, 1, proxied=False)
        assert stored(db)['picked_at'] == '2025-12-24T10:00:00Z'
        clock.now += 3600
        status, body = give(link, WATCH_2, thread_id=5)
        assert (status, body['version']) == (200, 2)
        assert stored(db)['picked_at'] is None and stored(db)['set_at'] == '2025-12-24T11:00:00Z'
        assert link.status()['token_state'] == 'waiting'

    def test_one_change_at_a_time(self, link, db):
        assert link._applying.acquire(blocking=False)
        try:
            status, body = give(link)
        finally:
            link._applying.release()
        assert (status, body['error']) == (409, 'busy') and stored(db) is None
        assert give(link)[0] == 200

    def test_a_record_that_did_not_save_holds_no_token(self, link, db, monkeypatch):
        monkeypatch.setattr(db, 'set_setting', lambda key, value: False)
        status, body = give(link)
        assert (status, body['error']) == (500, 'write')
        assert link._pending is None

    def test_a_record_that_is_not_ours_is_no_record(self, link, db):
        for junk in ('not json', '[]', '{"v": 2, "version": 1}',
                     json.dumps({'v': 1, 'version': 1, 'chat_id': CHAT, 'key_sha256': 'short'}),
                     json.dumps({'v': 1, 'version': True, 'chat_id': CHAT, 'key_sha256': FP})):
            db.set_setting(wl.SETTING_KEY, junk)
            assert link.status()['configured'] is False
            assert link.handout(KEY, 0, proxied=False) == (404, None)


# ------------------------------------------------------------- the watchdog

class TestHandout:

    def test_nothing_until_a_fingerprint_was_given(self, link):
        assert link.handout(KEY, 0, proxied=False) == (404, None)
        assert link.status()['seen_age_s'] is None

    def test_the_new_version_comes_with_its_token(self, link):
        give(link)
        assert link.handout(KEY, 0, proxied=False) == (200, {
            'version': 1, 'chat_id': CHAT, 'thread_id': TOPIC, 'token': WATCH})
        # a lost answer costs nothing: it is handed out again
        assert link.handout(KEY, 0, proxied=False)[1]['token'] == WATCH
        assert link.status()['token_state'] == 'waiting'

    def test_named_back_it_is_forgotten_here(self, link, db, clock):
        give(link)
        link.handout(KEY, 0, proxied=False)
        clock.now += 61
        assert link.handout(KEY, 1, proxied=False) == (200, {'version': 1})
        assert link._pending is None
        assert stored(db)['picked_at'] == '2025-12-24T10:01:01Z'
        s = link.status()
        assert (s['token_state'], s['picked_at'], s['waits_s']) == (
            'picked', '2025-12-24T10:01:01Z', None)
        # the next minutes change nothing
        clock.now += 60
        assert link.handout(KEY, 1, proxied=False) == (200, {'version': 1})
        assert stored(db)['picked_at'] == '2025-12-24T10:01:01Z'

    def test_never_through_a_proxy_whatever_the_key(self, link):
        give(link)
        assert link.handout(KEY, 0, proxied=True) == (403, {'error': 'proxied'})
        assert link.status()['seen_age_s'] is None and link._pending is not None

    @pytest.mark.parametrize('key', ['', 'cd' * 32, KEY.upper(), KEY + ' ', FP, None, 7, b'ab'])
    def test_any_other_key_is_refused(self, link, key):
        give(link)
        assert link.handout(key, 0, proxied=False) == (403, {'error': 'key'})
        assert link.status()['seen_age_s'] is None      # a stranger is not the watchdog

    def test_the_bot_keeps_the_fingerprint_never_the_key(self, link, db):
        give(link)
        link.handout(KEY, 0, proxied=False)
        assert KEY not in everything_on_disk(db) and FP in everything_on_disk(db)

    def test_a_token_nobody_came_for_is_forgotten(self, link, clock, caplog):
        give(link)
        clock.now += wl.PENDING_TTL_S - 1
        assert link.status()['waits_s'] == 1
        clock.now += 1
        with caplog.at_level(logging.WARNING):
            assert link.handout(KEY, 0, proxied=False) == (200, {'version': 0})
        assert 'did not fetch the token' in caplog.text and 'MARKER' not in caplog.text
        assert link._pending is None and link.status()['token_state'] == 'lost'
        # the owner enters it again: the next version, with its token
        assert give(link)[1]['version'] == 2
        assert link.handout(KEY, 0, proxied=False)[1] == {
            'version': 2, 'chat_id': CHAT, 'thread_id': TOPIC, 'token': WATCH}

    def test_a_version_never_travels_without_its_token(self, link, clock):
        # the watchdog holds version 1; version 2's token expired before it came
        give(link)
        link.handout(KEY, 0, proxied=False)
        link.handout(KEY, 1, proxied=False)
        give(link, WATCH_2, thread_id=5)
        clock.now += wl.PENDING_TTL_S
        assert link.handout(KEY, 1, proxied=False) == (200, {'version': 1})
        assert link.status()['token_state'] == 'lost'

    def test_a_restart_between_the_handout_and_the_answer(self, config, db, tg, clock):
        first = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
        give(first)
        assert first.handout(KEY, 0, proxied=False)[1]['token'] == WATCH
        # the bot restarts: its memory is gone, the record is not
        second = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
        assert second.status()['token_state'] == 'lost'
        # the watchdog names the version: it could only have been handed it whole
        assert second.handout(KEY, 1, proxied=False) == (200, {'version': 1})
        assert second.status()['token_state'] == 'picked'

    def test_a_restart_before_the_watchdog_came(self, config, db, tg, clock):
        give(wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock))
        second = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
        assert second.handout(KEY, 0, proxied=False) == (200, {'version': 0})
        assert second.status()['token_state'] == 'lost'

    def test_a_watchdog_that_lost_what_it_took_is_seen(self, link, db):
        # DE reinstalled with its key kept: it asks from nothing again
        give(link)
        link.handout(KEY, 0, proxied=False)
        link.handout(KEY, 1, proxied=False)
        assert link.status()['token_state'] == 'picked'
        assert link.handout(KEY, 0, proxied=False) == (200, {'version': 0})
        assert stored(db)['picked_at'] is None and link.status()['token_state'] == 'lost'

    def test_a_watchdog_ahead_of_the_record_gets_the_next_number(self, link, db):
        # the bot's database came back from a backup; the watchdog holds 7
        give(link)
        assert link.handout(KEY, 7, proxied=False) == (200, {'version': 1})
        assert stored(db)['picked_at'] is None
        assert give(link, WATCH_2)[1]['version'] == 8
        assert link.handout(KEY, 7, proxied=False)[1]['token'] == WATCH_2

    @pytest.mark.parametrize('have', [-1, None, '1', 1.0, True])
    def test_a_version_that_is_not_one_is_zero(self, link, have):
        give(link)
        assert link.handout(KEY, have, proxied=False)[1]['token'] == WATCH

    def test_the_bot_sees_when_the_watchdog_last_came(self, link, clock):
        give(link)
        link.handout(KEY, 0, proxied=False)
        clock.now += 75
        assert link.status()['seen_age_s'] == 75
        link.handout(KEY, 1, proxied=False)
        assert link.status()['seen_age_s'] == 0

    def test_the_fingerprint_is_the_watchdogs_own(self):
        spec = importlib.util.spec_from_file_location(
            'bot_watchdog_for_the_link', REPO / 'scripts' / 'bot_watchdog.py')
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        for key in (KEY, '0' * 64, 'f1' * 32):
            assert wl.fingerprint_of(key) == script.fingerprint(key)
        # and the two sides name the scheme and the path alike
        source = (REPO / 'scripts' / 'bot_watchdog.py').read_text(encoding='utf-8')
        assert 'f"NekoWatchdog {key}"' in source and wl.AUTH_SCHEME == 'nekowatchdog'
        assert '"/api/watchdog/settings?have=' in source


# --------------------------------------------- the test message, on the wire

class FakeSession:
    """requests.Session for post_test: scripted answers per proxy."""

    def __init__(self, script):
        self.script, self.calls, self.trust_env, self.closed = script, [], True, False

    def post(self, url, json=None, timeout=None, proxies=None):
        self.calls.append({'url': url, 'json': json, 'proxies': proxies})
        answer = self.script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return SimpleNamespace(status_code=status, json=lambda: body)

    def close(self):
        self.closed = True


class TestPostTest:

    @pytest.fixture
    def session(self, monkeypatch):
        def make(script, proxies='http://u:p@172.17.0.1:19888,http://u:p@172.17.0.1:19988'):
            s = FakeSession(list(script))
            monkeypatch.setattr(wl.requests, 'Session', lambda: s)
            monkeypatch.setenv('TG_PROXY_URLS', proxies)
            return s
        return make

    def test_it_posts_to_the_topic_through_the_bots_first_proxy(self, session):
        s = session([(200, {'ok': True, 'result': {}})])
        assert wl.post_test(WATCH, CHAT, TOPIC) == TokenCheck('ok')
        (call,) = s.calls
        assert call['url'] == f'https://api.telegram.org/bot{WATCH}/sendMessage'
        assert call['json'] == {'chat_id': CHAT, 'text': wl.TEST_TEXT, 'message_thread_id': TOPIC,
                                'link_preview_options': {'is_disabled': True}}
        assert call['proxies'] == {'http': 'http://u:p@172.17.0.1:19888',
                                   'https': 'http://u:p@172.17.0.1:19888'}
        assert s.trust_env is False and s.closed

    def test_no_topic_no_thread(self, session):
        s = session([(200, {'ok': True})])
        wl.post_test(WATCH, CHAT, None)
        assert 'message_thread_id' not in s.calls[0]['json']

    @pytest.mark.parametrize('status, description', [
        (403, 'Forbidden: bot is not a member of the supergroup chat'),
        (400, 'Bad Request: message thread not found'),
        (400, 'Bad Request: not enough rights to send text messages to the chat'),
        (401, 'Unauthorized'),
    ])
    def test_telegrams_refusal_is_final_and_in_its_own_words(self, session, status, description):
        s = session([(status, {'ok': False, 'description': description})])
        assert wl.post_test(WATCH, CHAT, TOPIC) == TokenCheck('rejected', detail=description)
        assert len(s.calls) == 1

    def test_a_dead_proxy_is_passed_and_named_without_its_password(self, session):
        import requests
        s = session([requests.ConnectionError('boom http://u:p@x'), requests.ReadTimeout('t'),
                     (200, {'ok': True})])
        assert wl.post_test(WATCH, CHAT, TOPIC).status == 'ok'
        assert [c['proxies']['https'] for c in s.calls] == [
            'http://u:p@172.17.0.1:19888'] * 2 + ['http://u:p@172.17.0.1:19988']

    def test_nothing_answers(self, session):
        import requests
        s = session([requests.ConnectionError(f'x {WATCH}')] * 2 + [(502, {})] * 2)
        got = wl.post_test(WATCH, CHAT, TOPIC)
        assert got == TokenCheck('unreachable', detail=(
            'ConnectionError через 172.17.0.1:19888; HTTP 502 через 172.17.0.1:19988'))
        assert 'MARKER' not in got.detail and 'u:p' not in got.detail and len(s.calls) == 4

    def test_200_without_ok_true_is_not_a_posted_message(self, session):
        # a proxy's own page, or an answer that is not Telegram's
        s = session([(200, {}), (200, {'ok': 'true'}), (200, {'ok': False}), (200, [])])
        got = wl.post_test(WATCH, CHAT, TOPIC)
        assert got.status == 'unreachable' and len(s.calls) == 4
        assert got.detail == 'HTTP 200 через 172.17.0.1:19888; HTTP 200 через 172.17.0.1:19988'

    def test_the_token_in_telegrams_words_is_cut_out(self, session):
        session([(400, {'ok': False, 'description': 'x' * 140 + WATCH})])
        got = wl.post_test(WATCH, CHAT, TOPIC)
        assert 'MARKER' not in got.detail and WATCH[:14] not in got.detail

    def test_without_a_pool_the_environments_proxy_is_used(self, session):
        s = session([(200, {'ok': True})], proxies='')
        assert wl.post_test(WATCH, CHAT, TOPIC).status == 'ok'
        assert s.calls[0]['proxies'] is None and s.trust_env is True

    def test_direct_is_no_proxy(self, session):
        s = session([(200, {'ok': True})], proxies='direct')
        wl.post_test(WATCH, CHAT, TOPIC)
        assert s.calls[0]['proxies'] == {}


# ------------------------------------------------------------- over HTTP

def nekoadmin(who=ADMIN, token=MAIN):
    return {'Authorization': 'NekoAdmin admin_token=' + quote(make_admin_token(token, who), safe='')}


def watchdog(key=KEY, scheme='NekoWatchdog'):
    return {'Authorization': f'{scheme} {key}'}


@pytest.fixture(autouse=True)
def fresh_admin_rate_limit(monkeypatch):
    from bot.utils import rate_limit
    monkeypatch.setattr(rate_limit, '_admin_rate_limiter', rate_limit.RateLimiter())


@pytest.fixture
def srv(config, db, tg, clock):
    from unittest.mock import Mock
    server = WebAppServer(config, db, xui_service=Mock())
    server.watchdog_link = wl.WatchdogLink(config, db, check=tg.check, post=tg.post, clock=clock)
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

    @pytest.mark.asyncio
    async def test_only_an_admin(self, srv):
        async with serve(srv) as s:
            for method, path in (('GET', '/api/admin/watchdog'),
                                 ('POST', '/api/admin/watchdog/challenge'),
                                 ('POST', '/api/admin/watchdog/apply')):
                assert (await ask(s, method, path))[0] == 401
                assert (await ask(s, method, path, headers=nekoadmin('7')))[0] == 401
                assert (await ask(s, method, path, headers=watchdog()))[0] == 401

    @pytest.mark.asyncio
    async def test_a_token_sealed_on_the_page_goes_all_the_way(self, srv, db):
        async with serve(srv) as s:
            status, before, headers = await ask(s, 'GET', '/api/admin/watchdog',
                                                headers=nekoadmin())
            assert status == 200 and headers['Cache-Control'] == 'no-store'
            assert (before['configured'], before['token_state'], before['default_thread_id'],
                    before['default_chat_id'], before['main_bot_id']) == (
                False, 'none', TOPIC, CHAT, 7000000001)
            status, challenge, headers = await ask(s, 'POST', '/api/admin/watchdog/challenge',
                                                   headers=nekoadmin(), json={})
            assert status == 200 and headers['Cache-Control'] == 'no-store'
            envelope = {**seal(challenge, WATCH.encode()), 'thread_id': 5, 'fingerprint': FP}
            status, body, headers = await ask(s, 'POST', '/api/admin/watchdog/apply',
                                              headers=nekoadmin(), json=envelope)
            assert status == 200 and body['ok'] and headers['Cache-Control'] == 'no-store'
            assert 'MARKER' not in json.dumps(body)
            status, after, _ = await ask(s, 'GET', '/api/admin/watchdog', headers=nekoadmin())
            assert (after['token_state'], after['thread_id'], after['set_by']) == (
                'waiting', 5, ADMIN)
            assert 'MARKER' not in json.dumps(after)
        assert stored(db)['thread_id'] == 5

    @pytest.mark.asyncio
    async def test_what_the_apply_route_refuses_before_the_service(self, srv, tg):
        async with serve(srv) as s:
            big = {'ct': 'x' * 5000}
            assert (await ask(s, 'POST', '/api/admin/watchdog/apply', headers=nekoadmin(),
                              json=big))[0] == 413
            status, body, _ = await ask(s, 'POST', '/api/admin/watchdog/apply',
                                        headers=nekoadmin(), data=b'{not json')
            assert (status, body['error']) == (400, 'invalid json')
            status, body, _ = await ask(s, 'POST', '/api/admin/watchdog/apply',
                                        headers=nekoadmin(), json=[1, 2])
            assert (status, body['error']) == (400, 'envelope')
        assert tg.checked == []


class TestTheWatchdogsRoute:

    @pytest.mark.asyncio
    async def test_as_if_there_were_no_route_until_a_fingerprint_is_given(self, srv):
        async with serve(srv) as s:
            there = await ask(s, 'GET', '/api/watchdog/settings?have=0', headers=watchdog())
            nowhere = await ask(s, 'GET', '/api/watchdog/nothing-here', headers=watchdog())
            assert there[0] == nowhere[0] == 404 and there[1] == nowhere[1]

    @pytest.mark.asyncio
    async def test_the_key_in_the_header_gets_the_settings(self, srv):
        give(srv.watchdog_link)
        async with serve(srv) as s:
            status, body, headers = await ask(s, 'GET', '/api/watchdog/settings?have=0',
                                              headers=watchdog())
            assert status == 200 and headers['Cache-Control'] == 'no-store'
            assert body == {'version': 1, 'chat_id': CHAT, 'thread_id': TOPIC, 'token': WATCH}
            # the scheme in any case, as the header's scheme is
            assert (await ask(s, 'GET', '/api/watchdog/settings?have=0',
                              headers=watchdog(scheme='nekowatchdog')))[0] == 200
            assert (await ask(s, 'GET', '/api/watchdog/settings?have=1',
                              headers=watchdog()))[1] == {'version': 1}
            # a version that is not a number is "I have nothing"
            assert (await ask(s, 'GET', '/api/watchdog/settings?have=abc',
                              headers=watchdog()))[1] == {'version': 0}
        assert srv.watchdog_link.status()['token_state'] == 'lost'    # it asked from 0 again

    @pytest.mark.asyncio
    async def test_no_key_another_key_another_scheme(self, srv):
        give(srv.watchdog_link)
        async with serve(srv) as s:
            for headers in ({}, watchdog('cd' * 32), watchdog(scheme='Bearer'),
                            watchdog(scheme='NekoAdmin'), {'Authorization': KEY},
                            {'X-Watchdog-Key': KEY}, nekoadmin()):
                status, body, _ = await ask(s, 'GET', '/api/watchdog/settings?have=0',
                                            headers=headers)
                assert (status, body) == (403, {'error': 'key'}), headers
            # nor in the address: a key there would be in every access log
            status, _, _ = await ask(s, 'GET', f'/api/watchdog/settings?have=0&key={KEY}')
            assert status == 403
        assert srv.watchdog_link._pending is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize('header', ['X-Forwarded-For', 'Forwarded', 'X-Real-IP',
                                        'CF-Connecting-IP', 'CF-Ray', 'Via'])
    async def test_through_a_proxy_nothing_is_handed_out(self, srv, header):
        # exit's Caddy and Cloudflare would read the token on the way
        give(srv.watchdog_link)
        async with serve(srv) as s:
            status, body, _ = await ask(s, 'GET', '/api/watchdog/settings?have=0',
                                        headers={**watchdog(), header: '203.0.113.7'})
            assert (status, body) == (403, {'error': 'proxied'})
        assert srv.watchdog_link.status()['seen_age_s'] is None

    @pytest.mark.asyncio
    async def test_the_access_log_has_no_key(self, srv, caplog):
        give(srv.watchdog_link)
        with caplog.at_level(logging.INFO):
            async with serve(srv) as s:
                await ask(s, 'GET', '/api/watchdog/settings?have=0', headers=watchdog())
        assert '/api/watchdog/settings?have=0' in caplog.text
        assert KEY not in caplog.text and 'MARKER' not in caplog.text


# ------------------------------------------- /health: how Telegram hears us

class TestTelegramAge:
    """TG_API_SEEN is process-wide; tests/conftest.py empties it around
    every test."""

    def test_a_process_that_never_called_telegram_says_nothing(self):
        assert telegram_client.ok_age_s() is None

    def test_since_the_first_try_while_nothing_answered(self):
        telegram_client.TG_API_SEEN['first_try'] = T0
        assert telegram_client.ok_age_s(T0 + 240) == 240

    def test_since_the_last_answer(self):
        telegram_client.TG_API_SEEN.update(first_try=T0, last_ok=T0 + 100)
        assert telegram_client.ok_age_s(T0 + 130) == 30
        assert telegram_client.ok_age_s(T0 + 90) == 0          # a clock that went back

    def test_the_client_notes_its_tries_and_its_answers(self, monkeypatch):
        import requests
        client = telegram_client.TelegramClient(MAIN)
        monkeypatch.setattr(client, 'MAX_RETRIES', 1)
        answers = [requests.ConnectionError('down'),
                   SimpleNamespace(status_code=200, raise_for_status=lambda: None,
                                   json=lambda: {'ok': True, 'result': []})]

        def post(url, **kw):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(client.session, 'post', post)
        with pytest.raises(requests.RequestException):
            client._request('getUpdates')
        seen = telegram_client.TG_API_SEEN
        assert seen['first_try'] is not None and seen['last_ok'] is None
        first = seen['first_try']
        client._request('getUpdates')
        assert seen['last_ok'] is not None and seen['first_try'] == first

    @pytest.mark.asyncio
    async def test_health_carries_it(self, srv):
        async with serve(srv) as s:
            _, body, _ = await ask(s, 'GET', '/health')
            assert body['status'] == 'healthy' and 'telegram' not in body
            import time
            telegram_client.TG_API_SEEN.update(first_try=time.time() - 900,
                                               last_ok=time.time() - 400)
            _, body, _ = await ask(s, 'GET', '/health')
            assert 399 <= body['telegram']['ok_age_s'] <= 402
            assert isinstance(body['telegram']['ok_age_s'], int)

    def test_the_watchdog_reads_what_health_writes(self):
        # the two ends of one field: the bot's /health and the script's reader
        spec = importlib.util.spec_from_file_location(
            'bot_watchdog_for_health', REPO / 'scripts' / 'bot_watchdog.py')
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        body = json.dumps({'status': 'healthy', 'service': 'vpn-bot', 'database': 'connected',
                           'version': 'dev', 'telegram': {'ok_age_s': 400}}).encode()
        answer = script.read_health(200, body)
        assert answer['ok'] and answer['tg_age'] == 400.0
        assert script.verdict({'de': answer}) == 'mute:'
