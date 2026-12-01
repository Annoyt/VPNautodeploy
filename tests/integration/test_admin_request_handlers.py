"""The admin's side of demo requests and key requests by mail (§76).

What the admin presses or types, and the row a user is left with:

- «❌ Reject» saved the row it had read before the move, so the status
  went back to pending_demo: the user was told «отклонена» and the
  request stayed open in /pending and the digest.
- /reject sent the language code where the reason goes («Причина: ru»),
  always in Russian, and revoked the key of whoever it was given, a
  payer's too, while the status stayed as it was.
- /approve told the admin and the user «одобрен» on a status the state
  machine would not move, and moved a payer with an open ticket to demo.
- «🔄 Reset Approval» sits on rejected users' cards and went through
  transition(new), which only banned allows: it refused every one of
  them. On a banned user it saved the old row after the move, so the
  user stayed banned, though told «сброшено».
- «✅ Выдать» on a mail request re-provisioned a payer's address as a
  demo key: status, quota and paid-until date gone. The card had
  promised «перешлёт ключ заново».
- The dashboard's ⭐ grant promised Hysteria2 Turbo, off since 2026-09-21.
- «🔒 Закрыть» under a ticket took only the super admin, while the forum's
  chat admins answer tickets; /close in the topic took anyone in the group.
  The owner, 2026-12-01: both for the forum's admins, «🚫 Бан» stays with
  the super admin.

Real sqlite (users, email_requests); the exit panel is the relational
fake (``relational_panel.Panel``), with a remove for the key revocation.
Telegram and SMTP are mocks: the texts they were given are the assertion.
"""

import threading
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from bot.config.constants import BYTES_PER_GB as GB
from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.handlers.admin.users import AdminUsersMixin
from bot.handlers.callbacks.admin import (
    BanFromTicketHandler, CloseTicketHandler, MailRequestHandler,
    RejectUserHandler, ResetApprovalHandler,
)
from bot.handlers.forum import ForumHandler
from bot.models.user import User
from bot.services.mail_intake import MailIntakeService
from bot.services.subscription import SubscriptionService

from . import relational_panel
from .relational_panel import now_ms

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

ADMIN = '1652899'
GROUP = '-1001234'
TOPIC_REQUESTS = 15
CID = '52291265'
UUID = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'
PANEL_ID = f'user_ivan_{CID}@nekovo.ru'
ADDR = 'ivan@mail.ru'


class Panel(relational_panel.Panel):
    """The relational fake plus the remove a key revocation makes."""

    def remove_client_sync(self, email):
        self.calls.append(('remove', email))
        self.attached.discard(email)
        self.rows.pop(email, None)
        return True


def make_config(**over):
    cfg = dict(
        SUPER_ADMIN_ID=ADMIN, FORUM_ENABLED=False, FORUM_GROUP_ID=GROUP,
        TOPIC_REQUESTS=TOPIC_REQUESTS, TOPIC_USERS=19, TOPIC_REJECTED=20,
        SMTP_USER='svc@gmail.com', SMTP_PASSWORD='app-pw', IMAP_HOST='imap.test',
        MAIL_INTAKE_ENABLED='1', BOT_TOKEN='test_token',
        WEBAPP_URL='https://dash.example.com', INBOUND_ID=1,
        PAID_TRAFFIC_GB=100, PAID_LIMIT_IP=5, DEMO_TRAFFIC_GB=10,
        DEMO_OTHER_TRAFFIC_GB=5, DEMO_DAYS=30, DEMO_LIMIT_IP=2,
        ENTRY_NODE_IP='203.0.113.20', ENTRY_NODE_PORT=8443,
        REALITY_PUBLIC_KEY='pbk', SNI_VALUE='www.bing.com', SID_VALUE='01',
        MAX_REJECT_RETRIES=10,
    )
    cfg.update(over)
    return SimpleNamespace(**cfg)


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso_in(days):
    return (utcnow() + timedelta(days=days)).replace(microsecond=0).isoformat()


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    d.set_setting('mail_intake_last_uid', '800')
    return d


