"""A mailbox that stops answering must not stop the mail job (§89).

From 2026-12-15 the mail intake job on entry stopped returning: one run hung,
and APScheduler skipped every later one ("maximum number of running instances
reached") until the bot was restarted. No key request and no SOS letter was
read meanwhile. The mailbox was opened with no time limit, and a read from a
connection the far side has stopped answering on waits for ever.

The stand: the service mailbox on loopback, over TLS, speaking just the IMAP
the poller uses. A test names the step at which it goes silent, answers a
byte at a time, or closes. Behind it the real MailIntakeService, the real
Database and the real scheduler; only Telegram and the SMTP relay are mocks.

What a run owes whatever the mailbox does: it returns, it says in the log
what it could not do, and every letter is handled once, by this run or by a
later one.

And whatever Telegram does (§92): every open request has its card in the
end, and one card.
"""

import logging
import socket
import ssl
import struct
import threading
import time
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from bot.core import telegram_client
from bot.core.database import Database
from bot.core.telegram_client import TelegramClient
from bot.models.user import User
from bot.services import email_service
from bot.services.email_service import EmailService
from bot.services.mail_intake import MailIntakeService
from bot.services.notifications import NotificationService

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

# The limits of a run that is meant to stall: one step, the whole run. Long
# enough that a loaded machine does not time out a step the mailbox answers.
STEP_S, RUN_S = 1.0, 3.0
# What "never returns" is told from: the old code is still waiting after it.
WAIT_S = 30

GROUP, TOPIC_REQUESTS, TOPIC_SUPPORT = -1001234, 15, 17
UUID = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'
LOG = 'bot.services.mail_intake'


# ---- the stand ----

