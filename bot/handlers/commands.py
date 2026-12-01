"""Command handler for bot commands"""

import logging
from typing import Optional

from bot.config import UserState
from bot.handlers.base import BaseHandler
from bot.services.notifications import NotificationService

logger = logging.getLogger(__name__)


class CommandHandler(BaseHandler):
    """Handler for bot commands (/start, /help, /stats, /mykey)."""
    
    COMMANDS = {
        '/start': 'handle_start',
        '/help': 'handle_help',
        '/stats': 'handle_stats',
        '/mykey': 'handle_mykey',
        '/sub': 'handle_sub',
        '/raw': 'handle_raw',
        '/admin': 'handle_admin',
        '/setemail': 'handle_setemail',
        # SOS channels (IMPROVEMENT_PLAN E19/E27/E29) — bot/services/sos.py
        '/sos': 'handle_sos',
        '/kit': 'handle_kit',
        '/share': 'handle_share',
    }
    
    def can_handle(self, update: dict) -> bool:
        """Check if update contains a command.
        
        Args:
            update: Telegram update object
            
        Returns:
            True if message starts with /
        """
        message = update.get('message')
        if not message or 'text' not in message:
            return False

        text = message.get('text', '')
        if not text.startswith('/'):
            return False

        chat_type = (message.get('chat') or {}).get('type', 'private')
        if chat_type == 'private':
            return True
        # In groups this handler only owns /admin (dashboard opener).
        # The rest belongs to AdminHandler (registered before us) or
        # ForumHandler (/close inside support topics, registered after
        # us) — claiming every slash message here used to swallow
        # /close and bounce "Unknown command" into the General topic.
        command = text.split()[0].split('@')[0].lower()
        return command == '/admin'
    
    def handle(self, update: dict) -> None:
        """Route command to appropriate handler.

        Args:
            update: Telegram update object
        """
        message = update.get('message', {})
        text = message.get('text', '')
        chat_id = self._get_chat_id(update)

        if not chat_id:
            logger.warning("Cannot handle command: no chat_id")
            return

        # Extract command (remove @botname if present)
        command = text.split()[0].split('@')[0].lower()

        handler_name = self.COMMANDS.get(command)
        if handler_name:
            handler = getattr(self, handler_name)
            handler(update, chat_id)
        else:
            # Unknown command
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Unknown command. Use /help for available commands."
            )

    @staticmethod
    def _command_user_id(update: dict) -> str:
        """Get the sender's user_id, falling back to chat_id in 1:1 chats.

        Important in forum-group context: chat_id is the group, the actual
        admin user_id lives in message.from.id. Treating chat_id as user_id
        (the old code path) made `_is_admin(chat_id)` always false in
        groups, so admins lost their /help / /admin in the forum.
        """
        msg = update.get('message') or {}
        from_user = msg.get('from') or {}
        uid = from_user.get('id')
        return str(uid) if uid is not None else ''
    
    def handle_start(self, update: dict, chat_id: str) -> None:
        """Handle /start command.
        
        Args:
            update: Telegram update object
            chat_id: User's chat ID
        """
        user = self._get_or_create_user(update)
        if not user:
            logger.error("Failed to get or create user")
            return

        # t.me/<bot>?start=sos: the NekoVPN app's last resort when it could
        # not reach the service (client plan E16/E23, AGENTS.md section 41).
        words = ((update.get('message') or {}).get('text') or '').split()
        if len(words) > 1 and words[1].lower() == 'sos':
            self.handle_sos(update, chat_id)
            return
        # t.me/<bot>?start=buy: the app's quota card, when the traffic
        # runs out or the paid period ends (AGENTS.md section 46).
        if len(words) > 1 and words[1].lower() == 'buy':
            from bot.handlers.payments import PaymentHandler
            PaymentHandler(self.bot, self.db, self.config)._show_plan_menu(str(chat_id))
            return
        # t.me/<bot>?start=app: the app's «Нужна подписка» window
        # (docs/NEKO6_PLAN.md D3). A key holder gets the one-tap import
        # (/open/<token>, AGENTS.md section 38); anyone else the plain
        # /start below, the way a new user asks for a demo.
        if len(words) > 1 and words[1].lower() == 'app' and self._send_app_open(chat_id, user):
            return

        notifier = NotificationService(self.bot, self.db, self.config)
        
        if user.status == UserState.NEW.value:
            notifier.notify_welcome(chat_id, user.lang)
        elif user.status == UserState.PENDING_DEMO.value:
            notifier.notify_pending(chat_id, user.lang)
        elif user.status == UserState.REJECTED.value:
            notifier.notify_rejected_can_retry(chat_id, user)
        elif user.status in (UserState.DEMO.value, UserState.PAID.value, UserState.SUPPORT_TOPIC.value):
            # User already has access, show main menu
            notifier.notify_main_menu(chat_id, user.lang, user=user)
        elif user.status == UserState.PLATFORM_SELECT.value:
            # User was approved but hasn't selected a platform yet
            notifier.notify_approved(chat_id, user.lang)
        elif user.status == UserState.BANNED.value:
            notifier.notify_banned(chat_id, user.lang)
        else:
            # For other states, just show welcome
            notifier.notify_welcome(chat_id, user.lang)

        # If the sender is the super admin, also offer the dashboard right
        # after /start so they don't have to remember /admin. PM only —
        # in a forum group /start is too noisy a place to attach this.
        user_id = self._command_user_id(update) or chat_id
        if str(chat_id) == str(user_id) and self.config.is_admin(user_id):
            webapp_url = getattr(self.config, 'WEBAPP_URL', '')
            if webapp_url:
                self.bot.setup_webapp_menu_button(chat_id=chat_id)
                self.bot.send_message(
                    chat_id=chat_id,
                    text="👑 <b>Админ-режим</b>\nДашборд — кнопка ниже или команда /admin.",
                    parse_mode='HTML',
                    reply_markup={'inline_keyboard': [[{
                        'text': '📊 Open Dashboard',
                        'web_app': {'url': webapp_url},
                    }]]},
                )

        logger.info(f"Handled /start for user {chat_id}")

    _APP_OPEN_TEXTS = {
        'ru': ("📲 Ваша подписка готова для NekoVPN.\n\n"
               "Нажмите кнопку ниже, затем «Открыть в NekoVPN» на странице: "
               "приложение добавит подписку само."),
        'en': ("📲 Your subscription is ready for NekoVPN.\n\n"
               "Tap the button below, then «Open in NekoVPN» on the page: "
               "the app adds the subscription itself."),
    }

    def _send_app_open(self, chat_id: str, user) -> bool:
        """``/start app`` for a key holder (demo / paid / support_topic with
        a uuid): one message whose button is the key card's «📲 Открыть в
        NekoVPN», on every platform, since the link comes from the app
        itself. False, with nothing sent, for anyone else or while the bot
        knows no public address."""
        from bot.services import neko_client
        if (getattr(user, 'status', '') or '') not in neko_client.KEY_STATUSES:
            return False
        url = neko_client.open_page_url(self.config, user)    # None without a uuid
        if not url:
            return False
        lang = 'en' if getattr(user, 'lang', None) == 'en' else 'ru'
        self.bot.send_message(
            chat_id=chat_id,
            text=self._APP_OPEN_TEXTS[lang],
            reply_markup={'inline_keyboard': [[
                {'text': neko_client.open_button_label(lang), 'url': url},
            ]]},
        )
        logger.info(f"Handled /start app for user {chat_id}")
        return True

    def handle_help(self, update: dict, chat_id: str) -> None:
        """Handle /help command.

        Args:
            update: Telegram update object
            chat_id: User's chat ID
        """
        user = self._get_or_create_user(update)
        lang = user.lang if user else 'ru'

        user_id = self._command_user_id(update) or chat_id
        if self._is_admin(user_id, chat_id):
            # Single source of truth for the admin command list — keep
            # in sync via ADMIN_HELP_TEXT in admin/base.py.
            from bot.handlers.admin.base import ADMIN_HELP_TEXT
            help_text = ADMIN_HELP_TEXT
        elif lang == 'en':
            help_text = (
                "📖 <b>Commands</b>\n\n"
                "/start - the menu: your plan, key, purchase\n"
                "/mykey - your key and how to add it to the app\n"
                "/buy - buy or renew a subscription (all protocols, "
                "RU zone for trips abroad)\n"
                "/sos - not working? The emergency subscription and what works now\n"
                "/kit - offline kit: the profile as a file (save it in advance)\n"
                "/share - share your VPN with neighbours over Wi-Fi\n"
                "/stats - your traffic\n"
                "/setemail - the email for a backup key\n\n"
                "A question? Just write here: we answer in this chat."
            )
        else:
            help_text = (
                "📖 <b>Команды</b>\n\n"
                "/start - меню: тариф, ключ, покупка\n"
                "/mykey - твой ключ и как добавить его в приложение\n"
                "/buy - купить или продлить подписку (все протоколы, "
                "RU-зона для поездок за границу)\n"
                "/sos - не работает? Аварийная подписка и что работает сейчас\n"
                "/kit - офлайн-комплект: профиль файлом (сохрани заранее)\n"
                "/share - раздать VPN соседям по Wi-Fi\n"
                "/stats - твой трафик\n"
                "/setemail - почта для резервного ключа\n\n"
                "Вопрос — просто напиши сюда, ответим в этом чате."
            )

        self.bot.send_message(
            chat_id=chat_id,
            text=help_text,
            parse_mode='HTML'
        )

        logger.info(f"Handled /help for user {chat_id}")

    def handle_stats(self, update: dict, chat_id: str) -> None:
        """Handle /stats command: system stats for an admin, the user's
        traffic screen otherwise (the «📊 Статистика» button's own text,
        StatsRequestHandler)."""
        user_id = self._command_user_id(update) or chat_id
        if self._is_admin(user_id, chat_id):
            # Admin sees system stats
            stats = self.db.get_stats()
            notifier = NotificationService(self.bot, self.db, self.config)
            notifier.notify_stats(chat_id, stats, is_admin=True)
        else:
            from bot.handlers.callbacks.user import StatsRequestHandler
            StatsRequestHandler(self.bot, self.db, self.config)._send_stats(chat_id)

        logger.info(f"Handled /stats for user {chat_id}")

    def handle_admin(self, update: dict, chat_id: str) -> None:
        """Handle /admin command — open admin dashboard.

        Works in BOTH the admin's PM and in the forum group. In a 1:1
        chat `chat_id == user_id`, so the old `_is_admin(chat_id)` check
        worked by coincidence. In the forum group `chat_id` is the group
        and `user_id` lives in message.from.id — the old code rejected
        every admin in the forum.
        """
        user = self._get_or_create_user(update)
        user_id = self._command_user_id(update) or chat_id
        if not user or not self._is_admin(user_id, chat_id):
            self.bot.send_message(
                chat_id=chat_id,
                text="🚫 This command is only available for administrators."
            )
            return

        webapp_url = getattr(self.config, 'WEBAPP_URL', '')
        if not webapp_url:
            self.bot.send_message(
                chat_id=chat_id,
                text="⚠️ Dashboard URL is not configured. Please check WEBAPP_URL in .env"
            )
            return

        # Two Bot-API constraints to work around:
        #   1. The persistent Mini-App menu button (left of the input
        #      field) is 1:1-chat-only — silently skipped in groups.
        #   2. Inline `web_app` buttons are also 1:1-chat-only and
        #      cause "Bad Request: BUTTON_TYPE_INVALID" in a forum
        #      group. In groups we fall back to a regular `url` button,
        #      which opens the dashboard in Telegram's in-app browser
        #      (still our valid Let's Encrypt URL, so it works).
        # Append a signed admin_token so the dashboard authenticates
        # even when opened via the `url` fallback (no Telegram WebApp
        # initData available outside `web_app` buttons).
        from bot.utils.admin_token import make_admin_token
        try:
            token = make_admin_token(self.config.BOT_TOKEN, str(user_id))
            sep = '&' if '?' in webapp_url else '?'
            tokened_url = f"{webapp_url}{sep}admin_token={token}"
        except Exception as e:
            logger.warning(f"admin: failed to mint admin_token: {e}")
            tokened_url = webapp_url

        is_pm = str(chat_id) == str(user_id)
        if is_pm:
            self.bot.setup_webapp_menu_button(chat_id=chat_id)
            button = {'text': '📊 Open Dashboard', 'web_app': {'url': tokened_url}}
        else:
            button = {'text': '📊 Open Dashboard', 'url': tokened_url}

        keyboard = {'inline_keyboard': [[button]]}

        # Reply inside the same forum topic the command was sent from,
        # so the admin sees the dashboard button right where they asked.
        thread_id = (update.get('message') or {}).get('message_thread_id')

        self.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text="<b>Admin Dashboard</b>\n\nTap the button below to open the dashboard.",
            parse_mode='HTML',
            reply_markup=keyboard
        )

    # Mirrors GetKeyHandler._KEY_ALLOWED_STATUSES — only approved users with
    # an active subscription can ask for their key, even if a stale uuid is
    # still sitting in the DB row (e.g. legacy data before reject cleanup).
    _MYKEY_ALLOWED_STATUSES = frozenset({"demo", "paid", "support_topic"})

    def handle_mykey(self, update: dict, chat_id: str) -> None:
        """Handle /mykey — the key card, the same one «🔑 Мой ключ» sends
        (AGENTS.md §72). One subscription URL is *the* key; the client
        picks the live outbound on its own."""
        self.handle_sub(update, chat_id)

    def handle_sub(self, update: dict, chat_id: str) -> None:
        """Handle /sub (and /mykey): the key card, ``build_key_delivery_message``
        — one app per device, all reading the Clash profile. Unlike «🔑 Мой
        ключ» it does not ask the panel whether the key is still there."""
        from bot.handlers.callbacks.user import build_key_delivery_message

        user = self.db.get_user(chat_id)
        if not user or not user.uuid or user.status not in self._MYKEY_ALLOWED_STATUSES:
            if user and user.lang == 'en':
                text = "❌ You don't have an active VPN key yet.\nUse /start to request demo access."
            else:
                text = "❌ У вас еще нет активного VPN ключа.\nИспользуйте /start для запроса доступа."
            self.bot.send_message(chat_id=chat_id, text=text)
            return

        text, keyboard = build_key_delivery_message(user, self.config, db=self.db)
        if text is None:
            self.bot.send_message(
                chat_id=chat_id,
                text=("⚠️ The subscription link is unavailable right now. Try again later."
                      if user.lang == 'en' else
                      "⚠️ Ссылка на подписку сейчас недоступна. Попробуй позже."),
            )
            logger.warning(f"/sub: no public URL (SUB_PUBLIC_URL / WEBAPP_URL), cannot build URL for {chat_id}")
            return
        self.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML',
            reply_markup=keyboard, disable_web_page_preview=True,
        )
        logger.info(f"Sent /sub URL to {chat_id}")

    def handle_raw(self, update: dict, chat_id: str) -> None:
        """Handle /raw: raw single-protocol keys are no longer handed out
        (AGENTS.md §72) — every app we name reads the subscription. A short
        note, then the key card."""
        user = self.db.get_user(chat_id)
        en = (getattr(user, 'lang', None) == 'en') if user else False
        self.bot.send_message(chat_id=chat_id, text=(
            "Raw single-protocol keys are no longer issued: the subscription "
            "below carries every protocol and switches between them itself."
            if en else
            "Сырые ключи одного протокола больше не выдаём: подписка ниже "
            "несёт все протоколы и сама переключается между ними."))
        self.handle_sub(update, chat_id)

    def handle_setemail(self, update: dict, chat_id: str) -> None:
        """Handle /setemail command - save user's email for fallback contact."""
        message = update.get('message', {})
        text = message.get('text', '').strip()

        # Reply inside the same forum topic the command was sent from —
        # without this, send_message() drops the reply into the group's
        # General topic and the admin (who lives in forum topics, never
        # PM) never sees it, even though the command otherwise succeeds.
        thread_id = message.get('message_thread_id')

        # Extract email from command
        parts = text.split(maxsplit=1)
        if len(parts) < 2:
            user = self.db.get_user(chat_id)
            lang = user.lang if user else 'ru'
            if lang == 'en':
                text = "📧 <b>Set your email</b>\n\nUsage: /setemail your@email.com\n\nExample: /setemail john@gmail.com"
            else:
                text = "📧 <b>Укажи свой email</b>\n\nИспользование: /setemail твой@email.com\n\nПример: /setemail ivan@gmail.com"
            self.bot.send_message(chat_id=chat_id, text=text, parse_mode='HTML', message_thread_id=thread_id)
            return

        email = parts[1].strip()

        # Basic email validation
        if '@' not in email or '.' not in email.split('@')[-1]:
            user = self.db.get_user(chat_id)
            lang = user.lang if user else 'ru'
            if lang == 'en':
                text = "❌ Invalid email format.\n\nUsage: /setemail your@email.com"
            else:
                text = "❌ Неверный формат email.\n\nИспользование: /setemail твой@email.com"
            self.bot.send_message(chat_id=chat_id, text=text, message_thread_id=thread_id)
            return

        # Save email
        user = self.db.get_user(chat_id)
        if not user:
            user = self._get_or_create_user(update)

        # contact_email, NOT user.email: the latter is the synthetic
        # user_<name>_<id>@nekovo.ru identifier keys live under in X-UI.
        # Writing there either did nothing (or-guard) or corrupted the
        # panel identifier for keyless users.
        user.contact_email = email
        self.db.save_user(user)
        self._push_panel_comment(user)

        lang = user.lang or 'ru'
        if lang == 'en':
            text = f"✅ Email saved: {email}\n\nWe'll use it to send backup keys if your VPN gets blocked."
        else:
            text = f"✅ Email сохранён: {email}\n\nИспользуем его для отправки резервного ключа если VPN заблокируют."

        self.bot.send_message(chat_id=chat_id, text=text, message_thread_id=thread_id)
        logger.info(f"User {chat_id} set contact email")

    # ----- SOS channels (bot/services/sos.py) -----

    def handle_sos(self, update: dict, chat_id: str) -> None:
        """/sos — the emergency profile links, how to refresh, what works
        right now; the operator gets a report and an agent diagnosis."""
        from bot.services.sos import SosService
        SosService(self.bot, self.db, self.config).handle_sos(
            chat_id, self.db.get_user(chat_id))

    def handle_kit(self, update: dict, chat_id: str) -> None:
        """/kit — the emergency profile as two files (import offline)."""
        from bot.services.sos import SosService
        SosService(self.bot, self.db, self.config).send_kit(
            chat_id, self.db.get_user(chat_id))

    def handle_share(self, update: dict, chat_id: str) -> None:
        """/share — how to share a working VPN over the LAN (one hop)."""
        from bot.services.sos import SosService, user_lang
        SosService(self.bot, self.db, self.config).send_share(
            chat_id, user_lang(self.db.get_user(chat_id)))