def seed(db, status, *, chat_id=CID, username='ivan', key=False, **extra):
    """A user row as the bot writes it; ``key`` gives them a uuid and
    the panel id their key lives under."""
    if key:
        extra.setdefault('uuid', UUID)
        extra.setdefault('email', PANEL_ID)
    db._users.save(User(chat_id=chat_id, username=username, status=status,
                        **extra))
    return db.get_user(chat_id)


def make_bot(panel=None, mailer=None):
    bot = MagicMock()
    bot.services = {}
    if panel is not None:
        bot.services['xui'] = panel
    if mailer is not None:
        bot.services['email'] = mailer
    return bot


def said_to(bot, chat_id):
    """The texts a chat got from the bot, in order."""
    return [c.kwargs.get('text', '') for c in bot.send_message.call_args_list
            if str(c.kwargs.get('chat_id')) == str(chat_id)]


def press(handler_cls, bot, db, data, config=None):
    update = {'callback_query': {
        'id': 'cb1',
        'message': {'message_id': 77, 'chat': {'id': int(GROUP)},
                    'message_thread_id': 20, 'text': 'card'},
    }}
    handler_cls(bot, db, config or make_config()).handle(
        update, GROUP, ADMIN, data=data)


# ---------------------------------------------------------------- «❌ Reject»

class TestRejectButton:

    def test_the_request_stays_rejected(self, db):
        seed(db, 'pending_demo', key=True, previous_state='new')
        panel = Panel()
        panel.has(PANEL_ID)
        bot = make_bot(panel)
        press(RejectUserHandler, bot, db, f'reject:{CID}')

        row = db.get_user(CID)
        assert (row.status, row.reject_count, row.previous_state) == \
            ('rejected', 1, 'pending_demo')
        assert (row.uuid, row.email) == (None, None)       # the key is gone
        assert ('remove', PANEL_ID) in panel.calls
        # gone from /pending and from the hourly digest
        assert CID not in [u.chat_id for u in db.get_pending_users()]
        assert said_to(bot, CID) == ["❌ Заявка отклонена.\n\nПричина: Заявка отклонена"]

    def test_the_reason_is_in_the_users_language(self, db):
        seed(db, 'pending_demo', username=None, lang='en')
        bot = make_bot(Panel())
        press(RejectUserHandler, bot, db, f'reject:{CID}')
        assert said_to(bot, CID) == ["❌ Request rejected.\n\nReason: No Telegram username"]


# ------------------------------------------------------------------- /reject

class TestRejectCommand:

    def reject(self, db, bot, who='@ivan'):
        AdminUsersMixin(bot, db, make_config()).reject_user(ADMIN, [who])
        return said_to(bot, ADMIN)[-1]

    def test_the_reason_not_the_language_code(self, db):
        seed(db, 'pending_demo', username=None, lang='ru')
        bot = make_bot(Panel())
        assert self.reject(db, bot, CID) == f'❌ user_{CID} отклонён.'
        assert said_to(bot, CID) == \
            ["❌ Заявка отклонена.\n\nПричина: Отсутствует username в Telegram"]

    def test_an_english_user_reads_english(self, db):
        seed(db, 'pending_demo', lang='en')
        bot = make_bot(Panel())
        self.reject(db, bot)
        assert said_to(bot, CID) == ["❌ Request rejected.\n\nReason: Request declined"]

    def test_the_rejection_counts(self, db):
        seed(db, 'pending_demo', reject_count=2)
        self.reject(db, make_bot(Panel()))
        row = db.get_user(CID)
        assert (row.status, row.reject_count) == ('rejected', 3)

    def test_a_payer_keeps_the_key(self, db):
        seed(db, 'paid', key=True, subscription_expiry=iso_in(20), quota_gb=100.0)
        panel = Panel()
        panel.has(PANEL_ID, total=100 * GB)
        bot = make_bot(panel)

        assert self.reject(db, bot) == \
            '❌ @ivan не отклонён: статус paid, заявки на рассмотрении нет. Закрыть доступ — /ban.'
        row = db.get_user(CID)
        assert (row.status, row.uuid, row.email) == ('paid', UUID, PANEL_ID)
        assert panel.works(PANEL_ID) and ('remove', PANEL_ID) not in panel.calls
        assert said_to(bot, CID) == []


