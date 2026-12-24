"""User callback handlers."""

import asyncio
import html
import logging
import threading
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Optional

from bot.config import Platform, UserState, BYTES_PER_GB
from bot.core.state_machine import StateMachine
from bot.handlers.callbacks.base import BaseCallbackHandler
from bot.services.billing import readd_client, tier_client_values
from bot.services.lockdown import (
    apply_lockdown_order, front_evidence_enabled, fronted_passes, is_lockdown_active,
    load_lockdown_order,
)
from bot.services import exit_direct, probe_rules as _probe_rules, units
from bot.services.notifications import NotificationService
from bot.services.vpn import VPNService
from bot.services.account_verification import AccountVerificationService
from bot.utils.exceptions import VPNBotError
from bot.utils.keyboards import KNOWN_PLATFORMS, device_row

if TYPE_CHECKING:
    from bot.core.bot import Bot
    from bot.core.database import Database
    from bot.config import Settings

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _parse_utc(value) -> Optional[datetime]:
    """Naive-UTC datetime from either DB spelling — '2026-09-30 15:20:28'
    (CURRENT_TIMESTAMP) or '2026-09-30T15:30:56.040972' (isoformat());
    None when missing or unparseable."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _ago(when: datetime, now: datetime) -> str:
    """'3 мин назад' — read next to the message's own time, so relative."""
    secs = max(0.0, (now - when).total_seconds())
    if secs < 60:
        return 'только что'
    mins = int(secs // 60)
    if mins < 60:
        return f'{mins} мин назад'
    hours = mins // 60
    if hours < 48:
        return f'{hours} ч назад'
    return f'{hours // 24} дн назад'


def _stamp(when: datetime, now: datetime) -> str:
    """'15:27 UTC' today, '26.09 08:18 UTC' otherwise — for matching logs."""
    if when.date() == now.date():
        return f'{when:%H:%M} UTC'
    return f'{when:%d.%m %H:%M} UTC'


def _db_ts(when: Optional[datetime]) -> Optional[str]:
    return when.strftime('%Y-%m-%d %H:%M:%S') if when else None


class DemoRequestHandler(BaseCallbackHandler):
    """The demo request. At /start the user presses their device
    (``request_demo:<platform>``, AGENTS.md §72): the platform is stored
    with the request, and an approval, automatic or the admin's, sends the
    key right away (``proceed_after_approval``). A plain ``request_demo``
    (old messages, «🔄 Повторить заявку») asks for the device after the
    approval."""

    CALLBACK_DATA = 'request_demo'
    CALLBACK_PATTERN = 'request_demo:'

    # Rate limiting storage: chat_id -> last_request_timestamp
    _demo_request_times: dict = {}
    DEMO_RATE_LIMIT_SECONDS = 60  # 1 minute between demo requests

    def can_handle(self, callback_data: str) -> bool:
        return (callback_data == self.CALLBACK_DATA
                or callback_data.startswith(self.CALLBACK_PATTERN))

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process demo request."""
        data = kwargs.get('data', '') or ''
        platform = (data.split(':', 1)[1]
                    if data.startswith(self.CALLBACK_PATTERN) else None)
        if platform is not None and platform not in KNOWN_PLATFORMS:
            logger.warning(f"request_demo: unknown platform {platform!r}")
            platform = None

        user = self.db.get_user(chat_id)
        if not self._check_rate_limit(chat_id, getattr(user, 'lang', None)):
            return

        if not user:
            user = self._get_or_create_user(update)

        if not self._can_request_demo(user):
            self._notify_already_requested(chat_id, user)
            return

        if platform:
            user.platform = platform
            self.db.save_user(user)

        from_user = (update.get('callback_query') or {}).get('from') or {}
        self._process_demo_request(chat_id, user, from_user)

    def _check_rate_limit(self, chat_id: str, lang=None) -> bool:
        """Check and update rate limit for demo requests."""
        import time
        current_time = time.time()

        # Cleanup old entries to prevent memory leak (H-04 fix)
        cleanup_threshold = self.DEMO_RATE_LIMIT_SECONDS * 2
        DemoRequestHandler._demo_request_times = {
            k: v for k, v in DemoRequestHandler._demo_request_times.items()
            if current_time - v < cleanup_threshold
        }

        last_request = DemoRequestHandler._demo_request_times.get(chat_id, 0)
        time_since_last = current_time - last_request

        if time_since_last < self.DEMO_RATE_LIMIT_SECONDS:
            remaining = int(self.DEMO_RATE_LIMIT_SECONDS - time_since_last)
            self.bot.send_message(
                chat_id=chat_id,
                text=(f"⏳ Please wait {remaining} seconds before requesting demo again."
                      if lang == 'en' else
                      f"⏳ Заявка уже принята. Повторить можно через {remaining} с.")
            )
            return False

        DemoRequestHandler._demo_request_times[chat_id] = current_time
        return True

    def _can_request_demo(self, user) -> bool:
        """Check if user can request demo."""
        if not user:
            return False
        if user.status == UserState.REJECTED.value:
            if user.reject_count >= self.config.MAX_REJECT_RETRIES:
                return False  # Rate limited
            return True
        return user.status in [UserState.NEW.value]

    def _notify_already_requested(self, chat_id: str, user=None) -> None:
        """A demo button that cannot start a request: a key holder gets the
        menu, an approved user the device row, a banned or a rejected user
        with no retries left their status, a waiting one that it waits."""
        lang = getattr(user, 'lang', None) or 'ru'
        status = getattr(user, 'status', None)
        notifier = NotificationService(self.bot, self.db, self.config)
        if status in KEY_STATUSES:
            notifier.notify_main_menu(chat_id, lang, user=user)
            return
        if status == UserState.PLATFORM_SELECT.value:
            notifier.notify_approved(chat_id, lang)
            return
        if status == UserState.BANNED.value:
            notifier.notify_banned(chat_id, lang)
            return
        if status == UserState.REJECTED.value:
            notifier.notify_rejected_can_retry(chat_id, user)
            return
        self.bot.send_message(
            chat_id=chat_id,
            text=("⏳ You already have a pending request." if lang == 'en' else
                  "⏳ Заявка уже отправлена — ждём одобрения.")
        )

    def _process_demo_request(self, chat_id: str, user,
                              from_user: dict = None) -> None:
        """Process the demo request with account verification.

        Routing rule (added 2026-06):
          • Account verification check (username OR photos OR bio) → auto-approve.
            This catches real users while filtering out bots/throwaways.
            Auto-approving cuts the NEW → DEMO time to seconds.
          • No signals detected → manual flow (PENDING_DEMO + admin approve/reject).

        Either way we transition NEW/REJECTED → PENDING_DEMO first
        so the state machine sees a clean PENDING_DEMO → PLATFORM_SELECT
        edge (the only edge it allows out of PENDING_DEMO).
        """
        sm = StateMachine(self.db)
        notifier = NotificationService(self.bot, self.db, self.config)
        verifier = AccountVerificationService(self.bot)

        if user.status in (UserState.NEW.value, UserState.REJECTED.value):
            sm.transition(chat_id, UserState.PENDING_DEMO)

        # Run account verification
        verification = verifier.verify_account(chat_id, from_user=from_user)

        if verification.is_realistic:
            # Auto-approve: account looks real
            sm.transition(chat_id, UserState.PLATFORM_SELECT)
            proceed_after_approval(self.bot, self.db, self.config, chat_id, user.lang)

            # Log the auto-approval with signals
            try:
                self.db.log_admin_action(
                    'auto', 'auto_approve_demo', str(chat_id),
                    f"signals={','.join(verification.signals)}",
                )
            except Exception:
                pass

            logger.info(
                f"Demo auto-approved for {chat_id} "
                f"(signals: {verification.signals}, confidence: {verification.confidence})"
            )
            return

        # Manual approval needed
        notifier.notify_pending(chat_id, user.lang)
        notifier.notify_new_request(user)

        logger.info(
            f"Demo requested by {chat_id} (no verification signals — manual approval)"
        )


# Statuses that hold a key (the key card, the menu).
KEY_STATUSES = (UserState.DEMO.value, UserState.PAID.value, UserState.SUPPORT_TOPIC.value)


def issue_key(bot, db, config, chat_id) -> None:
    """Create (or restore) the key and send the key card: what «🔑 Получить
    ключ» did, now right after the device is known."""
    handler = GetKeyHandler(bot, db, config)
    handler._run_async(handler._async_handle_get_key, str(chat_id))


def proceed_after_approval(bot, db, config, chat_id, lang=None) -> None:
    """After a demo approval (automatic, the admin's button or /approve):
    a user who named the device with the request gets the key now; anyone
    else is asked for it, and the key follows the tap (PlatformSelectHandler).
    The caller has moved the user to PLATFORM_SELECT."""
    user = db.get_user(chat_id)
    lang = (getattr(user, 'lang', None) if user else None) or lang or 'ru'
    if user is not None and getattr(user, 'platform', None) in KNOWN_PLATFORMS:
        if getattr(user, 'status', None) == UserState.PLATFORM_SELECT.value:
            StateMachine(db).transition(chat_id, UserState.DEMO)
        issue_key(bot, db, config, chat_id)
        return
    NotificationService(bot, db, config).notify_approved(chat_id, lang)


class PlatformSelectHandler(BaseCallbackHandler):
    """``platform:<p>``: the device row after an approval that came without
    a device (``notify_approved``), the reminder, and old messages. The
    platform is stored and the key comes right away (AGENTS.md §72): there
    is no «🔑 Получить ключ» step any more. A key holder gets the card in
    the new device's form."""

    CALLBACK_PATTERN = 'platform:'

    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process platform selection."""
        data = kwargs.get('data', '')
        parts = data.split(':')

        if len(parts) < 2 or not parts[1]:
            logger.warning(f"Invalid platform callback data: {data}")
            return

        self._process_platform_selection(chat_id, parts[1])

    def _process_platform_selection(self, chat_id: str, platform: str) -> None:
        """Store the platform, finish the approval, issue the key."""
        user = self.db.get_user(chat_id)
        if not user:
            return

        user.platform = platform if platform in KNOWN_PLATFORMS else Platform.OTHER.value
        self.db.save_user(user)

        if user.status == UserState.PLATFORM_SELECT.value:
            StateMachine(self.db).transition(chat_id, UserState.DEMO)
        issue_key(self.bot, self.db, self.config, chat_id)

        logger.info(f"User {chat_id} selected platform {user.platform}")


def clash_mi_text(url: str, lang: str, with_button: bool = True,
                  button: Optional[str] = None) -> str:
    """The iPhone steps: Clash Mi, the one iPhone app we name (AGENTS.md
    §69). It reads only the Clash profile. ``with_button``: the message
    carries a button (``button``, the key card's «📲 Подключить» by
    default) whose page adds the profile with the app's own patch switched
    off; the hand-pasted link keeps the app's default. Labels are Clash Mi's
    own (its ru / en translations). Shared by the key card and the iPhone
    message (scripts/ios_clash_mi_notify.py)."""
    from bot.services.neko_client import CLASH_MI_URL, connect_button_label
    clash = html.escape(f'{url}?format=clash')
    button = button or connect_button_label(lang)
    if lang == 'en':
        add = (f"2. Tap «{button}» below, then «Add subscription» on the page: "
               "Clash Mi opens with our profile — tap «Save».\n"
               if with_button else
               "2. Copy the link below. In Clash Mi: <b>My Profiles → + → "
               "Import From Clipboard → Save</b>.\n")
        return (
            f"1. Install <b>Clash Mi</b> from the App Store, it is free: {CLASH_MI_URL}\n"
            + add +
            "3. Turn the VPN on in Clash Mi.\n\n"
            + ("By hand: copy the link\n" if with_button else "The link:\n")
            + f"<code>{clash}</code>"
            + ("\nIn Clash Mi: <b>My Profiles → + → Import From Clipboard → "
               "Save</b>." if with_button else "")
        )
    add = (f"2. Нажми «{button}» ниже, на странице — «Добавить подписку»: "
           "Clash Mi откроется с нашим профилем, нажми «Сохранить».\n"
           if with_button else
           "2. Скопируй ссылку ниже. В Clash Mi: <b>Профили → + → Импорт из "
           "буфера обмена → Сохранить</b>.\n")
    return (
        f"1. Установи <b>Clash Mi</b> из App Store, он бесплатный: {CLASH_MI_URL}\n"
        + add +
        "3. Включи VPN в Clash Mi.\n\n"
        + ("Вручную: скопируй ссылку\n" if with_button else "Ссылка:\n")
        + f"<code>{clash}</code>"
        + ("\nВ Clash Mi: <b>Профили → + → Импорт из буфера обмена → "
           "Сохранить</b>." if with_button else "")
    )


def connect_steps(url: str, lang: str, platform: str, with_button: bool = True) -> str:
    """How to connect, for the user's device (AGENTS.md §72): Android —
    NekoVPN, which adds the subscription itself; iPhone — Clash Mi
    (``clash_mi_text``); anything else is a computer — NekoVPN for Windows
    (§84), with FlClash named for macOS and Linux, since the device row has
    one «💻 Компьютер». A row that still says macos or linux gets FlClash
    alone. Every device takes the one Clash profile (``?format=clash``); the
    steps name the card's «📲 Подключить»."""
    if platform == 'ios':
        return clash_mi_text(url, lang, with_button)
    from bot.config.constants import FLCLASH_DOWNLOAD_URL
    from bot.services.neko_client import connect_button_label
    clash = html.escape(f'{url}?format=clash')
    button = connect_button_label(lang)
    en = lang == 'en'
    if platform == 'android':
        if with_button:
            return ((f"1. Tap «{button}» below: NekoVPN opens and adds the "
                     "subscription itself. No app yet? The page offers the download.\n"
                     "2. Turn the VPN on in NekoVPN.\n\n"
                     "By hand: copy the link and add it in the app as a subscription "
                     f"(NekoVPN or FlClash):\n<code>{clash}</code>") if en else
                    (f"1. Нажми «{button}» ниже: NekoVPN откроется и сам добавит "
                     "подписку. Приложения ещё нет — страница предложит его скачать.\n"
                     "2. Включи VPN в NekoVPN.\n\n"
                     "Вручную: скопируй ссылку и добавь её в приложении как подписку "
                     f"(NekoVPN или FlClash):\n<code>{clash}</code>"))
        return (("1. Copy the link below and add it in NekoVPN as a subscription.\n"
                 f"2. Turn the VPN on.\n\n<code>{clash}</code>") if en else
                ("1. Скопируй ссылку ниже и добавь её в NekoVPN как подписку.\n"
                 f"2. Включи VPN.\n\n<code>{clash}</code>"))
    if platform not in ('macos', 'linux'):
        paste = ('NekoVPN: «Paste the link»; FlClash: <b>Profiles → + → URL</b>' if en else
                 'NekoVPN: «Вставить ссылку»; FlClash: <b>Профили → + → URL</b>')
        if with_button:
            return ((f"1. Tap «{button}» below and download NekoVPN for Windows on the "
                     "page (for macOS and Linux it has FlClash).\n"
                     "2. Install and start the app. Windows warns that the publisher is "
                     "unknown: «More info» → «Run anyway».\n"
                     "3. Go back to the page and press «Add subscription», then turn the "
                     "VPN on in the app.\n\n"
                     "By hand: copy the link and add it in the app as a subscription "
                     f"({paste}):\n<code>{clash}</code>") if en else
                    (f"1. Нажми «{button}» ниже и скачай на странице NekoVPN для Windows "
                     "(для macOS и Linux там FlClash).\n"
                     "2. Установи и запусти приложение. Windows предупредит, что издатель "
                     "неизвестен: «Подробнее» → «Выполнить в любом случае».\n"
                     "3. Вернись на страницу и нажми «Добавить подписку», потом включи VPN "
                     "в приложении.\n\n"
                     "Вручную: скопируй ссылку и добавь её в приложении как подписку "
                     f"({paste}):\n<code>{clash}</code>"))
        from bot.services.neko_client import RELEASES_URL
        return ((f"1. Install NekoVPN for Windows: {RELEASES_URL}\n"
                 f"For macOS and Linux, FlClash: {FLCLASH_DOWNLOAD_URL}\n"
                 f"2. Copy the link below and add it in the app as a subscription ({paste}).\n"
                 f"3. Turn the VPN on.\n\n<code>{clash}</code>") if en else
                (f"1. Установи NekoVPN для Windows: {RELEASES_URL}\n"
                 f"Для macOS и Linux — FlClash: {FLCLASH_DOWNLOAD_URL}\n"
                 f"2. Скопируй ссылку ниже и добавь её в приложении как подписку ({paste}).\n"
                 f"3. Включи VPN.\n\n<code>{clash}</code>"))
    paste = ('<b>Profiles → + → URL</b> → paste the link' if en else
             '<b>Профили → + → URL</b> → вставь ссылку')
    if with_button:
        return ((f"1. Tap «{button}» below: download FlClash on the page, then tap "
                 "«Add subscription».\n"
                 "2. Turn the VPN on in FlClash.\n\n"
                 f"By hand: FlClash from its official site {FLCLASH_DOWNLOAD_URL}, "
                 f"then {paste}:\n<code>{clash}</code>") if en else
                (f"1. Нажми «{button}» ниже: на странице скачай FlClash и нажми "
                 "«Добавить подписку».\n"
                 "2. Включи VPN в FlClash.\n\n"
                 f"Вручную: FlClash с официального сайта {FLCLASH_DOWNLOAD_URL}, "
                 f"затем {paste}:\n<code>{clash}</code>"))
    return ((f"1. Install FlClash from its official site: {FLCLASH_DOWNLOAD_URL}\n"
             f"2. In FlClash: {paste}:\n<code>{clash}</code>\n"
             "3. Turn the VPN on in FlClash.") if en else
            (f"1. Установи FlClash с официального сайта: {FLCLASH_DOWNLOAD_URL}\n"
             f"2. В FlClash: {paste}:\n<code>{clash}</code>\n"
             "3. Включи VPN в FlClash."))


def build_key_delivery_message(user, config, db=None) -> tuple:
    """(text, keyboard) of the key card: one card for «🔑 Мой ключ», /mykey,
    /sub, the first issuance and a device switch (AGENTS.md §72).

    The steps follow the device (``connect_steps``): NekoVPN on Android and
    Windows (§84), Clash Mi on iPhone (§69), FlClash on macOS and Linux, all
    on the Clash profile. Buttons: «📲 Подключить» (``neko_client.connect_button_row``:
    NekoVPN's /open on Android, the app page elsewhere), «✉️ Ключ на почту
    · 📱 Другое устройство», and with ``db`` a payer's «🇷🇺 RU-зона» last.
    No «🆘 Не работает» (the owner, 2026-12-01): that report is the NekoVPN
    app's SOS button (§41), and /sos for everyone else; the old cards'
    buttons still answer (``MyKeyAnswerHandler``). ``(None, None)`` when
    the bot knows no public address, so the caller can degrade.
    """
    from bot.services.neko_client import connect_button_row
    from bot.services.subscription import SubscriptionService
    url = SubscriptionService(config).build_subscription_url(user)
    if not url:
        return None, None
    en = getattr(user, 'lang', None) == 'en'
    lang = 'en' if en else 'ru'
    platform = getattr(user, 'platform', None) or ''
    connect_row = connect_button_row(config, user)

    text = (("✅ <b>Your VPN is ready</b>\n\n" if en else "✅ <b>Твой VPN готов</b>\n\n")
            + connect_steps(url, lang, platform, with_button=bool(connect_row)) + "\n\n"
            + ("💡 The subscription refreshes itself: nothing to re-import." if en else
               "💡 Подписка сама обновляется — переимпортировать ничего не надо."))
    if (getattr(user, 'status', '') or '') == 'demo':
        from bot.services.demo_tiers import demo_terms
        text += "\n\n" + demo_terms(config, lang, ios=platform == 'ios',
                                     neko=platform not in ('ios', 'macos', 'linux'))

    rows = [connect_row] if connect_row else []
    rows.append([
        {'text': '✉️ Email me the key' if en else '✉️ Ключ на почту',
         'callback_data': 'email_key'},
        {'text': '📱 Another device' if en else '📱 Другое устройство',
         'callback_data': 'setplat'},
    ])
    if db is not None:
        from bot.services.ru_exit import ru_zone_button_row
        ru_row = ru_zone_button_row(db, user)
        if ru_row:
            rows.append(ru_row)
    return text, {'inline_keyboard': rows}


class GetKeyHandler(BaseCallbackHandler):
    """Handle get key callback."""

    CALLBACK_DATA_EXACT = ['generate_key', 'my_key']
    CALLBACK_PATTERN = 'get_key:'

    # Retry parameters for X-UI sync. Class-level so tests can monkeypatch.
    SYNC_TIMEOUT_SEC: float = 15.0
    SYNC_MAX_ATTEMPTS: int = 3
    SYNC_BASE_BACKOFF_SEC: float = 2.0

    # Tracks chat_ids currently being processed so a double-tap on the button
    # doesn't trigger two parallel create_new_key flows (which used to create
    # two clients in X-UI for the same user). threading.Lock survives across
    # the fresh event loops _run_async may spin up via asyncio.run().
    _inflight_chat_ids: set = set()
    _inflight_guard = threading.Lock()

    def can_handle(self, callback_data: str) -> bool:
        if callback_data in self.CALLBACK_DATA_EXACT:
            return True
        return callback_data.startswith(self.CALLBACK_PATTERN)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process get key request."""
        data = kwargs.get('data', '')

        # Extract target_id from callback data or use current chat_id
        if data.startswith('get_key:'):
            parts = data.split(':')
            target_id = parts[1] if len(parts) > 1 and parts[1] else chat_id
        else:
            target_id = chat_id

        # IDOR protection: users can only get their own key; admins can get any
        if str(user_id) != str(target_id) and not self._is_admin(user_id):
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ You can only retrieve your own VPN key."
            )
            logger.warning(f"IDOR attempt in get_key: user {user_id} tried to get key for {target_id}")
            return

        self._run_async(self._async_handle_get_key, target_id)

    async def _async_handle_get_key(self, chat_id: str) -> None:
        """Async handler for key generation."""
        if not self._claim_inflight(chat_id):
            logger.info(f"Key request for {chat_id} already in progress, ignoring duplicate")
            self.bot.send_message(
                chat_id=chat_id,
                text="⏳ Запрос уже обрабатывается, подождите..."
            )
            return
        try:
            await self._process_key_request(chat_id)
        except VPNBotError as e:
            logger.warning(f"VPN generation failed for {chat_id}: {e.message}")
            self.bot.send_message(chat_id=chat_id, text=e.user_message)
        except Exception as e:
            logger.exception(f"Unexpected error generating key for {chat_id}: {e}")
            self.bot.send_message(
                chat_id=chat_id,
                text="⚠️ Произошла ошибка при генерации ключа. Попробуйте позже."
            )
        finally:
            self._release_inflight(chat_id)

    @classmethod
    def _claim_inflight(cls, chat_id: str) -> bool:
        with cls._inflight_guard:
            if chat_id in cls._inflight_chat_ids:
                return False
            cls._inflight_chat_ids.add(chat_id)
            return True

    @classmethod
    def _release_inflight(cls, chat_id: str) -> None:
        with cls._inflight_guard:
            cls._inflight_chat_ids.discard(chat_id)

    # Only users that already went through approval + platform pick are
    # allowed to receive a key. Without this gate a rejected/banned/new user
    # who still has a non-null uuid in the DB (e.g. they were rejected but
    # the cleanup didn't run on an older bot version) can press "Получить
    # ключ" and pull their old key back out.
    _KEY_ALLOWED_STATUSES = frozenset({
        UserState.DEMO.value,
        UserState.PAID.value,
        UserState.SUPPORT_TOPIC.value,
    })

    async def _process_key_request(self, chat_id: str) -> None:
        """Process key generation request."""
        user = self.validator.validate_user_exists(chat_id)

        if user.status not in self._KEY_ALLOWED_STATUSES:
            logger.warning(
                f"GetKey blocked for {chat_id}: status={user.status!r} not in allowed set"
            )
            self.bot.send_message(
                chat_id=chat_id,
                text=(
                    "⚠️ Для получения ключа нужно пройти одобрение и выбрать платформу. "
                    "Нажмите /start чтобы продолжить."
                ),
            )
            return

        if not user.uuid:
            await self._create_new_key(chat_id, user)
        elif not await self._resync_existing_key(chat_id, user):
            return

        await self._send_key_to_user(chat_id, user)

    async def _create_new_key(self, chat_id: str, user) -> None:
        """Create new VPN key for user.

        Order matters: X-UI sync must succeed before persisting uuid/email
        to the bot DB. If sync fails we raise without saving — the user
        keeps no orphan UUID pointing at a client that doesn't exist in
        X-UI, so the next request starts fresh instead of resyncing a
        ghost identifier.
        """
        # A new key starts on the other-clients allowance; the NekoVPN
        # app's first profile fetch raises it (demo_tiers).
        from bot.services.demo_tiers import demo_traffic_gb
        demo_gb = demo_traffic_gb(self.config, in_app=False)
        vpn = VPNService(self.config)
        client = vpn.create_client_config(
            chat_id=chat_id,
            username=user.username,
            traffic_gb=demo_gb,
            comment=getattr(user, 'contact_email', None) or ''
        )
        # DEMO_DAYS, and past the next monthly renewal: the days alone ran
        # out on the 31st for a key granted on the 1st of a 31-day month.
        from bot.services.monthly_renewal import demo_days, demo_grant_expiry_ms
        client['expiryTime'] = demo_grant_expiry_ms(demo_days(self.config))

        from bot.services.billing import demo_limit_ip
        client['limitIp'] = user.limit_ip = demo_limit_ip(user, self.config)
        user.uuid = client['id']
        user.email = client['email']
        user.quota_gb = float(demo_gb)

        await self._sync_to_xui(chat_id, client)
        self.db.save_user(user)

    async def _resync_existing_key(self, chat_id: str, user) -> bool:
        """Put an existing key back on the panel if the panel lost it.
        False when the key stays off: no key card then.

        A client the panel still has is left alone. «🔑 Мой ключ» on the
        main menu lands here, and on the relational panel a re-add is
        delete + re-add, which zeroes the key's traffic.

        A lost client (3x-ui detaches long-expired ones) comes back under
        its uuid with its tier's values (``billing.tier_client_values``):
        a payer's quota, paid-until date and address limit, or a demo
        key. A lapsed payer gets nothing back and is pointed at /buy; a
        payment re-adds the key itself (``grant_paid_access``).

        One attempt, unlike ``_sync_to_xui``: after an add that went
        through but lost its answer, a retry would be delete + re-add."""
        xui = self.bot.services.get('xui')
        if xui and await asyncio.to_thread(xui.client_attached_sync, user.email):
            return True
        values = tier_client_values(user, self.config)
        if values is None:
            self._send_lapsed_notice(chat_id, user)
            return False
        if not xui:
            raise VPNBotError(
                "X-UI service unavailable",
                user_message="⚠️ Сервис VPN временно недоступен. Попробуйте позже."
            )
        try:
            ok = await asyncio.to_thread(
                readd_client, xui, self.config, user, values)
        except Exception as e:
            logger.warning(f"Re-add of the lost key of {chat_id} failed: {e}")
            ok = False
        if not ok:
            raise VPNBotError(
                f"Re-add of the lost key of {chat_id} failed",
                user_message="⚠️ Не удалось восстановить VPN-ключ. Попробуйте через минуту."
            )
        logger.info(
            f"Lost key of {chat_id} re-added: {values['totalGB'] // BYTES_PER_GB} GB, "
            f"expiry {values['expiryTime']}, {values['limitIp']} addresses"
        )
        return True

    def _send_lapsed_notice(self, chat_id: str, user) -> None:
        """A lapsed payer's «🔑 Мой ключ»: when the subscription ended and
        how to renew it. A payment brings the same key back, with the
        uuid the user's apps already hold."""
        until = _parse_utc(getattr(user, 'subscription_expiry', None))
        day = until.strftime('%d.%m.%Y') if until else ''
        if (getattr(user, 'lang', None) or 'ru') == 'en':
            text = (
                f"⌛ Your paid subscription ended{' on ' + day if day else ''}, "
                "so the key is off.\n"
                "Renew it with /buy: the same key works again after "
                "payment, nothing to reinstall."
            )
            button = '💳 Renew subscription'
        else:
            text = (
                f"⌛ Платная подписка закончилась{' ' + day if day else ''}, "
                "ключ выключен.\n"
                "Продлить — /buy: после оплаты заработает этот же ключ, "
                "переустанавливать ничего не нужно."
            )
            button = '💳 Продлить подписку'
        self.bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_markup={'inline_keyboard': [
                [{'text': button, 'callback_data': 'buy_menu'}],
            ]},
        )

    async def _sync_to_xui(self, chat_id: str, client_config: dict) -> None:
        """Sync client config to X-UI with bounded retries.

        Transient X-UI failures (502/timeout/socket errors) used to surface
        as a one-shot "couldn't create key" error to the user. We retry up
        to SYNC_MAX_ATTEMPTS with exponential backoff before giving up.
        """
        xui = self.bot.services.get('xui')
        if not xui:
            raise VPNBotError(
                "X-UI service unavailable",
                user_message="⚠️ Сервис VPN временно недоступен. Попробуйте позже."
            )

        last_error = "sync_user returned False"
        for attempt in range(1, self.SYNC_MAX_ATTEMPTS + 1):
            try:
                success = await asyncio.wait_for(
                    xui.sync_user(chat_id, client_config),
                    timeout=self.SYNC_TIMEOUT_SEC,
                )
                if success:
                    if attempt > 1:
                        logger.info(f"X-UI sync for {chat_id} succeeded on attempt {attempt}")
                    return
                logger.warning(f"X-UI sync for {chat_id} attempt {attempt}/{self.SYNC_MAX_ATTEMPTS}: returned False")
            except asyncio.TimeoutError:
                last_error = f"timeout after {self.SYNC_TIMEOUT_SEC}s"
                logger.warning(f"X-UI sync for {chat_id} attempt {attempt}/{self.SYNC_MAX_ATTEMPTS}: {last_error}")
            except Exception as e:
                last_error = f"{type(e).__name__}: {e}"
                logger.warning(f"X-UI sync for {chat_id} attempt {attempt}/{self.SYNC_MAX_ATTEMPTS}: {last_error}")

            if attempt < self.SYNC_MAX_ATTEMPTS:
                await asyncio.sleep(self.SYNC_BASE_BACKOFF_SEC * (2 ** (attempt - 1)))

        raise VPNBotError(
            f"Failed to sync user {chat_id} to X-UI after {self.SYNC_MAX_ATTEMPTS} attempts: {last_error}",
            user_message="⚠️ Не удалось создать VPN-ключ. Попробуйте через минуту."
        )

    async def _send_key_to_user(self, chat_id: str, user) -> None:
        """First-time delivery — hand the user their subscription URL.

        Post-round-robin onboarding: one URL, one paste, urltest does
        the rest. Message body/keyboard live in build_key_delivery_message
        (shared with SetPlatformHandler so a platform switch re-renders
        the exact same card).
        """
        if not user.uuid or not user.email:
            logger.error(
                f"Refusing to send key for {chat_id}: incomplete profile "
                f"(uuid={user.uuid!r} email={user.email!r})"
            )
            lang = (user.lang or 'ru')
            text = ("⚠️ Профиль повреждён. Напишите в поддержку." if lang == 'ru'
                    else "⚠️ Profile is corrupted. Contact support.")
            self.bot.send_message(chat_id=chat_id, text=text)
            return

        text, keyboard = build_key_delivery_message(user, self.config, db=self.db)
        if text is None:
            # No public URL — degrade gracefully to a single CDN
            # raw key so onboarding doesn't completely fail.
            logger.error(f"no public URL (SUB_PUBLIC_URL / WEBAPP_URL), no sub URL for {chat_id}")
            vpn = VPNService(self.config)
            fallback = vpn.generate_vless_ws_link(user.uuid, user.email)
            if not fallback:
                msg = ("⚠️ Сервис не настроен — напишите в поддержку."
                       if (user.lang or 'ru') == 'ru'
                       else "⚠️ Service not configured — contact support.")
                self.bot.send_message(chat_id=chat_id, text=msg)
                return
            self.bot.send_message(
                chat_id=chat_id,
                text=f"<code>{fallback}</code>",
                parse_mode='HTML',
            )
            logger.info(f"Sent fallback raw key to {chat_id}")
            return
        self.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML',
            reply_markup=keyboard, disable_web_page_preview=True,
        )
        logger.info(f"Sent first-time sub URL to {chat_id}")


