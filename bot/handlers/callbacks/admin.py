"""Admin callback handlers."""

import logging
import threading
from typing import TYPE_CHECKING, Optional

from bot.config import UserState
from bot.core.state_machine import StateMachine
from bot.handlers.callbacks.base import BaseCallbackHandler
from bot.services.admin_notifications import (
    build_rejected_user_keyboard, reject_reason,
)
from bot.services.notifications import NotificationService
from bot.services.user_lifecycle import revoke_user_key
from bot.utils.exceptions import PermissionDeniedError, UserNotFoundError
from bot.utils.user_label import user_label

if TYPE_CHECKING:
    from bot.core.bot import Bot
    from bot.core.database import Database
    from bot.config import Settings

logger = logging.getLogger(__name__)


class ApproveUserHandler(BaseCallbackHandler):
    """Handle user approval callback."""
    
    CALLBACK_PATTERN = 'approve:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process user approval."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self._send_permission_denied(user_id)
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=chat_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        # "approve:<id>:digest" — the button lives on the hourly digest
        # card, which must be re-rendered, not stamped (see _update_forum).
        is_digest = len(parts) > 2 and parts[2] == 'digest'

        callback = update.get('callback_query', {})
        message = callback.get('message', {})

        self._approve_user(target_id, user_id, message, digest=is_digest)
    
    def _send_permission_denied(self, admin_id: str) -> None:
        """Send permission denied message."""
        self.bot.send_message(chat_id=admin_id, text="❌ No permission.")
    
    def _approve_user(self, target_id: str, admin_id: str, message: dict,
                      digest: bool = False) -> None:
        """Approve user and send notifications."""
        try:
            user = self.validator.validate_user_exists(target_id)
        except UserNotFoundError:
            self._send_user_not_found(admin_id, message, target_id)
            return

        uname = user_label(user)

        # Idempotency: only act if user is still in the PENDING_DEMO state.
        # Without this gate a stale Approve button (in a DM that wasn't edited
        # back when FORUM_ENABLED=False) lets the admin re-fire the whole flow
        # repeatedly, sending duplicate notifications to the user.
        if user.status != UserState.PENDING_DEMO.value:
            if digest:
                self._refresh_digest(
                    message, f"✅ {uname} — уже обработан ({user.status})")
            else:
                self.forum_service.update_request_message(
                    message=message, user=user, admin_id=admin_id,
                    action="APPROVED (already)", emoji="✅"
                )
            logger.info(f"Approve ignored: user {target_id} is in state {user.status!r}, not pending_demo")
            return

        # Update state
        sm = StateMachine(self.db)
        sm.transition(target_id, UserState.PLATFORM_SELECT)

        # The user: the key right away when the device came with the
        # request, otherwise the device row (AGENTS.md §72).
        from bot.handlers.callbacks.user import proceed_after_approval
        proceed_after_approval(self.bot, self.db, self.config, target_id, user.lang)
        notifier = NotificationService(self.bot, self.db, self.config)

        if digest:
            # Digest card: re-render with the remaining pending users and
            # an action trail — stamping would wipe the list on 1st click.
            self._refresh_digest(message, f"✅ {uname} — одобрен")
            if self.config.FORUM_ENABLED:
                notifier.notify_approved_admin_migration(user, admin_id)
        else:
            # Strip buttons + stamp the request message (works in PM and forum mode)
            self._update_forum(message, user, admin_id)

        # Admin notification
        self._notify_admin(message, target_id,
                           user_label(user, fallback='no_username', html=False),
                           admin_id)

        logger.info(f"User {target_id} approved by admin {admin_id}")
    
    def _send_user_not_found(self, admin_id: str, message: dict, target_id: str) -> None:
        """Send user not found notification to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"❌ User {target_id} not found."
        )
    
    def _update_forum(self, message: dict, user, admin_id: str) -> None:
        """Update forum message if in forum mode."""
        self.forum_service.update_request_message(
            message=message,
            user=user,
            admin_id=admin_id,
            action="APPROVED",
            emoji="✅"
        )
        
        # Migration notification
        if self.config.FORUM_ENABLED:
            notifier = NotificationService(self.bot, self.db, self.config)
            notifier.notify_approved_admin_migration(user, admin_id)
    
    def _notify_admin(self, message: dict, target_id: str, who: str, admin_id: str) -> None:
        """Send approval confirmation to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.forum_service.send_admin_notification(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            target_thread_id=self.config.TOPIC_USERS,
            text=f"✅ User {target_id} ({who}) approved for DEMO."
        )


