"""NekoVPN straight to exit, past entry (AGENTS.md §81; IMPROVEMENT_PLAN G4,
and the testers' way to a unit, G1 step 2).

Since 2026-12-15 entry's address is filtered from Russia: TCP opens, the
client's first payload never arrives. Only connections in which the server
speaks first pass, and only the NekoVPN app can wait for that (§62). On
2026-12-23 every living user hung on one port of entry's front. Exit's own
address behaves the same way from Russian home networks (12 of 12 open TCP,
10 of 12 hang in TLS, all 12 got their bytes to exit's sshd, which speaks
first), so the same front on exit gives the app a second way that shares
nothing with entry:

    app -> exit:SF_EXIT_PORT (scripts/server_first_front.py, PROXY v2)
        -> 172.17.0.1:<unit's port> (a unit: xray, VLESS + Reality, §77)

VLESS carries UDP, so calls have a server again: ShadowTLS carries none, and
hy2 is UDP to entry.

``server_for`` gives the profile builder the server's parameters, or None:
the settings are not all there, the unit does not carry this user
(``units.carries``: the agent's own list), or it does not run. The unit's
public half (pbk, short ids, SNI) is what its agent last reported. Never
raises: a failed read costs this one server, never the profile.
"""

import hashlib
import logging
import re
from typing import Optional

from bot.services import units

logger = logging.getLogger(__name__)

NODE = 'exit'
# The server's cascade protocol in a profile: no telemetry protocol and no
# name DPIMonitor demotes, like the '-sf' twins.
PROTOCOL = 'exit-sf'
# What people read in /onlines, a report's facts and the /sos answer: the
# server's name in the app ends with ``-exit-sf``.
LABEL = 'Reality (exit-sf)'

_HOST = re.compile(r'^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$')
_PBK = re.compile(r'^[A-Za-z0-9_-]{43}$')           # an x25519 key, base64url
_SID = re.compile(r'^([0-9a-f]{2}){1,8}$')
_FLOWS = ('', 'xtls-rprx-vision')


def configured(config) -> Optional[tuple]:
    """``(host, port, unit)`` from the settings, or None when any is empty or
    unusable."""
    host = str(getattr(config, 'SF_EXIT_HOST', '') or '').strip()
    port = str(getattr(config, 'SF_EXIT_PORT', '') or '').strip()
    unit = str(getattr(config, 'SF_EXIT_UNIT', '') or '').strip()
    if not (_HOST.fullmatch(host) and port.isdigit() and 0 < int(port) < 65536
            and units.NAME_RE.fullmatch(unit)):
        return None
    return host, int(port), unit


def _first_name(names) -> Optional[str]:
    if isinstance(names, list) and names and isinstance(names[0], str) \
            and _HOST.fullmatch(names[0]):
        return names[0]
    return None


def server_for(db, config, user) -> Optional[dict]:
    """``{host, port, sni, public_key, short_id, flow}`` of the direct server
    for this user, or None."""
    where = configured(config)
    if where is None:
        return None
    host, port, unit = where
    try:
        if not units.carries(db, user):
            return None
        public = units.running_public(db, NODE, unit)
    except Exception as e:                  # noqa: BLE001 - one server, never the profile
        logger.warning(f'exit_direct: not looked ({type(e).__name__}), no direct server')
        return None
    if public is None:
        return None
    sni = _first_name(public.get('sni'))
    pbk = public.get('pbk')
    sids = [s for s in (public.get('sids') or []) if isinstance(s, str) and _SID.fullmatch(s)] \
        if isinstance(public.get('sids'), list) else []
    flow = public.get('flow') or ''
    if not (sni and isinstance(pbk, str) and _PBK.fullmatch(pbk) and sids and flow in _FLOWS
            and public.get('security') == 'reality' and public.get('network') == 'tcp'):
        logger.warning(f'exit_direct: unit {unit} reported no usable public half')
        return None
    # One short id per user, the same on every refresh: a profile that
    # changed at each fetch would restart the app's core for nothing.
    pick = int(hashlib.sha256(str(user.uuid).strip().lower().encode()).hexdigest()[:8], 16)
    return {'host': host, 'port': port, 'sni': sni, 'public_key': pbk,
            'short_id': sids[pick % len(sids)], 'flow': flow}