class SetPlatformHandler(BaseCallbackHandler):
    """«📱 Другое устройство» on the key card (the user switched devices).

    ``setplat`` asks for the device (the device row, AGENTS.md §72);
    ``setplat:<platform>`` stores it and re-renders the key card for that
    device (iPhone → Clash Mi, Android and a computer → NekoVPN, with FlClash
    for macOS and Linux).
    Unlike the onboarding PlatformSelectHandler this must NOT touch the
    state machine — a paid user re-picking a platform is not a demo
    transition.
    """

    CALLBACK_DATA = 'setplat'
    CALLBACK_PATTERN = 'setplat:'
    ALLOWED = KNOWN_PLATFORMS
    KEY_STATUSES = ('demo', 'paid', 'support_topic')

    def can_handle(self, callback_data: str) -> bool:
        return (callback_data == self.CALLBACK_DATA
                or callback_data.startswith(self.CALLBACK_PATTERN))

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        data = kwargs.get('data', '')
        platform = data.split(':', 1)[1] if ':' in data else None
        if platform is not None and platform not in self.ALLOWED:
            logger.warning(f'setplat: unknown platform {platform!r}')
            return

        user = self.db.get_user(chat_id)
        lang = (getattr(user, 'lang', None) or 'ru') if user else 'ru'
        if (
            not user or user.status not in self.KEY_STATUSES
            or not user.uuid or not user.email
        ):
            self.bot.send_message(
                chat_id=chat_id,
                text="⚠️ Сначала получите ключ — /start" if lang == 'ru'
                     else "⚠️ Get a key first — /start",
            )
            return

        if platform is None:
            self.bot.send_message(
                chat_id=chat_id,
                text=("📱 <b>Which device will you connect?</b>\n"
                      "The subscription stays the same: I'll send the steps for that device."
                      if lang == 'en' else
                      "📱 <b>Где будешь подключаться?</b>\n"
                      "Подписка та же — пришлю инструкцию под устройство."),
                parse_mode='HTML',
                reply_markup={'inline_keyboard': [device_row('setplat', lang)]},
            )
            return

        user.platform = platform
        self.db.save_user(user)
        logger.info(f'User {chat_id} re-selected platform → {platform}')

        text, keyboard = build_key_delivery_message(user, self.config, db=self.db)
        self.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML',
            reply_markup=keyboard, disable_web_page_preview=True,
        )