class Mailbox:
    """The service mailbox on loopback: TLS, and the IMAP the poller speaks.

    A test names the step it misbehaves at:

    - ``silent_at``: no answer from that step on. The connection stays open
      and what the client sends is still read;
    - ``drip_at``: the answer to that step comes a byte at a time, without end;
    - ``drop_at``: the connection is closed at that step (``reset`` makes it
      a TCP reset).

    The steps, in the order a run reaches them: ``tls``, ``greeting``,
    ``CAPABILITY``, ``LOGIN``, ``EXAMINE``, then ``STATUS`` (a first run) or
    ``SEARCH``, ``FETCH <uid>`` (a letter's headers), ``BODY <uid>`` (its
    text), ``LOGOUT``. A name matches by its beginning: ``FETCH`` is every
    letter, ``FETCH 801`` one.
    """

    def __init__(self, cert, key):
        self.letters = {}           # uid -> the letter's bytes
        self.uidnext = 900
        self.silent_at = self.drip_at = self.drop_at = None
        self.reset = False
        self.drip_every = 0.05
        self.steps = []             # every step a client reached, in order
        self._tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._tls.load_cert_chain(cert, key)
        self._over = threading.Event()
        self._lock = threading.Lock()
        self._open = set()
        self._listener = socket.create_server(('127.0.0.1', 0))
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._over.set()
        for conn in self._held():
            _shut(conn)
        self._listener.close()

    def left_alone(self, within=10):
        """True once every client has closed its connection."""
        until = time.monotonic() + within
        while self._held():
            if time.monotonic() > until:
                return False
            time.sleep(0.02)
        return True

    def _held(self):
        with self._lock:
            return list(self._open)

    def _accept(self):
        while not self._over.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self._lock:
                self._open.add(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, raw):
        conn = raw
        try:
            self.steps.append('tls')
            how = self._at('tls')
            if how == 'silent':
                while raw.recv(4096):
                    pass
            if how:                 # a handshake that drips is SlowPipe's
                return
            conn = self._tls.wrap_socket(raw, server_side=True)
            with self._lock:
                self._open.discard(raw)
                self._open.add(conn)
            silent = self._misbehaves('greeting', conn, b'* OK ')
            if silent is None:
                return
            if not silent:
                conn.sendall(b'* OK the stand is ready\r\n')
            for line in conn.makefile('rb'):
                tag, _, command = line.strip().partition(b' ')
                step, untagged = self._answer(command.decode())
                if silent:
                    self.steps.append(step)
                    continue
                silent = self._misbehaves(step, conn, b'* ')
                if silent is None:
                    return
                if not silent:
                    conn.sendall(untagged + tag + b' OK done\r\n')
        except (OSError, ValueError):
            pass                    # the client went away
        finally:
            if self.reset:
                try:
                    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                    struct.pack('ii', 1, 0))
                except OSError:
                    pass
            _shut(conn, quietly=self.reset)
            with self._lock:
                self._open.discard(raw)
                self._open.discard(conn)

    def _at(self, step):
        """How the mailbox misbehaves at ``step``, if it does."""
        for how, name in (('drop', self.drop_at), ('silent', self.silent_at),
                          ('drip', self.drip_at)):
            if name and step.startswith(name):
                return how
        return None

    def _misbehaves(self, step, conn, start):
        """False: answer the step. True: say nothing from here on. None: the
        connection is done with."""
        self.steps.append(step)
        how = self._at(step)
        if how == 'drip':
            conn.sendall(start)
            while not self._over.wait(self.drip_every):
                conn.sendall(b'x')
        return {None: False, 'silent': True}.get(how)

    def _answer(self, command):
        """(the step's name, the untagged lines of its answer)."""
        words = command.split()
        name = words[0].upper()
        if name == 'UID':
            name, words = words[1].upper(), words[1:]
        if name == 'CAPABILITY':
            return name, b'* CAPABILITY IMAP4rev1\r\n'
        if name == 'STATUS':
            return name, b'* STATUS INBOX (UIDNEXT %d)\r\n' % self.uidnext
        if name == 'SEARCH':
            # "UID n:*" names the last letter even when its uid is below n.
            first = int(words[-1].split(':')[0])
            uids = sorted(self.letters)
            found = [u for u in uids if u >= first] or uids[-1:]
            return name, b'* SEARCH ' + b' '.join(b'%d' % u for u in found) + b'\r\n'
        if name == 'FETCH':
            uid = int(words[1])
            whole = 'HEADER.FIELDS' not in command
            step = f"{'BODY' if whole else 'FETCH'} {uid}"
            raw = self.letters.get(uid)
            if raw is None:
                return step, b''
            part = raw if whole else raw.split(b'\n\n', 1)[0] + b'\n\n'
            return step, (b'* 1 FETCH (UID %d BODY[] {%d}\r\n' % (uid, len(part))
                          + part + b')\r\n')
        return name, b'* BYE\r\n' if name == 'LOGOUT' else b''


class SlowPipe:
    """Loopback TCP in front of ``port``: what the far side says reaches the
    client a byte at a time, ``every`` seconds apart. The client's own bytes
    pass as they come. A TLS handshake through it takes minutes."""

    def __init__(self, port, every=0.05):
        self._to, self.every = port, every
        self._over = threading.Event()
        self._lock = threading.Lock()
        self._open = set()
        self._listener = socket.create_server(('127.0.0.1', 0))
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._over.set()
        with self._lock:
            held = list(self._open)
        for conn in held:
            _shut(conn)
        self._listener.close()

    def _accept(self):
        while not self._over.is_set():
            try:
                near, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(near,), daemon=True).start()

    def _serve(self, near):
        try:
            far = socket.create_connection(('127.0.0.1', self._to))
        except OSError:
            _shut(near)
            return
        with self._lock:
            self._open.update((near, far))
        threading.Thread(target=self._upstream, args=(near, far), daemon=True).start()
        try:
            while True:
                data = far.recv(4096)
                if not data:
                    return
                for i in range(len(data)):
                    if self._over.wait(self.every):
                        return
                    near.sendall(data[i:i + 1])
        except OSError:
            pass
        finally:
            _shut(near)
            _shut(far)

    @staticmethod
    def _upstream(near, far):
        try:
            while True:
                data = near.recv(4096)
                if not data:
                    return
                far.sendall(data)
        except OSError:
            pass
        finally:
            _shut(far)