# ------------------------------------------------------------------ /approve

class TestApproveCommand:

    def approve(self, db, bot):
        AdminUsersMixin(bot, db, make_config()).approve_user(ADMIN, ['@ivan'])
        return said_to(bot, ADMIN)[-1]

    def test_a_request_is_approved(self, db):
        seed(db, 'pending_demo')
        bot = make_bot()
        assert self.approve(db, bot) == '✅ @ivan одобрен и активирован.'
        assert db.get_user(CID).status == 'platform_select'
        assert said_to(bot, CID)[0].startswith('✅ Ваша заявка одобрена!')

    @pytest.mark.parametrize('status', ['new', 'rejected', 'banned'])
    def test_no_request_no_message_to_the_user(self, db, status):
        seed(db, status)
        bot = make_bot()
        assert self.approve(db, bot) == \
            f'❌ @ivan не одобрен: статус {status}, заявки на рассмотрении нет.'
        assert db.get_user(CID).status == status
        assert said_to(bot, CID) == []

    def test_a_payer_with_a_ticket_stays_a_payer(self, db):
        seed(db, 'support_topic', key=True, previous_state='paid',
             subscription_expiry=iso_in(20))
        bot = make_bot()
        assert self.approve(db, bot) == 'ℹ️ @ivan уже одобрен (статус support_topic).'
        assert db.get_user(CID).status == 'support_topic'
        assert said_to(bot, CID) == []


# -------------------------------------------------------- «🔄 Reset Approval»

class TestResetApproval:

    def test_a_rejected_user_is_reset(self, db):
        seed(db, 'rejected', key=True, reject_count=3, platform='android')
        panel = Panel()
        panel.has(PANEL_ID)
        bot = make_bot(panel)
        press(ResetApprovalHandler, bot, db, f'reset_approval:{CID}')

        row = db.get_user(CID)
        assert (row.status, row.reject_count, row.platform) == ('new', 0, None)
        assert (row.uuid, row.email) == (None, None)
        assert ('remove', PANEL_ID) in panel.calls
        assert said_to(bot, CID) == \
            ["⚠️ Ваше одобрение было сброшено. Вы можете подать новую заявку через /start"]
        assert said_to(bot, GROUP) == [f'🔄 Approval reset for user {CID} (@ivan).']

    def test_a_banned_user_is_reset_for_real(self, db):
        seed(db, 'banned', reject_count=1)
        bot = make_bot(Panel())
        press(ResetApprovalHandler, bot, db, f'reset_approval:{CID}')
        row = db.get_user(CID)
        assert (row.status, row.reject_count) == ('new', 0)

    def test_a_reset_whose_move_fails_changes_nothing(self, db):
        seed(db, 'rejected', key=True, reject_count=3, platform='android')
        panel = Panel()
        panel.has(PANEL_ID)
        bot = make_bot(panel)
        with patch('bot.handlers.callbacks.admin.StateMachine.set_state',
                   return_value=False):
            press(ResetApprovalHandler, bot, db, f'reset_approval:{CID}')

        row = db.get_user(CID)
        assert (row.status, row.reject_count, row.platform, row.uuid) == \
            ('rejected', 3, 'android', UUID)
        assert panel.works(PANEL_ID)
        assert said_to(bot, CID) == []
        assert said_to(bot, GROUP) == [
            f'❌ Cannot reset user {CID}: invalid state transition from rejected']

    @pytest.mark.parametrize('status', ['paid', 'demo', 'pending_demo'])
    def test_an_old_card_never_wipes_a_working_user(self, db, status):
        seed(db, status, key=True)
        panel = Panel()
        panel.has(PANEL_ID)
        bot = make_bot(panel)
        press(ResetApprovalHandler, bot, db, f'reset_approval:{CID}')

        row = db.get_user(CID)
        assert (row.status, row.uuid, row.email) == (status, UUID, PANEL_ID)
        assert panel.works(PANEL_ID)
        assert said_to(bot, CID) == []
        assert said_to(bot, GROUP) == [
            f'❌ Cannot reset user {CID}: invalid state transition from {status}']


