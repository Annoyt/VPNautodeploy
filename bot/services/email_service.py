"""Backup key delivery over email — a relay client, not a mail server.

Why no local MTA: the entry node's IP has no PTR record and zero sender
reputation, so direct-to-MX mail from it is rejected outright by Gmail
(mandatory PTR since 2024) and lands in spam everywhere else. All
submission ports (587/465/2525) are open outbound, so the lightest
setup that actually delivers is plain smtplib talking to an external
relay (Gmail app-password, Brevo, SMTP2GO, ...) — zero daemons on the
box, deliverability is the relay's problem.

Config lives in .env: SMTP_HOST/SMTP_PORT/SMTP_USER/SMTP_PASSWORD/
SMTP_FROM. With SMTP_HOST empty the feature is dormant and callers
should degrade gracefully (is_configured() → False). SMTP_HOST is the name
on the relay's certificate: a relay that does not prove it gets neither
the password nor the letter (§91).

Callers run send_key() on a worker thread — an SMTP handshake takes
seconds and the polling loop must never wait on it (same lesson as the
/ai agent turns).
"""

from __future__ import annotations

import logging
import smtplib
import ssl
from email.mime.text import MIMEText
from email.utils import formataddr

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_S = 20


def _key_email(sub_url: str, lang: str, platform: str = None) -> tuple[str, str]:
    """(subject, plain-text body) for the key letter.

    Plain text on purpose: HTML from a fresh sender scores worse with
    spam filters. The instructions are written for a first-time user
    who has never seen a VPN client — every step names the exact
    button to tap.

    iOS gets its own variant with Clash Mi, the one iPhone app we name
    (AGENTS.md §69): the RU App Store pulled Hiddify and Happ. The general
    letter names one app per device, NekoVPN, FlClash and Clash Mi, which
    all read the Clash profile: the key is ``sub_url?format=clash``
    (AGENTS.md §72). ``sub_url`` is the plain subscription URL, no query.
    """
    clash_url = f'{sub_url}?format=clash'
    from bot.services.neko_client import CLASH_MI_URL
    if platform == 'ios':
        if lang == 'en':
            subject = "Your NekoVPN access key + iPhone setup guide"
            body = (
                "Hi! This letter contains your personal VPN access key and a\n"
                "step-by-step iPhone setup guide. It takes about 2 minutes.\n"
                "\n"
                "=== YOUR KEY (subscription link) ===\n"
                f"{clash_url}\n"
                "\n"
                "=== SETUP (step by step) ===\n"
                "1. Install the free Clash Mi app from the App Store:\n"
                f"   {CLASH_MI_URL}\n"
                "   (or search \"Clash Mi\" in the App Store)\n"
                "\n"
                "2. Copy the whole key link above (the long line starting\n"
                "   with https://). Tap and hold it, then choose \"Copy\".\n"
                "\n"
                "3. Open Clash Mi: \"My Profiles\" → \"+\" →\n"
                "   \"Import From Clipboard\" → \"Save\".\n"
                "\n"
                "4. A profile appears. Turn the VPN on in Clash Mi.\n"
                "   When it shows connected you are done.\n"
                "\n"
                "=== GOOD TO KNOW ===\n"
                "- Don't change any settings - it's tuned already.\n"
                "- The subscription refreshes itself every 6 hours, so\n"
                "  server changes arrive automatically.\n"
                "- Keep this letter. The link keeps working, so you can set\n"
                "  up a new phone anytime, even if the Telegram bot is down.\n"
                "- Not connecting? Try mobile data instead of Wi-Fi (a\n"
                "  different network is often blocked differently).\n"
            )
        else:
            subject = "Ваш ключ доступа NekoVPN + инструкция для iPhone"
            body = (
                "Привет! В этом письме — ваш личный ключ доступа к VPN и\n"
                "пошаговая инструкция для iPhone. Займёт около 2 минут.\n"
                "\n"
                "=== ВАШ КЛЮЧ (ссылка-подписка) ===\n"
                f"{clash_url}\n"
                "\n"
                "=== НАСТРОЙКА (по шагам) ===\n"
                "1. Установите бесплатное приложение Clash Mi из App Store:\n"
                f"   {CLASH_MI_URL}\n"
                "   (или поиск \"Clash Mi\" в App Store)\n"
                "\n"
                "2. Скопируйте ссылку-ключ целиком (длинная строка выше,\n"
                "   начинается с https://). Нажмите и удерживайте её,\n"
                "   затем выберите \"Копировать\".\n"
                "\n"
                "3. Откройте Clash Mi: \"Профили\" → \"+\" →\n"
                "   \"Импорт из буфера обмена\" → \"Сохранить\".\n"
                "\n"
                "4. Появится профиль. Включите VPN в Clash Mi.\n"
                "   Подключились — готово.\n"
                "\n"
                "=== ПОЛЕЗНО ЗНАТЬ ===\n"
                "- Ничего в настройках менять не нужно, всё уже настроено.\n"
                "- Подписка обновляется сама каждые 6 часов — изменения\n"
                "  серверов приезжают автоматически.\n"
                "- Сохраните это письмо. Ссылка остаётся рабочей: сможете\n"
                "  настроить новый телефон когда угодно, даже если\n"
                "  Telegram-бот будет недоступен.\n"
                "- Не подключается? Попробуйте мобильный интернет вместо\n"
                "  Wi-Fi (другая сеть часто блокируется иначе).\n"
            )
        return subject, body

    # Android, computers and anything else: one key for every app we name,
    # the Clash profile (AGENTS.md §72). On Android and Windows (§84) the app
    # page adds it to NekoVPN by itself; it lives next to /sub, under the
    # same token.
    from bot.config.constants import FLCLASH_DOWNLOAD_URL
    from bot.services.neko_client import RELEASES_URL
    app_url = (sub_url.replace('/sub/', '/app/', 1) if '/sub/' in sub_url
               else RELEASES_URL)
    if lang == 'en':
        subject = "Your NekoVPN access key + setup guide"
        body = (
            "Hi! This letter contains your personal VPN access key and a\n"
            "step-by-step setup guide. It takes about 2 minutes.\n"
            "\n"
            "=== YOUR KEY (subscription link) ===\n"
            f"{clash_url}\n"
            "\n"
            "=== SETUP (step by step) ===\n"
            "1. Install the free app and add the key:\n"
            "   - Android and Windows: open this page\n"
            f"     {app_url}\n"
            "     Download NekoVPN there, start it, then tap \"Add\n"
            "     subscription\" on the page: the app adds the key by itself.\n"
            "     Windows warns that the publisher is unknown: \"More info\",\n"
            "     then \"Run anyway\".\n"
            "   - macOS, Linux: FlClash from its official site\n"
            f"     {FLCLASH_DOWNLOAD_URL}\n"
            "     In FlClash: \"Profiles\" → \"+\" → \"URL\" → paste the key.\n"
            "   - iPhone/iPad: Clash Mi from the App Store\n"
            f"     {CLASH_MI_URL}\n"
            "     In Clash Mi: \"My Profiles\" → \"+\" → \"Import From\n"
            "     Clipboard\" → \"Save\".\n"
            "\n"
            "2. To paste the key, copy the whole link above (the long line\n"
            "   starting with https://): tap and hold it, then \"Copy\".\n"
            "\n"
            "3. Turn the VPN on in the app. When it shows connected you\n"
            "   are done.\n"
            "\n"
            "=== GOOD TO KNOW ===\n"
            "- Don't change any settings - it's tuned already.\n"
            "- Keep this letter. The link keeps working, so you can set\n"
            "  up a new phone anytime, even if the Telegram bot is down.\n"
            "- Not connecting? Close the app fully and reopen it, or try\n"
            "  mobile data instead of Wi-Fi (a different network is often\n"
            "  blocked differently).\n"
        )
    else:
        subject = "Ваш ключ доступа NekoVPN + инструкция"
        body = (
            "Привет! В этом письме — ваш личный ключ доступа к VPN и\n"
            "пошаговая инструкция по настройке. Займёт около 2 минут.\n"
            "\n"
            "=== ВАШ КЛЮЧ (ссылка-подписка) ===\n"
            f"{clash_url}\n"
            "\n"
            "=== НАСТРОЙКА (по шагам) ===\n"
            "1. Установите бесплатное приложение и добавьте ключ:\n"
            "   - Android и Windows: откройте страницу\n"
            f"     {app_url}\n"
            "     Скачайте там NekoVPN, запустите его, затем нажмите на\n"
            "     странице \"Добавить подписку\" — приложение добавит ключ\n"
            "     само. Windows предупредит, что издатель неизвестен:\n"
            "     \"Подробнее\", затем \"Выполнить в любом случае\".\n"
            "   - macOS, Linux: FlClash с официального сайта\n"
            f"     {FLCLASH_DOWNLOAD_URL}\n"
            "     В FlClash: \"Профили\" → \"+\" → \"URL\" → вставьте ключ.\n"
            "   - iPhone/iPad: Clash Mi из App Store\n"
            f"     {CLASH_MI_URL}\n"
            "     В Clash Mi: \"Профили\" → \"+\" → \"Импорт из буфера\n"
            "     обмена\" → \"Сохранить\".\n"
            "\n"
            "2. Чтобы вставить ключ, скопируйте ссылку целиком (длинная\n"
            "   строка выше, начинается с https://): нажмите и удерживайте\n"
            "   её, затем выберите \"Копировать\".\n"
            "\n"
            "3. Включите VPN в приложении. Подключились — готово.\n"
            "\n"
            "=== ПОЛЕЗНО ЗНАТЬ ===\n"
            "- Ничего в настройках менять не нужно, всё уже настроено.\n"
            "- Сохраните это письмо. Ссылка остаётся рабочей: сможете\n"
            "  настроить новый телефон когда угодно, даже если\n"
            "  Telegram-бот будет недоступен.\n"
            "- Не подключается? Полностью закройте приложение и откройте\n"
            "  заново, или попробуйте мобильный интернет вместо Wi-Fi\n"
            "  (другая сеть часто блокируется иначе).\n"
        )
    return subject, body