class RuZoneHandler(BaseCallbackHandler):
    """"🇷🇺 RU-зона" — Russian sites from abroad, for paid users
    (``bot/services/ru_exit.py``). Sends the FlClash profile link: RU
    sites via entry's Russian address, everything else direct.

    The button is rendered only for users ``ru_exit.is_eligible`` lets
    in. A key holder outside the rule (a stale button after the
    subscription lapsed, crafted callback data) is pointed at /buy;
    anyone else gets a neutral refusal. The link is a credential, so it
    goes only to the owner's own private chat.
    """

    CALLBACK_DATA = 'ru_zone'   # == ru_exit.RU_ZONE_CALLBACK
    KEY_STATUSES = ('demo', 'paid', 'support_topic')

    def can_handle(self, callback_data: str) -> bool:
        return callback_data == self.CALLBACK_DATA

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        from bot.config.constants import FLCLASH_DOWNLOAD_URL
        from bot.services.ru_exit import (
            abroad_profile_url, is_eligible, ru_exit_for,
        )
        if str(user_id) != str(chat_id):
            return
        user = self.db.get_user(chat_id)
        lang = (getattr(user, 'lang', None) or 'ru') if user else 'ru'
        has_key = bool(user and user.status in self.KEY_STATUSES
                       and getattr(user, 'uuid', None))
        link = None
        if has_key and ru_exit_for(self.db, user):
            link = abroad_profile_url(self.config, user)
        if not link:
            if has_key and not is_eligible(user):
                text = ("🇷🇺 RU zone (Russian sites from abroad) comes with "
                        "the paid subscription: /buy" if lang == 'en' else
                        "🇷🇺 RU-зона (российские сайты из-за границы) входит "
                        "в платную подписку: /buy")
            else:
                text = ("⚠️ Not available right now." if lang == 'en'
                        else "⚠️ Сейчас недоступно.")
            self.bot.send_message(chat_id=chat_id, text=text)
            return

        code = html.escape(link)
        if lang == 'en':
            text = (
                "🇷🇺 <b>RU zone</b> — for trips abroad\n\n"
                "Russian sites (banks, Gosuslugi, VK, Yandex) go through "
                "Russia, everything else goes direct, without VPN.\n\n"
                "1. Install FlClash — button below (Android, Windows, "
                "macOS; there is no iPhone version).\n"
                "2. FlClash → Profiles → <b>+</b> → URL → paste "
                "(tap the link to copy):\n"
                f"<code>{code}</code>\n"
                "3. Mode <b>Rule</b> (not Global), turn on TUN, start.\n\n"
                "At home you don't need it — the usual NekoVPN subscription works there."
            )
            btn = "⬇️ Download FlClash"
        else:
            text = (
                "🇷🇺 <b>RU-зона</b> — для поездок за границу\n\n"
                "Российские сайты (банки, Госуслуги, VK, Яндекс) пойдут "
                "через Россию, всё остальное — напрямую, без VPN.\n\n"
                "1. Установи FlClash — кнопка ниже (Android, Windows, "
                "macOS; для iPhone его нет).\n"
                "2. FlClash → «Профили» → <b>+</b> → «URL» → вставь "
                "ссылку (тапни, чтобы скопировать):\n"
                f"<code>{code}</code>\n"
                "3. Режим <b>Rule</b> (не Global), включи TUN и запускай.\n\n"
                "Дома этот профиль не нужен — там работает обычная подписка NekoVPN."
            )
            btn = "⬇️ Скачать FlClash"
        self.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML',
            reply_markup={'inline_keyboard': [[{'text': btn, 'url': FLCLASH_DOWNLOAD_URL}]]},
            disable_web_page_preview=True,
        )
        logger.info(f'Sent RU-zone profile to {chat_id}')


