"""User management handlers for admin operations.

Includes: approve, reject, ban, unban, reset, show_user, set_limit, grant_100gb
"""

import logging
from typing import Optional

from bot.config import UserState
from bot.config.constants import BYTES_PER_GB
from bot.models import User
from bot.core.state_machine import StateMachine
from bot.services.admin_notifications import reject_reason
from bot.services.notifications import NotificationService
from bot.services.user_lifecycle import revoke_user_key
from bot.services.vpn import VPNService
from bot.utils.user_label import user_label
from .base import AdminHandlerBase

logger = logging.getLogger(__name__)

# Approved already: /approve has nothing to move, /reject nothing to reject.
_ACTIVE_STATUSES = (UserState.DEMO.value, UserState.PAID.value,
                    UserState.SUPPORT_TOPIC.value)


def _not_approved_text(target, moved) -> str:
    """What the admin reads when /approve moved nobody: ``moved`` is None
    when there was no request to approve, False when the move failed."""
    who = user_label(target, html=False)
    if moved is not None:
        return f"❌ {who} не одобрен: статус не сменился ({target.status})."
    if target.status in _ACTIVE_STATUSES:
        return f"ℹ️ {who} уже одобрен (статус {target.status})."
    return (f"❌ {who} не одобрен: статус {target.status}, "
            f"заявки на рассмотрении нет.")


