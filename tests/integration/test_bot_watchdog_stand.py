"""The bot's watchdog against the real bot (AGENTS.md §83;
docs/flows/11-monitoring-dpi.md, part 9).

The stand: the real WebAppServer on a real sqlite with both of its listeners
(the plain one stands in for the path through exit, the HTTPS one is the hop
the path through DE's tunnel ends at, with the certificate the bot makes for
it), a Telegram Bot API that is a loopback server recording what it is sent,
and scripts/bot_watchdog.py run the way its unit runs it: a new
``python3 -I`` process per run, its state in a file between them.

What is pinned:
  * the bot's /health as it is today reads as «the bot answers», over the
    pinned listener by the hop's name, and never as mute;
  * the HTTPS listener gone while the app runs: «alive, one path down»;
    the whole bot gone: «nothing answers»; back: the recovery, once;
  * another certificate on the tunnel path is a failed path, not an answer;
  * a bot nobody gave a fingerprint answers the watchdog's question with a
    quiet 404, and that changes nothing here;
  * the contract of part 10, both ends real: a token given to the bot's
    service is fetched by the script over the pinned listener with its own
    key, written on the watchdog's side, named back and forgotten by the
    bot; another key gets nothing;
  * /health's ``telegram.ok_age_s`` as the bot writes it reads as «alive
    but mute» on the watchdog's side.
"""

import asyncio
import http.server
import json
import subprocess
import sys
import threading

import pytest

from bot.core import telegram_client
from bot.services import hop_tls
from bot.services import watchdog_link as wl
from bot.services.bot_token import TokenCheck
from bot.utils.token_envelope import seal

from . import hop_tls_support
from .hop_tls_support import REPO, Server

# The stand's /health reads the users table through the legacy facade.
pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

SCRIPT = REPO / 'scripts' / 'bot_watchdog.py'
# Not a real token: the shape of one.
TOKEN = '123456789:TEST-watchdog-token-MARKER-not-a-real-one'
KEY = 'cd' * 32
CHAT, THREAD = -1001234567890, 77


class FakeTelegram:
    """api.telegram.org on loopback: takes sendMessage, keeps what it got."""

    def __init__(self):
        outer = self
        self.sent = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                outer.sent.append((self.path, json.loads(body)))
                payload = b'{"ok": true, "result": {"message_id": 1}}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def heads(self):
        return [body['text'].splitlines()[0] for _path, body in self.sent]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class Stand:
    def __init__(self, tmp_path, monkeypatch, settings=True):
        self.tmp, self.monkeypatch = tmp_path, monkeypatch
        self.telegram = FakeTelegram()
        self.bot = Server(tmp_path / 'bot-1', FORUM_GROUP_ID=str(CHAT), TOPIC_AI=THREAD)
        self.bot_up = True
        # The bot's side of part 10, with Telegram's two answers faked: the
        # token is "accepted" and the test line "posted".
        self.link = wl.WatchdogLink(
            self.bot.config, self.bot.db,
            check=lambda token, **kw: TokenCheck('ok', {'id': int(token.split(':')[0]),
                                                        'username': 'neko_watch_bot'}),
            post=lambda token, chat, thread, *a, **kw: TokenCheck('ok'))
        self.bot.srv.watchdog_link = self.link
        # what this checkout's /health calls its version ("dev" without a deploy stamp)
        self.version = json.loads(self.bot.plain('/health')[1])['version'].split()[0]
        self.state = tmp_path / 'state'
        self.state.mkdir()
        (tmp_path / 'key').write_text(KEY + '\n')
        if settings:
            (self.state / 'settings.json').write_text(json.dumps(
                {'version': 1, 'chat_id': CHAT, 'thread_id': THREAD, 'token': TOKEN}))
        self.write_config()

    def write_config(self, pin=None):
        doc = {'paths': [
            {'name': 'exit', 'label': 'через exit (зеркало Cloudflare)', 'kind': 'public',
             'url': f'http://127.0.0.1:{self.bot.port}/health'},
            {'name': 'de', 'label': 'через туннель DE', 'kind': 'tunnel',
             'url': f'https://127.0.0.1:{self.bot.tls_port}/health',
             'tls_name': hop_tls.HOP_NAME, 'ca_file': str(pin or self.bot.cert),
             'settings': True},
        ], 'state_dir': str(self.state), 'key_file': str(self.tmp / 'key'),
            'manual_settings': str(self.tmp / 'manual.json'),
            'telegram_api': f'http://127.0.0.1:{self.telegram.port}'}
        (self.tmp / 'config.json').write_text(json.dumps(doc))

    def run(self, times=1):
        for _ in range(times):
            r = subprocess.run([sys.executable, '-I', str(SCRIPT), 'run', '--config',
                                str(self.tmp / 'config.json')],
                               capture_output=True, text=True, timeout=120)
            assert r.returncode == 0, r.stderr
            assert TOKEN not in r.stdout + r.stderr and KEY not in r.stdout + r.stderr
        return r

    def stop_https_listener(self):
        site = self.bot.sites[1]
        asyncio.run_coroutine_threadsafe(site.stop(), self.bot.loop).result(10)

    def stop_bot(self):
        self.bot.close()
        self.bot_up = False

    def restart_bot(self):
        """The same bot back on the same two ports, with the same certificate."""
        assert not self.bot_up
        ports = iter([self.bot.port, self.bot.tls_port])
        self.monkeypatch.setattr(hop_tls_support, 'free_port', lambda: next(ports))
        self.bot = Server(self.tmp / 'bot-2', tls_dir=self.bot.tls_dir)
        self.bot_up = True

    def saved(self):
        return json.loads((self.state / 'state.json').read_text())

    def settings(self):
        path = self.state / 'settings.json'
        return json.loads(path.read_text()) if path.exists() else None

    def give_token(self, token=TOKEN, **extra):
        """What the dashboard's «Подключить сторожа» does on the bot."""
        extra.setdefault('fingerprint', wl.fingerprint_of(KEY))
        return self.link.apply('42', {**seal(self.link.challenge(), token.encode()), **extra})

    def close(self):
        self.telegram.close()
        if self.bot_up:
            self.bot.close()