class MyKeyAnswerHandler(BaseCallbackHandler):
    """Handles the "🆘 не подключается" button on every key message.

    Post-round-robin behavior: the button no longer rotates protocols
    (sing-box urltest does that on the client side from the subscription
    URL). Instead each tap is a *user-confirmed connectivity failure*
    that we log with full context for the dashboard heatmap and ping
    the support topic.

    Old mykey_yes / mykey_no / mykey_trigger callbacks from messages
    sent before this change still resolve here so a stale button in
    a user's TG history doesn't die silently:
      - mykey_yes  → polite ack ("noted, glad it worked")
      - mykey_no, mykey_trigger, report_failure → log a failure report
    """

    CALLBACK_DATA_EXACT = ['report_failure', 'mykey_trigger', 'mykey_yes', 'mykey_no']
    CALLBACK_PATTERN_TARGET = 'report_target:'
    REPORT_RATE_LIMIT_SECONDS = 600  # 10 min — keeps the support topic noise-free
    _last_report_times: dict = {}

    # Facts for the operator ping (see _report_facts). The panel read runs
    # under a hard cap: updates are handled one at a time (core/polling.py),
    # the panel API client's own timeout is 30 s, and "nothing loads"
    # reports come in bursts exactly when something upstream is down — so
    # after one timeout the panel is skipped for a minute.
    PANEL_LOOKUP_TIMEOUT_S = 3.0
    PANEL_SKIP_AFTER_TIMEOUT_S = 60.0
    _panel_skip_until: float = 0.0  # time.monotonic()
    HY2_ALLOWS_WINDOW_MIN = 60
    # exit inbound (user_presence.proto) → the label /onlines prints
    _PRESENCE_LABEL = {
        'reality': 'Reality', 'cf-ws': 'WS', 'ss2022': 'ShadowTLS',
        'xhttp': 'XHTTP',
    }

    # Failure categories for the dropdown. Values map to user-facing labels
    # in both languages and are stored in user_failure_reports.target_domain.
    FAILURE_CATEGORIES = {
        'ru_services': {'ru': 'VK / Яндекс / RuTube', 'en': 'VK / Yandex / RuTube'},
        'banks': {'ru': 'Банковские приложения', 'en': 'Banking apps'},
        'games_streaming': {'ru': 'Игры / Стриминг', 'en': 'Games / Streaming'},
        'nothing_loads': {'ru': 'Вообще ничего не грузится', 'en': 'Nothing loads at all'},
        'other': {'ru': 'Другое', 'en': 'Other'},
    }

    # Maps short protocol names (used in cascade-order setting & API)
    # to the VPNService method that produces the link. The order in
    # which they appear in the cascade is dynamic — read from
    # app_settings['cascade_protocol_order'], with the default below
    # used when the setting is missing.
    PROTOCOL_METHOD_MAP = {
        'stls':    'generate_stls_link',
        'ws':      'generate_vless_ws_link',
        'hy2':     'generate_hy2_link',
        'hy2t':    'generate_hy2t_link',
        'reality': 'generate_vless_link',
        # VLESS + XHTTP + Reality (IMPROVEMENT_PLAN F, E3); off while
        # XHR_SNI is empty — every builder returns nothing then.
        'xhr':     'generate_xhr_link',
    }
    # Per-protocol tier gates which user tiers see which protocols.
    # `paid` = the premium set: Turbo Hy2 (Brutal CC — the speed
    # exclusive) and Reality. `free` = everything else, including the
    # plain BBR Hy2 since 2026-08-23 (operator decision: freemium gets
    # a UDP transport, paid keeps the faster Brutal variant). Note the
    # trade-off: hy2 is direct-to-entry, so the demo cohort now sees
    # the entry IP — if the free pool burns it, both hy2 variants and
    # Reality burn together. The hy2/hy2t auth split lives in
    # web_server (/api/hy2/auth vs /api/hy2t/auth).
    PROTOCOL_TIER = {
        'stls':    'free',
        'ws':      'free',
        'hy2':     'free',
        'hy2t':    'paid',
        'reality': 'paid',
        # The owner's call (plan F): paid until decided otherwise.
        'xhr':     'paid',
    }
    PAID_USER_STATUSES = frozenset({'paid', 'support_topic'})
    # Turbo Hy2 leads: it's the paid default (fastest, Brutal CC), and
    # the free-tier filter drops it anyway so demo users still start
    # from the resilience ladder (stls → ws → hy2). Reality empirically
    # banned first by RKN once a new entry IP is profiled, so it stays
    # at the bottom. Admin can override via dashboard.
    DEFAULT_CASCADE_ORDER = ('hy2t', 'stls', 'ws', 'hy2', 'reality')
    # Known protocols that join the cascade only when the operator switches
    # them on (the dashboard editor): until then they are listed disabled.
    # XHTTP (E3) needs its server on exit (scripts/setup_xhr_exit.sh) and
    # an haproxy route on entry first — an automatic "enabled" on deploy
    # would hand out a server nobody runs. Defined in probe_rules, whose
    # operator_disabled (the pager, DPIMonitor, the healthcheck script) must
    # say "off" exactly when this editor does.
    OPT_IN_PROTOCOLS = _probe_rules.OPT_IN_PROTOCOLS
    SETTING_KEY = 'cascade_protocol_order'
    COUNTRY_SETTING_KEY = 'cascade_by_country'
    ASN_SETTING_KEY = 'cascade_by_asn'
    # Written ONLY by bot/services/dpi_monitor.py (auto-demotions with
    # hysteresis); the operator clears it with /cascade reset.
    AUTO_SETTING_KEY = 'cascade_auto'

    # Hardcoded per-country defaults. Used when the operator hasn't
    # set ``cascade_by_country`` and we know the user's last_country.
    # Russia / Belarus / Iran / China get the resilience-heavy ladder
    # (CDN + stealth first). Other regions get the fast direct-first
    # variant since DPI there is rarely an issue and Reality/Hy2 have
    # the best throughput. The free-tier filter still applies on top
    # of whatever ladder is picked here.
    # hy2t leads everywhere: paid users get the Brutal instance as the
    # default; the free-tier filter strips it so these ladders read as
    # the old resilience-first / direct-first orders for the demo pool.
    COUNTRY_CASCADE_DEFAULTS = {
        'RU': ('hy2t', 'stls', 'ws', 'hy2', 'reality'),
        'BY': ('hy2t', 'stls', 'ws', 'hy2', 'reality'),
        'IR': ('hy2t', 'stls', 'ws', 'hy2', 'reality'),
        'CN': ('hy2t', 'stls', 'ws', 'hy2', 'reality'),
        # Direct-first for less-censored regions.
        'KZ': ('hy2t', 'reality', 'hy2', 'stls', 'ws'),
        'UA': ('hy2t', 'reality', 'hy2', 'stls', 'ws'),
        'KG': ('hy2t', 'reality', 'hy2', 'stls', 'ws'),
        'AM': ('hy2t', 'reality', 'hy2', 'stls', 'ws'),
        'GE': ('hy2t', 'reality', 'hy2', 'stls', 'ws'),
    }

    @classmethod
    def get_cascade_config(cls, db) -> list:
        """Read the operator-configured cascade as a list of dicts
        ``[{name: str, enabled: bool}, ...]``. Backward compatible
        with the legacy bare-string-list format (everything enabled).

        Used by the dashboard editor to render the full set with
        checkboxes. The bot uses ``get_cascade_order`` instead, which
        is the filtered enabled-only view of this.
        """
        raw = db.get_setting(cls.SETTING_KEY) if db else None
        if raw:
            try:
                import json
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    out = []
                    seen = set()
                    for item in parsed:
                        if isinstance(item, str):
                            name, enabled = item, True
                        elif isinstance(item, dict) and isinstance(item.get('name'), str):
                            name = item['name']
                            enabled = bool(item.get('enabled', True))
                        else:
                            continue
                        if name in cls.PROTOCOL_METHOD_MAP and name not in seen:
                            seen.add(name)
                            out.append({'name': name, 'enabled': enabled})
                    if out:
                        # Add any known protocol that's missing from the
                        # stored config at the end, so a new protocol
                        # shipped in code appears without the operator
                        # having to re-save — enabled, unless it is opt-in.
                        for name in cls.PROTOCOL_METHOD_MAP:
                            if name not in seen:
                                out.append({'name': name,
                                            'enabled': name not in cls.OPT_IN_PROTOCOLS})
                        return out
            except (ValueError, TypeError):
                pass
        return ([{'name': n, 'enabled': True} for n in cls.DEFAULT_CASCADE_ORDER]
                + [{'name': n, 'enabled': False} for n in cls.OPT_IN_PROTOCOLS
                   if n not in cls.DEFAULT_CASCADE_ORDER])

    @classmethod
    def _coerce_order(cls, candidate) -> Optional[tuple]:
        """Project an operator-supplied list onto known protocols."""
        if not isinstance(candidate, list) or not candidate:
            return None
        order = tuple(
            n for n in candidate
            if isinstance(n, str) and n in cls.PROTOCOL_METHOD_MAP
        )
        return order or None

    @classmethod
    def get_asn_cascade(cls, db, asn: str) -> Optional[tuple]:
        """Resolve the per-ASN ordered cascade from
        ``app_settings.cascade_by_asn`` (operator-set JSON of the form
        ``{"AS8359": ["xhttp", ...], "AS31133": [...]}``). Returns
        ``None`` if no override exists for this ASN. ASN is the finest
        per-RU granularity we have (each big operator = own ASN), so
        this is where most of the real tuning happens.
        """
        if not asn:
            return None
        asn = asn.upper()
        raw = db.get_setting(cls.ASN_SETTING_KEY) if db else None
        if not raw:
            return None
        try:
            import json
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return cls._coerce_order(parsed.get(asn))
        except (ValueError, TypeError) as e:
            logger.warning(f"bad cascade_by_asn JSON: {e}")
        return None

    @classmethod
    def get_country_cascade(cls, db, country: str) -> Optional[tuple]:
        """Resolve the per-country ordered cascade.

        Lookup order:
        1. Operator override in ``app_settings.cascade_by_country``
           (JSON ``{"RU": ["stls", ...], "default": [...]}``).
        2. Hardcoded ``COUNTRY_CASCADE_DEFAULTS`` map.
        3. ``None`` — caller falls back to the global ``get_cascade_config``
           order.

        Returns a tuple of *all known* protocol names; the caller still
        intersects with the enabled set and tier filter.
        """
        if not country:
            return None
        country = country.upper()
        # Operator-set JSON override wins over hardcoded defaults.
        raw = db.get_setting(cls.COUNTRY_SETTING_KEY) if db else None
        if raw:
            try:
                import json
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    order = cls._coerce_order(
                        parsed.get(country) or parsed.get('default')
                    )
                    if order:
                        return order
            except (ValueError, TypeError) as e:
                logger.warning(f"bad cascade_by_country JSON: {e}")
        # Fallback: hardcoded country defaults.
        return cls.COUNTRY_CASCADE_DEFAULTS.get(country)

    @classmethod
    def get_auto_demotions(cls, db, asn: Optional[str] = None) -> set:
        """Protocols held at the end of the cascade: the union of the global
        set and this ASN's set from DPIMonitor's ``app_settings.cascade_auto``
        (``{"global": {"ws": {...}}, "asn": {"AS31133": {"reality": {...}}}}``)
        and from the operator's live ``/cascade demote`` entries
        (``cascade_manual``, IMPROVEMENT_PLAN F, C6).

        Tolerant by design — bad JSON, a hand-edited blob, an unknown
        protocol name or a Mock db all collapse to "nothing demoted":
        this runs inside /sub and the key card, where an exception would
        take the user's config down with it (2026-09-01 lesson: the
        failure mode to avoid is the silent one, and an empty set here
        is loud in /cascade, not silent).
        """
        try:
            raw = db.get_setting(cls.AUTO_SETTING_KEY) if db else None
        except Exception as e:          # a db double whose get_setting raises
            logger.warning(f"cascade_auto read failed: {e}")
            return cls._manual_demotions(db, asn)
        if not isinstance(raw, str) or not raw.strip():
            return cls._manual_demotions(db, asn)
        try:
            import json
            parsed = json.loads(raw)
        except (ValueError, TypeError) as e:
            logger.warning(f"bad cascade_auto JSON: {e}")
            return cls._manual_demotions(db, asn)
        if not isinstance(parsed, dict):
            return cls._manual_demotions(db, asn)
        out = set()
        global_part = parsed.get('global')
        if isinstance(global_part, dict):
            out.update(p for p in global_part
                       if isinstance(p, str) and p in cls.PROTOCOL_METHOD_MAP)
        if asn and isinstance(asn, str):
            asn_part = parsed.get('asn')
            if isinstance(asn_part, dict):
                mine = asn_part.get(asn.strip().upper())
                if isinstance(mine, dict):
                    out.update(p for p in mine
                               if isinstance(p, str) and p in cls.PROTOCOL_METHOD_MAP)
        return out | cls._manual_demotions(db, asn)

    @classmethod
    def _manual_demotions(cls, db, asn: Optional[str]) -> set:
        """The operator's ``/cascade demote`` entries (``cascade_manual``,
        IMPROVEMENT_PLAN F, C6) — stored apart from the monitor's so it does
        not "restore" them, applied the same way. Tolerant like the above."""
        try:
            from bot.services import cascade_manual
            return {p for p in cascade_manual.demoted_for(db, asn)
                    if p in cls.PROTOCOL_METHOD_MAP}
        except Exception as e:
            logger.warning(f"cascade_manual read failed: {e}")
            return set()

    @classmethod
    def get_cascade_order(
        cls,
        db,
        user=None,
        country: Optional[str] = None,
        asn: Optional[str] = None,
        *,
        apply_auto: bool = True,
        apply_lockdown: bool = True,
        force_lockdown: bool = False,
    ) -> tuple:
        """Effective rotation: enabled-only protocols filtered by tier
        and (if known) ASN/country tuned.

        Lookup order for ordering (finest wins):
        1. ASN override (``cascade_by_asn``) — per-operator tuning,
           the practical sub-RU slice (MTS / MegaFon / Beeline / etc.).
        2. Country override (``cascade_by_country`` or hardcoded
           ``COUNTRY_CASCADE_DEFAULTS``) — broad region default.
        3. Global enabled cascade (``cascade_protocol_order``).

        Then LOCKDOWN (IMPROVEMENT_PLAN B1, ``bot/services/lockdown.py``):
        while ``lockdown_mode.active`` the base order is projected onto
        the lockdown order (CF-fronted ws first, then TCP-direct, UDP
        last — under a whitelist every direct-to-entry transport dies
        together and only the fronted one survives). Same set, same
        enabled flags, only the order; ``apply_lockdown=False`` skips
        it (the dashboard editor shows the saved order).
        ``force_lockdown=True`` applies the same projection whatever the
        mode says — the per-user emergency profile (``/sub?emergency=1``,
        /sos, /kit; IMPROVEMENT_PLAN E19/E27) — and wins over
        ``apply_lockdown=False``.

        Then DPIMonitor's auto-demotions (``cascade_auto``, global ∪ the
        effective ASN's) are applied as a STABLE PARTITION: demoted
        protocols move to the end, everything keeps its relative order,
        nothing is dropped. The operator's explicit choice above still
        decides the base order — auto only reorders within it — and
        ``apply_auto=False`` returns that raw operator order (the
        dashboard editor must show what the operator saved, not what
        the monitor did to it this hour).

        Explicit ``asn=`` / ``country=`` args win over the user's
        stored ``last_asn`` / ``last_country`` — used by /sub which
        knows the request-time IP. Tier filtering applies last, after
        ordering and after the auto merge. Passing ``user=None``
        returns the unrestricted set, used by the dashboard preview.
        """
        cfg = cls.get_cascade_config(db)
        enabled_set = {c['name'] for c in cfg if c.get('enabled')}
        enabled_default_order = [c['name'] for c in cfg if c.get('enabled')]

        # ASN takes precedence over country (it's the finer slice).
        effective_asn = asn or getattr(user, 'last_asn', None)
        effective_country = country or getattr(user, 'last_country', None)
        chosen_order = (
            cls.get_asn_cascade(db, effective_asn)
            or (cls.get_country_cascade(db, effective_country) if effective_country else None)
        )

        if chosen_order:
            # Project chosen order onto the enabled set, then append
            # any enabled protocol the override didn't mention (so a
            # newly-shipped protocol still gets cascaded even before
            # the operator updates the override).
            seen = set()
            ordered = []
            for n in chosen_order:
                if n in enabled_set and n not in seen:
                    ordered.append(n); seen.add(n)
            for n in enabled_default_order:
                if n not in seen:
                    ordered.append(n); seen.add(n)
        else:
            ordered = enabled_default_order

        # LOCKDOWN layer: after the base order (an ASN override still
        # decides WHAT is in the set), before the monitor's partition
        # (a protocol the probes see dark still sinks to the tail of
        # the lockdown order) and before the tier filter (demo gets
        # ws, stls, hy2 in that order). The read is tolerant — /sub
        # and the key card run through here. A forced projection (the
        # emergency profile) does not even read the mode.
        if force_lockdown or (apply_lockdown and is_lockdown_active(db)):
            # E6 (a switch, off by default): ws leads only where the CDN
            # front is seen to pass.
            fronted_ok = (not front_evidence_enabled(db)
                          or fronted_passes(db, effective_asn))
            ordered = apply_lockdown_order(ordered, load_lockdown_order(db),
                                           fronted_ok=fronted_ok)

        # DPIMonitor's verdicts: stable partition, demoted to the tail.
        # Reads happen here (not earlier) so the base order above is
        # purely the operator's and the tier filter below still runs
        # last — a free user sees the same demotion a paid one does.
        if apply_auto:
            demoted = cls.get_auto_demotions(db, effective_asn)
            if demoted:
                ordered = (
                    [n for n in ordered if n not in demoted]
                    + [n for n in ordered if n in demoted]
                )

        if user is None:
            return tuple(ordered)
        status = getattr(user, 'status', '') or ''
        if status in cls.PAID_USER_STATUSES:
            return tuple(ordered)
        return tuple(n for n in ordered if cls.PROTOCOL_TIER.get(n) == 'free')

    def can_handle(self, callback_data: str) -> bool:
        if callback_data in self.CALLBACK_DATA_EXACT:
            return True
        return callback_data.startswith(self.CALLBACK_PATTERN_TARGET)

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        import time
        data = kwargs.get('data', '')
        # Key the lookup on the PRESSER, not the chat: inside a forum
        # group chat_id is the group id and get_user(chat_id) is None,
        # which used to bounce the report with "get a key first".
        user = self.db.get_user(user_id) or self.db.get_user(chat_id)
        lang = (getattr(user, 'lang', None) or 'ru') if user else 'ru'
        # Reply into the same forum topic the button lives in — without
        # this the answer lands in the group's General topic where the
        # presser never sees it ("the button does nothing").
        cb_msg = (update.get('callback_query') or {}).get('message') or {}
        thread_id = cb_msg.get('message_thread_id')

        # 'mykey_yes' from legacy messages — user is *confirming* the
        # key works. Just acknowledge, don't log a failure.
        if data == 'mykey_yes':
            text = ("👍 Отлично, рад что работает." if lang == 'ru'
                    else "👍 Glad it works.")
            self.bot.send_message(chat_id=chat_id, text=text,
                                  message_thread_id=thread_id)
            return

        # report_target:<category> — user selected a specific problem
        # from the dropdown. Log it with the chosen category.
        if data.startswith(self.CALLBACK_PATTERN_TARGET):
            self._handle_target_selection(
                data, chat_id, user_id, user, lang, thread_id)
            return

        # report_failure, mykey_trigger, mykey_no — show the dropdown.
        if not user or not user.uuid:
            text = ("⚠️ Сначала получите ключ — /start" if lang == 'ru'
                    else "⚠️ Get a key first — /start")
            self.bot.send_message(chat_id=chat_id, text=text,
                                  message_thread_id=thread_id)
            return

        # Show category selection dropdown
        self._show_category_picker(chat_id, lang, thread_id)

    def _show_category_picker(self, chat_id: str, lang: str,
                              thread_id=None) -> None:
        """«🆘 Не работает» (AGENTS.md §72): four ways out, one per row.
        «🚫 Ничего не грузится» answers with the /sos text (the emergency
        profile, what works now) and reports; «🌐 Не открывается сайт» asks
        for the address (the rule-list queue, IMPROVEMENT_PLAN E2);
        «🏦 Банк, Госуслуги, VK» explains the direct route and reports.
        Anything else is a message to the bot: it reaches support (the
        owner, 2026-12-01: no support button)."""
        en = lang == 'en'
        prompt = (
            "🆘 <b>What happened?</b>\n\n"
            "Pick one: I'll tell you what to do and pass it on to us. "
            "Or just describe it in a message."
            if en else
            "🆘 <b>Что случилось?</b>\n\n"
            "Выбери — подскажу, что делать, и передам нам. "
            "Или просто опиши сообщением."
        )
        from bot.handlers.callbacks.rule_lists import site_button
        keyboard = {'inline_keyboard': [
            [{'text': '🚫 Nothing loads' if en else '🚫 Ничего не грузится',
              'callback_data': 'report_target:nothing_loads'}],
            [site_button(lang)],
            [{'text': '🏦 Bank, Gosuslugi, VK' if en else '🏦 Банк, Госуслуги, VK',
              'callback_data': 'report_target:ru_services'}],
        ]}
        self.bot.send_message(
            chat_id=chat_id, text=prompt, parse_mode='HTML', reply_markup=keyboard,
            message_thread_id=thread_id,
        )

    def _report_facts(self, chat_id: str, email: Optional[str]) -> dict:
        """What we actually know about this user's recent contact with us.

        Replaces users.last_traffic_update, which the 10-minute traffic
        mirror stamps on EVERY panel client each run — the mirror's clock,
        not the user's traffic (report #10 on 2026-09-30 said 14:32 for a
        user whose connections kept arriving until 15:27). Each source is
        best-effort: a missing one stays empty and the report still goes.

        - ``sub_fetch`` — last /sub fetch. Only /sub moves
          users.last_country / last_asn, so this is how old "Network" is.
        - ``panel`` — ``(status, at)`` from _panel_last_online: the
          panel's lastOnline, the real last traffic.
        - ``xray`` — ``(label, seen_at, conns)``: the exit inbound this
          email was last seen on and its accepts in that 5-min report
          (user_presence, fed by exit_dpi_reporter).
        - ``unit`` — when a unit on exit last saw them (§81): the server
          past entry, which neither the panel nor exit's report knows.
        - ``hy2`` — ``(last_ts, last_decision, allows_last_hour)``:
          connects, not traffic. Dozens an hour is a reconnect storm —
          the network lets the QUIC handshake through, then drops the
          flow (normal is a few a day).
        """
        cid = str(chat_id)

        def _row(sql: str, *args):
            try:
                with self.db._connect() as conn:
                    return conn.execute(sql, args).fetchone()
            except Exception as e:
                logger.warning(f"report_failure: lookup failed ({sql[:45]}…): {e}")
                return None

        facts = {'sub_fetch': None, 'panel': ('no_email', None),
                 'xray': None, 'unit': None, 'hy2': None}
        row = _row("SELECT max(ts) FROM sub_fetches WHERE chat_id = ?", cid)
        facts['sub_fetch'] = _parse_utc(row[0]) if row else None
        if email:
            row = _row("SELECT proto, seen_at, conns FROM user_presence "
                       "WHERE email = ?", email)
            if row and _parse_utc(row[1]):
                facts['xray'] = (self._PRESENCE_LABEL.get(row[0], row[0]),
                                 _parse_utc(row[1]), int(row[2] or 0))
        try:
            seen = units.seen_since(self.db, 0).get(cid)
            if seen:
                facts['unit'] = datetime.fromtimestamp(seen, timezone.utc).replace(tzinfo=None)
        except Exception as e:
            logger.warning(f"report_failure: units not read: {e}")
        row = _row("SELECT ts, decision FROM hy2_auth_log WHERE chat_id = ? "
                   "ORDER BY ts DESC, id DESC LIMIT 1", cid)
        if row and _parse_utc(row[0]):
            allows = _row("SELECT count(*) FROM hy2_auth_log WHERE chat_id = ? "
                          "AND decision = 'allow' AND ts >= datetime('now', ?)",
                          cid, f'-{self.HY2_ALLOWS_WINDOW_MIN} minutes')
            facts['hy2'] = (_parse_utc(row[0]), row[1],
                            int(allows[0]) if allows else 0)
        if email:
            facts['panel'] = self._panel_last_online(email)
        return facts

    def _panel_last_online(self, email: str) -> tuple:
        """``(status, at)`` for the client's panel row, read under a cap.

        status: ``ok`` (``at`` = lastOnline, naive UTC) · ``never`` (the
        row exists, no traffic yet) · ``missing`` (the panel answered and
        this client is not in it — every xray protocol fails for them) ·
        ``unavailable`` (timeout, error, no API, or inside the skip window
        after a timeout). A late answer is dropped along with its thread.
        """
        cls = type(self)
        if time.monotonic() < cls._panel_skip_until:
            return ('unavailable', None)
        box: dict = {}

        def _run():
            try:
                box['ms'] = self._fetch_panel_last_online_ms(email)
            except Exception as e:
                box['error'] = e

        worker = threading.Thread(target=_run, name='report-panel-lookup',
                                  daemon=True)
        worker.start()
        worker.join(self.PANEL_LOOKUP_TIMEOUT_S)
        if worker.is_alive():
            cls._panel_skip_until = (time.monotonic()
                                     + self.PANEL_SKIP_AFTER_TIMEOUT_S)
            logger.warning(
                f"report_failure: panel lookup took over "
                f"{self.PANEL_LOOKUP_TIMEOUT_S:g}s — skipping the panel "
                f"for {self.PANEL_SKIP_AFTER_TIMEOUT_S:g}s")
            return ('unavailable', None)
        if 'error' in box:
            logger.warning(f"report_failure: panel lookup failed: {box['error']}")
            return ('unavailable', None)
        ms = box.get('ms')
        if ms is None:
            return ('missing', None)
        if not ms:
            return ('never', None)
        return ('ok', datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
                .replace(tzinfo=None))

    def _fetch_panel_last_online_ms(self, email: str) -> Optional[int]:
        """Blocking panel read: lastOnline in epoch ms, None when the
        client has no accounting row. Same source as /onlines —
        clientStats is UNIQUE(email), so the first match is the client's
        only row. Raises when the panel can't be asked: no API, or no
        inbounds back (the API client logs and returns [] on errors, and
        a live panel always has inbounds)."""
        from bot.services.xui_service import XUIService
        xui = XUIService(self.config)
        if not getattr(xui, 'api', None):
            raise RuntimeError('no panel API configured')

        async def _read():
            try:
                return await xui.api.get_inbounds()
            finally:
                # A fresh client per report: close its aiohttp session in
                # the loop that opened it, or it lingers until GC.
                try:
                    await xui.api.close()
                except Exception as e:
                    logger.debug(f"report_failure: panel session close: {e}")

        inbounds = xui._run_sync(_read())
        if not inbounds:
            raise RuntimeError('panel returned no inbounds')
        for inbound in inbounds:
            for stats in (inbound.get('clientStats') or []):
                if stats.get('email') == email:
                    return int(stats.get('lastOnline') or 0)
        return None

    def _format_report_facts(self, facts: dict, country, asn,
                             now: datetime) -> list:
        """The Network / Last traffic / Protocols lines of the operator ping."""
        net = (country or 'unk') + (' / ' + asn if asn else '')
        if facts['sub_fetch']:
            net += f" (по /sub {_ago(facts['sub_fetch'], now)})"
        elif country or asn:
            net += ' (давность неизвестна)'
        status, at = facts['panel']
        if status == 'ok':
            traffic = f"{_ago(at, now)}, {_stamp(at, now)}"
        else:
            traffic = {
                'never': 'ни разу',
                'missing': '⚠️ клиента нет в панели',
                'no_email': 'нет данных (нет email панели)',
            }.get(status, 'нет данных (панель не ответила)')
        lines = [f"Network: {html.escape(net)}", f"Last traffic: {traffic}"]
        seen = []
        if facts['xray']:
            label, at, conns = facts['xray']
            seen.append(f"{html.escape(str(label))} {_ago(at, now)} "
                        f"(соединений за 5 мин: {conns})")
        if facts.get('unit'):
            seen.append(f"{exit_direct.LABEL} {_ago(facts['unit'], now)}")
        if facts['hy2']:
            at, decision, allows = facts['hy2']
            part = (f"Hy2 {_ago(at, now)}" if decision == 'allow'
                    else f"Hy2 ОТКАЗ {_ago(at, now)}")
            if allows:
                part += f" (входов за час: {allows})"
            seen.append(part)
        if seen:
            lines.append('Protocols: ' + ' · '.join(seen))
        return lines

    @staticmethod
    def _self_help(category: str, lang: str) -> str:
        """What the user can try while we look, after a report. Russian
        services and banks: our profile sends them past the VPN (NekoVPN
        and FlClash; Clash Mi's routing is not checked yet, §69)."""
        en = lang == 'en'
        if category in ('ru_services', 'banks'):
            if en:
                return ("🏦 <b>Got your signal.</b>\n\n"
                        "In NekoVPN and FlClash, Russian sites and apps go directly, "
                        "past the VPN, so the VPN does not get in their way. If one "
                        "still does not open:\n"
                        "1. Refresh the subscription in the app: Profiles → ⟳.\n"
                        "2. Check that the NekoVPN profile is the one turned on.\n"
                        "3. Didn't help? Write here what is wrong.")
            return ("🏦 <b>Сигнал получили.</b>\n\n"
                    "В NekoVPN и FlClash российские сайты и приложения идут напрямую, "
                    "мимо VPN, — VPN им не мешает. Если что-то не открывается:\n"
                    "1. Обнови подписку в приложении: «Профили» → ⟳.\n"
                    "2. Проверь, что включён профиль NekoVPN.\n"
                    "3. Не помогло — напиши сюда, что не так.")
        if en:
            return ("🆘 <b>Got your signal.</b>\n\n"
                    "While we look, try:\n"
                    "1. Refresh the subscription in the app: Profiles → ⟳.\n"
                    "2. Mobile data instead of Wi-Fi, or the other way round: "
                    "another provider blocks differently.\n"
                    "3. Didn't help? Write here what is wrong.")
        return ("🆘 <b>Сигнал получили.</b>\n\n"
                "Пока мы смотрим, попробуй:\n"
                "1. Обнови подписку в приложении: «Профили» → ⟳.\n"
                "2. Мобильный интернет вместо Wi-Fi или наоборот — у другого "
                "оператора другая блокировка.\n"
                "3. Не помогло — напиши сюда, что не так.")

    def _handle_target_selection(self, data: str, chat_id: str, user_id: str,
                                 user, lang: str, thread_id=None) -> None:
        """Process the user's category selection and log the failure report."""
        try:
            category = data.split(':', 1)[1]
        except IndexError:
            return
        if category not in self.FAILURE_CATEGORIES:
            logger.warning(f"Invalid failure category: {category}")
            return

        # «🚫 Ничего не грузится» in a private chat is answered with the /sos
        # text (the emergency profile, what works now) under this report;
        # in a group, and for the other categories, the self-help text.
        sos_answer = (category == 'nothing_loads' and thread_id is None
                      and user is not None
                      and str(getattr(user, 'chat_id', '')) == str(chat_id))

        # Rate-limit check (same as before)
        import time
        now = time.time()
        cutoff = now - self.REPORT_RATE_LIMIT_SECONDS * 2
        type(self)._last_report_times = {
            k: v for k, v in type(self)._last_report_times.items()
            if v > cutoff
        }
        # Rate-limit per presser, not per chat — in a group chat_id is
        # shared by everyone.
        rl_key = user_id or chat_id
        last_t = type(self)._last_report_times.get(rl_key, 0)
        if now - last_t < self.REPORT_RATE_LIMIT_SECONDS and sos_answer:
            # A repeat inside the window: the emergency links again, nothing
            # new logged or posted.
            self._answer_with_sos(chat_id, user)
            return
        if now - last_t < self.REPORT_RATE_LIMIT_SECONDS:
            remaining = int(self.REPORT_RATE_LIMIT_SECONDS - (now - last_t))
            text = (
                f"⏳ Мы уже получили твой сигнал. Подожди {remaining // 60} мин "
                "перед следующей жалобой — за это время мы успеем посмотреть."
                if lang == 'ru' else
                f"⏳ Got your signal already. Wait {remaining // 60} min before "
                "the next ping — we'll have a look in the meantime."
            )
            self.bot.send_message(chat_id=chat_id, text=text,
                                  message_thread_id=thread_id)
            return
        type(self)._last_report_times[rl_key] = now

        # Snapshot context for the report row
        country = getattr(user, 'last_country', None)
        asn = getattr(user, 'last_asn', None)
        city = getattr(user, 'last_city', None)
        lat = getattr(user, 'last_lat', None)
        lon = getattr(user, 'last_lon', None)
        # Not users.last_traffic_update — that is the traffic mirror's
        # clock, the same for everyone (see _report_facts).
        facts = self._report_facts(
            getattr(user, 'chat_id', None) or user_id or chat_id,
            getattr(user, 'email', None))
        panel_status, panel_at = facts['panel']
        last_traffic_ts = _db_ts(panel_at) if panel_status == 'ok' else None
        last_sub_fetch_ts = _db_ts(facts['sub_fetch'])

        try:
            with self.db._connect() as conn:
                cur = conn.execute(
                    "INSERT INTO user_failure_reports "
                    "(chat_id, country, asn, city, lat, lon, "
                    " last_sub_fetch_ts, last_traffic_ts, target_domain) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    # the report row references the REPORTING USER — in a
                    # group press chat_id would be the group id
                    (user_id or chat_id, country, asn, city, lat, lon,
                     last_sub_fetch_ts, last_traffic_ts, category),
                )
                report_id = cur.lastrowid
                conn.commit()
        except Exception as e:
            logger.error(f"report_failure: insert failed for {user_id or chat_id}: {e}")
            report_id = None

        # User-facing answer
        if sos_answer:
            self._answer_with_sos(chat_id, user)
        else:
            self.bot.send_message(chat_id=chat_id, text=self._self_help(category, lang),
                                  parse_mode='HTML', message_thread_id=thread_id)

        # Operator-side ping with category
        try:
            forum_group = getattr(self.config, 'FORUM_GROUP_ID', 0)
            topic = getattr(self.config, 'TOPIC_SUPPORT', 0)
            if forum_group and topic:
                from bot.utils.user_label import user_label
                who = user_label(user, fallback=f"@{user_id or chat_id}")
                cat_label = self.FAILURE_CATEGORIES[category].get('ru', category)
                msg = '\n'.join([
                    f"🆘 <b>Failure report #{report_id or '?'}</b>",
                    f"User: <code>{who}</code> ({user_id or chat_id})",
                    f"Problem: {cat_label}",
                    *self._format_report_facts(facts, country, asn, _utc_now()),
                ])
                self.bot.send_message(
                    chat_id=forum_group,
                    message_thread_id=topic,
                    text=msg,
                    parse_mode='HTML',
                )
        except Exception as e:
            logger.warning(f"report_failure: support ping failed: {e}")

        logger.info(
            f"report_failure: user={user_id or chat_id} country={country} asn={asn} "
            f"category={category} report_id={report_id}"
        )

    def _answer_with_sos(self, chat_id: str, user) -> None:
        """The /sos answer to the user, without a second report: «Ничего не
        грузится» already reports with its facts (AGENTS.md §72). If the
        answer cannot be built, the self-help text instead."""
        from bot.services.sos import SosService, has_active_key, no_key_text, user_lang
        if not has_active_key(user):
            self.bot.send_message(chat_id=chat_id, text=no_key_text(user_lang(user)))
            return
        try:
            SosService(self.bot, self.db, self.config).send_answer(chat_id, user)
        except Exception as e:
            logger.warning(f"report_failure: the emergency answer failed: {e}")
            self.bot.send_message(chat_id=chat_id,
                                  text=self._self_help('nothing_loads', user_lang(user)),
                                  parse_mode='HTML')


