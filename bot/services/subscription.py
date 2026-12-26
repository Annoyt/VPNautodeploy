"""Sing-box subscription URL service.

Generates a single URL per user that returns a fresh sing-box JSON
config bundling every enabled cascade protocol as a separate outbound.
The client (Hiddify / sing-box) hits ``/sub/<token>`` on every refresh
and gets the current set — no per-protocol URLs to copy, and if we
rotate an entry IP or a path the user picks it up automatically on the
next refresh without action.

ECH is enabled per-outbound so the client doesn't need the global
ECH toggle in Hiddify Config Options — the subscription closes that
gap automatically for users who pasted the subscription URL but
never touched the toggle.

The token is a deterministic HMAC of the user's UUID. Its key is the
subscription secret pinned at the first start (bot/config/secret_store.py),
which is the BOT_TOKEN of that start: so the links are the same as they
always were, and the bot token can change without changing them. Stable,
unguessable without the key, doesn't require a DB column. Lookup is a
linear scan over users which is fine at our scale; a token-cache can be
added later if traffic warrants.
"""

import base64
import copy
import hashlib
import hmac
import json
import logging
import re
from types import SimpleNamespace
from typing import Iterable, Optional, Tuple, List, Any
from urllib.parse import urlsplit

from bot.config import Settings
from bot.config.secret_store import sub_token_key
from bot.services.fallback_node import (
    FallbackNodeService,
    reserve_allowed,
)
from bot.services import exit_direct, rule_lists
from bot.utils.public_url import entry_public_host, public_base_url
from bot.services import tls_fingerprint

logger = logging.getLogger(__name__)

# The last path segment of ``/probe/<token>/<group>`` (IMPROVEMENT_PLAN
# E4) names the proxy-provider whose health check it is: ``emergency``,
# plus one ``mirror-<n>`` per configured mirror (``SubscriptionService.
# probe_groups``). The groups themselves check gstatic — see
# ``SubscriptionService._CLASH_TEST_URL``.
CLASH_PROBE_GROUPS = ('emergency',)

# Per-protocol client telemetry (IMPROVEMENT_PLAN E8). The Clash profile
# carries one proxy-provider ``p-<proto>`` per protocol it holds — the
# cascade protocols, and ``de`` for the reserve node of paid tiers — with
# that protocol's server only, health-checked on ``/probe/<token>/p-<proto>``.
# A ``client_probe`` row with grp = 'p-<proto>' therefore reads "this
# user's client got through <proto> at ts". The closed set of names is
# ``SubscriptionService.telemetry_protocols``; the readers are DPIMonitor
# (R6 client_dark) and the C2 dashboard.
CLASH_TELEMETRY_PREFIX = 'p-'
CLASH_RESERVE_PROTOCOL = 'de'
# Any uuid works: the builders only need one to produce a server.
_TELEMETRY_STAND_IN = SimpleNamespace(
    uuid='00000000-0000-4000-8000-000000000000', email='telemetry@local',
)


