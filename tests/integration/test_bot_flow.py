"""The bot's flow after the review of 2026-11-25 (AGENTS.md §72): the device at
/start is the demo request and the key follows the approval, one key card with
«📱 Другое устройство», the menu with the plan in its text, the old «🆘 Не
работает» picker, stale buttons, five commands, and support without a button:
any message to the bot (the owner, 2026-12-01). Real sqlite with the repo's
schema; Telegram, the panel, the account check and the key issuance faked.
"""
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from bot.config import UserState
from bot.core.database import Database
from bot.core.state_machine import StateMachine
from bot.handlers.callbacks import user as user_mod
from bot.models.user import User
from bot.services import user_status
from bot.services.account_verification import VerificationResult
from bot.services.notifications import NotificationService

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

UUID = '11111111-2222-3333-4444-555555555555'
BASE = 'https://sub.example'
GB = 1024 ** 3


class Config(SimpleNamespace):
    def is_admin(self, user_id):
        return str(user_id) == '900'


def config(**kw):
    values = dict(SUB_PUBLIC_URL=BASE, SUB_TOKEN_SECRET='pinned-secret', BOT_TOKEN='bot',
                  FORUM_ENABLED=False, FORUM_GROUP_ID=0, TOPIC_REQUESTS=0,
                  TOPIC_SUPPORT=0, SUPER_ADMIN_ID='900', MAX_REJECT_RETRIES=3,
                  DEMO_TRAFFIC_GB=10, DEMO_OTHER_TRAFFIC_GB=5)
    values.update(kw)
    return Config(**values)


class Panel:
    def __init__(self, traffic=None, delay=0.0):
        self.traffic, self.delay, self.calls = traffic, delay, 0

    def get_client_traffic_sync(self, email):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        return self.traffic


class Bot:
    def __init__(self, panel=None):
        self.sent = []
        self.services = {'xui': panel} if panel is not None else {}

    def send_message(self, **kw):
        self.sent.append(kw)
        return {'message_id': len(self.sent)}

    def answer_callback_query(self, *args, **kw):
        return True

    send_message_to_topic = send_message


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


@pytest.fixture
def issued(monkeypatch):
    """issue_key recorded instead of run: the key issuance has its own tests
    (GetKeyHandler); here only who gets it."""
    calls = []
    monkeypatch.setattr(user_mod, 'issue_key',
                        lambda bot, db, cfg, chat_id: calls.append(str(chat_id)))
    return calls


@pytest.fixture(autouse=True)
def fresh_limits(monkeypatch):
    user_mod.DemoRequestHandler._demo_request_times.clear()
    monkeypatch.setattr(user_status, '_skip_until', 0.0)


def seed(db, chat_id='555', **fields):
    values = dict(username='u', lang='ru')
    values.update(fields)
    db._users.save(User(chat_id=chat_id, **values))
    return db.get_user(chat_id)


def key_holder(db, **fields):
    values = dict(status='demo', uuid=UUID, email='user_555@nekovo.ru', quota_gb=10.0,
                  platform='android')
    values.update(fields)
    return seed(db, **values)


def callbacks(msg):
    return [b.get('callback_data') for row in msg['reply_markup']['inline_keyboard']
            for b in row]


def verified(monkeypatch, realistic):
    class Verifier:
        def __init__(self, bot):
            pass

        def verify_account(self, chat_id, from_user=None):
            return VerificationResult(is_realistic=realistic,
                                      signals=['username'] if realistic else [],
                                      confidence='high' if realistic else 'low')
    monkeypatch.setattr(user_mod, 'AccountVerificationService', Verifier)


def press(cls, bot, db, data, chat_id='555', user_id='555'):
    cls(bot, db, config()).handle(
        {'callback_query': {'from': {'id': int(user_id), 'username': 'u'}}},
        chat_id, user_id, data=data)


class TestWelcome:

    def test_the_device_row_is_the_demo_request(self, db):
        bot = Bot()
        NotificationService(bot, db, config()).notify_welcome('555', 'ru')
        msg = bot.sent[-1]
        # no «💬 Поддержка» (the owner, 2026-12-01): the text says to write
        assert callbacks(msg) == ['request_demo:android', 'request_demo:ios',
                                  'request_demo:windows', 'email_login']
        assert '💬 Вопрос или другой способ оплаты — просто напиши сюда' in msg['text']
        assert '/support' not in msg['text']
        assert msg['text'].endswith('На чём будешь пользоваться VPN?')

    def test_the_reminders_use_the_same_rows(self, db):
        bot = Bot()
        ns = NotificationService(bot, db, config())
        ns.notify_welcome('555', 'ru')
        ns._send_reminder_new('555', 'ru')
        assert bot.sent[0]['reply_markup'] == bot.sent[1]['reply_markup']
        ns._send_reminder_platform('555', 'ru')
        assert callbacks(bot.sent[2]) == ['platform:android', 'platform:ios',
                                          'platform:windows']
        assert all('поддержк' not in m['text'] for m in bot.sent)


