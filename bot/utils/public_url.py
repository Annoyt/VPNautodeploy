"""The bot's public addresses (AGENTS.md §60, §63).

``WEBAPP_URL`` is the admins' dashboard (the Telegram Mini App, /admin).
``SUB_PUBLIC_URL`` is what users fetch: subscription links, the profiles' lists
and providers, the app's telemetry, /open, /app and /apk (sing-box's rule sets
come from entry's own address, ``direct_base_url``). Empty, it is
``WEBAPP_URL``, which is how the bot ran until 2026-11-18. That day exit's
IPv4 was blocked from Russia and the users' address had to move to entry,
while the dashboard stayed where it was.

``ENTRY_PUBLIC_HOST`` is where users' clients connect for the protocols built
from entry's own address. Empty, it is ``ENTRY_NODE_IP``. On 2026-11-19
AdminVPS moved entry from 130.49.146.10 to 157.22.231.40, and Reality in every
profile named the old address; with a host name here, the next move is a DNS
change.

``SUB_MIRROR_URLS`` are other addresses of the same ``/sub``. Since 2026-12-23
``SUB_PUBLIC_URL`` is one of them, a mirror behind Cloudflare (§81).
"""

from urllib.parse import urlsplit


def public_base_url(config) -> str:
    """Base URL for what users fetch, without a trailing slash; ``''`` when
    the bot knows no public address. A value that is not a string (a test's
    bare Mock) counts as unset."""
    for name in ('SUB_PUBLIC_URL', 'WEBAPP_URL'):
        value = getattr(config, name, '')
        if isinstance(value, str) and value.strip():
            return value.strip().rstrip('/')
    return ''


def direct_base_url(config) -> str:
    """``public_base_url`` for what does not fit through Cloudflare: from
    Russia a connection to it freezes after 16-20 KB (§55), and sing-box does
    not start at all with half a rule set. The first of the public address and
    ``SUB_MIRROR_URLS`` on entry's own host; the public address when none is."""
    own = str(entry_public_host(config) or '').lower()
    mirrors = getattr(config, 'SUB_MIRROR_URLS', '')
    urls = [public_base_url(config)] + (mirrors.split(',') if isinstance(mirrors, str) else [])
    for url in (u.strip().rstrip('/') for u in urls):
        try:
            if url.startswith('https://') and own and urlsplit(url).hostname == own:
                return url
        except ValueError:                     # e.g. a bracket that never closes
            continue
    return public_base_url(config)


def entry_public_host(config):
    """The address users' clients connect to for the protocols built from
    entry's own address: Reality and its server-first twin, the SSH path
    through entry, the RU-zone egress, xhr and the share links. An IP or a
    host name.

    ``ENTRY_PUBLIC_HOST`` when it is a non-empty string; otherwise exactly what
    the builders read before it existed (``ENTRY_NODE_IP or ''``), so a config
    without it builds the same bytes."""
    value = getattr(config, 'ENTRY_PUBLIC_HOST', '')
    if isinstance(value, str) and value.strip():
        return value.strip()
    return getattr(config, 'ENTRY_NODE_IP', '') or ''