class SupportRequestHandler(BaseCallbackHandler):
    """The old «💬 Поддержка» button, on messages sent before 2026-12-01.
    Any message to the bot reaches support now (bot/handlers/messages.py),
    so the button only says so: the status stays, a payer stays a payer."""

    CALLBACK_DATA = 'support'
    CALLBACK_PATTERN = 'support:'
    
    def can_handle(self, callback_data: str) -> bool:
        if callback_data == self.CALLBACK_DATA:
            return True
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process support request."""
        data = kwargs.get('data', '')
        
        if data.startswith('support:'):
            parts = data.split(':')
            target_id = parts[1] if len(parts) > 1 and parts[1] else chat_id
        else:
            target_id = chat_id
        
        # IDOR protection: users can only access their own support
        if str(user_id) != str(target_id):
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ You can only access your own support chat."
            )
            logger.warning(f"IDOR attempt in support: user {user_id} tried to access support for {target_id}")
            return
        
        self._open_support_ticket(target_id)
    
    def _open_support_ticket(self, chat_id: str) -> None:
        """The ticket opens with the user's next message."""
        user = self.db.get_user(chat_id)
        en = getattr(user, 'lang', None) == 'en'
        self.bot.send_message(
            chat_id=chat_id,
            text=("💬 Just write your question here: we answer in this chat."
                  if en else
                  "💬 Просто напиши сюда свой вопрос — ответим в этом чате."),
        )