class AdminUsersMixin(AdminHandlerBase):
    """User management admin handlers."""

    def show_pending(self, chat_id: str, args: list) -> None:
        """Show users awaiting approval."""
        users = self.db.get_pending_users()
        
        if not users:
            self._send(chat_id=chat_id, text="📭 Нет ожидающих заявок.")
            return
        
        text = f"📋 <b>Ожидают одобрения ({len(users)}):</b>\n\n"
        for user in users:
            username = user_label(user)
            text += f"• {username} <code>{user.chat_id}</code>\n"
            if user.email:
                text += f"  📧 {user.email}\n"
            text += "\n"
        
        text += "<code>/approve @username</code> или <code>/reject @username</code>"
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')

    def approve_user(self, chat_id: str, args: list) -> None:
        """Approve a demo request: pending_demo → platform_select, and the
        user is asked for the device, as with the «✅ Approve» button. A
        user still in platform_select goes on to demo.

        Any other status moves nowhere: the admin reads the status and the
        user reads nothing (§76). Before, both were told «одобрен» while
        the state machine refused the move (new, rejected, banned, paid),
        and a payer in support_topic was moved down to demo.
        """
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /approve @username")
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        sm = StateMachine(self.db)
        
        # Handle different initial states
        if target.status == UserState.PENDING_DEMO.value:
            moved = sm.transition(target.chat_id, UserState.PLATFORM_SELECT)
        elif target.status == UserState.PLATFORM_SELECT.value:
            moved = sm.transition(target.chat_id, UserState.DEMO)
        else:
            moved = None    # no request to approve
        if not moved:
            self._send(chat_id=chat_id, text=_not_approved_text(target, moved))
            return
        
        # The key right away when the device came with the request,
        # otherwise the device row (AGENTS.md §72).
        from bot.handlers.callbacks.user import proceed_after_approval
        proceed_after_approval(self.bot, self.db, self.config, target.chat_id,
                               target.lang or 'ru')

        username = user_label(target, html=False)
        self._send(chat_id=chat_id, text=f"✅ {username} одобрен и активирован.")
        logger.info(f"Admin {chat_id} approved user {target.chat_id}")

    def reject_user(self, chat_id: str, args: list) -> None:
        """Reject a demo request, as the «❌ Reject» button does: the key is
        revoked, the status becomes rejected, one more rejection counts
        towards MAX_REJECT_RETRIES, and the user reads the reason in their
        language.

        Only a pending request (pending_demo) is rejected; for any other
        status nothing changes and the admin reads the status (§76). Before,
        /reject revoked the key of whoever it was given, a payer's too,
        left the status as it was and sent «Причина: ru»: the language code
        went where the reason goes, and the text was always Russian.
        """
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /reject @username")
            return

        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return

        username = user_label(target, html=False)
        if target.status != UserState.PENDING_DEMO.value:
            hint = (" Закрыть доступ — /ban."
                    if target.status in _ACTIVE_STATUSES
                    or target.status == UserState.PLATFORM_SELECT.value else "")
            self._send(chat_id=chat_id,
                       text=f"❌ {username} не отклонён: статус {target.status}, "
                            f"заявки на рассмотрении нет.{hint}")
            return

        sm = StateMachine(self.db)
        if not sm.transition(target.chat_id, UserState.REJECTED):
            self._send(chat_id=chat_id,
                       text=f"❌ {username} не отклонён: статус не сменился.")
            return
        # transition() wrote the status: from here on, the row as it is
        # now. Saving `target`, read before the move, would put
        # pending_demo back.
        fresh = self.db.get_user(target.chat_id) or target
        # Revoke active VPN key + clear uuid/email so a rejected user can't
        # /mykey their old key back. See bot/services/user_lifecycle.py.
        revoke_user_key(fresh, self.bot.services.get('xui'), self.db)
        fresh.reject_count = (fresh.reject_count or 0) + 1
        self.db.save_user(fresh)

        notifier = NotificationService(self.bot, self.db, self.config)
        notifier.notify_rejected(target.chat_id, reject_reason(target),
                                 target.lang or 'ru')

        self._send(chat_id=chat_id, text=f"❌ {username} отклонён.")
        logger.info(f"Admin {chat_id} rejected user {target.chat_id}")

    def show_user(self, chat_id: str, args: list) -> None:
        """Show detailed user information."""
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /user @username")
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        # Get traffic stats if available
        traffic = None
        if target.email:
            try:
                xui = self.bot.services.get('xui')
                if xui:
                    traffic = xui.get_client_traffic_sync(target.email)
            except Exception as e:
                logger.warning(f"Could not get traffic for {target.email}: {e}")
        
        username = user_label(target, fallback="(no username)")
        
        text = (
            f"👤 <b>Пользователь {username}</b>\n"
            f"ID: <code>{target.chat_id}</code>\n"
            f"Статус: <b>{target.status}</b>\n"
            f"Email: {target.email or '(none)'}\n"
            f"Язык: {target.lang}\n"
            f"Платформа: {target.platform or '(unknown)'}\n"
            f"UUID: {target.uuid or '(none)'}\n\n"
        )
        
        if traffic:
            up_gb = traffic.get('upload', 0) / BYTES_PER_GB
            down_gb = traffic.get('download', 0) / BYTES_PER_GB
            text += (
                f"📊 <b>Трафик:</b>\n"
                f"↑ Отдано: {up_gb:.2f} GB\n"
                f"↓ Получено: {down_gb:.2f} GB\n"
            )
        
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')

    def ban_user(self, chat_id: str, args: list) -> None:
        """Ban a user and revoke any active key."""
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /ban @username")
            return

        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return

        # Same rationale as /reject: clear the x-ui client and the local
        # uuid/email so the ban is enforceable end-to-end.
        revoke_user_key(target, self.bot.services.get('xui'), self.db)

        sm = StateMachine(self.db)
        sm.transition(target.chat_id, UserState.BANNED)

        username = user_label(target, html=False)
        self._send(chat_id=chat_id, text=f"🚫 {username} забанен.")
        logger.info(f"Admin {chat_id} banned user {target.chat_id}")

    def unban_user(self, chat_id: str, args: list) -> None:
        """Unban a user. Clears any stale uuid/email left over from
        a pre-revoke-helper ban so the user must go through approval
        again rather than re-using a ghost client config."""
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /unban @username")
            return

        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return

        # Strip leftover uuid/email (legacy bans before user_lifecycle
        # helper may have skipped this), without touching x-ui — the
        # client there was already removed at ban time (or never existed).
        if target.uuid or target.email:
            target.uuid = None
            target.email = None
            self.db.save_user(target)

        sm = StateMachine(self.db)
        sm.transition(target.chat_id, UserState.NEW)

        username = user_label(target, html=False)
        self._send(chat_id=chat_id, text=f"✅ {username} разбанен.")
        logger.info(f"Admin {chat_id} unbanned user {target.chat_id}")

    def reset_user(self, chat_id: str, args: list) -> None:
        """Reset user to initial state."""
        if not args:
            self._send(chat_id=chat_id, text="❌ Укажите пользователя: /reset @username")
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        # Remove from X-UI
        if target.email:
            try:
                xui = self.bot.services.get('xui')
                if xui:
                    xui.remove_client_sync(target.email)
            except Exception as e:
                logger.warning(f"Failed to remove client from X-UI: {e}")
        
        # Force state to NEW (bypass transition rules for admin reset)
        sm = StateMachine(self.db)
        sm.set_state(target.chat_id, UserState.NEW)
        
        # Clear user data
        self.db.reset_user_data(target.chat_id)
        
        username = user_label(target, html=False)
        self.bot.send_message(
            chat_id=chat_id,
            text=f"🔄 {username} сброшен (статус: new)."
        )
        logger.info(f"Admin {chat_id} reset user {target.chat_id}")

    def set_limit(self, chat_id: str, args: list) -> None:
        """Set IP limit for user."""
        if len(args) < 2:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Формат: /set_limit @username N"
            )
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        try:
            limit = int(args[1])
        except ValueError:
            self._send(chat_id=chat_id, text="❌ N должно быть числом.")
            return
        
        user = self.db.get_user(target.chat_id)
        if user:
            user.limit_ip = limit
            self.db.save_user(user)
            
            # Update in X-UI if possible. In-place update — NOT
            # add_client: re-adding an existing email deletes + re-adds
            # the client, wiping its accounted traffic.
            if user.email:
                try:
                    xui = self.bot.services.get('xui')
                    if xui:
                        xui.sync_client_settings_sync(
                            user.email, {'limitIp': limit})
                except Exception as e:
                    logger.warning(f"Could not update limit in X-UI: {e}")
        
        username = user_label(target, html=False)
        self.bot.send_message(
            chat_id=chat_id,
            text=f"✅ Лимит IP для {username} установлен: {limit}"
        )

    def grant_100gb(self, chat_id: str, args: list) -> None:
        """Grant 100GB traffic to user."""
        if not args:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Укажите пользователя: /grant_100gb @username"
            )
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        # Update quota
        user = self.db.get_user(target.chat_id)
        if user:
            user.quota_gb += 100
            self.db.save_user(user)
        
        # Update in X-UI. Current quota comes from the accounting row
        # (client_traffics.total) — the settings JSON can lag behind it.
        # In-place update, NOT add_client (del+re-add wipes traffic).
        if target.email:
            try:
                xui = self.bot.services.get('xui')
                if xui:
                    traffic = xui.get_client_traffic_sync(target.email) or {}
                    current_total = int(traffic.get('total') or 0)
                    xui.sync_client_settings_sync(
                        target.email,
                        {'totalGB': current_total + (100 * BYTES_PER_GB)})
            except Exception as e:
                logger.warning(f"Could not update quota in X-UI: {e}")
        
        username = user_label(target, html=False)
        new_quota = user.quota_gb if user else target.quota_gb
        self.bot.send_message(
            chat_id=chat_id,
            text=f"✅ {username} получил +100 ГБ. Новая квота: {new_quota} ГБ"
        )

    def approve_payment(self, chat_id: str, args: list) -> None:
        """Approve payment and extend subscription."""
        if not args:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Укажите пользователя: /approve_payment @username"
            )
            return
        
        target = self._resolve_target(args[0])
        if not target:
            self._send(chat_id=chat_id, text="❌ Пользователь не найден.")
            return
        
        # Create the subscription row, then run the shared paid-tier
        # grant: status flip, quota floor, subscription_expiry, panel
        # expiry/enable/quota — same semantics as a Stars payment. 30 days
        # from the paid-until date while it is still ahead (UTC), as a
        # Stars payment counts: from now by the server's clock, a payer
        # who renewed early lost the days they had.
        from bot.services.billing import extended_paid_until, grant_paid_access
        end_dt = extended_paid_until(target, 30)
        end_date = end_dt.isoformat()
        self.db.create_subscription(
            target.chat_id,
            plan_type='monthly',
            end_date=end_date
        )

        xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
        grant = grant_paid_access(
            self.db, self.config, xui, target.chat_id, end_dt,
            plan_type='monthly',
        )
        if grant.get('panel_ok') is False:
            self.bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ x-ui sync failed for {target.chat_id} — "
                     f"проверь клиента в панели.",
            )

        notifier = NotificationService(self.bot, self.db, self.config)
        lang = target.lang or 'ru'
        notifier.notify_payment_approved(target.chat_id, lang)
        
        username = user_label(target, html=False)
        self.bot.send_message(
            chat_id=chat_id,
            text=f"✅ Оплата {username} подтверждена. Подписка до {end_date[:10]}."
        )

    def show_active_users(self, chat_id: str, args: list) -> None:
        """Show active users."""
        self._show_users_list_internal(chat_id, filter_active=True)

    def show_all_users(self, chat_id: str, args: list) -> None:
        """Show all users."""
        self._show_users_list_internal(chat_id, filter_active=False)

    def _show_users_list_internal(self, chat_id: str, filter_active: bool = True):
        """Internal method to show users list."""
        users = self.db.get_all_users()
        
        if filter_active:
            users = [u for u in users if u.status in ('demo', 'paid')]
            title = f"Активные пользователи ({len(users)})"
        else:
            title = f"Все пользователи ({len(users)})"
        
        if not users:
            self._send(chat_id=chat_id, text=f"📭 {title}: нет записей.")
            return
        
        text = f"👥 <b>{title}</b>\n\n"
        
        for user in users[:50]:  # Limit to 50 users
            username = user_label(
                user, fallback=f"ID:{(user.chat_id or '?')[:8]}")
            status_emoji = {
                'demo': '🎁',
                'paid': '💎',
                'pending_demo': '⏳',
                'rejected': '🔄',
                'banned': '🚫',
                'new': '🆕'
            }.get(user.status, '❓')
            
            text += f"{status_emoji} {username} — {user.status}\n"
        
        if len(users) > 50:
            text += f"\n... и ещё {len(users) - 50} пользователей"
        
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')