# --------------------------------------------------- key requests by mail

def letter(sender=ADDR, subject='хочу ключ', msg_id='<m1@x>'):
    msg = MIMEText('', 'plain', 'utf-8')
    msg['From'] = sender
    msg['Subject'] = subject
    msg['Message-ID'] = msg_id
    return msg.as_bytes()


def fake_imap(messages):
    m = MagicMock()
    m.status.return_value = ('OK', [b'"INBOX" (UIDNEXT 900)'])

    def _uid(cmd, *args):
        if cmd == 'SEARCH':
            return ('OK', [' '.join(str(u) for u in sorted(messages)).encode()])
        if cmd == 'FETCH':
            raw = messages.get(int(args[0]))
            if raw is None:
                return ('OK', [None])
            if 'HEADER.FIELDS' in args[1]:
                return ('OK', [(b'HEADER', raw.split(b'\n\n', 1)[0] + b'\n\n')])
            return ('OK', [(b'BODY', raw), b')'])
        raise AssertionError(cmd)

    m.uid.side_effect = _uid
    return m


def request_card(db, bot, sender=ADDR):
    """A letter comes in: (request id, the card's text)."""
    svc = MailIntakeService(bot, db, make_config())
    svc._connect = Mock(return_value=fake_imap({800: letter(sender)}))
    assert svc.poll_once() == 1
    card = bot.send_message.call_args.kwargs
    req_id = card['reply_markup']['inline_keyboard'][0][0]['callback_data'].split(':')[2]
    return req_id, card['text']


def issue(db, bot, req_id, card_text):
    """«✅ Выдать»: the card as the handler left it, once the letter went."""
    update = {'callback_query': {
        'id': 'cb1',
        'message': {'message_id': 77, 'message_thread_id': TOPIC_REQUESTS,
                    'text': card_text},
    }}
    MailRequestHandler(bot, db, make_config()).handle(
        update, ADMIN, ADMIN, data=f'mailreq:ok:{req_id}')
    for t in threading.enumerate():
        if t.name == f'mailreq-{req_id}':
            t.join(5)
    return bot.edit_message_text.call_args.kwargs['text']


@pytest.fixture
def mailer():
    m = Mock()
    m.is_configured.return_value = True
    m.send_key.return_value = True
    return m


def own_url(db):
    return SubscriptionService(make_config()).build_subscription_url(db.get_user(CID))