class RejectUserHandler(BaseCallbackHandler):
    """Handle user rejection callback."""
    
    CALLBACK_PATTERN = 'reject:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process user rejection."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self._send_permission_denied(user_id)
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=chat_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        # "reject:<id>:digest" — see ApproveUserHandler.handle.
        is_digest = len(parts) > 2 and parts[2] == 'digest'

        callback = update.get('callback_query', {})
        message = callback.get('message', {})

        self._reject_user(target_id, user_id, message, digest=is_digest)
    
    def _send_permission_denied(self, admin_id: str) -> None:
        """Send permission denied message."""
        self.bot.send_message(chat_id=admin_id, text="❌ No permission.")
    
    def _reject_user(self, target_id: str, admin_id: str, message: dict,
                     digest: bool = False) -> None:
        """Reject user and send notifications."""
        try:
            user = self.validator.validate_user_exists(target_id)
        except UserNotFoundError:
            self._send_user_not_found(admin_id, message, target_id)
            return

        uname = user_label(user)

        # Idempotency — see ApproveUserHandler._approve_user for rationale.
        if user.status != UserState.PENDING_DEMO.value:
            if digest:
                self._refresh_digest(
                    message, f"❌ {uname} — уже обработан ({user.status})")
            else:
                self.forum_service.update_request_message(
                    message=message, user=user, admin_id=admin_id,
                    action="REJECTED (already)", emoji="❌"
                )
            logger.info(f"Reject ignored: user {target_id} is in state {user.status!r}, not pending_demo")
            return

        # Revoke active key + clear uuid/email — see services/user_lifecycle.py.
        revoke_user_key(user, self.bot.services.get('xui'), self.db)

        # Update state
        sm = StateMachine(self.db)
        sm.transition(target_id, UserState.REJECTED)

        # Increment reject counter on the row as transition() left it:
        # `user` was read before the move, and saving it wrote pending_demo
        # back — the request stayed open after «отклонена» (§76).
        user = self.db.get_user(target_id) or user
        user.reject_count = (user.reject_count or 0) + 1
        self.db.save_user(user)

        # Notify user
        notifier = NotificationService(self.bot, self.db, self.config)
        notifier.notify_rejected(target_id, reject_reason(user), user.lang)

        # Forum updates
        if digest:
            self._refresh_digest(message, f"❌ {uname} — отклонён")
            self._send_rejected_topic_card(user, admin_id)
        else:
            self._update_forum(message, user, admin_id)

        # Admin notification
        self._notify_admin(message, target_id,
                           user_label(user, fallback='no_username', html=False),
                           admin_id)

        logger.info(f"User {target_id} rejected by admin {admin_id} (count: {user.reject_count})")
    
    def _send_user_not_found(self, admin_id: str, message: dict, target_id: str) -> None:
        """Send user not found notification to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"❌ User {target_id} not found."
        )
    
    def _update_forum(self, message: dict, user, admin_id: str) -> None:
        """Update forum message if in forum mode."""
        self.forum_service.update_request_message(
            message=message,
            user=user,
            admin_id=admin_id,
            action="REJECTED",
            emoji="❌"
        )
        self._send_rejected_topic_card(user, admin_id)

    def _send_rejected_topic_card(self, user, admin_id: str) -> None:
        """Post the rejection card into TOPIC_REJECTED (forum mode only)."""
        if not self.config.FORUM_ENABLED:
            return
        keyboard = build_rejected_user_keyboard(user)
        self.bot.send_message_to_topic(
            chat_id=self.config.FORUM_GROUP_ID,
            message_thread_id=self.config.TOPIC_REJECTED,
            text=f"❌ <b>Request Rejected</b>\n\nUser: {user.chat_id} ({user_label(user)})\nAdmin: {admin_id}",
            parse_mode='HTML',
            reply_markup=keyboard
        )
    
    def _notify_admin(self, message: dict, target_id: str, who: str, admin_id: str) -> None:
        """Send rejection confirmation to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.forum_service.send_admin_notification(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            target_thread_id=self.config.TOPIC_REJECTED,
            text=f"❌ User {target_id} ({who}) rejected."
        )