@pytest.fixture
def stand(tmp_path, monkeypatch):
    (tmp_path / 'bot-1').mkdir()
    (tmp_path / 'bot-2').mkdir()
    s = Stand(tmp_path, monkeypatch)
    yield s
    s.close()


@pytest.fixture
def bare(tmp_path, monkeypatch):
    """A watchdog just installed: its key, no token yet."""
    (tmp_path / 'bot-1').mkdir()
    s = Stand(tmp_path, monkeypatch, settings=False)
    yield s
    s.close()


class TestAgainstTheRealBot:

    def test_the_bot_as_it_is_today_answers_by_both_paths(self, stand):
        stand.run(3)
        # the only thing ever said is the hello of the settings' version
        assert len(stand.telegram.sent) == 1
        path, body = stand.telegram.sent[0]
        assert path == f'/bot{TOKEN}/sendMessage'
        assert (body['chat_id'], body['message_thread_id']) == (CHAT, THREAD)
        assert body['text'].splitlines() == [
            '🛡 Сторож бота подключён: пишу с DE в этот топик.',
            f'• через exit (зеркало Cloudflare): отвечает, версия {stand.version}',
            f'• через туннель DE: отвечает, версия {stand.version}',
        ]
        saved = stand.saved()
        assert saved['candidate']['key'] == 'ok' and saved['candidate']['runs'] == 3
        assert saved['announced']['key'] == 'ok'
        assert saved['tg_age'] is None              # today's /health says nothing of Telegram

    def test_one_listener_gone_then_the_whole_bot_then_back(self, stand):
        stand.run()                                  # the hello
        stand.stop_https_listener()
        stand.run(2)
        assert stand.telegram.heads()[1:] == ['🟡 Бот жив, но один путь к нему лежит.']
        lines = stand.telegram.sent[1][1]['text'].splitlines()
        assert lines[1] == '• через exit (зеркало Cloudflare): отвечает'
        assert lines[2].startswith('• через туннель DE: не отвечает с ')
        assert lines[2].endswith(' — порт закрыт: туннель не поднят')

        stand.stop_bot()
        stand.run(2)
        assert stand.telegram.heads()[2:] == ['🔴 Бот не отвечает ни по одному пути.']
        text = stand.telegram.sent[2][1]['text']
        assert '• через exit (зеркало Cloudflare): не отвечает с ' in text
        assert text.count('порт закрыт') == 2
        stand.run(4)                                 # no repeat
        assert len(stand.telegram.sent) == 3

        stand.restart_bot()
        stand.run(2)
        assert len(stand.telegram.sent) == 3         # two good runs are not a recovery
        stand.run()
        assert stand.telegram.heads()[3].startswith('✅ Бот снова отвечает по всем путям. '
                                                    'Сбой длился ')
        stand.run(3)
        assert len(stand.telegram.sent) == 4
        assert stand.saved()['announced'] == {
            'key': 'ok', 'ts': stand.saved()['announced']['ts'], 'incident_since': None}

    def test_another_certificate_on_the_tunnel_path_is_not_an_answer(self, stand, tmp_path):
        other = tmp_path / 'other-pin'
        hop_tls.generate(str(other), hop_tls_support.ENTRY_IP)
        stand.write_config(pin=other / 'cert.pem')
        stand.run(2)
        assert stand.telegram.heads() == ['🛡 Сторож бота подключён: пишу с DE в этот топик.',
                                          '🟡 Бот жив, но один путь к нему лежит.']
        assert '• через туннель DE: не отвечает с ' in stand.telegram.sent[1][1]['text']
        assert stand.telegram.sent[1][1]['text'].endswith(' — сертификат не тот')

    def test_a_bot_nobody_gave_a_fingerprint_answers_404_and_that_is_quiet(self, stand):
        r = stand.run(2)
        assert r.stderr == ''
        # what the watchdog holds is untouched
        assert json.loads((stand.state / 'settings.json').read_text()) == {
            'version': 1, 'chat_id': CHAT, 'thread_id': THREAD, 'token': TOKEN}

    def test_check_prints_what_each_path_says(self, stand):
        r = subprocess.run([sys.executable, '-I', str(SCRIPT), 'check', '--config',
                            str(stand.tmp / 'config.json')], capture_output=True, text=True,
                           timeout=120)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines() == [
            f'exit (через exit (зеркало Cloudflare)): отвечает, версия {stand.version}',
            f'de (через туннель DE): отвечает, версия {stand.version}',
            'вердикт: ok',
        ]
        assert not (stand.state / 'state.json').exists() and stand.telegram.sent == []


