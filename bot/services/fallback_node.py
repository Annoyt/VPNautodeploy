"""Fallback VPN node (DE) for paid users.

Why
---
The whole main cascade (entry+exit) sits behind one provider pair. When
it degrades — РКН pressure on the entry IP, hoster network flaps,
whatever — paid users need a second, fully independent server to switch
to. This service provisions them on the reserve x-ui panel (mytherm,
<reserve-node-ip>) and the subscription builder adds the extra outbound.

Design
------
- **Lazy provisioning**: on a paid user's ``/sub`` fetch we check their
  email on the fallback inbound and add the client if missing — in the
  background, /sub never waits for the panel. No changes to the
  key-issuance flow, and users who never fetch /sub never touch the
  reserve panel.
- **Payers only, until the paid-until date** (``reserve_allowed``), not
  the status alone. A lapsed payer keeps status 'paid', and the reserve's
  client has no expiry of its own (``expiryTime`` 0). A ticket
  ('support_topic') counts only as a payer's: one with a paid-until date
  or with 'paid' before it, the RU-zone's rule (``ru_exit.is_eligible``,
  which xhr and the SSH exit ask too). A demo user with an open ticket
  gets no reserve.
- **Closed is taken off.** The profile of a user the reserve is closed to
  (``reserve_closed``: a lapsed payer, a demo user's ticket) carries no
  reserve, and their /sub or /kit takes the client off the panel in the
  same background call (``sync_client``). A payment brings it back on the
  next fetch, with the same uuid. An hourly sweep (``sweep``) takes off
  the clients that no fetch reaches: a payer whose app stopped asking for
  the profile, a demo user whose ticket closed.
- **Same uuid as the main system** — one credential per user, revocation
  is a delete-by-uuid mirroring ``user_lifecycle.revoke_user_key``.
- **Panel is 2.8.x**: form login → session cookie, classic
  ``/panel/api/inbounds/addClient`` / ``delClient/<uuid>`` endpoints, no
  CSRF dance (unlike the 3.5 panel on the exit node).
- Self-signed panel cert → ``verify=False`` scoped to this session only.
- **What the log shows**: a refused login writes the panel's status code
  and nothing else, and every sweep writes how it ended. A sweep that
  removed nothing can be told from one that never read the panel.

Config (all optional — empty host disables everything):
    FALLBACK_NODE_HOST          client-facing address (<reserve-node-ip>)
    FALLBACK_NODE_PORT          443
    FALLBACK_NODE_SNI           reality serverName (www.google.com)
    FALLBACK_NODE_PBK           reality public key
    FALLBACK_NODE_SID           reality short id
    FALLBACK_NODE_XUI_URL       panel base (https://host:2026)
    FALLBACK_NODE_XUI_BASE_PATH panel webBasePath (/sub)
    FALLBACK_NODE_XUI_USER / FALLBACK_NODE_XUI_PASS
    FALLBACK_NODE_INBOUND_ID    inbound to attach clients to (1)
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
from types import SimpleNamespace
from typing import Optional

import requests
import urllib3

from bot.services import tls_fingerprint, user_status

logger = logging.getLogger(__name__)

# The statuses that can hold the reserve at all (ru_exit.RU_ZONE_STATUSES
# is the same set). Not enough on their own: ``reserve_allowed`` narrows
# them down to payers before the paid-until date, and a ticket to a
# payer's. Stricter than PAID_USER_STATUSES in callbacks/user.py, which
# lets a demo user keep the paid protocols while a ticket is open.
FALLBACK_ALLOWED_STATUSES = ('paid', 'support_topic')

# The bot's users the sweep weighs: the columns ru_exit's server list reads
# on prod every two minutes (prod's older users table has them all).
_SWEEP_SQL = (
    "SELECT chat_id, uuid, status, subscription_expiry, previous_state "
    "FROM users WHERE uuid IS NOT NULL AND uuid != ''"
)


def _closed_reason(user) -> str:
    """Why a client goes, for the log and the sweep's audit row."""
    status = getattr(user, 'status', None)
    if user_status.is_payer(user):
        until = getattr(user, 'subscription_expiry', None)
        return f'paid until {str(until or "")[:10]}'
    if status == 'support_topic':
        before = getattr(user, 'previous_state', None)
        return f'status support_topic, previous_state {before or "-"}'
    return f'status {status or "-"}'