class EmailService:
    """Thin SMTP-submission client for one-off transactional mail."""

    def __init__(self, config) -> None:
        self.host = (getattr(config, 'SMTP_HOST', '') or '').strip()
        try:
            self.port = int(getattr(config, 'SMTP_PORT', 587) or 587)
        except (TypeError, ValueError):
            self.port = 587
        self.user = (getattr(config, 'SMTP_USER', '') or '').strip()
        self.password = getattr(config, 'SMTP_PASSWORD', '') or ''
        self.from_addr = (getattr(config, 'SMTP_FROM', '') or '').strip() or self.user
        self.from_name = (getattr(config, 'SMTP_FROM_NAME', '') or '').strip() or 'NekoVPN'

    def is_configured(self) -> bool:
        return bool(self.host and self.from_addr)

    def send_key(self, to_addr: str, sub_url: str, lang: str = 'ru',
                 platform: str = None) -> bool:
        """Send the backup-key letter. Returns True on relay acceptance.

        ``platform`` selects the iPhone variant (Clash Mi) when 'ios'.
        """
        subject, body = _key_email(sub_url, lang, platform)
        return self._send(to_addr, subject, body)

    def send_notice(self, to_addr: str, subject: str, body: str, *,
                    in_reply_to: str = None) -> bool:
        """Plain transactional notice (quota warnings, renewals, request
        replies) for users whose only channel is email. Same relay path
        as the key letter; no per-user rate limit — callers de-dupe.
        ``in_reply_to`` (the incoming Message-ID) threads a reply under
        the user's letter in clients that thread by reference.
        """
        return self._send(to_addr, subject, body, in_reply_to=in_reply_to)

    def _send(self, to_addr: str, subject: str, body: str, *,
              in_reply_to: str = None) -> bool:
        if not self.is_configured():
            logger.warning("email: SMTP_HOST not configured, drop send")
            return False
        msg = MIMEText(body, 'plain', 'utf-8')
        msg['Subject'] = subject
        msg['From'] = formataddr((self.from_name, self.from_addr))
        msg['To'] = to_addr
        if in_reply_to:
            msg['In-Reply-To'] = in_reply_to
            msg['References'] = in_reply_to
        try:
            # Port 465 is implicit TLS; everything else is submission
            # with STARTTLS (mandatory — creds never travel plaintext).
            # smtplib left to itself takes any certificate (§91).
            tls = ssl.create_default_context()
            if self.port == 465:
                server = smtplib.SMTP_SSL(self.host, self.port, timeout=SMTP_TIMEOUT_S,
                                          context=tls)
            else:
                server = smtplib.SMTP(self.host, self.port, timeout=SMTP_TIMEOUT_S)
            with server:
                if self.port != 465:
                    server.starttls(context=tls)
                if self.user:
                    server.login(self.user, self.password)
                server.sendmail(self.from_addr, [to_addr], msg.as_string())
            logger.info(f"email: key letter accepted by relay for {to_addr[:3]}***")
            return True
        except (smtplib.SMTPException, OSError) as e:
            logger.warning(f"email: send failed: {e}")
            return False
