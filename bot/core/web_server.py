"""Aiohttp web server for Telegram Mini App and API"""

import base64
import logging
import json
import re
import threading
import time
import asyncio
import hmac
import hashlib
import ipaddress
import math
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from urllib.parse import parse_qs, unquote, urlencode
from aiohttp import web
from pathlib import Path
from typing import List, Optional

from bot.config import Settings
from bot.config.constants import UserState
from bot.core.database import Database
from bot.core.state_machine import StateMachine
from bot.core.telegram_client import ok_age_s as telegram_ok_age_s
from bot.services.user_lifecycle import revoke_user_key
from bot.services.xui_service import XUIService
from bot.services.system_stats import SystemStatsService
from bot.services.subscription import SubscriptionService
from bot.services.bot_token import BotTokenChanger
from bot.services.site_weather import ANSWER_S as SITE_WEATHER_ANSWER_S
from bot.services.site_weather import SiteWeather, place_of
from bot.services.watchdog_link import AUTH_SCHEME as WATCHDOG_AUTH_SCHEME
from bot.services.watchdog_link import PROXY_HEADERS as WATCHDOG_PROXY_HEADERS
from bot.services.watchdog_link import WatchdogLink
from bot.utils.access_log import RedactingAccessLogger
from bot.utils.admin_token import verify_admin_token
from bot.utils.rate_limit import check_admin_rate_limit, get_admin_rate_limit_remaining
from bot.utils.prometheus import metrics, set_gauge_users, set_system_gauge
from bot.utils.user_label import user_label
from bot.services import netstat
from bot.utils.request_body import read_body
from bot.utils.unlogged import install as install_unlogged, unlogged

logger = logging.getLogger(__name__)


# Actions that map cleanly to a target UserState via StateMachine.transition().
ACTION_STATE_MAP = {
    'approve': UserState.PLATFORM_SELECT,
    'reject': UserState.REJECTED,
    'ban': UserState.BANNED,
    'unban': UserState.NEW,
    # `revoke` is like `ban` but also implies the user already had a key —
    # the side-effect handler will additionally call revoke_user_key.
    'revoke': UserState.BANNED,
}

# Actions that don't translate to a simple state transition. They're handled
# in dedicated branches in handle_user_action.
# `grant_paid` lives here (not in ACTION_STATE_MAP) because it's a billing
# mutation, not just a status flip — and billing must not ride in the
# notification side-effect path, which is skipped entirely when
# NotificationService is unavailable.
SPECIAL_ACTIONS = {'reset', 'grant_100gb', 'grant_paid', 'set_limit_ip',
                   'set_quota', 'set_expire'}

# Bytes-per-GB constant used by /grant_100gb. Keep in sync with bot.config.constants.
BYTES_PER_GB = 1024 ** 3

# /probe/<token>/<group>: the token is SubscriptionService.derive_token's
# 32 lowercase hex chars — anything else is answered without a lookup.
_PROBE_TOKEN_RE = re.compile(r'[0-9a-f]{32}')

# The dashboard's Authorization scheme (2026-11-20), compared lowercased:
# ``Authorization: NekoAdmin initData=<enc>&admin_token=<enc>``.
DASHBOARD_AUTH_SCHEME = 'nekoadmin'
# How long Mini App initData is good for after Telegram signed it (its
# auth_date, the moment the Mini App was opened). Before 2026-11-20 it had
# no limit at all (AGENTS.md §65).
INIT_DATA_MAX_AGE_S = 24 * 3600

# Address space no user's network is ever seen from: loopback, RFC 1918
# (docker bridges are 172.16/12, its default pools also 10/8 and
# 192.168/16), link-local, carrier-grade NAT, IPv6 loopback / ULA /
# link-local. An explicit list on purpose: ipaddress' ``is_private`` also
# covers the documentation ranges (192.0.2.0/24, 198.51.100.0/24,
# 203.0.113.0/24) and its definition moves between Python versions.
_INTERNAL_NETS = tuple(ipaddress.ip_network(n) for n in (
    '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
    '172.16.0.0/12', '192.168.0.0/16',
    '::1/128', 'fc00::/7', 'fe80::/10',
))
# Settings that hold the public address of one of our nodes. A value that
# is a host name rather than an IP is skipped, never resolved.
_OWN_NODE_SETTINGS = ('ENTRY_NODE_IP', 'ENTRY_PUBLIC_HOST', 'EXIT_NODE_IP', 'HY2_HOST',
                      'FALLBACK_NODE_HOST', 'SF_EXIT_HOST')


def _contact_email(user) -> Optional[str]:
    """The user's contact address, which the dashboard shows for a user
    without a Telegram username (``userLabel`` in app.js), or None."""
    value = getattr(user, 'contact_email', None)
    return value if isinstance(value, str) else None


def _deployed_version() -> str:
    """Deployed code version for the drift check in /health.

    ``bot/version.txt`` is written by scripts/deploy_to_entry.sh at
    deploy time (git sha + timestamp) and baked into the image by the
    ``COPY bot/`` in the Dockerfile. Absent in dev checkouts — the file
    is gitignored — so fall back to 'dev'. Repo-vs-prod drift bit twice
    (65b9b4c sat undeployed for 11 days); this makes it visible.
    """
    try:
        from pathlib import Path
        return (Path(__file__).resolve().parent.parent / 'version.txt') \
            .read_text().strip() or 'dev'
    except OSError:
        return 'dev'


# The NekoVPN app's SOS report body cap (POST /api/neko/sos/<token>).
NEKO_SOS_MAX_BODY = 16 * 1024

# scripts/neko_settings.py signs it on the dev machine; deployed with bot/.
NEKO_SETTINGS_PATH = Path(__file__).resolve().parents[1] / 'neko' / 'settings.json'

# GET /api/site/weather: so many wait for OpenWeather at once, the next ones
# are told to come later (handle_site_weather).
SITE_WEATHER_MAX_WAITING = 8

# Networks whose addresses are a hop in front of the client, never the
# client's own network (see handle_subscription).
CDN_HOP_ASNS = frozenset({'AS13335'})  # Cloudflare