class EmailKeyHandler(BaseCallbackHandler):
    """«✉️ Ключ на почту»: mail the user's subscription to their address.

    Without an address the button asks for it (``arm_email_prompt``, purpose
    'key', AGENTS.md §72): a code goes to the address, and once it is
    confirmed the letter follows (``send_letter``, called from
    bot/handlers/messages.py). The SMTP handshake takes seconds, so the send
    runs on a worker thread — the polling loop must never wait on network
    I/O (same rule as the /ai agent turns).
    """

    CALLBACK_DATA = 'email_key'
    RATE_LIMIT_SECONDS = 600  # one letter per user per 10 min
    _last_sent_times: dict = {}

    def can_handle(self, callback_data: str) -> bool:
        return callback_data == self.CALLBACK_DATA

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        cb_msg = (update.get('callback_query') or {}).get('message') or {}
        thread_id = cb_msg.get('message_thread_id')
        user = self.db.get_user(user_id) or self.db.get_user(chat_id)
        lang = (getattr(user, 'lang', None) or 'ru') if user else 'ru'

        def say(text: str) -> None:
            self.bot.send_message(chat_id=chat_id, text=text,
                                  parse_mode='HTML', message_thread_id=thread_id)

        if not user or not user.uuid:
            say("⚠️ Сначала получите ключ — /start" if lang == 'ru'
                else "⚠️ Get a key first — /start")
            return

        from bot.services.email_service import EmailService
        if not EmailService(self.config).is_configured():
            say("📧 Отправка на почту пока не подключена — ключ доступен здесь, в чате."
                if lang == 'ru' else
                "📧 Email delivery isn't set up yet — your key is available here in the chat.")
            return

        if not (getattr(user, 'contact_email', None) or '').strip():
            arm_email_prompt(str(chat_id), 'key')
            en = lang == 'en'
            self.bot.send_message(
                chat_id=chat_id,
                text=("📧 <b>Which email should the key go to?</b>\n\n"
                      "Send the address in reply: a code goes to it first, then the key."
                      if en else
                      "📧 <b>На какую почту прислать ключ?</b>\n\n"
                      "Отправь адрес ответным сообщением: сначала придёт код, потом ключ."),
                parse_mode='HTML', message_thread_id=thread_id,
                reply_markup={'inline_keyboard': [[{
                    'text': '✖️ Cancel' if en else '✖️ Отмена',
                    'callback_data': 'email_cancel'}]]},
            )
            return

        self.send_letter(user, say, rate_key=str(user_id or chat_id))

    def send_letter(self, user, say, rate_key: str) -> None:
        """Queue the key letter to ``user.contact_email``; ``say`` answers in
        the chat. One letter per ``rate_key`` per RATE_LIMIT_SECONDS."""
        import time
        lang = (getattr(user, 'lang', None) or 'ru')
        to_addr = (getattr(user, 'contact_email', None) or '').strip()
        if not to_addr:
            return

        now = time.time()
        last_t = type(self)._last_sent_times.get(rate_key, 0)
        if now - last_t < self.RATE_LIMIT_SECONDS:
            say("⏳ Письмо уже отправлено. Проверь почту (и «Спам»), повторить можно через 10 минут."
                if lang == 'ru' else
                "⏳ Already sent. Check your inbox (and Spam); retry in 10 minutes.")
            return
        type(self)._last_sent_times[rate_key] = now

        from bot.services.subscription import SubscriptionService
        sub_url = SubscriptionService(self.config).build_subscription_url(user)
        if not sub_url:
            say("⚠️ Не удалось собрать ссылку — напишите в поддержку."
                if lang == 'ru' else
                "⚠️ Couldn't build the URL — contact support.")
            return

        from bot.services.email_service import EmailService
        mailer = EmailService(self.config)

        def _worker() -> None:
            ok = mailer.send_key(to_addr, sub_url, lang,
                                 platform=getattr(user, 'platform', None))
            if ok:
                say(f"✉️ Ключ отправлен на <code>{html.escape(to_addr)}</code>. "
                    "Если письма нет — загляни в «Спам»."
                    if lang == 'ru' else
                    f"✉️ Key sent to <code>{html.escape(to_addr)}</code>. "
                    "Check Spam if it doesn't show up.")
            else:
                # let the user retry right away — the send didn't happen
                type(self)._last_sent_times.pop(rate_key, None)
                say("⚠️ Не получилось отправить письмо, попробуй позже."
                    if lang == 'ru' else
                    "⚠️ Couldn't send the letter, try again later.")

        threading.Thread(target=_worker, daemon=True,
                         name=f"email-key-{rate_key}").start()
        logger.info(f"email_key: queued send for user {rate_key}")