class SubscriptionService:
    """Builds sing-box JSON config and resolves tokens to users."""

    TOKEN_LEN = 32
    # What derive_token makes: lower-case hex, TOKEN_LEN long.
    _TOKEN_RE = re.compile(r'[0-9a-f]{%d}' % TOKEN_LEN)

    def __init__(self, config: Settings):
        self.config = config

    # ---------- Token derivation / lookup ----------

    def derive_token(self, uuid: str) -> str:
        """``HMAC-SHA256(key, uuid).hex()[:32]``.

        Deterministic so a user can be DM'd the same URL after a bot
        restart without re-saving anything. ``key`` is the pinned
        subscription secret, or BOT_TOKEN where none is pinned
        (``secret_store.sub_token_key``): never the bot token of the day,
        which the dashboard can change.
        """
        secret = sub_token_key(self.config).encode()
        return hmac.new(
            secret, uuid.encode(), hashlib.sha256,
        ).hexdigest()[: self.TOKEN_LEN]

    def find_user_by_token(self, db, token: str):
        """Linear scan ``users`` to find the row whose UUID hashes to
        ``token``. Returns the ``User`` or ``None``. Constant-time
        comparison so we don't leak the right token via timing.

        Only a token derive_token could have made gets that far: anything
        else never matches, and needs no scan of every user. compare_digest
        also raises on a str with a non-ASCII character, which made such a
        token a 500 on /sub, /open, /app and the app's SOS instead of a 404.
        """
        if not isinstance(token, str) or not self._TOKEN_RE.fullmatch(token):
            return None
        try:
            users = db.get_all_users()
        except Exception as e:
            logger.error(f"subscription lookup: db.get_all_users failed: {e}")
            return None
        for u in users:
            if not getattr(u, 'uuid', None):
                continue
            if hmac.compare_digest(self.derive_token(u.uuid), token):
                return u
        return None

    def build_subscription_url(self, user) -> Optional[str]:
        """Public URL the user pastes into Hiddify. ``None`` if the
        bot doesn't know its own public address (SUB_PUBLIC_URL and
        WEBAPP_URL both empty; bot/utils/public_url.py).
        """
        if not getattr(user, 'uuid', None):
            return None
        base = public_base_url(self.config)
        if not base:
            return None
        return f"{base}/sub/{self.derive_token(user.uuid)}"

    # ---------- Share-links subscription (Happ / v2rayNG / Streisand) ----------

    def build_links(
        self,
        user,
        enabled_protocols: Tuple[str, ...],
    ) -> str:
        """v2ray-style share-links subscription: newline-joined share URLs
        (vless://, hysteria2://, vmess://, ss://) as PLAIN TEXT.

        Plain text, not the traditional base64 blob: Happ's docs define a
        plain subscription as "конфигурации серверов в открытом виде" and
        its iOS build (4.11.0) silently imports nothing from a base64
        response (ziriki, 2026-07-25). v2rayNG / Streisand / Karing all
        accept plain per-line links too, so plain text is the universal
        choice.

        This is THE format for client apps that show a per-server list.
        A full xray JSON config (``?format=xray``) imports into Happ as a
        SINGLE profile because the app passes it 1:1 to the core; only
        the links list renders as separate switchable servers.

        Reuses VPNService's own generators (the bot hands out no single
        links since AGENTS.md §72). The DE fallback link for paid users
        is built here (no generator exists for it in VPNService).
        """
        from bot.services.vpn import VPNService
        vpn = VPNService(self.config)
        generators = {
            'reality': vpn.generate_vless_link,
            'hy2': vpn.generate_hy2_link,
            'hy2t': vpn.generate_hy2t_link,
            'ws': vpn.generate_vless_ws_link,
            'stls': vpn.generate_stls_link,
            'xhr': vpn.generate_xhr_link,
        }
        links: List[str] = []
        for proto in enabled_protocols:
            gen = generators.get(proto)
            if gen is None:
                continue
            try:
                link = gen(user.uuid, user.email)
            except Exception as e:
                logger.error(f'links: {proto} generation failed: {e}')
                continue
            if link:
                links.append(link)

        if user and reserve_allowed(user):
            fb_link = self._fallback_share_link(user)
            if fb_link:
                links.append(fb_link)

        return '\n'.join(links)

    def _fallback_share_link(self, user) -> Optional[str]:
        """vless:// share link for the reserve DE node (paid tier)."""
        fb = FallbackNodeService(self.config)
        if not fb.enabled or not getattr(user, 'uuid', None):
            return None
        from urllib.parse import quote
        email = getattr(user, 'email', '') or 'user'
        name = quote(f"{email.split('@')[0]}-de")
        host = fb._cfg('FALLBACK_NODE_HOST')
        port = fb._cfg('FALLBACK_NODE_PORT', '443') or '443'
        sni = fb._cfg('FALLBACK_NODE_SNI', 'www.google.com')
        pbk = fb._cfg('FALLBACK_NODE_PBK')
        sid = fb._cfg('FALLBACK_NODE_SID')
        params = (
            f'encryption=none&security=reality&type=tcp&fp={self._fp(user.uuid)}'
            f'&sni={sni}&pbk={pbk}&sid={sid}'
        )
        return f'vless://{user.uuid}@{host}:{port}?{params}#{name}'

    # ---------- Xray JSON (Happ / v2rayNG legacy clients) ----------

    def build_xray_config(
        self,
        user,
        enabled_protocols: Tuple[str, ...],
    ) -> dict:
        """Xray-core client config for clients that can't read sing-box
        JSON — primarily **Happ**, which passes an imported JSON 1:1 to
        its xray core (see happ.su dev-docs, "Принцип прямой передачи").

        Served from the same token-gated /sub URL as the sing-box config
        (``?format=xray`` or a Happ User-Agent), so it may carry the
        Reality outbound with the entry IP — same exposure policy as the
        sing-box variant.

        Xray-core has no Hysteria2 or ShadowTLS client, so those are
        silently skipped; hy2 remains available to Happ users as a raw
        ``hy2://`` link (the app runs it through a separate core).
        """
        outbounds: List[dict] = []
        builders = {
            'reality': self._xray_reality,
            'ws': self._xray_ws,
            'xhr': self._xray_xhr,
        }
        for proto in enabled_protocols:
            builder = builders.get(proto)
            if builder is None:
                continue
            try:
                ob = builder(user)
            except Exception as e:
                logger.error(f'xray_config: failed to build {proto}: {e}')
                continue
            if ob is not None:
                outbounds.append(ob)

        # Reserve fallback node (DE) — same paid-tier gating as sing-box.
        if user and reserve_allowed(user):
            try:
                fb = self._xray_fallback(user)
            except Exception as e:
                logger.warning(f'xray_config: fallback skipped: {e}')
                fb = None
            if fb is not None:
                outbounds.append(fb)

        if not outbounds:
            logger.warning(f'xray_config: no usable outbounds for {getattr(user, "chat_id", "?")}')

        outbounds.append({'protocol': 'freedom', 'tag': 'direct', 'settings': {}})
        outbounds.append({'protocol': 'blackhole', 'tag': 'block', 'settings': {}})

        return {
            'log': {'loglevel': 'warning'},
            'dns': {'servers': ['https+local://1.1.1.1/dns-query', 'localhost']},
            'inbounds': [
                {
                    'listen': '127.0.0.1',
                    'port': 10808,
                    'protocol': 'socks',
                    'settings': {'auth': 'noauth', 'udp': True},
                    'sniffing': {'enabled': True, 'destOverride': ['http', 'tls']},
                },
                {
                    'listen': '127.0.0.1',
                    'port': 10809,
                    'protocol': 'http',
                    'settings': {},
                },
            ],
            'outbounds': outbounds,
            'routing': {
                'domainStrategy': 'AsIs',
                'rules': [
                    {'type': 'field', 'ip': ['geoip:private'], 'outboundTag': 'direct'},
                ],
            },
        }

    def _xray_reality(self, user) -> Optional[dict]:
        cfg = self.config
        host = entry_public_host(cfg)
        pbk = getattr(cfg, 'REALITY_PUBLIC_KEY', '') or ''
        sni = getattr(cfg, 'SNI_VALUE', '') or ''
        if not (host and pbk and sni and user.uuid):
            return None
        try:
            port = int(getattr(cfg, 'ENTRY_NODE_PORT', 443) or 443)
        except (ValueError, TypeError):
            port = 443
        email = getattr(user, 'email', '') or 'user'
        return {
            'protocol': 'vless',
            'tag': f'{email.split("@")[0]}-reality',
            'settings': {
                'vnext': [{
                    'address': host,
                    'port': port,
                    'users': [{
                        'id': user.uuid,
                        'encryption': 'none',
                        'flow': 'xtls-rprx-vision',
                    }],
                }],
            },
            'streamSettings': {
                'network': 'tcp',
                'security': 'reality',
                'realitySettings': {
                    'serverName': sni,
                    'publicKey': pbk,
                    'shortId': getattr(cfg, 'SID_VALUE', '') or '',
                    'fingerprint': self._fp(user.uuid),
                },
            },
        }

    def _xray_xhr(self, user) -> Optional[dict]:
        """VLESS + XHTTP + Reality in xray shape (E3); XMUX caps the
        client's connections like the Clash form's reuse-settings."""
        ob = self._build_xhr(getattr(user, 'uuid', None),
                             (getattr(user, 'email', '') or 'user').split('@')[0])
        if ob is None:
            return None
        tls, transport = ob['tls'], ob['transport']
        return {
            'protocol': 'vless',
            'tag': ob['tag'],
            'settings': {
                'vnext': [{
                    'address': ob['server'],
                    'port': ob['server_port'],
                    'users': [{'id': ob['uuid'], 'encryption': 'none'}],
                }],
            },
            'streamSettings': {
                'network': 'xhttp',
                'security': 'reality',
                'xhttpSettings': {
                    'path': transport['path'], 'mode': transport['mode'],
                    'extra': {'xmux': {'maxConnections': transport['max_connections']}},
                },
                'realitySettings': {
                    'serverName': tls['server_name'],
                    'publicKey': tls['reality']['public_key'],
                    'shortId': tls['reality']['short_id'],
                    'fingerprint': tls['utls']['fingerprint'],
                },
            },
        }

    def _xray_ws(self, user) -> Optional[dict]:
        cfg = self.config
        host = getattr(cfg, 'WS_HOST', '') or ''
        if not (host and user.uuid):
            return None
        try:
            port = int(getattr(cfg, 'WS_PORT', 2053) or 2053)
        except (ValueError, TypeError):
            port = 2053
        sni = getattr(cfg, 'WS_SNI', '') or host
        path = getattr(cfg, 'WS_PATH', '/') or '/'
        email = getattr(user, 'email', '') or 'user'
        return {
            'protocol': 'vmess',
            'tag': f'{email.split("@")[0]}-cdn-ws',
            'settings': {
                'vnext': [{
                    'address': host,
                    'port': port,
                    'users': [{'id': user.uuid, 'alterId': 0, 'security': 'auto'}],
                }],
            },
            'streamSettings': {
                'network': 'httpupgrade',
                'security': 'tls',
                'httpupgradeSettings': {'path': path, 'host': host},
                'tlsSettings': {'serverName': sni, 'fingerprint': self._fp(user.uuid)},
            },
        }

    def _xray_xhttp(self, user) -> Optional[dict]:
        cfg = self.config
        host = getattr(cfg, 'WS2_HOST', '') or ''
        if not (host and user.uuid):
            return None
        try:
            port = int(getattr(cfg, 'WS2_PORT', 443) or 443)
        except (ValueError, TypeError):
            port = 443
        sni = getattr(cfg, 'WS2_SNI', '') or host
        path = getattr(cfg, 'WS2_PATH', '/') or '/'
        email = getattr(user, 'email', '') or 'user'
        return {
            'protocol': 'vmess',
            'tag': f'{email.split("@")[0]}-cdn-xhttp',
            'settings': {
                'vnext': [{
                    'address': host,
                    'port': port,
                    'users': [{'id': user.uuid, 'alterId': 0, 'security': 'auto'}],
                }],
            },
            'streamSettings': {
                'network': 'xhttp',
                'security': 'tls',
                'xhttpSettings': {'path': path, 'host': host, 'mode': 'auto'},
                'tlsSettings': {
                    'serverName': sni,
                    'fingerprint': self._fp(user.uuid),
                    'alpn': ['h2', 'http/1.1'],
                },
            },
        }

    def _xray_fallback(self, user) -> Optional[dict]:
        """Reserve DE node outbound in xray shape (no vision flow —
        the reserve inbound doesn't use it)."""
        if not getattr(user, 'uuid', None):
            return None
        fb = FallbackNodeService(self.config)
        if not fb.enabled:
            return None
        host = fb._cfg('FALLBACK_NODE_HOST')
        email = getattr(user, 'email', '') or 'user'
        return {
            'protocol': 'vless',
            'tag': f'{email.split("@")[0]}-de',
            'settings': {
                'vnext': [{
                    'address': host,
                    'port': int(fb._cfg('FALLBACK_NODE_PORT', '443') or 443),
                    'users': [{'id': user.uuid, 'encryption': 'none'}],
                }],
            },
            'streamSettings': {
                'network': 'tcp',
                'security': 'reality',
                'realitySettings': {
                    'serverName': fb._cfg('FALLBACK_NODE_SNI', 'www.google.com'),
                    'publicKey': fb._cfg('FALLBACK_NODE_PBK'),
                    'shortId': fb._cfg('FALLBACK_NODE_SID'),
                    'fingerprint': self._fp(user.uuid),
                },
            },
        }

    # ---------- Sing-box JSON ----------

    # Tolerance of the sing-box 'calls' urltest, ms. sing-box 1.11 switches
    # to another server only when ``current delay > its delay + tolerance``
    # (protocol/group/urltest.go), so a tolerance above any delay it can
    # measure keeps the first live server in list order — hy2 while it
    # works — and moves on only when that server fails its check. The sum
    # is uint16 arithmetic there: delays stop at the 15-s test timeout,
    # and 15 000 + 30 000 stays clear of the 65 535 wrap, past which the
    # comparison would flip and the group would chase the fastest again.
    _CALLS_URLTEST_TOLERANCE_MS = 30000
    # hiddify-core leaves an outbound whose tag contains this out of its
    # selector and balancers (v2/config/builder.go; IMPROVEMENT_PLAN F, C2).
    HIDE_MARKER = '§hide§'
    # In Hiddify a hidden server is gone from the manual pick as well, so
    # a demotion there is removal: demoted servers are hidden only while at
    # least this many cascade servers stay visible (the reserve not counted).
    HIDDIFY_MIN_VISIBLE = 2

    def _fp(self, uuid) -> str:
        """This user's TLS fingerprint (IMPROVEMENT_PLAN F, E1): one value
        of ``TLS_FINGERPRINTS``, chosen by uuid; ``chrome`` when unset."""
        return tls_fingerprint.for_user(self.config, uuid)

    def _collect_outbounds(
        self, user, enabled_protocols, *, protocols: Optional[dict] = None,
        emergency: bool = False,
    ) -> tuple:
        """sing-box outbounds for the cascade (+ the reserve DE node for
        paid tiers) as ``(outbounds, proxy_tags, udp_call_tags)``.
        Shared by the sing-box and the Clash builder, so both profiles
        carry exactly the same servers.

        ``protocols``, when given, is filled with ``{proxy_tag: cascade
        protocol name}`` — the Clash builder needs it to drop
        auto-demoted protocols from its fallback groups. The reserve DE
        node is not a cascade protocol and gets no entry.
        """
        outbounds: List[dict] = []
        proxy_tags: List[str] = []
        # Servers for the dedicated 'calls' group, so Telegram call media
        # never lands on a server the auto-selector picked by its TCP
        # latency (ShadowTLS carries no UDP at all, the CDN path is the
        # one Cloudflare freezes after 16 KB). In priority order
        # (IMPROVEMENT_PLAN F, A1): hy2 first — native QUIC, the best call
        # path while the network lets UDP through; then the servers that
        # carry UDP inside their TCP stream (xudp), Reality and the
        # reserve DE node, for networks that throttle UDP; Turbo last —
        # it keeps long sessions five times worse than hy2 (off since
        # 2026-09-21, AGENTS.md hy2t note).
        call_tags: dict = {'hy2': [], 'reality': [], 'de': [], 'hy2t': []}

        for proto in enabled_protocols:
            ob = self._build_outbound(proto, user)
            if ob is None:
                continue
            if isinstance(ob, list):
                # Chained outbounds (e.g. ShadowSocks → ShadowTLS) need
                # both registered. The first item is the one the
                # selector targets.
                outbounds.extend(ob)
                tag = ob[0]['tag']
            else:
                outbounds.append(ob)
                tag = ob['tag']
            proxy_tags.append(tag)
            if protocols is not None:
                protocols[tag] = proto
            if proto in call_tags:
                call_tags[proto].append(tag)

        # Reserve fallback node (DE) — paid-tier only. The /sub handler
        # provisions the client lazily, in the background; here we just
        # append the outbound so it joins the auto-selector, whether or
        # not that call has landed yet. A broken reserve panel must never
        # kill the whole subscription.
        if user and reserve_allowed(user):
            try:
                fb = FallbackNodeService(self.config).build_outbound(user)
            except Exception as e:
                logger.warning(f'subscription: fallback outbound skipped: {e}')
                fb = None
            if fb is not None:
                outbounds.append(fb)
                proxy_tags.append(fb['tag'])
                # VLESS-Reality: UDP over xudp, usable for calls too.
                call_tags['de'].append(fb['tag'])

        # E4: the emergency profiles (lockdown, /sub?emergency=1, the kit)
        # of paid users end with an SSH server on exit — a different kind of
        # traffic, reported exempt from the 16-KB freeze — and then with the
        # same server through entry's relay, the very last: entry's Russian
        # address, no TLS name, no UDP (ssh_exit.entry_outbound). TCP only,
        # so never in the calls group; not a cascade protocol, so no
        # protocol name. The builders keep every ssh server out of the
        # speed-test groups (auto / Auto): a last resort.
        if emergency and user:
            from bot.services import ssh_exit
            for build in (ssh_exit.outbound, ssh_exit.entry_outbound):
                try:
                    ssh = build(self.config, user)
                except Exception as e:
                    logger.warning(f'subscription: ssh outbound skipped: {e}')
                    ssh = None
                if ssh is not None:
                    outbounds.append(ssh)
                    proxy_tags.append(ssh['tag'])

        if not proxy_tags:
            # Empty cascade — return a no-op config rather than a
            # broken one. Client will just show no servers.
            proxy_tags = []

        # Until 2026-11 hy2 alone carried calls whenever the profile had it:
        # a Reality client NOT attached to the inbound was feared to pass
        # the group's url test through the TLS masquerade and swallow call
        # media. It does not — checked on a stand with the exit's xray
        # 26.6.22, sing-box 1.11.15 and mihomo 1.19.x: a uuid the inbound
        # does not know fails the url test (AGENTS.md §47) — and every key
        # sits on the Reality inbound anyway (88 of 88 on 2026-11-10). With
        # hy2 alone, a network that throttles UDP left the user's calls
        # nowhere to go.
        udp_call_tags = (call_tags['hy2'] + call_tags['reality']
                         + call_tags['de'] + call_tags['hy2t'])
        return outbounds, proxy_tags, udp_call_tags

    @staticmethod
    def _demoted_set(demoted) -> frozenset:
        """``demoted`` as a frozenset of protocol names, read once: a one-shot
        iterator must not demote in one group and not in the next. Anything
        unusable demotes nothing."""
        try:
            return frozenset(p for p in (demoted or ()) if isinstance(p, str))
        except TypeError:
            return frozenset()

    # What a manual pick in VPN is called: the server's name without the
    # user's prefix, then where it goes when the server does not answer.
    MANUAL_PICK_SUFFIX = ' → Cascade'

    @classmethod
    def _clash_manual_picks(cls, names: List[str], user, test_url: str) -> List[dict]:
        """One fallback group per server for VPN's manual pick: the server
        first, Cascade after it. Chosen by hand, the server serves while its
        check passes, and Cascade takes over when it does not, instead of
        the select group holding a dead server. Named ``hy2 → Cascade``:
        the server's name without the ``<user>-`` prefix all of a profile's
        servers share, so a pick an older profile left (the bare server)
        names nothing here, and the app starts on Cascade."""
        email = (getattr(user, 'email', '') or '') if user else ''
        prefix = f"{email.split('@')[0]}-" if email else ''
        picks, taken = [], set()
        for name in names:
            short = name[len(prefix):] if prefix and name.startswith(prefix) \
                and len(name) > len(prefix) else name
            pick = f'{short}{cls.MANUAL_PICK_SUFFIX}'
            if pick in taken:
                pick = f'{name}{cls.MANUAL_PICK_SUFFIX}'
            n = 2
            while pick in taken:
                pick = f'{name} #{n}{cls.MANUAL_PICK_SUFFIX}'
                n += 1
            taken.add(pick)
            picks.append({'name': pick, 'type': 'fallback', 'proxies': [name, 'Cascade'],
                          'url': test_url, 'interval': cls._CLASH_GROUP_INTERVAL})
        return picks

    @staticmethod
    def _calls_order(tags: List[str], protocol_of: dict, demoted) -> List[str]:
        """The calls group in priority order, with the protocols DPIMonitor
        demotes for this network moved to the end (IMPROVEMENT_PLAN F, A2):
        hy2 demoted on a network → Reality leads that network's calls.
        Stable; the reserve node has no protocol name and never moves.
        Anything unusable as a protocol set moves nothing."""
        try:
            demoted = {p for p in (demoted or ()) if isinstance(p, str)}
        except TypeError:
            return list(tags)
        return ([t for t in tags if protocol_of.get(t) not in demoted]
                + [t for t in tags if protocol_of.get(t) in demoted])

    def build_singbox_config(
        self,
        user,
        enabled_protocols: Tuple[str, ...],
        *,
        lockdown: bool = False,
        demoted: Iterable[str] = frozenset(),
        hiddify: bool = False,
    ) -> dict:
        """Build a complete sing-box JSON config.

        ``enabled_protocols`` is the tier-filtered cascade order from
        ``MyKeyAnswerHandler.get_cascade_order(db, user)`` — same set
        the user gets via /mykey rotation, but all bundled at once.

        ``demoted`` — the protocols demoted for this user (DPIMonitor for
        the network, the operator's /cascade demote, the user's own
        telemetry): they go to the end of the ``calls`` group
        (``_calls_order``) and leave the ``auto`` urltest (IMPROVEMENT_PLAN
        F, C1) — the ``proxy`` selector keeps them for the manual pick.
        A demotion of every cascade protocol excludes nothing.

        ``hiddify`` (C2 — the /sub handler sets it by User-Agent): Hiddify
        drops every group of the profile and balances over ALL outbounds,
        so ``auto`` cannot steer it; but hiddify-core 4.1 leaves an outbound
        whose tag carries ``§hide§`` out of its selector and both balancers
        (checked on the built core, AGENTS.md §49). Marked for it: the
        demoted servers, ShadowTLS's frontend (a detour, not a proxy — the
        core balanced raw traffic onto it) and the RU-exit outbound of
        ``lang='en'`` profiles (meant for RU sites only, by route rules
        Hiddify drops). A hidden server is out of Hiddify's manual pick
        too — there a demotion is removal — so the demoted servers are
        hidden only while ``HIDDIFY_MIN_VISIBLE`` cascade servers stay
        visible; otherwise Hiddify sees every server, as before C2.

        For ``lang='en'`` users, adds a RU-exit outbound so they can
        access RU-geo-blocked content (VK/Yandex/etc) from abroad.

        ``lockdown`` (IMPROVEMENT_PLAN B5, ``bot/services/lockdown.py``)
        switches ONLY the DNS profile: every lookup through the tunnel,
        the local resolver kept for Clash "Direct" mode alone. Route
        rules, outbounds and the cascade order are the caller's and
        stay as they are — the order is already lockdown-projected by
        ``get_cascade_order``. This service has no db; the flag is read
        once per request by the /sub handler.
        """
        # Read more than once below: a one-shot iterator must not demote in
        # one group and not in the next.
        demoted = self._demoted_set(demoted)
        protocol_of: dict = {}
        outbounds, proxy_tags, udp_call_tags = self._collect_outbounds(
            user, enabled_protocols, protocols=protocol_of, emergency=lockdown,
        )
        # sing-box cannot parse an XHTTP transport: such servers exist only
        # in the Clash / xray / links forms (E3).
        clash_only = {ob['tag'] for ob in outbounds
                      if (ob.get('transport') or {}).get('type') in self.CLASH_ONLY_TRANSPORTS}
        if clash_only:
            outbounds = [ob for ob in outbounds if ob['tag'] not in clash_only]
            proxy_tags = [t for t in proxy_tags if t not in clash_only]
            udp_call_tags = [t for t in udp_call_tags if t not in clash_only]
            for t in clash_only:
                protocol_of.pop(t, None)
        udp_call_tags = self._calls_order(udp_call_tags, protocol_of, demoted)
        excluded = self._clash_excluded(proxy_tags, protocol_of, demoted)
        if hiddify:
            # Every outbound that must stay out of Hiddify's balancer gets
            # the marker; a chain's detour reference and every group that
            # names a renamed outbound follow.
            visible = [t for t in proxy_tags if t in protocol_of and t not in excluded]
            hide = set(excluded) if len(visible) >= self.HIDDIFY_MIN_VISIBLE else set()
            hide |= {ob['tag'] for ob in outbounds if ob.get('type') == 'shadowtls'}
            rename = {t: f'{t} {self.HIDE_MARKER}' for t in hide}
            for ob in outbounds:
                if ob.get('tag') in rename:
                    ob['tag'] = rename[ob['tag']]
                if ob.get('detour') in rename:
                    ob['detour'] = rename[ob['detour']]
            proxy_tags = [rename.get(t, t) for t in proxy_tags]
            udp_call_tags = [rename.get(t, t) for t in udp_call_tags]
            excluded = [rename.get(t, t) for t in excluded]
        lang = (getattr(user, 'lang', None) or 'ru') if user else 'ru'

        # urltest auto-selector at the top so the client's default mode
        # picks the fastest live outbound, falling back along the
        # cascade order on probe failure — without the demoted ones (C1)
        # and without SSH (E4): a last resort with no traffic accounting and
        # no UDP must not win a speed test (it skips entry and often would).
        selector_tags = ['auto'] + proxy_tags if proxy_tags else []
        last_resort = {ob['tag'] for ob in outbounds if ob.get('type') == 'ssh'}
        auto_tags = [t for t in proxy_tags if t not in excluded and t not in last_resort]
        outbounds.insert(0, {
            'type': 'urltest',
            'tag': 'auto',
            'outbounds': auto_tags or ['direct'],
            'url': 'https://www.gstatic.com/generate_204',
            'interval': '3m',
            'tolerance': 50,
        })
        outbounds.insert(0, {
            'type': 'selector',
            'tag': 'proxy',
            'outbounds': selector_tags or ['direct'],
            'default': 'auto' if proxy_tags else 'direct',
        })

        # The group for Telegram call media (see _collect_outbounds): every
        # UDP the route rules do not send direct lands here; with no such
        # server on this deployment the rules fall back to 'proxy'. sing-box
        # has no fallback group, so a urltest whose tolerance exceeds any
        # delay it can measure plays one: it keeps the FIRST live server in
        # list order instead of the fastest, and leaves it only when it
        # fails its check (_CALLS_URLTEST_TOLERANCE_MS).
        calls_tag: Optional[str] = None
        if udp_call_tags:
            calls_tag = 'calls'
            outbounds.insert(2, {
                'type': 'urltest',
                'tag': 'calls',
                'outbounds': udp_call_tags,
                'url': 'https://www.gstatic.com/generate_204',
                'interval': '3m',
                'tolerance': self._CALLS_URLTEST_TOLERANCE_MS,
            })

        # Our own pages (§85): the first live server, ``direct`` when none
        # is — the same trick. The group is checked while it is in use and
        # for ``idle_timeout`` after that; with the usual 3 minutes a tunnel
        # that has just died held the mirror for 195 s on the stand, with
        # 30 s for 20 to 45. Once on ``direct`` it stays there until a
        # restart: the tolerance that keeps the first server keeps it too.
        own_hosts = self.own_hosts()
        mirrors = self._own_mirrors(own_hosts) if proxy_tags else []
        if mirrors:
            outbounds.append({
                'type': 'urltest',
                'tag': 'own',
                'outbounds': [t for t in proxy_tags if t not in excluded] + ['direct'],
                'url': 'https://www.gstatic.com/generate_204',
                'interval': '30s',
                'idle_timeout': '30s',
                'tolerance': self._CALLS_URLTEST_TOLERANCE_MS,
            })
        own_rules = [
            {'domain': hosts, 'network': 'tcp', 'outbound': to}
            for hosts, to in (([h for h in own_hosts if h not in mirrors], 'direct'),
                              (mirrors, 'own')) if hosts]

        # Required system outbounds.
        outbounds.append({'type': 'direct', 'tag': 'direct'})
        outbounds.append({'type': 'block', 'tag': 'block'})
        outbounds.append({'type': 'dns', 'tag': 'dns-out'})

        # RU-exit outbound for lang='en' users — allows accessing RU-geo-blocked
        # content (VK/Yandex/etc) from abroad. Uses the same Reality entry as
        # the primary cascade, but as an exit instead of transit.
        ru_exit_tag = None
        if lang == 'en':
            ru_exit = self._build_ru_exit(user)
            if ru_exit:
                if hiddify:
                    ru_exit['tag'] = f"{ru_exit['tag']} {self.HIDE_MARKER}"
                outbounds.append(ru_exit)
                ru_exit_tag = ru_exit['tag']

        dns_rules = [
            # Our own servers, before anything else: 'remote' goes through
            # them, so a server with a NAME (entry has one, §63) asked for
            # there waits for itself: «DNS query loopback», and nothing
            # opens.
            {'outbound': 'any', 'server': 'local'},
            {'clash_mode': 'Direct', 'server': 'local'},
        ]
        if own_hosts:
            # Our own pages the same way (§85): with the tunnel dead nobody
            # else would tell their address, and no route is tried without
            # one.
            dns_rules.insert(1, {'domain': own_hosts, 'server': 'local'})
        if not lockdown:
            dns_rules += [
                {'clash_mode': 'Global', 'server': 'remote'},
                {'rule_set': self._PROXY_RULE_SET_TAGS, 'server': 'remote'},
                # Russian names at the provider's own resolver: quick, and
                # Yandex takes a foreign one for a VPN. By name only:
                # geoip-ru here makes sing-box ask 'local' about EVERY site
                # to see whether the answer is Russian (§85).
                {'rule_set': ['geosite-category-ru'], 'server': 'local'},
            ]
        # LOCKDOWN (B5): under a whitelist the ISP resolver is the
        # first thing poisoned or NXDOMAIN'd, and a poisoned answer
        # for the CF host takes down the one transport that still
        # works — so EVERY site's lookup rides the tunnel, RU domains
        # included (the Yandex "foreign DNS = VPN" banner is a
        # price worth paying while the alternative is no DNS at
        # all). Only the user's explicit Clash "Direct" mode keeps
        # the local resolver. Route rules are untouched on purpose:
        # the RU-direct TCP bypass is what keeps whitelisted sites
        # working, the UDP/calls path is unchanged.

        return {
            'log': {'level': 'warn'},
            'dns': {
                'servers': [
                    {
                        'tag': 'remote',
                        'address': 'https://1.1.1.1/dns-query',
                        'detour': 'proxy',
                    },
                    {'tag': 'local', 'address': 'local', 'detour': 'direct'},
                ],
                'rules': dns_rules,
                # Whatever no rule named goes through the tunnel: the
                # provider reads plain DNS.
                'final': 'remote',
            },
            'outbounds': outbounds,
            'route': {
                'rule_set': self._build_rule_sets(),
                'rules': self._build_route_rules(lang, ru_exit_tag, calls_tag, own_rules),
                'final': 'proxy',
                'auto_detect_interface': True,
            },
        }

    # ---------- Abroad profile (RU zone from outside RU) ----------

    # .ru / .su / .рф — caught by suffix even when a site is missing
    # from geosite-category-ru or hosted on a foreign CDN (not geoip-ru).
    _RU_ZONE_SUFFIXES = ('ru', 'su', 'xn--p1ai')

    def build_abroad_singbox_config(self, user, ru_exit: dict) -> Optional[dict]:
        """Reverse of the home profile, for a user OUTSIDE Russia:
        RU sites → ``ru-zone`` (egress from entry's RU address, see
        ``bot/services/ru_exit.py``), everything else direct.

        The always-proxy list (YouTube / Google / Telegram / …) stays
        direct ABOVE the RU rules: google.ru is a .ru suffix, and via a
        Russian IP those services are exactly what RKN throttles.
        DNS mirrors the routes — RU names resolve through Yandex DNS
        over the tunnel so CDNs hand out their Russian nodes. ``None``
        if the outbound can't be built (the caller serves the normal
        profile then).

        Only clients that honour a FULL sing-box config get this split.
        Hiddify does not: its core keeps just the outbounds unless
        ``enable-full-config`` is set, which the app never sets and a
        profile header can't override — so in Hiddify everything rides
        ru-zone. For that case there is ``build_abroad_clash_config``.
        """
        ob = self._build_ru_zone(getattr(user, 'uuid', None), ru_exit)
        if ob is None:
            return None
        suffixes = list(self._RU_ZONE_SUFFIXES)
        ru_sets = list(self._DIRECT_RULE_SET_TAGS)
        always_direct = list(self._PROXY_RULE_SET_TAGS)
        return {
            'log': {'level': 'warn'},
            'dns': {
                'servers': [
                    {'tag': 'ru', 'address': 'tcp://77.88.8.8', 'detour': ob['tag']},
                    {'tag': 'local', 'address': 'local', 'detour': 'direct'},
                ],
                'rules': [
                    {'clash_mode': 'Direct', 'server': 'local'},
                    {'clash_mode': 'Global', 'server': 'ru'},
                    {'rule_set': always_direct, 'server': 'local'},
                    {'domain_suffix': suffixes, 'server': 'ru'},
                    {'rule_set': ['geosite-category-ru'], 'server': 'ru'},
                ],
                'final': 'local',
            },
            'outbounds': [
                {
                    'type': 'selector',
                    'tag': 'proxy',
                    'outbounds': [ob['tag']],
                    'default': ob['tag'],
                },
                ob,
                {'type': 'direct', 'tag': 'direct'},
                {'type': 'block', 'tag': 'block'},
                {'type': 'dns', 'tag': 'dns-out'},
            ],
            'route': {
                'rule_set': self._build_rule_sets(),
                'rules': [
                    {'protocol': 'dns', 'outbound': 'dns-out'},
                    {'clash_mode': 'Direct', 'outbound': 'direct'},
                    {'clash_mode': 'Global', 'outbound': 'proxy'},
                    {'ip_cidr': list(self._TELEGRAM_IP_CIDRS), 'outbound': 'direct'},
                    {'rule_set': always_direct, 'outbound': 'direct'},
                    {'domain_suffix': suffixes, 'outbound': 'proxy'},
                    {'rule_set': ru_sets, 'outbound': 'proxy'},
                ],
                'final': 'direct',
                'auto_detect_interface': True,
            },
        }

    def _build_ru_zone(self, uuid: Optional[str], ru_exit: dict) -> Optional[dict]:
        """VLESS-Reality to the RU egress on entry. No TLS fragment —
        the client is abroad, there is no ТСПУ on its side to dodge."""
        host = ru_exit.get('host') or entry_public_host(self.config)
        if not (uuid and host and ru_exit.get('port') and ru_exit.get('sni')
                and ru_exit.get('pbk')):
            return None
        reality_cfg = {'enabled': True, 'public_key': ru_exit['pbk']}
        if ru_exit.get('sid'):
            reality_cfg['short_id'] = ru_exit['sid']
        return {
            'type': 'vless',
            'tag': 'ru-zone',
            'server': host,
            'server_port': int(ru_exit['port']),
            'uuid': uuid,
            'flow': 'xtls-rprx-vision',
            'packet_encoding': 'xudp',
            'tls': {
                'enabled': True,
                'server_name': ru_exit['sni'],
                'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                'reality': reality_cfg,
            },
        }

    # Kept direct above the RU rules (google.ru is a .ru suffix; via a
    # Russian IP these are what RKN throttles). Only geosite codes that
    # certainly exist — mihomo refuses the whole profile on an unknown one.
    _CLASH_ALWAYS_DIRECT_GEOSITES = ('google', 'youtube', 'telegram')

    def build_abroad_clash_config(self, user, ru_exit: dict) -> Optional[str]:
        """The abroad profile for Clash/mihomo clients (FlClash, Clash
        Verge): same split as ``build_abroad_singbox_config`` — RU sites
        via ``RU-zone``, the rest direct — but Clash clients always apply
        the profile's rules, which Hiddify does not.

        Emitted as JSON: a subset of YAML 1.2 that mihomo parses as a
        normal profile, so the bot image needs no YAML library. ``None``
        if the proxy can't be built.
        """
        ob = self._build_ru_zone(getattr(user, 'uuid', None), ru_exit)
        if ob is None:
            return None
        reality = ob['tls']['reality']
        proxy = {
            'name': 'RU-zone',
            'type': 'vless',
            'server': ob['server'],
            'port': ob['server_port'],
            'uuid': ob['uuid'],
            'network': 'tcp',
            'udp': True,
            'tls': True,
            'flow': 'xtls-rprx-vision',
            'packet-encoding': 'xudp',
            'servername': ob['tls']['server_name'],
            'client-fingerprint': self._fp(ob['uuid']),
            'reality-opts': {'public-key': reality['public_key']},
        }
        if reality.get('short_id'):
            proxy['reality-opts']['short-id'] = reality['short_id']
        tg_rules = [f'IP-CIDR{"6" if ":" in c else ""},{c},DIRECT,no-resolve'
                    for c in self._TELEGRAM_IP_CIDRS]
        rules = (
            tg_rules
            + [f'GEOSITE,{g},DIRECT' for g in self._CLASH_ALWAYS_DIRECT_GEOSITES]
            + [f'DOMAIN-SUFFIX,{s},RU' for s in self._RU_ZONE_SUFFIXES]
            + ['GEOSITE,category-ru,RU', 'GEOIP,RU,RU', 'MATCH,DIRECT']
        )
        config = {
            'mode': 'rule',
            'log-level': 'warning',
            'ipv6': False,
            'dns': {
                'enable': True,
                'ipv6': False,
                # fake-ip: a proxied name goes to the server unresolved,
                # so entry resolves it in RU and gets the Russian CDN node.
                'enhanced-mode': 'fake-ip',
                'fake-ip-range': '198.18.0.1/16',
                'default-nameserver': ['1.1.1.1', '8.8.8.8'],
                'nameserver': ['https://1.1.1.1/dns-query', 'https://8.8.8.8/dns-query'],
            },
            'proxies': [proxy],
            'proxy-groups': [
                {'name': 'RU', 'type': 'select', 'proxies': ['RU-zone', 'DIRECT']},
            ],
            'rules': rules,
        }
        return json.dumps(config, ensure_ascii=False, indent=1)

    # ---------- Main profile for Clash / mihomo (FlClash) ----------

    # Health-check target of the GROUPS (Cascade / Auto / Calls), as in
    # the sing-box profile. Not our /probe on purpose: it sits behind
    # exit's Caddy, so while exit is down the DE reserve would look dead
    # too and the fallback could not switch to it. /probe is only the
    # providers' health check (telemetry, see _clash_probe_url); per-group
    # telemetry returns with a probe point on entry (E25).
    _CLASH_TEST_URL = 'https://www.gstatic.com/generate_204'
    # Group health-check cadence, seconds (Cascade / Auto / Calls).
    _CLASH_GROUP_INTERVAL = 180
    # Yandex's resolvers, plain DNS: Russian names and our own servers, in
    # the clear on purpose (§85). By IP, not 'system', so TUN on a desktop
    # can't loop DNS into itself.
    _RU_RESOLVERS = ('77.88.8.8', '77.88.8.1')
    # proxy-provider refresh cadence, seconds. FlClash refreshes the
    # profile itself once a day and does not read profile-update-interval
    # (NekoVPN does since 0.9.2-neko.1: 6 h), but it honours provider intervals — so the emergency channel (E20)
    # is how a server change reaches a loaded profile within ten minutes;
    # mirrors (E5) are the slow reserve for a blocked main domain.
    _CLASH_EMERGENCY_INTERVAL = 600
    _CLASH_MIRROR_INTERVAL = 3600
    # Health-check cadence of the PROVIDERS' proxies. mihomo tests them
    # against the provider's own url (our /probe) and, on the same tick,
    # against the url of the groups that use the provider (gstatic, one
    # url for Cascade and Auto) — the groups decide on the gstatic result.
    # They sit behind the profile's own proxies in Cascade, and a run of
    # failed dials makes mihomo re-check the group on the spot, so 600 s
    # costs little in failover and holds /probe to one hit per proxy per
    # provider per 10 min.
    _CLASH_PROVIDER_HC_INTERVAL = 600
    # Refresh cadence of the per-protocol telemetry providers (E8): their
    # server list only changes with the profile, the hourly fetch keeps a
    # rotated server (new key, new port) from reading as a dark protocol
    # for a whole day.
    _CLASH_TELEMETRY_INTERVAL = 3600

    def _clash_proxies(self, user, enabled_protocols, *, emergency: bool = False) -> tuple:
        """The cascade as mihomo proxies: ``(proxies, call_names,
        protocol_by_name)``. One converter for the profile and for the
        ``clash-proxies`` provider format, so both carry the same servers
        under the same names, in the same (cascade) order."""
        protocols: dict = {}
        outbounds, proxy_tags, udp_call_tags = self._collect_outbounds(
            user, enabled_protocols, protocols=protocols, emergency=emergency,
        )
        by_tag = {ob['tag']: ob for ob in outbounds}
        proxies = []
        for tag in proxy_tags:
            proxy = self._to_clash_proxy(by_tag[tag], by_tag)
            if proxy is None:
                logger.warning(f'subscription: no Clash form for outbound {tag}')
                continue
            proxies.append(proxy)
        names = [p['name'] for p in proxies]
        calls = [t for t in udp_call_tags if t in names]
        return proxies, calls, {n: protocols.get(n) for n in names}

    def build_clash_proxies(
        self,
        user,
        enabled_protocols: Tuple[str, ...],
        only: Optional[str] = None,
    ) -> str:
        """``/sub/<token>?format=clash-proxies`` — the body of the Clash
        profile's proxy-providers (E5 mirrors, E20 emergency): only
        ``{"proxies": [...]}``, the same converter and order as the
        profile. Nothing is excluded here: the VPN group lists every
        server for the manual pick; Cascade/Auto drop auto-demoted ones
        with their own ``exclude-filter``.

        ``only`` (``&only=<proto>``, the E8 telemetry providers): just the
        server of that protocol — a cascade protocol name, or ``de`` for
        the reserve node. Anything else — an unknown name, an empty value,
        a protocol this user is not given — is an empty list. ``None``
        (no parameter) is every server, as before."""
        proxies, _calls, protocols = self._clash_proxies(user, enabled_protocols)
        if only is not None:
            want = str(only).strip().lower()
            # Every proxy of the profile is a cascade protocol or the
            # reserve node — the one entry without a protocol name.
            proxies = [p for p in proxies
                       if (protocols.get(p['name']) or CLASH_RESERVE_PROTOCOL) == want]
        return json.dumps({'proxies': proxies}, ensure_ascii=False, indent=1)

    def mirror_bases(self) -> List[str]:
        """``SUB_MIRROR_URLS`` — comma-separated base URLs of /sub mirrors
        on other domains (E5) — normalised: trimmed, no trailing slash,
        http(s) only, first occurrence wins. Empty = no mirrors."""
        out: List[str] = []
        for part in str(getattr(self.config, 'SUB_MIRROR_URLS', '') or '').split(','):
            base = part.strip().rstrip('/')
            if not base or base in out:
                continue
            if not base.lower().startswith(('https://', 'http://')):
                logger.warning(f'SUB_MIRROR_URLS: {base!r} is not an http(s) URL — skipped')
                continue
            out.append(base)
        return out

    def own_hosts(self) -> List[str]:
        """The hosts of our own pages: ``SUB_PUBLIC_URL``'s, then each
        mirror's, as the cores compare them (lower case, no final dot), each
        once. A refresh and the app's SOS go there through the core, so both
        profiles open them with every server dead too (AGENTS.md §85).
        Exit's domain belongs in neither setting: the app's diagnostics go
        there, and may only go through the tunnel (§40)."""
        out: List[str] = []
        for base in (public_base_url(self.config), *self.mirror_bases()):
            try:
                host = (urlsplit(base).hostname or '').rstrip('.')
            except ValueError:          # 'https://[…': the other lines still count
                continue
            if host and host not in out:
                out.append(host)
        return out

    def _own_mirrors(self, own_hosts: List[str]) -> List[str]:
        """``own_hosts`` without entry's own (``ENTRY_PUBLIC_HOST``): these go
        through a live server while there is one, so the provider does not
        see a refresh and a mirror it has closed still answers. entry's host
        is a Russian address, exit does not always reach it (§59, §64), and
        a profile fetched past the tunnel is how /sub learns the user's
        network: it goes directly, always, as ``GEOIP,RU`` had it."""
        entry = str(entry_public_host(self.config)).lower().rstrip('.')
        return [host for host in own_hosts if host != entry]

    def probe_groups(self) -> frozenset:
        """Every ``/probe/<token>/<group>`` segment this deployment's
        profile emits. A closed set on purpose: each one is a row a
        minute per user (and a key of the endpoint's rate-limit dict), so
        a token holder must not be able to invent more of them.

        ``emergency``, one ``mirror-<n>`` per configured mirror, and one
        ``p-<proto>`` per protocol a telemetry provider can exist for
        (E8, ``telemetry_protocols``)."""
        mirrors = len(self.mirror_bases())
        return frozenset(CLASH_PROBE_GROUPS) | {
            f'mirror-{n}' for n in range(1, mirrors + 1)
        } | {
            f'{CLASH_TELEMETRY_PREFIX}{proto}' for proto in self.telemetry_protocols()
        }

    def telemetry_protocols(self) -> frozenset:
        """Every protocol a ``p-<proto>`` telemetry provider (E8) can exist
        for on this deployment: each cascade protocol whose builder yields
        a server — convertible to a mihomo proxy — with this config, plus
        ``de`` when the reserve node is configured. Decided by the SAME
        builders and converter the profile uses (a stand-in user supplies
        the uuid), so the set cannot drift from what ``?format=clash``
        emits.

        Config-only on purpose: ``/probe`` checks it before its 204 and
        must not touch the database. The per-user parts — the tier, the
        operator's enabled flags — are not here: a profile never carries
        a provider for a protocol the user is not given, and DPIMonitor's
        R6 applies them itself. Quiet: a protocol whose builder raises is
        simply absent (/sub logs that error on every fetch already)."""
        out = set()
        for proto, builder in self._outbound_builders().items():
            try:
                ob = builder(_TELEMETRY_STAND_IN.uuid, 'telemetry')
            except Exception:
                ob = None
            if self._clash_convertible(ob):
                out.add(proto)
        try:
            reserve = FallbackNodeService(self.config).build_outbound(_TELEMETRY_STAND_IN)
        except Exception:
            reserve = None
        if self._clash_convertible(reserve):
            out.add(CLASH_RESERVE_PROTOCOL)
        return frozenset(out)

    def _clash_convertible(self, ob: Any) -> bool:
        """A builder's result (a dict, or a chain whose first item is the
        server) has a Clash form."""
        if not ob:
            return False
        chain = ob if isinstance(ob, list) else [ob]
        try:
            by_tag = {o['tag']: o for o in chain}
            return self._to_clash_proxy(chain[0], by_tag) is not None
        except Exception:
            return False

    def _clash_probe_url(self, token: Optional[str], provider: str) -> str:
        """Health-check url of one proxy-provider (E4):
        ``{public URL}/probe/<token>/<provider>`` — a 204 from our own
        endpoint that also leaves a heartbeat "this user's client is
        alive through the tunnel" in ``client_probe``. gstatic when the
        bot has no public address. Telemetry only: the groups using the
        provider judge its proxies by their own url (gstatic).

        No ``expected-status`` on purpose: mihomo then counts ANY HTTP
        answer as alive, so a bot restart (Caddy answers 502) does not
        paint the provider's servers dead in the client."""
        base = public_base_url(self.config)
        if not (base and token):
            return self._CLASH_TEST_URL
        return f'{base}/probe/{token}/{provider}'

    def _clash_providers(self, token: Optional[str]) -> dict:
        """proxy-providers of the profile: ``emergency`` on the main
        domain (E20, refreshed every 10 min) and ``mirror-<n>`` per
        ``SUB_MIRROR_URLS`` entry (E5, hourly). Each serves the same
        proxies as the profile (``?format=clash-proxies``), so a server
        change reaches an already loaded profile without waiting for its
        daily refresh, and survives the main domain being blocked."""
        if not token:
            return {}
        providers = {}
        base = public_base_url(self.config)
        if base:
            providers['emergency'] = self._clash_provider(
                'emergency', 'E',
                f'{base}/sub/{token}?format=clash-proxies&channel=emergency',
                self._CLASH_EMERGENCY_INTERVAL, token,
            )
        for n, mirror in enumerate(self.mirror_bases(), 1):
            providers[f'mirror-{n}'] = self._clash_provider(
                f'mirror-{n}', f'M{n}',
                f'{mirror}/sub/{token}?format=clash-proxies',
                self._CLASH_MIRROR_INTERVAL, token,
            )
        return providers

    def _clash_provider(
        self, name: str, label: str, url: str, interval: int, token: str,
        *, lazy: Optional[bool] = None,
    ) -> dict:
        provider = {
            'type': 'http',
            'url': url,
            'path': f'./providers/{name}.yaml',
            'interval': interval,
            # Fetched DIRECT, never through the tunnel. Without `proxy`
            # mihomo routes the fetch by the profile's rules (MATCH,VPN →
            # the tunnel — checked on mihomo 1.19.32), so a channel meant
            # to deliver replacement servers would die together with the
            # servers it is meant to replace.
            'proxy': 'DIRECT',
            'health-check': {
                'enable': True,
                'url': self._clash_probe_url(token, name),
                'interval': self._CLASH_PROVIDER_HC_INTERVAL,
            },
            # Same names as the profile's own proxies; a prefix keeps the
            # copies apart in the VPN list (a select group resolves a
            # pick by name — without it the provider copy could never be
            # chosen by hand).
            'override': {'additional-prefix': f'[{label}] '},
        }
        if lazy is not None:
            provider['health-check']['lazy'] = lazy
        return provider

    def _clash_telemetry_providers(self, token: Optional[str], protocol_of: dict) -> dict:
        """The per-protocol telemetry providers (IMPROVEMENT_PLAN E8): one
        ``p-<proto>`` per protocol the profile holds (cascade order, the
        reserve ``p-de`` last), each ``?format=clash-proxies&only=<proto>``
        — that protocol's server alone — health-checked on
        ``/probe/<token>/p-<proto>`` every 10 min. The rows they leave in
        ``client_probe`` are per protocol: a protocol whose rows stop
        while the user's other protocols keep reporting is dark for this
        user (DPIMonitor R6, the C2 dashboard).

        No group ``use``s them: the servers already sit in VPN / Cascade /
        Auto, and a second copy of each in the UI would only confuse. That
        works because of ``lazy: false`` — checked on mihomo 1.19.32 with a
        provider no group uses: with ``lazy: false`` its proxies are tested
        at load and on every interval; with the default ``lazy: true`` only
        the load-time check runs, then "Skip once health check because we
        are lazy" (nothing touches an unused provider). So no extra group.

        Fetched DIRECT, like the channels (§32): a telemetry fetch routed
        through the tunnel would fail exactly when the data matters. Only
        with a public address and a token: the probe url lives there."""
        base = public_base_url(self.config)
        if not (base and token):
            return {}
        allowed = self.telemetry_protocols()
        providers = {}
        for proto in protocol_of.values():
            proto = proto or CLASH_RESERVE_PROTOCOL
            name = f'{CLASH_TELEMETRY_PREFIX}{proto}'
            if proto not in allowed or name in providers:
                continue
            providers[name] = self._clash_provider(
                name, 'P', f'{base}/sub/{token}?format=clash-proxies&only={proto}',
                self._CLASH_TELEMETRY_INTERVAL, token, lazy=False,
            )
        return providers

    @staticmethod
    def _clash_excluded(names: List[str], protocol_of: dict, demoted) -> List[str]:
        """Proxies Cascade and Auto (and the sing-box ``auto``, C1) leave
        out: the ones whose cascade protocol is demoted for this user (E3).
        Anything unusable as
        a protocol set — None, a non-iterable, junk names — excludes
        nothing. Nor does a demotion that covers every cascade protocol:
        what would be left is the reserve node alone or nothing, and a
        demotion must cost latency, never connectivity (they all stay
        in the order, the fallback group skips the dead ones itself)."""
        try:
            demoted = {p for p in (demoted or ()) if isinstance(p, str)}
        except TypeError:
            return []
        excluded = [n for n in names if protocol_of.get(n) in demoted]
        if not any(protocol_of.get(n) and n not in excluded for n in names):
            return []
        return excluded

    # The server-first front on entry (IMPROVEMENT_PLAN G4, AGENTS.md §62;
    # scripts/server_first_front.py): it writes one banner line before the
    # client sends anything, then pipes to haproxy (Reality, xhr) or to
    # shadow-tls. A filter in front of entry drops every connection from
    # Russia in which the client sends first. The NekoVPN app gets a twin of
    # each such server on the front's port, marked for its core (client repo,
    # core/neko_server_first.go): the core dials the twin through its local
    # helper, which drops the banner, and removes the marker before mihomo
    # reads the proxy.
    SERVER_FIRST_MARKER = 'neko-server-first'
    SERVER_FIRST_SUFFIX = '-sf'
    _SERVER_FIRST_PORT_SETTING = {
        'reality': 'SF_REALITY_PORT',
        'xhr': 'SF_REALITY_PORT',     # haproxy routes it by SNI, like :8443
        'stls': 'SF_STLS_PORT',
    }
    _NEKO_VERSION = re.compile(r'^v?(\d+)\.(\d+)\.(\d+)(?:-neko\.(\d+))?(?:\+[0-9A-Za-z.]+)?$')

    def server_first_ports(self) -> dict:
        """``{cascade protocol: front port}`` for the protocols the front
        serves on this deployment. An empty or unusable setting is no
        twin."""
        out = {}
        for proto, setting in self._SERVER_FIRST_PORT_SETTING.items():
            value = str(getattr(self.config, setting, '') or '').strip()
            if value.isdigit() and 1 <= int(value) <= 65535:
                out[proto] = int(value)
        return out

    @classmethod
    def _neko_version_key(cls, text) -> Optional[tuple]:
        """``0.9.2-neko.5`` → ``(0, 9, 2, 5)``; a plain ``0.9.3`` counts as
        neko.0 of that base. Anything else is None."""
        if not isinstance(text, str):
            return None
        m = cls._NEKO_VERSION.match(text.strip())
        if not m:
            return None
        return tuple(int(g or 0) for g in m.groups())

    def server_first_for(self, app_version) -> bool:
        """Whether a NekoVPN app of ``app_version`` (None: not the app) gets
        the twins: the front serves some protocol, ``NEKO_SF_MIN_VERSION``
        is set, and the app is at least that version — an older app has no
        helper, and the banner would break its handshake."""
        if not self.server_first_ports():
            return False
        floor = self._neko_version_key(getattr(self.config, 'NEKO_SF_MIN_VERSION', ''))
        have = self._neko_version_key(app_version)
        return floor is not None and have is not None and have >= floor

    def _server_first_twins(self, proxies: List[dict], calls: List[str],
                            protocol_of: dict) -> tuple:
        """``(proxies, calls, protocol_of)`` with a twin right before each
        server the front serves: the same proxy on the front's port, named
        ``<name>-sf``, with the marker. Before, not after: with the filter in
        place the twin is the one that works, and where there is no filter
        it costs one round trip more.

        A twin's protocol is ``<proto>-sf``: DPIMonitor's demotions name the
        plain protocol, and a demotion of the server that the filter kills
        must not take its twin out of Cascade along with it. A twin of a
        call server goes right before it in Calls too."""
        ports = self.server_first_ports()
        out, twin_of, by_protocol = [], {}, dict(protocol_of)
        for proxy in proxies:
            proto = protocol_of.get(proxy.get('name'))
            if proto in ports:
                twin = copy.deepcopy(proxy)
                twin['name'] = f"{proxy['name']}{self.SERVER_FIRST_SUFFIX}"
                twin['port'] = ports[proto]
                twin[self.SERVER_FIRST_MARKER] = True
                out.append(twin)
                twin_of[proxy['name']] = twin['name']
                by_protocol[twin['name']] = f'{proto}{self.SERVER_FIRST_SUFFIX}'
            out.append(proxy)
        twin_calls = []
        for name in calls:
            if name in twin_of:
                twin_calls.append(twin_of[name])
            twin_calls.append(name)
        return out, twin_calls, by_protocol

    def _with_exit_direct(self, proxies: List[dict], calls: List[str], protocol_of: dict,
                          user, server: dict) -> tuple:
        """``(proxies, calls, protocol_of)`` with the server straight to exit
        (``exit_direct.server_for``, AGENTS.md §81): a unit's VLESS + Reality
        behind the server-first front on exit, so it carries the marker.

        Right after the last ``-sf`` twin: next in line when entry's front
        stops answering, before the plain servers the filter kills. In Calls
        after hy2, which is better for calls where UDP passes, and before the
        rest: ShadowTLS carries no UDP, so without hy2 this is the server
        that does. Its protocol is no cascade protocol: no demotion and no
        telemetry provider names it, like the twins."""
        prefix = (getattr(user, 'email', '') or 'user').split('@')[0]
        proxy = self._to_clash_proxy({
            'type': 'vless', 'tag': f'{prefix}-{exit_direct.PROTOCOL}',
            'server': server['host'], 'server_port': server['port'],
            'uuid': user.uuid, 'flow': server['flow'], 'packet_encoding': 'xudp',
            'tls': {'enabled': True, 'server_name': server['sni'],
                    'utls': {'enabled': True, 'fingerprint': self._fp(user.uuid)},
                    'reality': {'enabled': True, 'public_key': server['public_key'],
                                'short_id': server['short_id']}},
        }, {})
        proxy[self.SERVER_FIRST_MARKER] = True
        at = 1 + max((i for i, p in enumerate(proxies) if p.get(self.SERVER_FIRST_MARKER)),
                     default=-1)
        out = proxies[:at] + [proxy] + proxies[at:]
        lead = 1 if calls and protocol_of.get(calls[0]) == 'hy2' else 0
        return (out, calls[:lead] + [proxy['name']] + calls[lead:],
                {**protocol_of, proxy['name']: exit_direct.PROTOCOL})

    def build_clash_config(
        self,
        user,
        enabled_protocols: Tuple[str, ...],
        *,
        lockdown: bool = False,
        demoted: Iterable[str] = frozenset(),
        big_check: bool = False,
        server_first: bool = False,
        exit_server: Optional[dict] = None,
    ) -> str:
        """The main profile for Clash/mihomo clients (FlClash) — same
        servers, rules and DNS policy as ``build_singbox_config``. That
        matters because Hiddify keeps only the outbounds of a sing-box
        profile and drops everything else (calls group, RU-direct,
        always-proxy list, lockdown DNS); Clash clients apply the profile
        as is. Proxies are CONVERTED from the sing-box outbounds, so
        every server parameter still lives in one place.

        Groups (IMPROVEMENT_PLAN E3–E5, E20):
          * ``Cascade`` (fallback, the default of ``VPN``) — the first
            live server in ``enabled_protocols`` order, which is already
            the EFFECTIVE cascade (operator order → lockdown projection →
            DPIMonitor demotions to the tail → tier filter, see
            ``get_cascade_order``), the reserve DE node last. The cascade
            runs on the client, not only in key issuance.
          * ``Auto`` (url-test) — the fastest of the same set.
          * ``demoted`` — protocols DPIMonitor holds at the tail for this
            user's ASN; Cascade and Auto leave them out, ``VPN`` (the
            manual pick) keeps them, ``Calls`` moves them to its end.
          * ``VPN`` (select): Cascade, Auto, then one ``<server> → Cascade``
            fallback group per server (``_clash_manual_picks``): a server
            picked by hand serves while it answers, then Cascade does. Never
            a bare server: a select group does not fall over (§79).
          * ``Calls`` (fallback, since 2026-11) — the servers that carry
            UDP, hy2 first, then Reality and the DE reserve (xudp inside
            TCP), Turbo last; the channels' copies after them.
          * ``Own`` (fallback, hidden) — for our own pages alone
            (``_own_host_rules``): PASS, then what ``Cascade`` holds.
          * the groups health-check gstatic, like the sing-box profile;
            our ``/probe/<token>/<provider>`` is the providers' health
            check only — telemetry, never a failover input.
          * ``Cascade`` and ``Auto`` also take the proxies of the
            ``emergency`` / ``mirror-<n>`` providers, after the profile's
            own (``Calls`` its call servers among them); ``VPN`` does not.
          * telemetry (E8): one ``p-<proto>`` provider per protocol the
            profile holds, ``lazy: false``, used by no group — each
            health-checks only its own protocol on our ``/probe``, so
            ``client_probe`` tells per protocol what still gets through
            for this user (``_clash_telemetry_providers``).

        ``big_check`` (IMPROVEMENT_PLAN F, E5, an experiment for testers):
        Cascade / Auto / Calls check our ``/probe-big`` instead of gstatic —
        a 204 with ~20 KB of headers, so a path that freezes after 16 KB
        fails the check and the group moves on. It sits behind exit's
        Caddy: while exit is down the DE reserve fails that check too.

        ``server_first`` (IMPROVEMENT_PLAN G4, AGENTS.md §62; the /sub
        handler sets it for a NekoVPN app that has the helper,
        ``server_first_for``): a ``-sf`` twin before each server the
        server-first front serves (``_server_first_twins``). The telemetry
        providers stay per plain protocol: ``<proto>-sf`` is no telemetry
        protocol.

        ``exit_server`` (AGENTS.md §81; ``exit_direct.server_for``, the same
        handler, for the same app only): the server straight to exit, past
        entry (``_with_exit_direct``). None, the default, adds nothing.

        Not carried over: TLS ClientHello fragmentation — mihomo has no
        such option (sing-box ``tls.fragment`` on Reality / ws / stls).
        Emitted as JSON — a YAML 1.2 subset mihomo parses as a profile.

        With a public URL set the profile also points at the bot's rule
        lists (``bot/services/rule_lists.py``, IMPROVEMENT_PLAN E1): one
        ``rule-provider`` per list, refreshed hourly by the client — the
        profile itself only daily — so a list change reaches FlClash
        without a profile update. Without a public URL there is nothing to
        point at and the profile is exactly what it was before E1.
        """
        demoted = self._demoted_set(demoted)
        proxies, calls, protocol_of = self._clash_proxies(user, enabled_protocols,
                                                          emergency=lockdown)
        if server_first:
            proxies, calls, protocol_of = self._server_first_twins(proxies, calls, protocol_of)
        if exit_server and proxies:
            proxies, calls, protocol_of = self._with_exit_direct(
                proxies, calls, protocol_of, user, exit_server)
        names = [p['name'] for p in proxies]
        uuid = getattr(user, 'uuid', None) if user else None
        token = self.derive_token(uuid) if uuid else None
        # An empty cascade gets no channels either: there is nothing to
        # deliver and no group to deliver it to.
        providers = self._clash_providers(token) if names else {}
        use = list(providers)

        base_url = public_base_url(self.config)
        test_url = (f'{base_url}/probe-big' if big_check and base_url
                    else self._CLASH_TEST_URL)
        # The manual pick (2026-12-04, AGENTS.md §79): «<server> → Cascade»
        # for each server, never the bare server. A select group never falls
        # over, and the app keeps a pick across restarts and profile
        # updates: a user who once tapped hy2 stayed on a dead hy2 for three
        # hours while Cascade had stls up. No provider copies in VPN for
        # the same reason; they stay in Cascade, Auto and Calls.
        picks = self._clash_manual_picks(names, user, test_url) if names else []
        groups = [{'name': 'VPN', 'type': 'select',
                   'proxies': (['Cascade', 'Auto'] + [g['name'] for g in picks])
                   if names else ['DIRECT']}]
        if names:
            excluded = self._clash_excluded(names, protocol_of, demoted)
            kept = [n for n in names if n not in excluded]
            # SSH (E4) is the last resort: the tail of Cascade (it comes
            # last in the profile), never the fastest-wins Auto.
            last_resort = {p['name'] for p in proxies if p.get('type') == 'ssh'}
            cascade = {'name': 'Cascade', 'type': 'fallback', 'proxies': kept,
                       'url': test_url,
                       'interval': self._CLASH_GROUP_INTERVAL}
            auto = {'name': 'Auto', 'type': 'url-test',
                    'proxies': [n for n in kept if n not in last_resort] or kept,
                    'url': test_url,
                    'interval': self._CLASH_GROUP_INTERVAL, 'tolerance': 50}
            for group in (cascade, auto):
                if use:
                    group['use'] = use
                    if excluded:
                        # The providers carry every server; their copies of
                        # the demoted ones go by name.
                        # Anchored at the end: provider names carry a
                        # prefix, and u1-hy2 must not catch u1-hy2t.
                        group['exclude-filter'] = (
                            '(?:' + '|'.join(re.escape(n) for n in excluded) + ')$'
                        )
            groups += [cascade, auto] + picks
        if calls:
            # IMPROVEMENT_PLAN F, A1/A2: a fallback group — the first live
            # server in priority order (hy2, Reality, the DE reserve, Turbo;
            # see _collect_outbounds), with what DPIMonitor demotes for this
            # network moved to the end. The fastest-wins url-test it replaces
            # chased short probes (that is how Turbo used to take calls).
            calls = self._calls_order(calls, protocol_of, demoted)
            calls_group = {'name': 'Calls', 'type': 'fallback', 'proxies': calls,
                           'url': test_url,
                           'interval': self._CLASH_GROUP_INTERVAL}
            if use:
                # The channels' copies of the same servers, after the
                # profile's own: a call keeps a path when the servers
                # changed and the profile has not caught up. Only the call
                # servers — the providers carry every server — matched by
                # name, end-anchored like Cascade's exclude-filter (u1-hy2
                # must not catch u1-hy2t). One regex on purpose: mihomo
                # re-sorts a group by its filters when there are several.
                calls_group['use'] = use
                calls_group['filter'] = (
                    '(?:' + '|'.join(re.escape(n) for n in calls) + ')$'
                )
            groups.append(calls_group)

        own_hosts = self.own_hosts()
        mirrors = self._own_mirrors(own_hosts) if names else []
        if mirrors:
            # The way to our own pages (§85). PASS never passes the check,
            # so the group answers with it only when every server has
            # failed; the core then skips the rule and takes the next one,
            # DIRECT. The very members and address of Cascade: the core
            # keeps one state for a server and an address, and whatever
            # Cascade has found out is known here at once. [VPN, DIRECT]
            # would learn it from its own check alone: on the stand it was
            # still on the dead VPN after four minutes, and with gstatic
            # closed outside the tunnel it never left it.
            groups.append({**cascade, 'name': 'Own', 'hidden': True,
                           'proxies': ['PASS'] + kept})

        if lockdown:
            # B5: every lookup through the tunnel; proxy hostnames still
            # need a resolver that does not depend on the tunnel itself. So
            # do our own pages once they are let past it: there is no
            # ``direct-nameserver`` here (§85).
            outside = ['https://1.1.1.1/dns-query', 'system']
            dns_servers = {
                'nameserver': ['https://1.1.1.1/dns-query#VPN'],
                'proxy-server-nameserver': outside,
            }
            if own_hosts:
                dns_servers['nameserver-policy'] = {host: outside for host in own_hosts}
        else:
            dns_servers = {
                # The provider reads plain DNS, and GEOIP,RU needs the
                # address of every site no rule names: until 2026-12-24
                # each of them was asked for in the clear (§85). Two
                # resolvers: while the only one is down, every new site
                # would wait out the core's 5 s.
                'nameserver': ['https://1.1.1.1/dns-query#VPN',
                               'https://8.8.8.8/dns-query#VPN'],
                # Russian names (.ru whole, VK, Yandex) and whatever goes
                # DIRECT: a Russian resolver. Yandex and friends take a
                # foreign one for a VPN, and the provider reads these names
                # in the connection anyway.
                'nameserver-policy': {'geosite:category-ru': list(self._RU_RESOLVERS)},
                'direct-nameserver': list(self._RU_RESOLVERS),
                # Our own servers by name: through the tunnel they would
                # wait for themselves.
                'proxy-server-nameserver': list(self._RU_RESOLVERS),
            }

        config = {
            'mode': 'rule',
            'log-level': 'warning',
            'ipv6': False,
            'dns': {
                'enable': True,
                'ipv6': False,
                # fake-ip: a proxied name reaches the server unresolved.
                # The rules may still ask for its address: see above.
                'enhanced-mode': 'fake-ip',
                'fake-ip-range': '198.18.0.1/16',
                **dns_servers,
            },
            'sniffer': {
                'enable': True,
                'sniff': {
                    'TLS': {'ports': [443, 8443]},
                    'HTTP': {'ports': [80, 8080]},
                    'QUIC': {'ports': [443]},
                },
            },
            'proxies': proxies,
            'proxy-groups': groups,
        }
        # E8: the telemetry providers go after the channels and into no
        # group's ``use`` (see _clash_telemetry_providers).
        telemetry = self._clash_telemetry_providers(token, protocol_of) if names else {}
        if providers or telemetry:
            config['proxy-providers'] = {**providers, **telemetry}
        rule_providers = self._clash_rule_providers()
        if rule_providers:
            config['rule-providers'] = rule_providers
        config['rules'] = self._own_host_rules(own_hosts, mirrors) + self._clash_rules(
            'Calls' if calls else 'VPN', lists=bool(rule_providers))
        return json.dumps(config, ensure_ascii=False, indent=1)

    @staticmethod
    def _own_host_rules(own_hosts: List[str], mirrors: List[str]) -> List[str]:
        """The first rules of the profile: our own pages, ``mirrors``
        through the group ``Own``, then all of them DIRECT (AGENTS.md §85).

        First, because any rule that needs an address (``GEOIP``, inside an
        ``AND`` too) makes the core ask for the name through the tunnel, and
        a dead tunnel does not answer. TCP alone: a server without UDP would
        skip the rule and let a browser's QUIC out past a live tunnel."""
        return [f'AND,((NETWORK,TCP),(DOMAIN,{host})),{to}'
                for host in own_hosts
                for to in (('Own', 'DIRECT') if host in mirrors else ('DIRECT',))]

    def _clash_rule_providers(self) -> dict:
        """The bot's rule lists as http ``rule-providers`` (E1), or ``{}``
        when the bot does not know its public URL."""
        base = public_base_url(self.config)
        if not base:
            return {}
        return rule_lists.clash_rule_providers(base)

    def _clash_rules(self, udp_out: str, lists: bool = False) -> List[str]:
        """``_build_route_rules`` in Clash form, same order (first match
        wins): RU QUIC:443 direct (the VK "VPN detected" banner), every
        other UDP to the UDP-native group (Telegram calls), Telegram by
        IP, max.ru direct, the always-proxy list, RU direct, rest VPN.

        ``lists`` (E1): the bot's lists join their neighbours — the VPN
        lists right before the always-proxy geosites, the DIRECT lists
        right before ``category-ru``, ru-direct also in the QUIC:443
        carve-out. The operator's lists beat the generic databases, and
        a VPN list beats a DIRECT one."""
        ru_quic = [f'AND,((NETWORK,UDP),(DST-PORT,443),({m})),DIRECT'
                   for m in ('GEOSITE,category-ru', 'GEOIP,RU')]
        tg = [f'IP-CIDR{"6" if ":" in c else ""},{c},VPN,no-resolve'
              for c in self._TELEGRAM_IP_CIDRS]
        always_proxy = [f'GEOSITE,{t.split("-", 1)[1]},VPN'
                        for t in self._PROXY_RULE_SET_TAGS]
        list_vpn: List[str] = []
        list_direct: List[str] = []
        if lists:
            ru_quic += rule_lists.clash_quic_direct_rules()
            list_vpn = rule_lists.clash_list_rules('VPN')
            list_direct = rule_lists.clash_list_rules('DIRECT')
        return (
            ru_quic
            + [f'NETWORK,UDP,{udp_out}']
            + tg
            + ['DOMAIN-SUFFIX,max.ru,DIRECT']
            + list_vpn
            + always_proxy
            + list_direct
            + ['GEOSITE,category-ru,DIRECT', 'GEOIP,RU,DIRECT', 'MATCH,VPN']
        )

    @staticmethod
    def _to_clash_proxy(ob: dict, by_tag: dict) -> Optional[dict]:
        """One sing-box outbound → a mihomo proxy, for the shapes this
        service builds: VLESS(+Reality), Hysteria2 (+salamander, port
        hopping), VMess over httpupgrade, Shadowsocks behind ShadowTLS.
        ``None`` for anything else (the caller skips it)."""
        kind = ob.get('type')
        tls = ob.get('tls') or {}
        fingerprint = (tls.get('utls') or {}).get('fingerprint') or 'chrome'
        base = {'name': ob['tag'], 'server': ob['server'], 'port': ob['server_port']}
        if kind == 'vless':
            proxy = {**base, 'type': 'vless', 'uuid': ob['uuid'], 'network': 'tcp',
                     'udp': True, 'tls': True, 'servername': tls.get('server_name'),
                     'client-fingerprint': fingerprint}
            transport = ob.get('transport') or {}
            if transport.get('type') == 'xhttp':
                # E3: mihomo's VLESS XHTTP (adapter/outbound/vless.go,
                # XHTTPOptions); reuse-settings = XMUX.
                proxy['network'] = 'xhttp'
                proxy['xhttp-opts'] = {
                    'path': transport.get('path') or '/',
                    'mode': transport.get('mode') or 'auto',
                    'reuse-settings': {
                        'max-connections': str(transport.get('max_connections') or 3)},
                }
            elif transport:
                return None
            if ob.get('flow'):
                proxy['flow'] = ob['flow']
            if ob.get('packet_encoding') == 'xudp':
                proxy['packet-encoding'] = 'xudp'
            reality = tls.get('reality') or {}
            if reality.get('enabled'):
                proxy['reality-opts'] = {'public-key': reality['public_key']}
                if reality.get('short_id'):
                    proxy['reality-opts']['short-id'] = reality['short_id']
            return proxy
        if kind == 'hysteria2':
            proxy = {**base, 'type': 'hysteria2', 'password': ob['password'],
                     'udp': True, 'sni': tls.get('server_name')}
            if tls.get('alpn'):
                proxy['alpn'] = list(tls['alpn'])
            obfs = ob.get('obfs') or {}
            if obfs.get('type') == 'salamander':
                proxy['obfs'] = 'salamander'
                proxy['obfs-password'] = obfs['password']
            if ob.get('server_ports'):
                # sing-box ["443:443", "20000:40000"] → mihomo "443,20000-40000"
                ranges = []
                for r in ob['server_ports']:
                    lo, _, hi = r.partition(':')
                    ranges.append(lo if hi in ('', lo) else f'{lo}-{hi}')
                proxy['ports'] = ','.join(ranges)
                proxy['hop-interval'] = int(str(ob.get('hop_interval') or '30s').rstrip('s'))
            if ob.get('up_mbps'):
                proxy['up'] = f"{ob['up_mbps']} Mbps"
            if ob.get('down_mbps'):
                proxy['down'] = f"{ob['down_mbps']} Mbps"
            return proxy
        if kind == 'vmess':
            transport = ob.get('transport') or {}
            proxy = {**base, 'type': 'vmess', 'uuid': ob['uuid'],
                     'alterId': ob.get('alter_id', 0),
                     'cipher': ob.get('security') or 'auto', 'udp': True}
            if tls.get('enabled'):
                proxy.update({'tls': True, 'servername': tls.get('server_name'),
                              'client-fingerprint': fingerprint})
            if transport.get('type') in ('httpupgrade', 'ws'):
                proxy['network'] = 'ws'
                proxy['ws-opts'] = {
                    'path': transport.get('path') or '/',
                    'headers': {'Host': transport.get('host') or ob['server']},
                }
                if transport['type'] == 'httpupgrade':
                    proxy['ws-opts']['v2ray-http-upgrade'] = True
            elif transport:
                return None
            return proxy
        if kind == 'ssh':
            # E4: mihomo's ssh proxy; the host key is pinned.
            return {**base, 'type': 'ssh', 'username': ob['user'],
                    'password': ob['password'], 'host-key': list(ob.get('host_key') or [])}
        if kind == 'shadowsocks':
            proxy = {**base, 'type': 'ss', 'cipher': ob['method'],
                     'password': ob['password'], 'udp': True}
            if ob.get('detour'):
                front = by_tag.get(ob['detour']) or {}
                if front.get('type') != 'shadowtls':
                    return None
                front_tls = front.get('tls') or {}
                proxy.update({
                    'plugin': 'shadow-tls',
                    'client-fingerprint':
                        (front_tls.get('utls') or {}).get('fingerprint') or 'chrome',
                    'plugin-opts': {'host': front_tls.get('server_name'),
                                    'password': front['password'],
                                    'version': front.get('version', 3)},
                    # ShadowTLS is TCP-only, and UDP to entry:443 is the
                    # hy2 DNAT — an SS UDP relay there would be garbage.
                    'udp': False,
                })
            return proxy
        return None

    # ---------- Routing rule sets (RU bypass / proxy allow-list) ----------

    # Domains/IPs that must go through the proxy even if they're
    # geo-resolved to a Russian PoP (Google's RU edge, etc.). Order
    # matters — these are evaluated before the geoip-ru bypass.
    _PROXY_RULE_SET_TAGS = (
        'geosite-youtube',
        'geosite-meta',     # Facebook, Instagram, Threads, WhatsApp
        'geosite-twitter',  # X / formerly Twitter
        'geosite-github',
        'geosite-discord',
        'geosite-telegram',
        'geosite-openai',
        'geosite-anthropic',
        'geosite-google',   # Google-wide (Search, Drive, Docs, etc.)
    )
    # Domains/IPs that get the direct route — the user's traffic
    # never leaves the country, so VK / Yandex / banks / госуслуги
    # are fast and look like normal local traffic to the ISP.
    _DIRECT_RULE_SET_TAGS = (
        'geoip-ru',
        'geosite-category-ru',
    )

    # Telegram's own IP ranges (signaling + the voice/video "reflector"
    # servers that carry calls), from
    # https://core.telegram.org/resources/cidr.txt. Matched literally as
    # ``ip_cidr`` instead of a downloaded ``geoip-telegram`` rule set so
    # call routing has ZERO dependency on the .srs mirror (and keeps
    # working under a whitelist/lockdown where the mirror may be
    # unreachable). This is what actually forces call media through the
    # tunnel: the media is raw UDP to these IPs with no SNI, so the
    # domain-based ``geosite-telegram`` rule can never match it.
    _TELEGRAM_IP_CIDRS = (
        '91.105.192.0/23',
        '91.108.4.0/22',
        '91.108.8.0/22',
        '91.108.12.0/22',
        '91.108.16.0/22',
        '91.108.20.0/22',
        '91.108.56.0/22',
        '95.161.64.0/20',
        '149.154.160.0/20',
        '185.76.151.0/24',
        '2001:67c:4e8::/48',
        '2001:b28:f23c::/48',
        '2001:b28:f23d::/48',
        '2001:b28:f23f::/48',
        '2a0a:f280::/32',
    )

    # Self-hosted rule sets are served from the dashboard domain so
    # clients inside Russia (where raw.githubusercontent.com is often
    # blocked by РКН) can still download them. Falls back to SagerNet
    # GitHub mirrors if no dashboard URL is configured.
    _GEOSITE_URL = (
        'https://raw.githubusercontent.com/SagerNet/sing-geosite/'
        'rule-set/{tag}.srs'
    )
    _GEOIP_URL = (
        'https://raw.githubusercontent.com/SagerNet/sing-geoip/'
        'rule-set/{tag}.srs'
    )

    def _rule_set_url(self, tag: str) -> str:
        """Return rule-set URL, preferring self-hosted mirror."""
        base = public_base_url(self.config)
        if base:
            return f"{base}/rule-sets/{tag}.srs"
        if tag.startswith('geoip-'):
            return self._GEOIP_URL.format(tag=tag)
        return self._GEOSITE_URL.format(tag=tag)

    # Anti-DPI: TLS handshake fragmentation.
    # Breaks ClientHello into small chunks so ТСПУ cannot reassemble
    # the SNI field.  Effective against ~90% of Russian DPI boxes.
    #
    # sing-box < 1.12.0 expects ``tls.fragment`` as a boolean.
    # sing-box >= 1.12.0 also accepts a boolean, so this is the safest
    # default for the broadest client compatibility.
    _TLS_FRAGMENT = {
        'fragment': True,
    }

    def _build_rule_sets(self) -> list:
        """Remote rule-set descriptors. Client downloads them on first
        connect and caches; updates daily. ``download_detour=direct``
        so the first fetch doesn't loop through the proxy that's not
        up yet.
        """
        rs = []
        for tag in self._PROXY_RULE_SET_TAGS + self._DIRECT_RULE_SET_TAGS:
            rs.append({
                'type': 'remote',
                'tag': tag,
                'format': 'binary',
                'url': self._rule_set_url(tag),
                'download_detour': 'direct',
                'update_interval': '1d',
            })
        return rs

    def _build_route_rules(
        self, lang: str = 'ru', ru_exit_tag: str = None, calls_tag: str = None,
        own_rules: Iterable[dict] = (),
    ) -> list:
        """Route table evaluated top-to-bottom; first match wins.

        Order rationale:
        1. DNS protocol packets → dedicated dns outbound (sing-box requirement).
        2. clash_mode user overrides — explicit Direct/Global from the
           Hiddify mode switch wins over the auto rules below. Then our own
           pages (``own_rules``, §85): they open with every server dead.
        3. For lang='en': RU-geo content (VK/Yandex/etc) → ru-exit so foreign
           users can access RU-geo-blocked services from abroad.
        4. Telegram by IP — force calls (UDP media) + signaling through the
           tunnel, ABOVE the RU-direct bypass, so voice/video isn't throttled.
        5. Always-proxy allow-list (YT/Meta/X/GitHub/etc.) — these have
           to tunnel even when their CDN serves from a Russian PoP.
        6. RU geoip + geosite bypass — VK/Yandex/banks/госуслуги direct, but
           TCP only.
        7. Blanket UDP → UDP-native path — carries Telegram voice/video to
           any peer (RU or abroad); TCP falls through to ``final``.
        8. Final ``proxy`` — anything not matched defaults to tunneling.

        Args:
            lang: User's language ('en' or 'ru'). EN users get RU-exit routing.
            ru_exit_tag: Tag of the RU-exit outbound (if lang='en' and it exists).
            calls_tag: Tag of the UDP-native 'calls' selector, or None if this
                deployment has no UDP-native outbound (then UDP falls to proxy).
            own_rules: The rules for our own pages, by name and for TCP alone.
        """
        # Telegram call media (and all UDP) prefers a UDP-native outbound
        # (Reality/Hy2); fall back to the general proxy selector when the
        # deployment has none.
        udp_out = calls_tag or 'proxy'

        # Where RU-domestic QUIC should land: the home connection for RU
        # users, the RU exit for foreigners — either way the same
        # country as the TCP path for those sites.
        ru_quic_out = ru_exit_tag if (lang == 'en' and ru_exit_tag) else 'direct'

        tg_cidr = list(self._TELEGRAM_IP_CIDRS)
        rules = [
            {'protocol': 'dns', 'outbound': 'dns-out'},
            # Explicit Direct mode wins (user chose "no VPN").
            {'clash_mode': 'Direct', 'outbound': 'direct'},
            *own_rules,
            # RU-domestic HTTP/3 (QUIC = UDP:443) must NOT ride the
            # blanket UDP rule below: VK sees the session's TCP from a
            # home IP but its QUIC probes from the exit IP and shows
            # the "VPN detected" banner. Port-scoped to 443 so Telegram
            # P2P call media (random high UDP ports, even to RU
            # residential peers) still tunnels past RKN's call
            # throttle.
            {'rule_set': list(self._DIRECT_RULE_SET_TAGS), 'network': 'udp',
             'port': [443], 'outbound': ru_quic_out},
            # ALL other UDP → the UDP-native transport (Hy2/Reality). This
            # sits ABOVE clash_mode Global on purpose: when the user manually
            # picks a server in the client (Hiddify sets Global, routing
            # everything through that one outbound), call media would
            # otherwise go down whatever they picked — and a TCP-only
            # transport (ShadowTLS/CDN) simply can't carry UDP, so the call
            # dies. Confirmed in the field: calls work ONLY when Hy2 is the
            # active protocol; any other selection breaks them. Forcing UDP
            # to `udp_out` here makes voice/video ride Hy2 no matter what
            # the user selected. DNS is already peeled off above.
            {'network': 'udp', 'outbound': udp_out},
            # Telegram signaling (TCP, by IP — MTProto hits DC IPs with no
            # SNI so the domain rule can't catch it) must tunnel too.
            {'ip_cidr': tg_cidr, 'outbound': 'proxy'},
            # Explicit Global mode → remaining (TCP) traffic via selected proxy.
            {'clash_mode': 'Global', 'outbound': 'proxy'},
            # max.ru — direct (no VPN, no blocking).
            {'domain_suffix': ['max.ru'], 'outbound': 'direct'},
        ]

        # For EN users: RU-geo content → RU-exit (so they can access VK/Yandex from abroad)
        if lang == 'en' and ru_exit_tag:
            rules.append({
                'rule_set': ['geosite-category-ru', 'geoip-ru'],
                'outbound': ru_exit_tag,
            })

        # Always-proxy allow-list (YT/Meta/etc) — TCP; UDP already routed above.
        rules.append({
            'rule_set': list(self._PROXY_RULE_SET_TAGS),
            'outbound': 'proxy',
        })

        # For RU users: domestic TCP traffic direct (skip if EN user already
        # has RU-exit rule). UDP is intentionally NOT here — it was already
        # sent to the UDP transport at the top so P2P call media to a Russian
        # peer tunnels instead of going direct into RKN's call throttle.
        if lang != 'en' or not ru_exit_tag:
            rules.append({
                'rule_set': list(self._DIRECT_RULE_SET_TAGS),
                'network': 'tcp',
                'outbound': 'direct',
            })

        return rules

    # ---------- Per-protocol outbound builders ----------

    def _build_outbound(self, proto: str, user) -> Any:
        """Dispatch by protocol short-name; returns a dict or a list
        of dicts (for chained outbounds). ``None`` if the protocol
        isn't fully configured on this deployment."""
        uuid = user.uuid
        email_prefix = (user.email or 'user').split('@')[0]
        builder = self._outbound_builders().get(proto)
        if builder is None:
            return None
        try:
            return builder(uuid, email_prefix)
        except Exception as e:
            logger.error(f"subscription: failed to build {proto} outbound: {e}")
            return None

    def _outbound_builders(self) -> dict:
        """Protocol short-name → builder ``(uuid, name_prefix)``. Shared by
        ``_build_outbound`` and ``telemetry_protocols`` (E8), so the
        telemetry set is decided by the very builders the profile uses."""
        # NOTE: 'xhttp' is deliberately absent. The :2054 inbound runs
        # Xray's XHTTP transport, which sing-box does not implement at
        # all — its similarly-named "http" transport is plain HTTP/2 and
        # cannot talk to an XHTTP server. Emitting it here produced an
        # outbound that could never connect, and it also polluted the
        # 'auto' urltest ranking. Confirmed in prod: the :2054 inbound
        # carried zero sessions while ShadowTLS/Reality carried all the
        # traffic. Xray-core clients still get xhttp through
        # build_xray_config and the share-links list.
        return {
            'reality': self._build_reality,
            'hy2': self._build_hy2,
            'hy2t': self._build_hy2t,
            'ws': self._build_ws,
            'stls': self._build_stls,
            'xhr': self._build_xhr,
        }

    def _build_reality(self, uuid: str, name_prefix: str) -> Optional[dict]:
        cfg = self.config
        host = entry_public_host(cfg)
        pbk = cfg.REALITY_PUBLIC_KEY or ''
        sni = cfg.SNI_VALUE or 'www.microsoft.com'
        sid = getattr(cfg, 'SID_VALUE', None)
        port = int(getattr(cfg, 'ENTRY_NODE_PORT', 443) or 443)
        if not (host and pbk and sni):
            return None
        reality_cfg = {'enabled': True, 'public_key': pbk}
        if sid is not None:
            reality_cfg['short_id'] = sid
        return {
            'type': 'vless',
            'tag': f'{name_prefix}-reality',
            'server': host,
            'server_port': port,
            'uuid': uuid,
            'flow': 'xtls-rprx-vision',
            'packet_encoding': 'xudp',
            'tls': {
                'enabled': True,
                'server_name': sni,
                'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                'reality': reality_cfg,
                **self._TLS_FRAGMENT,
            },
        }

    def _build_hy2(self, uuid: str, name_prefix: str) -> Optional[dict]:
        port = int(getattr(self.config, 'HY2_PORT', 8400) or 8400)
        hop = getattr(self.config, 'HY2_HOP_PORTS', '') or ''
        return self._hy2_outbound(uuid, name_prefix, '-hy2', port, hop)

    def _build_hy2t(self, uuid: str, name_prefix: str) -> Optional[dict]:
        """Turbo Hy2: second exit-side hysteria instance with Brutal CC
        honoured. Unlike the share-link (where bandwidth params are
        non-standard), the sing-box outbound carries real up_mbps /
        down_mbps hints, so config-format clients get Brutal for real.
        """
        cfg = self.config
        port_raw = (getattr(cfg, 'HY2T_PORT', '') or '').strip()
        if not port_raw:
            return None
        try:
            port = int(port_raw)
        except ValueError:
            return None
        hop = getattr(cfg, 'HY2T_HOP_PORTS', '') or ''
        return self._hy2_outbound(
            uuid, name_prefix, '-hy2t', port, hop,
            up_mbps=int(getattr(cfg, 'HY2T_UP_MBPS', 20) or 20),
            down_mbps=int(getattr(cfg, 'HY2T_DOWN_MBPS', 60) or 60),
        )

    def _hy2_outbound(
        self,
        uuid: str,
        name_prefix: str,
        tag_suffix: str,
        port: int,
        hop: str,
        up_mbps: Optional[int] = None,
        down_mbps: Optional[int] = None,
    ) -> Optional[dict]:
        cfg = self.config
        host = getattr(cfg, 'HY2_HOST', '') or ''
        if not host:
            return None
        sni = getattr(cfg, 'HY2_SNI', host) or host
        ob = {
            'type': 'hysteria2',
            'tag': f'{name_prefix}{tag_suffix}',
            'server': host,
            'server_port': port,
            'password': uuid,
            'tls': {
                'enabled': True,
                'server_name': sni,
                'alpn': ['h3'],
            },
        }
        # Brutal bandwidth hints (turbo only) — the server honours them
        # because the turbo instance runs ignoreClientBandwidth: false.
        if up_mbps:
            ob['up_mbps'] = up_mbps
        if down_mbps:
            ob['down_mbps'] = down_mbps
        # Salamander obfuscation — makes the QUIC packets look like random
        # noise so РКН's UDP/QUIC throttle can't fingerprint them. Without
        # it plain Hy2 handshakes through but the data stream gets choked
        # to a timeout (observed: client connects, tx=0, idle-disconnect),
        # which kills Telegram calls (the only UDP transport). Must match
        # the server's obfs.salamander.password.
        obfs_pw = getattr(cfg, 'HY2_OBFS_PASSWORD', '') or ''
        if obfs_pw:
            ob['obfs'] = {'type': 'salamander', 'password': obfs_pw}
        # Port hopping — the client sprays the QUIC flow across a whole
        # UDP port range instead of a single port. РКН throttles Hy2 by
        # port/flow on the user's last mile (confirmed: handshake passes,
        # sustained stream chokes to a timeout even WITH obfs), so a
        # single fixed port gets rate-limited to death; hopping spreads
        # the flow so no one port trips the throttle. The entry node DNATs
        # each range to the matching exit port (iptables 'hy2-hop' /
        # 'hy2t-hop').
        if hop:
            # The env value follows the hysteria2-URI ``mport`` convention
            # (comma-separated, e.g. "443,20000:40000") because
            # ``generate_hy2_link`` emits it verbatim. sing-box instead
            # wants a LIST of "start:end" ranges and rejects both a
            # comma-joined string and a bare port with "bad port range" —
            # an error that aborts the ENTIRE config, not just this
            # outbound. Split on commas and widen single ports.
            ports = []
            for part in hop.split(','):
                part = part.strip()
                if not part:
                    continue
                ports.append(part if ':' in part else f'{part}:{part}')
            if ports:
                ob['server_ports'] = ports
                ob['hop_interval'] = '30s'
        return ob

    # Transports a sing-box profile cannot carry: sing-box has no XHTTP
    # (see the note in _outbound_builders). Such outbounds exist for the
    # Clash form, the xray form and the share links only.
    CLASH_ONLY_TRANSPORTS = ('xhttp',)

    def _build_xhr(self, uuid: str, name_prefix: str) -> Optional[dict]:
        """VLESS + XHTTP + Reality (IMPROVEMENT_PLAN F, E3), in the internal
        sing-box-like shape the Clash converter reads — NOT valid sing-box
        (``transport.type`` xhttp): ``build_singbox_config`` drops it.

        Reaches its server through entry's haproxy :8443, which routes it by
        its SNI (``XHR_SNI``, a dest of its own). The server must be an xray
        of its own on exit, not a panel inbound (scripts/setup_xhr_exit.sh,
        AGENTS.md §51). One multiplexed HTTP/2 session instead of a TLS
        handshake per connection; the client keeps at most
        ``XHR_MAX_CONNECTIONS`` of them (the advice for RU networks is
        three). No Vision flow: XHTTP does not carry it. Off while XHR_SNI
        is empty."""
        cfg = self.config
        sni = getattr(cfg, 'XHR_SNI', '') or ''
        host = entry_public_host(cfg)
        pbk = getattr(cfg, 'XHR_PUBLIC_KEY', '') or getattr(cfg, 'REALITY_PUBLIC_KEY', '') or ''
        if not (isinstance(sni, str) and sni and host and pbk and uuid):
            return None
        try:
            port = int(getattr(cfg, 'XHR_PORT', 0) or getattr(cfg, 'ENTRY_NODE_PORT', 443) or 443)
        except (TypeError, ValueError):
            port = 443
        sid = getattr(cfg, 'XHR_SID', '') or getattr(cfg, 'SID_VALUE', '') or ''
        try:
            max_conns = int(getattr(cfg, 'XHR_MAX_CONNECTIONS', 3) or 3)
        except (TypeError, ValueError):
            max_conns = 3
        return {
            'type': 'vless',
            'tag': f'{name_prefix}-xhr',
            'server': host,
            'server_port': port,
            'uuid': uuid,
            'packet_encoding': 'xudp',
            'tls': {
                'enabled': True,
                'server_name': sni,
                'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                'reality': {'enabled': True, 'public_key': pbk, 'short_id': sid},
            },
            'transport': {
                'type': 'xhttp',
                'path': getattr(cfg, 'XHR_PATH', '') or '/xhr',
                'mode': 'auto',
                'max_connections': max_conns,
            },
        }

    def _build_ws(self, uuid: str, name_prefix: str) -> Optional[dict]:
        """VMess over httpupgrade through Cloudflare.

        ECH is deliberately OFF. Enabling it without an inline config
        makes sing-box fetch the key from a DNS HTTPS (type 65) record
        first; RU/KZ mobile resolvers routinely drop that record type,
        and the handshake then fails outright instead of degrading. The
        SNI here is the CDN hostname anyway, so hiding it buys little.
        """
        cfg = self.config
        host = getattr(cfg, 'WS_HOST', '') or ''
        if not host:
            return None
        port = int(getattr(cfg, 'WS_PORT', 2053) or 2053)
        sni = getattr(cfg, 'WS_SNI', host) or host
        path = getattr(cfg, 'WS_PATH', '/api/v1/forecast') or '/'
        return {
            'type': 'vmess',
            'tag': f'{name_prefix}-cdn-ws',
            'server': host,
            'server_port': port,
            'uuid': uuid,
            'security': 'auto',
            'alter_id': 0,
            'transport': {
                'type': 'httpupgrade',
                'host': host,
                'path': path,
            },
            'tls': {
                'enabled': True,
                'server_name': sni,
                'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                **self._TLS_FRAGMENT,
            },
        }

    def _build_stls(self, uuid: str, name_prefix: str) -> Optional[list]:
        """ShadowTLS-v3 fronting Shadowsocks-2022.

        Sing-box models this as two outbounds: a Shadowsocks outbound
        that detours through a ShadowTLS outbound. Returns both as a
        list; the first item is the one the selector tags.
        """
        cfg = self.config
        host = getattr(cfg, 'STLS_HOST', '') or ''
        stls_pw = getattr(cfg, 'STLS_PASSWORD', '') or ''
        salt = getattr(cfg, 'SS_USER_SALT', '') or ''
        server_pw = getattr(cfg, 'SS_SERVER_PASSWORD', '') or ''
        if not (host and stls_pw and salt and server_pw):
            return None
        port = int(getattr(cfg, 'STLS_PORT', 443) or 443)
        sni = getattr(cfg, 'STLS_SNI', 'www.microsoft.com') or 'www.microsoft.com'
        version = int(getattr(cfg, 'STLS_VERSION', 3) or 3)
        method = getattr(cfg, 'SS_METHOD', '2022-blake3-aes-128-gcm')
        user_pw = base64.b64encode(
            hmac.new(salt.encode(), uuid.encode(), hashlib.sha256).digest()[:16]
        ).decode()
        ss_tag = f'{name_prefix}-stls'
        stls_tag = f'{name_prefix}-stls-frontend'
        return [
            {
                'type': 'shadowsocks',
                'tag': ss_tag,
                'method': method,
                'password': f'{server_pw}:{user_pw}',
                'detour': stls_tag,
                'server': host,
                'server_port': port,
                # ShadowTLS is TCP-only, and UDP to entry:443 is the hy2
                # DNAT — an SS UDP relay there is garbage. Declared so a
                # client that drops the profile's groups (Hiddify keeps
                # only the outbounds and balances UDP over all of them)
                # never sends a call's UDP here (IMPROVEMENT_PLAN F, A3).
                # The Clash form says the same with ``udp: false``.
                'network': 'tcp',
            },
            {
                'type': 'shadowtls',
                'tag': stls_tag,
                'server': host,
                'server_port': port,
                'version': version,
                'password': stls_pw,
                'tls': {
                    'enabled': True,
                    'server_name': sni,
                    'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                    **self._TLS_FRAGMENT,
                },
            },
        ]

    def _build_ru_exit(self, user) -> Optional[dict]:
        """RU-exit Reality outbound for EN users accessing RU-geo content.

        Uses the same entry as the primary cascade (entry_public_host) but
        as an exit — traffic from foreign users exits to RU sites with
        a Russian IP, bypassing geo-blocks on VK/Yandex/etc.
        """
        cfg = self.config
        host = entry_public_host(cfg)
        pbk = cfg.REALITY_PUBLIC_KEY or ''
        sni = cfg.SNI_VALUE or 'www.microsoft.com'
        sid = getattr(cfg, 'SID_VALUE', None)
        port = int(getattr(cfg, 'ENTRY_NODE_PORT', 443) or 443)
        if not (host and pbk and sni):
            return None
        uuid = getattr(user, 'uuid', None)
        if not uuid:
            return None
        reality_cfg = {'enabled': True, 'public_key': pbk}
        if sid is not None:
            reality_cfg['short_id'] = sid
        return {
            'type': 'vless',
            'tag': 'ru-exit',
            'server': host,
            'server_port': port,
            'uuid': uuid,
            'flow': 'xtls-rprx-vision',
            'packet_encoding': 'xudp',
            'tls': {
                'enabled': True,
                'server_name': sni,
                'utls': {'enabled': True, 'fingerprint': self._fp(uuid)},
                'reality': reality_cfg,
                **self._TLS_FRAGMENT,
            },
        }