class TestDemoRequest:

    def test_auto_approved_with_a_device_gets_the_key(self, db, issued, monkeypatch):
        seed(db, status='new')
        verified(monkeypatch, True)
        bot = Bot()
        press(user_mod.DemoRequestHandler, bot, db, 'request_demo:ios')
        u = db.get_user('555')
        assert (u.status, u.platform) == ('demo', 'ios')
        assert issued == ['555']
        assert not any('одобрена' in m.get('text', '') for m in bot.sent)

    def test_manual_approval_sends_the_key_without_asking(self, db, issued, monkeypatch):
        from bot.handlers.admin.users import AdminUsersMixin
        seed(db, status='new')
        verified(monkeypatch, False)
        bot = Bot()
        press(user_mod.DemoRequestHandler, bot, db, 'request_demo:android')
        u = db.get_user('555')
        assert (u.status, u.platform) == ('pending_demo', 'android')
        assert issued == []
        AdminUsersMixin(bot, db, config()).approve_user('900', ['555'])
        assert db.get_user('555').status == 'demo'
        assert issued == ['555']
        assert not any('platform:android' in str(m.get('reply_markup')) for m in bot.sent)

    def test_without_a_device_the_approval_asks_for_it(self, db, issued, monkeypatch):
        seed(db, status='new')
        verified(monkeypatch, True)
        bot = Bot()
        press(user_mod.DemoRequestHandler, bot, db, 'request_demo')
        assert db.get_user('555').status == 'platform_select'
        assert issued == []
        asked = bot.sent[-1]
        assert 'Ваша заявка одобрена' in asked['text']
        assert callbacks(asked)[:3] == ['platform:android', 'platform:ios', 'platform:windows']

    def test_an_unknown_device_is_not_stored(self, db, issued, monkeypatch):
        seed(db, status='new')
        verified(monkeypatch, True)
        press(user_mod.DemoRequestHandler, Bot(), db, 'request_demo:toaster')
        assert db.get_user('555').platform is None and issued == []

    @pytest.mark.parametrize('status,reject_count,expected', [
        ('pending_demo', 0, '⏳ Заявка уже отправлена — ждём одобрения.'),
        ('banned', 0, '🚫 Аккаунт заблокирован'),
        ('rejected', 3, 'Осталось попыток: 0'),
    ])
    def test_who_cannot_request_hears_where_they_stand(self, db, issued, status,
                                                       reject_count, expected):
        seed(db, status=status, reject_count=reject_count)
        bot = Bot()
        press(user_mod.DemoRequestHandler, bot, db, 'request_demo:android')
        assert expected in bot.sent[-1]['text']
        assert db.get_user('555').platform is None and issued == []

    def test_a_key_holder_on_an_old_demo_button_gets_the_menu(self, db, issued):
        key_holder(db)
        bot = Bot(Panel())
        press(user_mod.DemoRequestHandler, bot, db, 'request_demo')
        assert 'NekoVPN' in bot.sent[-1]['text']
        assert 'my_key' in callbacks(bot.sent[-1]) and issued == []


class TestDevicePick:

    def test_after_the_approval_the_tap_issues_the_key(self, db, issued):
        seed(db, status='platform_select')
        press(user_mod.PlatformSelectHandler, Bot(), db, 'platform:windows')
        u = db.get_user('555')
        assert (u.status, u.platform) == ('demo', 'windows') and issued == ['555']

    def test_an_old_platform_button_of_a_key_holder(self, db, issued):
        key_holder(db)
        press(user_mod.PlatformSelectHandler, Bot(), db, 'platform:ios')
        u = db.get_user('555')
        assert (u.status, u.platform) == ('demo', 'ios') and issued == ['555']

    def test_another_device_asks_which(self, db):
        key_holder(db)
        bot = Bot()
        press(user_mod.SetPlatformHandler, bot, db, 'setplat')
        assert callbacks(bot.sent[-1]) == ['setplat:android', 'setplat:ios', 'setplat:windows']
        assert db.get_user('555').platform == 'android'

    def test_another_device_sends_its_card(self, db):
        key_holder(db)
        bot = Bot()
        press(user_mod.SetPlatformHandler, bot, db, 'setplat:ios')
        assert db.get_user('555').platform == 'ios'
        card = bot.sent[-1]
        assert 'Clash Mi' in card['text']
        assert callbacks(card)[-2:] == ['email_key', 'setplat']
        assert 'report_failure' not in callbacks(card)  # no «🆘 Не работает» in Telegram since 2026-12-01


