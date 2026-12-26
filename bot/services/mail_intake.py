"""Inbound mail → key requests.

People without Telegram ask for keys by writing to the service mailbox;
until now those letters sat unread until an operator happened to check
and typed /addmail by hand. This poller closes the loop:

  1. Every few minutes read the INBOX over IMAP (same Gmail creds the
     SMTP relay uses).
  2. Only mail that arrived AFTER the feature went live is considered:
     the first run records UIDNEXT as a baseline and touches nothing —
     the historical backlog stays untouched and unread.
  3. Each new letter from a plausible human address becomes a row in
     ``email_requests``.
  4. Each open request gets a card in the admin forum (requests topic)
     with «✅ Выдать» / «❌ Отклонить» buttons. A card Telegram did not
     take goes with a later run, until it goes (§92). Approval provisions
     a DEMO-tier key (user's decision 2026-08-19) and emails it back via
     the existing /addmail machinery.

Nothing is ever issued automatically — the button is the gate, spam
dies in the pending pile.

SOS by mail (IMPROVEMENT_PLAN E24): a letter from a key holder's
``contact_email`` that says sos / help / не работает / не подключается
(subject, or the body with quotes stripped — the body is fetched only for
key holders) is answered with the emergency subscription instead of
becoming a card; see ``bot/services/sos.py``. Unknown senders and letters
without a trigger word take the request path above, unchanged.

A run always returns (§89). The mailbox is opened with a time limit on
every step and one on the whole run; a run the mailbox stops answering
says so in the log, moves its place in the mailbox past the letters it
handled and no further, and leaves the rest to the next run.
"""

import email
import email.utils
import imaplib
import logging
import re
import socket
import threading
import time
from collections import Counter
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)

# Senders that are machinery, not humans.
_MACHINE_SENDER = re.compile(
    r'(no-?reply|mailer-daemon|postmaster|bounce|notification|do-?not-?reply)',
    re.IGNORECASE,
)

_LAST_UID_KEY = 'mail_intake_last_uid'


class AddressOwner(NamedTuple):
    """The user a key request's address belongs to, as the request card
    and «✅ Выдать» (``MailRequestHandler``) see them."""
    chat_id: str
    status: str
    has_key: bool   # demo / paid / support_topic with a uuid
    payer: bool     # paid (lapsed too), or a payer with an open ticket
    lapsed: bool    # a key holder whose paid-until date has passed


# A key holder first, a payer before a demo user: when two rows share the
# address, «Выдать» must find the one whose key and tier it would touch.
_OWNER_SQL = (
    "SELECT chat_id, status, "
    "(status IN ('demo', 'paid', 'support_topic') "
    " AND uuid IS NOT NULL AND uuid != '') AS has_key, "
    "(status = 'paid' OR (status = 'support_topic' AND ("
    " (subscription_expiry IS NOT NULL AND subscription_expiry != '')"
    " OR previous_state = 'paid'))) AS payer, "
    "uuid, subscription_expiry, previous_state "
    "FROM users WHERE LOWER(TRIM(contact_email)) = ? "
    "ORDER BY has_key DESC, payer DESC LIMIT 1"
)


# The open requests that have no card yet, the oldest first; the last
# column is since when a request waits, for one that waits long.
_NO_CARD_SQL = (
    "SELECT id, from_addr, subject, "
    "CASE WHEN ts <= datetime('now', ?) THEN strftime('%d.%m %H:%M', ts) END "
    "FROM email_requests WHERE status = 'pending' AND card_at IS NULL "
    "ORDER BY id"
)


def address_owner(db, addr: str) -> Optional[AddressOwner]:
    """Who the address of a key request belongs to: the user whose
    ``contact_email`` it is, case and spaces aside. None when nobody has
    it, or when the lookup fails. ``users.email`` is the synthetic panel
    id and never matches a real address.

    «Выдать» re-sends a key holder's own key, gives a payer without a key
    nothing, and a demo key to anyone else (§76); the card says which."""
    try:
        with db._connect() as conn:
            row = conn.execute(
                _OWNER_SQL, ((addr or '').strip().lower(),)).fetchone()
    except Exception as e:
        logger.warning(f"mail_intake: owner lookup failed: {e}")
        return None
    if not row:
        return None
    has_key, payer = bool(row[2]), bool(row[3])
    # Lapsed by the payer rule «🔑 Мой ключ» and the re-send use
    # (billing.tier_client_values): only a payment turns such a key on.
    from types import SimpleNamespace
    from bot.services.ru_exit import is_eligible
    lapsed = has_key and payer and not is_eligible(SimpleNamespace(
        status=row[1], uuid=row[4], subscription_expiry=row[5],
        previous_state=row[6]))
    return AddressOwner(str(row[0]), row[1] or '', has_key, payer, lapsed)


