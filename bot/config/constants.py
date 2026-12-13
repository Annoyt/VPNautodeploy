"""Application constants"""

from enum import Enum


# Byte conversion constants
BYTES_PER_KB = 1024
BYTES_PER_MB = 1024 ** 2
BYTES_PER_GB = 1024 ** 3

# Timeout constants (seconds)
TIMEOUT_API_DEFAULT = 10
TIMEOUT_API_LONG_POLL = 30
TIMEOUT_API_FILE_UPLOAD = 60
TIMEOUT_XUI_API = 30
TIMEOUT_DOCKER_EXEC = 10
TIMEOUT_DB_OPERATION = 5
TIMEOUT_HEALTH_CHECK = 30

# Retry constants
MAX_RETRIES_API = 3
RETRY_DELAY_BASE = 1  # seconds

# VPN defaults
DEFAULT_VPN_PORT = 443
DEFAULT_FLOW = "xtls-rprx-vision"
DEFAULT_SECURITY = "reality"
DEFAULT_FINGERPRINT = "chrome"
DEFAULT_SPX = "/"

# Client download pages (official). The FlClash site preselects the build
# for the visitor's device. There is NO official FlClash on Google Play:
# the official package com.follow.clash is not there, and the Play
# "FlClash" is a different developer's build — never link it.
FLCLASH_DOWNLOAD_URL = "https://chen08209.github.io/FlClash/#download"

# Traffic defaults
DEFAULT_DEMO_TRAFFIC_GB = 10
DEFAULT_DEMO_DAYS = 7
DEFAULT_LIMIT_IP = 1

# Admin constants
MAX_USERNAME_LENGTH = 32
MAX_MESSAGE_LENGTH = 4096


class UserState(str, Enum):
    """User states in state machine"""
    NEW = "new"
    PENDING_DEMO = "pending_demo"
    REJECTED = "rejected"
    PLATFORM_SELECT = "platform_select"
    DEMO = "demo"
    PAID = "paid"
    SUPPORT_TOPIC = "support_topic"
    BANNED = "banned"


class Platform(str, Enum):
    """Supported platforms"""
    ANDROID = "android"
    IOS = "ios"
    WINDOWS = "windows"
    MACOS = "macos"
    LINUX = "linux"
    OTHER = "other"


# State transitions (from -> allowed_to). An admin's ban holds from any
# status (docs/flows/01): since 2026-12-01 anyone can write to support,
# a user who never pressed /start too, and the ban under their ticket
# must hold.
STATE_TRANSITIONS = {
    UserState.NEW: [UserState.PENDING_DEMO, UserState.BANNED],
    UserState.PENDING_DEMO: [UserState.PLATFORM_SELECT, UserState.REJECTED, UserState.BANNED],
    UserState.REJECTED: [UserState.PENDING_DEMO, UserState.BANNED],
    UserState.PLATFORM_SELECT: [UserState.DEMO, UserState.BANNED],
    UserState.DEMO: [UserState.SUPPORT_TOPIC, UserState.PAID, UserState.BANNED],
    UserState.PAID: [UserState.SUPPORT_TOPIC, UserState.BANNED],
    UserState.SUPPORT_TOPIC: [UserState.DEMO, UserState.PAID, UserState.BANNED],
    UserState.BANNED: [UserState.NEW],
}


# Messages by language. Only the welcome is a template here; the other
# screens build their texts where they are sent (AGENTS.md §72).
MESSAGES = {
    'ru': {
        'welcome': (
            "👋 Добро пожаловать в <b>NekoVPN</b>\n\n"
            "🌍 <b>Стабильный доступ без блокировок</b>\n"
            "Автоматическое переключение между протоколами\n"
            "🚀 РФ сайты не ругаются на VPN\n\n"
            "🎁 <b>Демо бесплатно</b> — попробуй сам\n\n"
            "💳 Оплата через Telegram Stars\n"
            "💬 Вопрос или другой способ оплаты — просто напиши сюда, ответим в этом чате.\n\n"
            "На чём будешь пользоваться VPN?"
        ),
    },
    'en': {
        'welcome': (
            "👋 Welcome to <b>NekoVPN</b>\n\n"
            "🌍 <b>Stable access without blocks</b>\n"
            "Auto-switching between protocols\n"
            "🚀 RU sites work fine with VPN\n\n"
            "🎁 <b>Free demo</b> — try it yourself\n\n"
            "💳 Payment via Telegram Stars\n"
            "💬 A question, or another way to pay? Just write here: we answer in this chat.\n\n"
            "Which device will you use the VPN on?"
        ),
    }
}

