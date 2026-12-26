"""Inbound-mail key requests: poller, admin card, approve flow.

User flow being protected: a person without Telegram writes to the
service mailbox → a card with «Выдать/Отклонить» lands in the admin
forum → one click provisions a DEMO key and emails it back. Nothing
is issued without the click, the pre-launch mailbox backlog is never
touched, and machinery senders never become requests.
"""

import imaplib
import re
import socket
import sqlite3
from types import SimpleNamespace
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


class TestCards:
    """One open request, one card (§92): it is sent until Telegram takes it,
    and not again after that. The same with a mailbox and the bot's own
    client: tests/integration/test_mail_intake_stall.py."""

    def _svc(self, tmp_path, *addrs, **cfg_over):
        """An open request per address, and nothing new in the mailbox."""
        svc = MailIntakeService(Mock(), _FakeDB(tmp_path), _config(**cfg_over))
        svc._connect = Mock(side_effect=lambda limit: _imap())
        svc.db.set_setting('mail_intake_last_uid', '800')
        svc._ensure_table()
        with svc.db._connect() as c:
            c.executemany("INSERT INTO email_requests (from_addr) VALUES (?)",
                          [(a,) for a in addrs])
        return svc

    @staticmethod
    def _telegram(svc, refuses=()):
        """The admins' chat, as the addresses on its cards. Telegram takes no
        card of an address in ``refuses``."""
        sent = []

        def send(**message):
            addr = re.search('От: <code>(.+?)</code>', message['text']).group(1)
            if addr in refuses:
                return None
            sent.append(addr)
            return {'message_id': len(sent)}

        svc.bot.send_message.side_effect = send
        return sent

    @staticmethod
    def _warnings(caplog):
        return [r.getMessage() for r in caplog.records if r.levelname == 'WARNING']

    def test_a_refused_card_does_not_hold_the_others(self, tmp_path, caplog):
        svc = self._svc(tmp_path, 'a@mail.ru', 'b@mail.ru', 'c@mail.ru')
        refuses = {'b@mail.ru'}
        sent = self._telegram(svc, refuses)

        svc.poll_once()

        assert sent == ['a@mail.ru', 'c@mail.ru']
        (said,) = self._warnings(caplog)
        assert '1 request card(s) did not go (2)' in said

        refuses.clear()
        svc.poll_once()
        svc.poll_once()
        assert sent == ['a@mail.ru', 'c@mail.ru', 'b@mail.ru']

    def test_a_send_that_raises_is_a_card_that_did_not_go(self, tmp_path, caplog):
        svc = self._svc(tmp_path, 'a@mail.ru', 'b@mail.ru')
        svc.bot.send_message.side_effect = [RuntimeError('no such thing'), {'message_id': 1}]

        svc.poll_once()

        said = self._warnings(caplog)
        assert 'card of request 1: RuntimeError: no such thing' in said[0], said
        assert '1 request card(s) did not go (1)' in said[1], said

        sent = self._telegram(svc)
        svc.poll_once()
        assert sent == ['a@mail.ru']

    def test_cards_never_taken_do_not_hold_the_rest(self, tmp_path):
        """As many of them as a run sends, and older than the one that can
        go. It gets its turn, after an outage that refused it too."""
        per_run = MailIntakeService.CARDS_PER_RUN
        addrs = [f'u{i}@mail.ru' for i in range(per_run + 1)]
        svc = self._svc(tmp_path, *addrs)
        refuses = set(addrs)
        sent = self._telegram(svc, refuses)
        for _ in range(3):
            svc.poll_once()
        assert sent == []

        refuses.discard(addrs[-1])
        svc.poll_once()
        svc.poll_once()

        assert sent == [addrs[-1]]

    def test_no_more_than_ten_in_a_run(self, tmp_path):
        """Telegram lets a bot send 20 messages a minute into one group, and
        the alerts go there too. The oldest go first."""
        addrs = [f'u{i:02}@mail.ru' for i in range(12)]
        svc = self._svc(tmp_path, *addrs)
        sent = self._telegram(svc)

        svc.poll_once()
        assert sent == addrs[:10]
        svc.poll_once()
        assert sent == addrs

    def test_no_card_is_begun_late(self, tmp_path, monkeypatch):
        """Telegram takes 8 s a card: the cards at 0, 8 and 16 s go, the one
        at 24 s is the next run's."""
        now = [1000.0]
        monkeypatch.setattr('bot.services.mail_intake.time',
                            SimpleNamespace(monotonic=lambda: now[0]))
        addrs = [f'u{i}@mail.ru' for i in range(4)]
        svc = self._svc(tmp_path, *addrs)
        sent = self._telegram(svc)
        send = svc.bot.send_message.side_effect

        def slow(**message):
            now[0] += 8
            return send(**message)

        svc.bot.send_message.side_effect = slow
        svc.poll_once()
        assert sent == addrs[:3]
        svc.poll_once()
        assert sent == addrs

    @pytest.mark.parametrize('status', ['approved', 'rejected'])
    def test_a_decided_request_gets_no_second_card(self, tmp_path, status):
        """Telegram took the card and its answer was lost: the next run would
        send it again, but an admin has pressed a button on it by then."""
        svc = self._svc(tmp_path, 'a@mail.ru')
        self._telegram(svc, {'a@mail.ru'})
        svc.poll_once()
        with svc.db._connect() as c:
            c.execute("UPDATE email_requests SET status = ?", (status,))
        sent = self._telegram(svc)

        svc.poll_once()

        assert sent == []

    def test_a_late_card_says_since_when(self, tmp_path, caplog):
        caplog.set_level('INFO', logger='bot.services.mail_intake')
        svc = self._svc(tmp_path, 'late@mail.ru', 'fresh@mail.ru')
        with svc.db._connect() as c:
            c.execute("UPDATE email_requests SET ts = '2026-12-03 04:05:06' WHERE id = 1")
            c.execute("UPDATE email_requests SET ts = datetime('now', '-9 minutes') "
                      "WHERE id = 2")

        svc.poll_once()

        late, fresh = [c.kwargs['text'] for c in svc.bot.send_message.call_args_list]
        assert '🕓 Заявка ждёт с 03.12 04:05 UTC.' in late.split('\n')
        assert 'ждёт' not in fresh
        said = [r.getMessage() for r in caplog.records]
        assert said == ['mail_intake: card of request 1 went, waiting since 03.12 04:05 UTC']

    def test_the_card_says_what_the_button_does_now(self, tmp_path):
        """Not what it did when the letter came: while the card waited, the
        person got a key in Telegram."""
        svc = self._svc(tmp_path, 'ivan@mail.ru')
        refuses = {'ivan@mail.ru'}
        self._telegram(svc, refuses)
        svc.poll_once()
        assert '= демо' in svc.bot.send_message.call_args.kwargs['text']

        with svc.db._connect() as c:
            c.execute("INSERT INTO users (chat_id, contact_email, status, uuid) "
                      "VALUES ('55', 'ivan@mail.ru', 'demo', 'u-1')")
        refuses.clear()
        svc.poll_once()
        assert 'перешлёт его ключ заново' in svc.bot.send_message.call_args.kwargs['text']

    def test_without_a_forum_the_same(self, tmp_path):
        svc = self._svc(tmp_path, 'a@mail.ru', FORUM_ENABLED=False)
        svc.bot.send_message.side_effect = [None, {'message_id': 1}]

        for _ in range(3):
            svc.poll_once()

        assert [c.kwargs['chat_id'] for c in svc.bot.send_message.call_args_list] == \
            ['1652899', '1652899']

    def test_a_run_that_fails_sends_the_waiting_cards(self, tmp_path):
        svc = self._svc(tmp_path, 'a@mail.ru')
        sent = self._telegram(svc)
        svc.db.get_setting = Mock(side_effect=sqlite3.OperationalError('database is locked'))

        with pytest.raises(sqlite3.OperationalError):
            svc.poll_once()

        assert sent == ['a@mail.ru']

    def test_requests_that_cannot_be_read_wait(self, tmp_path, caplog):
        svc = self._svc(tmp_path, 'a@mail.ru')
        sent = self._telegram(svc)
        connect = svc.db._connect
        svc.db._connect = Mock(side_effect=sqlite3.OperationalError('database is locked'))

        svc._send_cards()

        (said,) = self._warnings(caplog)
        assert 'request cards not looked up' in said
        svc.db._connect = connect
        svc.poll_once()
        assert sent == ['a@mail.ru']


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