# Membership re-check interval per user. The /sub handler calls
# ensure_client on every paid fetch; without this cache each refresh of
# every paid user costs a panel login + GET. Clients don't vanish from the
# panel on their own (revocation goes through remove_client, which drops
# the entry), so a 10-minute "known good" window is safe.
_ENSURE_CACHE_TTL = 600

# One panel request: the connect, then each read.
_PANEL_TIMEOUT_S = 15

# After the panel did not answer at all, ensure_client leaves it alone for
# this long: a blackholed panel costs one timeout per window, not one per
# paid user. An answer, even an error, is no reason to skip — that panel is
# up, and the next call may well succeed.
_PANEL_SKIP_S = 60

# requests' "the panel did not answer": refused, reset, TLS or DNS failure
# (ConnectionError) and connect or read timeouts (Timeout).
_UNREACHABLE = (requests.exceptions.ConnectionError, requests.exceptions.Timeout)


def _reserve_for(user, now=None) -> Optional[bool]:
    """``reserve_allowed``'s answer, None when the user's fields could not
    be read: the sweep removes a client only on a definite False."""
    try:
        return bool(user_status.is_payer(user) and not user_status.lapsed(user, now))
    except Exception as e:
        logger.warning(f'fallback_node: reserve check failed: {e}')
        return None


def reserve_allowed(user, now=None) -> bool:
    """Does this user's profile carry the reserve, and may they have a
    client on its panel? A payer (``user_status.is_payer``: status 'paid',
    or a ticket with a paid-until date or with 'paid' before it) who has
    not lapsed (``user_status.lapsed``: the paid-until date has passed,
    what the menu shows as «⌛ Подписка закончилась»). No date, or one that
    does not parse, is no limit. The RU-zone's rule, ``ru_exit.is_eligible``,
    which xhr and the SSH exit ask too: a test holds the two equal. It is
    not called here because it answers False when a field cannot be read,
    and the sweep keeps a client then (``_reserve_for``). A demo user with
    an open ticket gets no reserve, the owner's decision of 2026-12-02.

    A lapsed payer keeps status 'paid': the exit panel's expiry is what
    switches their main key off. The reserve's client has no expiry, so with
    the status alone a lapsed payer kept a working server. Never raises."""
    return _reserve_for(user, now) is True


def reserve_closed(user, now=None) -> bool:
    """A status of ``FALLBACK_ALLOWED_STATUSES`` that ``reserve_allowed``
    turns down: a lapsed payer, or a ticket that is not a payer's (a demo
    user's). Their own /sub or /kit takes their client off the reserve's
    panel (``sync_client``). False when the user's fields could not be
    read. A demo user without a ticket is not asked about here: their /sub
    never asks the panel, and the hourly sweep takes off what is left
    there. Never raises."""
    try:
        return (getattr(user, 'status', None) in FALLBACK_ALLOWED_STATUSES
                and _reserve_for(user, now) is False)
    except Exception as e:
        logger.warning(f'fallback_node: reserve check failed: {e}')
        return False