class StatsRequestHandler(BaseCallbackHandler):
    """Handle stats request callback."""
    
    CALLBACK_DATA = 'stats'
    CALLBACK_PATTERN = 'stats:'
    
    def can_handle(self, callback_data: str) -> bool:
        if callback_data == self.CALLBACK_DATA:
            return True
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process stats request."""
        data = kwargs.get('data', '')
        
        if data.startswith('stats:'):
            parts = data.split(':')
            target_id = parts[1] if len(parts) > 1 and parts[1] else chat_id
        else:
            target_id = chat_id
        
        # IDOR protection: users can only view their own stats; admins can view any
        if str(user_id) != str(target_id) and not self._is_admin(user_id):
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ You can only view your own statistics."
            )
            logger.warning(f"IDOR attempt in stats: user {user_id} tried to view stats of {target_id}")
            return
        
        self._send_stats(target_id)
    
    def _send_stats(self, chat_id: str) -> None:
        """The traffic screen in the user's language (AGENTS.md §72); the
        panel is waited for at most ``user_status.PANEL_WAIT_S``."""
        from bot.services import user_status

        if self._is_admin(chat_id):
            notifier = NotificationService(self.bot, self.db, self.config)
            notifier.notify_stats(chat_id, self.db.get_stats(), is_admin=True)
            return

        user = self.db.get_user(chat_id)
        lang = 'en' if getattr(user, 'lang', None) == 'en' else 'ru'
        if not user or not user.email:
            self.bot.send_message(
                chat_id=chat_id,
                text=("❌ No key yet: press /start." if lang == 'en' else
                      "❌ Ключа пока нет — нажми /start.")
            )
            return

        # Through XUIService, not a raw XUIDatabase: on the entry node there
        # is no local x-ui.db (API-only mode), and a raw connect used to
        # fabricate an empty stub file there.
        xui = user_status.bot_xui(self.bot)
        if xui is None:
            from bot.services.xui_service import XUIService
            xui = XUIService(self.config)
        traffic = units.counted(self.db, chat_id, user_status.read_traffic(xui, user.email))
        if traffic:
            text = user_status.stats_text(user, traffic, self.config, lang)
        else:
            text = ("Could not read the traffic right now — try again in a minute."
                    if lang == 'en' else
                    "Не удалось получить трафик — попробуй через минуту.")
        self.bot.send_message(chat_id=chat_id, text=text, parse_mode='HTML')


class LanguageSetHandler(BaseCallbackHandler):
    """Handle language selection callback."""
    
    CALLBACK_PATTERN = 'set_lang:'
    
    def can_handle(self, callback_data: str) -> bool:
        return callback_data.startswith(self.CALLBACK_PATTERN)
    
    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Process language selection."""
        data = kwargs.get('data', '')
        parts = data.split(':')
        
        if len(parts) < 2:
            return
        
        lang = parts[1]
        self._change_language(update, chat_id, lang)
    
    def _change_language(self, update: dict, chat_id: str, lang: str) -> None:
        """Change user language."""
        user = self.db.get_user(chat_id)
        if not user:
            user = self._get_or_create_user(update)
        
        user.lang = lang
        self.db.save_user(user)
        
        self._send_language_confirmation(chat_id, lang)
        
        notifier = NotificationService(self.bot, self.db, self.config)
        notifier.notify_welcome(chat_id, lang)
        
        logger.info(f"User {chat_id} changed language to {lang}")
    
    def _send_language_confirmation(self, chat_id: str, lang: str) -> None:
        """Send language change confirmation."""
        if lang == 'en':
            text = "✅ Language changed to English."
        else:
            text = "✅ Язык изменен на русский."

        self.bot.send_message(chat_id=chat_id, text=text)