class TestMailRequest:

    def test_a_payer_gets_their_own_key_again(self, db, mailer):
        until = iso_in(20)
        seed(db, 'paid', key=True, contact_email=ADDR, subscription_expiry=until,
             quota_gb=100.0, limit_ip=5, lang='ru', platform='ios')
        panel = Panel()
        panel.has(PANEL_ID, used=7 * GB, total=100 * GB, limit=5)
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot)
        done = issue(db, bot, req_id, card)

        assert done.endswith('✅ <b>Переслан:</b> свой ключ юзера (paid) '
                             'отправлен письмом заново, тариф не менялся.')
        row = db.get_user(CID)
        assert (row.status, row.quota_gb, row.subscription_expiry, row.limit_ip) == \
            ('paid', 100.0, until, 5)
        assert panel.writes(PANEL_ID) == []            # the panel is not touched
        assert panel.rows[PANEL_ID]['used'] == 7 * GB
        mailer.send_key.assert_called_once_with(ADDR, own_url(db), lang='ru',
                                                platform='ios')

    def test_a_lost_payer_key_comes_back_with_the_paid_tier(self, db, mailer):
        until = iso_in(20)
        seed(db, 'paid', key=True, contact_email=ADDR, subscription_expiry=until,
             quota_gb=100.0, limit_ip=5)
        panel = Panel()
        panel.has(PANEL_ID, used=3 * GB, total=100 * GB, expiry=now_ms() - 1,
                  enable=False, attached=False)
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot)
        issue(db, bot, req_id, card)

        assert panel.writes(PANEL_ID) == ['add', 'update']
        assert panel.rows[PANEL_ID]['total'] == 100 * GB
        assert panel.rows[PANEL_ID]['used'] == 3 * GB
        assert panel.works(PANEL_ID)
        assert db.get_user(CID).status == 'paid'
        mailer.send_key.assert_called_once()

    def test_a_lapsed_payer_gets_nothing(self, db, mailer):
        seed(db, 'paid', key=True, contact_email=ADDR,
             subscription_expiry=iso_in(-3), quota_gb=100.0)
        panel = Panel()
        panel.has(PANEL_ID, total=100 * GB, expiry=now_ms() - 1, enable=False)
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot)
        done = issue(db, bot, req_id, card)

        assert done.endswith('⚠️ <b>Не переслан:</b> платная подписка закончилась, '
                             'ключ выключен. Продлить — /expire.')
        assert db.get_user(CID).status == 'paid'
        assert panel.writes(PANEL_ID) == []
        mailer.send_key.assert_not_called()

    def test_a_payer_without_a_key_is_not_made_demo(self, db, mailer):
        until = iso_in(20)
        seed(db, 'paid', contact_email=ADDR, subscription_expiry=until, quota_gb=100.0)
        panel = Panel()
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot)
        done = issue(db, bot, req_id, card)

        assert done.endswith('⚠️ <b>Не выдана:</b> адрес платного юзера (paid) без '
                             'ключа, демо платному не выдаю. Ключ — /addmail.')
        row = db.get_user(CID)
        assert (row.status, row.uuid, row.quota_gb, row.subscription_expiry) == \
            ('paid', None, 100.0, until)
        assert panel.calls == []
        mailer.send_key.assert_not_called()

    def test_a_known_address_without_a_key_gets_demo_on_that_account(self, db, mailer):
        # stored in another case, with a space: the card names this user,
        # and the demo key goes to them, not to a second ext_ user
        seed(db, 'new', contact_email=' Ivan@Mail.RU', lang='en')
        bot = make_bot(Panel(), mailer)

        req_id, card = request_card(db, bot)
        assert 'Уже есть юзер со статусом <b>new</b>, ключа нет' in card
        done = issue(db, bot, req_id, card)

        assert done.endswith('✅ <b>Выдана:</b> демо-ключ (5 ГБ/мес) отправлен письмом.')
        row = db.get_user(CID)
        assert (row.status, row.quota_gb, row.subscription_expiry) == ('demo', 5.0, None)
        assert row.uuid
        with db._connect() as conn:
            assert conn.execute(
                "SELECT COUNT(*) FROM users WHERE chat_id LIKE 'ext_%'").fetchone()[0] == 0

    @pytest.mark.parametrize('configured,sent,line', [
        (True, False, '⚠️ <b>Ключ есть, но письмо не ушло</b> — проверь SMTP, можно повторить /addmail.'),
        (False, True, '⚠️ <b>Ключ есть, но SMTP не настроен</b> — письмо не отправлено.'),
    ])
    def test_a_letter_that_did_not_go_says_so(self, db, mailer, configured, sent, line):
        seed(db, 'paid', key=True, contact_email=ADDR, subscription_expiry=iso_in(20))
        panel = Panel()
        panel.has(PANEL_ID, total=100 * GB)
        mailer.is_configured.return_value = configured
        mailer.send_key.return_value = sent
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot)
        assert issue(db, bot, req_id, card).endswith(line)
        assert db.get_user(CID).status == 'paid'

    def test_a_stranger_still_gets_a_demo_key(self, db, mailer):
        panel = Panel()
        bot = make_bot(panel, mailer)

        req_id, card = request_card(db, bot, sender='stranger@x.ru')
        assert card.endswith('«Выдать» = демо 5 ГБ/мес письмом.')
        done = issue(db, bot, req_id, card)

        assert done.endswith('✅ <b>Выдана:</b> демо-ключ (5 ГБ/мес) отправлен письмом.')
        with db._connect() as conn:
            (chat_id,) = conn.execute(
                "SELECT chat_id FROM users WHERE contact_email = 'stranger@x.ru'"
            ).fetchone()
        row = db.get_user(chat_id)
        assert (row.status, row.quota_gb) == ('demo', 5.0)
        mailer.send_key.assert_called_once()

    @pytest.mark.parametrize('status,key,contact,days,line', [
        # the key holder's address in another case, with a space
        ('paid', True, ' Ivan@Mail.RU', 20, '«Выдать» перешлёт его ключ заново, тариф не изменится.'),
        ('demo', True, ADDR, None, '«Выдать» перешлёт его ключ заново, тариф не изменится.'),
        ('paid', True, ADDR, -3, 'платная подписка закончилась, ключ выключен — '
                                 '«Выдать» ничего не перешлёт. Продлить — /expire.'),
        ('paid', False, ADDR, 20, 'ключа нет — демо платному «Выдать» не даст.'),
        ('new', False, ADDR, None, 'ключа нет — «Выдать» = демо 5 ГБ/мес письмом.'),
        ('banned', False, ADDR, None, 'ключа нет — «Выдать» = демо 5 ГБ/мес письмом.'),
    ])
    def test_the_card_says_what_the_button_does(self, db, mailer, status, key,
                                                contact, days, line):
        seed(db, status, key=key, contact_email=contact,
             subscription_expiry=iso_in(days) if days is not None else None)
        _, card = request_card(db, make_bot(Panel(), mailer))
        assert f'⚠️ Уже есть юзер со статусом <b>{status}</b>' in card
        assert line in card


