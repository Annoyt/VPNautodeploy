"""Sync callback handler wrapper for legacy Bot integration."""

import logging

from bot.handlers.base import BaseHandler
from bot.handlers.callbacks.dispatcher import CallbackDispatcher
from bot.utils.callback_router import extract_chat_id, extract_user_id, extract_callback_id

logger = logging.getLogger(__name__)


class CallbackHandler(BaseHandler):
    """Handler for callback queries using modular dispatcher."""

    def __init__(self, bot, db, config):
        super().__init__(bot, db, config)
        self.dispatcher = CallbackDispatcher(bot, db, config)

    def can_handle(self, update: dict) -> bool:
        return 'callback_query' in update

    def handle(self, update: dict) -> None:
        callback = update.get('callback_query', {})
        data = callback.get('data', '')
        chat_id = extract_chat_id(update)
        user_id = extract_user_id(update)

        if not chat_id or not user_id:
            logger.warning("Cannot handle callback: missing chat_id or user_id")
            return

        # Success paths used to log nothing at all, which made "the
        # button does nothing" reports undebuggable post-factum.
        logger.info(f"callback: data={data!r} chat={chat_id} user={user_id}")

        callback_id = extract_callback_id(update)
        if callback_id:
            self.bot.answer_callback_query(callback_id)

        handled = self.dispatcher.dispatch(update, chat_id, user_id, data)
        if not handled:
            logger.warning(f"Unknown callback data: {data}")
            # A handler that failed is not a stale button.
            if not any(h.can_handle(data) for h in self.dispatcher.handlers):
                self._stale_button(chat_id, user_id)

    def _stale_button(self, chat_id, user_id) -> None:
        """A button of a screen the bot no longer shows (try_alt:*, «💎
        Полная версия», AGENTS.md §72) used to do nothing at all. Say so and
        show the screen that fits the user now: the menu for a key holder,
        where the request stands while it waits, the device row after an
        approval, the welcome otherwise; nothing for a banned user. Private
        chats only: in the forum group a stale button is the admins'
        business."""
        if str(chat_id) != str(user_id):
            return
        from bot.config import UserState
        from bot.services.notifications import NotificationService
        user = self.db.get_user(str(user_id))
        lang = 'en' if getattr(user, 'lang', None) == 'en' else 'ru'
        status = getattr(user, 'status', None) or UserState.NEW.value
        if status == UserState.BANNED.value:
            return
        self.bot.send_message(chat_id=chat_id, text=(
            "⌛ This button is out of date. Here is what works now:" if lang == 'en'
            else "⌛ Эта кнопка устарела. Вот что работает сейчас:"))
        notifier = NotificationService(self.bot, self.db, self.config)
        if status in (UserState.DEMO.value, UserState.PAID.value,
                      UserState.SUPPORT_TOPIC.value):
            notifier.notify_main_menu(str(chat_id), lang, user=user)
        elif status == UserState.PENDING_DEMO.value:
            notifier.notify_pending(str(chat_id), lang)
        elif status == UserState.PLATFORM_SELECT.value:
            notifier.notify_approved(str(chat_id), lang)
        else:
            notifier.notify_welcome(str(chat_id), lang)
