"""The mail servers prove who they are before the bot gives its password (§91).

imaplib and smtplib take any certificate unless they are given a context, and
until 2026-12-26 the bot gave them none. Whoever could answer in a mail
server's place got the mailbox's password and the letters.

The stand: the mailbox of test_mail_intake_stall.py and a relay with the SMTP
the bot speaks, both on loopback over real TLS. The bot dials the names and
the ports prod dials, and the dialling alone is led to loopback. A test says
what the server there shows: the certificate for the name dialled, one for it
from an authority the system does not know, or one for another name from an
authority it does.
"""

import base64
import email
import logging
import socket
import socketserver
import ssl
import threading
from types import SimpleNamespace

import pytest

from bot.services.email_service import EmailService
from bot.services.mail_intake import MailIntakeService

# authority, bot, db and trusted are fixtures; trusted acts on every test here.
from .test_mail_intake_stall import (  # noqa: F401
    LOG, Authority, Mailbox, authority, bot, cards, cursor, db, make_config, returns,
    three_letters, trusted, warnings)

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

IMAP, SMTP = 'imap.gmail.com', 'smtp.gmail.com'
USER, PASSWORD = 'svc@gmail.com', 'app-pw'
RELAY_LOG = 'bot.services.email_service'

# What a server in the mail server's place can show, and what the log says of it.
STRANGERS = {
    'another authority': 'unable to get local issuer certificate',
    'another name': 'Hostname mismatch',
}


# ---- the stand ----

class Relay(socketserver.ThreadingTCPServer):
    """The mail relay on loopback. ``implicit``: TLS from the first byte, as on
    port 465. Otherwise TLS after STARTTLS; ``strips``: STARTTLS is not
    offered, and a password in the clear is welcome."""

    daemon_threads = True

    def __init__(self, pair, *, implicit, strips=False):
        self.implicit, self.strips = implicit, strips
        self.heard = []                     # the commands, in order
        self.logins, self.letters = [], []
        self.left = threading.Event()       # a client came and went
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(*pair)
        super().__init__(('127.0.0.1', 0), Session)
        self.port = self.server_address[1]
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.shutdown()
        self.server_close()


class Session(socketserver.BaseRequestHandler):

    def handle(self):
        self.request.settimeout(10)
        try:
            self._talk()
        except OSError:
            pass                            # the client went away
        finally:
            self.request.close()
            self.server.left.set()

    def _secure(self):
        self.request = self.server.tls.wrap_socket(self.request, server_side=True)
        return self.request.makefile('rb')

    def _talk(self):
        relay = self.server
        lines = self._secure() if relay.implicit else self.request.makefile('rb')
        self.request.sendall(b'220 relay.stand ESMTP\r\n')
        while line := lines.readline():
            verb, _, rest = line.decode('latin-1').strip().partition(' ')
            verb = verb.upper()
            relay.heard.append(verb)
            answer = '250 ok'
            if verb == 'EHLO':
                clear = not isinstance(self.request, ssl.SSLSocket)
                answer = ('250-relay.stand\r\n250 STARTTLS' if clear and not relay.strips
                          else '250-relay.stand\r\n250 AUTH PLAIN')
            elif verb == 'STARTTLS':
                self.request.sendall(b'220 go ahead\r\n')
                lines = self._secure()
                continue
            elif verb == 'AUTH':
                _, user, password = base64.b64decode(rest.split()[1]).decode().split('\0')
                relay.logins.append((user, password))
                answer = '235 accepted'
            elif verb == 'DATA':
                self.request.sendall(b'354 go on\r\n')
                letter = []
                while (part := lines.readline()) not in (b'.\r\n', b''):
                    letter.append(part)
                relay.letters.append(b''.join(letter))
            elif verb == 'QUIT':
                self.request.sendall(b'221 bye\r\n')
                return
            self.request.sendall(answer.encode() + b'\r\n')


@pytest.fixture(scope='module')
def unknown(tmp_path_factory):
    """An authority the bot's system does not know."""
    return Authority(tmp_path_factory.mktemp('unknown-authority'))


@pytest.fixture
def shown(authority, unknown):
    """``shown(stranger, host)``: the certificate a stranger answers with when
    ``host`` is dialled."""
    def show(stranger, host):
        if stranger == 'another authority':
            return unknown.issue(host)
        return authority.issue('mail.stranger.example')
    return show


@pytest.fixture
def lead(monkeypatch):
    """``lead(server)``: from here on every connection the bot opens arrives
    at ``server``. Returns what it dialled."""
    straight = socket.create_connection
    servers = []

    def to(server):
        dialled = []
        servers.append(server)

        def dial(address, *args, **kwargs):
            dialled.append(address)
            return straight(('127.0.0.1', server.port), *args, **kwargs)

        monkeypatch.setattr(socket, 'create_connection', dial)
        return dialled

    yield to
    for server in servers:
        server.close()