# ------------------------------------------------------------- the dashboard

@pytest.fixture
def server(db):
    config = Mock()
    config.BOT_TOKEN = 'test_token'
    config.PAID_TRAFFIC_GB = 100
    srv = WebAppServer(config, db, xui_service=Mock())
    srv.notification_service = Mock()
    return srv


async def act(server, chat_id, action):
    async def _json():
        return {'action': action}
    request = Mock()
    request.match_info = {'chat_id': chat_id}
    request.json = _json
    with patch.object(server, '_validate_admin_with_rate_limit',
                      return_value=({'id': int(ADMIN)}, None)):
        return await server.handle_user_action(request)


class TestDashboard:

    @pytest.mark.asyncio
    @pytest.mark.parametrize('lang', ['ru', 'en'])
    async def test_the_grant_promises_no_turbo(self, server, db, lang):
        seed(db, 'demo', key=True, lang=lang)
        resp = await act(server, CID, 'grant_paid')
        assert resp.status == 200
        (chat_id, text, _subject), _ = \
            server.notification_service._deliver_user_notice.call_args
        assert chat_id == CID
        assert 'Turbo' not in text
        assert ('резервный сервер в Германии' if lang == 'ru'
                else 'DE backup server') in text

    @pytest.mark.asyncio
    async def test_the_reject_takes_the_key(self, server, db):
        seed(db, 'pending_demo', key=True)
        resp = await act(server, CID, 'reject')
        assert resp.status == 200
        row = db.get_user(CID)
        assert (row.status, row.reject_count, row.uuid, row.email) == \
            ('rejected', 1, None, None)

    @pytest.mark.asyncio
    async def test_the_reject_reason_is_the_buttons(self, server, db):
        seed(db, 'pending_demo', username=None, lang='en')
        resp = await act(server, CID, 'reject')
        assert resp.status == 200
        server.notification_service.notify_rejected.assert_called_once_with(
            CID, 'No Telegram username', 'en')


# ------------------------------------------------- closing a support ticket

TOPIC = 701
HELPER = '4242'            # answers tickets: an administrator of the group
MEMBER = '4343'            # in the group, not an administrator
OTHER_GROUP = '-1009999'   # someone else's group, where HELPER2 is admin
HELPER2 = '4444'


def forum_config():
    cfg = make_config(FORUM_ENABLED=True, TOPIC_SUPPORT=17)
    cfg.is_admin = lambda uid: str(uid) == ADMIN
    return cfg


