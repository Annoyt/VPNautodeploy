"""Inbound-mail key requests: poller, admin card, approve flow.

User flow being protected: a person without Telegram writes to the
service mailbox → a card with «Выдать/Отклонить» lands in the admin
forum → one click provisions a DEMO key and emails it back. Nothing
is issued without the click, the pre-launch mailbox backlog is never
touched, and machinery senders never become requests.
"""

import imaplib
import socket
import sqlite3
from unittest.mock import MagicMock, Mock, patch

import pytest

from bot.services.mail_intake import MailIntakeService, _RunLimit


def _config(**over):
    cfg = Mock()
    cfg.SMTP_USER = 'svc@gmail.com'
    cfg.SMTP_PASSWORD = 'app-pw'
    cfg.IMAP_HOST = 'imap.test'
    cfg.MAIL_INTAKE_ENABLED = '1'
    cfg.FORUM_ENABLED = True
    cfg.FORUM_GROUP_ID = '-100777'
    cfg.TOPIC_REQUESTS = 15
    cfg.SUPER_ADMIN_ID = '1652899'
    cfg.DEMO_TRAFFIC_GB = 10
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


class _FakeDB:
    """Real sqlite behind the Database surface the service touches."""

    def __init__(self, tmp_path):
        self.path = str(tmp_path / 'bot.db')
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE users (chat_id TEXT, contact_email TEXT, "
            "status TEXT, uuid TEXT, subscription_expiry TEXT, "
            "previous_state TEXT)")
        conn.execute(
            "CREATE TABLE settings_kv (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()
        conn.close()

    def _connect(self):
        return sqlite3.connect(self.path)

    def get_setting(self, key, default=None):
        with self._connect() as c:
            row = c.execute(
                "SELECT value FROM settings_kv WHERE key=?", (key,)
            ).fetchone()
            return row[0] if row else default

    def set_setting(self, key, value):
        with self._connect() as c:
            c.execute(
                "INSERT INTO settings_kv (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value))
            c.commit()
        return True


def _raw(from_addr, subject='хочу ключ', msg_id='<m1@x>'):
    return (
        f'From: {from_addr}\r\nSubject: {subject}\r\n'
        f'Message-ID: {msg_id}\r\n\r\n'
    ).encode()


def _imap(uidnext=100, messages=None):
    """Fake imaplib connection: status/uid(SEARCH)/uid(FETCH)/logout."""
    m = MagicMock()
    m.status.return_value = ('OK', [f'"INBOX" (UIDNEXT {uidnext})'.encode()])
    msgs = messages or {}

    def _uid(cmd, *args):
        if cmd == 'SEARCH':
            uids = ' '.join(str(u) for u in sorted(msgs)).encode()
            return ('OK', [uids])
        if cmd == 'FETCH':
            uid = int(args[0])
            if uid in msgs:
                return ('OK', [(b'HEADER', msgs[uid])])
            return ('OK', [None])
        raise AssertionError(cmd)

    m.uid.side_effect = _uid
    return m


class TestMailIntake:

    def _svc(self, tmp_path, imap, **cfg_over):
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config(**cfg_over))
        svc._connect = Mock(return_value=imap)
        return svc

    def test_first_run_sets_baseline_and_touches_nothing(self, tmp_path):
        svc = self._svc(tmp_path, _imap(uidnext=774, messages={5: _raw('a@b.com')}))
        assert svc.poll_once() == 0
        assert svc.db.get_setting('mail_intake_last_uid') == '774'
        svc.bot.send_message.assert_not_called()

    def test_new_mail_becomes_request_card(self, tmp_path):
        svc = self._svc(tmp_path, _imap(messages={800: _raw('ivan@mail.ru')}))
        svc.db.set_setting('mail_intake_last_uid', '800')

        assert svc.poll_once() == 1

        with svc.db._connect() as c:
            row = c.execute(
                "SELECT from_addr, status FROM email_requests").fetchone()
        assert row == ('ivan@mail.ru', 'pending')
        # Card lands in the requests topic with both buttons.
        kwargs = svc.bot.send_message.call_args.kwargs
        assert kwargs['chat_id'] == '-100777'
        assert kwargs['message_thread_id'] == 15
        buttons = kwargs['reply_markup']['inline_keyboard'][0]
        assert buttons[0]['callback_data'].startswith('mailreq:ok:')
        assert buttons[1]['callback_data'].startswith('mailreq:no:')
        # Cursor advanced past the processed mail.
        assert svc.db.get_setting('mail_intake_last_uid') == '801'

    def test_machinery_and_own_mail_skipped(self, tmp_path):
        svc = self._svc(tmp_path, _imap(messages={
            800: _raw('no-reply@spam.io', msg_id='<m1@x>'),
            801: _raw('mailer-daemon@google.com', msg_id='<m2@x>'),
            802: _raw('svc@gmail.com', msg_id='<m3@x>'),
        }))
        svc.db.set_setting('mail_intake_last_uid', '800')

        assert svc.poll_once() == 0
        svc.bot.send_message.assert_not_called()

    def test_duplicate_message_id_and_open_request_skipped(self, tmp_path):
        svc = self._svc(tmp_path, _imap(messages={
            800: _raw('ivan@mail.ru', msg_id='<same@x>'),
            801: _raw('ivan@mail.ru', msg_id='<same@x>'),      # dup id
            802: _raw('ivan@mail.ru', msg_id='<другое@x>'),    # open request
        }))
        svc.db.set_setting('mail_intake_last_uid', '800')

        assert svc.poll_once() == 1

    def test_known_user_flagged_on_card(self, tmp_path):
        db = _FakeDB(tmp_path)
        with db._connect() as c:
            c.execute("INSERT INTO users (chat_id, contact_email, status) "
                      "VALUES ('ext_1', 'ivan@mail.ru', 'paid')")
            c.commit()
        svc = MailIntakeService(Mock(), db, _config())
        svc._connect = Mock(return_value=_imap(messages={800: _raw('ivan@mail.ru')}))
        svc.db.set_setting('mail_intake_last_uid', '800')

        assert svc.poll_once() == 1
        text = svc.bot.send_message.call_args.kwargs['text']
        assert 'Уже есть юзер' in text

    def test_disabled_by_env(self, tmp_path):
        svc = self._svc(tmp_path, _imap(), MAIL_INTAKE_ENABLED='0')
        assert svc.poll_once() == 0
        svc._connect.assert_not_called()

    def test_pm_fallback_without_forum(self, tmp_path):
        svc = self._svc(tmp_path, _imap(messages={800: _raw('x@y.com')}),
                        FORUM_ENABLED=False)
        svc.db.set_setting('mail_intake_last_uid', '800')

        assert svc.poll_once() == 1
        assert svc.bot.send_message.call_args.kwargs['chat_id'] == '1652899'


class TestLostConnection:
    """A read that fails because the connection is gone is not the letter's
    fault (§89): the letter waits for the next run. The same rules against a
    real connection: tests/integration/test_mail_intake_stall.py."""

    LETTERS = {800: _raw('a@mail.ru', msg_id='<a@x>'),
               801: _raw('b@mail.ru', msg_id='<b@x>'),
               802: _raw('c@mail.ru', msg_id='<c@x>')}

    def _svc(self, tmp_path, failing_at, error):
        """The mailbox answers until the headers of ``failing_at`` are asked
        for; from then on every read raises ``error``."""
        imap = _imap(messages=self.LETTERS)
        answer = imap.uid.side_effect
        gone = []

        def uid(cmd, *args):
            if cmd == 'FETCH' and (gone or int(args[0]) == failing_at):
                gone.append(int(args[0]))
                raise error
            return answer(cmd, *args)

        imap.uid.side_effect = uid
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config())
        svc._connect = Mock(return_value=imap)
        svc.db.set_setting('mail_intake_last_uid', '800')
        return svc, imap, gone

    @pytest.mark.parametrize('error', [
        TimeoutError('The read operation timed out'),
        ConnectionResetError(104, 'Connection reset by peer'),
        imaplib.IMAP4.abort('socket error: EOF'),
    ], ids=['timeout', 'reset', 'abort'])
    def test_the_letter_and_the_ones_after_it_wait(self, tmp_path, error, caplog):
        svc, imap, gone = self._svc(tmp_path, 801, error)
        caplog.set_level('INFO', logger='bot.services.mail_intake')

        assert svc.poll_once() == 1

        assert svc.db.get_setting('mail_intake_last_uid') == '801'
        assert gone == [801], 'nothing more is read on that connection'
        imap.logout.assert_not_called()
        imap.shutdown.assert_called_once()
        said = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
        assert len(said) == 1, said
        assert 'run cut short at uid 801' in said[0], said
        assert '2 letter(s) wait for the next run' in said[0], said

    def test_a_command_the_server_refuses_is_the_letters_own_fault(self, tmp_path, caplog):
        """imaplib's plain error is the server saying no to one command: the
        connection still answers, the letter is skipped as before."""
        imap = _imap(messages=self.LETTERS)
        answer = imap.uid.side_effect

        def uid(cmd, *args):
            if cmd == 'FETCH' and int(args[0]) == 801:
                raise imaplib.IMAP4.error('FETCH command error: BAD')
            return answer(cmd, *args)

        imap.uid.side_effect = uid
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config())
        svc._connect = Mock(return_value=imap)
        svc.db.set_setting('mail_intake_last_uid', '800')
        caplog.set_level('INFO', logger='bot.services.mail_intake')

        assert svc.poll_once() == 2

        assert svc.db.get_setting('mail_intake_last_uid') == '803'
        imap.logout.assert_called_once()
        said = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
        assert len(said) == 1 and 'uid 801 failed' in said[0], said

    def test_a_search_that_fails_moves_nothing(self, tmp_path, caplog):
        imap = _imap(messages=self.LETTERS)
        imap.uid.side_effect = TimeoutError('The read operation timed out')
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config())
        svc._connect = Mock(return_value=imap)
        svc.db.set_setting('mail_intake_last_uid', '800')
        caplog.set_level('INFO', logger='bot.services.mail_intake')

        assert svc.poll_once() == 0

        assert svc.db.get_setting('mail_intake_last_uid') == '800'
        imap.logout.assert_not_called()
        said = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
        assert len(said) == 1 and 'looking for new letters' in said[0], said

    def test_a_mailbox_that_does_not_open(self, tmp_path, caplog):
        """Whatever the reason, the wrong password too: the run says so and
        the next one tries again."""
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config())
        svc._connect = Mock(side_effect=imaplib.IMAP4.error(
            b'[AUTHENTICATIONFAILED] Invalid credentials (Failure)'))
        svc.db.set_setting('mail_intake_last_uid', '800')
        caplog.set_level('INFO', logger='bot.services.mail_intake')

        assert svc.poll_once() == 0
        assert svc.poll_once() == 0

        said = [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']
        assert len(said) == 2, said
        assert 'run cut short opening the mailbox' in said[0], said
        assert 'run 2 in a row' in said[1], said
        assert 'app-pw' not in ''.join(said)

    def test_the_port_and_the_limits_reach_the_connection(self, monkeypatch):
        """What prod dials: the mailbox's host, 993 unless the config says
        otherwise, 20 s a step; and the run's limit sees the connection."""
        import bot.services.mail_intake as mail_intake
        made = []

        class Fake:
            def __init__(self, host, port, *, timeout, limit=None):
                made.append((host, port, timeout, limit))

            def login(self, user, password):
                made.append(('login', user))

            def select(self, box, readonly=False):
                made.append(('select', box, readonly))

        monkeypatch.setattr(mail_intake, '_Mailbox', Fake)
        limit = object()
        MailIntakeService(Mock(), Mock(), _config())._connect(limit)
        MailIntakeService(Mock(), Mock(), _config(IMAP_PORT='1993'))._connect()

        assert made[0] == ('imap.test', 993, 20, limit)
        assert made[1:3] == [('login', 'svc@gmail.com'), ('select', 'INBOX', True)]
        assert made[3] == ('imap.test', 1993, 20, None)
        assert MailIntakeService.OP_TIMEOUT_S < MailIntakeService.RUN_DEADLINE_S < 180, \
            'a run ends before the next is due: start_scheduler runs the job every 3 minutes'


class TestRunLimit:
    """The limit on a whole run shuts the mailbox's connection: the far side
    of a socket pair reads the end of the stream."""

    @pytest.fixture
    def pair(self):
        near, far = socket.socketpair()
        far.settimeout(10)
        yield near, far
        near.close()
        far.close()

    def test_the_connection_is_shut_when_the_time_passes(self, pair):
        near, far = pair
        limit = _RunLimit(0.05)
        limit.watch(near)

        assert far.recv(1) == b''
        assert limit.passed

    def test_a_connection_opened_after_it_is_shut_at_once(self, pair):
        """A connect and a handshake are not under the limit: they have the
        step's own. What they open late is not read from."""
        near, far = pair
        limit = _RunLimit(0.05)
        limit._timer.join(10)
        assert limit.passed

        limit.watch(near)

        assert far.recv(1) == b''

    def test_a_run_that_ended_in_time_shuts_nothing(self, pair):
        near, far = pair
        limit = _RunLimit(3)
        limit.watch(near)
        limit.cancel()
        limit._timer.join(10)

        assert not limit.passed
        far.setblocking(False)
        with pytest.raises(BlockingIOError):
            far.recv(1)


class TestMailRequestCallback:

    def _handler(self, tmp_path, status='pending'):
        from bot.handlers.callbacks.admin import MailRequestHandler
        db = _FakeDB(tmp_path)
        with db._connect() as c:
            c.execute(
                "CREATE TABLE email_requests (id INTEGER PRIMARY KEY, "
                "from_addr TEXT, status TEXT, decided_by TEXT, decided_at TEXT)")
            c.execute("INSERT INTO email_requests VALUES (7, 'ivan@mail.ru', ?, NULL, NULL)",
                      (status,))
            c.execute("CREATE TABLE admin_logs (a TEXT)")
            c.commit()
        db.log_admin_action = Mock()
        h = MailRequestHandler(Mock(), db, _config())
        h.validator = Mock()   # admin check passes
        return h

    def _update(self):
        return {'callback_query': {
            'id': 'cb1',
            'message': {'message_thread_id': 15},
        }}

    def test_approve_provisions_demo_and_mails_key(self, tmp_path):
        h = self._handler(tmp_path)
        mailer = Mock()
        mailer.is_configured.return_value = True
        mailer.send_key.return_value = True
        h.bot.services = {'email': mailer}

        with patch('bot.handlers.admin.AdminHandler') as AH:
            AH.return_value._provision_email_user.return_value = 'https://sub/x'
            h.handle(self._update(), '-100777', '1652899',
                     data='mailreq:ok:7')
            import time
            time.sleep(0.2)   # sender worker thread

        # A demo key by mail starts on the other-clients allowance; the
        # NekoVPN app raises it (bot/services/demo_tiers.py).
        AH.return_value._provision_email_user.assert_called_once_with(
            'ivan@mail.ru', 5, 30, status='demo')
        mailer.send_key.assert_called_once()
        with h.db._connect() as c:
            assert c.execute("SELECT status FROM email_requests WHERE id=7"
                             ).fetchone()[0] == 'approved'

    def test_reject_marks_and_does_not_provision(self, tmp_path):
        h = self._handler(tmp_path)
        with patch('bot.handlers.admin.AdminHandler') as AH:
            h.handle(self._update(), '-100777', '1652899',
                     data='mailreq:no:7')
        AH.return_value._provision_email_user.assert_not_called()
        with h.db._connect() as c:
            assert c.execute("SELECT status FROM email_requests WHERE id=7"
                             ).fetchone()[0] == 'rejected'

    def test_already_processed_answered_without_side_effects(self, tmp_path):
        h = self._handler(tmp_path, status='approved')
        with patch('bot.handlers.admin.AdminHandler') as AH:
            h.handle(self._update(), '-100777', '1652899',
                     data='mailreq:ok:7')
        AH.return_value._provision_email_user.assert_not_called()
        h.bot.answer_callback_query.assert_called_once()


def test_fully_encoded_from_header_still_parses(tmp_path):
    """Some senders RFC2047-encode the entire From value, address and
    all — the poller must decode before parseaddr or every such letter
    is silently dropped (caught live on 2026-08-19)."""
    from email.header import Header
    encoded_from = Header('Тест Флоу <ivan@mail.ru>', 'utf-8').encode()
    raw = (
        f'From: {encoded_from}\r\nSubject: key please\r\n'
        f'Message-ID: <enc@x>\r\n\r\n'
    ).encode()

    svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config())
    svc._connect = Mock(return_value=_imap(messages={800: raw}))
    svc.db.set_setting('mail_intake_last_uid', '800')

    assert svc.poll_once() == 1
    with svc.db._connect() as c:
        assert c.execute("SELECT from_addr FROM email_requests"
                         ).fetchone()[0] == 'ivan@mail.ru'