class SilentRelay:
    """An SMTP relay on loopback that accepts, says ``lines`` and nothing
    more."""

    def __init__(self, lines=b''):
        self._lines = lines
        self._over = threading.Event()
        self._listener = socket.create_server(('127.0.0.1', 0))
        self._listener.settimeout(0.2)
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self._over.set()
        self._listener.close()

    def _accept(self):
        held = []
        while not self._over.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            held.append(conn)
            if self._lines:
                conn.sendall(self._lines)
        for conn in held:
            _shut(conn)


def _shut(conn, quietly=False):
    if not quietly:
        try:
            conn.shutdown(socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass
    try:
        conn.close()
    except (OSError, ValueError):
        pass


def returns(fn, within=WAIT_S):
    """What ``fn`` returned and how long it took. A ``fn`` that is still
    running after ``within`` seconds fails the test."""
    out = {}

    def work():
        try:
            out['value'] = fn()
        except BaseException as e:      # noqa: BLE001 - handed to the test
            out['error'] = e

    worker = threading.Thread(target=work, daemon=True)
    began = time.monotonic()
    worker.start()
    worker.join(within)
    if worker.is_alive():
        raise TimeoutError(f'still running after {within} s')
    if 'error' in out:
        raise out['error']
    return out['value'], time.monotonic() - began


# ---- fixtures ----

def self_signed(where):
    """A certificate for the stand's mailbox, as two files in ``where``."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'imap.stand')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .sign(key, hashes.SHA256()))
    cert_file, key_file = where / 'cert.pem', where / 'key.pem'
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    return str(cert_file), str(key_file)


@pytest.fixture(scope='module')
def pair(tmp_path_factory):
    return self_signed(tmp_path_factory.mktemp('mailbox-tls'))


@pytest.fixture
def box(pair):
    mailbox = Mailbox(*pair)
    yield mailbox
    mailbox.close()


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    d.set_setting('mail_intake_last_uid', '800')
    return d


@pytest.fixture
def bot():
    b = Mock()
    b.services = {'email': Mock()}
    b.services['email'].send_notice.return_value = True
    return b


def make_config(port, **over):
    cfg = dict(
        SMTP_USER='svc@gmail.com', SMTP_PASSWORD='app-pw',
        IMAP_HOST='127.0.0.1', IMAP_PORT=port,
        MAIL_INTAKE_ENABLED='1', FORUM_ENABLED=True, FORUM_GROUP_ID=GROUP,
        TOPIC_REQUESTS=TOPIC_REQUESTS, TOPIC_SUPPORT=TOPIC_SUPPORT,
        SUPER_ADMIN_ID='1652899', DEMO_TRAFFIC_GB=10,
        BOT_TOKEN='test_token', WEBAPP_URL='https://dash.example.com',
        ENTRY_NODE_IP='203.0.113.20', ENTRY_NODE_PORT=8443,
        REALITY_PUBLIC_KEY='pbk', SNI_VALUE='www.bing.com', SID_VALUE='01',
        WS_HOST='cdn.example.com', WS_PORT=2053, WS_PATH='/p', WS_SNI='cdn.example.com',
        HY2T_PORT='', AGENT_BACKEND='hermes', HERMES_URL='',
    )
    cfg.update(over)
    return SimpleNamespace(**cfg)


def service(bot, db, port, *, stalls=True):
    """The poller on the stand. ``stalls``: with the stand's short limits;
    otherwise with the ones prod runs with."""
    svc = MailIntakeService(bot, db, make_config(port))
    if stalls:
        svc.OP_TIMEOUT_S, svc.RUN_DEADLINE_S = STEP_S, RUN_S
    return svc


def letter(sender, msg_id, subject='хочу ключ', body='Здравствуйте'):
    msg = MIMEText(body, 'plain', 'utf-8')
    msg['From'] = sender
    msg['Subject'] = subject
    msg['Message-ID'] = msg_id
    return msg.as_bytes()


def three_letters():
    return {800: letter('a@mail.ru', '<a@x>'),
            801: letter('b@mail.ru', '<b@x>'),
            802: letter('c@mail.ru', '<c@x>')}


def addresses(messages):
    """Whose key request cards are among ``messages``, in order."""
    return [m['text'].split('<code>')[1].split('</code>')[0] for m in messages
            if 'Заявка на ключ с почты' in m.get('text', '')]


def cards(bot):
    """The addresses of the key request cards the admins got, in order."""
    return addresses(call.kwargs for call in bot.send_message.call_args_list)


def cursor(db):
    return db.get_setting('mail_intake_last_uid')


def warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == LOG and r.levelno >= logging.WARNING]


# ---- the mailbox goes silent ----

# The step it goes silent at; what the run made of the three letters by then:
# the cards it sent, and its place in the mailbox.
SILENT_AT = (
    ('tls', 0, '800'),
    ('greeting', 0, '800'),
    ('LOGIN', 0, '800'),
    ('SEARCH', 0, '800'),
    ('FETCH 800', 0, '800'),
    ('FETCH 801', 1, '801'),
    ('LOGOUT', 3, '803'),
)


class TestSilence:

    @pytest.mark.parametrize('step, done, place', SILENT_AT, ids=[s[0] for s in SILENT_AT])
    def test_the_run_returns_and_the_next_one_reads_the_rest(
            self, step, done, place, box, bot, db, caplog):
        box.letters = three_letters()
        box.silent_at = step
        caplog.set_level(logging.INFO, logger=LOG)

        created, took = returns(service(bot, db, box.port).poll_once)

        assert took < RUN_S + STEP_S + 5, "a step's limit, not a wait for the far side"
        assert created == done == len(cards(bot))
        assert cursor(db) == place, 'the place moves past the letters handled, no further'
        assert box.left_alone(), 'the run closed its connection'
        said = warnings(caplog)
        if step == 'LOGOUT':
            assert said == [], 'every letter was handled: nothing to say'
        else:
            assert len(said) == 1, said
            assert 'run cut short' in said[0] and 'TimeoutError' in said[0], said

        box.silent_at = None
        returns(service(bot, db, box.port, stalls=False).poll_once)

        assert cards(bot) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru'], 'each letter once'
        assert cursor(db) == '803'

    def test_silence_between_two_letters(self, box, bot, db, caplog):
        """The log names the letter the mailbox went silent on and how many
        wait; the connection is closed, not talked to."""
        box.letters = three_letters()
        box.silent_at = 'FETCH 801'
        caplog.set_level(logging.INFO, logger=LOG)

        returns(service(bot, db, box.port).poll_once)

        said = warnings(caplog)
        assert len(said) == 1, said
        assert 'at uid 801' in said[0] and '2 letter(s) wait' in said[0], said
        assert 'run 1 in a row' in said[0], said
        assert box.left_alone()
        assert box.steps[-1] == 'FETCH 801', 'no LOGOUT on a connection that is gone'

    def test_a_first_run(self, box, bot, db, caplog):
        """No place in the mailbox yet: it is not set from an answer that
        never came."""
        db.set_setting('mail_intake_last_uid', '')
        box.letters = three_letters()
        box.silent_at = 'STATUS'
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port).poll_once)

        assert created == 0 and not cursor(db)
        assert len(warnings(caplog)) == 1

        box.silent_at = None
        returns(service(bot, db, box.port, stalls=False).poll_once)
        assert cursor(db) == '900'
        assert cards(bot) == [], 'the letters before the first run are never read'

    def test_the_log_counts_the_runs_and_says_when_it_is_over(self, box, bot, db, caplog):
        box.letters = three_letters()
        box.drop_at = 'greeting'
        svc = service(bot, db, box.port, stalls=False)
        caplog.set_level(logging.INFO, logger=LOG)

        returns(svc.poll_once)
        returns(svc.poll_once)
        box.drop_at = None
        returns(svc.poll_once)
        returns(svc.poll_once)

        said = [r.getMessage() for r in caplog.records if r.name == LOG]
        cut = [s for s in said if 'run cut short' in s]
        assert len(cut) == 2, said
        assert 'run 1 in a row' in cut[0] and 'run 2 in a row' in cut[1], said
        again = [s for s in said if 'answers again' in s]
        assert again == ['mail_intake: the mailbox answers again after 2 run(s) cut short'], said


# ---- an SOS letter ----

class TestSosLetter:
    """A key holder's letter says SOS in its text only: the text is a second
    read, and silence there must not turn the letter into a key request."""

    def _holder(self, db):
        db._users.save(User(chat_id='52291265', username='ivan', status='paid',
                            uuid=UUID, email='user_ivan_52291265@nekovo.ru',
                            lang='ru', contact_email='ivan@mail.ru'))

    def test_silence_on_the_text_leaves_the_letter_for_the_next_run(self, box, bot, db, monkeypatch):
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        monkeypatch.setattr(MK, '_fetch_panel_last_online_ms', lambda self, email: 0)
        self._holder(db)
        box.letters = {800: letter('ivan@mail.ru', '<sos@x>', subject='Вопрос',
                                   body='Добрый день, у меня не работает')}
        box.silent_at = 'BODY 800'

        created, _ = returns(service(bot, db, box.port).poll_once)

        assert created == 0 and cards(bot) == []
        assert cursor(db) == '800'
        bot.services['email'].send_notice.assert_not_called()

        box.silent_at = None
        returns(service(bot, db, box.port, stalls=False).poll_once)

        assert cards(bot) == [], 'an SOS, not a key request'
        assert bot.services['email'].send_notice.call_count == 1
        assert cursor(db) == '801'


# ---- an answer that never ends ----

class TestDrip:
    """Each byte arrives in time, so no single read times out: only the
    run's own limit ends such a run."""

    def test_a_greeting_that_never_ends(self, box, bot, db, caplog):
        box.letters = three_letters()
        box.drip_at = 'greeting'
        caplog.set_level(logging.INFO, logger=LOG)

        created, took = returns(service(bot, db, box.port).poll_once)

        assert created == 0 and cursor(db) == '800'
        assert RUN_S - 0.5 < took < RUN_S + STEP_S + 5
        said = warnings(caplog)
        assert len(said) == 1 and 'out of time' in said[0], said
        assert box.left_alone(), 'the run closed its connection'

    def test_a_letter_that_never_ends(self, box, bot, db, caplog):
        box.letters = three_letters()
        box.drip_at = 'FETCH 801'
        caplog.set_level(logging.INFO, logger=LOG)

        created, took = returns(service(bot, db, box.port).poll_once)

        assert created == 1 and cards(bot) == ['a@mail.ru']
        assert cursor(db) == '801'
        assert took < RUN_S + STEP_S + 5
        said = warnings(caplog)
        assert len(said) == 1, said
        assert 'out of time' in said[0] and 'uid 801' in said[0], said

        box.drip_at = None
        returns(service(bot, db, box.port, stalls=False).poll_once)
        assert cards(bot) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru']

    def test_a_handshake_a_byte_at_a_time(self, box, bot, db, caplog):
        box.letters = three_letters()
        pipe = SlowPipe(box.port)
        caplog.set_level(logging.INFO, logger=LOG)
        try:
            created, took = returns(service(bot, db, pipe.port).poll_once)
        finally:
            pipe.close()

        assert created == 0 and cursor(db) == '800'
        assert took < RUN_S + STEP_S + 5
        assert len(warnings(caplog)) == 1

    def test_the_cards_go_once_the_mailbox_is_closed(self, box, bot, db, caplog):
        """A card can take a minute; it spends none of the mailbox's time."""
        box.letters = three_letters()
        telegram, closed = Telegram(bot), []

        def refuses(message):
            closed.append(box.left_alone())
            return False

        telegram.refuses = refuses
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port, stalls=False).poll_once)

        assert created == 3 and cursor(db) == '803'
        assert closed == [True, True, True]
        assert telegram.cards() == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru']
        assert warnings(caplog) == []