class WebAppServer:
    """Lightweight web server for Mini App."""
    
    def __init__(
        self,
        config: Settings,
        db: Database,
        xui_service=None,
        cluster_manager=None,
        health_checker=None,
        notification_service=None,
        bot_instance=None,
    ):
        self.config = config
        self.db = db
        self.app = web.Application()
        self.xui = xui_service or XUIService(config)
        self.cluster_manager = cluster_manager
        self.health_checker = health_checker
        self.notification_service = notification_service
        self.bot = bot_instance
        self.state_machine = StateMachine(db)
        self.subscription = SubscriptionService(config)
        # Settings → «Токен бота»: status, the one-time shares, the change.
        self.bot_token = BotTokenChanger(config, db)
        # Settings → «Сторож бота»: the watchdog bot's token on its way to
        # DE, and what the watchdog is handed when it asks (§83).
        self.watchdog_link = WatchdogLink(config, db)
        # Settings → «Погода для сайта»: the OpenWeather key of the site on
        # entry, and the weather the site gets with it (§90). Its calls wait
        # for OpenWeather in two threads of their own: the default pool
        # serves /sub's lookups (§24).
        self.site_weather = SiteWeather(db)
        self._site_weather_pool = ThreadPoolExecutor(
            max_workers=2, thread_name_prefix='site-weather')
        self._site_weather_waiting = 0
        # Connected admin WebSocket clients. handle_user_action /
        # broadcast / other writes publish a dict here so every
        # client repaints instantly instead of waiting for the next
        # 5s poll.
        self._ws_clients: set = set()
        # hy2 auth quota gate: per-email cache of the panel lookup, filled
        # ONLY by background refreshes (never awaited on the auth path).
        # {email: (monotonic_ts, traffic_dict_or_None)}
        self._hy2_quota_cache: dict = {}
        # emails with a refresh in flight — a reconnect-looping client must
        # not stack refreshes (nor hammer the panel)
        self._hy2_quota_refreshing: set = set()
        # strong refs: the event loop keeps only weak ones to its tasks
        self._bg_tasks: set = set()
        # hy2 auth's two writes (_spawn_hy2_record) get a thread of their
        # own: on the shared default pool, a mass reconnect during a write
        # lock queued them ahead of the users lookups they were moved out of
        # the way of. Past HY2_RECORD_MAX_PENDING queued writes, new ones
        # are dropped (the answer never waits for them anyway).
        self._hy2_record_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='hy2-record')
        self._hy2_record_pending = 0
        # DE reserve provisioning off the /sub path (see
        # _schedule_fallback_provisioning): uuids with a call queued or
        # running, and the one thread those calls get.
        self._fallback_inflight: set = set()
        self._fallback_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='fallback-node')
        # NekoVPN app profile fetches (_schedule_neko_app), same shape:
        # uuids queued or running, one thread of their own.
        self._neko_inflight: set = set()
        self._neko_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix='neko-app')
        # /probe heartbeats (E4): token -> chat_id, rebuilt from users on
        # a miss (at most once a minute) and every 10 min; the last row
        # time per (chat_id, group) for the one-row-a-minute limit.
        self._probe_tokens: dict = {}
        self._probe_tokens_at: float = float('-inf')
        self._probe_tokens_lock: Optional[asyncio.Lock] = None
        self._probe_last: dict = {}
        # POST /api/neko/netstat: 30 requests an hour per subscription,
        # and none of its requests in aiohttp's logs (bot/utils/unlogged.py).
        self._netstat_limiter = netstat.RateLimiter()
        install_unlogged()
        self._setup_routes()
    
    def _setup_routes(self):
        """Register API and static routes."""
        # Public
        self.app.router.add_get('/health', self.handle_health)
        self.app.router.add_get('/metrics', self.handle_metrics)
        self.app.router.add_get('/api/me', self.handle_me)
        # Hysteria2 sidecar auth callback. NOT admin-gated — the
        # hysteria daemon calls this on every new connection. The
        # password (= user UUID) is the auth secret.
        self.app.router.add_post('/api/hy2/auth', self.handle_hy2_auth)
        self.app.router.add_post('/api/hy2t/auth', self.handle_hy2t_auth)
        # The keys both callbacks let in, hashed: the exit's auth relay
        # answers from them while the bot is down (A6). The exit's token.
        self.app.router.add_get('/api/hy2/keys', self.handle_hy2_keys)
        self.app.router.add_post('/api/dpi/exit_report', self.handle_dpi_exit_report)
        self.app.router.add_post('/api/healthcheck/report', self.handle_healthcheck_report)
        self.app.router.add_get('/api/ssh/users', self.handle_ssh_users)
        self.app.router.add_get('/api/xhr/users', self.handle_xhr_users)
        # Units (bot/services/units.py): the agent on a node asks whom each
        # unit carries and reports back. The exit's token.
        self.app.router.add_get('/api/units/users', self.handle_units_users)
        self.app.router.add_post('/api/units/report', self.handle_units_report)
        # The bot's watchdog on DE asks for its settings (the watchdog bot's
        # token, the chat, the topic). Its own key in the Authorization
        # header; never through a proxy (bot/services/watchdog_link.py).
        self.app.router.add_get('/api/watchdog/settings', self.handle_watchdog_settings)
        # The weather for the site on entry (bot/services/site_weather.py).
        # Asked by nginx on this machine; never through a proxy.
        self.app.router.add_get('/api/site/weather/{lat}/{lon}', self.handle_site_weather,
                                allow_head=False)
        # Sing-box subscription endpoint. Public — the path token is
        # the auth (HMAC of the user's UUID with the pinned subscription
        # secret as key, SubscriptionService.derive_token).
        # Returns the user's full cascade as one config the client
        # refreshes on a schedule; rotates IPs/paths without user
        # action.
        self.app.router.add_get('/sub/{token}', self.handle_subscription)
        # One-tap import into the NekoVPN app (bot/services/neko_client.py):
        # Telegram buttons take only https, the page carries the app link.
        self.app.router.add_get('/open/{token}', self.handle_open)
        self.app.router.add_get('/app', self.handle_app)
        self.app.router.add_get('/app/{token}', self.handle_app)
        self.app.router.add_get('/apk', self.handle_apk)
        self.app.router.add_get('/neko/windows', self.handle_windows)
        # The NekoVPN app's signed remote settings (client plan E14).
        self.app.router.add_get('/neko/settings', self.handle_neko_settings)
        # The NekoVPN app's SOS button (client plan E16/E23).
        self.app.router.add_post('/api/neko/sos/{token}', self.handle_neko_sos)
        # The NekoVPN app's network diagnostics (docs/NEKO6_PLAN.md D2).
        # Every method reaches the handler, which answers all but POST with
        # 405 itself: no request to this path leaves the caller's address
        # in the access log, a router's 405 included.
        self.app.router.add_route('*', '/api/neko/netstat', self.handle_neko_netstat)
        # Rule lists for Clash/mihomo clients (IMPROVEMENT_PLAN E1). Public
        # like /sub — the Clash profile points its rule-providers here and
        # FlClash pulls them hourly. Not /rule-sets/: that prefix is the
        # .srs mirror for sing-box (Caddy may serve it statically).
        self.app.router.add_get('/lists/clash/{name}.yaml', self.handle_rule_list)
        # Health-check target of the FlClash profile's proxy-providers
        # (E4). Public, always 204 (GET and HEAD — mihomo tests with
        # HEAD); the token in the path attributes the heartbeat to a user.
        self.app.router.add_get('/probe/{token}/{group}', self.handle_probe)
        self.app.router.add_route('*', '/probe-big', self.handle_probe_big)
        
        # Admin — read
        self.app.router.add_get('/api/admin/users', self.handle_admin_users)
        self.app.router.add_get('/api/admin/users/{chat_id}/detail', self.handle_admin_user_detail)
        self.app.router.add_get('/api/admin/health', self.handle_admin_health)
        self.app.router.add_get('/api/admin/stats', self.handle_admin_stats)
        self.app.router.add_get('/api/admin/audit', self.handle_admin_audit)
        self.app.router.add_get('/api/admin/system_info', self.handle_admin_system_info)
        self.app.router.add_get('/api/admin/logs', self.handle_admin_logs)
        self.app.router.add_get('/api/admin/nodes', self.handle_admin_nodes)
        self.app.router.add_get('/api/admin/xui_clients', self.handle_admin_xui_clients)
        self.app.router.add_get('/api/admin/subscriptions', self.handle_admin_subscriptions)
        self.app.router.add_get('/api/admin/online_clients', self.handle_admin_online_clients)
        self.app.router.add_get('/api/admin/traffic_history', self.handle_admin_traffic_history)
        self.app.router.add_get('/api/admin/ws', self.handle_admin_ws)
        self.app.router.add_get('/api/admin/plans', self.handle_admin_plans_get)
        self.app.router.add_get('/api/admin/reminders', self.handle_admin_reminders_get)
        self.app.router.add_get('/api/admin/dpi_metrics', self.handle_admin_dpi_metrics)
        self.app.router.add_get('/api/admin/alerts', self.handle_admin_alerts_get)
        self.app.router.add_get('/api/admin/protocol_stats', self.handle_admin_protocol_stats)
        self.app.router.add_get('/api/admin/dpi_reports', self.handle_admin_dpi_reports_get)
        self.app.router.add_get('/api/admin/units', self.handle_admin_units)
        self.app.router.add_post('/api/admin/alerts/{alert_id}/ack', self.handle_admin_alerts_ack)

        # Admin — write
        self.app.router.add_post(
            '/api/admin/users/{chat_id}/action',
            self.handle_user_action
        )
        self.app.router.add_post(
            '/api/admin/broadcast',
            self.handle_broadcast
        )
        self.app.router.add_post('/api/admin/plans', self.handle_admin_plans_set)
        self.app.router.add_post('/api/admin/reminders', self.handle_admin_reminders_set)
        self.app.router.add_get(
            '/api/admin/cascade_order', self.handle_admin_cascade_order_get,
        )
        self.app.router.add_post(
            '/api/admin/cascade_order', self.handle_admin_cascade_order_set,
        )
        self.app.router.add_get(
            '/api/admin/key_texts', self.handle_admin_key_texts_get,
        )
        self.app.router.add_post(
            '/api/admin/key_texts', self.handle_admin_key_texts_set,
        )
        self.app.router.add_post(
            '/api/admin/reminders/send', self.handle_admin_reminders_send,
        )
        # Settings → «Токен бота»
        self.app.router.add_get('/api/admin/bot_token', self.handle_admin_bot_token_get)
        self.app.router.add_post(
            '/api/admin/bot_token/challenge', self.handle_admin_bot_token_challenge,
        )
        self.app.router.add_post(
            '/api/admin/bot_token/apply', self.handle_admin_bot_token_apply,
        )
        # Settings → «Сторож бота»
        self.app.router.add_get('/api/admin/watchdog', self.handle_admin_watchdog_get)
        self.app.router.add_post(
            '/api/admin/watchdog/challenge', self.handle_admin_watchdog_challenge,
        )
        self.app.router.add_post(
            '/api/admin/watchdog/apply', self.handle_admin_watchdog_apply,
        )
        # Settings → «Погода для сайта»
        self.app.router.add_get('/api/admin/openweather', self.handle_admin_openweather_get)
        self.app.router.add_post(
            '/api/admin/openweather/challenge', self.handle_admin_openweather_challenge,
        )
        self.app.router.add_post(
            '/api/admin/openweather/apply', self.handle_admin_openweather_apply,
        )
        self.app.router.add_post(
            '/api/admin/openweather/clear', self.handle_admin_openweather_clear,
        )
        # Failure-report / ASN-heatmap endpoints — back the new Signals
        # dashboard tab where the operator triages user complaints and
        # spots per-ASN blocking patterns.
        self.app.router.add_get(
            '/api/admin/asn_heatmap', self.handle_admin_asn_heatmap,
        )
        self.app.router.add_get(
            '/api/admin/failure_reports', self.handle_admin_failure_reports,
        )
        self.app.router.add_post(
            '/api/admin/failure_reports/{report_id}/ack',
            self.handle_admin_failure_report_ack,
        )
        self.app.router.add_get(
            '/api/admin/geo_points', self.handle_admin_geo_points,
        )
        # Client-side success per protocol × ASN (IMPROVEMENT_PLAN C2) —
        # the Signals tab's "Клиенты по операторам" table.
        self.app.router.add_get(
            '/api/admin/client_health', self.handle_admin_client_health,
        )
        
        # Static files — explicit routes to avoid conflicts with API
        project_root = Path(__file__).parent.parent.parent
        static_dir = project_root / 'bot' / 'webapp'
        if static_dir.exists():
            self.app.router.add_get('/', self.handle_index)
            self.app.router.add_get('/style.css', self.handle_style)
            self.app.router.add_get('/app.js', self.handle_app_js)
            logger.info(f"Serving static files from {static_dir}")
        else:
            logger.warning(
                f"Static directory {static_dir} not found. "
                "Web UI will be unavailable."
            )

    # ==================== Auth ====================

    def _validate_init_data(self, init_data: str) -> Optional[dict]:
        """Validate Telegram Mini App initData: Telegram's signature, and
        an ``auth_date`` at most INIT_DATA_MAX_AGE_S old.

        Until 2026-11-20 the signature was all that counted, so an initData
        that reached a log (the dashboard sent it in every URL, §65) opened
        the dashboard until the bot token changed. A date ahead of this
        clock passes: only Telegram can sign one, so it means this clock
        is behind, and refusing it would lock the admin out for nothing.
        """
        if not init_data:
            return None
            
        try:
            parsed = {k: v[0] for k, v in parse_qs(init_data).items()}
            hash_str = parsed.pop('hash', None)
            if not hash_str:
                return None
                
            data_check_string = "\n".join(
                [f"{k}={v}" for k, v in sorted(parsed.items())]
            )
            secret_key = hmac.HMAC(
                b"WebAppData", 
                self.config.BOT_TOKEN.encode(), 
                hashlib.sha256
            ).digest()
            calc_hash = hmac.HMAC(
                secret_key, 
                data_check_string.encode(), 
                hashlib.sha256
            ).hexdigest()

            # As bytes: compare_digest raises on a str with non-ASCII in it
            if not hmac.compare_digest(calc_hash.encode(), hash_str.encode()):
                return None
            try:
                auth_date = int(parsed.get('auth_date', ''))
            except ValueError:
                return None
            if time.time() - auth_date > INIT_DATA_MAX_AGE_S:
                return None
            return json.loads(parsed.get('user', '{}'))
        except Exception as e:
            logger.error(f"initData validation error: {e}")
            return None

    @staticmethod
    def _dashboard_credentials(request: web.Request) -> tuple[str, str]:
        """``(initData, admin_token)`` of a dashboard request, '' for one
        it did not send.

        From the Authorization header when its scheme is NekoAdmin, else
        from the URL. Until 2026-11-20 the dashboard sent both in the URL,
        and aiohttp's access log wrote every URL into ``docker logs`` and
        bot.log. Both ride in one header because a request has one
        Authorization and the Mini App may hold both: after a bot-token
        change its initData is signed with the old token, and only the
        admin token the change handed out still opens the dashboard.
        Authorization rather than a header of our own: Caddy and most
        other loggers leave it out of their logs.

        The URL still works: a WebSocket cannot be given a header, and a
        page loaded before the change keeps sending the URL until it is
        reloaded. The access log redacts both (bot/utils/access_log.py).
        """
        scheme, _, creds = request.headers.get('Authorization', '').strip().partition(' ')
        if scheme.lower() == DASHBOARD_AUTH_SCHEME:
            fields = parse_qs(creds.strip())
            return (fields.get('initData', [''])[0],
                    fields.get('admin_token', [''])[0])
        return request.query.get('initData', ''), request.query.get('admin_token', '')

    def _validate_admin(self, request: web.Request) -> Optional[dict]:
        """Validate request is from an authenticated admin.

        Two credentials, read by _dashboard_credentials (the Authorization
        header, or the URL):
          1. Telegram WebApp initData — works only when the dashboard
             was opened via a `web_app` inline button (PM with bot).
          2. Signed admin token — works in any browser, generated by
             `/admin` for the URL fallback used in groups.

        Returns:
            Telegram user dict if valid admin, None otherwise.
        """
        init_data, admin_token = self._dashboard_credentials(request)
        if init_data:
            tg_user = self._validate_init_data(init_data)
            if tg_user and self.config.is_admin(str(tg_user.get('id'))):
                return tg_user

        if admin_token:
            admin_id = verify_admin_token(self.config.BOT_TOKEN, admin_token)
            if admin_id and self.config.is_admin(admin_id):
                return {'id': admin_id, 'username': f'admin_{admin_id}'}

        return None

    def _validate_admin_with_rate_limit(
        self,
        request: web.Request
    ) -> tuple[Optional[dict], Optional[web.Response]]:
        """Who is asking, then that admin's own rate limit: 60 requests a
        minute.

        The credentials are read first. A request without an admin's gets
        401 and is counted nowhere; an admin's is counted under the id the
        credentials proved, so each admin spends a budget of their own.

        Until 2026-12-23 the count came first and its key was
        ``request.remote``. Every dashboard request reaches the bot over
        one hop (exit's Caddy, the tunnel's forward, entry's docker proxy:
        §64), so that address was one for all of them: 60 requests a
        minute without credentials, from anyone who knew the dashboard's
        address, left every admin a 429, and the admins, their tabs and
        Hermes's calls from entry spent one budget between them (§82).

        The id as a string: initData carries a number and an admin token a
        string, and both are one admin.

        Args:
            request: Incoming request

        Returns:
            (tg_user_dict, error_response) - one will be None
            - If auth OK and rate limit OK: (user, None)
            - If auth failed: (None, 401 response)
            - If this admin is over the limit: (None, 429 response)
        """
        tg_user = self._validate_admin(request)
        if not tg_user:
            return None, web.json_response({'error': 'Unauthorized'}, status=401)

        admin_id = str(tg_user.get('id'))
        if not check_admin_rate_limit(admin_id):
            remaining = get_admin_rate_limit_remaining(admin_id)
            logger.warning(f"Admin rate limit exceeded for admin {admin_id}")
            return None, web.json_response(
                {
                    'error': 'Rate limit exceeded',
                    'remaining': remaining,
                    'retry_after': 60
                },
                status=429
            )

        return tg_user, None

    # ==================== Public Endpoints ====================

    async def handle_index(self, request: web.Request) -> web.Response:
        """Serve index.html for Telegram Mini App.

        Referrer-Policy strict-origin: `/admin` opens this page at
        `/?admin_token=…`, and by default its address went out whole as
        the Referer of every call the page made (into the access log) and,
        from older WebViews, to the CDNs, Google Fonts and the map tiles.
        Now they get the origin alone: OSM's tile servers refuse a page
        that sends no Referer, so not `no-referrer`.
        """
        project_root = Path(__file__).parent.parent.parent
        static_dir = project_root / 'bot' / 'webapp'
        index_path = static_dir / 'index.html'
        try:
            content = await asyncio.to_thread(index_path.read_text, encoding='utf-8')
            return web.Response(text=content, content_type='text/html',
                                headers={'Referrer-Policy': 'strict-origin'})
        except Exception as e:
            logger.error(f"Failed to serve index.html: {e}")
            return web.Response(status=404)

    async def handle_style(self, request: web.Request) -> web.Response:
        """Serve style.css."""
        project_root = Path(__file__).parent.parent.parent
        static_dir = project_root / 'bot' / 'webapp'
        css_path = static_dir / 'style.css'
        try:
            content = await asyncio.to_thread(css_path.read_text, encoding='utf-8')
            return web.Response(text=content, content_type='text/css')
        except Exception as e:
            logger.error(f"Failed to serve style.css: {e}")
            return web.Response(status=404)

    async def handle_app_js(self, request: web.Request) -> web.Response:
        """Serve app.js."""
        project_root = Path(__file__).parent.parent.parent
        static_dir = project_root / 'bot' / 'webapp'
        js_path = static_dir / 'app.js'
        try:
            content = await asyncio.to_thread(js_path.read_text, encoding='utf-8')
            return web.Response(text=content, content_type='application/javascript')
        except Exception as e:
            logger.error(f"Failed to serve app.js: {e}")
            return web.Response(status=404)

    async def handle_health(self, request: web.Request) -> web.Response:
        """Health check endpoint for Docker."""
        try:
            await asyncio.to_thread(self.db.get_stats)

            body = {
                'status': 'healthy',
                'service': 'vpn-bot',
                'database': 'connected',
                'version': _deployed_version(),
            }
            # How long ago Telegram last answered this bot: the watchdog on
            # DE pages «alive but mute» by it (§83). Absent in a process
            # that never called Telegram.
            age = telegram_ok_age_s()
            if age is not None:
                body['telegram'] = {'ok_age_s': int(age)}
            return web.json_response(body, status=200)
        except Exception as e:
            logger.error(f"Health check failed: {e}")
            return web.json_response({
                'status': 'unhealthy',
                'error': 'Internal server error'
            }, status=503)

    async def handle_metrics(self, request: web.Request) -> web.Response:
        """Prometheus metrics endpoint.

        Returns metrics in Prometheus exposition format.
        Can be scraped by Prometheus, Grafana, etc.
        """
        try:
            # Update live gauges before export
            stats = await asyncio.to_thread(self.db.get_stats)

            # User counts by status
            by_status = stats.get('by_status', {})
            set_gauge_users(
                by_status.get('total', 0) + by_status.get('new', 0) +
                by_status.get('pending_demo', 0) + by_status.get('demo', 0) +
                by_status.get('paid', 0),
                'total'
            )
            set_gauge_users(by_status.get('new', 0), 'new')
            set_gauge_users(by_status.get('demo', 0), 'demo')
            set_gauge_users(by_status.get('paid', 0), 'paid')
            set_gauge_users(by_status.get('pending_demo', 0), 'pending')

            # System stats
            try:
                system_stats = await asyncio.to_thread(SystemStatsService.get_stats)
                set_system_gauge('disk_usage_percent', system_stats.get('disk_usage', 0))
                set_system_gauge('memory_usage_percent', system_stats.get('memory_usage', 0))
                set_system_gauge('cpu_usage_percent', system_stats.get('cpu_usage', 0))
            except Exception:
                pass  # Non-fatal

            # Export metrics
            metrics_text = metrics.export()
            return web.Response(
                text=metrics_text,
                content_type='text/plain; version=0.0.4; charset=utf-8'
            )
        except Exception as e:
            logger.error(f"Metrics export failed: {e}")
            return web.Response(status=500)

    async def handle_me(self, request: web.Request) -> web.Response:
        """Fetch current user statistics."""
        init_data, _ = self._dashboard_credentials(request)
        tg_user = self._validate_init_data(init_data)
        
        if not tg_user:
            return web.json_response({'error': 'Unauthorized'}, status=401)
        
        chat_id = str(tg_user.get('id'))
        is_admin = self.config.is_admin(chat_id)
        
        if is_admin:
            return web.json_response({
                'is_admin': True,
                'chat_id': chat_id,
                'username': tg_user.get('username') or tg_user.get('first_name')
            })
        
        user = await asyncio.to_thread(self.db.get_user, chat_id)
        if not user or not user.email:
            return web.json_response(
                {'error': 'User not found or no VPN access'}, status=404
            )
            
        traffic = await self.xui.get_client_traffic(user.email) or {}
        
        return web.json_response({
            'is_admin': False,
            'status': user.status,
            'quota_gb': user.quota_gb,
            'consumed_bytes': (
                traffic.get('upload', 0) + traffic.get('download', 0)
            ),
            'expiry': user.subscription_expiry,
            'platform': user.platform
        })

    async def handle_hy2_auth(self, request: web.Request) -> web.Response:
        """Auth callback for the MAIN hysteria instance (:8400).

        Since 2026-08-23 the main instance is freemium: demo UUIDs
        connect too (the shared client_traffics quota still caps them
        at their 10 GB). The turbo instance keeps its own paid-only
        callback — see handle_hy2t_auth.
        """
        return await self._hy2_auth_common(request, paid_only=False)

    async def handle_hy2t_auth(self, request: web.Request) -> web.Response:
        """Auth callback for the TURBO hysteria instance (:8402).

        Turbo (Brutal CC) is the paid-tier speed exclusive, and the two
        hysteria daemons share password=uuid — so the tier gate has to
        live in the callback URL: config-turbo.yaml points here, and
        this route keeps the paid-statuses check the main route dropped.
        """
        return await self._hy2_auth_common(request, paid_only=True)

    # hy2 quota gate cache windows (see _hy2_auth_common). Younger than
    # FRESH: the cached panel reading decides as is. Older: it still decides
    # (a known over-quota user stays out while he reconnects), and a
    # background refresh replaces it. Older than STALE_MAX: forgotten — the
    # connect is let through and the refresh decides the next one.
    HY2_QUOTA_FRESH_S = 30
    HY2_QUOTA_STALE_MAX_S = 6 * 3600

    def _schedule_hy2_quota_refresh(self, email_id: str) -> None:
        """Refresh one client's panel counters without blocking the caller.

        At most one refresh per email in flight. A failed refresh keeps the
        previous reading — a panel hiccup must not flip a known over-quota
        user back to allowed. Never raises: this runs inside the auth path.
        """
        if not self.xui or email_id in self._hy2_quota_refreshing:
            return

        async def _refresh():
            import time as _time
            try:
                t = await self.xui.get_client_traffic(email_id)
            except Exception as e:
                logger.warning(f"hy2_auth: background quota refresh failed for {email_id}: {e}")
            else:
                self._hy2_quota_cache[email_id] = (_time.monotonic(), t)
            finally:
                self._hy2_quota_refreshing.discard(email_id)

        try:
            task = asyncio.get_running_loop().create_task(_refresh())
        except Exception as e:
            logger.warning(f"hy2_auth: could not schedule quota refresh: {e}")
            return
        self._hy2_quota_refreshing.add(email_id)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _hy2_quota_denies(self, email_id: str, *, refresh: bool, who=None) -> bool:
        """The hy2 quota gate: True when the panel's cached reading says the
        client is switched off or its quota is spent.

        Hy2 bytes are bridged into the panel's client_traffics on the exit
        host (hy2-traffic-collector), so the xray+hy2 quota is one shared
        counter there. Without this gate, an over-quota user kicked out of
        xray could still ride hy2 forever via reconnects.

        The panel is NEVER awaited here. Hysteria blocks the client's
        handshake on the auth callback, and the panel lookup (bot on entry
        -> panel on exit) cost ~95 ms per new hy2 connection — ~620 ms when
        the session had to log in again — on top of the ~100 ms the callback
        already costs: the "hysteria connects slowly" complaint of
        2026-09-30, a cost no other protocol pays. So the decision uses the
        per-email panel reading a BACKGROUND refresh left in the cache (see
        HY2_QUOTA_*). No reading yet (first connect since a bot restart) ->
        allow; with ``refresh`` (the live callback) the refresh this triggers
        gates the next connect. The exit relay's key list (handle_hy2_keys)
        asks without ``refresh``: a list of every key must not start a panel
        lookup per user.

        The panel stays the only source of truth: the bot's users.quota_gb
        is NOT the panel's limit (the probe user: 1 GB here, unlimited
        there) — deciding from it denied a user the panel allows."""
        import time as _time
        cached = self._hy2_quota_cache.get(email_id)
        age = _time.monotonic() - cached[0] if cached else None
        t = cached[1] if cached is not None and age < self.HY2_QUOTA_STALE_MAX_S else None
        if refresh and (cached is None or age >= self.HY2_QUOTA_FRESH_S):
            self._schedule_hy2_quota_refresh(email_id)
        if not t:
            return False
        # XUIService's API path speaks upload/download, its DB fallback
        # up/down — accept both.
        total = t.get('total') or 0
        used = (
            (t.get('upload') or t.get('up') or 0)
            + (t.get('download') or t.get('down') or 0)
        )
        if t.get('enable') is False or (total > 0 and used >= total):
            if refresh:
                logger.info(
                    f"hy2_auth: quota gate deny {who} "
                    f"(used {used} of {total}, enable={t.get('enable')})"
                )
            return True
        return False

    def _hy2_keys_payload(self, rows) -> dict:
        """``{"hy2": {hash: id}, "hy2t": {hash: id}}``: every key each
        callback would let in now — the same status, expiry and tier gate
        (hy2_keys.allows) and the same cached quota reading as the live
        path, and the id it would answer. Runs on the event loop, where the
        quota cache lives."""
        from bot.services import hy2_keys
        now = hy2_keys.utc_now()
        keys = {route: {} for route, _paid in hy2_keys.ROUTES}
        for uuid, chat_id, email, status, expiry in rows:
            if email and self._hy2_quota_denies(email, refresh=False):
                continue
            ident = email or str(chat_id)
            for route, paid_only in hy2_keys.ROUTES:
                if hy2_keys.allows(status, expiry, paid_only, now):
                    keys[route][hy2_keys.key_hash(uuid)] = ident
        return keys

    async def handle_hy2_keys(self, request: web.Request) -> web.Response:
        """GET /api/hy2/keys — what the exit's auth relay answers from while
        the bot does not answer (scripts/hy2_auth_relay.py, IMPROVEMENT_PLAN
        F, A6): ``{"ok", "hy2": {hash: id}, "hy2t": {hash: id}}``, the keys
        each callback would let in right now, hashed (hy2_keys.key_hash). The
        exit report's token."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        from bot.services import hy2_keys
        try:
            rows = await asyncio.to_thread(hy2_keys.read_rows, self.db)
        except Exception as e:
            logger.warning(f"hy2 keys: read failed: {e}")
            # 503, never an empty list: the relay keeps the list it has
            return web.json_response({'ok': False}, status=503)
        return web.json_response({'ok': True, **self._hy2_keys_payload(rows)},
                                 headers={'Cache-Control': 'no-store'})

    # Queued audit writes past which new ones are dropped (_spawn_hy2_record).
    HY2_RECORD_MAX_PENDING = 500

    def _hy2_lookup_user(self, password: str):
        """``(chat_id, email, status, expiry)`` of the key, or None when no
        user has it. RAISES when bot.db cannot be read — the caller must
        tell "no such key" from "could not look"."""
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT chat_id, email, status, subscription_expiry "
                "FROM users WHERE uuid = ? LIMIT 1",
                (password,),
            ).fetchone()
        return tuple(row) if row else None

    async def _hy2_user_row(self, password: str):
        """The users row behind a hy2 key, read on a worker thread: on the
        event loop a locked bot.db (5-s busy timeout) stalled every request
        the web server had in flight, not just this handshake.

        A read that fails falls back to the last row this key resolved to
        (``bot/services/hy2_auth_rows.py``: at most 15 min old, dropped when
        the key is revoked or its status changes): the same status and
        expiry gates then run on it, so an expired or demoted row still
        fails. A key never seen since the start fails closed, as before —
        a database error is never an "allow" for an unknown key. A good
        read without a row (revoked key) drops the remembered row."""
        from bot.services import hy2_auth_rows
        try:
            row = await asyncio.to_thread(self._hy2_lookup_user, password)
        except Exception as e:
            kept = hy2_auth_rows.recall(password)
            if kept is not None:
                age, row = kept
                logger.warning(
                    f"hy2_auth: db lookup failed ({e}); deciding from the row "
                    f"read {int(age)} s ago"
                )
                return row
            logger.warning(f"hy2_auth: db lookup failed: {e}")
            return None
        if row:
            hy2_auth_rows.remember(password, row)
        else:
            hy2_auth_rows.forget(password)
        return row

    def _hy2_record(self, geo_chat_id, geo: tuple, audit: tuple) -> None:
        """The auth callback's two writes, off the answer path: the user's
        last geo (only for an allow with something to write) and the audit
        row the adoption widget and DPIMonitor R4 read. Best-effort, each
        on its own — never raises."""
        cc, asn, city, lat, lon = geo
        if geo_chat_id and (cc or asn or city):
            try:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE users SET "
                        " last_country = COALESCE(?, last_country), "
                        " last_asn     = COALESCE(?, last_asn), "
                        " last_city    = COALESCE(?, last_city), "
                        " last_lat     = COALESCE(?, last_lat), "
                        " last_lon     = COALESCE(?, last_lon) "
                        "WHERE chat_id = ?",
                        (cc, asn, city, lat, lon, geo_chat_id),
                    )
                    conn.commit()
            except Exception as e:
                logger.warning(f"hy2_auth: last_geo update failed: {e}")
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "INSERT INTO hy2_auth_log "
                    "(chat_id, decision, addr_ip, country, asn, as_org) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    audit,
                )
                conn.commit()
        except Exception as e:
            logger.warning(f"hy2_auth: audit insert failed: {e}")

    def _spawn_hy2_record(self, geo_chat_id, geo: tuple, audit: tuple) -> None:
        """Run ``_hy2_record`` on its own thread after the answer is out.
        One thread for every write, never asyncio's default pool, which the
        users lookups use; past ``HY2_RECORD_MAX_PENDING`` queued writes a
        new one is dropped. Never raises: this sits on the auth path."""
        if self._hy2_record_pending >= self.HY2_RECORD_MAX_PENDING:
            logger.warning("hy2_auth: audit write queue full — dropping one")
            return

        async def _write():
            try:
                await asyncio.get_running_loop().run_in_executor(
                    self._hy2_record_pool, self._hy2_record, geo_chat_id, geo, audit)
            except Exception as e:
                logger.warning(f"hy2_auth: audit write failed: {e}")
            finally:
                self._hy2_record_pending -= 1

        try:
            task = asyncio.get_running_loop().create_task(_write())
        except Exception as e:
            logger.warning(f"hy2_auth: could not schedule the audit write: {e}")
            return
        self._hy2_record_pending += 1
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _hy2_auth_common(
        self, request: web.Request, paid_only: bool
    ) -> web.Response:
        """Hysteria2 sidecar auth callback.

        Called by the hysteria daemon on every new connection. The
        client sends ``auth`` = the user's UUID (which we also use as
        the Reality client id). We look it up in users.uuid and, if
        the user is active (demo/paid status, not banned, not expired),
        return ``{"ok": true, "id": "<email>"}``. Anything else fails
        closed.

        Why uuid-as-password: avoids a second secret to sync between
        bot and hysteria. Same secret protects the VLESS side already.

        Tracked in audit_log so we have a record of first-connect
        per user per day — useful for the dashboard's Hy2 adoption
        widget once it ships.
        """
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'ok': False}, status=400)
        password = (payload or {}).get('auth') or ''
        addr = (payload or {}).get('addr') or ''
        # Strip port if present: "1.2.3.4:1234" → "1.2.3.4". IPv6 has
        # colons too — but the hysteria daemon wraps v6 in [] so
        # rsplit(":", 1)[0] strips the port unambiguously.
        addr_ip = addr.rsplit(":", 1)[0] if addr else ''
        if addr_ip.startswith('[') and addr_ip.endswith(']'):
            addr_ip = addr_ip[1:-1]

        # Resolve country / ASN / city once — used by the audit row,
        # the dashboard adoption widget, the per-region cascade tuning,
        # and the new Signals map markers.
        #
        # Entry-node DNAT+MASQUERADE caveat: the hysteria daemon sits on
        # the exit host and all hy2 traffic arrives via the entry node's
        # UDP DNAT with SNAT, so ``addr_ip`` is ALWAYS the address of the
        # node in front of hysteria, never the real client IP: entry, or
        # a transit host that SNATs to its own address (the DE reserve
        # since 2026-11-18, when exit's IPv4 was blocked from Russia and
        # entry reached exit through it). Geo-resolving it would pin the
        # user to that node's network and clobber the accurate geo
        # captured by /sub fetches. Any address of ours (_is_own_address:
        # the node settings and internal space) skips both the geo lookup
        # and the users.last_geo write.
        is_node_ip = self._is_own_address(addr_ip)

        cc = asn = org = None
        city = lat = lon = None
        if not is_node_ip:
            try:
                from bot.services.geoip import (
                    lookup as _geo_lookup, lookup_asn, lookup_city,
                )
                if addr_ip:
                    g = _geo_lookup(addr_ip)
                    if g:
                        cc = g[0]
                    a = lookup_asn(addr_ip)
                    if a:
                        asn = a[0]
                        org = a[1] if len(a) > 1 else None
                    c = lookup_city(addr_ip)
                    if c:
                        city, _region, lat, lon = c
            except Exception:
                pass

        decision = 'deny'
        chat_id_str = None
        email_id = None

        if password:
            row = await self._hy2_user_row(password)
            if row:
                chat_id_str, email_id, status, expiry = row[0], row[1], row[2], row[3]
                # Status, expiry and tier (bot/services/hy2_keys.py; the
                # exit relay's key list runs the same gate). Turbo
                # (paid_only=True) mirrors PROTOCOL_TIER: a demo UUID
                # extracted from a free key must not unlock the Brutal
                # instance. The main instance additionally accepts the demo
                # cohort (freemium hy2 since 2026-08-23); everything else
                # (new/pending/rejected/banned) still fails closed on both.
                from bot.services import hy2_keys
                if hy2_keys.allows(status, expiry, paid_only):
                    decision = 'allow'

        # Quota gate (_hy2_quota_denies): the panel's cached reading, never
        # the panel itself on this path.
        if decision == 'allow' and email_id:
            if self._hy2_quota_denies(email_id, refresh=True, who=chat_id_str):
                decision = 'deny'

        # The writes go AFTER the answer (IMPROVEMENT_PLAN F, A4): hysteria
        # holds the client's handshake on this callback, and these used to
        # run on the event loop before it — a sqlite write lock (5-s busy
        # timeout, twice) delayed the handshake and every other request
        # the web server had in flight.
        self._spawn_hy2_record(
            chat_id_str if decision == 'allow' else None,
            (cc, asn, city, lat, lon),
            (chat_id_str, decision, addr_ip, cc, asn, org),
        )

        if decision == 'allow':
            logger.info(f"hy2_auth: allow {chat_id_str} ({email_id}) from {addr}")
            return web.json_response(
                {'ok': True, 'id': email_id or str(chat_id_str)}
            )
        logger.info(f"hy2_auth: deny from {addr}")
        return web.json_response({'ok': False})

    # Exit xray tags its inbounds "inbound-<port>"; map the known ports
    # to the protocol names the rest of the heatmap uses. Unknown tags
    # pass through raw so a new inbound is visible before we name it.
    _EXIT_TAG_PROTO = {
        'inbound-443': 'reality',
        'inbound-2053': 'cf-ws',
        'inbound-8444': 'ss2022',
        'inbound-2054': 'xhttp',
    }
    _REJECT_KIND_TAG = {
        'reality': 'reality',
        'ss2022': 'ss2022',
        'ws-upgrade': 'cf-ws',
    }
    # Users reach the exit through the entry node's DNAT+MASQUERADE, so
    # their source IP is always a node IP. Bucketing that under its real
    # geo would pin every user to the entry DC — use a marker bucket
    # instead. A reject spike here still matters: probes that follow a
    # user's handshake come through the same front door.
    DPI_TUNNEL_BUCKET_CC = '*TUNNEL*'

    def _dpi_token_ok(self, request) -> bool:
        """The exit / healthcheck reporters' shared token, compared in
        constant time as bytes: a non-ASCII header made ``compare_digest``
        raise on str, a 500 instead of a 403."""
        expected = (getattr(self.config, 'DPI_REPORT_TOKEN', '') or '').strip()
        got = request.headers.get('X-DPI-Token', '') or ''
        if not expected:
            return False
        return hmac.compare_digest(got.encode('utf-8', 'replace'), expected.encode('utf-8'))

    async def handle_dpi_exit_report(self, request: web.Request) -> web.Response:
        """Ingest the exit node's 5-min xray-log summary into dpi_metrics.

        Posted by scripts/exit_dpi_reporter.py (systemd timer on the
        exit host) — the only holder of the shared X-DPI-Token. The
        entry node's own access/error logs never carried user traffic
        (it's a DNAT front), so this feed is what makes the xray side
        of the DPI heatmap real: per-protocol accept counts plus
        scanner/probe rejects with their true source IPs.
        """
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'ok': False}, status=400)

        await asyncio.to_thread(self._store_presence, payload or {})
        # Idempotent (a unique key on the journal's own end time): a retried
        # window does not store its sessions twice.
        await asyncio.to_thread(self._store_hy2_sessions, payload or {})

        rows = await asyncio.to_thread(self._dpi_exit_rows, payload or {})
        # The heartbeat (IMPROVEMENT_PLAN F, B2): one row per report, an
        # empty one too — a quiet exit writes nothing to dpi_metrics, and
        # the inbound-drop alert must tell "no report" from "no connections".
        await asyncio.to_thread(self._store_exit_heartbeat, len(rows))
        if rows:
            try:
                with self.db._connect() as conn:
                    conn.executemany(
                        "INSERT INTO dpi_metrics ("
                        "snapshot_at, country, asn, as_org, inbound_tag, "
                        "conn_count, avg_session_sec, short_session_count, "
                        "rst_count, handshake_fail_count, "
                        "probe_ips_json, reason_buckets_json, "
                        "hsfail_users, user_ips_json) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        rows,
                    )
            except Exception as e:
                logger.warning(f"dpi_exit_report: insert failed: {e}")
                return web.json_response({'ok': False}, status=500)
        # After the dpi rows: a 500 above makes the reporter re-send this
        # window, and the usage it adds up must not count twice.
        await asyncio.to_thread(self._store_protocol_usage_from, payload or {},
                                self._presence_rows(payload or {}))
        return web.json_response({'ok': True, 'rows': len(rows)})

    # The healthcheck report (D1) is small JSON; a bigger body is junk.
    HEALTHCHECK_MAX_BYTES = 256 * 1024

    async def handle_healthcheck_report(self, request: web.Request) -> web.Response:
        """POST /api/healthcheck/report — scripts/protocol_healthcheck.py
        on its timer on entry (IMPROVEMENT_PLAN F, D1, ``--post``). Same
        shared token as the exit report. Stores the report; the alert
        ``check_healthcheck`` reads the newest one."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        length = request.content_length
        if length is not None and length > self.HEALTHCHECK_MAX_BYTES:
            return web.json_response({'ok': False}, status=413)
        try:
            raw = await request.read()
            if len(raw) > self.HEALTHCHECK_MAX_BYTES:
                return web.json_response({'ok': False}, status=413)
            payload = json.loads(raw.decode('utf-8'))
        except Exception:
            return web.json_response({'ok': False}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({'ok': False}, status=400)
        try:
            exit_code = int(payload.get('exit_code'))
        except (TypeError, ValueError):
            exit_code = None
        verdict = str(payload.get('verdict') or '')[:500]
        ok = await asyncio.to_thread(self._store_healthcheck, exit_code, verdict, payload)
        return web.json_response({'ok': ok}, status=200 if ok else 500)

    async def handle_ssh_users(self, request: web.Request) -> web.Response:
        """GET /api/ssh/users — the exit's sshd sync (scripts/setup_ssh_exit.sh,
        IMPROVEMENT_PLAN F, E4): ``{"users": [{"user", "hash"}]}`` for the
        paid users, SHA-512 crypt hashes only. The exit report's token."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        from bot.services import ssh_exit
        if not ssh_exit.enabled(self.config):
            return web.json_response({'ok': False, 'error': 'ssh exit not configured'},
                                     status=404)
        try:
            users = await asyncio.to_thread(ssh_exit.users_payload, self.db, self.config)
        except Exception as e:
            logger.warning(f"ssh users: read failed: {e}")
            # 503, never an empty list: the sync would delete every account
            return web.json_response({'ok': False}, status=503)
        return web.json_response({'ok': True, 'users': users},
                                 headers={'Cache-Control': 'no-store'})

    async def handle_xhr_users(self, request: web.Request) -> web.Response:
        """GET /api/xhr/users — the user sync of the exit's own xray for
        ``xhr`` (scripts/setup_xhr_exit.sh, bot/services/xhr_exit.py):
        ``{"users": [{"uuid"}], "server": {sni, pbk, sid, path},
        "in_cascade"}``. The exit report's token."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        from bot.services import xhr_exit
        try:
            server = xhr_exit.profile_server(self.config)
        except Exception as e:
            logger.warning(f"xhr users: profile check failed: {e}")
            return web.json_response({'ok': False}, status=503)
        if server is None:
            return web.json_response({'ok': False, 'error': 'xhr not configured'},
                                     status=404)
        try:
            payload = await asyncio.to_thread(xhr_exit.users_payload, self.db)
        except Exception as e:
            logger.warning(f"xhr users: read failed: {e}")
            # 503, never an empty list: the sync would drop every user
            return web.json_response({'ok': False}, status=503)
        return web.json_response({'ok': True, 'server': server, **payload},
                                 headers={'Cache-Control': 'no-store'})

    async def handle_units_users(self, request: web.Request) -> web.Response:
        """GET /api/units/users?unit=<name>&unit=<name> — whom each unit on a
        node carries (scripts/unit_agent.py, bot/services/units.py):
        ``{"units": {name: {"audience": "testers", "users": [{"uuid",
        "label"}]}}}``. 1-16 names, each a unit name, else 400. The exit
        report's token."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        from bot.services import units
        names = units.unit_names(request.query.getall('unit', []))
        if names is None:
            return web.json_response(
                {'ok': False, 'error': f'unit: 1-{units.MAX_UNITS_ASKED} names, '
                                       'each [a-z][a-z0-9-]{0,31}'}, status=400)
        try:
            payload = await asyncio.to_thread(units.users_payload, self.db, names)
        except Exception as e:
            logger.warning(f"units users: read failed: {type(e).__name__}: {e}")
            # 503, never an empty list: the agent would drop every user
            return web.json_response({'ok': False}, status=503)
        return web.json_response({'ok': True, **payload},
                                 headers={'Cache-Control': 'no-store'})

    async def handle_units_report(self, request: web.Request) -> web.Response:
        """POST /api/units/report — what the agent on a node saw: each unit's
        status, who is online from which addresses, per-user traffic in
        batches (bot/services/units.py ``store_report``, one transaction).
        Answers ``{"ok": true, "acked": [batch ids], "skipped": n}``; 400 a
        malformed report (the error names the field), 413 over 512 KB, 500
        when storing failed (nothing of the report kept). The exit report's
        token."""
        if not self._dpi_token_ok(request):
            return web.json_response({'ok': False}, status=403)
        from bot.services import units
        raw = await read_body(request, units.MAX_REPORT_BYTES)
        if raw is None:
            return web.json_response({'ok': False}, status=413)
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (ValueError, RecursionError):
            return web.json_response({'ok': False, 'error': 'the body: not JSON'},
                                     status=400)
        try:
            result = await asyncio.to_thread(units.store_report, self.db, payload)
        except units.BadReport as e:
            logger.warning(f"units report: refused: {e}")
            return web.json_response({'ok': False, 'error': str(e)}, status=400)
        except Exception as e:
            logger.warning(f"units report: not stored: {type(e).__name__}: {e}")
            return web.json_response({'ok': False}, status=500)
        return web.json_response({'ok': True, **result},
                                 headers={'Cache-Control': 'no-store'})

    def _store_healthcheck(self, exit_code, verdict: str, payload: dict) -> bool:
        from datetime import datetime
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "INSERT INTO healthcheck_reports (ts, exit_code, verdict, report_json) "
                    "VALUES (?, ?, ?, ?)",
                    (datetime.utcnow().isoformat(), exit_code, verdict,
                     json.dumps(payload, ensure_ascii=False, default=str)),
                )
                conn.commit()
            return True
        except Exception as e:
            logger.warning(f"healthcheck report: insert failed: {e}")
            return False

    # D4: why a hy2 session ended, from hysteria's "client disconnected"
    # error text, in a few stable words.
    _HY2_END_REASONS = (
        ('no recent network activity', 'idle-timeout'),
        ('application error 0x107', 'closed-by-server'),
        ('application error 0x100', 'closed-by-client'),
        ('timeout', 'timeout'),
        ('reset', 'reset'),
    )

    def _store_hy2_sessions(self, payload: dict) -> int:
        """hy2 sessions the exit reporter paired from the hysteria journal
        (``hy2_sessions``: ``[{id, unit, duration_s, error}]``) → the
        ``hy2_sessions`` table, ``id`` (the email hysteria logs) resolved to
        a chat_id. Never raises: a malformed block must not cost the
        heatmap rows."""
        items = payload.get('hy2_sessions') or []
        if not isinstance(items, list) or not items:
            return 0
        import time as _time
        from datetime import datetime
        now_s = _time.time()
        ts = datetime.utcnow().isoformat()
        rows = []
        emails = set()
        for item in items[:2000]:
            if not isinstance(item, dict):
                continue
            try:
                duration = int(item.get('duration_s'))
            except (TypeError, ValueError):
                continue
            if duration < 0:
                continue
            email = str(item.get('id') or '').strip()
            unit = str(item.get('unit') or '').strip()[:32]
            err = str(item.get('error') or '').lower()
            reason = next((label for needle, label in self._HY2_END_REASONS if needle in err),
                          'other' if err else 'none')
            # The journal's own end time (a current reporter): a day of
            # backlog stored at "now" counted in the 24-h line, and a
            # retried window is recognised by it (INSERT OR IGNORE).
            ended = ts
            try:
                epoch = float(item.get('ended_at'))
                if now_s - 7 * 86400 <= epoch <= now_s + 300:
                    ended = datetime.utcfromtimestamp(epoch).isoformat(timespec='milliseconds')
            except (TypeError, ValueError):
                pass
            rows.append((email, unit, duration, reason, ended))
            if email:
                emails.add(email)
        if not rows:
            return 0
        try:
            with self.db._connect() as conn:
                chat_of = {}
                if emails:
                    marks = ','.join('?' * len(emails))
                    chat_of = {e: c for e, c in conn.execute(
                        f"SELECT email, chat_id FROM users WHERE email IN ({marks})",
                        tuple(emails)).fetchall()}
                conn.executemany(
                    "INSERT OR IGNORE INTO hy2_sessions "
                    "(ended_at, chat_id, instance, duration_s, reason) VALUES (?, ?, ?, ?, ?)",
                    [(t, chat_of.get(e), u, d, r) for e, u, d, r, t in rows],
                )
                conn.commit()
        except Exception as e:
            logger.warning(f"dpi_exit_report: hy2 sessions insert failed: {e}")
            return 0
        return len(rows)

    def _store_exit_heartbeat(self, rows: int) -> None:
        """``exit_reports`` row for one received report. Never raises: a
        failed heartbeat only makes the alert read that slot as "no
        report", which keeps it quiet rather than wrong."""
        from datetime import datetime
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "INSERT INTO exit_reports (ts, rows) VALUES (?, ?)",
                    (datetime.utcnow().isoformat(), int(rows)),
                )
                conn.commit()
        except Exception as e:
            logger.warning(f"dpi_exit_report: heartbeat insert failed: {e}")

    def _store_presence(self, payload: dict) -> int:
        """Upsert the exit report's per-user inbound tags.

        Powers /onlines' protocol column. Kept separate from the
        dpi_metrics write so a malformed presence block can never cost
        us the heatmap rows — the exit reporter only advances its log
        offsets on a 2xx, and dropping this feed silently would be
        worse than showing no protocol at all.
        """
        rows = self._presence_rows(payload)
        if not rows:
            return 0
        try:
            with self.db._connect() as conn:
                conn.executemany(
                    "INSERT INTO user_presence "
                    "(email, inbound_tag, proto, conns, seen_at) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(email) DO UPDATE SET "
                    "inbound_tag=excluded.inbound_tag, "
                    "proto=excluded.proto, conns=excluded.conns, "
                    "seen_at=excluded.seen_at",
                    rows,
                )
        except Exception as e:
            logger.warning(f"dpi_exit_report: presence upsert failed: {e}")
            return 0
        return len(rows)

    def _presence_rows(self, payload: dict) -> list:
        """The presence block as ``(email, tag, proto, conns, ts)`` rows,
        malformed items skipped."""
        presence = payload.get('presence') or []
        if not isinstance(presence, list):
            return []
        from datetime import datetime
        ts = datetime.utcnow().isoformat()
        rows = []
        for item in presence:
            if not isinstance(item, dict):
                continue
            email = (item.get('email') or '').strip()
            tag = (item.get('tag') or '').strip()
            if not email or not tag:
                continue
            try:
                conns = int(item.get('conns') or 0)
            except (TypeError, ValueError):
                conns = 0
            # Unknown tags pass through raw, same as the heatmap does,
            # so a newly added inbound is visible before we name it.
            rows.append(
                (email, tag, self._EXIT_TAG_PROTO.get(tag, tag), conns, ts)
            )
        return rows

    def _store_protocol_usage_from(self, payload: dict, presence_rows: list) -> None:
        """D3: the report's per-(user, inbound) counts — the ``usage`` block
        of a current reporter (every inbound a user was accepted on, with
        its count), else the presence rows (an older reporter: the last tag
        per user only). Never raises."""
        usage = payload.get('usage')
        if not isinstance(usage, list):
            self._store_protocol_usage(presence_rows or [])
            return
        from datetime import datetime
        ts = datetime.utcnow().isoformat()
        rows = []
        for item in usage[:20000]:
            if not isinstance(item, dict):
                continue
            email = str(item.get('email') or '').strip()
            tag = str(item.get('tag') or '').strip()
            try:
                conns = int(item.get('conns') or 0)
            except (TypeError, ValueError):
                continue
            if email and tag and conns > 0:
                rows.append((email, tag, self._EXIT_TAG_PROTO.get(tag, tag), conns, ts))
        self._store_protocol_usage(rows)

    def _store_protocol_usage(self, rows: list) -> None:
        """D3: add this report's per-user accepted connections to the day's
        ``protocol_usage`` (the presence block is per window, so it sums).
        A user switching protocols within a window shows under the one it
        ended on — the reporter keeps the last tag. Never raises."""
        day = rows[0][4][:10] if rows else None
        if not day or not any(r[0] for r in rows):
            return
        try:
            with self.db._connect() as conn:
                emails = sorted({r[0] for r in rows})
                marks = ','.join('?' * len(emails))
                chat_of = {e: c for e, c in conn.execute(
                    f"SELECT email, chat_id FROM users WHERE email IN ({marks})",
                    tuple(emails)).fetchall()}
                usage = [(day, str(chat_of[e]), proto, int(conns or 0))
                         for e, _tag, proto, conns, _ts in rows if chat_of.get(e)]
                conn.executemany(
                    "INSERT INTO protocol_usage (day, chat_id, proto, conns) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(day, chat_id, proto) DO UPDATE SET "
                    "conns = conns + excluded.conns",
                    usage,
                )
                conn.commit()
        except Exception as e:
            logger.warning(f"dpi_exit_report: protocol usage upsert failed: {e}")

    # A reject entry's ``origin`` (AGENTS.md §66): the exit reporter's verdict
    # on its address. 'user' = it also logged in as one of our users, so the
    # failure is that user's client on a bad path; 'unknown' = no login seen.
    # An entry without one (a reporter from before §66) is not told apart.
    DPI_ORIGIN_USER = 'user'
    DPI_ORIGINS = ('user', 'unknown')

    def _dpi_exit_rows(self, payload: dict) -> list:
        """Geo-bucket the exit report into dpi_metrics row tuples.

        ``probe_ips_json`` gets the addresses of the failures that are not a
        user's: an accepted connection's address is a user's by definition
        and never goes there (until §66 it did, and the dashboard listed
        users as "probes"); a reject from a user's address goes to
        ``user_ips_json`` and ``hsfail_users``. One of our own addresses
        (the tunnel bucket) is shared by every user and every scanner, so
        its failures are never counted as a user's."""
        from datetime import datetime
        ts = datetime.utcnow().isoformat()
        try:
            from bot.services.geoip import lookup as geo_lookup, lookup_asn
        except Exception:
            geo_lookup = lookup_asn = None
        # The address the §61 reach check names in its PROXY header: our own
        # handshake, never a user (bot/services/exit_reach.py).
        from bot.services.exit_reach import MARK_SRC as reach_mark

        def geo_key(ip: str):
            if not ip:
                return (None, None, '')
            # A connection that came through one of our nodes (entry's
            # MASQUERADE, or a transit host SNATing to its own address)
            # carries the node's address, not the client's.
            if self._is_own_address(ip):
                return (self.DPI_TUNNEL_BUCKET_CC, None, 'entry-forward')
            cc = asn = None
            org = ''
            try:
                if geo_lookup:
                    g = geo_lookup(ip)
                    if g:
                        cc = g[0]
                if lookup_asn:
                    a = lookup_asn(ip)
                    if a:
                        asn = a[0]
                        org = a[1] if len(a) > 1 else ''
            except Exception:
                pass
            return (cc, asn, org or '')

        buckets: dict = {}

        def bucket(key):
            return buckets.setdefault(
                key, {'conns': 0, 'fails': 0, 'ips': {}, 'reasons': {},
                      'fails_users': 0, 'user_ips': {}, 'not_told': False}
            )

        def add(counts: dict, ip: str, n: int) -> None:
            counts[ip] = counts.get(ip, 0) + n

        for entry in (payload.get('access') or []):
            raw_tag = entry.get('tag') or ''
            tag = self._EXIT_TAG_PROTO.get(raw_tag, raw_tag)
            if not tag:
                continue
            seen = 0
            for ip, n in (entry.get('ips') or {}).items():
                n = int(n or 0)
                seen += n
                if ip == reach_mark:
                    continue
                bucket((*geo_key(ip), tag))['conns'] += n
            # Connections beyond the reporter's per-bucket top-IP cap
            # still count — they just lose their geo.
            extra = max(0, int(entry.get('conns') or 0) - seen)
            if extra:
                bucket((None, None, '', tag))['conns'] += extra

        for rej in (payload.get('rejects') or []):
            raw_kind = rej.get('kind') or ''
            tag = self._REJECT_KIND_TAG.get(raw_kind, raw_kind)
            if not tag:
                continue
            reason = (rej.get('reason') or '')[:120]
            origin = rej.get('origin')
            told = origin in self.DPI_ORIGINS
            from_user = origin == self.DPI_ORIGIN_USER
            seen = 0
            for ip, n in (rej.get('ips') or {}).items():
                n = int(n or 0)
                seen += n
                if ip == reach_mark:
                    continue
                b = bucket((*geo_key(ip), tag))
                b['fails'] += n
                b['not_told'] = b['not_told'] or not told
                if ip and not self._is_own_address(ip):
                    if from_user:
                        b['fails_users'] += n
                        add(b['user_ips'], ip, n)
                    else:
                        add(b['ips'], ip, n)
                if reason:
                    b['reasons'][reason] = b['reasons'].get(reason, 0) + n
            extra = max(0, int(rej.get('count') or 0) - seen)
            if extra:
                b = bucket((None, None, '', tag))
                b['fails'] += extra
                b['not_told'] = b['not_told'] or not told
                if from_user:
                    b['fails_users'] += extra
                if reason:
                    b['reasons'][reason] = b['reasons'].get(reason, 0) + extra

        def top(counts: dict):
            best = sorted(counts.items(), key=lambda kv: -kv[1])[:10]
            return json.dumps(best) if best else None

        rows = []
        for (cc, asn, org, tag), b in buckets.items():
            rows.append((
                ts, cc, asn, org, tag,
                int(b['conns']),
                None,  # avg_session_sec: access.log has no session end
                0,     # short_session_count: same
                0,     # rst_count: host row covers it
                int(b['fails']),
                top(b['ips']),
                json.dumps(b['reasons']) if b['reasons'] else None,
                None if b['not_told'] else int(b['fails_users']),
                top(b['user_ips']),
            ))
        return rows

    def _is_own_address(self, ip: str) -> bool:
        """Is ``ip`` ours — one of our nodes, or internal address space —
        rather than a user's network?

        A client that refreshes its profile THROUGH the tunnel reaches /sub
        from the node the tunnel leaves by (the exit, the entry, the DE
        reserve), and a hairpin through a docker bridge arrives as 172.x.
        Geo-resolving such an address stamps the node's ASN and country on
        the user, and the per-ASN cascade and DPIMonitor rules then count
        them as a customer of our hoster.
        """
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if addr.version == 6 and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if any(addr in net for net in _INTERNAL_NETS):
            return True
        for name in _OWN_NODE_SETTINGS:
            value = str(getattr(self.config, name, '') or '').strip()
            try:
                if value and ipaddress.ip_address(value) == addr:
                    return True
            except ValueError:
                continue
        return False

    def _record_sub_fetch(
        self, chat_id: str, country, asn,
        city=None, lat=None, lon=None,
    ) -> None:
        """Insert one row into sub_fetches with the full geo snapshot.
        Runs in a thread because the rest of /sub already uses
        asyncio.to_thread for DB I/O.
        """
        try:
            with self.db._connect() as conn:
                conn.execute(
                    "INSERT INTO sub_fetches "
                    "(chat_id, country, asn, city, lat, lon) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (chat_id, country, asn, city, lat, lon),
                )
                conn.commit()
        except Exception as e:
            logger.warning(f"sub_fetches insert failed: {e}")

    def _schedule_fallback_provisioning(self, user) -> None:
        """Provision a payer on the DE reserve without making /sub wait, or
        take the client of a user it is closed to off it: a lapsed payer, a
        demo user's ticket (``FallbackNodeService.sync_client``:
        ``reserve_allowed`` decides).

        A panel request may take its full 15-s timeout, and a failed call is
        not cached. Awaited inline, a blackholed panel held every paid fetch
        that missed the cache for that long. The profile carries the DE
        outbound either way, and it authenticates once this call lands.

        At most one call per uuid is queued or running, so a client that
        retries /sub does not stack them. The calls run one at a time on a
        thread of their own. On the default pool, a few hung calls would
        fill the pool that every to_thread of this server shares, /sub's
        own token lookup included. With one thread, a dead panel costs one
        timeout: the calls queued behind it find the panel in its skip
        window. Never raises.
        """
        uuid = getattr(user, 'uuid', None)
        if not uuid or uuid in self._fallback_inflight:
            return

        async def _provision():
            from bot.services.fallback_node import FallbackNodeService
            try:
                await asyncio.get_running_loop().run_in_executor(
                    self._fallback_pool,
                    FallbackNodeService(self.config).sync_client, user,
                )
            except Exception as e:
                logger.warning(f'sub: fallback provisioning failed for {user.chat_id}: {e}')
            finally:
                self._fallback_inflight.discard(uuid)

        try:
            task = asyncio.get_running_loop().create_task(_provision())
        except Exception as e:
            logger.warning(f'sub: could not schedule fallback provisioning: {e}')
            return
        self._fallback_inflight.add(uuid)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def _schedule_neko_app(self, user, version: str, mode=None) -> None:
        """A profile fetch by the NekoVPN app: record it and the app's
        ``neko_mode`` (bot/services/client_mode.py, §79), and raise a demo
        key to the app allowance (bot/services/demo_tiers.py) without
        making /sub wait. The panel call may take its 15-s timeout, so
        it runs like the reserve provisioning above: at most one call per
        uuid queued or running, on a thread of its own. Never raises."""
        uuid = getattr(user, 'uuid', None)
        if not uuid or uuid in self._neko_inflight:
            return

        def _work():
            from bot.services import client_mode, demo_tiers
            demo_tiers.mark_app_seen(self.db, user.chat_id, version)
            if mode is not None:
                client_mode.record(self.db, user.chat_id, mode)
            if demo_tiers.grant_app_allowance(self.db, self.config, self.xui, user.chat_id):
                logger.info(f'sub: {user.chat_id} got the NekoVPN demo allowance')

        async def _run():
            try:
                await asyncio.get_running_loop().run_in_executor(self._neko_pool, _work)
            except Exception as e:
                logger.warning(f'sub: NekoVPN app bookkeeping failed for {user.chat_id}: {e}')
            finally:
                self._neko_inflight.discard(uuid)

        try:
            task = asyncio.get_running_loop().create_task(_run())
        except Exception as e:
            logger.warning(f'sub: could not schedule NekoVPN app bookkeeping: {e}')
            return
        self._neko_inflight.add(uuid)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def handle_subscription(self, request: web.Request) -> web.Response:
        """Serve a sing-box JSON subscription for a single user.

        The path token is HMAC(subscription secret, user.uuid)
        (SubscriptionService.derive_token) — looking it up is
        a linear scan over users WHERE uuid IS NOT NULL. Cache later if
        request rate makes it visible in profiles; at our scale it's
        well under 50ms even with thousands of rows.

        The response includes ``subscription-userinfo`` per the V2Ray
        subscription convention so Hiddify can show quota/expiry in its
        profile panel. 404 with a generic body on miss — we don't tell
        the world which tokens exist.
        """
        token = request.match_info.get('token', '')
        user = await asyncio.to_thread(
            self.subscription.find_user_by_token, self.db, token,
        )
        if not user:
            return web.Response(status=404, text='Not found')
        # Inactive user → 410 so the client stops refreshing. Same as
        # /api/me handling: only demo / paid / support_topic see keys.
        if user.status not in ('demo', 'paid', 'support_topic'):
            return web.Response(status=410, text='Subscription inactive')

        fmt = (request.rel_url.query.get('format') or '').lower()
        # ``?format=clash-proxies`` is a proxy-provider refresh of the
        # FlClash profile (E5 mirrors, E20 emergency): up to every 10 min
        # per client, fetched DIRECT. Read-only: the request's network
        # still orders the servers, but the stored geo, sub_fetches (the
        # "/sub age" in failure reports means the PROFILE), the reserve
        # provisioning and the panel quota read stay with profile fetches.
        provider_fetch = fmt == 'clash-proxies'

        # ``?mode=abroad`` — the RU-zone profile (bot/services/ru_exit.py),
        # paid users only. Refused before anything below records the
        # request's network: 403 for anyone the rule leaves out, 404 while
        # the egress is not set up. A refresh that fails leaves FlClash the
        # profile it has; serving the home profile under this URL instead
        # would silently send everything through the VPN. A provider
        # refresh ignores the mode.
        ru_exit = None
        if not provider_fetch and (
            (request.rel_url.query.get('mode') or '').lower() == 'abroad'
        ):
            from bot.services.ru_exit import is_eligible, load_ru_exit
            if not is_eligible(user):
                return web.Response(status=403, text='RU-zone: paid subscription only')
            ru_exit = await asyncio.to_thread(load_ru_exit, self.db)
            if ru_exit is None:
                return web.Response(status=404, text='RU-zone is not available')

        # Geolocate the requesting client. Caddy reverse-proxies us, so
        # the real IP lives in X-Forwarded-For; fall back to peer addr.
        # Used both for the per-region cascade ordering and to update
        # user.last_country so subsequent /mykey (which has no HTTP
        # request) also benefits from the regional tuning.
        client_ip = (
            (request.headers.get('X-Forwarded-For', '') or '')
            .split(',')[0].strip()
            or (request.headers.get('X-Real-IP', '') or '').strip()
            or (request.remote or '')
        )
        # ...unless the address is ours: a refresh through the tunnel says
        # nothing about the user's network. No lookup then (the hy2 auth
        # guard, same reason), so nothing below writes a network — not
        # users.last_*, not a sub_fetches row (failure reports print its
        # max(ts) as the age of that network) — and the cascade falls back
        # to the user's stored one.
        own_address = self._is_own_address(client_ip)
        country = None
        asn = None
        city = region = None
        lat = lon = None
        try:
            from bot.services.geoip import (
                lookup as _geo, lookup_asn as _asn,
                lookup_city as _city,
            )
            if client_ip and not own_address:
                g = await asyncio.to_thread(_geo, client_ip)
                if g:
                    country = g[0]
                a = await asyncio.to_thread(_asn, client_ip)
                if a:
                    asn = a[0]
                c = await asyncio.to_thread(_city, client_ip)
                if c:
                    city, region, lat, lon = c
        except Exception:
            pass
        # A CDN edge is a hop, not the user's network: a fetch through the
        # mirror domain (SUB_MIRROR_URLS behind Cloudflare; the NekoVPN app
        # falls back to it when the main domain fails, AGENTS.md §39)
        # arrives from a Cloudflare address, and so does a WARP user. Same
        # as our own addresses: nothing is recorded, the stored network
        # orders the profile.
        if asn in CDN_HOP_ASNS:
            country = asn = city = region = None
            lat = lon = None
        # Best-effort write-through so /mykey resolves the same region
        # the next time the same user hits the cascade flow over TG DM.
        cur_country = user.last_country or ''
        cur_asn = user.last_asn or ''
        cur_city = user.last_city or ''
        if not provider_fetch and (
            (country and country != cur_country)
            or (asn and asn != cur_asn)
            or (city and city != cur_city)
        ):
            try:
                if country:
                    user.last_country = country
                if asn:
                    user.last_asn = asn
                if city:
                    user.last_city = city
                if lat is not None:
                    user.last_lat = lat
                if lon is not None:
                    user.last_lon = lon
                await asyncio.to_thread(self.db._users.save, user)
            except Exception as e:
                logger.warning(f"sub: last_geo save failed for {user.chat_id}: {e}")

        # Heartbeat row for the per-(country, ASN) heatmap AND the map.
        # Hy2 / Reality users show up in hy2_auth_log / dpi_metrics
        # respectively; sub-only users (CDN via urltest, no direct hit
        # on our infra) need this row or they're invisible.
        if (country or asn or city) and not provider_fetch:
            try:
                await asyncio.to_thread(
                    self._record_sub_fetch,
                    user.chat_id, country, asn, city, lat, lon,
                )
            except Exception as e:
                logger.warning(f"sub: fetch log insert failed: {e}")

        # Build the cascade exactly like /mykey does, tier-filtered
        # and — when we know it — ASN/country tuned. ASN wins; country
        # is the fallback.
        from bot.handlers.callbacks.user import MyKeyAnswerHandler
        from bot.services.fallback_node import FALLBACK_ALLOWED_STATUSES
        from bot.services.lockdown import is_lockdown_active
        # LOCKDOWN (IMPROVEMENT_PLAN B1/B5): read once per request and
        # handed to the sing-box builder for the DNS profile; the
        # cascade order below applies it on its own. Tolerant read —
        # a broken app_settings row must degrade to the normal
        # profile, never to a 500 on /sub.
        # ``?emergency=1`` (E19/E27 — the /sos links and the offline kit)
        # forces that same profile for this one response whatever the
        # mode says: ws-first order and DNS through the tunnel. Exactly
        # '1'; anything else, or no parameter, is the normal profile.
        # Not for ``clash-proxies``: a provider refresh is a bare server
        # list for the profile that holds it, never a profile of its own.
        emergency = not provider_fetch and (
            (request.rel_url.query.get('emergency') or '').strip() == '1'
        )
        lockdown = emergency or is_lockdown_active(self.db)
        cascade = MyKeyAnswerHandler.get_cascade_order(
            self.db, user=user, country=country, asn=asn,
            force_lockdown=emergency,
        )

        if provider_fetch:
            # ``channel=emergency`` marks the 10-min channel (E20); logged
            # only for now — the hook for a separate emergency server set.
            channel = re.sub(
                r'[^a-z0-9-]', '',
                (request.rel_url.query.get('channel') or '').lower(),
            )[:32]
            if channel:
                logger.info(f"sub: clash-proxies channel={channel} for {user.chat_id}")
            # ``only=<proto>`` — a per-protocol telemetry provider (E8,
            # ``p-<proto>``): that protocol's server alone, an empty list
            # for a name that is none of this user's. Absent = every
            # server, exactly as before.
            only = request.rel_url.query.get('only')
            if only is not None:
                only = str(only)[:32]
            return web.Response(
                text=self.subscription.build_clash_proxies(user, cascade, only=only),
                content_type='text/plain',
                # A cached server list would defeat the point of a channel
                # that exists to deliver server changes.
                headers={'cache-control': 'no-store'},
            )

        # Payers get the reserve fallback node appended by the builder
        # below (fallback_node.reserve_allowed), whatever the panel says.
        # Provision them there lazily (idempotent, cached) so the outbound
        # actually authenticates when they switch to it — in the
        # background: this response never waits for the reserve panel. A
        # lapsed payer (status paid, the date passed) and a demo user's
        # ticket get no reserve in the profile, and the same call takes
        # their client off its panel.
        if user.status in FALLBACK_ALLOWED_STATUSES:
            self._schedule_fallback_provisioning(user)

        # Fetched by our NekoVPN app: a demo key gets the app allowance
        # (demo_tiers). Profile fetches only, in the background as well.
        from bot.services.demo_tiers import neko_app_version
        neko_version = neko_app_version(request.headers.get('User-Agent'))
        if neko_version:
            self._schedule_neko_app(user, neko_version,
                                    mode=request.rel_url.query.get('neko_mode'))

        # Format selection: default is the sing-box config (Hiddify).
        # ``?format=xray`` gets the Xray-core JSON (imports into Happ as
        # ONE profile — the app passes it 1:1 to the core).
        # ``?format=links`` (or a Happ User-Agent) gets the v2ray-style
        # share-links list — the format that renders as separate servers
        # in Happ / v2rayNG / Streisand.
        # ``?format=clash`` gets the same profile in Clash/mihomo form for
        # FlClash — Clash clients apply its rules, Hiddify drops them.
        # (``?format=clash-proxies`` was answered above.)
        ua = (request.headers.get('User-Agent', '') or '').lower()
        # ``?mode=abroad`` — RU-zone profile (bot/services/ru_exit.py):
        # RU sites via entry's RU address, the rest direct; gated above.
        # ``&format=clash`` gives the same split as a Clash/mihomo profile
        # (FlClash) — Hiddify drops a profile's routing rules, Clash
        # clients always apply them.
        abroad_obj = abroad_clash = None
        if ru_exit is not None:
            if fmt == 'clash':
                abroad_clash = self.subscription.build_abroad_clash_config(
                    user, ru_exit,
                )
            else:
                abroad_obj = self.subscription.build_abroad_singbox_config(
                    user, ru_exit,
                )
            if abroad_obj is None and abroad_clash is None:
                # No address to give (no host, no entry address): still
                # never the home profile under this URL.
                return web.Response(status=503, text='RU-zone is not available')
        abroad = ru_exit is not None
        text_body = None

        def demoted_here(personal: bool = True) -> frozenset:
            # What is demoted for this user: DPIMonitor's and the
            # operator's demotions for this network, plus what the user's
            # own client stopped passing (IMPROVEMENT_PLAN F, C3). E3/C1:
            # Cascade/Auto (Clash) and auto (sing-box) leave it out, the
            # manual pick keeps it; both profiles move it to the end of the
            # calls group (A2). Tolerant reads — junk collapses to nothing.
            # Runs on a worker thread: two sqlite reads per fetch.
            from bot.services.personal_demotion import personal_dark
            network = frozenset(MyKeyAnswerHandler.get_auto_demotions(
                self.db, asn or getattr(user, 'last_asn', None),
            ))
            if not personal:
                return network
            return network | personal_dark(
                self.db, getattr(user, 'chat_id', None), cascade)

        if abroad_clash is not None:
            text_body = abroad_clash
        elif abroad_obj is not None:
            config_obj = abroad_obj
        elif fmt == 'clash':
            # xhr (E3) only for the NekoVPN app, whose mihomo is known to
            # speak XHTTP: an older FlClash core may refuse the whole
            # profile over a network type it does not know.
            from bot.services.demo_tiers import neko_app_version
            app_version = neko_app_version(request.headers.get('User-Agent', ''))
            clash_cascade = (cascade if app_version
                             else tuple(p for p in cascade if p != 'xhr'))
            server_first = self.subscription.server_first_for(app_version)
            exit_server = None
            if server_first:
                # §81: past entry, straight to a unit on exit, for the users
                # that unit carries. Two sqlite reads, on a worker thread.
                from bot.services import exit_direct
                exit_server = await asyncio.to_thread(
                    exit_direct.server_for, self.db, self.config, user)
            text_body = self.subscription.build_clash_config(
                user, clash_cascade, lockdown=lockdown,
                demoted=await asyncio.to_thread(demoted_here),
                big_check=self._big_check_for(user),
                # G4 (AGENTS.md §62): the server-first twins, only for an app
                # whose core drops the front's banner.
                server_first=server_first,
                exit_server=exit_server,
            )
        elif fmt == 'links' or (not fmt and 'happ' in ua):
            text_body = self.subscription.build_links(user, cascade)
        elif fmt == 'xray':
            config_obj = self.subscription.build_xray_config(user, cascade)
        else:
            # C2: Hiddify drops the profile's groups, so only the §hide§
            # marker keeps a server out of its balancer. There a demotion
            # hides the server, and the user's own telemetry came from
            # another device (Hiddify sends none): network demotions only.
            hiddify = 'hiddify' in ua
            config_obj = self.subscription.build_singbox_config(
                user, cascade, lockdown=lockdown,
                demoted=await asyncio.to_thread(demoted_here, not hiddify),
                hiddify=hiddify,
            )

        # Surface quota/expiry to Hiddify's profile panel via the
        # subscription-userinfo header. Bytes-per-GB matches the units
        # the bot logs internally so Hiddify shows the same numbers as
        # the dashboard.
        headers = {
            'profile-update-interval': '6',  # refresh every 6 hours
            # Separate titles keep the emergency / abroad profiles apart
            # from the main one in the client's list (abroad wins: it is
            # a different split, not a variant of the home profile).
            'profile-title': ('NekoVPN RU-zone' if abroad
                              else 'NekoVPN SOS' if emergency else 'NekoVPN'),
        }
        if abroad_clash is not None or fmt == 'clash':
            # Clash clients name the profile from the file name.
            name = ('NekoVPN-RU-zone' if abroad
                    else 'NekoVPN-SOS' if emergency else 'NekoVPN')
            headers['content-disposition'] = f"attachment; filename*=UTF-8''{name}.yaml"
            mirrors = self._profile_mirror_urls(request, token)
            if mirrors:
                headers['nekovpn-mirrors'] = ', '.join(mirrors)
            # The NekoVPN app's quota card: which plan these bytes are.
            from bot.services.demo_tiers import plan_header
            headers['nekovpn-plan'] = plan_header(user, self.config)
        try:
            quota_bytes = int((user.quota_gb or 0) * BYTES_PER_GB)
            traffic = await self.xui.get_client_traffic(user.email) or {}
            used = int(
                (traffic.get('upload', 0) or 0)
                + (traffic.get('download', 0) or 0)
            )
            parts = [f'upload=0', f'download={used}', f'total={quota_bytes}']
            if user.subscription_expiry:
                from datetime import datetime as _dt
                try:
                    exp = _dt.fromisoformat(user.subscription_expiry)
                    parts.append(f'expire={int(exp.timestamp())}')
                except Exception:
                    pass
            headers['subscription-userinfo'] = '; '.join(parts)
        except Exception as e:
            logger.warning(f"subscription: userinfo header skipped: {e}")

        if text_body is not None:
            return web.Response(
                text=text_body, content_type='text/plain', headers=headers,
            )
        return web.json_response(config_obj, headers=headers)

    def _profile_mirror_urls(self, request: web.Request, token: str) -> List[str]:
        """This very profile on each https /sub mirror (SUB_MIRROR_URLS,
        E5): same token, same query. The NekoVPN app fetches the profile
        from them when its own URL does not answer (client
        ``lib/neko/mirrors.dart``); other clients ignore the header. http
        mirrors are left out: the URL carries the token."""
        query = urlencode(list(request.rel_url.query.items()))
        path = f'/sub/{token}' + (f'?{query}' if query else '')
        return [base + path for base in self.subscription.mirror_bases()
                if base.lower().startswith('https://')]

    async def handle_neko_settings(self, request: web.Request) -> web.Response:
        """``GET /neko/settings`` — the NekoVPN app's remote settings, as
        signed OFFLINE by scripts/neko_settings.py (the key never reaches
        this server). Served byte for byte; the app checks the signature.
        Public like /sub, short cache: mirrors and CDN edges may hold it,
        and a signed copy is as good from them as from here."""
        try:
            body = await asyncio.to_thread(NEKO_SETTINGS_PATH.read_bytes)
        except OSError:
            return web.Response(status=404, text='Not found')
        return web.Response(
            body=body, content_type='application/json',
            headers={'Cache-Control': 'public, max-age=300'},
        )

    async def handle_neko_sos(self, request: web.Request) -> web.Response:
        """``POST /api/neko/sos/<token>`` — the NekoVPN app's SOS button.
        The /sub token authenticates (same 404 / 410); the JSON body is what
        the app measured, at most 16 KB. Reported like /sos
        (``SosService.handle_app_sos``); the answer is the status lines and
        the emergency profile the app shows."""
        token = request.match_info.get('token', '')
        user = await asyncio.to_thread(
            self.subscription.find_user_by_token, self.db, token,
        )
        if not user:
            return web.Response(status=404, text='Not found')
        if user.status not in ('demo', 'paid', 'support_topic'):
            return web.Response(status=410, text='Subscription inactive')
        # read to its end (bot/utils/request_body.py): one read() stopped
        # at the first piece of a body that came in pieces
        raw = await read_body(request, NEKO_SOS_MAX_BODY)
        if raw is None:                         # by its length or by what came
            return web.Response(status=413, text='Too large')
        try:
            report = json.loads(raw.decode('utf-8')) if raw else {}
        except (ValueError, UnicodeDecodeError):
            return web.Response(status=400, text='Bad report')
        from bot.services.sos import SosService
        sos = SosService(self.bot, self.db, self.config)
        answer = await asyncio.to_thread(sos.handle_app_sos, user, report)
        return web.json_response(answer, headers={'Cache-Control': 'no-store'})

    async def handle_neko_netstat(self, request: web.Request) -> web.Response:
        """``POST /api/neko/netstat`` — the NekoVPN app's network
        diagnostics (docs/NEKO6_PLAN.md D2, bot/services/netstat.py).

        ``Authorization: NekoToken <token>`` carries the /sub token
        (``netstat.token_of``): checked against the users table (an active
        key), then dropped. Neither it nor the caller's address is stored
        or logged: no row, no log line of this handler, no access-log line
        (``unlogged()``, before anything else), and the address and
        forwarding headers are never read. Answers: 204 stored, 400 a bad
        body (the text names the field), 401 no token or not an active
        one, 405 not a POST, 413 over 64 KB, 429 over 30 requests an hour
        for this token (with Retry-After)."""
        unlogged()
        token = ''
        try:
            if request.method != 'POST':
                return web.Response(status=405, text='Method not allowed',
                                    headers={'Allow': 'POST'})
            token = netstat.token_of(request.headers)
            user = None
            if token:
                user = await asyncio.to_thread(
                    self.subscription.find_user_by_token, self.db, token,
                )
            if user is None or (getattr(user, 'status', '') or '') not in netstat.ACTIVE_STATUSES:
                return web.Response(status=401, text='Unauthorized',
                                    headers={'WWW-Authenticate': 'NekoToken'})
            wait = self._netstat_limiter.check(netstat.key_of(token))
            user = None
            token = ''                   # checked; nothing below needs it
            if wait:
                return web.Response(status=429, text='Too many requests',
                                    headers={'Retry-After': str(max(1, math.ceil(wait)))})
            raw = await read_body(request, netstat.MAX_BODY)
            if raw is None:
                return web.Response(status=413, text='Too large')
            try:
                rows = netstat.validate(netstat.parse(raw), time.time())
            except netstat.BadBody as e:
                return web.Response(status=400, text=f'Bad body: {e}')
            await asyncio.to_thread(netstat.store, self.db, rows)
            return web.Response(status=204)
        except Exception as e:
            # aiohttp would log an escaping error with the caller's address
            detail = str(e).replace(token, '[token]') if token else str(e)
            logger.warning(f'netstat: request failed: {type(e).__name__}: {detail[:200]}')
            return web.Response(status=500, text='Error')

    async def handle_open(self, request: web.Request) -> web.Response:
        """``GET /open/<token>`` — adds the subscription to the NekoVPN app
        in one tap (bot/services/neko_client.py): a page whose button opens
        the app with the user's FlClash-format profile, by an Android
        intent or, on a computer, by ``nekovpn://``. The token, the 404
        and the 410 are /sub's. Never cached, no referrer (the download
        link must not carry the token away), not indexed; the CSP allows
        the page's one script by hash and nothing else."""
        from bot.services import neko_client
        token = request.match_info.get('token', '')
        user = await asyncio.to_thread(
            self.subscription.find_user_by_token, self.db, token,
        )
        if not user:
            return web.Response(status=404, text='Not found')
        if user.status not in neko_client.KEY_STATUSES:
            return web.Response(status=410, text='Subscription inactive')
        url = neko_client.profile_url(self.config, user)
        if not url:
            return web.Response(status=503, text='Not configured')
        script_hash = base64.b64encode(
            hashlib.sha256(neko_client.OPEN_PAGE_SCRIPT.encode()).digest(),
        ).decode()
        logger.info(f"open: NekoVPN import page for {user.chat_id}")
        return web.Response(
            text=neko_client.render_open_page(
                url, getattr(user, 'lang', None),
                download=neko_client.download_page_url(self.config, user),
                platform=neko_client.platform_of(request.headers.get('User-Agent')),
            ),
            content_type='text/html',
            headers={
                'Cache-Control': 'no-store',
                'Referrer-Policy': 'no-referrer',
                'X-Robots-Tag': 'noindex',
                'X-Frame-Options': 'DENY',
                'Content-Security-Policy': (
                    "default-src 'none'; style-src 'unsafe-inline'; "
                    f"script-src 'sha256-{script_hash}'; base-uri 'none'; "
                    "form-action 'none'; frame-ancestors 'none'"
                ),
            },
        )

    _PAGE_HEADERS = {
        'Cache-Control': 'no-store',
        'Referrer-Policy': 'no-referrer',
        'X-Robots-Tag': 'noindex',
        'X-Frame-Options': 'DENY',
        'Content-Security-Policy': (
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            "form-action 'none'; frame-ancestors 'none'"
        ),
    }

    async def handle_app(self, request: web.Request) -> web.Response:
        """``GET /app`` and ``GET /app/<token>`` — the app chooser
        (bot/services/neko_client.py): Android (NekoVPN, FlClash), iPhone
        (Clash Mi, §69) and computer (NekoVPN for Windows, §84, and
        FlClash), the visitor's own platform opened; Clash apps only
        (§72). With the /sub token every app also gets «Добавить
        подписку» in the form it reads (its 404 and 410 are /sub's).
        Never cached, no referrer, not indexed, no script."""
        from bot.services import neko_client
        from bot.services.demo_tiers import demo_traffic_gb
        token = request.match_info.get('token')
        user = None
        if token is not None:
            user = await asyncio.to_thread(
                self.subscription.find_user_by_token, self.db, token,
            )
            if not user:
                return web.Response(status=404, text='Not found')
            if user.status not in neko_client.KEY_STATUSES:
                return web.Response(status=410, text='Subscription inactive')
            lang = getattr(user, 'lang', None)
        else:
            accept = (request.headers.get('Accept-Language') or '').lower()
            lang = 'en' if accept and not accept.startswith('ru') else 'ru'
        release = await asyncio.to_thread(neko_client.ReleaseCache.get)
        from bot.utils.public_url import public_base_url
        base = public_base_url(self.config)
        demo_gb = (demo_traffic_gb(self.config, True), demo_traffic_gb(self.config, False))
        if user is not None and user.status != 'demo':
            demo_gb = None
        page = neko_client.render_download_page(
            platform=neko_client.platform_of(request.headers.get('User-Agent')),
            lang=lang,
            release=release,
            apk_url=f'{base}/apk',
            windows_url=f'{base}{neko_client.WINDOWS_PATH}',
            demo_gb=demo_gb,
            profile_url=neko_client.profile_url(self.config, user) if user else None,
            self_url=neko_client.download_page_url(self.config, user) if user else None,
        )
        return web.Response(text=page, content_type='text/html',
                            headers=self._PAGE_HEADERS)

    async def handle_apk(self, request: web.Request) -> web.Response:
        """``GET /apk[?abi=…]`` — a stable link to the newest NekoVPN APK
        (arm64-v8a unless asked otherwise); the release page while GitHub
        cannot be asked."""
        from bot.services import neko_client
        release = await asyncio.to_thread(neko_client.ReleaseCache.get)
        return self._download(
            neko_client.apk_redirect(release, request.rel_url.query.get('abi')))

    async def handle_windows(self, request: web.Request) -> web.Response:
        """``GET /neko/windows`` — a stable link to the newest NekoVPN
        installer for Windows (§84); the release page without one. Under
        /neko/, which entry's nginx passes to the bot (§60)."""
        from bot.services import neko_client
        release = await asyncio.to_thread(neko_client.ReleaseCache.get)
        return self._download(neko_client.windows_redirect(release))

    @staticmethod
    def _download(location: str) -> web.Response:
        return web.Response(status=302, headers={
            'Location': location, 'Cache-Control': 'no-store',
            'Referrer-Policy': 'no-referrer',
        })

    async def handle_rule_list(self, request: web.Request) -> web.Response:
        """One rule list as a mihomo rule-provider file (``format: yaml``).

        404 for an unknown name; 503 while the lists cannot be read — a
        failed fetch leaves the client its cached copy, an empty answer
        would drop it until the next interval. ``max-age=300`` keeps a
        burst of client refreshes off the database.
        """
        from bot.services import rule_lists
        name = request.match_info.get('name', '')
        status, body = await asyncio.to_thread(rule_lists.serve_provider, self.db, name)
        if status != 200:
            return web.Response(status=status, text=body)
        return web.Response(
            text=body, content_type='text/yaml',
            headers={'Cache-Control': f'max-age={rule_lists.PROVIDER_CACHE_MAX_AGE_S}'},
        )

    # ==================== Client probes (E4) ====================

    # At most one client_probe row per (chat_id, group) in this window.
    # A provider's health check hits its url once per proxy in the same
    # second — this collapses a round into one row per provider.
    PROBE_MIN_INTERVAL_S = 60
    # token -> chat_id map: full rebuild at least this often (drops tokens
    # of re-keyed users), and on a miss at most once per
    # PROBE_TOKEN_MISS_REBUILD_S (a user keyed a minute ago is found; a
    # flood of made-up tokens costs one users scan a minute, not one each).
    PROBE_TOKEN_REFRESH_S = 600
    PROBE_TOKEN_MISS_REBUILD_S = 60

    # E5: headers past the ~16 KB after which Russian networks freeze a
    # connection to foreign hosting / Cloudflare. mihomo's url-test sends
    # HEAD and reads only the headers, so only headers can show it.
    PROBE_BIG_HEADER_BYTES = 20 * 1024

    # E5 switch: '1' in app_settings gives the client testers (§37's list)
    # the /probe-big check address; anything else, nobody.
    PROBE_BIG_SETTING = 'probe_big_testers'

    def _big_check_for(self, user) -> bool:
        try:
            if (self.db.get_setting(self.PROBE_BIG_SETTING) or '').strip() != '1':
                return False
            from bot.services.neko_client import is_tester
            return is_tester(self.db, user)
        except Exception:
            return False

    async def handle_probe_big(self, request: web.Request) -> web.Response:
        """``/probe-big`` — 204 with ~20 KB of padding headers
        (IMPROVEMENT_PLAN F, E5, an experiment): as a Clash group's check
        address a frozen path fails the check and the client moves on,
        where gstatic's tiny answer passes. Answered before anything else,
        like /probe; nothing is recorded."""
        pad = 'x' * 1000
        headers = {f'X-Pad-{i:02d}': pad
                   for i in range(self.PROBE_BIG_HEADER_BYTES // 1000)}
        headers['Cache-Control'] = 'no-store'
        return web.Response(status=204, headers=headers)

    async def handle_probe(self, request: web.Request) -> web.Response:
        """``GET|HEAD /probe/<token>/<group>`` — the health-check url of
        the FlClash profile's proxy-providers (IMPROVEMENT_PLAN E4);
        ``group`` is the provider name (emergency, mirror-<n>, and the
        per-protocol telemetry providers p-<proto> of E8 — a p-<proto>
        row means the user's client got through <proto>).

        mihomo sends it THROUGH each proxy it tests, so the request
        arriving here is a heartbeat "this user's client is alive through
        a tunnel". Always 204 with no body, before any lookup: the answer
        must not depend on the token (an unknown one is not revealed as
        such) nor on the database — the client times this response, and
        a slow or failing write must not make a healthy tunnel look slow
        or dead. The row is written by a background task.
        """
        token = request.match_info.get('token', '') or ''
        group = request.match_info.get('group', '') or ''
        if (_PROBE_TOKEN_RE.fullmatch(token)
                and group in self.subscription.probe_groups()):
            src_ip = (
                (request.headers.get('X-Forwarded-For', '') or '')
                .split(',')[0].strip()
                or (request.headers.get('X-Real-IP', '') or '').strip()
                or (request.remote or '')
            )[:64]
            try:
                task = asyncio.get_running_loop().create_task(
                    self._record_probe(token, group, src_ip),
                )
            except Exception as e:
                logger.warning(f"probe: could not schedule the heartbeat: {e}")
            else:
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)
        return web.Response(status=204)

    async def _record_probe(self, token: str, group: str, src_ip: str) -> None:
        """Resolve the token and write one ``client_probe`` row, at most
        one per (chat_id, group) per PROBE_MIN_INTERVAL_S. Never raises."""
        try:
            chat_id = await self._probe_chat_id(token)
            if not chat_id:
                return
            key = (chat_id, group)
            now = time.monotonic()
            last = self._probe_last.get(key)
            if last is not None and now - last < self.PROBE_MIN_INTERVAL_S:
                return
            # Claimed before the write (no await in between): the burst
            # of one health-check round produces a single row.
            self._probe_last[key] = now
            await asyncio.to_thread(self._insert_client_probe, chat_id, group, src_ip)
        except Exception as e:
            logger.warning(f"probe: heartbeat not recorded: {e}")

    async def _probe_chat_id(self, token: str) -> Optional[str]:
        """chat_id for a /sub token from the cached map (see
        PROBE_TOKEN_REFRESH_S / PROBE_TOKEN_MISS_REBUILD_S); None when
        unknown. One rebuild at a time."""
        if self._probe_tokens_lock is None:
            self._probe_tokens_lock = asyncio.Lock()
        async with self._probe_tokens_lock:
            age = time.monotonic() - self._probe_tokens_at
            chat_id = (
                self._probe_tokens.get(token)
                if age < self.PROBE_TOKEN_REFRESH_S else None
            )
            if chat_id is None and age >= self.PROBE_TOKEN_MISS_REBUILD_S:
                try:
                    self._probe_tokens = await asyncio.to_thread(self._probe_token_map)
                finally:
                    # A failed rebuild waits like a successful one: a
                    # broken users table must not cost a scan per probe.
                    self._probe_tokens_at = time.monotonic()
                chat_id = self._probe_tokens.get(token)
            return chat_id

    def _probe_token_map(self) -> dict:
        """{derive_token(uuid): chat_id} over every user with a key."""
        out = {}
        for u in self.db._users.get_all():
            uuid = getattr(u, 'uuid', None)
            if uuid:
                out[self.subscription.derive_token(uuid)] = str(u.chat_id)
        return out

    def _insert_client_probe(self, chat_id: str, group: str, src_ip: str) -> None:
        conn = self.db._connect()
        try:
            conn.execute(
                "INSERT INTO client_probe (chat_id, grp, src_ip) VALUES (?, ?, ?)",
                (chat_id, group, src_ip or None),
            )
            conn.commit()
        finally:
            conn.close()

    # ==================== Admin — Read ====================

    async def handle_admin_users(self, request: web.Request) -> web.Response:
        """Fetch users for admin dashboard with optional filtering."""
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        
        # Parse filters
        status_filter = request.query.get('status', '')
        search_query = request.query.get('search', '')
        special_filter = request.query.get('filter', '')
        
        # Fetch users based on filters
        if special_filter == 'tickets':
            users = await asyncio.to_thread(
                self.db._users.get_with_open_tickets
            )
        elif search_query:
            users = await asyncio.to_thread(
                self.db._users.search, search_query
            )
        elif status_filter:
            users = await asyncio.to_thread(
                self.db.get_users_by_status, status_filter
            )
        else:
            users = await asyncio.to_thread(self.db.get_all_users)
        
        # Get traffic data
        try:
            all_traffic = await asyncio.to_thread(self.xui.get_all_traffic)
        except Exception:
            all_traffic = {}
        
        data = []
        for u in users:
            traffic = all_traffic.get(u.email, {}) if u.email else {}
            consumed = traffic.get('upload', 0) + traffic.get('download', 0)
            data.append({
                'chat_id': u.chat_id,
                'username': u.username,
                'status': u.status,
                'quota_gb': u.quota_gb,
                'consumed_gb': round(consumed / (1024**3), 2),
                'expiry': u.subscription_expiry,
                'platform': u.platform,
                'created_at': u.created_at,
                'reject_count': u.reject_count,
                'support_topic_id': u.support_topic_id,
                # email + limit_ip are required by the dashboard for
                # the per-row 🟢 online badge and 🔢 limit badge.
                # Without them the frontend has no way to look up by_email
                # or render the limit count.
                'email': u.email,
                'limit_ip': u.limit_ip,
                # For ext_* (email-only) users this is the only
                # human-recognizable name the dashboard can show.
                'contact_email': u.contact_email,
            })
            
        return web.json_response({'users': data})

    async def handle_admin_health(self, request: web.Request) -> web.Response:
        """Fetch server health status for admin dashboard."""
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        
        result = {
            'cluster': None,
            'system': {},
            'services': {},
            'nodes_overview': [],
        }
        
        # System stats (current node only)
        try:
            result['system'] = await asyncio.to_thread(
                SystemStatsService.get_stats
            )
        except Exception as e:
            logger.error(f"Failed to get system stats: {e}")
            result['system'] = {'error': str(e)}
        
        # Cluster status
        if self.cluster_manager:
            try:
                result['cluster'] = self.cluster_manager.get_cluster_status()
                
                # Build nodes overview from cluster peers
                cluster_info = result['cluster']
                nodes = []
                # Current node
                nodes.append({
                    'node_id': cluster_info.get('node_id', 'unknown'),
                    'role': 'exit',
                    'status': 'active',
                    'is_leader': cluster_info.get('is_leader', False),
                })
                # Remote peers
                for nid, info in cluster_info.get('peers', {}).items():
                    nodes.append({
                        'node_id': nid,
                        'role': 'exit' if 'exit' in nid else 'entry',
                        'status': info.get('status', 'unknown'),
                        'is_leader': (
                            cluster_info.get('leader_id') == nid
                        ),
                    })
                result['nodes_overview'] = nodes
            except Exception as e:
                logger.error(f"Failed to get cluster status: {e}")
        
        # Health checks
        if self.health_checker:
            try:
                checks = await self.health_checker.run_all_checks()
                result['services'] = checks
            except Exception as e:
                logger.error(f"Health checks failed: {e}")
                result['services'] = {'error': str(e)}
        
        return web.json_response(result)

    async def handle_admin_stats(self, request: web.Request) -> web.Response:
        """Fetch aggregated statistics for admin dashboard."""
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        
        # User stats (by_status, by_platform)
        user_stats = await asyncio.to_thread(self.db.get_stats)
        
        # Registration timeline
        reg_stats = await asyncio.to_thread(
            self.db._users.get_registration_stats
        )
        
        # Traffic summary
        traffic_summary = {'total_consumed_bytes': 0, 'users_above_90_percent': 0}
        try:
            all_traffic = await asyncio.to_thread(self.xui.get_all_traffic)
            all_users = await asyncio.to_thread(self.db.get_all_users)
            
            total_bytes = 0
            above_90 = 0
            active_count = 0
            
            for u in all_users:
                if u.email and u.status in ('demo', 'paid'):
                    t = all_traffic.get(u.email, {})
                    consumed = t.get('upload', 0) + t.get('download', 0)
                    total_bytes += consumed
                    active_count += 1
                    quota_bytes = (u.quota_gb or 5.0) * (1024**3)
                    if quota_bytes > 0 and consumed / quota_bytes > 0.9:
                        above_90 += 1
            
            traffic_summary = {
                'total_consumed_bytes': total_bytes,
                'avg_per_user_bytes': (
                    total_bytes // active_count if active_count else 0
                ),
                'users_above_90_percent': above_90,
            }
        except Exception as e:
            logger.error(f"Failed to compute traffic stats: {e}")
        
        return web.json_response({
            'users': user_stats,
            'traffic': traffic_summary,
            'registrations': reg_stats,
        })

    async def handle_admin_client_health(self, request: web.Request) -> web.Response:
        """``GET /api/admin/client_health?hours=1|6|24|168`` (default 24) —
        what works for the users of each operator, from their own clients
        (IMPROVEMENT_PLAN C2): the FlClash per-protocol health checks in
        ``client_probe`` (``grp = 'p-<proto>'``; channels never count as a
        protocol). Semantics live in ``bot/services/client_health.py``.

        Response::

            {"hours": 24, "since": "2026-10-09 12:00:00",
             "protocols": ["reality", "ws", ...],      # seen in the window
             "rows": [{"asn": "AS31133" | null, "country": "RU",
                       "clients": 7, "probed": 5, "last_ts": "...",
                       "protocols": {"ws": {"alive": 4, "dead": 1,
                                            "rate": 0.8, "last_ts": "..."},
                                     ...}}, ...],
             "rows_total": 12, "total": {...same, no asn / country...},
             "truncated": false}

        Any other ``hours`` is a 400 — the window is a scan, not a knob.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        from bot.services import client_health
        hours = client_health.parse_window(request.query.get('hours'))
        if hours is None:
            return web.json_response(
                {'error': 'hours must be one of '
                          + ', '.join(str(h) for h in client_health.WINDOWS_H)},
                status=400,
            )
        try:
            data = await asyncio.to_thread(client_health.collect, self.db, hours)
        except Exception as e:
            logger.exception("client_health: db read failed")
            return web.json_response({'error': str(e)}, status=500)
        return web.json_response(data)

    async def handle_admin_units(self, request: web.Request) -> web.Response:
        """``GET /api/admin/units`` — the units on the nodes
        (bot/services/units.py ``admin_summary``)::

            {"day": "2026-12-03",                      # today, UTC
             "units": [{"node", "unit", "kind", "state", "users", "mem_kb",
                        "updated_at", "public", "online_now",
                        "today": {"up", "down"}}, ...]}

        Counts and sums only: no uuid, label or address."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        from bot.services import units
        try:
            data = await asyncio.to_thread(units.admin_summary, self.db)
        except Exception as e:
            logger.exception("admin units: db read failed")
            return web.json_response({'error': str(e)}, status=500)
        return web.json_response(data)

    # ==================== Admin — Detail / Audit / System ====================

    async def handle_admin_user_detail(self, request: web.Request) -> web.Response:
        """Full detail card for a single user.

        Combines the User row, live traffic from x-ui, computed
        subscription status, and the last few admin actions involving
        this user — everything the dashboard needs to render the
        "detail modal" without making 4 separate requests.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        chat_id = request.match_info['chat_id']

        user = await asyncio.to_thread(self.db.get_user, chat_id)
        if not user:
            return web.json_response({'error': f'User {chat_id} not found'}, status=404)

        # Live traffic from x-ui, may be stale if the inbound was reloaded
        traffic_up = traffic_down = 0
        if user.email and self.xui:
            try:
                # API-aware — the old db-only guard silently skipped
                # this on the entry node (xui.db is None there).
                t = await self.xui.get_client_traffic(user.email)
                if t:
                    traffic_up = int(t.get('upload') or 0)
                    traffic_down = int(t.get('download') or 0)
            except Exception as e:
                logger.warning(f"user_detail: traffic fetch failed for {user.email}: {e}")

        # Last 20 admin actions where this user was the target
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT admin_id, action, details, created_at "
                    "FROM admin_actions WHERE target_id = ? "
                    "ORDER BY id DESC LIMIT 20",
                    (str(chat_id),),
                ).fetchall()
            history = [
                {
                    'admin_id': r[0],
                    'action': r[1],
                    'details': r[2],
                    'at': r[3],
                }
                for r in rows
            ]
        except Exception as e:
            logger.warning(f"user_detail: admin_actions fetch failed: {e}")
            history = []

        quota_bytes = (user.quota_gb or 0) * (1024 ** 3)
        used_bytes = traffic_up + traffic_down
        usage_ratio = (used_bytes / quota_bytes) if quota_bytes > 0 else 0.0

        return web.json_response({
            'chat_id': user.chat_id,
            'username': user.username,
            'contact_email': _contact_email(user),
            'status': user.status,
            'previous_state': getattr(user, 'previous_state', None),
            'lang': user.lang,
            'platform': user.platform,
            'uuid': user.uuid,
            'email': user.email,
            'limit_ip': user.limit_ip,
            'quota_gb': user.quota_gb,
            'reject_count': getattr(user, 'reject_count', 0) or 0,
            'created_at': user.created_at,
            'subscription_expiry': user.subscription_expiry,
            'last_traffic_update': getattr(user, 'last_traffic_update', None),
            'traffic': {
                'up': traffic_up,
                'down': traffic_down,
                'total': used_bytes,
                'quota_bytes': int(quota_bytes),
                'usage_ratio': round(usage_ratio, 4),
            },
            'recent_admin_actions': history,
            # §79: how the user's NekoVPN picks its server; None until the
            # app reports it (0.9.5-neko.2 and later)
            'client_mode': self._client_mode_of(chat_id),
        })

    def _client_mode_of(self, chat_id):
        from bot.services import client_mode
        try:
            return client_mode.of(self.db, chat_id)
        except Exception as e:
            logger.warning(f"user_detail: client mode read failed: {e}")
            return None

    async def handle_admin_audit(self, request: web.Request) -> web.Response:
        """Most-recent admin actions (any target). Used by the Audit section."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        try:
            limit = int(request.query.get('limit', '100'))
        except ValueError:
            limit = 100
        limit = max(1, min(limit, 500))

        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT id, admin_id, action, target_id, details, created_at "
                    "FROM admin_actions ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            entries = [
                {
                    'id': r[0],
                    'admin_id': r[1],
                    'action': r[2],
                    'target_id': r[3],
                    'details': r[4],
                    'at': r[5],
                }
                for r in rows
            ]
        except Exception as e:
            logger.exception(f"audit fetch failed: {e}")
            entries = []

        return web.json_response({'count': len(entries), 'entries': entries})

    async def handle_admin_system_info(self, request: web.Request) -> web.Response:
        """Operational summary: git sha, uptime, env (redacted), mode."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        import os
        import subprocess

        # Git sha — the bot's own /app is COPYed at image build, not a
        # working git tree; we therefore look for /opt/vpn-bot/.git via
        # a host-mounted path if available, otherwise return "n/a".
        git_sha = 'n/a'
        for git_dir in ('/app/.git', '/opt/vpn-bot/.git'):
            if os.path.isdir(git_dir):
                try:
                    git_sha = subprocess.check_output(
                        ['git', '--git-dir', git_dir, 'rev-parse', '--short', 'HEAD'],
                        text=True, timeout=3,
                    ).strip()
                    break
                except Exception:
                    pass

        # Process uptime
        try:
            with open('/proc/self/stat') as f:
                fields = f.read().split()
            starttime_jiffies = int(fields[21])
            with open('/proc/uptime') as f:
                host_up = float(f.read().split()[0])
            hz = os.sysconf('SC_CLK_TCK')
            uptime_sec = int(host_up - starttime_jiffies / hz)
        except Exception:
            uptime_sec = -1

        # Public config snapshot. Whitelist to avoid printing tokens.
        cfg = self.config
        public_keys = [
            'MODE', 'FORUM_ENABLED', 'FORUM_GROUP_ID',
            'ENTRY_NODE_IP', 'ENTRY_PUBLIC_HOST', 'HOP_TLS_IP', 'SNI_VALUE', 'SID_VALUE',
            'DEMO_TRAFFIC_GB', 'DEMO_OTHER_TRAFFIC_GB', 'DEMO_DAYS',
            'TOPIC_REQUESTS', 'TOPIC_USERS', 'TOPIC_DEMO',
            'TOPIC_REJECTED', 'TOPIC_STATS', 'TOPIC_PAYMENTS',
            'TOPIC_SUPPORT', 'TOPIC_SOLVED', 'TOPIC_AI',
            'WEBAPP_URL', 'SUB_PUBLIC_URL', 'XUI_API_URL', 'XUI_CONTAINER_NAME',
            'EXIT_TRANSITS',
            'OPENCODE_URL', 'AI_DEFAULT_MODE', 'OPENCODE_DEFAULT_MODEL',
        ]
        # SECURITY: never widen this list to BOT_TOKEN, XUI_PASSWORD,
        # REALITY_PUBLIC_KEY, or OPENCODE_SERVER_PASSWORD. The dashboard is
        # admin-only, but Mini Apps cache HTML in clients we don't control.
        settings_dict = {k: getattr(cfg, k, None) for k in public_keys}

        # Indicate (without exposing) whether secrets are set.
        secret_status = {
            'BOT_TOKEN': bool(getattr(cfg, 'BOT_TOKEN', '')),
            'XUI_PASSWORD_default_admin': getattr(cfg, 'XUI_PASSWORD', '') == 'admin',
            'REALITY_PUBLIC_KEY': bool(getattr(cfg, 'REALITY_PUBLIC_KEY', '')),
            'OPENCODE_SERVER_PASSWORD': bool(getattr(cfg, 'OPENCODE_SERVER_PASSWORD', '')),
        }

        return web.json_response({
            'git_sha': git_sha,
            'bot_uptime_sec': uptime_sec,
            'settings': settings_dict,
            'secret_status': secret_status,
        })

    async def handle_admin_logs(self, request: web.Request) -> web.Response:
        """Tail of the bot's log file with optional level filter.

        Query params:
          limit  — max number of lines (1–2000, default 200)
          level  — comma-separated levels to KEEP, e.g. "WARNING,ERROR"
                   (case-insensitive). Empty = all.

        Reads /var/log/vpn-bot/bot.log written by setup_logging() in
        main.py — the same docker volume the container has writable.
        Falls back to bot.log.1 (the rotated previous slice) if the
        current file has fewer lines than asked for.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        import os
        try:
            limit = int(request.query.get('limit', '200'))
        except ValueError:
            limit = 200
        limit = max(1, min(limit, 2000))

        level_filter = {
            x.strip().upper()
            for x in (request.query.get('level') or '').split(',')
            if x.strip()
        }

        log_dir = os.environ.get("VPN_BOT_LOG_DIR", "/var/log/vpn-bot")
        paths = [
            os.path.join(log_dir, 'bot.log.1'),  # older first
            os.path.join(log_dir, 'bot.log'),    # current, scanned last so newest stays
        ]

        def _read_tail() -> list[str]:
            lines: list[str] = []
            for p in paths:
                if not os.path.isfile(p):
                    continue
                try:
                    with open(p, 'r', encoding='utf-8', errors='replace') as f:
                        lines.extend(f.readlines())
                except Exception as e:
                    logger.warning(f"logs: failed to read {p}: {e}")
            if level_filter:
                lines = [
                    ln for ln in lines
                    if any(f' - {lvl} - ' in ln for lvl in level_filter)
                ]
            return lines[-limit:]

        try:
            tail = await asyncio.to_thread(_read_tail)
        except Exception as e:
            logger.exception("logs read failed")
            return web.json_response({'error': str(e)}, status=500)

        return web.json_response({
            'count': len(tail),
            'limit': limit,
            'level_filter': sorted(level_filter),
            'log_dir': log_dir,
            'lines': [ln.rstrip('\n') for ln in tail],
        })

    async def handle_admin_nodes(self, request: web.Request) -> web.Response:
        """Read nodes.json + TCP-reachability check per node + (best-effort)
        aggregate traffic from x-ui for exit nodes.

        nodes.json lives next to docker-compose.yml. Both entry and exit
        nodes are reported; reachability is a 2-second TCP connect to
        vpn_port (or 443) — quick failure mode if the entry's DNAT or
        the exit's Xray gets killed.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        import json
        import os
        import socket
        import time as time_mod

        nodes_path = os.environ.get(
            "NODES_FILE",
            "/opt/vpn-bot/nodes.json",  # host path mounted into the container
        )
        # Try a couple of likely paths because the container's filesystem
        # may have nodes.json at /app/nodes.json instead.
        candidates = [
            nodes_path,
            '/app/nodes.json',
            os.path.join(os.path.dirname(__file__), '..', '..', 'nodes.json'),
        ]
        nodes_raw = None
        for p in candidates:
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    nodes_raw = json.load(f)
                    break
            except FileNotFoundError:
                continue
            except Exception as e:
                logger.warning(f"nodes: failed to parse {p}: {e}")
                continue

        if nodes_raw is None:
            return web.json_response({'nodes': [], 'error': 'nodes.json not found'})

        nodes = nodes_raw.get('nodes', []) if isinstance(nodes_raw, dict) else nodes_raw

        # Best-effort: aggregate up+down across every x-ui client for
        # "exit" nodes. We only have the one default x-ui service, so
        # all exit nodes get the same total for now; once multi-node
        # ships (phases 2–5 of the failover plan) this becomes per-node.
        exit_total_bytes = 0
        try:
            if self.xui:
                all_traffic = await asyncio.to_thread(self.xui.get_all_traffic)
                for v in (all_traffic or {}).values():
                    if isinstance(v, dict):
                        exit_total_bytes += int(v.get('upload') or 0) + int(v.get('download') or 0)
        except Exception as e:
            logger.warning(f"nodes: traffic aggregate failed: {e}")

        def _probe(host: str, port: int) -> tuple[bool, int]:
            """Return (reachable, latency_ms)."""
            start = time_mod.time()
            try:
                with socket.create_connection((host, port), timeout=2.0):
                    return True, int((time_mod.time() - start) * 1000)
            except Exception:
                return False, -1

        out_nodes = []
        for n in nodes:
            host = n.get('public_ip') or n.get('host') or ''
            role = (n.get('role') or '').lower()
            port = int(n.get('vpn_port') or (443 if role == 'exit' else 22))
            reachable, latency = (False, -1)
            if host:
                reachable, latency = await asyncio.to_thread(_probe, host, port)
            out_nodes.append({
                'id': n.get('id'),
                'name': n.get('name'),
                'role': role,
                'host': host,
                'region': n.get('region'),
                'enabled': n.get('enabled', True),
                'is_primary': n.get('is_primary', False),
                'probe': {
                    'port': port,
                    'reachable': reachable,
                    'latency_ms': latency,
                },
                # Only exits get a (best-effort) total; entries route
                # through DNAT so their counter sits on iptables, not here.
                'traffic_total_bytes': exit_total_bytes if role == 'exit' else None,
            })

        return web.json_response({'nodes': out_nodes})

    async def handle_admin_xui_clients(self, request: web.Request) -> web.Response:
        """List clients straight from the x-ui inbound + cross-ref with bot DB.

        Returns three buckets so the dashboard can render mismatches:
          - synced:        client exists in both x-ui and bot.users
          - orphan_in_xui: x-ui has the client, bot.users doesn't recognise it
          - orphan_in_bot: bot.users has a uuid/email, x-ui inbound doesn't

        Each row gets x-ui-side flow/enable/limitIp/totalGB/expiryTime and
        live up+down traffic; orphan_in_bot rows obviously lack the x-ui
        side. This is the diagnostic page for "why isn't this user's key
        working" — if the same email shows up only on the bot side, the
        startup sync silently failed.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        # API-first: on entry there is no local x-ui.db, but the panel
        # API serves the same inbound settings — this page was dead
        # there behind a db-only gate.
        if not self.xui:
            return web.json_response({'error': 'x-ui not available'}, status=503)

        try:
            settings = await self.xui.get_inbound_settings()
        except Exception as e:
            logger.exception("xui_clients: get_inbound_settings failed")
            return web.json_response({'error': str(e)}, status=500)

        xui_clients_raw = []
        if isinstance(settings, dict):
            xui_clients_raw = settings.get('clients') or []

        try:
            all_traffic = await asyncio.to_thread(self.xui.get_all_traffic)
        except Exception as e:
            logger.warning(f"xui_clients: traffic fetch failed: {e}")
            all_traffic = {}

        # Pull bot.users in one shot — quick local table, no concern about
        # paging at our scale (~80 rows).
        try:
            bot_users = await asyncio.to_thread(self.db.get_all_users) or []
        except Exception as e:
            logger.exception("xui_clients: bot users fetch failed")
            return web.json_response({'error': str(e)}, status=500)
        bot_by_email = {u.email: u for u in bot_users if getattr(u, 'email', None)}

        def _traffic_for(email: str) -> dict:
            t = (all_traffic or {}).get(email) or {}
            up = int(t.get('upload') or t.get('up') or 0)
            down = int(t.get('download') or t.get('down') or 0)
            return {'up': up, 'down': down, 'total': up + down}

        synced = []
        orphan_in_xui = []
        seen_emails: set = set()

        for c in xui_clients_raw:
            if not isinstance(c, dict):
                continue
            email = c.get('email') or ''
            seen_emails.add(email)
            entry = {
                'uuid': c.get('id'),
                'email': email,
                'flow': c.get('flow'),
                'enable': bool(c.get('enable', True)),
                'limit_ip': c.get('limitIp'),
                'total_gb_bytes': int(c.get('totalGB') or 0),
                'expiry_time_ms': int(c.get('expiryTime') or 0),
                'traffic': _traffic_for(email),
            }
            bu = bot_by_email.get(email)
            if bu:
                entry['bot_user'] = {
                    'chat_id': bu.chat_id,
                    'username': bu.username,
                    'contact_email': _contact_email(bu),
                    'status': bu.status,
                    'uuid_match': (bu.uuid == c.get('id')),
                }
                synced.append(entry)
            else:
                orphan_in_xui.append(entry)

        orphan_in_bot = [
            {
                'chat_id': u.chat_id,
                'username': u.username,
                'contact_email': _contact_email(u),
                'status': u.status,
                'uuid': u.uuid,
                'email': u.email,
            }
            for u in bot_users
            if getattr(u, 'email', None) and u.email not in seen_emails
        ]

        return web.json_response({
            'inbound_total': len(xui_clients_raw),
            'synced_count': len(synced),
            'orphan_in_xui_count': len(orphan_in_xui),
            'orphan_in_bot_count': len(orphan_in_bot),
            'synced': synced,
            'orphan_in_xui': orphan_in_xui,
            'orphan_in_bot': orphan_in_bot,
        })

    async def handle_admin_ws(self, request: web.Request) -> web.WebSocketResponse:
        """Live push channel for the dashboard.

        Wire format (server → client):
          {"type": "online", "data": <same shape as /online_clients>}
          {"type": "stats",  "data": <same shape as /stats>}
          {"type": "user_update", "data": {chat_id, status, …}}
          {"type": "alert", "data": {title, severity, …}}

        The server pushes ``online`` and ``stats`` every 5s and also
        synchronously after every successful POST through
        /api/admin/users/{id}/action or /broadcast, so the dashboard
        sees changes within ~one render frame.

        Auth: same admin_token / initData as the REST endpoints, but in
        the URL: a browser gives a WebSocket no headers. The access log
        redacts them (bot/utils/access_log.py). We validate before
        performing the WS upgrade so an unauth'd client never gets a
        socket.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self._ws_clients.add(ws)
        logger.info(f"WS: client connected, total={len(self._ws_clients)}")

        async def _push_periodic():
            """Background task per connection: every 5s push a fresh
            online + stats snapshot. Stops on ws close."""
            while not ws.closed:
                try:
                    await asyncio.sleep(5)
                    if ws.closed:
                        break
                    payload = await self._build_periodic_push()
                    for ev_type, ev_data in payload.items():
                        try:
                            await ws.send_json({'type': ev_type, 'data': ev_data})
                        except Exception:
                            return
                except asyncio.CancelledError:
                    return
                except Exception as e:
                    logger.debug(f"WS periodic push: {e}")

        push_task = asyncio.create_task(_push_periodic())
        try:
            async for msg in ws:
                if msg.type == web.WSMsgType.TEXT:
                    # Clients can ping or request a specific refresh;
                    # we just echo for now so the connection stays
                    # active when the client wants to test.
                    if msg.data == 'ping':
                        await ws.send_str('pong')
                elif msg.type == web.WSMsgType.ERROR:
                    logger.debug(f"WS error: {ws.exception()}")
                    break
        finally:
            push_task.cancel()
            self._ws_clients.discard(ws)
            logger.info(f"WS: client disconnected, total={len(self._ws_clients)}")
        return ws

    async def _build_periodic_push(self) -> dict:
        """Compose the data blocks pushed every 5s. Mirrors the GET
        endpoints so the client renders identically.
        """
        # online_clients block (cheap: log parse + cached tcp-stats)
        from bot.services.xray_log import summarize_activity
        from bot.services.xui_reload import get_tcp_stats
        try:
            geo_lookup = (await asyncio.to_thread(
                lambda: __import__('bot.services.geoip', fromlist=['lookup']).lookup
            ))
        except Exception:
            geo_lookup = None
        try:
            activity = await asyncio.to_thread(summarize_activity)
        except Exception:
            activity = {}
        try:
            panel_emails = set(await self.xui.get_online_clients()) if self.xui else set()
        except Exception:
            panel_emails = set()
        try:
            rtt_by_ip = await asyncio.to_thread(get_tcp_stats)
        except Exception:
            rtt_by_ip = {}
        log_emails = set(activity.keys())
        online_emails = sorted(log_emails | panel_emails)
        by_email = {}
        for email in online_emails:
            act = activity.get(email, {})
            ips = act.get('ips') or []
            rtts = [rtt_by_ip[ip] for ip in ips if ip in rtt_by_ip]
            avg_rtt = round(sum(rtts) / len(rtts), 1) if rtts else None
            ip_geo = {}
            countries = set()
            if geo_lookup:
                for ip in ips:
                    g = geo_lookup(ip)
                    if g:
                        cc, flag = g
                        ip_geo[ip] = {'cc': cc, 'flag': flag}
                        countries.add(cc)
            by_email[email] = {
                'online': True,
                'distinct_ips': act.get('distinct_ips', 0),
                'ips': ips,
                'ip_geo': ip_geo,
                'countries': sorted(countries),
                'sharing_flag': len(countries) > 1,
                'active_connections': act.get('active_connections', 0),
                'distinct_destinations': act.get('distinct_destinations', 0),
                'last_seen': act.get('last_seen'),
                'avg_rtt_ms': avg_rtt,
            }
        online_block = {
            'count': len(online_emails),
            'emails': online_emails,
            'by_email': by_email,
        }
        return {'online': online_block}

    async def _broadcast_ws(self, event_type: str, data: dict) -> None:
        """Push an event to every connected admin WS client.

        Drops a slow / dead client silently — the per-connection loop
        in handle_admin_ws will clean it up via the same
        finally-block path when the next periodic push fails.
        """
        if not self._ws_clients:
            return
        msg = {'type': event_type, 'data': data}
        for ws in list(self._ws_clients):
            try:
                await ws.send_json(msg)
            except Exception:
                pass

    async def handle_admin_traffic_history(self, request: web.Request) -> web.Response:
        """Per-client traffic history series for the dashboard sparkline.

        Query params:
          email       — required, the x-ui client email
          days        — optional (default 14), how far back to fetch
          chat_id     — alternative to email; resolve email from bot.users

        Returns:
          {
            email, days, points: [{ts, total_bytes, delta_bytes}],
            total_window_bytes, total_window_gb
          }

        ``delta_bytes`` is the per-period consumption derived on read
        from the absolute counters. If the counter goes backwards
        (client traffic reset) we report delta=0 for that step instead
        of going negative.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        email = request.query.get('email') or ''
        try:
            days = int(request.query.get('days') or '14')
        except ValueError:
            days = 14
        days = max(1, min(days, 90))

        # Allow lookup by chat_id as a convenience for the dashboard
        # detail modal — it has the user object handy, not the email.
        if not email:
            chat_id = request.query.get('chat_id')
            if chat_id:
                user = await asyncio.to_thread(self.db.get_user, chat_id)
                if user and user.email:
                    email = user.email
        if not email:
            return web.json_response(
                {'error': 'email or chat_id required'}, status=400
            )

        from datetime import datetime, timedelta
        cutoff = (datetime.utcnow() - timedelta(days=days)).isoformat()

        def _fetch():
            with self.db._connect() as conn:
                return conn.execute(
                    'SELECT recorded_at, upload_bytes, download_bytes '
                    'FROM traffic_history '
                    'WHERE email = ? AND recorded_at >= ? '
                    'ORDER BY recorded_at ASC',
                    (email, cutoff),
                ).fetchall()
        try:
            rows = await asyncio.to_thread(_fetch)
        except Exception as e:
            logger.exception(f"traffic_history fetch failed: {e}")
            return web.json_response({'error': str(e)}, status=500)

        points = []
        prev = None
        window_delta = 0
        for ts, up, down in rows:
            total = int(up or 0) + int(down or 0)
            if prev is None:
                delta = 0
            else:
                delta = total - prev
                if delta < 0:
                    delta = 0  # counter reset
            window_delta += delta
            points.append({
                'ts': ts,
                'total_bytes': total,
                'delta_bytes': delta,
            })
            prev = total

        return web.json_response({
            'email': email,
            'days': days,
            'points': points,
            'total_window_bytes': window_delta,
            'total_window_gb': round(window_delta / (1024 ** 3), 3),
        })

    async def handle_admin_online_clients(self, request: web.Request) -> web.Response:
        """Live activity per client — online status + recent-traffic counts.

        Combines 3x-ui's ``/onlines`` (binary: who's sending traffic
        right now) with a parse of Xray's access.log over the last
        minute. The log gives ``active_connections`` (distinct
        src_ip:src_port pairs) and ``distinct_destinations``, which on
        our entry→exit DNAT topology are the best proxy for a
        "how many sessions" metric — the literal source-IP count is
        always 1 because all traffic comes from the entry node.

        Returns ``{count, emails, by_email: {email: {online, active_connections,
        distinct_destinations, last_seen}}}`` so the dashboard can render
        every row in O(1).
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        if not self.xui:
            return web.json_response(
                {'count': 0, 'emails': [], 'by_email': {},
                 'error': 'xui not configured'},
            )
        # Best-effort log-side activity (primary), /onlines secondary,
        # and per-IP RTT from the sidecar's /tcp-stats (live `ss -tin`
        # on the entry node).
        from bot.services.xray_log import summarize_activity
        from bot.services.xui_reload import get_tcp_stats
        try:
            activity = await asyncio.to_thread(summarize_activity)
        except Exception as e:
            logger.warning(f"online_clients endpoint: log parse error {e}")
            activity = {}

        try:
            panel_emails = set(await self.xui.get_online_clients())
        except Exception as e:
            logger.warning(f"online_clients endpoint: api error {e}")
            panel_emails = set()

        try:
            rtt_by_ip = await asyncio.to_thread(get_tcp_stats)
        except Exception as e:
            logger.warning(f"online_clients endpoint: tcp_stats error {e}")
            rtt_by_ip = {}

        # Optional GeoIP — soft import so the endpoint still works
        # if maxminddb isn't installed yet (e.g. during the first
        # rebuild after pulling).
        try:
            from bot.services.geoip import lookup as geo_lookup
        except Exception:
            geo_lookup = None

        log_emails = set(activity.keys())
        online_emails = sorted(log_emails | panel_emails)
        by_email = {}
        for email in online_emails:
            act = activity.get(email, {})
            ips = act.get('ips') or []
            rtts = [rtt_by_ip[ip] for ip in ips if ip in rtt_by_ip]
            avg_rtt = round(sum(rtts) / len(rtts), 1) if rtts else None

            # geo: per-IP and aggregate. We surface both so the
            # dashboard can choose: per-row flag = first IP's flag,
            # detail modal = full per-IP geo with sharing detection.
            ip_geo = {}
            countries = set()
            if geo_lookup:
                for ip in ips:
                    g = geo_lookup(ip)
                    if g:
                        cc, flag = g
                        ip_geo[ip] = {'cc': cc, 'flag': flag}
                        countries.add(cc)
            shared = len(countries) > 1  # multi-country = likely shared key

            by_email[email] = {
                'online': True,
                'distinct_ips': act.get('distinct_ips', 0),
                'ips': ips,
                'ip_geo': ip_geo,
                'countries': sorted(countries),
                'sharing_flag': shared,
                'active_connections': act.get('active_connections', 0),
                'distinct_destinations': act.get('distinct_destinations', 0),
                'last_seen': act.get('last_seen'),
                'avg_rtt_ms': avg_rtt,
            }
        return web.json_response({
            'count': len(online_emails),
            'emails': online_emails,
            'by_email': by_email,
        })

    async def handle_admin_subscriptions(self, request: web.Request) -> web.Response:
        """Subscriptions / payments summary.

        Buckets:
          active            — is_active=1, end_date in the future
          expiring_in_7d    — same, end_date within next 7 days
          expired           — is_active=0 OR end_date in the past
          no_subscription   — users with an active key but no subscription row

        Each bucket is a small list of dicts so the dashboard can show
        a card-per-user view without a follow-up fetch. Total counts come
        first for an aggregate row.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)

        from datetime import datetime, timedelta

        def _parse_dt(s):
            if not s:
                return None
            for fmt in (
                '%Y-%m-%d %H:%M:%S',
                '%Y-%m-%dT%H:%M:%S',
                '%Y-%m-%d',
            ):
                try:
                    return datetime.strptime(s, fmt)
                except (ValueError, TypeError):
                    continue
            return None

        now = datetime.utcnow()
        soon = now + timedelta(days=7)

        try:
            with self.db._connect() as conn:
                # Prod schema: started_at / expires_at (not start_date / end_date).
                # The 2nd started_at fills the `created_at` slot used downstream;
                # subscriptions has no real created_at column on prod.
                rows = conn.execute(
                    "SELECT s.id, s.chat_id, s.plan_type, s.started_at, s.expires_at, "
                    "s.is_active, s.started_at, u.username, u.status, "
                    "u.contact_email "
                    "FROM subscriptions s LEFT JOIN users u ON u.chat_id = s.chat_id "
                    "ORDER BY s.id DESC LIMIT 1000"
                ).fetchall()
        except Exception as e:
            logger.exception("subscriptions: db read failed")
            return web.json_response({'error': str(e)}, status=500)

        active = []
        expiring_in_7d = []
        expired = []
        seen_chat_ids: set = set()

        for r in rows:
            (sid, chat_id, plan, start, end, is_active, created_at, uname,
             ustatus, contact) = r
            seen_chat_ids.add(str(chat_id))
            end_dt = _parse_dt(end)
            entry = {
                'sub_id': sid,
                'chat_id': chat_id,
                'username': uname,
                'contact_email': contact,
                'user_status': ustatus,
                'plan': plan or 'demo',
                'start': start,
                'end': end,
                'is_active': bool(is_active),
                'created_at': created_at,
            }
            if not is_active or (end_dt and end_dt <= now):
                expired.append(entry)
            elif end_dt and end_dt <= soon:
                expiring_in_7d.append(entry)
            else:
                active.append(entry)

        # Users with an active key but no row in subscriptions yet
        # (e.g. demo handed out before the subscriptions table got
        # populated, or a migration left someone behind).
        try:
            users = await asyncio.to_thread(self.db.get_all_users) or []
        except Exception:
            users = []
        no_subscription = [
            {
                'chat_id': u.chat_id,
                'username': u.username,
                'contact_email': _contact_email(u),
                'status': u.status,
                'subscription_expiry': getattr(u, 'subscription_expiry', None),
            }
            for u in users
            if getattr(u, 'uuid', None)
            and u.status in ('demo', 'paid', 'support_topic')
            and str(u.chat_id) not in seen_chat_ids
        ]

        return web.json_response({
            'totals': {
                'active': len(active),
                'expiring_in_7d': len(expiring_in_7d),
                'expired': len(expired),
                'no_subscription': len(no_subscription),
            },
            'active': active[:200],
            'expiring_in_7d': expiring_in_7d[:200],
            'expired': expired[:200],
            'no_subscription': no_subscription[:200],
        })

    async def handle_admin_cascade_order_get(self, request: web.Request) -> web.Response:
        """Return the cascade as a list of {name, enabled} pairs plus
        the catalog of known protocols so the dashboard can render
        labels and checkboxes without hard-coding them. ``order`` is
        the operator's persisted view (kept for backward compat as a
        bare list of enabled names); ``config`` is the new
        per-protocol on/off list the editor talks to; ``auto`` is
        DPIMonitor's read-only overlay (what it sank to the tail and
        why) — undo lives in the bot (/cascade reset), not here;
        ``lockdown`` is the whitelist-mode switch (IMPROVEMENT_PLAN B1,
        bot/services/lockdown.py) — mode/active/since/by/reason plus
        the order users get while it is active; flipped in the bot
        (/lockdown on|off|auto), not here."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        from bot.handlers.callbacks.user import MyKeyAnswerHandler
        from bot.services.notifications import NotificationService
        from bot.handlers.admin.ops import (
            load_cascade_auto, load_dpi_monitor_state, dpi_monitor_enabled)
        from bot.services.lockdown import load_lockdown, load_lockdown_order
        cfg = MyKeyAnswerHandler.get_cascade_config(self.db)
        order = [c['name'] for c in cfg if c.get('enabled')]
        labels = NotificationService.PROTOCOL_LABELS_RU
        catalog = []
        for name in MyKeyAnswerHandler.PROTOCOL_METHOD_MAP:
            title, desc = labels.get(name, (name, ''))
            catalog.append({
                'name': name,
                'title': title,
                'desc': desc,
                'tier': MyKeyAnswerHandler.PROTOCOL_TIER.get(name, 'paid'),
            })
        # ``config``/``order`` stay the RAW operator order — that is
        # what the editor edits and saves back. The monitor's demotions
        # are reported separately so the editor can show "users get ws
        # last right now" without the operator's saved order drifting.
        # Same tolerant readers as /cascade: bad JSON → empty, never 500.
        auto = load_cascade_auto(self.db)
        last_run = load_dpi_monitor_state(self.db).get('last_run')
        # Same tolerance for the lockdown key: missing / bad JSON →
        # "auto, not active", the endpoint never 500s over it.
        ld = load_lockdown(self.db)
        return web.json_response({
            'config': cfg,
            'order': order,
            'catalog': catalog,
            'default': list(MyKeyAnswerHandler.DEFAULT_CASCADE_ORDER),
            'auto': {
                'enabled': dpi_monitor_enabled(self.db, self.config),
                'global': auto['global'],
                'asn': auto['asn'],
                'last_run': last_run if isinstance(last_run, str) else None,
            },
            'lockdown': {
                'mode': ld['mode'],
                'active': bool(ld['active']),
                'since': ld['since'],
                'by': ld['by'],
                'reason': ld['reason'],
                # The order users receive while active (operator's
                # cascade_lockdown or the built-in default) — for the
                # editor's banner text.
                'order': list(load_lockdown_order(self.db)),
            },
        })

    async def handle_admin_cascade_order_set(self, request: web.Request) -> web.Response:
        """Save a new cascade. Accepts either:

        * legacy bare-string list: ``{"order": ["stls", "ws", ...]}``
          → every entry stored as enabled
        * config form: ``{"config": [{"name": "stls", "enabled": true},
          ...]}`` → each protocol's on/off persisted

        Unknown protocols are silently dropped (defense against stale
        UI state after a code update); duplicates are deduplicated;
        empty payload resets to default. Existing users' rotation
        pointers are NOT renumbered — when a protocol is disabled they
        just skip past it on the next /mykey tap.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'error': 'invalid json'}, status=400)
        from bot.handlers.callbacks.user import MyKeyAnswerHandler
        import json as _json
        known = set(MyKeyAnswerHandler.PROTOCOL_METHOD_MAP)
        seen = set()
        cleaned = []
        # New shape first; legacy ``order`` is a degenerate case of
        # config where every entry is enabled.
        cfg_in = (payload or {}).get('config')
        if cfg_in is None:
            order_in = (payload or {}).get('order')
            if isinstance(order_in, list):
                cfg_in = [{'name': n, 'enabled': True} for n in order_in if isinstance(n, str)]
        if not isinstance(cfg_in, list):
            return web.json_response({'error': 'expected config or order list'}, status=400)
        for item in cfg_in:
            if isinstance(item, str):
                name, enabled = item, True
            elif isinstance(item, dict) and isinstance(item.get('name'), str):
                name = item['name']
                enabled = bool(item.get('enabled', True))
            else:
                continue
            if name not in known or name in seen:
                continue
            seen.add(name)
            cleaned.append({'name': name, 'enabled': enabled})
        if not cleaned:
            self.db.set_setting(MyKeyAnswerHandler.SETTING_KEY, '')
            saved_cfg = [{'name': n, 'enabled': True}
                         for n in MyKeyAnswerHandler.DEFAULT_CASCADE_ORDER]
        else:
            self.db.set_setting(
                MyKeyAnswerHandler.SETTING_KEY,
                _json.dumps(cleaned, ensure_ascii=False),
            )
            saved_cfg = cleaned
        saved_order = [c['name'] for c in saved_cfg if c.get('enabled')]
        return web.json_response({
            'ok': True,
            'config': saved_cfg,
            'order': saved_order,
        })

    async def handle_admin_key_texts_get(self, request: web.Request) -> web.Response:
        """Return the operator overrides for key-message text fields,
        plus the hard-coded defaults so the dashboard can render
        placeholders showing what the user would see if a field is
        left blank."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        from bot.services.notifications import NotificationService
        from bot.handlers.callbacks.user import MyKeyAnswerHandler
        import json as _json
        raw = self.db.get_setting(NotificationService.TEXT_OVERRIDES_KEY)
        overrides = {}
        if raw:
            try:
                parsed = _json.loads(raw)
                if isinstance(parsed, dict):
                    overrides = parsed
            except (ValueError, TypeError):
                pass
        # Hard-coded defaults that the bot will fall back to.
        def _defaults(lang_dict, button, footer):
            return {
                'button': button,
                'footer': footer,
                'protocols': {
                    name: {'title': title, 'desc': desc}
                    for name, (title, desc) in lang_dict.items()
                },
            }
        defaults = {
            'ru': _defaults(
                NotificationService.PROTOCOL_LABELS_RU,
                '🚨 НЕ РАБОТАЕТ? Запросить другой ключ 🚨',
                '👆 Если этот ключ не работает — жми кнопку ВЫШЕ.',
            ),
            'en': _defaults(
                NotificationService.PROTOCOL_LABELS_EN,
                '🚨 NOT WORKING? Tap to get another key 🚨',
                '👆 Tap the button ABOVE if this one doesn\'t work.',
            ),
        }
        return web.json_response({
            'overrides': overrides,
            'defaults': defaults,
            'protocols': list(MyKeyAnswerHandler.PROTOCOL_METHOD_MAP),
        })

    async def handle_admin_key_texts_set(self, request: web.Request) -> web.Response:
        """Save key-message text overrides. Body shape mirrors what
        GET returns under ``overrides``. Empty values are dropped so
        the bot falls back to defaults — that's how the operator
        resets a single field without clearing the whole blob."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'error': 'invalid json'}, status=400)
        from bot.services.notifications import NotificationService
        from bot.handlers.callbacks.user import MyKeyAnswerHandler
        import json as _json
        incoming = (payload or {}).get('overrides') or {}
        if not isinstance(incoming, dict):
            return web.json_response({'error': 'overrides must be object'}, status=400)
        known_protos = set(MyKeyAnswerHandler.PROTOCOL_METHOD_MAP)
        cleaned = {}
        for lang in ('ru', 'en'):
            lang_block = incoming.get(lang)
            if not isinstance(lang_block, dict):
                continue
            out_lang = {}
            for key in ('button', 'footer'):
                val = lang_block.get(key)
                if isinstance(val, str) and val.strip():
                    out_lang[key] = val.strip()
            protos_in = lang_block.get('protocols') or {}
            if isinstance(protos_in, dict):
                out_protos = {}
                for proto_name, fields in protos_in.items():
                    if proto_name not in known_protos or not isinstance(fields, dict):
                        continue
                    out_proto = {}
                    for key in ('title', 'desc'):
                        val = fields.get(key)
                        if isinstance(val, str) and val.strip():
                            out_proto[key] = val.strip()
                    if out_proto:
                        out_protos[proto_name] = out_proto
                if out_protos:
                    out_lang['protocols'] = out_protos
            if out_lang:
                cleaned[lang] = out_lang
        if cleaned:
            self.db.set_setting(
                NotificationService.TEXT_OVERRIDES_KEY,
                _json.dumps(cleaned, ensure_ascii=False),
            )
        else:
            # Empty overrides — clear the setting entirely so defaults
            # kick in cleanly.
            self.db.set_setting(NotificationService.TEXT_OVERRIDES_KEY, '')
        return web.json_response({'ok': True, 'overrides': cleaned})

    # ---- Settings → «Токен бота» (bot/services/bot_token.py) ----

    BOT_TOKEN_MAX_BODY = 4096
    _NO_STORE = {'Cache-Control': 'no-store'}

    @staticmethod
    def _plain_hop(request: web.Request) -> bool:
        """The request reached the bot over plain HTTP from another host.
        On entry that is exit's Caddy, over the public internet."""
        if request.secure:
            return False
        try:
            return not ipaddress.ip_address(request.remote or '').is_loopback
        except ValueError:
            return True

    async def handle_admin_bot_token_get(self, request: web.Request) -> web.Response:
        """GET /api/admin/bot_token — which bot, where its token came from,
        whether Telegram takes it. Never the token. ``?link=1`` adds an
        admin link that keeps working after the revoke."""
        tg_user = self._validate_admin(request)
        if not tg_user:
            return web.json_response({'error': 'Unauthorized'}, status=401)
        data = await asyncio.to_thread(
            self.bot_token.status, admin_id=str(tg_user.get('id')),
            plain_hop=self._plain_hop(request),
            link=request.query.get('link') == '1',
        )
        return web.json_response(data, headers=self._NO_STORE)

    async def handle_admin_bot_token_challenge(self, request: web.Request) -> web.Response:
        """POST /api/admin/bot_token/challenge — a one-time share to seal
        the new token against (bot/utils/token_envelope.py)."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        return web.json_response(self.bot_token.challenge(), headers=self._NO_STORE)

    async def handle_admin_bot_token_apply(self, request: web.Request) -> web.Response:
        """POST /api/admin/bot_token/apply ``{id, A, ct, tag}`` — the sealed
        new token. Checks it, saves it and restarts the bot in place."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        if (request.content_length or 0) > self.BOT_TOKEN_MAX_BODY:
            return web.json_response({'ok': False, 'error': 'too_large'}, status=413)
        raw = await request.read()
        if len(raw) > self.BOT_TOKEN_MAX_BODY:
            return web.json_response({'ok': False, 'error': 'too_large'}, status=413)
        try:
            body = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            return web.json_response({'ok': False, 'error': 'invalid json'}, status=400)
        status, payload = await asyncio.to_thread(
            self.bot_token.apply, str(tg_user.get('id')), body)
        return web.json_response(payload, status=status, headers=self._NO_STORE)

    # ---- Settings → «Сторож бота» (bot/services/watchdog_link.py) ----

    async def handle_admin_watchdog_get(self, request: web.Request) -> web.Response:
        """GET /api/admin/watchdog — which bot watches, where it writes,
        whether the watchdog took the token, when it last asked. Never the
        token, never the key."""
        tg_user = self._validate_admin(request)
        if not tg_user:
            return web.json_response({'error': 'Unauthorized'}, status=401)
        data = await asyncio.to_thread(self.watchdog_link.status)
        return web.json_response(data, headers=self._NO_STORE)

    async def handle_admin_watchdog_challenge(self, request: web.Request) -> web.Response:
        """POST /api/admin/watchdog/challenge — a one-time share to seal the
        watchdog bot's token against (bot/utils/token_envelope.py)."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        return web.json_response(self.watchdog_link.challenge(), headers=self._NO_STORE)

    async def handle_admin_watchdog_apply(self, request: web.Request) -> web.Response:
        """POST /api/admin/watchdog/apply ``{id, A, ct, tag, thread_id,
        fingerprint}`` — the sealed token of the watchdog bot. Checks it,
        posts a test line with it and holds it for the watchdog."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        if (request.content_length or 0) > self.BOT_TOKEN_MAX_BODY:
            return web.json_response({'ok': False, 'error': 'too_large'}, status=413)
        raw = await request.read()
        if len(raw) > self.BOT_TOKEN_MAX_BODY:
            return web.json_response({'ok': False, 'error': 'too_large'}, status=413)
        try:
            body = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            return web.json_response({'ok': False, 'error': 'invalid json'}, status=400)
        status, payload = await asyncio.to_thread(
            self.watchdog_link.apply, str(tg_user.get('id')), body)
        return web.json_response(payload, status=status, headers=self._NO_STORE)

    async def handle_watchdog_settings(self, request: web.Request) -> web.Response:
        """GET /api/watchdog/settings?have=<version> — the watchdog on DE
        asks for its settings with ``Authorization: NekoWatchdog <key>``.

        404 with aiohttp's own words until a fingerprint was given in the
        dashboard: as if the route were not there. A request that came
        through a proxy is refused whatever it carries: the watchdog asks
        through DE's tunnel, and through exit's Caddy or Cloudflare the
        token in the answer would be read on the way."""
        scheme, _, key = request.headers.get('Authorization', '').strip().partition(' ')
        if scheme.lower() != WATCHDOG_AUTH_SCHEME:
            key = ''
        try:
            have = int(request.query.get('have', '0'))
        except ValueError:
            have = 0
        proxied = any(name in request.headers for name in WATCHDOG_PROXY_HEADERS)
        status, payload = await asyncio.to_thread(
            self.watchdog_link.handout, key.strip(), have, proxied=proxied)
        if status == 404:
            return web.Response(status=404, text='404: Not Found')
        return web.json_response(payload, status=status, headers=self._NO_STORE)

    # ---- Settings → «Погода для сайта» (bot/services/site_weather.py) ----

    async def _ask_site_weather(self, call, *args, **kwargs):
        return await asyncio.get_running_loop().run_in_executor(
            self._site_weather_pool, partial(call, *args, **kwargs))

    async def handle_admin_openweather_get(self, request: web.Request) -> web.Response:
        """GET /api/admin/openweather — whether OpenWeather takes the key,
        whether One Call answers, when the site last asked. Of the key, its
        first four characters."""
        tg_user = self._validate_admin(request)
        if not tg_user:
            return web.json_response({'error': 'Unauthorized'}, status=401)
        data = await self._ask_site_weather(self.site_weather.status)
        return web.json_response(data, headers=self._NO_STORE)

    async def handle_admin_openweather_challenge(self, request: web.Request) -> web.Response:
        """POST /api/admin/openweather/challenge — a one-time share to seal
        the key against (bot/utils/token_envelope.py)."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        return web.json_response(self.site_weather.challenge(), headers=self._NO_STORE)

    async def handle_admin_openweather_apply(self, request: web.Request) -> web.Response:
        """POST /api/admin/openweather/apply ``{id, A, ct, tag}`` — the sealed
        key. Checks it with OpenWeather and keeps it."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        raw = await read_body(request, self.BOT_TOKEN_MAX_BODY)
        if raw is None:
            return web.json_response({'ok': False, 'error': 'too_large'}, status=413)
        try:
            body = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            return web.json_response({'ok': False, 'error': 'invalid json'}, status=400)
        status, payload = await self._ask_site_weather(
            self.site_weather.apply, str(tg_user.get('id')), body)
        return web.json_response(payload, status=status, headers=self._NO_STORE)

    async def handle_admin_openweather_clear(self, request: web.Request) -> web.Response:
        """POST /api/admin/openweather/clear — forget the key."""
        tg_user, error = self._validate_admin_with_rate_limit(request)
        if error is not None:
            return error
        status, payload = await self._ask_site_weather(
            self.site_weather.clear, str(tg_user.get('id')))
        return web.json_response(payload, status=status, headers=self._NO_STORE)

    async def handle_site_weather(self, request: web.Request) -> web.Response:
        """GET /api/site/weather/<lat>/<lon> — OpenWeather's weather for the
        site on entry; nginx there asks for it and keeps the answer.

        The address holds a visitor's place, to 0.1°: no line of it in the
        logs. 404 in aiohttp's own words when there is no key, and to a
        request that came through a proxy: the route is for entry's nginx,
        not for whoever finds the bot behind Caddy or Cloudflare."""
        unlogged()
        place = place_of('{lat}/{lon}'.format(**request.match_info))
        if place is None or any(name in request.headers for name in WATCHDOG_PROXY_HEADERS):
            return web.Response(status=404, text='404: Not Found')
        if self._site_weather_waiting >= SITE_WEATHER_MAX_WAITING:
            return web.Response(status=503, text='Busy', headers={'Retry-After': '10'})
        self._site_weather_waiting += 1
        try:
            status, body = await self._ask_site_weather(
                self.site_weather.answer, *place,
                deadline=time.monotonic() + SITE_WEATHER_ANSWER_S)
        except Exception as e:  # noqa: BLE001: aiohttp would log the address with it
            logger.error(f'site weather: request failed: {type(e).__name__}')
            return web.Response(status=500, text='Error')
        finally:
            self._site_weather_waiting -= 1
        if body is None:
            text = {404: '404: Not Found', 429: 'Too many requests'}.get(status, 'No answer')
            return web.Response(status=status, text=text)
        return web.json_response(body, headers=self._NO_STORE)

    async def handle_admin_plans_get(self, request: web.Request) -> web.Response:
        """Return the active Stars pricing ladder for the buy menu.

        Resolution order (DB → env → factory) is fully inside
        ``get_active_plans``; the dashboard just renders what comes
        back. Effective price per month is precomputed so the UI
        doesn't have to do the math.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        from bot.handlers.payments import get_active_plans, PLAN_DEFINITIONS
        active = get_active_plans(self.db)
        plans = []
        for (months, label, factory), (_, _, stars) in zip(PLAN_DEFINITIONS, active):
            plans.append({
                'months': months,
                'label': label,
                'stars': stars,
                'factory_stars': factory,
                'per_month': round(stars / months, 1),
            })
        return web.json_response({'plans': plans})

    # ==================== Admin — Write ====================

    async def handle_admin_plans_set(self, request: web.Request) -> web.Response:
        """Upsert plan prices. Body: ``{"prices": {"1": 100, "3": 270, ...}}``.

        Only months from PLAN_DEFINITIONS are accepted — sending
        ``{"99": 1}`` is a no-op for that key. Prices must be positive
        integers (Stars are whole units). To reset a plan to env/factory
        defaults, send ``null`` for that month.
        """
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'error': 'invalid json'}, status=400)
        prices = (payload or {}).get('prices') or {}
        if not isinstance(prices, dict):
            return web.json_response({'error': 'prices must be object'}, status=400)

        from bot.handlers.payments import PLAN_DEFINITIONS, _setting_key
        valid_months = {m for m, _, _ in PLAN_DEFINITIONS}
        changed = []
        for k, v in prices.items():
            try:
                months = int(k)
            except (TypeError, ValueError):
                continue
            if months not in valid_months:
                continue
            key = _setting_key(months)
            if v is None:
                try:
                    with self.db._connect() as conn:
                        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                        conn.commit()
                    changed.append({'months': months, 'reset': True})
                except Exception as e:
                    logger.warning(f"plans_set: reset {key} failed: {e}")
                continue
            try:
                stars = int(v)
                if stars <= 0:
                    return web.json_response(
                        {'error': f'price for {months}m must be a positive integer'},
                        status=400,
                    )
            except (TypeError, ValueError):
                return web.json_response(
                    {'error': f'price for {months}m is not a number'},
                    status=400,
                )
            if self.db.set_setting(key, str(stars)):
                changed.append({'months': months, 'stars': stars})

        admin_id = str(tg_user.get('id'))
        try:
            self.db.log_admin_action(
                admin_id, 'plans_set', None,
                ', '.join(
                    f"{c['months']}m=reset" if c.get('reset')
                    else f"{c['months']}m={c['stars']}⭐"
                    for c in changed
                ) or 'no-op',
            )
        except Exception:
            pass
        return web.json_response({'ok': True, 'changed': changed})

    # ---- Reminders settings ----

    def _get_notif_service(self):
        """NotificationService is the source of truth for defaults + senders."""
        if self.notification_service is not None:
            return self.notification_service
        try:
            return self.bot.services.get('notifications')  # type: ignore[attr-defined]
        except Exception:
            return None

    async def handle_admin_reminders_get(self, request: web.Request) -> web.Response:
        """Return current reminder settings + eligible-cohort counts."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        notif = self._get_notif_service()
        if notif is None:
            return web.json_response({'error': 'notification service unavailable'}, status=503)
        from bot.services.notifications import NotificationService
        defaults = NotificationService.REMINDER_DEFAULTS
        numeric_keys = NotificationService.NUMERIC_REMINDER_KEYS
        settings = {}
        for key, factory in defaults.items():
            settings[key] = {
                'value': notif.get_reminder_setting(key),
                'factory': int(factory) if key in numeric_keys else factory,
                'numeric': key in numeric_keys,
            }
        # Live cohort counts so the operator sees who would be affected.
        cohorts = {'new': 0, 'platform_select': 0}
        min_age = notif.get_reminder_setting('reminder_min_age_hours')
        try:
            with self.db._connect() as conn:
                for status in cohorts:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE status = ? "
                        "AND username IS NOT NULL AND username != '' "
                        "AND datetime(created_at) < datetime('now', '-' || ? || ' hours')",
                        (status, min_age),
                    ).fetchone()
                    cohorts[status] = row[0] if row else 0
        except Exception:
            pass
        return web.json_response({'settings': settings, 'cohorts_eligible': cohorts})

    async def handle_admin_reminders_set(self, request: web.Request) -> web.Response:
        """Upsert reminder settings. Body: ``{"<key>": <value>, ...}``.

        Unknown keys are ignored. ``null`` value resets that key to the
        factory default (deletes the row from app_settings). Numeric
        keys must be non-negative integers; strings are stored verbatim.
        """
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'error': 'invalid json'}, status=400)
        if not isinstance(payload, dict):
            return web.json_response({'error': 'payload must be object'}, status=400)
        from bot.services.notifications import NotificationService
        valid_keys = set(NotificationService.REMINDER_DEFAULTS.keys())
        numeric_keys = NotificationService.NUMERIC_REMINDER_KEYS
        changed = []
        for key, value in payload.items():
            if key not in valid_keys:
                continue
            if value is None:
                try:
                    with self.db._connect() as conn:
                        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
                        conn.commit()
                    changed.append({'key': key, 'reset': True})
                except Exception as e:
                    logger.warning(f"reminders_set: reset {key} failed: {e}")
                continue
            if key in numeric_keys:
                try:
                    iv = int(value)
                    if iv < 0:
                        return web.json_response(
                            {'error': f'{key} must be >= 0'}, status=400,
                        )
                except (TypeError, ValueError):
                    return web.json_response(
                        {'error': f'{key} is not a number'}, status=400,
                    )
                if self.db.set_setting(key, str(iv)):
                    changed.append({'key': key, 'value': iv})
            else:
                # Text — store as-is, no length cap (operator's problem
                # if they paste 10kB).
                if self.db.set_setting(key, str(value)):
                    changed.append({'key': key, 'value_len': len(str(value))})
        try:
            self.db.log_admin_action(
                str(tg_user.get('id')), 'reminders_set', None,
                ', '.join(c['key'] for c in changed) or 'no-op',
            )
        except Exception:
            pass
        return web.json_response({'ok': True, 'changed': changed})

    async def handle_admin_dpi_metrics(self, request: web.Request) -> web.Response:
        """Return DPI-quality buckets grouped by (country, ASN) for a time window.

        Query params:
          - ``hours``    — lookback window (default 24, max 720 = 30d).
          - ``country``  — optional filter to one ISO code.
          - ``asn``      — optional filter to one ASN.

        Response shape:
            {
              "window_hours": 24,
              "countries": [
                {
                  "country": "RU",
                  "conn_count": 4231,
                  "short_session_count": 142,
                  "short_ratio": 0.034,
                  "operators": [
                    {
                      "asn": "AS8402", "as_org": "Corbina",
                      "conn_count": 2104, "short_session_count": 120,
                      "short_ratio": 0.057, "avg_session_sec": 18.4,
                      "last_seen": "2026-06-04T18:32:00",
                      "handshake_fail_count": 40, "hsfail_users": 31,
                      "hsfail_unknown": 9, "hsfail_not_told": 0,
                      "probe_ips": [["198.51.100.7", 9]],
                    },
                    ...
                  ]
                },
                ...
              ],
              "timeseries": [
                {"snapshot_at": "...", "country": "RU", "asn": "AS8402",
                 "conn_count": ..., "short_session_count": ...},
                ...
              ]
            }

        The timeseries array is the raw rows (capped at 5000) — the
        dashboard reuses it for spark-lines in the operator drill-down.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '24'))))
        except (TypeError, ValueError):
            hours = 24
        country = (request.query.get('country') or '').strip().upper() or None
        asn = (request.query.get('asn') or '').strip() or None

        try:
            from datetime import datetime, timedelta
            cutoff = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
            params = [cutoff]
            sql_where = "snapshot_at >= ?"
            if country:
                sql_where += " AND country = ?"
                params.append(country)
            if asn:
                sql_where += " AND asn = ?"
                params.append(asn)

            with self.db._connect() as conn:
                # Aggregate per (country, asn) over the window. The last two:
                # the failures from our users' own addresses, and those the
                # exit reporter did not tell apart (§66).
                rows = conn.execute(
                    f"SELECT country, asn, MAX(as_org) as_org, "
                    f"SUM(conn_count) conn_count, "
                    f"SUM(short_session_count) short_session_count, "
                    f"SUM(handshake_fail_count) hs_fail_count, "
                    f"SUM(rst_count) rst_count, "
                    f"AVG(avg_session_sec) avg_session_sec, "
                    f"MAX(snapshot_at) last_seen, "
                    f"SUM(COALESCE(hsfail_users, 0)) hs_users, "
                    f"SUM(CASE WHEN hsfail_users IS NULL "
                    f"    THEN handshake_fail_count ELSE 0 END) hs_not_told "
                    f"FROM dpi_metrics WHERE {sql_where} "
                    f"GROUP BY country, asn",
                    params,
                ).fetchall()
                # Raw time series for spark-lines
                ts_rows = conn.execute(
                    f"SELECT snapshot_at, country, asn, conn_count, "
                    f"short_session_count, avg_session_sec, "
                    f"handshake_fail_count, rst_count "
                    f"FROM dpi_metrics WHERE {sql_where} "
                    f"ORDER BY snapshot_at LIMIT 5000",
                    params,
                ).fetchall()
                # Latest probe IPs + reason buckets per operator (over
                # the same window). One row per (country, asn) — the
                # newest snapshot's JSON blobs.
                detail_rows = conn.execute(
                    f"SELECT country, asn, probe_ips_json, reason_buckets_json "
                    f"FROM dpi_metrics WHERE {sql_where} "
                    f"AND (probe_ips_json IS NOT NULL OR reason_buckets_json IS NOT NULL) "
                    f"AND snapshot_at = ("
                    f"  SELECT MAX(snapshot_at) FROM dpi_metrics d2 "
                    f"  WHERE d2.country = dpi_metrics.country AND d2.asn = dpi_metrics.asn"
                    f")",
                    params,
                ).fetchall()
                # 7-day baseline per (country, asn) for anomaly detection.
                # We aggregate by full days because traffic patterns are
                # diurnal; comparing today to today-1w / today-2w / etc.
                # would be more accurate but adds query cost. Simple sum
                # over 7 days works well enough as a "normal level" anchor.
                from datetime import datetime, timedelta as _td
                bl_cutoff = (datetime.utcnow() - _td(days=7)).isoformat()
                bl_rows = conn.execute(
                    "SELECT country, asn, "
                    "SUM(conn_count), SUM(short_session_count), "
                    "SUM(handshake_fail_count) "
                    "FROM dpi_metrics WHERE snapshot_at >= ? "
                    "GROUP BY country, asn",
                    (bl_cutoff,),
                ).fetchall()
        except Exception as e:
            logger.exception("dpi_metrics: db read failed")
            return web.json_response({'error': str(e)}, status=500)

        import json as _json
        details = {}
        for r in detail_rows:
            key = (r[0], r[1])
            try:
                probe = _json.loads(r[2]) if r[2] else []
            except Exception:
                probe = []
            try:
                reasons = _json.loads(r[3]) if r[3] else {}
            except Exception:
                reasons = {}
            details[key] = {'probe_ips': probe, 'reason_buckets': reasons}

        # Baseline lookup: window-rate per hour, so we can compare to
        # current window-rate per hour without unit mismatches.
        baseline = {}
        bl_hours = max(7 * 24, 1)
        for r in bl_rows:
            key = (r[0], r[1])
            cnt = int(r[2] or 0)
            short = int(r[3] or 0)
            fails = int(r[4] or 0)
            baseline[key] = {
                'conn_rate_h':       cnt   / bl_hours,
                'short_rate_h':      short / bl_hours,
                'hs_fail_rate_h':    fails / bl_hours,
            }

        cur_hours = max(hours, 1)
        # Group operators under their country
        by_country: dict = {}
        for r in rows:
            cc, asn_, org, cnt, short, hs_fail, rst, avg, last = (
                r[0], r[1], r[2], r[3] or 0, r[4] or 0,
                r[5] or 0, r[6] or 0, r[7], r[8],
            )
            hs_users, hs_not_told = int(r[9] or 0), int(r[10] or 0)
            cc_key = cc or '??'
            entry = by_country.setdefault(cc_key, {
                'country': cc_key,
                'conn_count': 0,
                'short_session_count': 0,
                'handshake_fail_count': 0,
                'hsfail_users': 0,
                'operators': [],
            })
            entry['conn_count'] += int(cnt)
            entry['short_session_count'] += int(short)
            entry['handshake_fail_count'] += int(hs_fail)
            entry['hsfail_users'] += hs_users

            bl = baseline.get((cc, asn_)) or {}
            cur_hs_rate = (hs_fail or 0) / cur_hours
            bl_hs_rate = bl.get('hs_fail_rate_h') or 0
            hs_ratio = (cur_hs_rate / bl_hs_rate) if bl_hs_rate > 0 else None

            det = details.get((cc, asn_)) or {}
            entry['operators'].append({
                'asn': asn_ or '??',
                'as_org': org or '',
                'conn_count': int(cnt),
                'short_session_count': int(short),
                'handshake_fail_count': int(hs_fail),
                # §66: hsfail = users' + unknown + not told apart. Only the
                # last two can be probing; probe_ips are the unknown ones.
                'hsfail_users': hs_users,
                'hsfail_unknown': max(0, int(hs_fail) - hs_users - hs_not_told),
                'hsfail_not_told': hs_not_told,
                'rst_count': int(rst),
                'short_ratio': (int(short) / int(cnt)) if cnt else 0.0,
                'avg_session_sec': round(avg, 1) if avg is not None else None,
                'last_seen': last,
                'hs_baseline_ratio': round(hs_ratio, 2) if hs_ratio is not None else None,
                'probe_ips': det.get('probe_ips') or [],
                'reason_buckets': det.get('reason_buckets') or {},
            })

        countries = []
        for entry in by_country.values():
            entry['short_ratio'] = (
                entry['short_session_count'] / entry['conn_count']
                if entry['conn_count'] else 0.0
            )
            # Operators inside each country sorted worst-first by
            # short_ratio, then by handshake fail count.
            entry['operators'].sort(
                key=lambda x: (-x['short_ratio'], -x['handshake_fail_count'])
            )
            countries.append(entry)
        # Skip the synthetic *GLOBAL* row from the country list — it's
        # surfaced separately for host-wide signals.
        global_row = next(
            (c for c in countries if c['country'] == '*GLOBAL*'), None,
        )
        countries = [c for c in countries if c['country'] != '*GLOBAL*']
        countries.sort(key=lambda x: -x['short_ratio'])

        timeseries = [
            {
                'snapshot_at': r[0], 'country': r[1], 'asn': r[2],
                'conn_count': r[3], 'short_session_count': r[4],
                'avg_session_sec': r[5],
                'handshake_fail_count': r[6], 'rst_count': r[7],
            }
            for r in ts_rows
        ]

        return web.json_response({
            'window_hours': hours,
            'countries': countries,
            'global': global_row,
            'timeseries': timeseries,
        })

    async def handle_admin_protocol_stats(self, request: web.Request) -> web.Response:
        """VLESS vs Hy2 adoption stats for the dashboard widget.

        Pulls two parallel signals:
          - **VLESS**: rolled-up Xray access.log via dpi_metrics
            (per-(country, ASN) ``conn_count`` and unique IPs).
          - **Hy2**:   hy2_auth_log rows where decision='allow'.

        Returns headline cards (unique users + total conns for each
        protocol over the window) and a per-day trend the dashboard
        can render as a tiny bar chart.

        Query params:
          - ``hours``  — lookback (default 24, max 720 = 30d)
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '24'))))
        except (TypeError, ValueError):
            hours = 24
        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(hours=hours)).isoformat()

        try:
            with self.db._connect() as conn:
                # VLESS rollup — sum across all per-(country, asn) rows
                # excluding the synthetic *GLOBAL* host-wide row.
                vless_row = conn.execute(
                    "SELECT SUM(conn_count), COUNT(DISTINCT country || '/' || asn) "
                    "FROM dpi_metrics "
                    "WHERE snapshot_at >= ? AND country != '*GLOBAL*'",
                    (cutoff,),
                ).fetchone()
                vless_conns = int(vless_row[0] or 0)
                vless_buckets = int(vless_row[1] or 0)
                vless_country_rows = conn.execute(
                    "SELECT country, SUM(conn_count) c "
                    "FROM dpi_metrics "
                    "WHERE snapshot_at >= ? AND country != '*GLOBAL*' "
                    "GROUP BY country ORDER BY c DESC LIMIT 10",
                    (cutoff,),
                ).fetchall()

                # Hy2 — only count the 'allow' rows for real adoption,
                # but expose deny separately so the operator can see
                # probing spikes vs legitimate use.
                hy2_row = conn.execute(
                    "SELECT "
                    "SUM(CASE WHEN decision='allow' THEN 1 ELSE 0 END), "
                    "SUM(CASE WHEN decision='deny' THEN 1 ELSE 0 END), "
                    "COUNT(DISTINCT chat_id) "
                    "FROM hy2_auth_log WHERE ts >= ?",
                    (cutoff,),
                ).fetchone()
                hy2_allow = int(hy2_row[0] or 0)
                hy2_deny = int(hy2_row[1] or 0)
                hy2_unique_users = int(hy2_row[2] or 0)
                hy2_country_rows = conn.execute(
                    "SELECT country, COUNT(*) c FROM hy2_auth_log "
                    "WHERE ts >= ? AND decision='allow' "
                    "GROUP BY country ORDER BY c DESC LIMIT 10",
                    (cutoff,),
                ).fetchall()

                # Per-day trend over the window (max 30 buckets so
                # the chart stays readable on mobile).
                trend_rows_vless = conn.execute(
                    "SELECT substr(snapshot_at, 1, 10) day, SUM(conn_count) c "
                    "FROM dpi_metrics WHERE snapshot_at >= ? "
                    "AND country != '*GLOBAL*' "
                    "GROUP BY day ORDER BY day",
                    (cutoff,),
                ).fetchall()
                trend_rows_hy2 = conn.execute(
                    "SELECT substr(ts, 1, 10) day, COUNT(*) c "
                    "FROM hy2_auth_log WHERE ts >= ? AND decision='allow' "
                    "GROUP BY day ORDER BY day",
                    (cutoff,),
                ).fetchall()
        except Exception as e:
            logger.exception("protocol_stats: db read failed")
            return web.json_response({'error': str(e)}, status=500)

        # Merge trend rows by day so the dashboard can render side-by-side bars.
        days_map = {}
        for day, c in trend_rows_vless:
            days_map.setdefault(day, {'day': day, 'vless': 0, 'hy2': 0})['vless'] = int(c or 0)
        for day, c in trend_rows_hy2:
            days_map.setdefault(day, {'day': day, 'vless': 0, 'hy2': 0})['hy2'] = int(c or 0)
        trend = sorted(days_map.values(), key=lambda x: x['day'])

        return web.json_response({
            'window_hours': hours,
            'vless': {
                'total_conns': vless_conns,
                'distinct_buckets': vless_buckets,
                'top_countries': [
                    {'country': r[0] or '??', 'conns': int(r[1] or 0)}
                    for r in vless_country_rows
                ],
            },
            'hy2': {
                'allow_conns': hy2_allow,
                'deny_conns': hy2_deny,
                'unique_users': hy2_unique_users,
                'top_countries': [
                    {'country': r[0] or '??', 'conns': int(r[1] or 0)}
                    for r in hy2_country_rows
                ],
            },
            'trend': trend,
        })

    async def handle_admin_alerts_get(self, request: web.Request) -> web.Response:
        """Return recent alert_history with optional filter.

        Query params:
          - ``hours``   — lookback (default 168 = 7d, max 720 = 30d)
          - ``state``   — 'all' (default) | 'active' (acked_at IS NULL)
                          | 'acked'
          - ``key``     — substring match on alert key
          - ``limit``   — max rows (default 200, max 1000)
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '168'))))
        except (TypeError, ValueError):
            hours = 168
        state = (request.query.get('state') or 'all').lower()
        key_filter = (request.query.get('key') or '').strip()
        try:
            limit = max(1, min(1000, int(request.query.get('limit', '200'))))
        except (TypeError, ValueError):
            limit = 200

        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(hours=hours)).isoformat()
        sql_where = "fired_at >= ?"
        params = [cutoff]
        if state == 'active':
            sql_where += " AND acked_at IS NULL"
        elif state == 'acked':
            sql_where += " AND acked_at IS NOT NULL"
        if key_filter:
            sql_where += " AND key LIKE ?"
            params.append(f"%{key_filter}%")
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    f"SELECT id, key, severity, title, detail, fired_at, "
                    f"kimi_analysis, kimi_at, acked_at, acked_by "
                    f"FROM alert_history WHERE {sql_where} "
                    f"ORDER BY id DESC LIMIT ?",
                    params + [limit],
                ).fetchall()
                stats = conn.execute(
                    f"SELECT COUNT(*) total, "
                    f"SUM(CASE WHEN acked_at IS NULL THEN 1 ELSE 0 END) active, "
                    f"SUM(CASE WHEN severity='critical' THEN 1 ELSE 0 END) critical "
                    f"FROM alert_history WHERE fired_at >= ?",
                    (cutoff,),
                ).fetchone()
        except Exception as e:
            logger.exception("alerts read failed")
            return web.json_response({'error': str(e)}, status=500)
        return web.json_response({
            'window_hours': hours,
            'totals': {
                'total': int(stats[0] or 0),
                'active': int(stats[1] or 0),
                'critical': int(stats[2] or 0),
            },
            'alerts': [
                {
                    'id': r[0], 'key': r[1], 'severity': r[2],
                    'title': r[3], 'detail': r[4],
                    'fired_at': r[5],
                    'kimi_analysis': r[6], 'kimi_at': r[7],
                    'acked_at': r[8], 'acked_by': r[9],
                }
                for r in rows
            ],
        })

    async def handle_admin_alerts_ack(self, request: web.Request) -> web.Response:
        """Ack a single alert from the dashboard."""
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        try:
            alert_id = int(request.match_info['alert_id'])
        except (TypeError, ValueError):
            return web.json_response({'error': 'bad alert_id'}, status=400)
        admin_id = str(tg_user.get('id'))
        try:
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT key FROM alert_history WHERE id = ?",
                    (alert_id,),
                ).fetchone()
                if not row:
                    return web.json_response({'error': 'not found'}, status=404)
                key = row[0]
        except Exception as e:
            return web.json_response({'error': str(e)}, status=500)
        # Use AlertManager.ack so the in-memory tracker is reset too.
        mgr = None
        try:
            if self.bot_instance and getattr(self.bot_instance, 'services', None):
                mgr = self.bot_instance.services.get('alert_manager')
        except Exception:
            mgr = None
        if mgr is not None:
            try:
                mgr.ack(key, by=admin_id)
            except Exception as e:
                logger.warning(f"alerts_ack: mgr.ack failed: {e}")
        else:
            # Fallback: update DB only
            try:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE alert_history SET acked_at = CURRENT_TIMESTAMP, "
                        "acked_by = ? WHERE id = ?",
                        (admin_id, alert_id),
                    )
                    conn.commit()
            except Exception as e:
                return web.json_response({'error': str(e)}, status=500)
        return web.json_response({'ok': True})

    async def handle_admin_dpi_reports_get(self, request: web.Request) -> web.Response:
        """Return persisted daily/weekly/monthly DPI summaries.

        Query params:
          - ``kind``  — 'daily' (default) / 'weekly' / 'monthly'
          - ``days``  — lookback (default 90, max 365)
          - ``limit`` — max rows (default 90, max 365)
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        kind = (request.query.get('kind') or 'daily').lower()
        if kind not in ('daily', 'weekly', 'monthly'):
            return web.json_response({'error': 'bad kind'}, status=400)
        try:
            days = max(1, min(365, int(request.query.get('days', '90'))))
        except (TypeError, ValueError):
            days = 90
        try:
            limit = max(1, min(365, int(request.query.get('limit', '90'))))
        except (TypeError, ValueError):
            limit = 90
        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(days=days)).isoformat()
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT id, kind, period_start, period_end, "
                    "snapshot_json, kimi_analysis, created_at "
                    "FROM dpi_reports WHERE kind = ? AND created_at >= ? "
                    "ORDER BY id DESC LIMIT ?",
                    (kind, cutoff, limit),
                ).fetchall()
        except Exception as e:
            logger.exception("dpi_reports read failed")
            return web.json_response({'error': str(e)}, status=500)
        import json as _json
        out = []
        for r in rows:
            try:
                snapshot = _json.loads(r[4]) if r[4] else {}
            except Exception:
                snapshot = {}
            out.append({
                'id': r[0], 'kind': r[1],
                'period_start': r[2], 'period_end': r[3],
                'totals': snapshot.get('totals') or {},
                'snapshot': snapshot,
                'kimi_analysis': r[5],
                'created_at': r[6],
            })
        return web.json_response({'reports': out})

    async def handle_admin_reminders_send(self, request: web.Request) -> web.Response:
        """Manual reminder dispatch.

        Body shapes:
          ``{"scope": "cohort", "cohort": "new"|"platform_select", "force": true}``
          ``{"scope": "user",   "chat_id": "12345",                "force": true}``

        ``force`` (default true for manual sends) skips the cooldown
        gates so the admin can re-ping even if the system already
        sent a reminder this week. The send is still logged in
        notification_log for the audit trail.
        """
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        if not tg_user:
            return web.json_response({'error': 'Unauthorized'}, status=401)
        notif = self._get_notif_service()
        if notif is None:
            return web.json_response({'error': 'notification service unavailable'}, status=503)
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({'error': 'invalid json'}, status=400)
        scope = (payload or {}).get('scope')
        force = bool((payload or {}).get('force', True))
        admin_id = str(tg_user.get('id'))
        if scope == 'cohort':
            cohort = (payload or {}).get('cohort')
            if cohort not in ('new', 'platform_select'):
                return web.json_response({'error': 'invalid cohort'}, status=400)
            sent = notif.send_reminders_to_cohort(cohort, force=force)
            try:
                self.db.log_admin_action(
                    admin_id, 'reminders_manual_cohort', None,
                    f"cohort={cohort}, force={force}, sent={sent}",
                )
            except Exception:
                pass
            return web.json_response({'ok': True, 'sent': sent})
        if scope == 'user':
            target = (payload or {}).get('chat_id')
            if not target:
                return web.json_response({'error': 'chat_id required'}, status=400)
            ok = notif.send_reminder_to_chat(str(target), force=force)
            try:
                self.db.log_admin_action(
                    admin_id, 'reminders_manual_user', str(target),
                    f"force={force}, ok={ok}",
                )
            except Exception:
                pass
            if not ok:
                return web.json_response(
                    {'ok': False, 'error': 'user not stuck in NEW/PLATFORM_SELECT or send failed'},
                    status=400,
                )
            return web.json_response({'ok': True})
        return web.json_response({'error': 'invalid scope'}, status=400)

    async def handle_admin_asn_heatmap(self, request: web.Request) -> web.Response:
        """Per-(country, ASN) protocol heatmap for the Signals tab.

        Joins three sources by (country, asn) over the last N hours:
        - ``dpi_metrics`` for conn/fail per inbound_tag
        - ``sub_fetches`` for subscription refresh activity
        - ``user_failure_reports`` for explicit complaint count
        - ``users`` for active subscriber count

        Returns one row per (country, asn). Inbound tags become columns
        on the client so the operator can pivot at will. Active
        subscribers tells "how many users live in this slice", reports
        and refreshes tell "how loud are they", conn/fail tell "how well
        is each protocol doing for them".
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '24'))))
        except (TypeError, ValueError):
            hours = 24
        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(hours=hours)).isoformat()

        def _run():
            with self.db._connect() as conn:
                dpi = conn.execute(
                    "SELECT country, asn, MAX(as_org) AS as_org, "
                    "       inbound_tag, "
                    "       SUM(conn_count) AS conns, "
                    "       SUM(handshake_fail_count) AS fails, "
                    "       SUM(short_session_count) AS shorts "
                    "FROM dpi_metrics "
                    "WHERE snapshot_at >= ? AND country != '*GLOBAL*' "
                    "GROUP BY country, asn, inbound_tag",
                    (cutoff,),
                ).fetchall()
                fetches = conn.execute(
                    "SELECT country, asn, COUNT(*) "
                    "FROM sub_fetches WHERE ts >= ? "
                    "GROUP BY country, asn",
                    (cutoff,),
                ).fetchall()
                reports = conn.execute(
                    "SELECT country, asn, COUNT(*) "
                    "FROM user_failure_reports WHERE ts >= ? "
                    "GROUP BY country, asn",
                    (cutoff,),
                ).fetchall()
                # active users per (country, asn) — picks up users we
                # know but who haven't fetched / failed in the window.
                actives = conn.execute(
                    "SELECT last_country, last_asn, COUNT(*) "
                    "FROM users "
                    "WHERE status IN ('demo', 'paid', 'support_topic') "
                    "  AND last_country IS NOT NULL "
                    "GROUP BY last_country, last_asn",
                ).fetchall()
            return dpi, fetches, reports, actives

        dpi, fetches, reports, actives = await asyncio.to_thread(_run)
        buckets: dict = {}
        for cc, asn, as_org, inbound, conns, fails, shorts in dpi:
            key = (cc or '', asn or '')
            b = buckets.setdefault(key, {
                'country': cc, 'asn': asn, 'as_org': as_org or '',
                'protocols': {}, 'sub_fetches': 0,
                'failure_reports': 0, 'active_users': 0,
            })
            if as_org and not b['as_org']:
                b['as_org'] = as_org
            b['protocols'][inbound or ''] = {
                'conn': int(conns or 0),
                'fail': int(fails or 0),
                'short': int(shorts or 0),
            }
        for cc, asn, n in fetches:
            key = (cc or '', asn or '')
            b = buckets.setdefault(key, {
                'country': cc, 'asn': asn, 'as_org': '',
                'protocols': {}, 'sub_fetches': 0,
                'failure_reports': 0, 'active_users': 0,
            })
            b['sub_fetches'] = int(n)
        for cc, asn, n in reports:
            key = (cc or '', asn or '')
            b = buckets.setdefault(key, {
                'country': cc, 'asn': asn, 'as_org': '',
                'protocols': {}, 'sub_fetches': 0,
                'failure_reports': 0, 'active_users': 0,
            })
            b['failure_reports'] = int(n)
        for cc, asn, n in actives:
            key = (cc or '', asn or '')
            b = buckets.setdefault(key, {
                'country': cc, 'asn': asn, 'as_org': '',
                'protocols': {}, 'sub_fetches': 0,
                'failure_reports': 0, 'active_users': 0,
            })
            b['active_users'] = int(n)

        rows = sorted(
            buckets.values(),
            key=lambda r: (-(r['failure_reports'] * 100
                             + r['active_users']
                             + r['sub_fetches']),
                           r['country'] or '', r['asn'] or ''),
        )
        return web.json_response({'rows': rows, 'hours': hours})

    async def handle_admin_failure_reports(self, request: web.Request) -> web.Response:
        """List user_failure_reports for the Signals tab triage list."""
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '168'))))
        except (TypeError, ValueError):
            hours = 168
        state = (request.query.get('state') or 'open').lower()
        try:
            limit = max(1, min(500, int(request.query.get('limit', '100'))))
        except (TypeError, ValueError):
            limit = 100

        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(hours=hours)).isoformat(sep=' ')
        sql_where = "ufr.ts >= ?"
        params = [cutoff]
        if state == 'open':
            sql_where += " AND ufr.acked_at IS NULL"
        elif state == 'acked':
            sql_where += " AND ufr.acked_at IS NOT NULL"

        def _run():
            with self.db._connect() as conn:
                return conn.execute(
                    f"SELECT ufr.id, ufr.ts, ufr.chat_id, ufr.country, "
                    f"       ufr.asn, ufr.last_sub_fetch_ts, "
                    f"       ufr.last_traffic_ts, ufr.acked_at, ufr.ack_note, "
                    f"       u.username, u.status, u.contact_email "
                    f"FROM user_failure_reports ufr "
                    f"LEFT JOIN users u ON u.chat_id = ufr.chat_id "
                    f"WHERE {sql_where} "
                    f"ORDER BY ufr.id DESC LIMIT ?",
                    params + [limit],
                ).fetchall()

        rows_raw = await asyncio.to_thread(_run)
        rows = [
            {
                'id': r[0], 'ts': r[1], 'chat_id': r[2],
                'country': r[3], 'asn': r[4],
                'last_sub_fetch_ts': r[5], 'last_traffic_ts': r[6],
                'acked_at': r[7], 'ack_note': r[8],
                'username': r[9], 'status': r[10], 'contact_email': r[11],
            }
            for r in rows_raw
        ]
        return web.json_response({'rows': rows, 'hours': hours, 'state': state})

    async def handle_admin_failure_report_ack(self, request: web.Request) -> web.Response:
        """Mark a failure report as acknowledged. Optional note in body."""
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        try:
            report_id = int(request.match_info.get('report_id', ''))
        except (TypeError, ValueError):
            return web.json_response({'error': 'invalid report_id'}, status=400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        note = (body or {}).get('note') or None

        def _run():
            with self.db._connect() as conn:
                conn.execute(
                    "UPDATE user_failure_reports "
                    "SET acked_at = CURRENT_TIMESTAMP, ack_note = ? "
                    "WHERE id = ?",
                    (note, report_id),
                )
                conn.commit()
        await asyncio.to_thread(_run)
        try:
            self.db.log_admin_action(
                str(tg_user.get('id')), 'failure_report_ack',
                str(report_id), f"note={note or ''}",
            )
        except Exception:
            pass
        return web.json_response({'ok': True})

    async def handle_admin_geo_points(self, request: web.Request) -> web.Response:
        """Return point sources for the Signals map.

        Three layers, all clamped to ``hours`` lookback:

        * ``reports`` — open user_failure_reports with lat/lon. These
          are the red pins the operator triages.
        * ``fetches`` — recent sub_fetches rows, grouped by approx
          (lat, lon) so a hot city collapses to one bubble whose size
          encodes the request count.
        * ``users`` — active subscriber positions (users.last_lat/lon)
          ungrouped, so the operator can see who lives where regardless
          of whether they've refreshed lately.

        Rows without lat/lon are dropped silently — the map has no use
        for them. The dashboard heatmap (no map needed) shows them.
        """
        if not self._validate_admin(request):
            return web.json_response({'error': 'Unauthorized'}, status=401)
        try:
            hours = max(1, min(720, int(request.query.get('hours', '168'))))
        except (TypeError, ValueError):
            hours = 168
        from datetime import datetime as _dt, timedelta as _td
        cutoff = (_dt.utcnow() - _td(hours=hours)).isoformat(sep=' ')

        def _run():
            with self.db._connect() as conn:
                reports = conn.execute(
                    "SELECT ufr.id, ufr.ts, ufr.country, ufr.asn, ufr.city, "
                    "       ufr.lat, ufr.lon, ufr.acked_at, "
                    "       u.username, u.chat_id, u.contact_email "
                    "FROM user_failure_reports ufr "
                    "LEFT JOIN users u ON u.chat_id = ufr.chat_id "
                    "WHERE ufr.ts >= ? "
                    "  AND ufr.lat IS NOT NULL AND ufr.lon IS NOT NULL "
                    "ORDER BY ufr.id DESC LIMIT 500",
                    (cutoff,),
                ).fetchall()
                # Coarse grid (~0.5° ≈ 50km) to merge many fetches from
                # one city into a single bubble. Keeps the map readable
                # when one operator has hundreds of refreshes.
                fetches = conn.execute(
                    "SELECT country, asn, city, "
                    "       ROUND(lat * 2) / 2.0 AS glat, "
                    "       ROUND(lon * 2) / 2.0 AS glon, "
                    "       COUNT(*) AS n "
                    "FROM sub_fetches "
                    "WHERE ts >= ? "
                    "  AND lat IS NOT NULL AND lon IS NOT NULL "
                    "GROUP BY country, asn, city, glat, glon "
                    "ORDER BY n DESC LIMIT 500",
                    (cutoff,),
                ).fetchall()
                users = conn.execute(
                    "SELECT chat_id, username, last_country, last_asn, "
                    "       last_city, last_lat, last_lon, status, "
                    "       contact_email "
                    "FROM users "
                    "WHERE status IN ('demo', 'paid', 'support_topic') "
                    "  AND last_lat IS NOT NULL AND last_lon IS NOT NULL",
                ).fetchall()
            return reports, fetches, users

        reports, fetches, users = await asyncio.to_thread(_run)
        return web.json_response({
            'hours': hours,
            'reports': [
                {
                    'id': r[0], 'ts': r[1],
                    'country': r[2], 'asn': r[3], 'city': r[4],
                    'lat': r[5], 'lon': r[6],
                    'acked': r[7] is not None,
                    'username': r[8], 'chat_id': r[9],
                    'contact_email': r[10],
                } for r in reports
            ],
            'fetches': [
                {
                    'country': r[0], 'asn': r[1], 'city': r[2],
                    'lat': r[3], 'lon': r[4], 'count': r[5],
                } for r in fetches
            ],
            'users': [
                {
                    'chat_id': r[0], 'username': r[1],
                    'country': r[2], 'asn': r[3], 'city': r[4],
                    'lat': r[5], 'lon': r[6], 'status': r[7],
                    'contact_email': r[8],
                } for r in users
            ],
        })

    async def handle_user_action(self, request: web.Request) -> web.Response:
        """Handle admin action on a user (approve/reject/ban/unban)."""
        # Auth check — the same credentials as a GET (_dashboard_credentials)
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp
        
        target_chat_id = request.match_info['chat_id']
        admin_id = str(tg_user.get('id'))
        
        # Parse action from body
        try:
            body = await request.json()
            action = body.get('action', '')
        except Exception:
            return web.json_response(
                {'error': 'Invalid JSON body'}, status=400
            )
        
        valid_actions = set(ACTION_STATE_MAP) | SPECIAL_ACTIONS
        if action not in valid_actions:
            return web.json_response(
                {'error': f'Unknown action: {action}. Valid: {sorted(valid_actions)}'},
                status=400
            )

        # Get target user
        user = await asyncio.to_thread(self.db.get_user, target_chat_id)
        if not user:
            return web.json_response(
                {'error': f'User {target_chat_id} not found'}, status=404
            )

        if action in ACTION_STATE_MAP:
            target_state = ACTION_STATE_MAP[action]
            success = await asyncio.to_thread(
                self.state_machine.transition, target_chat_id, target_state
            )
            if not success:
                return web.json_response({
                    'error': f'Invalid transition: {user.status} → {target_state.value}'
                }, status=400)
        elif action == 'reset':
            # `reset` bypasses transition rules (set_state) and clears uuid/email/
            # platform/reject_count. Mirrors the /reset admin command.
            # Revoke FIRST (same order as the Telegram commands): the helper
            # needs the email to talk to x-ui, and it save_user()s the full
            # stale row — run after set_state and it would roll the new
            # status back for keyed users.
            await asyncio.to_thread(
                revoke_user_key, user,
                self.bot.services.get('xui') if self.bot else None,
                self.db,
            )
            await asyncio.to_thread(
                self.state_machine.set_state, target_chat_id, UserState.NEW
            )
            # Full reset (also clears platform + reject_count)
            await asyncio.to_thread(self.db.reset_user_data, target_chat_id)
        elif action == 'grant_paid':
            # Full paid grant, same semantics as /approve_payment and a
            # Stars payment: validity-checked transition, subscriptions
            # audit row, then the shared grant (status/quota floor/
            # subscription_expiry + panel expiry/enable/quota sync).
            # 30 days from the paid-until date while it is still ahead,
            # in UTC (billing.extended_paid_until, as the other two count).
            from bot.services.billing import extended_paid_until, grant_paid_access
            success = await asyncio.to_thread(
                self.state_machine.transition, target_chat_id, UserState.PAID
            )
            if not success:
                return web.json_response({
                    'error': f'Invalid transition: {user.status} → paid'
                }, status=400)
            paid_until = extended_paid_until(user, 30)
            await asyncio.to_thread(
                self.db.create_subscription, target_chat_id,
                plan_type='monthly', end_date=paid_until.isoformat(),
            )
            xui = self.bot.services.get('xui') if self.bot else None
            grant = await asyncio.to_thread(
                grant_paid_access,
                self.db, self.config, xui, target_chat_id, paid_until,
                plan_type='monthly',
            )
            if grant.get('panel_ok') is False:
                logger.warning(
                    f"grant_paid: panel sync failed for {target_chat_id}"
                )
        elif action == 'grant_100gb':
            # No state transition — just bump quota and propagate to x-ui.
            current = (user.quota_gb or 5.0)
            user.quota_gb = current + 100.0
            await asyncio.to_thread(self.db.save_user, user)
            xui = self.bot.services.get('xui') if self.bot else None
            if xui and user.email:
                try:
                    # In-place update — add_client on an existing email
                    # deletes + re-adds the client, wiping its traffic.
                    await asyncio.to_thread(
                        xui.sync_client_settings_sync,
                        user.email,
                        {'totalGB': int(user.quota_gb * BYTES_PER_GB)},
                    )
                except Exception as e:
                    logger.warning(f"grant_100gb: x-ui update failed for {target_chat_id}: {e}")
        elif action == 'set_limit_ip':
            # Parse "value" from the request body — set limit_ip on the
            # bot user AND push the new limitIp into the x-ui client so
            # Xray actually enforces it on the next reload. The reload
            # itself happens inside sync_client_settings_sync via the
            # xray-reload sidecar.
            try:
                limit = int(body.get('value'))
            except (TypeError, ValueError):
                return web.json_response(
                    {'error': 'set_limit_ip: integer "value" required'}, status=400
                )
            if limit < 0 or limit > 100:
                return web.json_response(
                    {'error': 'set_limit_ip: value out of range 0–100'}, status=400
                )
            user.limit_ip = limit
            await asyncio.to_thread(self.db.save_user, user)
            xui = self.bot.services.get('xui') if self.bot else None
            if xui and user.email:
                try:
                    await asyncio.to_thread(
                        xui.sync_client_settings_sync,
                        user.email, {'limitIp': limit},
                    )
                except Exception as e:
                    logger.warning(f"set_limit_ip: x-ui update failed for {target_chat_id}: {e}")
        elif action == 'set_quota':
            # Replace (not add) quota_gb. Mirrors /quota admin command.
            try:
                gb = float(body.get('value'))
            except (TypeError, ValueError):
                return web.json_response(
                    {'error': 'set_quota: numeric "value" (GB) required'}, status=400
                )
            if gb < 0 or gb > 100000:
                return web.json_response(
                    {'error': 'set_quota: value out of range 0–100000'}, status=400
                )
            user.quota_gb = gb
            await asyncio.to_thread(self.db.save_user, user)
            xui = self.bot.services.get('xui') if self.bot else None
            if xui and user.email:
                try:
                    await asyncio.to_thread(
                        xui.sync_client_settings_sync,
                        user.email, {'totalGB': int(gb * BYTES_PER_GB)},
                    )
                except Exception as e:
                    logger.warning(f"set_quota: x-ui update failed for {target_chat_id}: {e}")
        elif action == 'set_expire':
            # value = YYYY-MM-DD string. Stores end-of-day ISO in both
            # users.subscription_expiry and any active subscriptions row.
            from datetime import datetime, timedelta
            raw = (body.get('value') or '').strip()
            try:
                dt = datetime.strptime(raw, '%Y-%m-%d')
            except ValueError:
                return web.json_response(
                    {'error': 'set_expire: "value" must be YYYY-MM-DD'}, status=400
                )
            end_of_day = dt + timedelta(hours=23, minutes=59)
            new_expiry = end_of_day.isoformat()
            user.subscription_expiry = new_expiry
            await asyncio.to_thread(self.db.save_user, user)
            try:
                with self.db._connect() as conn:
                    conn.execute(
                        "UPDATE subscriptions SET expires_at = ? "
                        "WHERE chat_id = ? AND is_active = 1",
                        (new_expiry, str(target_chat_id)),
                    )
            except Exception as e:
                logger.warning(f"set_expire: subscriptions update failed: {e}")
            # Mirror the date into the panel client — otherwise 3x-ui
            # keeps the old expiryTime and disables the key while the
            # bot still considers the user paid (bit every paid user
            # when their July grant lapsed).
            xui = self.bot.services.get('xui') if self.bot else None
            if xui and user.email:
                try:
                    ok = await asyncio.to_thread(
                        xui.sync_client_settings_sync,
                        user.email,
                        {'expiryTime': int(end_of_day.timestamp() * 1000),
                         'enable': True},
                    )
                    if not ok:
                        logger.warning(
                            f"set_expire: x-ui update returned False "
                            f"for {target_chat_id}"
                        )
                except Exception as e:
                    logger.warning(
                        f"set_expire: x-ui update failed for {target_chat_id}: {e}"
                    )

        # Post-action side effects (notifications, revoke side-effect for ACTION_STATE_MAP entries)
        await self._execute_action_side_effects(
            action, target_chat_id, user, admin_id
        )
        
        # Log admin action
        try:
            await asyncio.to_thread(
                self.db.log_admin_action,
                admin_id, f'webapp_{action}', target_chat_id
            )
        except Exception as e:
            logger.warning(f"Failed to log admin action: {e}")
        
        # Return updated user
        updated_user = await asyncio.to_thread(
            self.db.get_user, target_chat_id
        )

        # Push the change to every connected WS client so the
        # dashboard re-renders the affected row without waiting for
        # the next 5s poll.
        await self._broadcast_ws('user_update', {
            'chat_id': updated_user.chat_id,
            'username': updated_user.username,
            'contact_email': _contact_email(updated_user),
            'status': updated_user.status,
            'action': action,
        })

        return web.json_response({
            'success': True,
            'action': action,
            'user': {
                'chat_id': updated_user.chat_id,
                'username': updated_user.username,
                'contact_email': _contact_email(updated_user),
                'status': updated_user.status,
            }
        })

    async def _execute_action_side_effects(
        self, action: str, chat_id: str, user, admin_id: str
    ) -> None:
        """Execute side effects after action (notifications, etc.)."""
        if not self.notification_service:
            logger.warning(
                "NotificationService not available, skipping notifications"
            )
            return
        
        try:
            # Re-fetch: the caller's `user` snapshot predates the state
            # transition, and save_user() writes the FULL row — so any
            # save below with the stale object silently rolls the new
            # status back (reject stayed pending_demo; ban/unban reverted
            # for keyed users; caught 2026-08-30 by the button E2E pass).
            fresh = await asyncio.to_thread(self.db.get_user, chat_id)
            if fresh:
                user = fresh

            if action == 'approve':
                # The key right away when the device came with the request,
                # otherwise the device row (AGENTS.md §72), as the admin's
                # button and /approve do. Without the bot (a bare test
                # server) only the device row.
                if self.bot is not None:
                    from bot.handlers.callbacks.user import proceed_after_approval
                    await asyncio.to_thread(
                        proceed_after_approval, self.bot, self.db, self.config,
                        chat_id, user.lang
                    )
                else:
                    await asyncio.to_thread(
                        self.notification_service.notify_approved,
                        chat_id, user.lang
                    )
            elif action == 'reject':
                # Increment reject counter
                user.reject_count = (user.reject_count or 0) + 1
                await asyncio.to_thread(self.db.save_user, user)

                # Revoke active key + clear uuid/email so the user can't
                # /mykey their old key back. Same fix applied to /reject
                # command and Reject callback — see services/user_lifecycle.py.
                await asyncio.to_thread(
                    revoke_user_key, user,
                    self.bot.services.get('xui') if self.bot else None,
                    self.db,
                )

                # The same reason as the «❌ Reject» button and /reject,
                # in the user's language.
                from bot.services.admin_notifications import reject_reason
                await asyncio.to_thread(
                    self.notification_service.notify_rejected,
                    chat_id, reject_reason(user), user.lang
                )
            elif action == 'ban':
                # Same as /ban command — kill the x-ui client so the ban
                # is enforceable end-to-end.
                await asyncio.to_thread(
                    revoke_user_key, user,
                    self.bot.services.get('xui') if self.bot else None,
                    self.db,
                )
                await asyncio.to_thread(
                    self.notification_service.notify_banned,
                    chat_id, user.lang
                )
            elif action == 'unban':
                # Unban → NEW: strip any leftover uuid/email so the user
                # must go through approval again instead of re-using a
                # stale config (mirrors the /unban command fix).
                if user.uuid or user.email:
                    user.uuid = None
                    user.email = None
                    await asyncio.to_thread(self.db.save_user, user)
                await asyncio.to_thread(
                    self.notification_service.notify_welcome,
                    chat_id, user.lang
                )
            elif action == 'revoke':
                # Revoke from dashboard — same as the Telegram Revoke callback:
                # kill the x-ui client AND notify the user.
                await asyncio.to_thread(
                    revoke_user_key, user,
                    self.bot.services.get('xui') if self.bot else None,
                    self.db,
                )
                await asyncio.to_thread(
                    self.notification_service.notify_rejected,
                    chat_id, "Access revoked by administrator", user.lang,
                )
            elif action == 'reset':
                # State and DB cleanup were already done in handle_user_action.
                # Here we just let the user know.
                if user.lang == 'ru':
                    msg = "⚠️ Ваше одобрение сброшено. Нажмите /start чтобы подать новую заявку."
                else:
                    msg = "⚠️ Your approval was reset. Press /start to submit a new request."
                self.bot.send_message(chat_id=chat_id, text=msg)
            elif action == 'grant_100gb':
                # No state change, just notify the user about the new quota.
                if user.lang == 'ru':
                    msg = f"🎁 Администратор увеличил ваш лимит до {user.quota_gb:.0f} ГБ."
                else:
                    msg = f"🎁 Admin raised your quota to {user.quota_gb:.0f} GB."
                self.bot.send_message(chat_id=chat_id, text=msg)
            elif action == 'grant_paid':
                # Billing already happened in handle_user_action — here
                # only the notice. Routed via _deliver_user_notice so
                # ext_* (email-only) users get it by mail instead of a
                # send_message that throws on a non-Telegram chat_id.
                if user.lang == 'ru':
                    # No Turbo here: it has been off since 2026-09-21 (§76).
                    msg = (
                        "⭐ Вам выдан полный доступ!\n\n"
                        "Теперь доступны все протоколы и резервный сервер "
                        "в Германии. Обновите подписку в приложении, чтобы "
                        "изменения подтянулись."
                    )
                else:
                    msg = (
                        "⭐ You've been upgraded to full access!\n\n"
                        "All protocols and the DE backup server are now "
                        "available. Refresh your subscription in the app to "
                        "pick up the changes."
                    )
                await asyncio.to_thread(
                    self.notification_service._deliver_user_notice,
                    chat_id, msg, 'NekoVPN — полный доступ',
                )
        except Exception as e:
            logger.error(
                f"Failed to send notification for {action} "
                f"on user {chat_id}: {e}"
            )

    # ==================== Admin — Broadcast ====================

    # Statuses that can receive a broadcast message. New/pending/rejected/banned
    # users are excluded — they don't have an active relationship with the bot.
    _BROADCAST_AUDIENCES = {
        'active': ('demo', 'paid', 'support_topic'),
        'demo': ('demo',),
        'all_known': ('demo', 'paid', 'support_topic', 'platform_select', 'pending_demo'),
    }

    async def handle_broadcast(self, request: web.Request) -> web.Response:
        """Preview or send a broadcast message.

        Body: {"text": "...", "confirm": bool, "audience": "active"|"demo"|"all_known"}
        - confirm=false → returns a recipient count and a sample of usernames
        - confirm=true  → sends the message to the audience, returns sent/failed counts
        """
        tg_user, error_resp = self._validate_admin_with_rate_limit(request)
        if error_resp is not None:
            return error_resp

        try:
            body = await request.json()
        except Exception:
            return web.json_response({'error': 'Invalid JSON body'}, status=400)

        text = (body.get('text') or '').strip()
        confirm = bool(body.get('confirm', False))
        audience = body.get('audience', 'active')

        if not text:
            return web.json_response({'error': 'text is required'}, status=400)
        if audience not in self._BROADCAST_AUDIENCES:
            return web.json_response(
                {'error': f'unknown audience: {audience}. '
                          f'Valid: {sorted(self._BROADCAST_AUDIENCES)}'},
                status=400,
            )

        allowed_statuses = self._BROADCAST_AUDIENCES[audience]
        all_users = await asyncio.to_thread(self.db.get_all_users) or []
        recipients = [u for u in all_users if u.status in allowed_statuses]

        if not confirm:
            sample = [
                user_label(u, html=False) for u in recipients[:10]
            ]
            return web.json_response({
                'preview': True,
                'audience': audience,
                'recipients_count': len(recipients),
                'sample': sample,
                'text': text,
            })

        # Actually send. Do it in a worker thread because send_message is sync
        # and we don't want to block the aiohttp event loop for N×latency seconds.
        admin_id = str(tg_user.get('id'))
        result = await asyncio.to_thread(self._broadcast_send, recipients, text)

        try:
            await asyncio.to_thread(
                self.db.log_admin_action,
                admin_id, f'webapp_broadcast_{audience}', f"sent={result['sent']}"
            )
        except Exception as e:
            logger.warning(f"Failed to log broadcast: {e}")

        return web.json_response({
            'preview': False,
            'audience': audience,
            **result,
        })

    def _broadcast_send(self, recipients, text: str) -> dict:
        """Synchronous core of broadcast send. Called via asyncio.to_thread."""
        import time
        sent = 0
        failed = 0
        failed_chat_ids = []
        for u in recipients:
            try:
                ok = self.bot.send_message(
                    chat_id=str(u.chat_id),
                    text=text,
                    parse_mode='HTML',
                )
                if ok:
                    sent += 1
                else:
                    failed += 1
                    failed_chat_ids.append(u.chat_id)
            except Exception as e:
                failed += 1
                failed_chat_ids.append(u.chat_id)
                logger.warning(f"Broadcast: failed to send to {u.chat_id}: {e}")
            time.sleep(0.05)  # ~20 msg/s — well under Telegram's 30 msg/s cap
        return {'sent': sent, 'failed': failed, 'failed_chat_ids': failed_chat_ids[:20]}

    # ==================== Server Lifecycle ====================

    async def start_sites(self, runner, host: str = '0.0.0.0', port: int = 8080,
                          tls=None) -> list:
        """Start the plain listener and, with ``tls`` = ``(port, context)``,
        the HTTPS one exit uses across the hop (AGENTS.md §53): the same
        app, so the same routes, and ``request.remote`` is the caller's
        address on both. A TLS listener that fails to start is logged and
        left off; the plain one and the bot keep running."""
        site = web.TCPSite(runner, host, port)
        await site.start()
        sites = [site]
        logger.info(f"Web server started on http://{host}:{port}")
        if tls:
            tls_port, context = tls
            tls_site = web.TCPSite(runner, host, tls_port, ssl_context=context)
            try:
                await tls_site.start()
            except OSError as e:
                logger.error(f"hop TLS: the HTTPS listener on :{tls_port} did not start: {e}")
            else:
                sites.append(tls_site)
                logger.info(f"hop TLS: listening on https://{host}:{tls_port}")
        return sites

    def make_runner(self) -> web.AppRunner:
        """The runner the bot serves this app with: its access log leaves
        out the credentials URLs carry (bot/utils/access_log.py)."""
        return web.AppRunner(self.app, access_log_class=RedactingAccessLogger)

    def run_in_thread(self, port: int = 8080):
        """Run the web server in a separate thread."""
        def _run():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            runner = self.make_runner()
            loop.run_until_complete(runner.setup())
            from bot.services import hop_tls
            loop.run_until_complete(self.start_sites(
                runner, '0.0.0.0', port, hop_tls.listener(self.config)))
            loop.run_forever()
            
        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        return thread