# What a connection that is gone raises: a timeout, a reset or a TLS error
# (all OSError), or imaplib's own word for a connection it can no longer use.
# imaplib.IMAP4.error alone is the server refusing one command.
_GONE = (OSError, imaplib.IMAP4.abort)


def _why(error: BaseException) -> str:
    return f"{type(error).__qualname__}: {error}"


class _MailboxLost(Exception):
    """A read on the mailbox's connection failed with one of _GONE: nothing
    more is read on it, and the letter being read was not handled."""


class _Stopped(NamedTuple):
    """Where a run was cut short, on what, and how many letters it left.
    The error as text: the exception itself would keep the connection's
    frames alive."""
    where: str
    why: str
    waiting: int = 0


class _RunLimit:
    """Ends a run that takes too long: shuts the mailbox's connection
    ``seconds`` after the run began.

    The time limit on the socket bounds one read, and a far side that sends
    a byte at a time passes it for ever. Once the connection is shut, the
    read the run is waiting in fails, and so does every read after it.
    """

    def __init__(self, seconds: float):
        self.seconds = seconds
        self.passed = False
        self._sock = None
        self._lock = threading.Lock()
        self._timer = threading.Timer(seconds, self._end)
        self._timer.name = 'mail-intake-run-limit'
        self._timer.daemon = True
        self._timer.start()

    def watch(self, sock) -> None:
        """The connection to shut. One opened after the time has passed is
        shut at once."""
        with self._lock:
            self._sock = sock
            late = self.passed
        if late:
            self._shut(sock)

    def cancel(self) -> None:
        self._timer.cancel()

    def _end(self) -> None:
        with self._lock:
            self.passed = True
            sock = self._sock
        if sock is not None:
            self._shut(sock)

    @staticmethod
    def _shut(sock) -> None:
        try:
            # The TCP shutdown alone. SSLSocket.shutdown() also drops the
            # TLS state, from under the thread that is reading through it.
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except OSError:
            pass


class _Mailbox(imaplib.IMAP4_SSL):
    """The mailbox's connection. The run's limit gets it as soon as it is
    open: the greeting and the login are read under the limit too."""

    def __init__(self, host, port, *, timeout, limit=None):
        self._limit = limit
        super().__init__(host, port, timeout=timeout)

    def open(self, host='', port=imaplib.IMAP4_SSL_PORT, timeout=None):
        super().open(host, port, timeout)
        if self._limit is not None:
            self._limit.watch(self.sock)


def _close(m, say_goodbye: bool) -> None:
    """LOGOUT on a connection that answers. One that is gone is only closed:
    a LOGOUT there would hold the run for one more time limit."""
    if say_goodbye:
        try:
            m.logout()
            return
        except Exception:
            pass
    try:
        m.shutdown()
    except Exception:
        pass