# ---- the mailbox ----

class TestTheMailbox:

    def _poller(self, bot, db):
        return MailIntakeService(bot, db, make_config(
            993, IMAP_HOST=IMAP, SMTP_USER=USER, SMTP_PASSWORD=PASSWORD))

    def test_its_own_certificate_opens_it(self, authority, lead, bot, db, caplog):
        box = Mailbox(*authority.issue(IMAP))
        box.letters = three_letters()
        dialled = lead(box)
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(self._poller(bot, db).poll_once)

        assert dialled == [(IMAP, 993)]
        assert created == 3 and cursor(db) == '803'
        assert warnings(caplog) == []

    @pytest.mark.parametrize('stranger', STRANGERS)
    def test_a_stranger_is_not_told_the_password(
            self, stranger, shown, authority, lead, bot, db, caplog):
        """The run ends at the handshake and says why; the letters wait for
        the mailbox itself."""
        box = Mailbox(*shown(stranger, IMAP))
        box.letters = three_letters()
        dialled = lead(box)
        caplog.set_level(logging.INFO, logger=LOG)
        poller = self._poller(bot, db)

        created, _ = returns(poller.poll_once)

        assert dialled == [(IMAP, 993)]
        assert box.left_alone(), 'the run closed its connection'
        assert box.steps == ['tls'], 'it heard nothing: no login, no password'
        assert created == 0 and cards(bot) == [] and cursor(db) == '800'
        said = warnings(caplog)
        assert len(said) == 1, said
        assert said[0].startswith('mail_intake: run cut short opening the mailbox: '
                                  'SSLCertVerificationError: '), said
        assert STRANGERS[stranger] in said[0], said
        assert PASSWORD not in said[0]

        own = Mailbox(*authority.issue(IMAP))
        own.letters = three_letters()
        lead(own)
        returns(poller.poll_once)

        assert cards(bot) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru'], 'each letter once'
        assert cursor(db) == '803'


# ---- the relay ----

@pytest.mark.parametrize('port', (465, 587))
class TestTheRelay:
    """465 is TLS from the first byte, 587 is STARTTLS: two calls of smtplib,
    and each takes a context of its own."""

    LETTER = 'в письме ссылка с ключом'

    def _send(self, port):
        mailer = EmailService(SimpleNamespace(
            SMTP_HOST=SMTP, SMTP_PORT=port, SMTP_USER=USER, SMTP_PASSWORD=PASSWORD,
            SMTP_FROM=USER, SMTP_FROM_NAME='NekoVPN'))
        return returns(lambda: mailer.send_notice('ivan@mail.ru', 'тема', self.LETTER))[0]

    def test_its_own_certificate_lets_the_letter_through(self, port, authority, lead):
        relay = Relay(authority.issue(SMTP), implicit=port == 465)
        dialled = lead(relay)

        assert self._send(port) is True

        assert dialled == [(SMTP, port)]
        assert relay.logins == [(USER, PASSWORD)]
        body = email.message_from_bytes(relay.letters[0]).get_payload(decode=True)
        assert len(relay.letters) == 1 and body.decode().strip() == self.LETTER

    @pytest.mark.parametrize('stranger', STRANGERS)
    def test_a_stranger_gets_neither_the_password_nor_the_letter(
            self, stranger, port, shown, lead, caplog):
        relay = Relay(shown(stranger, SMTP), implicit=port == 465)
        dialled = lead(relay)
        caplog.set_level(logging.INFO, logger=RELAY_LOG)

        assert self._send(port) is False

        assert dialled == [(SMTP, port)]
        assert relay.left.wait(10), 'the connection was closed'
        assert relay.heard == ([] if port == 465 else ['EHLO', 'STARTTLS'])
        assert relay.logins == relay.letters == []
        said = [r.getMessage() for r in caplog.records if r.name == RELAY_LOG]
        assert len(said) == 1, said
        assert said[0].startswith('email: send failed: '), said
        assert STRANGERS[stranger] in said[0], said

    def test_a_relay_without_tls_gets_nothing(self, port, authority, lead):
        """Somebody on the way with no certificate to show can hide STARTTLS
        instead. The password does not go in the clear."""
        relay = Relay(authority.issue(SMTP), implicit=False, strips=True)
        lead(relay)

        assert self._send(port) is False

        assert relay.left.wait(10)
        assert relay.logins == relay.letters == []
        assert 'AUTH' not in relay.heard