class TestTheSettingsContract:
    """Part 10 with both ends real: bot/services/watchdog_link.py behind the
    bot's pinned HTTPS listener, scripts/bot_watchdog.py asking it."""

    def test_the_token_goes_from_the_bots_service_to_the_watchdogs_file(self, bare):
        bare.run()
        assert bare.settings() is None and bare.telegram.sent == []
        status, body = bare.give_token(thread_id=5)
        assert status == 200, body
        assert bare.link.status()['token_state'] == 'waiting'

        r = bare.run()
        # written on the watchdog's side, whole, for its eyes only
        assert bare.settings() == {'version': 1, 'chat_id': CHAT, 'thread_id': 5, 'token': TOKEN}
        assert (bare.state / 'settings.json').stat().st_mode & 0o777 == 0o600
        assert 'settings version 1 taken from the bot' in r.stderr
        # named back in the same run: the bot's copy is gone
        status = bare.link.status()
        assert status['token_state'] == 'picked' and bare.link._pending is None
        assert status['seen_age_s'] is not None and status['seen_age_s'] < 60
        # and the watchdog says so in the topic, with the token it was handed
        path, sent = bare.telegram.sent[0]
        assert path == f'/bot{TOKEN}/sendMessage'
        assert (sent['chat_id'], sent['message_thread_id']) == (CHAT, 5)
        assert sent['text'].startswith('🛡 Сторож бота подключён')
        # the next minutes ask, are told "nothing new", and say nothing
        bare.run(2)
        assert len(bare.telegram.sent) == 1
        assert bare.settings()['version'] == 1

    def test_a_new_topic_arrives_as_the_next_version(self, bare):
        bare.give_token(thread_id=5)
        bare.run()
        other = '123456789:TEST-watchdog-token-MARKER-the-second-one'
        assert bare.give_token(other, thread_id=9)[1]['version'] == 2
        bare.run()
        assert bare.settings() == {'version': 2, 'chat_id': CHAT, 'thread_id': 9, 'token': other}
        assert [s[1]['message_thread_id'] for s in bare.telegram.sent] == [5, 9]
        assert bare.telegram.sent[1][0] == f'/bot{other}/sendMessage'
        assert bare.link.status()['token_state'] == 'picked'

    def test_another_key_gets_nothing_and_is_told_what_to_do(self, bare):
        bare.give_token()
        (bare.tmp / 'key').write_text('ef' * 32 + '\n')
        r = bare.run()
        assert "refused the watchdog's key" in r.stderr
        assert bare.settings() is None and bare.telegram.sent == []
        # the bot still holds the token for the right key, and saw no watchdog
        assert bare.link.status()['token_state'] == 'waiting'
        assert bare.link.status()['seen_age_s'] is None

    def test_a_token_nobody_fetched_in_time_is_not_handed_out_later(self, bare, monkeypatch):
        bare.give_token()
        now = bare.link._clock()
        monkeypatch.setattr(bare.link, '_clock', lambda: now + wl.PENDING_TTL_S + 1)
        r = bare.run()
        assert bare.settings() is None and bare.telegram.sent == []
        assert r.stderr == ''                       # nothing new is not a problem to log
        assert bare.link.status()['token_state'] == 'lost'

    def test_the_bots_word_on_telegram_reads_as_mute(self, stand):
        import time
        stand.run()                                  # the hello
        telegram_client.TG_API_SEEN.update(first_try=time.time() - 3600,
                                           last_ok=time.time() - 400)
        stand.run(2)
        head = stand.telegram.sent[1][1]['text'].splitlines()[0]
        assert head.startswith('🟠 Бот жив, но Telegram не отвечает ему уже 6 мин.')
        telegram_client.TG_API_SEEN['last_ok'] = time.time()
        stand.run(3)
        assert stand.telegram.heads()[2].startswith('✅ Telegram снова отвечает боту')