class RevokeUserHandler(BaseCallbackHandler):
    """Handle user access revocation callback."""
    
    CALLBACK_PATTERN = 'revoke:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process access revocation."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self._send_permission_denied(user_id)
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=chat_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        
        callback = update.get('callback_query', {})
        message = callback.get('message', {})
        
        self._revoke_user(target_id, user_id, message)
    
    def _send_permission_denied(self, admin_id: str) -> None:
        """Send permission denied message."""
        self.bot.send_message(chat_id=admin_id, text="❌ No permission.")
    
    def _revoke_user(self, target_id: str, admin_id: str, message: dict) -> None:
        """Revoke user access — removes x-ui client and clears uuid/email."""
        try:
            user = self.validator.validate_user_exists(target_id)
        except UserNotFoundError:
            self._send_user_not_found(admin_id, message, target_id)
            return

        # Remove from x-ui AND clear uuid/email in the bot DB. The old
        # _remove_from_xui only did the x-ui side, which left a ghost row
        # — see services/user_lifecycle.py for the consolidated behavior.
        revoke_user_key(user, self.bot.services.get('xui'), self.db)

        # Update state
        sm = StateMachine(self.db)
        sm.transition(target_id, UserState.BANNED)

        # Notify user
        notifier = NotificationService(self.bot, self.db, self.config)
        notifier.notify_rejected(target_id, "Access revoked by administrator", user.lang)

        # Notify admin
        self._notify_admin(message, target_id,
                           user_label(user, fallback='no_username', html=False),
                           admin_id)

        logger.info(f"User {target_id} access revoked by admin {admin_id}")
    
    def _send_user_not_found(self, admin_id: str, message: dict, target_id: str) -> None:
        """Send user not found notification to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"❌ User {target_id} not found."
        )
    
    def _remove_from_xui(self, user) -> None:
        """Remove user from X-UI."""
        try:
            xui = self.bot.services.get('xui')
            if xui:
                xui.remove_client(user.email)
        except Exception as e:
            logger.warning(f"Failed to delete client from X-UI: {e}")
    
    def _notify_admin(self, message: dict, target_id: str, who: str, admin_id: str) -> None:
        """Send revocation confirmation to admin."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"🚫 User {target_id} ({who}) access revoked."
        )


class AdminMessageHandler(BaseCallbackHandler):
    """Handle admin message button callback."""
    
    CALLBACK_PATTERN = 'message:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process admin message request."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        
        self.bot.send_message(
            chat_id=user_id,
            text=f"✍️ Пришлите сообщение для отправки пользователю {target_id}."
        )


class AdminProfileHandler(BaseCallbackHandler):
    """Handle admin profile button callback."""
    
    CALLBACK_PATTERN = 'profile:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Show user profile to admin."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        
        self._show_profile(target_id, user_id)
    
    def _show_profile(self, target_id: str, admin_id: str) -> None:
        """Show user profile."""
        try:
            user = self.validator.validate_user_exists(target_id)
        except UserNotFoundError:
            self.bot.send_message(
                chat_id=admin_id,
                text=f"❌ Пользователь {target_id} не найден."
            )
            return
        
        username = user_label(user, fallback="Нет username")
        text = (
            f"👤 <b>Профиль пользователя</b>\n\n"
            f"Имя: {username}\n"
            f"ID: <code>{user.chat_id}</code>\n"
            f"Статус: {user.status}\n"
            f"Платформа: {user.platform or 'Не выбрана'}\n"
            f"Язык: {user.lang}\n"
            f"Создан: {user.created_at[:10]}"
        )
        self.bot.send_message(chat_id=admin_id, text=text, parse_mode='HTML')