# ---- the connection is closed under the run ----

class TestDrop:
    """Before the fix a closed connection failed every letter after it at
    once, and the place in the mailbox still moved past them all."""

    @pytest.mark.parametrize('reset', (False, True), ids=('closed', 'reset'))
    def test_the_letters_after_it_wait(self, reset, box, bot, db, caplog):
        box.letters = three_letters()
        box.drop_at, box.reset = 'FETCH 801', reset
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port).poll_once)

        assert created == 1 and cursor(db) == '801'
        said = warnings(caplog)
        assert len(said) == 1 and 'uid 801' in said[0], said

        box.drop_at = None
        returns(service(bot, db, box.port, stalls=False).poll_once)
        assert cards(bot) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru']
        assert cursor(db) == '803'


# ---- nothing is wrong ----

class TestAnswering:

    def test_the_stand_is_a_mailbox(self, box, bot, db, caplog):
        box.letters = three_letters()
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port, stalls=False).poll_once)

        assert created == 3 and cursor(db) == '803'
        assert warnings(caplog) == []
        assert box.steps == ['tls', 'greeting', 'CAPABILITY', 'LOGIN', 'EXAMINE', 'SEARCH',
                             'FETCH 800', 'FETCH 801', 'FETCH 802', 'LOGOUT']

    def test_no_new_letters(self, box, bot, db, caplog):
        box.letters = {799: letter('old@mail.ru', '<old@x>')}
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port, stalls=False).poll_once)

        assert created == 0 and cursor(db) == '800' and cards(bot) == []
        assert warnings(caplog) == []

    def test_a_letter_that_cannot_be_handled_is_still_skipped(self, box, bot, db, caplog):
        """Not the mailbox's fault: such a letter would fail every run, so the
        place moves past it, as before. Here the subject decodes to half of a
        surrogate pair, which the database does not take."""
        box.letters = three_letters()
        box.letters[800] = letter('a@mail.ru', '<a@x>',
                                  subject='=?raw-unicode-escape?q?=5Cud800?=')
        caplog.set_level(logging.INFO, logger=LOG)

        created, _ = returns(service(bot, db, box.port, stalls=False).poll_once)

        assert created == 2 and cursor(db) == '803'
        assert cards(bot) == ['b@mail.ru', 'c@mail.ru']
        assert any('uid 800 failed' in s for s in warnings(caplog))