class MailIntakeService:
    """IMAP poller that turns inbound letters into admin-approvable
    key requests."""

    # One connect, TLS handshake, read or write on the mailbox's connection.
    # The relay's SMTP has the same (email_service.SMTP_TIMEOUT_S).
    OP_TIMEOUT_S = 20
    # The mailbox's part of a run, from its start; the job runs every 180 s.
    # The limit acts on the mailbox's connection: a name being looked up, or
    # the reply to an SOS already on its way, end by their own limits.
    RUN_DEADLINE_S = 90
    # The cards of one run. Telegram takes 20 messages a minute from a bot
    # into one group, and the alerts go to the same group.
    CARDS_PER_RUN = 10
    # No card is begun this long after the run's first. One that Telegram does
    # not answer for takes a minute (three tries), and a run should end before
    # the next is due: 90 + 20 + 63 s at the most.
    CARDS_S = 20
    # A request older than this gets a card that says since when it waits.
    LATE_CARD_S = 600

    def __init__(self, bot, db, config):
        self.bot = bot
        self.db = db
        self.config = config
        self.imap_host = (getattr(config, 'IMAP_HOST', '') or
                          'imap.gmail.com').strip()
        try:
            self.imap_port = int(getattr(config, 'IMAP_PORT', 993) or 993)
        except (TypeError, ValueError):
            self.imap_port = 993
        self.user = (getattr(config, 'SMTP_USER', '') or '').strip()
        self.password = getattr(config, 'SMTP_PASSWORD', '') or ''
        # Runs in a row that were cut short, for the log.
        self._cut_short = 0
        # Requests whose card went. The table says so too (card_at); this is
        # for when the database does not take that.
        self._carded = set()
        # How many times Telegram did not take a request's card.
        self._refused = Counter()

    def is_configured(self) -> bool:
        if str(getattr(self.config, 'MAIL_INTAKE_ENABLED', '1')
               ).strip().lower() in ('0', 'false', 'no'):
            return False
        return bool(self.user and self.password)

    # ---- storage ----

    def _ensure_table(self) -> None:
        with self.db._connect() as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS email_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT DEFAULT CURRENT_TIMESTAMP,
                    from_addr TEXT NOT NULL,
                    subject TEXT,
                    message_id TEXT,
                    imap_uid INTEGER,
                    known_user TEXT,
                    status TEXT DEFAULT 'pending',
                    decided_by TEXT,
                    decided_at TEXT,
                    card_at TEXT
                )
            ''')
            # When Telegram took the request's card; NULL while it has none.
            # A request from before the column has no mark either: whether its
            # one card went is not known, so an open one gets a card (§92).
            have = {r[1] for r in conn.execute("PRAGMA table_info(email_requests)")}
            if 'card_at' not in have:
                conn.execute("ALTER TABLE email_requests ADD COLUMN card_at TEXT")
            conn.commit()

    # ---- imap plumbing (separate for testability) ----

    def _connect(self, limit: Optional[_RunLimit] = None):
        m = _Mailbox(self.imap_host, self.imap_port,
                     timeout=self.OP_TIMEOUT_S, limit=limit)
        try:
            m.login(self.user, self.password)
            m.select('INBOX', readonly=True)
        except BaseException:
            _close(m, say_goodbye=False)
            raise
        return m

    @staticmethod
    def _uidnext(m) -> Optional[int]:
        typ, data = m.status('INBOX', '(UIDNEXT)')
        if typ != 'OK' or not data:
            return None
        match = re.search(rb'UIDNEXT (\d+)', data[0])
        return int(match.group(1)) if match else None

    # ---- main entry, called from the scheduler ----

    def poll_once(self) -> int:
        """Process new mail, then send the cards that have not gone; returns
        the number of requests created."""
        if not self.is_configured():
            return 0
        self._ensure_table()
        try:
            return self._poll_mailbox()
        finally:
            # Whatever the mailbox did: a request an earlier run recorded may
            # still have no card.
            self._send_cards()

    def _poll_mailbox(self) -> int:
        """Record the requests among the new letters; returns their number.

        Always returns: no step with the mailbox waits longer than
        OP_TIMEOUT_S, and RUN_DEADLINE_S after the run began its connection
        is shut. A run cut short says so in the log; the letters it did not
        get to wait for the next run (§89).
        """
        began = time.monotonic()
        limit = _RunLimit(self.RUN_DEADLINE_S)
        try:
            created, stopped = self._read_mailbox(limit)
        finally:
            limit.cancel()

        if stopped:
            self._cut_short += 1
            why = (f"out of time ({limit.seconds:g} s)" if limit.passed
                   else stopped.why)
            waiting = (f"; {stopped.waiting} letter(s) wait for the next run"
                       if stopped.waiting else "")
            logger.warning(
                f"mail_intake: run cut short {stopped.where}: {why}{waiting}; "
                f"{time.monotonic() - began:.0f} s, run {self._cut_short} in a row")
        elif self._cut_short:
            logger.info(f"mail_intake: the mailbox answers again after "
                        f"{self._cut_short} run(s) cut short")
            self._cut_short = 0
        if created:
            logger.info(f"mail_intake: created {created} key request(s)")
        return created

    def _read_mailbox(self, limit: _RunLimit):
        """(requests created, what cut the run short or None)."""
        try:
            m = self._connect(limit)
        except Exception as e:
            return 0, _Stopped('opening the mailbox', _why(e))

        created, answers = 0, True
        try:
            last_raw = self.db.get_setting(_LAST_UID_KEY)
            if not last_raw:
                # First run: remember where the future starts. The
                # historical backlog is deliberately never processed.
                nxt = self._uidnext(m)
                if nxt:
                    self.db.set_setting(_LAST_UID_KEY, str(nxt))
                    logger.info(f"mail_intake: baseline UID set to {nxt}")
                return 0, None

            last = int(last_raw)
            typ, data = m.uid('SEARCH', None, f'UID {last}:*')
            if typ != 'OK':
                return 0, None
            uids = sorted(int(u) for u in (data[0].split() if data and data[0]
                                           else []) if int(u) >= last)

            for n, uid in enumerate(uids):
                try:
                    if self._process_message(m, uid):
                        created += 1
                except _MailboxLost as e:
                    # Not this letter's fault: it and the ones after it are
                    # read by the next run. Nothing more is asked of a
                    # connection that is gone.
                    answers = False
                    self.db.set_setting(_LAST_UID_KEY, str(uid))
                    return created, _Stopped(f'at uid {uid}', str(e),
                                             len(uids) - n)
                except Exception as e:
                    logger.warning(f"mail_intake: uid {uid} failed: {e}")
            if uids:
                self.db.set_setting(_LAST_UID_KEY, str(uids[-1] + 1))
            return created, None
        except _GONE as e:
            answers = False
            return created, _Stopped('looking for new letters', _why(e))
        finally:
            _close(m, say_goodbye=answers)

    # ---- per-message ----

    @staticmethod
    def _fetch(m, uid: int, what: str):
        """One read of a letter. A connection that is gone is not the
        letter's fault: _MailboxLost, and the letter waits."""
        try:
            return m.uid('FETCH', str(uid), what)
        except _GONE as e:
            raise _MailboxLost(_why(e)) from e

    def _process_message(self, m, uid: int) -> bool:
        typ, data = self._fetch(
            m, uid, '(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT MESSAGE-ID)])')
        if typ != 'OK' or not data or data[0] is None:
            return False
        raw = data[0][1] if isinstance(data[0], tuple) else data[0]
        msg = email.message_from_bytes(raw or b'')
        # Some senders RFC2047-encode the whole From value (address
        # included) — decode before parsing or the address is garbage.
        _name, addr = email.utils.parseaddr(
            self._decode(msg.get('From', '')))
        addr = (addr or '').strip().lower()
        subject = self._decode(msg.get('Subject', ''))[:200]
        message_id = (msg.get('Message-ID', '') or '').strip()[:250]

        from bot.utils.validators import validate_email
        if not addr or not validate_email(addr):
            return False
        if addr == self.user.lower():
            return False
        if _MACHINE_SENDER.search(addr):
            return False

        # SOS from a key holder (IMPROVEMENT_PLAN E24) — ahead of the
        # request path, whose one-open-request rule would swallow it.
        # Everything else (unknown sender, no trigger word) goes on below
        # exactly as before.
        if self._handle_sos_letter(m, uid, addr, subject, message_id):
            return False

        with self.db._connect() as conn:
            if message_id and conn.execute(
                "SELECT 1 FROM email_requests WHERE message_id = ?",
                (message_id,),
            ).fetchone():
                return False
            # One open request per address — a follow-up letter must
            # not spawn a second card.
            if conn.execute(
                "SELECT 1 FROM email_requests WHERE from_addr = ? "
                "AND status = 'pending'", (addr,),
            ).fetchone():
                return False
            owner = address_owner(self.db, addr)
            # Its card goes at the end of the run (_send_cards).
            conn.execute(
                "INSERT INTO email_requests "
                "(from_addr, subject, message_id, imap_uid, known_user) "
                "VALUES (?, ?, ?, ?, ?)",
                (addr, subject, message_id, uid,
                 owner.chat_id if owner else None),
            )
            conn.commit()
        return True

    # ---- SOS by mail (IMPROVEMENT_PLAN E24) ----

    def _sos_user(self, addr: str):
        """The key holder whose ``contact_email`` is ``addr`` (demo / paid /
        support_topic with a uuid), or None. ``users.email`` is the
        synthetic panel id and never matches a real address. Any failure
        → None: the letter then takes the request path, as before."""
        try:
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT chat_id FROM users "
                    "WHERE LOWER(TRIM(contact_email)) = ? "
                    "AND status IN ('demo', 'paid', 'support_topic') "
                    "AND uuid IS NOT NULL AND uuid != '' "
                    "ORDER BY CASE status WHEN 'paid' THEN 0 "
                    "WHEN 'support_topic' THEN 1 ELSE 2 END LIMIT 1",
                    (addr,),
                ).fetchone()
            return self.db.get_user(row[0]) if row else None
        except Exception as e:
            logger.debug(f"mail_intake: sos lookup skipped: {e}")
            return None

    def _letter_body(self, m, uid: int) -> str:
        """The user's own words (quotes stripped) from the first 64 KB."""
        from bot.services.sos import MAIL_BODY_FETCH_BYTES, letter_text
        try:
            typ, data = self._fetch(
                m, uid, f'(BODY.PEEK[]<0.{MAIL_BODY_FETCH_BYTES}>)')
            if typ != 'OK' or not data or data[0] is None:
                return ''
            raw = data[0][1] if isinstance(data[0], tuple) else data[0]
            return letter_text(raw if isinstance(raw, bytes) else b'')
        except _MailboxLost:
            # An empty text would make an SOS a key request (§89).
            raise
        except Exception as e:
            logger.warning(f"mail_intake: uid {uid} body fetch failed: {e}")
            return ''

    def _handle_sos_letter(self, m, uid: int, addr: str, subject: str,
                           message_id: str) -> bool:
        """True when the letter was an SOS from a key holder and is dealt
        with here (answered, or a duplicate); False → the request path."""
        user = self._sos_user(addr)
        if user is None:
            return False
        from bot.services.sos import SosService, match_sos_keywords
        if not (match_sos_keywords(subject)
                or match_sos_keywords(self._letter_body(m, uid))):
            return False
        if message_id:
            try:
                with self.db._connect() as conn:
                    if conn.execute(
                        "SELECT 1 FROM email_requests WHERE message_id = ?",
                        (message_id,),
                    ).fetchone():
                        return True
            except Exception as e:
                logger.warning(f"mail_intake: sos dup check failed: {e}")
        return SosService(self.bot, self.db, self.config).handle_mail_sos(
            user, addr, subject, message_id, uid, mailer=self._mailer())

    def _mailer(self):
        """The SMTP relay (``bot.services['email']`` when the bot has one)."""
        services = getattr(self.bot, 'services', None)
        mailer = services.get('email') if isinstance(services, dict) else None
        if mailer is None:
            from bot.services.email_service import EmailService
            mailer = EmailService(self.config)
        return mailer

    @staticmethod
    def _decode(value) -> str:
        # msg.get() may hand back a Header object for non-ASCII values;
        # everything downstream wants plain str.
        value = str(value or '')
        try:
            parts = email.header.decode_header(value)
            return ''.join(
                p.decode(enc or 'utf-8', 'replace') if isinstance(p, bytes)
                else p
                for p, enc in parts
            )
        except Exception:
            return value

    # ---- the request cards ----

    def _send_cards(self) -> None:
        """Send the card of every open request that has none: the ones this
        run recorded, and the ones Telegram did not take before (§92).

        ``send_message`` never says that a message was lost: it logs the
        failure and returns None. So a request has a card once Telegram
        answered for it (``card_at``), and until then every run sends it
        again. Never raises.
        """
        try:
            with self.db._connect() as conn:
                waiting = conn.execute(
                    _NO_CARD_SQL, (f'-{self.LATE_CARD_S} seconds',)).fetchall()
        except Exception as e:
            logger.warning(f"mail_intake: request cards not looked up: {_why(e)}")
            return

        # The least tried first: a card Telegram never takes must not hold up
        # the ones behind it.
        waiting.sort(key=lambda row: self._refused[row[0]])
        began, failed = time.monotonic(), []
        for req_id, addr, subject, since in waiting[:self.CARDS_PER_RUN]:
            if time.monotonic() - began >= self.CARDS_S:
                break
            if req_id not in self._carded:
                try:
                    went = self._notify_admin(
                        req_id, addr, subject, address_owner(self.db, addr), since)
                except Exception as e:
                    logger.warning(f"mail_intake: card of request {req_id}: {_why(e)}")
                    went = False
                if not went:
                    self._refused[req_id] += 1
                    failed.append(str(req_id))
                    continue
                self._carded.add(req_id)
                if since:
                    logger.info(f"mail_intake: card of request {req_id} went, "
                                f"waiting since {since} UTC")
            self._record_card(req_id)
        if failed:
            logger.warning(f"mail_intake: {len(failed)} request card(s) did not go "
                           f"({', '.join(failed)}); the next run sends them again")

    def _record_card(self, req_id: int) -> None:
        """The request has its card. When the database does not take that, the
        next run records it and does not send the card again."""
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE email_requests SET card_at = CURRENT_TIMESTAMP "
                    "WHERE id = ?", (req_id,))
                conn.commit()
        except Exception as e:
            logger.warning(f"mail_intake: card of request {req_id} went "
                           f"but is not recorded: {_why(e)}")

    def _notify_admin(self, req_id: int, addr: str, subject: str,
                      owner: Optional[AddressOwner],
                      since: Optional[str] = None) -> bool:
        """Send the request's card. True when Telegram took it. ``since``:
        the time the request has been waiting from, when the card is late."""
        from bot.services.demo_tiers import demo_traffic_gb
        demo_gb = demo_traffic_gb(self.config, in_app=False)
        lines = [
            "📨 <b>Заявка на ключ с почты</b>",
            f"От: <code>{addr}</code>",
        ]
        if subject:
            lines.append(f"Тема: {subject}")
        if since:
            lines.append(f"🕓 Заявка ждёт с {since} UTC.")
        # What «Выдать» will do — MailRequestHandler decides the same way.
        if owner is None:
            lines.append(f"«Выдать» = демо {demo_gb} ГБ/мес письмом.")
        elif owner.lapsed:
            lines.append(
                f"⚠️ Уже есть юзер со статусом <b>{owner.status}</b>: платная "
                f"подписка закончилась, ключ выключен — «Выдать» ничего не "
                f"перешлёт. Продлить — /expire."
            )
        elif owner.has_key:
            lines.append(
                f"⚠️ Уже есть юзер со статусом <b>{owner.status}</b> — "
                f"«Выдать» перешлёт его ключ заново, тариф не изменится."
            )
        elif owner.payer:
            lines.append(
                f"⚠️ Уже есть юзер со статусом <b>{owner.status}</b>, ключа "
                f"нет — демо платному «Выдать» не даст. Ключ — /addmail."
            )
        else:
            lines.append(
                f"⚠️ Уже есть юзер со статусом <b>{owner.status}</b>, ключа "
                f"нет — «Выдать» = демо {demo_gb} ГБ/мес письмом."
            )
        keyboard = {'inline_keyboard': [[
            {'text': '✅ Выдать', 'callback_data': f'mailreq:ok:{req_id}'},
            {'text': '❌ Отклонить', 'callback_data': f'mailreq:no:{req_id}'},
        ]]}

        # Forum topic first, admin PM only as fallback (house rule).
        if getattr(self.config, 'FORUM_ENABLED', False) and \
                getattr(self.config, 'FORUM_GROUP_ID', None):
            sent = self.bot.send_message(
                chat_id=self.config.FORUM_GROUP_ID,
                text='\n'.join(lines), parse_mode='HTML',
                reply_markup=keyboard,
                message_thread_id=getattr(self.config, 'TOPIC_REQUESTS', None),
            )
        else:
            sent = self.bot.send_message(
                chat_id=str(self.config.SUPER_ADMIN_ID),
                text='\n'.join(lines), parse_mode='HTML',
                reply_markup=keyboard,
            )
        return sent is not None