class ResetApprovalHandler(BaseCallbackHandler):
    """Handle reset approval callback."""
    
    CALLBACK_PATTERN = 'reset_approval:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process approval reset."""
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self._send_permission_denied(user_id)
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=chat_id, text="❌ Invalid callback data.")
            return
        target_id = parts[1]
        
        callback = update.get('callback_query', {})
        message = callback.get('message', {})
        
        self._reset_approval(target_id, user_id, message)
    
    def _send_permission_denied(self, admin_id: str) -> None:
        """Send permission denied message."""
        self.bot.send_message(chat_id=admin_id, text="❌ No permission.")
    
    # The button sits on the card of a rejected user (TOPIC_REJECTED); a
    # banned user could always be reset. Any other status is refused: an
    # old card pressed after the user was approved or paid must not wipe
    # a working key.
    RESETTABLE_STATUSES = (UserState.REJECTED.value, UserState.BANNED.value)

    def _reset_approval(self, target_id: str, admin_id: str, message: dict) -> None:
        """Reset user approval: back to new, key and device cleared, the
        reject count zeroed, so the user can apply again.

        An admin reset, like /reset and the dashboard's: set_state, not
        transition. STATE_TRANSITIONS lets only banned go to new, so the
        button refused every rejected user it is drawn for (§76).
        """
        try:
            user = self.validator.validate_user_exists(target_id)
        except UserNotFoundError:
            self._send_user_not_found(admin_id, message, target_id)
            return

        if user.status not in self.RESETTABLE_STATUSES:
            self._send_transition_error(admin_id, message, target_id, user.status)
            return

        sm = StateMachine(self.db)
        if not sm.set_state(target_id, UserState.NEW):
            self._send_transition_error(admin_id, message, target_id, user.status)
            return

        # Remove from X-UI
        self._remove_from_xui(user)

        # Clear user data on the row as set_state left it: _clear_user_data
        # saves the whole row it is given, and `user`, read before the
        # move, wrote the old status back (a banned user stayed banned,
        # though told «сброшено»).
        fresh = self.db.get_user(target_id)
        if fresh is None:   # the row vanished meanwhile: never the old status
            user.status = UserState.NEW.value
            fresh = user
        self._clear_user_data(fresh)

        # Notify user
        self._notify_user_reset(target_id, user.lang)
        
        # Notify admin
        self._notify_admin(message, target_id,
                           user_label(user, fallback='no_username', html=False),
                           admin_id)
        
        logger.info(f"Approval reset for user {target_id} by admin {admin_id}")
    
    def _send_user_not_found(self, admin_id: str, message: dict, target_id: str) -> None:
        """Send user not found notification."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"❌ User {target_id} not found."
        )
    
    def _send_transition_error(self, admin_id: str, message: dict, target_id: str, status: str) -> None:
        """Send state transition error."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"❌ Cannot reset user {target_id}: invalid state transition from {status}"
        )
    
    def _remove_from_xui(self, user) -> None:
        """Remove user from X-UI."""
        if user.email:
            try:
                xui = self.bot.services.get('xui')
                if xui:
                    xui.remove_client_sync(user.email)
            except Exception as e:
                logger.warning(f"Failed to remove client from X-UI: {e}")
    
    def _clear_user_data(self, user) -> None:
        """Clear user VPN data — full reset including the reject quota."""
        user.uuid = None
        user.email = None
        user.platform = None
        # /reset / Reset-approval is meant to be a clean slate; without this
        # the reject_count carries over and the user can hit MAX_REJECT_RETRIES
        # immediately on the very first new request.
        user.reject_count = 0
        self.db.save_user(user)
    
    def _notify_user_reset(self, target_id: str, lang: str) -> None:
        """Notify user about reset."""
        if lang == 'ru':
            text = "⚠️ Ваше одобрение было сброшено. Вы можете подать новую заявку через /start"
        else:
            text = "⚠️ Your approval has been reset. You can submit a new request via /start"
        
        self.bot.send_message(chat_id=target_id, text=text)
    
    def _notify_admin(self, message: dict, target_id: str, who: str, admin_id: str) -> None:
        """Notify admin about reset."""
        source_chat_id = str(message.get('chat', {}).get('id', admin_id))
        message_thread_id = message.get('message_thread_id')
        
        self.bot.send_message(
            chat_id=source_chat_id,
            message_thread_id=message_thread_id,
            text=f"🔄 Approval reset for user {target_id} ({who})."
        )


