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
  * today's bot has no settings route: the watchdog's question is a quiet
    404 and changes nothing here.
"""

import asyncio
import http.server
import json
import subprocess
import sys
import threading

import pytest

from bot.services import hop_tls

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
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.monkeypatch = tmp_path, monkeypatch
        self.telegram = FakeTelegram()
        self.bot = Server(tmp_path / 'bot-1')
        self.bot_up = True
        # what this checkout's /health calls its version ("dev" without a deploy stamp)
        self.version = json.loads(self.bot.plain('/health')[1])['version'].split()[0]
        self.state = tmp_path / 'state'
        self.state.mkdir()
        (tmp_path / 'key').write_text(KEY + '\n')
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

    def test_todays_bot_has_no_settings_route_and_that_is_quiet(self, stand):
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