def forum_bot():
    """Telegram as the forum group sees it: who administers which chat."""
    bot = make_bot()
    admins = {(GROUP, HELPER), (OTHER_GROUP, HELPER2)}
    bot.get_chat_member.side_effect = lambda chat_id, user_id: {
        'status': 'administrator' if (str(chat_id), str(user_id)) in admins
        else 'member'}
    return bot


def open_ticket(db):
    return seed(db, 'demo', key=True, support_topic_id=TOPIC)


def press_close(bot, db, who, chat=GROUP):
    CloseTicketHandler(bot, db, forum_config()).handle(
        {'callback_query': {'id': 'cb', 'from': {'id': int(who)},
                            'message': {'chat': {'id': int(chat)},
                                        'message_thread_id': TOPIC}}},
        chat, who, data=f'close_ticket:{TOPIC}')


def close_command(bot, db, **sender):
    message = {'message_id': 55, 'chat': {'id': int(GROUP), 'type': 'supergroup'},
               'message_thread_id': TOPIC, 'is_topic_message': True,
               'text': '/close', **sender}
    ForumHandler(bot, db, forum_config()).handle({'message': message})


CLOSED = '✅ Вопрос закрыт. Если появится новый — просто напиши сюда.'


class TestTicketClose:

    def test_a_chat_admin_closes_with_the_button(self, db):
        open_ticket(db)
        bot = forum_bot()
        press_close(bot, db, HELPER)
        assert db.get_user(CID).support_topic_id is None
        assert said_to(bot, CID) == [CLOSED]
        assert said_to(bot, HELPER) == []

    def test_a_member_of_the_group_cannot(self, db):
        open_ticket(db)
        bot = forum_bot()
        press_close(bot, db, MEMBER)
        assert db.get_user(CID).support_topic_id == TOPIC
        assert said_to(bot, MEMBER) == ['❌ No permission.']
        assert said_to(bot, CID) == []

    def test_an_admin_of_another_chat_cannot(self, db):
        # a copy of the post in a group of their own: our group is asked
        open_ticket(db)
        bot = forum_bot()
        press_close(bot, db, HELPER2, chat=OTHER_GROUP)
        assert db.get_user(CID).support_topic_id == TOPIC
        assert said_to(bot, HELPER2) == ['❌ No permission.']

    def test_the_super_admin_closes_as_before(self, db):
        open_ticket(db)
        bot = forum_bot()
        press_close(bot, db, ADMIN)
        assert db.get_user(CID).support_topic_id is None

    @pytest.mark.parametrize('sender', [
        {'from': {'id': int(HELPER)}},
        # «Remain Anonymous»: GroupAnonymousBot on behalf of the group itself
        {'from': {'id': 1087968824}, 'sender_chat': {'id': int(GROUP)}},
    ], ids=['chat-admin', 'anonymous-admin'])
    def test_close_command_from_an_admin(self, db, sender):
        open_ticket(db)
        bot = forum_bot()
        close_command(bot, db, **sender)
        assert db.get_user(CID).support_topic_id is None
        assert said_to(bot, CID) == [CLOSED]

    def test_close_command_from_a_member_closes_nothing(self, db):
        open_ticket(db)
        bot = forum_bot()
        close_command(bot, db, **{'from': {'id': int(MEMBER)}})
        assert db.get_user(CID).support_topic_id == TOPIC
        assert said_to(bot, CID) == []
        assert said_to(bot, GROUP) == ['❌ Закрыть тикет могут только админы чата.']

    def test_the_ban_stays_with_the_super_admin(self, db):
        open_ticket(db)
        bot = forum_bot()
        BanFromTicketHandler(bot, db, forum_config()).handle(
            {}, GROUP, HELPER, data=f'ban_from_ticket:{CID}:{TOPIC}')
        row = db.get_user(CID)
        assert (row.status, row.support_topic_id, row.uuid) == ('demo', TOPIC, UUID)
        assert said_to(bot, HELPER) == ['❌ No permission.']