class CloseTicketHandler(BaseCallbackHandler):
    """«🔒 Закрыть» under a ticket's first post.

    Any forum admin may press it (the owner, 2026-12-01; §76), as any of
    them may answer the ticket (``ForumHandler._is_forum_admin``): the
    super admin, or an administrator of the forum group by getChatMember.
    The group asked is always the forum group, wherever the button was
    pressed, so a copy of the post in another chat closes nothing.
    «🚫 Бан» stays with the super admin (``BanFromTicketHandler``).
    """

    CALLBACK_PATTERN = 'close_ticket:'

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process ticket closure."""
        forum_group = str(self.config.FORUM_GROUP_ID or '') or None
        if not self._is_admin(str(user_id), forum_group):
            self.bot.send_message(chat_id=user_id, text="❌ No permission.")
            return
        
        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 2 or not parts[1]:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid callback data.")
            return
        try:
            topic_id = int(parts[1])
        except ValueError:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid ticket ID.")
            return
        
        self._close_ticket(update, topic_id)
    
    def _close_ticket(self, update: dict, topic_id: int) -> None:
        """Close support ticket."""
        from bot.handlers.forum import ForumHandler
        forum = ForumHandler(self.bot, self.db, self.config)
        forum.handle_close_ticket(update, topic_id)


class AlertAckHandler(BaseCallbackHandler):
    """Inline "✅ Понятно" button on system alert messages.

    Tells the AlertManager to silence the given alert key for 6 hours
    so admin isn't pinged every 30 min while they're already working
    on the issue.
    """

    CALLBACK_PATTERN = 'alert_ack:'

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self.bot.send_message(chat_id=user_id, text="❌ No permission.")
            return

        data = kwargs.get('data', '')
        key = data[len(self.CALLBACK_PATTERN):].strip()
        if not key:
            return

        mgr = (
            self.bot.services.get('alert_manager')
            if hasattr(self.bot, 'services') else None
        )
        if mgr and mgr.ack(key):
            # Edit the original message to mark it acked instead of
            # leaving the button live (a second press is a no-op but
            # confusing).
            cb_msg = update.get('callback_query', {}).get('message', {})
            msg_id = cb_msg.get('message_id')
            msg_chat = (cb_msg.get('chat') or {}).get('id')
            if msg_id and msg_chat is not None:
                try:
                    old = cb_msg.get('text', '')
                    self.bot.client.edit_message_text(
                        chat_id=str(msg_chat), message_id=msg_id,
                        text=f"{old}\n\n✅ <i>Подтверждено · тише на 6 ч.</i>",
                        parse_mode='HTML',
                    )
                except Exception as e:
                    logger.warning(f"alert ack: edit failed: {e}")


class AgentActionHandler(BaseCallbackHandler):
    """The ▶️ button under the agent's diagnosis (IMPROVEMENT_PLAN F, D2):
    runs the one whitelisted action the agent proposed
    (``bot/services/agent_actions.py``). Admins only; the button's data is
    client-supplied and checked again; a stale button is refused, and a
    button runs once (a double tap, a press after the edit failed). The
    result replaces the button in the message; when Telegram refuses the
    edit, it goes to the same chat and topic — never the admin's PM."""

    CALLBACK_PATTERN = 'agent_act:'
    # Buttons pressed in this process (a double tap arrives before the
    # first press has written its audit row).
    _pressed: set = set()
    _pressed_lock = threading.Lock()

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self.bot.send_message(chat_id=user_id, text="❌ No permission.")
            return
        from bot.services import agent_actions
        data = kwargs.get('data', '')
        parsed = agent_actions.parse_callback(data)
        cb_msg = update.get('callback_query', {}).get('message', {})
        msg_id = cb_msg.get('message_id')
        msg_chat = (cb_msg.get('chat') or {}).get('id')
        thread = cb_msg.get('message_thread_id')
        button = agent_actions.button_id(msg_chat, msg_id, data)
        if isinstance(parsed, str):
            result = f"❌ {parsed}"
        else:
            with self._pressed_lock:
                first = button not in self._pressed
                self._pressed.add(button)
            if not first or agent_actions.already_done(self.db, button):
                result = "ℹ️ уже выполнено по этой кнопке — /protocols покажет, что сейчас"
            else:
                xui = (self.bot.services.get('xui')
                       if hasattr(self.bot, 'services') else None)
                result = agent_actions.execute(*parsed, db=self.db, config=self.config,
                                               xui=xui, admin_id=str(user_id), button=button)
        if msg_id and msg_chat is not None:
            try:
                edited = self.bot.client.edit_message_text(
                    chat_id=str(msg_chat), message_id=msg_id,
                    text=f"{cb_msg.get('text', '')}\n\n{result}",
                )
                if edited is not None:
                    return
                logger.warning("agent action: edit returned nothing")
            except Exception as e:
                logger.warning(f"agent action: edit failed: {e}")
            kw = {'message_thread_id': thread} if thread else {}
            self.bot.send_message(chat_id=str(msg_chat), text=result, **kw)
            return
        self.bot.send_message(chat_id=user_id, text=result)