class EmailPromptHandler(BaseCallbackHandler):
    """Handle email prompt callback - shows instructions for setting email.

    NOTE: this is the ACTIVE copy — there is an older dead duplicate of
    this class higher up in the file (shadowed at import time). Edit this
    one.
    """

    CALLBACK_DATA_EXACT = ['add_email_prompt']

    def can_handle(self, callback_data: str) -> bool:
        return callback_data in self.CALLBACK_DATA_EXACT

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        """Prompt user to enter their email.

        Arms the pending-email flag: the user's NEXT plain-text message
        is consumed as the address (see MessageHandler.PENDING_EMAIL).
        Asking for a /setemail command didn't work — users just replied
        with the address and it was lost in the "I don't understand"
        fallback (ziriki, 2026-07-25).
        """
        user = self.db.get_user(chat_id)
        lang = user.lang if user else 'ru'
        arm_email_prompt(chat_id, 'add')

        if lang == 'en':
            text = (
                "📧 <b>Add your email</b>\n\n"
                "Why add email?\n"
                "• If your VPN gets blocked, we'll email you a backup key\n"
                "• You can contact support via email if Telegram is blocked\n\n"
                "👉 Just <b>reply to this message</b> with your email "
                "(e.g. john@gmail.com) — we'll send a code to it"
            )
        else:
            text = (
                "📧 <b>Укажи свой email</b>\n\n"
                "Зачем нужен email?\n"
                "• Если VPN заблокируют, мы пришлём резервный ключ на почту\n"
                "• Сможешь связаться с поддержкой через email если Telegram недоступен\n\n"
                "👉 Просто <b>отправь email ответным сообщением</b> "
                "(например ivan@gmail.com) — пришлём на него код подтверждения"
            )

        self.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode='HTML'
        )
        logger.info(f"User {chat_id} requested email prompt (pending armed)")


def arm_email_prompt(chat_id: str, purpose: str) -> None:
    """The user's next message is their email (bot/handlers/messages.py);
    one prompt at a time, so the latest tap wins."""
    import time as _time
    from bot.handlers.messages import (
        EMAIL_PURPOSE, PENDING_EMAIL, PENDING_EMAIL_CODE, PENDING_SITE)
    PENDING_EMAIL[chat_id] = _time.time()
    EMAIL_PURPOSE[chat_id] = purpose
    PENDING_EMAIL_CODE.pop(chat_id, None)
    PENDING_SITE.pop(chat_id, None)


class EmailLoginHandler(BaseCallbackHandler):
    """«📧 Я регистрировался через почту» on the welcome screen: the address
    is required, and a code mailed to it links the mail account here
    (bot/services/email_link.py)."""

    CALLBACK_DATA_EXACT = ['email_login']

    def can_handle(self, callback_data: str) -> bool:
        return callback_data in self.CALLBACK_DATA_EXACT

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        user = self.db.get_user(chat_id)
        en = (user.lang if user else 'ru') == 'en'
        arm_email_prompt(chat_id, 'login')
        text = ("📧 Send the email you registered with: we'll mail a code to it, "
                "and your subscription comes here." if en else
                "📧 Напишите почту, на которую вы регистрировались: пришлём на неё "
                "код, и подписка перейдёт сюда.")
        self.bot.send_message(chat_id=chat_id, text=text, reply_markup={
            'inline_keyboard': [[{'text': '✖️ Cancel' if en else '✖️ Отмена',
                                  'callback_data': 'email_cancel'}]]})


class EmailCodeFlowHandler(BaseCallbackHandler):
    """«🔁 Отправить ещё раз» and «✖️ Отмена» under the code letter."""

    CALLBACK_DATA_EXACT = ['email_resend', 'email_cancel']

    def can_handle(self, callback_data: str) -> bool:
        return callback_data in self.CALLBACK_DATA_EXACT

    def handle(self, update: dict, chat_id: str, user_id: str, **kwargs) -> None:
        from bot.handlers.messages import (
            EMAIL_PURPOSE, PENDING_EMAIL, PENDING_EMAIL_CODE, MessageHandler)
        from bot.services import email_link
        user = self.db.get_user(chat_id)
        lang = user.lang if user else 'ru'
        if kwargs.get('data') == 'email_cancel':
            for pending in (PENDING_EMAIL, PENDING_EMAIL_CODE, EMAIL_PURPOSE):
                pending.pop(chat_id, None)
            self.bot.send_message(chat_id=chat_id, text=(
                'Cancelled.' if lang == 'en' else 'Отменено.'))
            return
        email = email_link.pending_email(self.db, chat_id)
        if not email:
            arm_email_prompt(chat_id, EMAIL_PURPOSE.get(chat_id, 'add'))
            self.bot.send_message(chat_id=chat_id, text=(
                'Send your email once more.' if lang == 'en'
                else 'Пришлите почту ещё раз.'))
            return
        MessageHandler(self.bot, self.db, self.config).send_email_code(
            chat_id, email, lang)