# ---- Telegram does not take the card ----

class Telegram:
    """Telegram behind the bot's ``send_message``. A message it ``refuses``
    gets None, which is all the bot's client says when its tries are over."""

    def __init__(self, bot):
        self.took = []              # what the admins see, in order
        self.up()
        bot.send_message.side_effect = self._send

    def up(self):
        self.refuses = lambda message: False

    def down(self):
        self.refuses = lambda message: True

    def _send(self, **message):
        if self.refuses(message):
            return None
        self.took.append(message)
        return {'message_id': 1000 + len(self.took)}

    def cards(self):
        return addresses(self.took)


# The table as it was made from 2026-08-19 on: nothing says whether a request's
# card went.
TABLE_BEFORE = """
    CREATE TABLE email_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ts TEXT DEFAULT CURRENT_TIMESTAMP,
        from_addr TEXT NOT NULL,
        subject TEXT,
        message_id TEXT,
        imap_uid INTEGER,
        known_user TEXT,
        status TEXT DEFAULT 'pending',
        decided_by TEXT,
        decided_at TEXT
    );
    INSERT INTO email_requests (from_addr, message_id, status) VALUES
        ('open@mail.ru', '<1@x>', 'pending'), ('done@mail.ru', '<2@x>', 'approved'),
        ('no@mail.ru', '<3@x>', 'rejected'), ('sos@mail.ru', '<4@x>', 'sos');
"""