class BanFromTicketHandler(BaseCallbackHandler):
    """Inline "🚫 Бан" button on the Support Request post.

    Bans the user (state → BANNED), revokes the x-ui client, notifies
    them, and closes the support topic in one click. The callback_data
    carries both ``chat_id`` and ``topic_id`` so we don't need an extra
    DB lookup to know which topic to close.
    """

    CALLBACK_PATTERN = 'ban_from_ticket:'

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self.bot.send_message(chat_id=user_id, text="❌ No permission.")
            return

        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) < 3 or not parts[1] or not parts[2]:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid callback data.")
            return

        target_chat_id = parts[1]
        try:
            topic_id = int(parts[2])
        except ValueError:
            self.bot.send_message(chat_id=user_id, text="❌ Invalid topic id.")
            return

        forum_group = self.config.FORUM_GROUP_ID

        try:
            user = self.validator.validate_user_exists(target_chat_id)
        except UserNotFoundError:
            self.bot.send_message(
                chat_id=forum_group,
                message_thread_id=topic_id,
                text=f"❌ User {target_chat_id} not found.",
            )
            return

        # Revoke key + transition to BANNED.
        try:
            revoke_user_key(user, self.bot.services.get('xui') if hasattr(self.bot, 'services') else None, self.db)
            StateMachine(self.db).transition(target_chat_id, UserState.BANNED)
        except Exception as e:
            logger.exception(f"ban_from_ticket: revoke/transition failed: {e}")
            self.bot.send_message(
                chat_id=forum_group,
                message_thread_id=topic_id,
                text=f"❌ Не удалось забанить: <code>{e}</code>",
                parse_mode='HTML',
            )
            return

        # Notify the user.
        try:
            NotificationService(self.bot, self.db, self.config).notify_banned(
                target_chat_id, user.lang or 'ru',
            )
        except Exception as e:
            logger.warning(f"ban_from_ticket: notify_banned failed: {e}")

        # Audit.
        try:
            self.db.log_admin_action(str(user_id), 'webapp_ban_from_ticket', target_chat_id)
        except Exception as e:
            logger.warning(f"ban_from_ticket: audit log failed: {e}")

        uname = user_label(user)
        self.bot.send_message(
            chat_id=forum_group,
            message_thread_id=topic_id,
            text=f"🚫 {uname} забанен. Закрываю тикет.",
            parse_mode='HTML',
        )

        # Close the ticket (reuses the full close flow: compile log →
        # SOLVED archive, notify user, rename topic, close).
        from bot.handlers.forum import ForumHandler
        ForumHandler(self.bot, self.db, self.config).handle_close_ticket(update, topic_id)


