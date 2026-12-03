"""Unified X-UI Service - HTTP API first with DB fallback.

This service provides a unified interface for X-UI operations,
using HTTP API as primary method with direct DB access as fallback.
"""

import logging
import asyncio
import concurrent.futures
import json
import os
from typing import Optional, Dict, Any, List

from bot.config import Settings
from bot.config.constants import DEFAULT_FLOW
from bot.services.xui_api.client import XUIAPIClient, XUIClientConfig
from bot.services.xui_db import XUIDatabase
from bot.utils.log_redaction import redact_email

logger = logging.getLogger(__name__)


class XUIService:
    """Unified service for X-UI operations.
    
    Priority:
    1. HTTP API (works across containers)
    2. Direct DB access (fallback, requires shared volume)
    
    Usage (new):
        xui = XUIService(config)
        traffic = await xui.get_client_traffic("user@example.com")
    
    Usage (legacy backward compatible):
        xui = XUIService(db_path='/path/to/x-ui.db', api_config={...})
    """
    
    # ThreadPoolExecutor for running async coroutines from sync context
    # This avoids 'This event loop is already running' when called from async code
    _executor = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='xui_sync')
    
    def __init__(self, config: Settings = None, *, db_path: str = None, api_config: Dict[str, Any] = None):
        """Initialize X-UI service.
        
        Supports two calling conventions:
        1. New: XUIService(config) - preferred
        2. Legacy: XUIService(db_path=..., api_config=...) - backward compatible
        
        Args:
            config: Application settings with XUI_API_URL and XUI_DB_PATH (new style)
            db_path: Direct DB path (legacy style)
            api_config: Dict with base_url, username, password (legacy style)
        """
        self.config = config
        self.api: Optional[XUIAPIClient] = None
        self.db: Optional[XUIDatabase] = None
        
        # Determine configuration source (new style vs legacy)
        if config is not None:
            # New style with Settings object
            self._init_from_settings(config)
        else:
            # Legacy style with individual parameters
            self._init_legacy(db_path, api_config)
    
    def _run_sync(self, coro):
        """Run async coroutine from sync context safely.

        If called from async context, runs in a separate thread to avoid
        'This event loop is already running' error. Either way the call
        runs in an event loop of its own, which ends with the call; the
        panel session the call opens is closed before that
        (``_closing_session``).

        Args:
            coro: Async coroutine to run

        Returns:
            Coroutine result
        """
        coro = self._closing_session(coro)
        try:
            loop = asyncio.get_running_loop()
            # Async context: must run in a separate thread
            return self._executor.submit(asyncio.run, coro).result(timeout=30)
        except RuntimeError:
            # Sync context: safe to use asyncio.run directly
            return asyncio.run(coro)

    async def _closing_session(self, coro):
        """Await ``coro``, then close the panel session it opened in this
        loop.

        That session can serve no later call: the next one runs in a loop
        of its own, opens its own session and logs in again, as it always
        has. Left open, it was reported by aiohttp once the service was
        freed: «Unclosed client session» and «Unclosed connector», ERROR
        on the asyncio logger. On entry the traffic mirror printed that
        pair on every run, every 10 minutes, until this close was added
        (2026-12-03).

        A session of another loop is left alone: a service shared with
        the web server may be using it there. A failed close does not
        change the call's result.
        """
        try:
            return await coro
        finally:
            session = getattr(self.api, 'session', None)
            if getattr(session, '_loop', None) is asyncio.get_running_loop():
                try:
                    await session.close()
                except Exception as e:
                    logger.warning(f"X-UI API session close failed: {e}")

    def _init_from_settings(self, config: Settings):
        """Initialize from Settings object (new style)."""
        # HTTP API client (primary)
        if config.XUI_API_URL:
            api_config = XUIClientConfig(
                base_url=config.XUI_API_URL,
                username=getattr(config, 'XUI_USERNAME', 'admin'),
                password=getattr(config, 'XUI_PASSWORD', 'admin'),
                base_path=getattr(config, 'XUI_BASE_PATH', '/this_is_fine'),
                api_path=getattr(config, 'XUI_API_PATH', '/this_is_fine/panel/api/inbounds')
            )
            self.api = XUIAPIClient(api_config)
            logger.info(f"X-UI HTTP API configured: {config.XUI_API_URL}")
        
        # DB fallback (only if file exists)
        if config.XUI_DB_PATH:
            import os
            if os.path.exists(config.XUI_DB_PATH):
                self.db = XUIDatabase(config.XUI_DB_PATH)
                logger.info(f"X-UI DB configured: {config.XUI_DB_PATH}")
                if not self._validate_db_path(config.XUI_DB_PATH):
                    # Not a real x-ui database (e.g. an empty SQLite stub
                    # accidentally created by a stray connect on the
                    # sentinel path). Keeping db set would route every
                    # db-first method into a dead end — the exact bug
                    # that silently broke client removal on entry.
                    self.db = None
                    logger.warning(
                        f"Disabling DB mode: {config.XUI_DB_PATH} is not an "
                        "x-ui database. Falling back to API-only mode."
                    )
            else:
                logger.warning(
                    f"X-UI DB not found at {config.XUI_DB_PATH}. "
                    "Falling back to API-only mode. "
                    "For DB access, ensure shared volume is mounted."
                )
    
    def _validate_db_path(self, db_path: str) -> bool:
        """Validate that configured DB path points to a real X-UI database.

        Prevents the silent failure where bot writes to a stale bind mount
        while the 3x-ui container reads from its Docker volume.

        Returns False only when the file is definitely not an x-ui
        database (no ``inbounds`` table) — the caller then disables DB
        mode entirely. Softer anomalies (no VLESS inbound, mount
        mismatch) are logged but keep DB mode on.
        """
        try:
            import sqlite3
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                c = conn.cursor()
                # Check for inbounds table and at least one VLESS inbound
                c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inbounds'")
                if not c.fetchone():
                    logger.error(
                        f"CRITICAL: {db_path} does not contain an 'inbounds' table. "
                        "This is likely NOT the X-UI database the container uses. "
                        "Check XUI_DB_PATH env variable."
                    )
                    return False
                c.execute("SELECT 1 FROM inbounds WHERE protocol = 'vless' LIMIT 1")
                if not c.fetchone():
                    logger.error(
                        f"CRITICAL: {db_path} has no VLESS inbound. "
                        "X-UI may be using a different database file."
                    )
                    return True
            finally:
                conn.close()
        except Exception as e:
            logger.error(f"Failed to validate X-UI DB path {db_path}: {e}")
            return True
        
        # Cross-check against Docker volume if possible (only when docker CLI is available).
        # When the bot itself runs inside a container without docker-socket access, skip silently.
        import shutil
        if shutil.which("docker"):
            try:
                import subprocess
                result = subprocess.run(
                    ['docker', 'inspect', getattr(self.config, 'XUI_CONTAINER_NAME', '3x-ui'),
                     '--format', '{{range .Mounts}}{{if eq .Destination "/etc/x-ui"}}{{println .Source}}{{end}}{{end}}'],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    volume_source = result.stdout.strip()
                    expected_path = f"{volume_source}/x-ui.db"
                    if volume_source and db_path != expected_path:
                        logger.error(
                            f"CRITICAL: Configured XUI_DB_PATH ({db_path}) does not match "
                            f"the 3x-ui Docker volume mount ({expected_path}). "
                            "The bot and X-UI container will see DIFFERENT databases. "
                            "Set XUI_DB_PATH={expected_path} to fix this."
                        )
            except Exception:
                pass  # Docker call failed; non-fatal.
        return True
    
    def _init_legacy(self, db_path: Optional[str], api_config: Optional[Dict[str, Any]]):
        """Initialize from legacy parameters (backward compatibility)."""
        # HTTP API client
        if api_config and api_config.get('base_url'):
            cfg = XUIClientConfig(
                base_url=api_config['base_url'],
                username=api_config.get('username', 'admin'),
                password=api_config.get('password', 'admin'),
                base_path=api_config.get('base_path', '/this_is_fine'),
                api_path=api_config.get('api_path', '/this_is_fine/panel/api/inbounds')
            )
            self.api = XUIAPIClient(cfg)
            logger.info(f"X-UI HTTP API configured (legacy): {api_config['base_url']}")
        
        # DB
        if db_path:
            try:
                self.db = XUIDatabase(db_path)
                logger.info(f"X-UI DB configured (legacy): {db_path}")
            except Exception as e:
                logger.warning(f"Failed to initialize DB (legacy): {e}")
    
    async def get_client_traffic(self, email: str) -> Optional[Dict]:
        """Get traffic statistics for a client.
        
        Args:
            email: Client email address
            
        Returns:
            Dict with upload/download/total or None if not found
        """
        # Try API first
        if self.api:
            try:
                result = await self.api.get_client_traffic(email)
                if result:
                    return {
                        'upload': result.get('up', 0),
                        'download': result.get('down', 0),
                        'total': result.get('total', 0),
                        # Panel-side state, used by the hy2 auth quota
                        # gate: enable flips off when the depletion job
                        # cuts the client.
                        'enable': result.get('enable', True),
                        'expiry_time': result.get('expiry_time', 0),
                    }
            except Exception as e:
                logger.warning(f"API traffic fetch failed for {redact_email(email)}: {e}")
        
        # Fallback to DB
        if self.db:
            return self.db.get_client_traffic(email)
        
        return None
    
    async def get_inbound_settings(self, inbound_id: int = None) -> Optional[Dict]:
        """Get inbound settings by ID or auto-detect VLESS inbound.
        
        Args:
            inbound_id: Inbound ID (if None, auto-detects first VLESS inbound)
            
        Returns:
            Dict with settings including 'clients' list
        """
        # Try API first
        if self.api:
            try:
                if inbound_id is not None:
                    result = await self.api.get_inbound(inbound_id)
                else:
                    # Auto-detect: get first VLESS inbound from list
                    inbounds = await self.api.get_inbounds()
                    vless_inbound = None
                    for inbound in inbounds:
                        if inbound.get('protocol') == 'vless':
                            vless_inbound = inbound
                            break
                    result = vless_inbound
                
                if result:
                    return result
            except Exception as e:
                logger.warning(f"API get_inbound failed for {inbound_id}: {e}")
        
        # Fallback to DB
        if self.db:
            return self.db.get_inbound_settings(inbound_id)
        
        return None
    
    def get_all_traffic(self) -> Dict[str, Dict]:
        """Get traffic for all clients (synchronous).

        DB is used when available (one query); API mode fetches the
        inbound list once and reads every clientStats row from it —
        same shape either way: {email: {upload, download, total}}.

        Returns:
            Dict mapping email to traffic stats
        """
        # DB is faster for bulk operations
        if self.db:
            return self.db.get_all_client_traffic()

        if self.api:
            try:
                stats = self._run_sync(self.api.get_all_clients_stats())
                return {
                    email: {
                        'upload': t.get('up', 0),
                        'download': t.get('down', 0),
                        'total': t.get('total', 0),
                    }
                    for email, t in (stats or {}).items()
                }
            except Exception as e:
                logger.warning(f"API get_all_traffic failed: {e}")
                return {}

        logger.warning("Cannot get_all_traffic: neither DB nor API available")
        return {}
    
    def get_client_traffic_sync(self, email: str) -> Optional[Dict]:
        """Get traffic statistics for a client (synchronous wrapper).
        
        DEPRECATED: Use await get_client_traffic() instead.
        This method is kept for backward compatibility only.
        
        Args:
            email: Client email address
            
        Returns:
            Dict with upload/download/total or None if not found
        """
        import warnings
        warnings.warn(
            "get_client_traffic_sync is deprecated, use await get_client_traffic()",
            DeprecationWarning,
            stacklevel=2
        )
        return self._run_sync(self.get_client_traffic(email))
    
    def get_inbound_settings_sync(self, inbound_id: int = None) -> Optional[Dict]:
        """Get inbound settings (synchronous wrapper).
        
        DEPRECATED: Use await get_inbound_settings() instead.
        This method is kept for backward compatibility only.
        
        Args:
            inbound_id: Inbound ID (if None, auto-detects first VLESS inbound)
            
        Returns:
            Dict with settings including 'clients' list
        """
        import warnings
        warnings.warn(
            "get_inbound_settings_sync is deprecated, use await get_inbound_settings()",
            DeprecationWarning,
            stacklevel=2
        )
        return self._run_sync(self.get_inbound_settings(inbound_id))
    
    def get_client_sync(self, email: str) -> Optional[Dict]:
        """Get client information (synchronous wrapper).
        
        DEPRECATED: Use await get_client() instead.
        This method is kept for backward compatibility only.
        
        Args:
            email: Client email
            
        Returns:
            Client dict or None
        """
        import warnings
        warnings.warn(
            "get_client_sync is deprecated, use await get_client()",
            DeprecationWarning,
            stacklevel=2
        )
        return self._run_sync(self.get_client(email))
    
    async def update_client_traffic(self, email: str, upload: int, download: int) -> bool:
        """Update traffic for a client.
        
        Args:
            email: Client email
            upload: Upload bytes
            download: Download bytes
            
        Returns:
            True if successful
        """
        # The fork's HTTP API has no set-counters endpoint (only
        # resets), so this is DB-only; the hasattr guard keeps a future
        # client implementation pluggable without touching this code.
        if self.api and hasattr(self.api, 'update_client_traffic'):
            try:
                success = await self.api.update_client_traffic(email, upload, download)
                if success:
                    return True
            except Exception as e:
                logger.warning(f"API update failed for {redact_email(email)}: {e}")

        # Fallback to DB
        if self.db:
            return self.db.update_client_traffic(email, upload, download)

        return False
    
    async def reset_client_traffic(self, email: str) -> bool:
        """Reset traffic counters for a client.
        
        Args:
            email: Client email
            
        Returns:
            True if successful
        """
        # Try API first
        if self.api:
            try:
                success = await self.api.reset_client_traffic(email)
                if success:
                    return True
            except Exception as e:
                logger.warning(f"API reset failed for {redact_email(email)}: {e}")
        
        # Fallback to DB
        if self.db:
            return self.db.reset_client_traffic(email)
        
        return False
    
    def reset_client_traffic_sync(self, email: str) -> bool:
        """Sync wrapper over reset_client_traffic for scheduler jobs."""
        try:
            return bool(self._run_sync(self.reset_client_traffic(email)))
        except Exception as e:
            logger.error(f"reset_client_traffic_sync failed for "
                         f"{redact_email(email)}: {e}")
            return False

    async def get_client(self, email: str) -> Optional[Dict]:
        """Get client information.
        
        Args:
            email: Client email
            
        Returns:
            Client dict or None
        """
        # API path: read the full classic record out of the inbound
        # settings (same SS-first lookup the update helpers use). The
        # API client has no dedicated get_client endpoint.
        if self.api:
            try:
                iid = await self._resolve_inbound_id_async()
                if iid is not None:
                    inbound_ids = self._client_inbound_ids(iid)
                    ss_id = int(getattr(self.config, 'SS_INBOUND_ID', 0) or 0)
                    lookup_order = ([ss_id] if ss_id else []) + [
                        i for i in inbound_ids if i != ss_id
                    ]
                    for candidate in lookup_order:
                        inbound = await self.api.get_inbound(candidate)
                        client = self._find_client_by_email(inbound, email)
                        if client:
                            return client
            except Exception as e:
                logger.warning(f"API get_client failed for {redact_email(email)}: {e}")

        # Fallback to DB
        if self.db:
            return self.db.get_client_by_email(email)

        return None
    
    async def get_online_users(self) -> list:
        """Get list of currently online users.
        
        Returns:
            List of email addresses
        """
        if not self.api:
            logger.warning("API not available for online users check")
            return []
        
        try:
            # Try login first (API requires authentication)
            if hasattr(self.api, 'login') and callable(self.api.login):
                login_success = await self.api.login()
                if not login_success:
                    logger.warning("Failed to login for online users check")
                    return []
            
            # Use get_online_clients method
            if hasattr(self.api, 'get_online_clients'):
                return await self.api.get_online_clients()
            
            logger.warning("API does not support get_online_clients")
            return []
            
        except Exception as e:
            logger.warning(f"API get_online_users failed: {e}")
            return []
    
    # ===== Sync methods for DB operations =====
    
    def add_client_sync(self, client: dict, inbound_id: int = None) -> bool:
        """Add client to X-UI inbound (synchronous DB operation).
        
        Args:
            client: Client config dict with 'id', 'email', etc.
            inbound_id: Optional inbound ID (auto-detected if None)
            
        Returns:
            True if successful
        """
        # Remote/API-only deployment (e.g. bot on the entry node, no shared
        # x-ui.db volume): route the write through 3x-ui's own HTTP API,
        # which applies it to the live xray itself (no local reload needed).
        if not self.db:
            return self._api_add_client_sync(client, inbound_id)

        try:
            settings = self.db.get_inbound_settings(inbound_id)
            if settings is None:
                logger.error(f"Inbound {inbound_id} not found")
                return False

            clients = settings.get('clients', [])
            email = client.get('email')

            # Remove duplicate if exists
            clients = [c for c in clients if c.get('email') != email]
            clients.append(client)
            settings['clients'] = clients
            settings.setdefault('decryption', 'none')
            
            if not self.db.update_inbound_settings(settings, inbound_id):
                return False
            
            # Ensure 3x-ui client_traffics record exists for traffic accounting
            self.db.ensure_client_traffic(
                email=email,
                inbound_id=inbound_id,
                expiry_time=client.get('expiryTime', 0),
                enable=client.get('enable', True)
            )

            # Mirror to the CF-fronted WS inbound (Phase H) so the user's
            # UUID is also valid on the cdn.<domain>:2053 path. Skipped
            # if WS_INBOUND_ID isn't configured, or if we were already
            # writing to it (caller passed it explicitly).
            ws_inbound_id = int(getattr(self.config, 'WS_INBOUND_ID', 0) or 0)
            if ws_inbound_id and ws_inbound_id != inbound_id:
                self._mirror_client_add(client, ws_inbound_id)

            # Nudge Xray to re-read SQLite (graceful, ~zero downtime).
            # Soft failure here is fine — the row is in x-ui.db; the
            # next reload (manual or by another op) will pick it up.
            if not self.reload_xray_sync():
                logger.warning(
                    f"Added client {email} to SQLite but reload sidecar failed; "
                    f"key may not work until next reload."
                )

            logger.info(f"Added client {redact_email(email)} to inbound {inbound_id}")
            return True

        except Exception as e:
            logger.error(f"Failed to add client: {e}")
            return False

    def _mirror_client_add(self, client: dict, ws_inbound_id: int) -> None:
        """Add client to the secondary WS inbound. Soft-fail: if the
        WS inbound is missing or write fails, the Reality path still
        works — user just won't have the CDN fallback until next sync."""
        try:
            settings = self.db.get_inbound_settings(ws_inbound_id)
            if settings is None:
                logger.warning(f"WS inbound {ws_inbound_id} missing — skipping mirror")
                return
            email = client.get('email')
            clients = [c for c in settings.get('clients', []) if c.get('email') != email]
            clients.append(client)
            settings['clients'] = clients
            settings.setdefault('decryption', 'none')
            if not self.db.update_inbound_settings(settings, ws_inbound_id):
                logger.warning(f"WS inbound update failed for {redact_email(email)}")
                return
            self.db.ensure_client_traffic(
                email=email,
                inbound_id=ws_inbound_id,
                expiry_time=client.get('expiryTime', 0),
                enable=client.get('enable', True),
            )
            logger.info(f"Mirrored client {redact_email(email)} to WS inbound {ws_inbound_id}")
        except Exception as e:
            logger.warning(f"WS mirror add soft-failed for {client.get('email')}: {e}")

    def _mirror_client_remove(self, email: str, ws_inbound_id: int) -> None:
        """Remove client from the secondary WS inbound. Soft-fail."""
        try:
            settings = self.db.get_inbound_settings(ws_inbound_id)
            if settings is None:
                return
            clients = [c for c in settings.get('clients', []) if c.get('email') != email]
            settings['clients'] = clients
            settings.setdefault('decryption', 'none')
            self.db.update_inbound_settings(settings, ws_inbound_id)
        except Exception as e:
            logger.warning(f"WS mirror remove soft-failed for {redact_email(email)}: {e}")

    def remove_client_sync(self, email: str, inbound_id: int = None) -> bool:
        """Remove client from X-UI inbound (synchronous DB operation).
        
        Args:
            email: Client email to remove
            inbound_id: Optional inbound ID (auto-detected if None)
            
        Returns:
            True if successful
        """
        # Remote/API-only deployment: delete via 3x-ui's HTTP API.
        if not self.db:
            return self._api_remove_client_sync(email, inbound_id)

        try:
            settings = self.db.get_inbound_settings(inbound_id)
            if settings is None:
                logger.error(f"Inbound {inbound_id} not found")
                return False

            clients = settings.get('clients', [])
            original_count = len(clients)
            clients = [c for c in clients if c.get('email') != email]
            
            if len(clients) == original_count:
                logger.warning(f"Client {redact_email(email)} not found")
                return False

            settings['clients'] = clients
            settings.setdefault('decryption', 'none')
            if not self.db.update_inbound_settings(settings, inbound_id):
                return False

            # Mirror remove to the CF-fronted WS inbound (Phase H).
            ws_inbound_id = int(getattr(self.config, 'WS_INBOUND_ID', 0) or 0)
            if ws_inbound_id and ws_inbound_id != inbound_id:
                self._mirror_client_remove(email, ws_inbound_id)

            if not self.reload_xray_sync():
                logger.warning(
                    f"Removed client {email} from SQLite but reload sidecar "
                    f"failed; the user may still connect until next reload."
                )

            logger.info(f"Removed client {redact_email(email)}")
            return True

        except Exception as e:
            logger.error(f"Failed to remove client: {e}")
            return False

    # ===== API-only client management =====
    # Used when the bot runs on a node without direct x-ui.db access
    # (e.g. the entry node): 3x-ui's own HTTP API owns its DB and applies
    # changes to the live xray, so no shared volume or local reload needed.

    def _api_add_client_sync(self, client: dict, inbound_id: int = None) -> bool:
        if not self.api:
            logger.error("No X-UI DB and no X-UI API configured; cannot add client")
            return False
        try:
            return bool(self._run_sync(self._api_add_client_async(client, inbound_id)))
        except Exception as e:
            logger.error(f"API add_client failed: {e}")
            return False

    def _api_remove_client_sync(self, email: str, inbound_id: int = None) -> bool:
        if not self.api:
            logger.error("No X-UI DB and no X-UI API configured; cannot remove client")
            return False
        try:
            return bool(self._run_sync(self._api_remove_client_async(email, inbound_id)))
        except Exception as e:
            logger.error(f"API remove_client failed: {e}")
            return False

    async def _resolve_inbound_id_async(self, inbound_id: int = None) -> Optional[int]:
        """Primary inbound (VLESS-Reality) the client's UUID lives on.

        Honours the caller's explicit id, else ``INBOUND_ID`` (default 1).
        We deliberately do NOT validate against ``inbounds/list``: the
        v3.4.0 panel omits the primary Reality inbound (id 1) from that
        listing even though clients attach to it fine, so validating would
        wrongly fall back to the barely-used Alt inbound.
        """
        return inbound_id or int(getattr(self.config, 'INBOUND_ID', 0) or 0) or 1

    def _derive_ss_password(self, client_uuid: str) -> Optional[str]:
        """Per-user SS-2022 key = base64(HMAC-SHA256(salt, uuid)[:16]).

        Same deterministic derivation the subscription builder uses, so
        the client stored on the Shadowsocks inbound matches the password
        embedded in the SS link. Returns None if SS isn't configured.
        """
        salt = getattr(self.config, 'SS_USER_SALT', '') or ''
        if not (salt and client_uuid):
            return None
        import base64, hmac, hashlib
        digest = hmac.new(salt.encode(), client_uuid.encode(), hashlib.sha256).digest()[:16]
        return base64.b64encode(digest).decode()

    @staticmethod
    def _find_client_id_by_email(inbound: dict, email: str) -> Optional[str]:
        """Extract a client's UUID from an inbound dict by matching email."""
        if not inbound:
            return None
        raw = inbound.get('settings')
        try:
            settings = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (ValueError, TypeError):
            return None
        for c in settings.get('clients', []):
            if c.get('email') == email:
                return c.get('id')
        return None

    @staticmethod
    def _find_client_by_email(inbound: dict, email: str) -> Optional[dict]:
        """Return a client's whole classic dict from an inbound's settings.

        ``update_client`` rewrites every field it's given, so callers need
        the full current record (password, quota, expiry) to change one
        field without clobbering the rest.
        """
        if not inbound:
            return None
        raw = inbound.get('settings')
        try:
            settings = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (ValueError, TypeError):
            return None
        for c in settings.get('clients', []):
            if c.get('email') == email:
                return dict(c)
        return None

    # Fields that live in exactly ONE inbound's settings JSON:
    # ``flow`` only on the VLESS-Reality inbound, ``password``/``method``
    # only on the Shadowsocks one. ``update_client`` rewrites the client
    # on EVERY inbound from a single body, so a body assembled by reading
    # one inbound silently blanks the others' fields.
    #
    # 2026-09-01: the monthly quota job read 81 clients from the SS
    # inbound (it is first in ``lookup_order`` because it carries the
    # SS-2022 password) and wrote the flow-less body to inbound 1.
    # 80 clients lost ``xtls-rprx-vision`` and port 443 was dead for
    # four days. Every read-modify-write must merge across inbounds.
    PER_INBOUND_FIELDS = ('flow', 'password', 'method')

    async def _read_client_merged_async(
        self, email: str, lookup_order: List[int], primary: int = None
    ) -> Optional[dict]:
        """Assemble one client record from EVERY inbound it lives on.

        The first inbound that has the client provides the base record
        (``lookup_order`` puts Shadowsocks first so the SS-2022 password
        is never missed); the remaining inbounds contribute only the
        per-protocol fields the base record lacks. Returns None when the
        client is on no inbound at all.

        When ``primary`` (the VLESS-Reality inbound) is given and the
        client lives there without a flow, the default is restored.
        Merging alone can only recover a value some inbound still holds
        — after 2026-09-01 it was gone from ALL of them, and a flow-less
        body is refused downstream, which would push the monthly job
        into its ``add_client`` fallback; an add is delete+re-add and
        ZEROES the client's accumulated traffic. A client that is NOT on
        the Reality inbound never gets a flow invented for it.
        """
        if not lookup_order:
            return None
        # First read alone (it also warms the panel session — the
        # client's login has no lock, so a cold burst would log in N
        # times); the rest concurrently. The monthly job does this per
        # client for ~80 clients, and the panel takes ~1 s per inbound
        # read, so sequential reads add minutes to the job for nothing.
        head, tail = lookup_order[0], lookup_order[1:]
        inbounds = [await self.api.get_inbound(head)]
        if tail:
            inbounds.extend(await asyncio.gather(
                *(self.api.get_inbound(i) for i in tail)
            ))
        client = None
        seen_on = []
        for candidate, inbound in zip(lookup_order, inbounds):
            found = self._find_client_by_email(inbound, email)
            if not found:
                continue
            seen_on.append(candidate)
            if client is None:
                client = found
                continue
            for key in self.PER_INBOUND_FIELDS:
                if not client.get(key) and found.get(key):
                    client[key] = found[key]
        if (client is not None and primary in seen_on
                and not client.get('flow')):
            client['flow'] = DEFAULT_FLOW
            logger.info(
                f"client {redact_email(email)} is on the Reality inbound "
                f"with no flow; restoring {DEFAULT_FLOW}"
            )
        return client

    async def _client_attached_async(self, email: str) -> bool:
        iid = await self._resolve_inbound_id_async()
        if iid is None:
            return True
        ids = self._client_inbound_ids(iid)
        # The first read alone warms the login, as in
        # _read_client_merged_async; the rest concurrently.
        inbounds = [await self.api.get_inbound(ids[0])]
        if ids[1:]:
            inbounds.extend(await asyncio.gather(
                *(self.api.get_inbound(i) for i in ids[1:])))
        if any(self._find_client_by_email(inbound, email)
               for inbound in inbounds):
            return True
        # get_inbound answers None on any error (a timeout, a refused
        # login), not only for an inbound that does not exist, and every
        # id here is a configured one. A failed read is not a lost key.
        return any(inbound is None for inbound in inbounds)

    def client_attached_sync(self, email: str) -> bool:
        """Is the client still attached to at least one inbound?

        The demo-renewal job re-provisions a client whose renew failed,
        on the theory that the panel detached it (long-expired clients
        are). But a renew can also fail for other reasons — a refused
        body, a panel hiccup — and re-provisioning an ATTACHED client is
        delete+re-add, which zeroes its accumulated traffic. This is the
        gate: only a truly absent client may be re-added.

        Errs on the side of "attached" when it cannot tell: skipping a
        revival is recoverable next month, wiping counters is not. That
        includes an inbound read that failed: until 2026-10-30 one read
        as "not on that inbound", so a panel hiccup made an attached
        client look lost. A configured inbound id the panel does not
        have blocks every re-add the same way; fix the id.
        """
        if not self.api:
            return True
        try:
            return bool(self._run_sync(self._client_attached_async(email)))
        except Exception as e:
            logger.warning(
                f"client_attached: lookup failed for {redact_email(email)}, "
                f"assuming attached: {e}"
            )
            return True

    def _client_inbound_ids(self, primary: int) -> List[int]:
        """Full inbound set a bot-provisioned client belongs to: the
        primary Reality inbound plus the CDN/Shadowsocks mirrors."""
        inbound_ids = [primary]
        for extra in (
            int(getattr(self.config, 'WS_INBOUND_ID', 0) or 0),
            int(getattr(self.config, 'SS_INBOUND_ID', 0) or 0),
            int(getattr(self.config, 'WS2_INBOUND_ID', 0) or 0),
        ):
            if extra and extra not in inbound_ids:
                inbound_ids.append(extra)
        return inbound_ids

    def set_client_comment_sync(self, email: str, comment: str) -> bool:
        """Store a free-text note (we use the user's real contact email)
        on the panel client so an operator can tell who a synthetic
        ``user_<name>_<id>@nekovo.ru`` identifier belongs to.

        The identifier itself is deliberately NOT changed: panel emails
        are globally unique, so keying clients on a user-supplied address
        would let two users collide — and the duplicate path in
        ``_api_add_client_async`` resolves collisions by deleting the
        existing client, which would hand one user's key to another.
        """
        if not self.api:
            logger.error("No X-UI API configured; cannot set client comment")
            return False
        try:
            return bool(self._run_sync(
                self._set_client_comment_async(email, comment)
            ))
        except Exception as e:
            logger.error(f"API set_client_comment failed: {e}")
            return False

    async def _set_client_comment_async(self, email: str, comment: str) -> bool:
        iid = await self._resolve_inbound_id_async()
        if iid is None:
            return False
        inbound_ids = self._client_inbound_ids(iid)
        # Read the live record before writing. Prefer the Shadowsocks
        # inbound: it's the only one whose settings carry the per-user
        # SS-2022 password, and an update that omits it would break the
        # user's ShadowTLS link.
        ss_id = int(getattr(self.config, 'SS_INBOUND_ID', 0) or 0)
        lookup_order = ([ss_id] if ss_id else []) + [
            i for i in inbound_ids if i != ss_id
        ]
        client = await self._read_client_merged_async(
            email, lookup_order, primary=iid)
        if client is None:
            logger.warning(
                f"set_client_comment: {redact_email(email)} not found in panel"
            )
            return False
        if (client.get('comment') or '') == (comment or ''):
            return True
        client['comment'] = comment or ''
        return await self.api.update_client(email, client, inbound_ids)

    def renew_client_sync(self, email: str, expiry_ms: int,
                          total_bytes: Optional[int] = None) -> bool:
        """Monthly-refresh a panel client: zeroed traffic, then new
        expiry, re-enable (and optionally a fresh quota).

        This is the API-mode replacement for the old direct x-ui.db
        writes in the demo-quota job. Same read-modify-write shape as
        ``set_client_comment_sync``: fetch the full live record first so
        the update doesn't clobber the SS-2022 password or the quota.
        The panel can still change the client after this returns; the
        job re-reads it with ``renewal_problems_sync``.
        """
        if not self.api:
            logger.error("No X-UI API configured; cannot renew client")
            return False
        try:
            return bool(self._run_sync(
                self._renew_client_async(email, expiry_ms, total_bytes)
            ))
        except Exception as e:
            logger.error(f"API renew_client failed: {e}")
            return False

    async def _update_client_fields_async(self, email: str, updates: dict,
                                          zero_traffic: bool = False) -> bool:
        """Read-modify-write arbitrary client fields via the HTTP API.

        The panel's update endpoint rewrites every field it's sent, so
        the full live record is fetched first — from the SS inbound
        when configured, because that's the only one whose settings
        carry the per-user SS-2022 password.

        ``zero_traffic`` resets the client's counters after the read and
        before the write, so the write is the last thing the bot does to
        the client (see ``_renew_client_async``).
        """
        iid = await self._resolve_inbound_id_async()
        if iid is None:
            return False
        inbound_ids = self._client_inbound_ids(iid)
        ss_id = int(getattr(self.config, 'SS_INBOUND_ID', 0) or 0)
        lookup_order = ([ss_id] if ss_id else []) + [
            i for i in inbound_ids if i != ss_id
        ]
        client = await self._read_client_merged_async(
            email, lookup_order, primary=iid)
        if client is None:
            logger.warning(
                f"update_client_fields: {redact_email(email)} not found in panel"
            )
            return False
        if zero_traffic and not await self.api.reset_client_traffic(email):
            logger.warning(
                f"update_client_fields: counters of {redact_email(email)} "
                f"not reset; nothing written"
            )
            return False
        # The inbound-settings JSON can lag behind the relational
        # tables (SQL-backfilled quotas never reach it). update_client
        # rewrites every field, so a missing totalGB/expiryTime here
        # would silently wipe the real quota — recover them from the
        # panel's accounting row before applying the updates.
        if not client.get('totalGB') or not client.get('expiryTime'):
            traffic = await self.api.get_client_traffic(email)
            if traffic:
                if not client.get('totalGB') and traffic.get('total'):
                    client['totalGB'] = int(traffic['total'])
                if not client.get('expiryTime') and traffic.get('expiry_time'):
                    client['expiryTime'] = int(traffic['expiry_time'])
        client.update(updates)
        return await self.api.update_client(email, client, inbound_ids)

    async def _renew_client_async(self, email: str, expiry_ms: int,
                                  total_bytes: Optional[int]) -> bool:
        updates = {'expiryTime': int(expiry_ms), 'enable': True}
        if total_bytes is not None:
            updates['totalGB'] = int(total_bytes)
        # Counters first, the write last. Until 2026-12-01 the write went
        # first: a client that had spent last month's quota then stood
        # enabled with last month's counters until the reset, and the
        # panel turned it off in that gap (and dropped its flow). The
        # reset after it did not turn it back on: the user was cut off
        # for 11 hours while the job counted them renewed.
        return await self._update_client_fields_async(
            email, updates, zero_traffic=True)

    def renewal_problems_sync(self, expected: Dict[str, dict]
                              ) -> Optional[Dict[str, str]]:
        """What the panel shows wrong now with clients a monthly pass
        renewed: ``{email: reason}``, empty when every one is right.

        ``expected`` maps each email to what its renewal wrote:
        ``{'total': bytes, 'expiry': ms}``, a key left out is not
        checked. A client is wrong when its traffic row is missing,
        disabled, at its quota, or holds another quota or expiry, or
        when it is on the Reality inbound without a flow. None when the
        panel cannot be read: not knowing is not "all right".
        """
        if not self.api:
            return None
        try:
            return self._run_sync(self._renewal_problems_async(expected))
        except Exception as e:
            logger.warning(f"renewal_problems: panel read failed: {e}")
            return None

    def client_rows_sync(self) -> Optional[Dict[str, dict]]:
        """Every client's traffic row, ``{email: row}``, from one read of
        ``inbounds/list``: the row is what gates the client (``enable``,
        ``expiryTime`` ms, ``total``, ``up``, ``down``). None when the
        panel cannot be read."""
        if not self.api:
            return None
        try:
            return self._run_sync(self._client_rows_async())
        except Exception as e:
            logger.warning(f"client_rows: panel read failed: {e}")
            return None

    async def _client_rows_async(self) -> Optional[Dict[str, dict]]:
        # A client's row is the same on every inbound it is on. The
        # list leaves out the Reality inbound (see
        # _resolve_inbound_id_async); the bot's keys are on the others too.
        inbounds = await self.api.get_inbounds()
        if not inbounds:
            return None
        rows = {}
        for inbound in inbounds:
            for row in inbound.get('clientStats') or []:
                if row.get('email'):
                    rows[row['email']] = row
        return rows

    async def _renewal_problems_async(self, expected: Dict[str, dict]
                                      ) -> Optional[Dict[str, str]]:
        primary = await self._resolve_inbound_id_async()
        # The list leaves out the Reality inbound (see
        # _resolve_inbound_id_async); its flows come from its own read.
        rows = await self._client_rows_async()
        reality = await self.api.get_inbound(primary)
        if rows is None or reality is None:
            return None
        raw = reality.get('settings')
        try:
            settings = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (ValueError, TypeError):
            return None
        flows = {c.get('email'): c.get('flow')
                 for c in settings.get('clients', [])}
        problems = {}
        for email, want in expected.items():
            why = self._renewal_problem(rows.get(email), want or {})
            if why is None and email in flows and not flows[email]:
                why = 'no flow on the Reality inbound'
            if why:
                problems[email] = why
        return problems

    @staticmethod
    def _renewal_problem(row: Optional[dict], want: dict) -> Optional[str]:
        if row is None:
            return 'no traffic row'
        if not row.get('enable'):
            return 'disabled'
        total = int(row.get('total') or 0)
        used = int(row.get('up') or 0) + int(row.get('down') or 0)
        if total and used >= total:
            return 'at its quota'
        if 'total' in want and total != int(want['total']):
            return f"quota {total} instead of {int(want['total'])}"
        if 'expiry' in want and int(row.get('expiryTime') or 0) != int(want['expiry']):
            return 'another expiry'
        return None

    async def _api_add_client_async(self, client: dict, inbound_id: int = None) -> bool:
        iid = await self._resolve_inbound_id_async(inbound_id)
        if iid is None:
            logger.error("API add_client: could not resolve target inbound")
            return False
        # 3x-ui v3.4.0 clients are relational: one record keyed by email,
        # linked to N inbounds in a single add (re-adding the same email
        # fails as a duplicate). Attach to the full protocol set so the
        # new user gets every link in their subscription: primary Reality
        # + VMess/WS + Shadowsocks + VMess/xhttp.
        inbound_ids = self._client_inbound_ids(iid)

        # The Shadowsocks inbound authenticates by per-user password, not
        # UUID. Derive and attach it so the SS link works; if we can't,
        # drop the SS inbound rather than register a client with a random
        # password the subscription won't match.
        client = dict(client)
        ss_id = int(getattr(self.config, 'SS_INBOUND_ID', 0) or 0)
        if ss_id and ss_id in inbound_ids and not client.get('password'):
            ss_pw = self._derive_ss_password(client.get('id') or client.get('uuid'))
            if ss_pw:
                client['password'] = ss_pw
            else:
                inbound_ids.remove(ss_id)

        if not await self.api.add_client(inbound_ids, client):
            # Re-issue for a user the panel already knows: v3.4.0 keys
            # clients globally by email, so a second add collides. Replace
            # the record — the bot passes the user's stored UUID, so their
            # installed keys keep working. Gate strictly on the duplicate
            # error: deleting on arbitrary failures could drop a working
            # client without putting anything back.
            last_err = str(getattr(self.api, 'last_add_error', '') or '')
            if 'already in use' not in last_err:
                return False
            email = client.get('email', '')
            logger.info(
                f"add_client: {redact_email(email)} already in panel — replacing"
            )
            if not await self.api.del_client_by_email(email):
                return False
            if not await self.api.add_client(inbound_ids, client):
                return False
        logger.info(
            f"Added client {redact_email(client.get('email'))} via API "
            f"to inbounds {inbound_ids}"
        )
        return True

    async def _api_remove_client_async(self, email: str, inbound_id: int = None) -> bool:
        # v3.4.0 deletes clients globally by email (detaches from every
        # inbound); no per-inbound uuid lookup needed.
        ok = await self.api.del_client_by_email(email)
        if ok:
            logger.info(f"Removed client {redact_email(email)} via API")
        else:
            logger.warning(f"API remove_client: {redact_email(email)} not deleted")
        return ok

    # Note: _run_async(), _get_executor(), shutdown_executor() removed (C-03 fix)
    # They were causing deadlock risks when called from async context.
    # Use asyncio.run() directly for sync wrappers or better - use async methods.
    
    def sync_client_settings_sync(self, email: str, updates: dict) -> bool:
        """Sync client settings (sync wrapper for backward compatibility).

        Updates client settings like expiryTime, limitIp, totalGB, enable
        in X-UI. API mode (bot on entry, no local x-ui.db) goes through
        the panel's update endpoint; the DB path rewrites the inbound
        settings JSON directly and reloads xray.

        Args:
            email: Client email
            updates: Dict of settings to update (expiryTime, limitIp,
                totalGB, enable)

        Returns:
            True if successful
        """
        # API first: on entry the "local" x-ui.db is a stub file (an
        # empty SQLite created by a stray connect), so self.db being
        # set does NOT mean the DB path can work there.
        if self.api:
            try:
                if self._run_sync(
                    self._update_client_fields_async(email, dict(updates))
                ):
                    return True
            except Exception as e:
                logger.warning(f"API sync_client_settings failed: {e}")

        if not self.db:
            logger.error("No X-UI database configured for sync_client_settings_sync")
            return False

        try:
            # Get current inbound settings
            settings = self.db.get_inbound_settings()
            if not settings:
                logger.error("No inbound settings found")
                return False
            
            # Find and update client
            clients = settings.get('clients', [])
            client_found = False
            for client in clients:
                if client.get('email') == email:
                    # Update client settings
                    if 'expiryTime' in updates:
                        client['expiryTime'] = updates['expiryTime']
                    if 'limitIp' in updates:
                        client['limitIp'] = updates['limitIp']
                    if 'totalGB' in updates:
                        client['totalGB'] = updates['totalGB']
                    if 'enable' in updates:
                        client['enable'] = updates['enable']
                    client_found = True
                    break
            
            if not client_found:
                logger.warning(f"Client {redact_email(email)} not found in inbound settings")
                return False
            
            # Save updated settings
            if not self.db.update_inbound_settings(settings):
                logger.error("Failed to update inbound settings")
                return False

            if not self.reload_xray_sync():
                logger.warning(
                    f"Updated settings for {email} in SQLite but reload sidecar "
                    f"failed; new limits will be picked up on next reload."
                )

            logger.info(f"Updated client settings for {redact_email(email)}: {updates}")
            return True
            
        except Exception as e:
            logger.exception(f"Failed to sync client settings: {e}")
            return False
    
    def validate_db_path_sync(self) -> bool:
        """Synchronous validation that XUI_DB_PATH is correct.
        
        Checks:
        1. DB file is accessible and contains 'inbounds' table with VLESS inbound
        2. If Docker is available, configured path matches the 3x-ui container volume
        
        Returns:
            True if validation passes, False otherwise (errors are logged)
        """
        if not self.db:
            logger.error("validate_db_path_sync: No X-UI DB configured")
            return False
        
        db_path = self.db.db_path if hasattr(self.db, 'db_path') else str(self.db)
        
        try:
            import sqlite3
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            c = conn.cursor()
            c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='inbounds'")
            if not c.fetchone():
                logger.error(
                    f"CRITICAL: {db_path} does not contain an 'inbounds' table. "
                    "This is likely NOT the X-UI database the container uses."
                )
                conn.close()
                return False
            c.execute("SELECT 1 FROM inbounds WHERE protocol = 'vless' LIMIT 1")
            if not c.fetchone():
                logger.error(
                    f"CRITICAL: {db_path} has no VLESS inbound. "
                    "X-UI may be using a different database file."
                )
                conn.close()
                return False
            conn.close()
        except Exception as e:
            logger.error(f"validate_db_path_sync: Failed to read {db_path}: {e}")
            return False
        
        # Cross-check against Docker volume if possible (skip when docker CLI absent).
        import shutil
        if shutil.which("docker"):
            try:
                import subprocess
                container_name = getattr(self.config, 'XUI_CONTAINER_NAME', '3x-ui')
                result = subprocess.run(
                    ['docker', 'inspect', container_name,
                     '--format', '{{range .Mounts}}{{if eq .Destination "/etc/x-ui"}}{{println .Source}}{{end}}{{end}}'],
                    capture_output=True, text=True, timeout=5
                )
                if result.returncode == 0:
                    volume_source = result.stdout.strip()
                    expected_path = f"{volume_source}/x-ui.db"
                    if volume_source and db_path != expected_path:
                        logger.error(
                            f"CRITICAL: Configured XUI_DB_PATH ({db_path}) does not match "
                            f"the {container_name} Docker volume mount ({expected_path}). "
                            "The bot and X-UI container will see DIFFERENT databases. "
                            f"Set XUI_DB_PATH={expected_path} to fix this."
                        )
                        return False
            except Exception:
                pass  # Docker call failed; non-fatal.

        logger.info(f"validate_db_path_sync: X-UI DB path {db_path} is valid")
        return True
    
    def sync_all_clients_from_bot_db(self, bot_db) -> dict:
        """Synchronize all active bot users into the X-UI database.
        
        Compares bot DB users (those with email and uuid) against X-UI inbound
        clients. Adds missing clients, updates UUID mismatches, removes stale
        clients from X-UI that are not in the bot DB, and reloads XRay.
        
        Args:
            bot_db: Bot Database instance with get_all_users() method
            
        Returns:
            Dict with counts: added, updated_uuid, removed, unchanged, errors
        """
        if not self.db:
            logger.error("sync_all_clients_from_bot_db: No X-UI DB configured")
            return {"added": 0, "updated_uuid": 0, "removed": 0, "unchanged": 0, "errors": 1}
        
        if not self.validate_db_path_sync():
            logger.error("sync_all_clients_from_bot_db: DB path validation failed, aborting sync")
            return {"added": 0, "updated_uuid": 0, "removed": 0, "unchanged": 0, "errors": 1}
        
        result = {"added": 0, "updated_uuid": 0, "removed": 0, "unchanged": 0, "errors": 0}
        
        try:
            # Get bot users with email and uuid
            bot_users = [u for u in bot_db.get_all_users() if u.email and u.uuid]
            bot_emails = {u.email for u in bot_users}
            
            # Get current X-UI inbound settings
            settings = self.db.get_inbound_settings()
            if not settings:
                logger.error("sync_all_clients_from_bot_db: No inbound settings found in X-UI DB")
                return {**result, "errors": 1}
            
            inbound_id = settings.get('id', 1)
            clients = settings.get('clients', [])
            xui_emails = {c.get('email') for c in clients if c.get('email')}
            
            # Build updated clients list
            updated_clients = []
            
            for client in clients:
                email = client.get('email')
                if email not in bot_emails:
                    result["removed"] += 1
                    logger.info(f"sync_all_clients_from_bot_db: Removing stale client {redact_email(email)}")
                    continue
                
                bot_user = next((u for u in bot_users if u.email == email), None)
                if bot_user and client.get('id') != bot_user.uuid:
                    result["updated_uuid"] += 1
                    logger.info(f"sync_all_clients_from_bot_db: Updating UUID for {redact_email(email)}")
                    client['id'] = bot_user.uuid
                updated_clients.append(client)
            
            # Add missing clients
            existing_emails = {c.get('email') for c in updated_clients}
            for user in bot_users:
                if user.email not in existing_emails:
                    result["added"] += 1
                    logger.info(f"sync_all_clients_from_bot_db: Adding client {user.email}")
                    updated_clients.append({
                        "id": user.uuid,
                        "email": user.email,
                        "enable": True,
                        "expiryTime": 0,
                        "flow": "xtls-rprx-vision",
                        "limitIp": getattr(user, 'limit_ip', 1),
                        "totalGB": int((getattr(user, 'quota_gb', 5.0) or 5.0) * 1024**3),
                        "tgId": "",
                        "subId": "",
                        "comment": ""
                    })
                    self.db.ensure_client_traffic(
                        email=user.email,
                        inbound_id=inbound_id,
                        expiry_time=0,
                        enable=True
                    )
            
            settings['clients'] = updated_clients
            settings.setdefault('decryption', 'none')
            if not self.db.update_inbound_settings(settings, inbound_id):
                logger.error("sync_all_clients_from_bot_db: Failed to update inbound settings")
                return {**result, "errors": 1}
            
            if not self.reload_xray_sync():
                logger.error("sync_all_clients_from_bot_db: XRay reload failed")
                return {**result, "errors": 1}
            
            logger.info(
                f"sync_all_clients_from_bot_db complete: "
                f"added={result['added']}, updated_uuid={result['updated_uuid']}, "
                f"removed={result['removed']}, unchanged={len(updated_clients) - result['added'] - result['updated_uuid']}"
            )
            return result
            
        except Exception as e:
            logger.exception(f"sync_all_clients_from_bot_db failed: {e}")
            return {**result, "errors": 1}
    
    async def get_online_clients(self) -> list:
        """Return emails currently online per the 3x-ui /onlines API.

        Empty list if the API client isn't configured or login fails —
        callers should treat that as "data unavailable", not as "no one
        online". The endpoint returns a flat list of emails (no per-IP
        breakdown; 3x-ui only knows session-level presence).
        """
        if not self.api:
            return []
        try:
            return await self.api.get_online_clients()
        except Exception as e:
            logger.warning(f"get_online_clients failed: {e}")
            return []

    def reload_xray_sync(self) -> bool:
        """Reload XRay configuration (sync wrapper).
        
        Returns:
            True if successful
        """
        from bot.services.xui_reload import reload_xray
        return reload_xray()
    
    # ===== Convenience methods matching XUISyncService API =====
    
    async def sync_user(self, chat_id: str, client_config: dict) -> bool:
        """Sync user to X-UI (convenience method matching XUISyncService API).
        
        Args:
            chat_id: User's Telegram chat ID
            client_config: X-UI client configuration dict
            
        Returns:
            True if sync successful
        """
        email = client_config.get('email')
        if not email:
            logger.error("Client config missing email")
            return False
        
        # Add to X-UI via sync method (run in thread to avoid blocking event loop)
        success = await asyncio.to_thread(self.add_client_sync, client_config)
        if not success:
            logger.error(f"Failed to add client {redact_email(email)}")
            return False

        if not await asyncio.to_thread(self._reload_after_change, email, 'added'):
            return False

        logger.info(f"Successfully synced user {chat_id} ({redact_email(email)})")
        return True

    def _reload_after_change(self, email: str, change: str) -> bool:
        """Run the configured reload after a client change; False only when
        the change cannot take effect without it.

        In DB mode xray sees a written client only after a reload. In API
        mode the panel applies the change itself, and the sidecar signals a
        local 3x-ui container, which need not be the panel the bot talks
        to: on entry it was a dead one, and its 502 failed every key issue
        from 2026-11-17 to 11-24 although each key was in exit's panel.
        """
        if not self._reload_required() or self.reload_xray_sync():
            return True
        if self.db is not None:
            logger.warning(f"Client {redact_email(email)} {change} but XRay reload failed")
            return False
        logger.warning(
            f"Client {redact_email(email)} {change} through the panel API; "
            f"the XRay reload sidecar failed, which the panel does not need"
        )
        return True

    def _reload_required(self) -> bool:
        """Whether a bot-driven xray reload must follow client changes.

        The reload sidecar exists for direct x-ui.db writes: xray won't
        see a new client until something reloads it. In API mode the
        panel applies changes itself, so with no sidecar configured the
        reload is a no-op — treating it as a failure blocked every key
        issue on the entry node ("added but XRay reload failed").
        """
        if (os.environ.get('XRAY_RELOAD_URL') or '').strip():
            return True  # configured: tried in any mode, binding in DB mode
        return self.db is not None  # DB mode can't work without it
    
    def remove_client(self, email: str, inbound_id: int = None) -> bool:
        """Remove client from X-UI (convenience method matching XUISyncService API).
        
        Args:
            email: Client email to remove
            inbound_id: Optional inbound ID (auto-detected if None)
            
        Returns:
            True if successful
        """
        if not self.remove_client_sync(email, inbound_id):
            return False

        return self._reload_after_change(email, 'removed')
    
    async def __aenter__(self):
        """Async context manager entry."""
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Async context manager exit - cleanup resources."""
        if self.api:
            await self.api.close()
