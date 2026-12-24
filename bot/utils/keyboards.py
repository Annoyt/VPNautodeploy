"""Keyboards that several screens share (AGENTS.md §72).

The device row is the one place a user names their device: at /start, where
pressing it is the demo request; after an approval that came without one; in
«📱 Другое устройство» on the key card. A computer is 'windows': its card
leads with NekoVPN for Windows and names FlClash for macOS and Linux (§84).
"""

# What the device row offers, in its order. Old buttons may still carry
# 'macos', 'linux' or 'other'; the key card treats them as a computer.
DEVICE_PLATFORMS = ('android', 'ios', 'windows')
KNOWN_PLATFORMS = ('android', 'ios', 'windows', 'macos', 'linux', 'other')


def is_en(lang) -> bool:
    return lang == 'en'


def device_row(prefix: str, lang) -> list:
    """«📱 Android · 🍎 iPhone · 💻 Компьютер»; each button's callback is
    ``<prefix>:<platform>`` (request_demo, platform or setplat)."""
    computer = '💻 Computer' if is_en(lang) else '💻 Компьютер'
    return [{'text': '📱 Android', 'callback_data': f'{prefix}:android'},
            {'text': '🍎 iPhone', 'callback_data': f'{prefix}:ios'},
            {'text': computer, 'callback_data': f'{prefix}:windows'}]


def welcome_keyboard(lang) -> dict:
    """/start for a new user, and the reminder to one who did not start:
    the device row is the demo request, then the mail login. No support
    button (the owner, 2026-12-01): any message to the bot reaches support."""
    return {'inline_keyboard': [
        device_row('request_demo', lang),
        [{'text': ('📧 I registered by email' if is_en(lang)
                   else '📧 Я регистрировался через почту'),
          'callback_data': 'email_login'}],
    ]}


def platform_keyboard(lang) -> dict:
    """After an approval that came without a device, and the reminder to a
    user who has not named one: the key comes right after the tap."""
    return {'inline_keyboard': [device_row('platform', lang)]}