class MailRequestHandler(BaseCallbackHandler):
    """«✅ Выдать / ❌ Отклонить» on inbound-mail key requests.

    The card is posted by MailIntakeService into the requests topic;
    approval provisions a DEMO-tier key (re-sends the existing key when
    the address already belongs to a user — the provisioning path is
    idempotent by contact_email) and emails it back.
    """

    CALLBACK_PATTERN = 'mailreq:'

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        try:
            self.validator.validate_admin(user_id)
        except PermissionDeniedError:
            self._send_permission_denied(user_id)
            return

        data = kwargs.get('data', '')
        parts = data.split(':')
        if len(parts) != 3 or parts[1] not in ('ok', 'no'):
            return
        action, req_id = parts[1], parts[2]

        callback = update.get('callback_query', {})
        cb_id = callback.get('id')
        message = callback.get('message', {}) or {}
        thread_id = message.get('message_thread_id')
        msg_id = message.get('message_id')
        card_text = message.get('text', '')

        def update_card(status_line: str) -> None:
            """Rewrite the request card in place: status instead of
            buttons. Separate confirmation messages just pile up in
            the topic — the card itself is the record."""
            if not msg_id:
                self.bot.send_message(chat_id=chat_id, text=status_line,
                                      parse_mode='HTML',
                                      message_thread_id=thread_id)
                return
            try:
                self.bot.edit_message_text(
                    chat_id=chat_id, message_id=msg_id,
                    text=f"{card_text}\n\n{status_line}",
                    parse_mode='HTML',
                )
            except Exception as e:
                logger.warning(f"mailreq: card edit failed: {e}")

        def reply(text: str) -> None:
            self.bot.send_message(chat_id=chat_id, text=text,
                                  parse_mode='HTML',
                                  message_thread_id=thread_id)

        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT from_addr, status FROM email_requests WHERE id = ?",
                (req_id,),
            ).fetchone()
        if not row:
            if cb_id:
                self.bot.answer_callback_query(cb_id, text="Заявка не найдена")
            return
        addr, status = row[0], row[1]
        if status != 'pending':
            if cb_id:
                self.bot.answer_callback_query(
                    cb_id, text=f"Уже обработано: {status}")
            return

        from datetime import datetime as _dt
        new_status = 'approved' if action == 'ok' else 'rejected'
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE email_requests SET status = ?, decided_by = ?, "
                "decided_at = ? WHERE id = ? AND status = 'pending'",
                (new_status, str(user_id), _dt.utcnow().isoformat(), req_id),
            )
            conn.commit()

        if action == 'no':
            if cb_id:
                self.bot.answer_callback_query(cb_id, text="Отклонено")
            update_card("❌ <b>Отклонена.</b>")
            return

        if cb_id:
            self.bot.answer_callback_query(cb_id, text="Выдаю ключ…")

        # The address may be a user's already (§76): a key holder gets their
        # own key again, a payer without one gets nothing, anyone else a
        # demo key. The card said which (bot/services/mail_intake.py). The
        # old path made every known address a demo key: a payer lost the
        # paid status, quota and date.
        from bot.services.mail_intake import address_owner
        owner = address_owner(self.db, addr)
        if owner is not None and owner.has_key:
            user = self.db.get_user(owner.chat_id)
            if user is None:
                update_card("❌ <b>Юзер не найден</b> — письмо не отправлено.")
                return
            sub_url = self._own_key_url(user, update_card)
            if not sub_url:
                return
            lang, platform = user.lang or 'ru', user.platform
            sent_line = (f"✅ <b>Переслан:</b> свой ключ юзера ({user.status}) "
                         f"отправлен письмом заново, тариф не менялся.")
            audit = f"resend {user.status}"
        elif owner is not None and owner.payer:
            update_card(f"⚠️ <b>Не выдана:</b> адрес платного юзера "
                        f"({owner.status}) без ключа, демо платному не выдаю. "
                        f"Ключ — /addmail.")
            return
        else:
            from bot.services.demo_tiers import demo_traffic_gb
            demo_gb = demo_traffic_gb(self.config, in_app=False)
            try:
                from bot.handlers.admin import AdminHandler
                admin = AdminHandler(self.bot, self.db, self.config)
                # The user the card named (address_owner), when the address
                # is someone's already: that account, not a second ext_.
                known = {'chat_id': owner.chat_id} if owner else {}
                sub_url = admin._provision_email_user(
                    addr, demo_gb, 30, status='demo', **known)
            except Exception as e:
                logger.exception("mailreq: provisioning failed")
                update_card(f"❌ <b>Ошибка выдачи:</b> {str(e)[:150]}")
                return
            if not sub_url:
                update_card("❌ <b>Ключ создан, но ссылка не собралась</b> "
                            "(проверь SUB_PUBLIC_URL / WEBAPP_URL).")
                return
            lang, platform = 'ru', None
            sent_line = (f"✅ <b>Выдана:</b> демо-ключ ({demo_gb} ГБ/мес) "
                         f"отправлен письмом.")
            audit = f"demo {demo_gb}GB"

        mailer = None
        if getattr(self.bot, 'services', None):
            mailer = self.bot.services.get('email')
        if mailer is None or not mailer.is_configured():
            update_card("⚠️ <b>Ключ есть, но SMTP не настроен</b> — "
                        "письмо не отправлено.")
            return

        import threading

        def _worker() -> None:
            ok = mailer.send_key(addr, sub_url, lang=lang, platform=platform)
            if ok:
                update_card(sent_line)
            else:
                update_card("⚠️ <b>Ключ есть, но письмо не ушло</b> — "
                            "проверь SMTP, можно повторить /addmail.")

        threading.Thread(target=_worker, daemon=True,
                         name=f"mailreq-{req_id}").start()

        try:
            self.db.log_admin_action(str(user_id), 'mailreq_approve', addr,
                                     audit)
        except Exception:
            pass

    def _own_key_url(self, user, update_card) -> Optional[str]:
        """The subscription link of a key holder's own key, as «🔑 Мой
        ключ» gives it back (§44): a key the panel lost is put back under
        its uuid with the user's own tier, a key the panel has is left
        alone. A lapsed payer gets nothing: only a payment turns their key
        on again. None, with the card saying why, when there is nothing to
        send."""
        from bot.services.billing import readd_client, tier_client_values
        from bot.services.subscription import SubscriptionService
        values = tier_client_values(user, self.config)
        if values is None:
            update_card("⚠️ <b>Не переслан:</b> платная подписка закончилась, "
                        "ключ выключен. Продлить — /expire.")
            return None
        services = getattr(self.bot, 'services', None)
        xui = services.get('xui') if isinstance(services, dict) else None
        if xui is not None and user.email:
            try:
                if not xui.client_attached_sync(user.email):
                    if not readd_client(xui, self.config, user, values):
                        raise RuntimeError("re-add refused")
                    logger.info(f"mailreq: lost key of {user.chat_id} re-added")
            except Exception as e:
                logger.warning(f"mailreq: key of {user.chat_id} not back: {e}")
                update_card("❌ <b>Ключ не вернулся на панель</b> — письмо не "
                            "отправлено. Проверь панель.")
                return None
        sub_url = SubscriptionService(self.config).build_subscription_url(user)
        if not sub_url:
            update_card("❌ <b>Ключ есть, но ссылка не собралась</b> "
                        "(проверь SUB_PUBLIC_URL / WEBAPP_URL).")
        return sub_url