class FallbackNodeService:
    """Provisioning + outbound builder for the reserve node."""

    # The membership cache belongs to the process, not to an instance:
    # /sub and /kit build a fresh service for every request, so a cache on
    # the instance never hit and every paid /sub fetch logged into the
    # reserve panel. uuid -> (time.monotonic() of the panel check, result).
    # Keyed by uuid, not email: a re-keyed user keeps the email, and the
    # new uuid must be provisioned. Plain dict get/set/pop, atomic under
    # the GIL; two fetches of one user racing past a miss cost a second,
    # idempotent check. Size: one entry per paid uuid that fetched /sub
    # since the process started.
    _ensure_cache: dict = {}
    # uuid -> time.monotonic() of a drop_client check that left no client of
    # this uuid on the panel, reused for _ENSURE_CACHE_TTL like the cache
    # above. ensure_client clears it when it finds or adds the client.
    _drop_cache: dict = {}
    # time.monotonic() before which ensure_client does not call the panel
    # (_PANEL_SKIP_S). On the class like the cache: one panel, one window.
    _panel_skip_until: float = 0.0

    def __init__(self, config):
        self.config = config

    # ----- config accessors -----

    def _cfg(self, name: str, default: str = '') -> str:
        return (getattr(self.config, name, default) or default)

    @property
    def enabled(self) -> bool:
        return bool(self._cfg('FALLBACK_NODE_HOST') and self._cfg('FALLBACK_NODE_PBK'))

    @property
    def _api_configured(self) -> bool:
        return bool(
            self._cfg('FALLBACK_NODE_XUI_URL')
            and self._cfg('FALLBACK_NODE_XUI_PASS')
        )

    def _base(self) -> str:
        url = self._cfg('FALLBACK_NODE_XUI_URL').rstrip('/')
        path = self._cfg('FALLBACK_NODE_XUI_BASE_PATH', '/sub').strip('/')
        return f'{url}/{path}' if path else url

    def _inbound_id(self) -> int:
        try:
            return int(self._cfg('FALLBACK_NODE_INBOUND_ID', '1'))
        except (ValueError, TypeError):
            return 1

    # ----- outbound -----

    def build_outbound(self, user) -> Optional[dict]:
        """Sing-box VLESS+Reality outbound for the reserve node.

        No flow — the reserve inbound's clients don't use vision. The
        tag suffix ``-de`` marks the German exit in the client's list.
        """
        if not self.enabled:
            return None
        uuid = getattr(user, 'uuid', None)
        email = getattr(user, 'email', None) or ''
        if not uuid:
            return None
        try:
            port = int(self._cfg('FALLBACK_NODE_PORT', '443'))
        except (ValueError, TypeError):
            port = 443
        sni = self._cfg('FALLBACK_NODE_SNI', 'www.google.com')
        ob = {
            'type': 'vless',
            'tag': f'{email.split("@")[0]}-de',
            'server': self._cfg('FALLBACK_NODE_HOST'),
            'server_port': port,
            'uuid': uuid,
            'packet_encoding': 'xudp',
            'tls': {
                'enabled': True,
                'server_name': sni,
                'utls': {'enabled': True,
                         'fingerprint': tls_fingerprint.for_user(self.config, uuid)},
                'reality': {
                    'enabled': True,
                    'public_key': self._cfg('FALLBACK_NODE_PBK'),
                    'short_id': self._cfg('FALLBACK_NODE_SID'),
                },
            },
        }
        return ob

    # ----- panel API -----

    def _new_session(self) -> requests.Session:
        s = requests.Session()
        s.verify = False
        # The panel call must go DIRECT — the bot's HTTPS_PROXY is for
        # api.telegram.org only, and tinyproxy's ConnectPort allowlist
        # (443/563) would 403 our :2026 CONNECT anyway.
        s.trust_env = False
        return s

    def _login(self, s: requests.Session) -> bool:
        """True once the panel lets the bot in. A panel that answers and
        says no is logged with its status code and nothing else: the
        panel's words and the bot's credentials stay out of the log. Every
        caller (ensure_client, drop_client, sweep, remove_client) logs in
        first, so a changed password shows in bot.log by the next hourly
        sweep at the latest."""
        try:
            r = s.post(
                f'{self._base()}/login',
                data={
                    'username': self._cfg('FALLBACK_NODE_XUI_USER', 'admin'),
                    'password': self._cfg('FALLBACK_NODE_XUI_PASS'),
                },
                timeout=_PANEL_TIMEOUT_S,
            )
            if r.status_code == 200 and r.json().get('success') is True:
                return True
            answer = f'HTTP {r.status_code}' + (', success false' if r.status_code == 200 else '')
            logger.warning(f'fallback_node: panel did not let the bot in ({answer})')
            return False
        except _UNREACHABLE:
            raise   # no answer at all: ensure_client skips the panel for a while
        except Exception as e:
            logger.warning(f'fallback_node: panel login failed: {e}')
            return False

    def _get_client_uuids(self, s: requests.Session) -> dict:
        """email → uuid map of the fallback inbound."""
        r = s.get(f'{self._base()}/panel/api/inbounds/get/{self._inbound_id()}',
                  timeout=_PANEL_TIMEOUT_S)
        obj = r.json().get('obj') or {}
        settings = obj.get('settings') or '{}'
        if isinstance(settings, str):
            settings = json.loads(settings)
        return {c.get('email'): c.get('id') for c in settings.get('clients', [])}

    @classmethod
    def _cached(cls, uuid: str) -> Optional[bool]:
        """The panel's answer for this uuid while it is fresh, else None."""
        hit = cls._ensure_cache.get(uuid)
        if hit is None or time.monotonic() - hit[0] >= _ENSURE_CACHE_TTL:
            return None
        return hit[1]

    @classmethod
    def _remember(cls, uuid: str, result: bool) -> None:
        cls._ensure_cache[uuid] = (time.monotonic(), result)
        if result:
            cls._drop_cache.pop(uuid, None)

    @classmethod
    def _forget(cls, uuid: str) -> None:
        cls._ensure_cache.pop(uuid, None)

    @classmethod
    def _dropped(cls, uuid: str) -> bool:
        """A fresh drop_client check left no client of this uuid."""
        at = cls._drop_cache.get(uuid)
        return at is not None and time.monotonic() - at < _ENSURE_CACHE_TTL

    @classmethod
    def _remember_dropped(cls, uuid: str) -> None:
        cls._drop_cache[uuid] = time.monotonic()

    @classmethod
    def _panel_skipped(cls) -> bool:
        return time.monotonic() < cls._panel_skip_until

    @classmethod
    def _skip_panel(cls) -> None:
        cls._panel_skip_until = time.monotonic() + _PANEL_SKIP_S

    def ensure_client(self, user) -> bool:
        """Provision the user on the reserve node if missing. Idempotent.

        Returns True when the client is present (already or just added).
        Any panel failure is logged and returns False — the caller still
        emits the outbound; the client will just fail until the next
        /sub refresh retries provisioning. A failure is not cached, so
        that next refresh asks the panel again; a definite answer
        (present, or the email taken by another uuid) is reused for
        ``_ENSURE_CACHE_TTL`` seconds. A panel that did not answer at all
        is not asked by any call for ``_PANEL_SKIP_S`` seconds.
        """
        email = getattr(user, 'email', None)
        uuid = getattr(user, 'uuid', None)
        if not (self.enabled and self._api_configured and email and uuid):
            return False

        cached = self._cached(uuid)
        if cached is not None:
            return cached
        if self._panel_skipped():
            return False

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            s = self._new_session()
            if not self._login(s):
                return False
            existing = self._get_client_uuids(s)
            if existing.get(email) == uuid:
                self._remember(uuid, True)
                return True
            if email in existing:
                logger.warning(
                    f'fallback_node: {email} exists with a different uuid, '
                    'leaving as-is'
                )
                self._remember(uuid, False)
                return False
            client = {
                'id': uuid, 'flow': '', 'email': email,
                'limitIp': 0, 'totalGB': 0, 'expiryTime': 0,
                'enable': True, 'tgId': '', 'subId': '',
            }
            r = s.post(
                f'{self._base()}/panel/api/inbounds/addClient',
                json={'id': self._inbound_id(), 'settings': json.dumps({'clients': [client]})},
                timeout=_PANEL_TIMEOUT_S,
            )
            ok = r.status_code == 200 and r.json().get('success') is True
            if ok:
                self._remember(uuid, True)
                logger.info(f'fallback_node: provisioned {email}')
            else:
                logger.warning(f'fallback_node: addClient failed: {r.json().get("msg")}')
            return ok
        except _UNREACHABLE as e:
            self._skip_panel()
            logger.warning(
                f'fallback_node: panel did not answer ({e}) — provisioning '
                f'skips it for {_PANEL_SKIP_S}s')
            return False
        except Exception as e:
            logger.warning(f'fallback_node: ensure_client failed for {email}: {e}')
            return False

    def sync_client(self, user, now=None) -> Optional[bool]:
        """The reserve's panel follows ``reserve_allowed``: a user the
        reserve is for gets their client (``ensure_client``), one it is
        closed to (``reserve_closed``: a lapsed payer, a demo user's ticket)
        loses it (``drop_client``). None for anyone else, without a panel
        call. /sub (in the background) and /kit call this."""
        if reserve_allowed(user, now):
            return self.ensure_client(user)
        if reserve_closed(user, now):
            return self.drop_client(user)
        return None

    def drop_client(self, user) -> bool:
        """Take the client of a user the reserve is closed to
        (``reserve_closed``: a lapsed payer, a demo user's ticket) off its
        panel. Idempotent.

        True when the panel has no client of this uuid any more: removed
        now, or not there. That answer is reused for ``_ENSURE_CACHE_TTL``
        seconds, so a lapsed payer's refreshes do not log into the panel
        each time; a payment makes the next ensure_client ask the panel
        anyway. A failure is logged, returns False and is not remembered:
        the next fetch asks again. Inside the skip window of a silent panel
        nothing is asked, as for ensure_client."""
        uuid = getattr(user, 'uuid', None)
        if not (self.enabled and self._api_configured and uuid):
            return False
        if self._dropped(uuid):
            return True
        if self._panel_skipped():
            return False

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        who = getattr(user, 'chat_id', '?')
        try:
            s = self._new_session()
            if not self._login(s):
                return False
            if uuid in self._get_client_uuids(s).values():
                if not self._delete(s, uuid):
                    return False
                logger.info(f'fallback_node: removed the client of {who} '
                            f'({_closed_reason(user)})')
            self._forget(uuid)
            self._remember_dropped(uuid)
            return True
        except _UNREACHABLE as e:
            self._skip_panel()
            logger.warning(
                f'fallback_node: panel did not answer ({e}) — provisioning '
                f'skips it for {_PANEL_SKIP_S}s')
            return False
        except Exception as e:
            logger.warning(f'fallback_node: drop_client failed for {who}: {e}')
            return False

    def sweep(self, db, now=None) -> Optional[dict]:
        """Keep on the reserve's panel only the clients of the bot users it
        is for. Hourly from the bot's scheduler
        (``NotificationService._sweep_fallback_node_sync``): ``drop_client``
        runs only when a lapsed payer's /sub or /kit does, and a client
        whose app stopped asking for the profile has no expiry of its own.

        A client goes when its uuid is a bot user's (users.uuid) and no
        user holding that uuid is ``reserve_allowed``: a lapsed payer, a
        demo user with a ticket open or closed, any status without the
        reserve.
        Other uuids are not the bot's (the panel holds others' clients
        too) and stay, and so does a uuid whose user's fields could not be
        read. Nothing is removed when the users table cannot be read.

        Returns ``{'clients': n, 'removed': [(chat_id, reason), ...],
        'failed': [chat_id, ...]}``, or None when the reserve is not
        configured, the users cannot be read, or the panel is in its skip
        window, does not let the bot in or does not answer. A panel that
        stops answering mid-way ends the run, with the rest as failed.
        Never raises.

        On a configured reserve every run logs how it ended:
        ``sweep done, … removed N, failed M`` (removing nothing as well),
        or ``sweep skipped, …`` with the reason. A refused login also
        writes the panel's status code (``_login``), so a quiet run can
        be told from a run that never read the panel."""
        if not (self.enabled and self._api_configured):
            return None
        try:
            with closing(db._connect()) as conn:
                rows = conn.execute(_SWEEP_SQL).fetchall()
        except Exception as e:
            logger.warning(f'fallback_node: sweep skipped, users unreadable: {e}')
            return None
        keep, drop = set(), {}
        for chat_id, uuid, status, expiry, previous in rows:
            key = str(uuid or '').strip().lower()
            if not key:
                continue
            user = SimpleNamespace(status=status, subscription_expiry=expiry,
                                   previous_state=previous)
            if _reserve_for(user, now) is False:
                drop.setdefault(key, (str(uuid).strip(), str(chat_id),
                                      _closed_reason(user)))
            else:
                keep.add(key)
        for key in keep:
            drop.pop(key, None)
        if self._panel_skipped():
            logger.info(f'fallback_node: sweep skipped, the panel was unreachable '
                        f'less than {_PANEL_SKIP_S} s ago')
            return None

        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        report = {'clients': 0, 'removed': [], 'failed': []}
        try:
            s = self._new_session()
            if not self._login(s):
                logger.warning('fallback_node: sweep skipped, no login to the panel')
                return None
            # one uuid once, even listed under two emails
            on_panel = list(dict.fromkeys(
                str(u).strip() for u in self._get_client_uuids(s).values() if u))
        except _UNREACHABLE as e:
            self._skip_panel()
            logger.warning(f'fallback_node: sweep skipped, the panel did not answer ({e})')
            return None
        except Exception as e:
            logger.warning(f'fallback_node: sweep skipped, the panel could not be read: {e}')
            return None
        report['clients'] = len(on_panel)
        stale = [(panel_id, drop[panel_id.lower()]) for panel_id in on_panel
                 if panel_id.lower() in drop]
        for n, (panel_id, (uuid, chat_id, reason)) in enumerate(stale):
            try:
                ok = self._delete(s, panel_id)
            except _UNREACHABLE as e:
                self._skip_panel()
                logger.warning(f'fallback_node: panel stopped answering ({e}) — sweep ended')
                report['failed'].extend(c for _p, (_u, c, _r) in stale[n:])
                break
            except Exception as e:
                logger.warning(f'fallback_node: sweep could not remove {chat_id}: {e}')
                ok = False
            if ok:
                self._forget(uuid)
                self._remember_dropped(uuid)
                report['removed'].append((chat_id, reason))
                logger.info(f'fallback_node: sweep removed the client of {chat_id} ({reason})')
            else:
                report['failed'].append(chat_id)
        logger.info(f"fallback_node: sweep done, {report['clients']} clients on the panel: "
                    f"removed {len(report['removed'])}, failed {len(report['failed'])}")
        return report

    def _delete(self, s: requests.Session, uuid: str) -> bool:
        """delClient by uuid on the fallback inbound; True when the panel
        says it is done."""
        r = s.post(
            f'{self._base()}/panel/api/inbounds/{self._inbound_id()}/delClient/{uuid}',
            timeout=_PANEL_TIMEOUT_S,
        )
        ok = r.status_code == 200 and r.json().get('success') is True
        if not ok:
            logger.warning(f'fallback_node: delClient failed: {r.json().get("msg")}')
        return ok

    def remove_client(self, uuid: str) -> bool:
        """Delete a client by uuid (revocation path). Best-effort.

        Always asks the panel, even inside ensure_client's skip window: a
        revocation is rare and must not be dropped on a guess."""
        # Whatever the panel answers below, the next ensure_client for this
        # uuid must ask it again instead of trusting a pre-revoke "present".
        self._forget(uuid)
        if not (self.enabled and self._api_configured and uuid):
            return False
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            s = self._new_session()
            if not self._login(s):
                return False
            ok = self._delete(s, uuid)
            if ok:
                logger.info('fallback_node: removed client by uuid')
            return ok
        except Exception as e:
            logger.warning(f'fallback_node: remove_client failed: {e}')
            return False