class TestMenu:

    def _menu(self, db, panel):
        bot = Bot(panel)
        user = db.get_user('555')
        NotificationService(bot, db, config()).notify_main_menu('555', user.lang, user=user)
        return bot.sent[-1]

    def test_a_demo_with_the_panels_numbers(self, db):
        key_holder(db)
        msg = self._menu(db, Panel({'upload': GB // 10, 'download': 2 * GB, 'total': 10 * GB}))
        assert '🎁 Демо: 2,1 ГБ из 10 ГБ в этом месяце, обновится 01.' in msg['text']
        assert 'В NekoVPN и FlClash учитывается ТОЛЬКО трафик вне РФ' in msg['text']
        # no «🆘 Не работает» and no «💬 Поддержка» since 2026-12-01
        assert callbacks(msg) == ['my_key', 'buy_menu']
        assert msg['text'].endswith('\n\n💬 Вопрос — просто напиши сюда.')
        assert msg['reply_markup']['inline_keyboard'][0][1]['text'] == '💳 Купить'

    def test_a_payer_renews(self, db):
        until = (datetime.utcnow() + timedelta(days=20)).replace(microsecond=0)
        key_holder(db, status='paid', subscription_expiry=until.isoformat(), quota_gb=100.0)
        msg = self._menu(db, Panel({'upload': 0, 'download': 12 * GB, 'total': 100 * GB}))
        assert f"💎 Подписка до {until.strftime('%d.%m.%Y')} · использовано 12 ГБ из 100 ГБ" in msg['text']
        assert msg['reply_markup']['inline_keyboard'][0][1]['text'] == '💳 Продлить'

    def test_an_unlimited_key_shows_no_limit(self, db):
        # the panel's total 0 is a key without a limit, not the demo default
        until = (datetime.utcnow() + timedelta(days=20)).replace(microsecond=0)
        key_holder(db, status='paid', subscription_expiry=until.isoformat(), quota_gb=100.0)
        msg = self._menu(db, Panel({'upload': 0, 'download': 12 * GB, 'total': 0}))
        assert 'использовано 12 ГБ, без ограничения' in msg['text']
        assert 'из 100 ГБ' not in msg['text']

    def test_the_traffic_screen_of_an_unlimited_key(self, db):
        user = key_holder(db, status='paid')
        text = user_status.stats_text(user, {'upload': GB, 'download': 2 * GB, 'total': 0},
                                      config(), 'ru')
        assert 'Использовано: 3 ГБ, без ограничения' in text and '%' not in text
        # no total in the answer at all: the other-apps demo allowance, as before
        text = user_status.stats_text(user, {'upload': GB, 'download': 4 * GB},
                                      config(), 'ru')
        assert 'Использовано: 5 ГБ из 5 ГБ (100%)' in text

    def test_a_lapsed_payer(self, db):
        past = (datetime.utcnow() - timedelta(days=3)).replace(microsecond=0)
        key_holder(db, status='paid', subscription_expiry=past.isoformat())
        msg = self._menu(db, Panel({'upload': 0, 'download': GB, 'total': 100 * GB}))
        assert f"⌛ Подписка закончилась {past.strftime('%d.%m.%Y')}." in msg['text']

    def test_no_panel_answer_shows_the_plan(self, db):
        key_holder(db)
        msg = self._menu(db, Panel(None))
        assert '🎁 Демо: 10 ГБ в месяц' in msg['text']

    def test_a_hung_panel_costs_the_cap_then_is_skipped(self, db, monkeypatch):
        monkeypatch.setattr(user_status, 'PANEL_WAIT_S', 0.2)
        key_holder(db)
        panel = Panel({'upload': 0, 'download': GB, 'total': 10 * GB}, delay=1.0)
        started = time.monotonic()
        msg = self._menu(db, panel)
        assert time.monotonic() - started < 0.9
        assert '🎁 Демо: 10 ГБ в месяц' in msg['text']
        self._menu(db, panel)
        assert panel.calls == 1          # skipped while the window lasts


class TestStaleButtons:

    def _tap(self, db, data, chat_id=555, user_id=555, bot=None):
        from bot.handlers.callbacks.handler import CallbackHandler
        bot = bot or Bot(Panel())
        CallbackHandler(bot, db, config()).handle({'callback_query': {
            'id': 'q', 'data': data, 'from': {'id': user_id},
            'message': {'chat': {'id': chat_id}}}})
        return bot

    def test_a_key_holder_gets_the_menu(self, db):
        key_holder(db)
        bot = self._tap(db, 'try_alt:hy2')
        assert bot.sent[0]['text'] == '⌛ Эта кнопка устарела. Вот что работает сейчас:'
        assert 'my_key' in callbacks(bot.sent[1])

    def test_a_waiting_user_hears_the_request_waits(self, db):
        seed(db, status='pending_demo')
        bot = self._tap(db, 'full')
        assert 'Заявка отправлена администратору' in bot.sent[-1]['text']

    def test_an_approved_user_gets_the_device_row(self, db):
        seed(db, status='platform_select')
        bot = self._tap(db, 'full')
        assert callbacks(bot.sent[-1])[:3] == ['platform:android', 'platform:ios',
                                               'platform:windows']

    def test_nothing_for_a_banned_user(self, db):
        seed(db, status='banned')
        assert self._tap(db, 'try_alt:hy2').sent == []

    def test_a_new_user_gets_the_welcome(self, db):
        bot = self._tap(db, 'full')
        assert callbacks(bot.sent[-1])[0] == 'request_demo:android'

    def test_nothing_in_a_group(self, db):
        key_holder(db)
        assert self._tap(db, 'try_alt:ws', chat_id=-1001).sent == []

    def test_a_failing_handler_is_not_a_stale_button(self, db, monkeypatch):
        key_holder(db)

        def boom(*args, **kw):
            raise RuntimeError('panel down')
        monkeypatch.setattr(user_mod.StatsRequestHandler, 'handle', boom)
        bot = self._tap(db, 'stats')
        assert not any('устарела' in m.get('text', '') for m in bot.sent)


class TestNotWorking:

    def test_the_picker(self, db):
        bot = Bot()
        user_mod.MyKeyAnswerHandler(bot, db, config())._show_category_picker('555', 'ru')
        assert callbacks(bot.sent[-1]) == ['report_target:nothing_loads', 'report_site',
                                           'report_target:ru_services']
        assert 'Или просто опиши сообщением.' in bot.sent[-1]['text']

    def test_nothing_loads_reports_and_answers_with_the_sos_text(self, db, monkeypatch):
        # The failure report stays (the heatmap's 'nothing_loads'); the user
        # gets the /sos text without a second report (send_answer).
        from bot.services import sos
        key_holder(db)
        answered = []
        monkeypatch.setattr(sos.SosService, 'send_answer',
                            lambda self, chat_id, user, **kw: answered.append(chat_id))
        monkeypatch.setattr(sos.SosService, 'handle_sos',
                            lambda *a, **kw: pytest.fail('a second report'))
        user_mod.MyKeyAnswerHandler._last_report_times.clear()
        press(user_mod.MyKeyAnswerHandler, Bot(), db, 'report_target:nothing_loads')
        assert answered == ['555']
        with db._connect() as conn:
            rows = conn.execute("SELECT target_domain FROM user_failure_reports").fetchall()
        assert [r[0] for r in rows] == ['nothing_loads']
        # a repeat inside the window: the links again, nothing logged
        press(user_mod.MyKeyAnswerHandler, Bot(), db, 'report_target:nothing_loads')
        assert answered == ['555', '555']
        with db._connect() as conn:
            assert conn.execute("SELECT COUNT(*) FROM user_failure_reports").fetchone()[0] == 1

    def test_russian_services_report_and_explain(self, db):
        key_holder(db)
        user_mod.MyKeyAnswerHandler._last_report_times.clear()
        bot = Bot()
        press(user_mod.MyKeyAnswerHandler, bot, db, 'report_target:ru_services')
        with db._connect() as conn:
            rows = conn.execute("SELECT chat_id, target_domain FROM user_failure_reports").fetchall()
        assert [tuple(r) for r in rows] == [('555', 'ru_services')]
        answer = [m for m in bot.sent if m.get('chat_id') == '555'][-1]
        assert 'напрямую' in answer['text'] and 'Hiddify' not in answer['text']
        assert 'reply_markup' not in answer
        assert answer['text'].endswith('Не помогло — напиши сюда, что не так.')


class ForumBot(Bot):
    """The forum group's side of Telegram: topics, forwards, the close."""

    def __init__(self):
        super().__init__()
        self.topics, self.forwarded = [], []

    def create_forum_topic(self, chat_id, name):
        self.topics.append(name)
        return 700 + len(self.topics)

    def forward_message(self, **kw):
        self.forwarded.append(kw)
        return {'message_id': 9000 + len(self.forwarded)}

    def close_forum_topic(self, *args, **kw):
        return True

    def edit_forum_topic(self, **kw):
        return True

    def copy_message(self, **kw):
        return True


def forum():
    return config(FORUM_ENABLED=True, FORUM_GROUP_ID='-100500', TOPIC_SUPPORT=17)


def write(bot, db, text, chat_id='555', cfg=None, **fields):
    """A private message to the bot; text None for a message without text."""
    from bot.handlers.messages import MessageHandler
    message = {'message_id': 41, 'chat': {'id': int(chat_id), 'type': 'private'},
               'from': {'id': int(chat_id), 'username': 'u'}}
    if text is not None:
        message['text'] = text
    message.update(fields)
    MessageHandler(bot, db, cfg or forum()).handle({'message': message})


def ticket_post(bot, topic=701):
    [post] = [m for m in bot.sent if m.get('message_thread_id') == topic]
    return post['text']


class TestSupportByMessage:
    """No «💬 Поддержка» button (the owner, 2026-12-01): any message to the
    bot opens a ticket, or joins the open one, and the status stays."""

    def test_a_message_opens_a_ticket_and_the_status_stays(self, db):
        key_holder(db, status='paid', subscription_expiry='2027-01-01T00:00:00')
        bot = ForumBot()
        write(bot, db, 'не грузит ютуб')
        assert len(bot.topics) == 1 and 'не грузит ютуб' in bot.topics[0]
        assert 'не грузит ютуб' in ticket_post(bot)
        assert bot.sent[-1] == {'chat_id': '555',
                                'text': '✉️ Передали в поддержку — ответим здесь, в этом чате.'}
        user = db.get_user('555')
        assert user.status == 'paid' and user.support_topic_id == 701

    def test_the_next_message_joins_the_same_ticket(self, db):
        key_holder(db)
        bot = ForumBot()
        write(bot, db, 'первое')
        write(bot, db, 'второе')
        assert len(bot.topics) == 1
        assert [f['message_thread_id'] for f in bot.forwarded] == [701]

    def test_someone_who_never_pressed_start(self, db):
        bot = ForumBot()
        write(bot, db, 'а как подключиться?', chat_id='777')
        user = db.get_user('777')
        assert user.status == 'new' and user.support_topic_id == 701

    def test_a_photo_first_is_forwarded_too(self, db):
        # The first post carries only the words: the screenshot itself
        # reaches the topic as a forward.
        key_holder(db)
        bot = ForumBot()
        write(bot, db, None, photo=[{'file_id': 'p1'}], caption='вот ошибка')
        assert 'вот ошибка' in ticket_post(bot)
        assert [f['message_thread_id'] for f in bot.forwarded] == [701]

    def test_the_words_are_escaped_in_the_post(self, db):
        # A «<» made Telegram refuse the HTML post: the message was lost.
        key_holder(db)
        bot = ForumBot()
        write(bot, db, 'скорость <1 Мбит & ютуб')
        assert 'скорость &lt;1 Мбит &amp; ютуб' in ticket_post(bot)

    def test_without_the_forum_the_admin_gets_it(self, db):
        key_holder(db)
        bot = Bot()
        write(bot, db, 'не грузит', cfg=config())
        assert bot.sent[0]['chat_id'] == '900' and 'не грузит' in bot.sent[0]['text']
        assert bot.sent[-1]['text'].startswith('✉️ Передали в поддержку')
        assert db.get_user('555').support_topic_id == -1

    def test_a_banned_user_gets_the_ban_notice(self, db):
        key_holder(db, status='banned')
        bot = ForumBot()
        write(bot, db, 'разбаньте')
        assert bot.topics == [] and bot.sent[-1]['text'].startswith('🚫')

    def test_an_admins_chat_and_a_group_open_nothing(self, db):
        from bot.handlers.messages import MessageHandler
        bot = ForumBot()
        write(bot, db, 'проверка', chat_id='900')
        assert bot.topics == [] and 'не понимаю' in bot.sent[-1]['text']
        assert db.get_user('900') is None
        group = {'message': {'message_id': 5, 'text': 'всем привет',
                             'chat': {'id': -100500, 'type': 'supergroup'},
                             'from': {'id': 555}}}
        MessageHandler(bot, db, forum()).handle(group)
        assert bot.topics == [] and db.get_user('555') is None
        seed(db, chat_id='-100500')   # even a row under the group's id
        MessageHandler(bot, db, forum()).handle(group)
        assert bot.topics == []

    def test_a_service_message_opens_nothing(self, db):
        key_holder(db)
        bot = ForumBot()
        write(bot, db, None, write_access_allowed={})
        write(bot, db, None, chat_id='778', write_access_allowed={})
        assert bot.topics == [] and bot.sent == []
        assert db.get_user('778') is None      # no row for a stranger either

    def test_the_old_button_only_says_write_here(self, db):
        key_holder(db, status='paid')
        bot = Bot()
        press(user_mod.SupportRequestHandler, bot, db, 'support')
        assert bot.sent[-1]['text'] == '💬 Просто напиши сюда свой вопрос — ответим в этом чате.'
        assert db.get_user('555').status == 'paid'

    def test_the_ban_under_a_ticket_holds_for_anyone(self, db):
        # Someone who never pressed /start can write now (status new): the
        # admin's «🚫 Бан» under the ticket must hold for them too.
        from bot.handlers.callbacks.admin import BanFromTicketHandler
        bot = ForumBot()
        write(bot, db, 'спам', chat_id='777')
        BanFromTicketHandler(bot, db, forum()).handle(
            {}, '-100500', '900', data='ban_from_ticket:777:701')
        user = db.get_user('777')
        assert user.status == 'banned' and user.support_topic_id is None
        write(bot, db, 'спам ещё', chat_id='777')
        assert len(bot.topics) == 1 and bot.sent[-1]['text'].startswith('🚫')

    def test_closing_an_old_button_ticket_returns_the_status(self, db):
        # Opened with the old button (status support_topic): the close sets
        # the previous status, and the save after it keeps it.
        from bot.handlers.forum import ForumHandler
        key_holder(db, status='support_topic', previous_state='paid', support_topic_id=701)
        bot = ForumBot()
        write(bot, db, 'ещё вопрос')
        assert [f['message_thread_id'] for f in bot.forwarded] == [701]
        ForumHandler(bot, db, forum()).handle_close_ticket({}, 701)
        user = db.get_user('555')
        assert user.status == 'paid' and user.support_topic_id is None
        to_user = [m for m in bot.sent if m.get('chat_id') == '555']
        assert to_user[-1]['text'] == '✅ Вопрос закрыт. Если появится новый — просто напиши сюда.'


class TestCommands:

    def test_five_commands_in_the_menu(self):
        from bot.core.bot import Bot as RealBot
        from bot.handlers.commands import CommandHandler
        names = [c['command'] for c in RealBot.USER_COMMANDS]
        assert names == ['start', 'mykey', 'buy', 'sos', 'help']
        # /buy is the payment handler's; the rest are CommandHandler's
        assert all(f'/{n}' in CommandHandler.COMMANDS for n in names if n != 'buy')

    def test_raw_keys_are_no_longer_issued(self, db):
        from bot.handlers.commands import CommandHandler
        key_holder(db)
        bot = Bot()
        CommandHandler(bot, db, config()).handle_raw({}, '555')
        assert 'больше не выдаём' in bot.sent[0]['text']
        assert 'Твой VPN готов' in bot.sent[1]['text']
        assert 'vless://' not in bot.sent[1]['text'] and 'format=links' not in bot.sent[1]['text']

    def test_mykey_is_the_key_card(self, db):
        from bot.handlers.commands import CommandHandler
        key_holder(db, platform='windows')
        bot = Bot()
        CommandHandler(bot, db, config()).handle_mykey({}, '555')
        text, kb = user_mod.build_key_delivery_message(db.get_user('555'), config(), db=db)
        assert bot.sent[-1]['text'] == text and bot.sent[-1]['reply_markup'] == kb


class TestApprovalPath:

    def test_the_state_machine_path(self, db, issued):
        """PENDING_DEMO → PLATFORM_SELECT → DEMO in one approval when the
        device is known: the state machine keeps its edges."""
        seed(db, status='pending_demo', platform='ios')
        StateMachine(db).transition('555', UserState.PLATFORM_SELECT)
        user_mod.proceed_after_approval(Bot(), db, config(), '555')
        assert db.get_user('555').status == 'demo' and issued == ['555']