class TestCardNotTaken:
    """The request is in the table, its card is not in the chat (§92). The
    place in the mailbox is past the letter, and a later letter from the
    address falls under the one-open-request rule: before the fix nobody
    ever saw such a request."""

    def test_it_goes_when_telegram_is_back(self, box, bot, db):
        telegram = Telegram(bot)
        svc = service(bot, db, box.port, stalls=False)
        box.letters = {800: letter('a@mail.ru', '<a@x>')}
        telegram.down()

        created, _ = returns(svc.poll_once)

        assert created == 1 and cursor(db) == '801'
        assert telegram.cards() == []

        # The person hears nothing and writes again.
        box.letters[801] = letter('a@mail.ru', '<a2@x>', subject='Вы получили моё письмо?')
        telegram.up()
        returns(svc.poll_once)
        returns(svc.poll_once)

        assert telegram.cards() == ['a@mail.ru'], 'one request, one card'

    def test_not_the_mailbox_nor_a_restart_holds_it(self, box, bot, db):
        """The request remembers that it has no card, not the poller; and a
        mailbox that does not open is no reason to keep a card back."""
        telegram = Telegram(bot)
        box.letters = {800: letter('a@mail.ru', '<a@x>')}
        telegram.down()
        returns(service(bot, db, box.port, stalls=False).poll_once)

        telegram.up()
        box.drop_at = 'tls'
        returns(service(bot, db, box.port).poll_once)
        returns(service(bot, db, box.port).poll_once)

        assert telegram.cards() == ['a@mail.ru']

    def test_what_the_bots_own_client_says(self, box, bot, db, monkeypatch):
        """The real client whose way to Telegram is down raises nothing: None
        is all it says, and all the poller has to go by."""
        monkeypatch.setattr(TelegramClient, 'RETRY_DELAY_BASE', 0)
        monkeypatch.setattr(telegram_client, 'TG_API_OUTAGE',
                            dict(telegram_client.TG_API_OUTAGE))
        client = TelegramClient('stand')
        client.session = Mock()
        client.session.post.side_effect = requests.ConnectionError('no way to Telegram')
        bot.send_message = client.send_message
        box.letters = {800: letter('a@mail.ru', '<a@x>')}
        svc = service(bot, db, box.port, stalls=False)

        created, _ = returns(svc.poll_once)

        assert created == 1 and client.session.post.call_count == client.MAX_RETRIES

        client.session.post.reset_mock(side_effect=True)
        client.session.post.return_value.json.return_value = {
            'ok': True, 'result': {'message_id': 1001}}
        returns(svc.poll_once)
        returns(svc.poll_once)

        (sent,) = client.session.post.call_args_list
        assert addresses([sent.kwargs['json']]) == ['a@mail.ru']

    def test_an_outage_costs_a_run_one_card(self, box, bot, db):
        """A send nobody answers takes up to a minute. The run reads every
        letter, tries one card and leaves the rest to the next run; the job
        is not held for a minute a card."""
        telegram, tries = Telegram(bot), []

        def slow(message):
            tries.append(message)
            time.sleep(0.3)
            return True

        box.letters = three_letters()
        telegram.refuses = slow
        svc = service(bot, db, box.port, stalls=False)
        svc.CARDS_S = 0.2

        created, _ = returns(svc.poll_once)

        assert created == 3 and cursor(db) == '803'
        assert len(tries) == 1

        telegram.up()
        svc.CARDS_S = MailIntakeService.CARDS_S
        returns(svc.poll_once)
        returns(svc.poll_once)
        assert sorted(telegram.cards()) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru']

    def test_open_requests_from_before_get_a_card_once(self, box, bot, db):
        """The table said of no request whether its card went. An open one
        gets a card: a second card costs a glance, none costs the person."""
        with db._connect() as conn:
            conn.executescript(TABLE_BEFORE)
        telegram = Telegram(bot)

        for _ in range(3):
            returns(service(bot, db, box.port, stalls=False).poll_once)

        assert telegram.cards() == ['open@mail.ru']

    def test_a_card_that_cannot_be_recorded_does_not_repeat(self, box, bot, db, caplog):
        """A database that takes no writes must not fill the chat with one
        card every three minutes."""
        telegram = Telegram(bot)
        box.letters = {800: letter('a@mail.ru', '<a@x>')}
        svc = service(bot, db, box.port, stalls=False)
        svc._ensure_table()
        with db._connect() as conn:
            conn.execute("CREATE TRIGGER full BEFORE UPDATE ON email_requests "
                         "BEGIN SELECT RAISE(ABORT, 'the disk is full'); END")
        caplog.set_level(logging.INFO, logger=LOG)

        returns(svc.poll_once)
        returns(svc.poll_once)

        assert telegram.cards() == ['a@mail.ru']
        said = warnings(caplog)
        assert len(said) == 2 and all('not recorded' in s for s in said), said

        # Once it can be recorded, it is: a restart does not repeat it either.
        with db._connect() as conn:
            conn.execute('DROP TRIGGER full')
        returns(svc.poll_once)
        returns(service(bot, db, box.port, stalls=False).poll_once)
        assert telegram.cards() == ['a@mail.ru']


# ---- the job on the scheduler ----

class TestTheJob:

    def test_a_silent_mailbox_does_not_stop_it(self, box, bot, db):
        """What entry's log showed: after the run that hung, every run was
        skipped. Now each run returns, so the scheduler starts the next."""
        box.letters = three_letters()
        box.silent_at = 'greeting'
        notifications = NotificationService(bot, db, make_config(box.port))
        notifications._mail_intake = service(bot, db, box.port)
        notifications._mail_intake.OP_TIMEOUT_S = 0.3
        runs = []

        def job():
            notifications._mail_intake_sync()
            runs.append(time.monotonic())

        scheduler = BackgroundScheduler()
        scheduler.add_job(job, IntervalTrigger(seconds=0.5), id='mail_intake')
        scheduler.start()
        try:
            until = time.monotonic() + WAIT_S
            while len(runs) < 3 and time.monotonic() < until:
                time.sleep(0.1)
        finally:
            scheduler.shutdown(wait=False)

        if len(runs) < 3:
            raise TimeoutError(f'{len(runs)} run(s) returned in {WAIT_S} s')
        assert cursor(db) == '800'

        box.silent_at = None
        notifications._mail_intake = service(bot, db, box.port, stalls=False)
        notifications._mail_intake_sync()
        assert cards(bot) == ['a@mail.ru', 'b@mail.ru', 'c@mail.ru']

    def test_a_run_ends_before_the_next_is_due(self, bot, db):
        """The most a run takes: the mailbox's limit, the cards begun in time,
        and a last one Telegram does not answer for. Each try of that one
        waits for the connection and for the answer, with a pause between."""
        notifications = NotificationService(bot, db, make_config(993))
        notifications.start_scheduler()
        try:
            job = notifications.scheduler.get_job('mail_intake')
        finally:
            notifications.scheduler.shutdown(wait=False)
        tries = TelegramClient.MAX_RETRIES
        pauses = sum(TelegramClient.RETRY_DELAY_BASE * 2 ** n for n in range(tries - 1))
        one_card = tries * 2 * TelegramClient.DEFAULT_TIMEOUT + pauses

        assert job.func == notifications._mail_intake_sync
        assert (MailIntakeService.RUN_DEADLINE_S + MailIntakeService.CARDS_S
                + one_card) < job.trigger.interval.total_seconds()


# ---- the relay ----

class TestTheRelay:
    """Outgoing mail has had a limit since it was written; this keeps it."""

    @pytest.mark.parametrize('lines', (b'', b'220 relay.stand ESMTP\r\n'),
                             ids=('no greeting', 'no answer to EHLO'))
    def test_a_silent_relay_fails_the_send(self, lines, monkeypatch):
        relay = SilentRelay(lines)
        monkeypatch.setattr(email_service, 'SMTP_TIMEOUT_S', 0.3)
        mailer = EmailService(SimpleNamespace(
            SMTP_HOST='127.0.0.1', SMTP_PORT=relay.port, SMTP_USER='svc@gmail.com',
            SMTP_PASSWORD='app-pw', SMTP_FROM='svc@gmail.com', SMTP_FROM_NAME='NekoVPN'))
        try:
            sent, took = returns(lambda: mailer.send_notice('ivan@mail.ru', 'тема', 'текст'))
        finally:
            relay.close()

        assert sent is False
        assert took < 5
