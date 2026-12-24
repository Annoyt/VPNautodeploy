"""Telegram Bot API client"""

import json
import logging
import os
import threading
import time
from typing import Optional, Dict, Any

import requests

from bot.config import (
    TIMEOUT_API_DEFAULT,
    TIMEOUT_API_LONG_POLL,
    TIMEOUT_API_FILE_UPLOAD,
    MAX_RETRIES_API,
    RETRY_DELAY_BASE,
)

logger = logging.getLogger(__name__)

# Shared outage state, read by AlertManager's check_telegram_api.
# Written under each TelegramClient's own lock; readers should treat it
# as eventually-consistent (worst case the alert fires one cycle late).
TG_API_OUTAGE: Dict[str, Any] = {
    'since': None,            # ts when api.telegram.org became unreachable
    'last_duration': 0.0,     # seconds the most recent outage lasted
    'recovered_at': None,     # ts of the most recent recovery
    'recovery_pending': False,  # one-shot flag consumed by the alert check
}


# When the Bot API last answered this process, for /health: the bot's
# watchdog on DE reads it and pages «the bot is alive but mute» (AGENTS.md
# §83). ``first_try`` is the first request any client here made, ``last_ok``
# the last 2xx answer. A process that never talks to Telegram (a stand, the
# e2e stack) has neither and says nothing.
TG_API_SEEN: Dict[str, Any] = {'first_try': None, 'last_ok': None}


def ok_age_s(now: Optional[float] = None) -> Optional[float]:
    """Seconds since the Bot API last gave this process a 2xx answer; since
    its first request while none has come; None before any request. The
    long poll returns every TIMEOUT_API_LONG_POLL seconds with or without
    updates, so on a bot that hears Telegram this stays under a minute."""
    ref = TG_API_SEEN['last_ok'] or TG_API_SEEN['first_try']
    if ref is None:
        return None
    return max(0.0, (time.time() if now is None else now) - ref)


class TelegramClient:
    """Low-level Telegram Bot API client with retry logic."""
    
    API_URL = "https://api.telegram.org/bot{token}/{method}"
    MAX_RETRIES = MAX_RETRIES_API
    RETRY_DELAY_BASE = RETRY_DELAY_BASE
    # How long a failed proxy stays out of rotation before a half-open retry.
    PROXY_COOLDOWN_SEC = 120
    # Consecutive connection failures that count as a full API outage.
    OUTAGE_FAIL_STREAK = 2
    
    def __init__(self, token: str):
        self.token = token
        self.session = requests.Session()
        # Proxy failover pool. TG_PROXY_URLS is a comma-separated list of
        # proxy URLs (http://user:pass@host:port) plus the literal "direct"
        # for a no-proxy attempt. When unset we keep the legacy behaviour:
        # requests picks HTTPS_PROXY from the environment itself.
        self._proxy_pool = [
            p.strip() for p in os.environ.get('TG_PROXY_URLS', '').split(',')
            if p.strip()
        ]
        if self._proxy_pool:
            self.session.trust_env = False
        self._proxy_lock = threading.Lock()
        self._proxy_dead_until: Dict[str, float] = {}
        self._active_proxy: Optional[str] = None
        self._conn_fail_streak = 0
    
    # ----- proxy failover -----
    
    def _pick_proxy(self) -> str:
        """Return the proxy entry to use for the next attempt.

        Sticky: keep using the active proxy while it's healthy so a
        long-poll connection doesn't flap between endpoints. Dead entries
        are skipped until their cooldown expires; if all are dead we take
        the one whose cooldown ends soonest (half-open probe).
        """
        with self._proxy_lock:
            now = time.time()
            alive = [p for p in self._proxy_pool
                     if self._proxy_dead_until.get(p, 0) <= now]
            if self._active_proxy in alive:
                return self._active_proxy
            if alive:
                self._active_proxy = alive[0]
            else:
                self._active_proxy = min(
                    self._proxy_pool,
                    key=lambda p: self._proxy_dead_until.get(p, 0),
                )
            return self._active_proxy
    
    def _mark_proxy_dead(self, entry: str) -> None:
        with self._proxy_lock:
            self._proxy_dead_until[entry] = time.time() + self.PROXY_COOLDOWN_SEC
            if self._active_proxy == entry:
                self._active_proxy = None
    
    def _proxies_kwarg(self, entry: str) -> dict:
        """Per-request ``proxies=`` for requests. ``direct`` → no proxy."""
        if entry == 'direct':
            return {}
        return {'http': entry, 'https': entry}
    
    @staticmethod
    def _safe_proxy_label(entry: Optional[str]) -> str:
        """Proxy label for logs — strip credentials."""
        if not entry:
            return 'env-default'
        if entry == 'direct':
            return entry
        return entry.split('@')[-1]
    
    # ----- outage tracking -----
    
    def _note_success(self, proxy_entry: Optional[str]) -> None:
        TG_API_SEEN['last_ok'] = time.time()
        if self._conn_fail_streak == 0 and not TG_API_OUTAGE['since']:
            return
        self._conn_fail_streak = 0
        since = TG_API_OUTAGE.get('since')
        if since:
            duration = time.time() - since
            TG_API_OUTAGE['last_duration'] = duration
            TG_API_OUTAGE['recovered_at'] = time.time()
            TG_API_OUTAGE['recovery_pending'] = True
            TG_API_OUTAGE['since'] = None
            logger.warning(
                f"Telegram API recovered after {duration:.0f}s outage "
                f"(via {self._safe_proxy_label(proxy_entry)})"
            )
    
    def _note_conn_failure(self, proxy_entry: Optional[str]) -> None:
        self._conn_fail_streak += 1
        if (
            self._conn_fail_streak >= self.OUTAGE_FAIL_STREAK
            and not TG_API_OUTAGE['since']
        ):
            TG_API_OUTAGE['since'] = time.time()
            logger.error(
                "Telegram API outage started — all connection attempts failing "
                f"(last via {self._safe_proxy_label(proxy_entry)})"
            )
    
    def _sanitize_url(self, url: str) -> str:
        """Sanitize URL for logging by masking bot token.
        
        Args:
            url: URL that may contain bot token
            
        Returns:
            Sanitized URL with token masked
        """
        if not url:
            return url
        # Mask token in URL: bot<token>/method -> bot***TOKEN***/method
        import re
        return re.sub(r'(bot)[^/]+', r'\1***TOKEN***', url)
    
    # Default timeouts for different request types
    DEFAULT_TIMEOUT = TIMEOUT_API_DEFAULT
    LONG_POLL_TIMEOUT = TIMEOUT_API_LONG_POLL
    
    def _request(self, method: str, _read_timeout: int = None,
                 _files: Optional[Dict[str, Any]] = None, **kwargs) -> Dict[str, Any]:
        """Make API request with retry logic.

        Args:
            method: API method name
            _read_timeout: HTTP read timeout in seconds (must exceed long-poll timeout)
            _files: multipart parts for an upload (``{'document': (name,
                bytes)}``) — the parameters then go as form fields instead
                of JSON, through the same retry and proxy-pool logic.
                Bytes, not open files, so a retry can resend them.
            **kwargs: Request parameters

        Returns:
            API response as dict

        Raises:
            requests.RequestException: If all retries failed
        """
        url = self.API_URL.format(token=self.token, method=method)
        if TG_API_SEEN['first_try'] is None:
            TG_API_SEEN['first_try'] = time.time()
        
        # Use appropriate timeout: explicit > method-specific > default
        if _read_timeout is None:
            if method == 'getUpdates':
                _read_timeout = self.LONG_POLL_TIMEOUT + 10
            else:
                _read_timeout = self.DEFAULT_TIMEOUT
        
        for attempt in range(self.MAX_RETRIES):
            response = None
            proxy_entry = self._pick_proxy() if self._proxy_pool else None
            extra = (
                {'proxies': self._proxies_kwarg(proxy_entry)}
                if proxy_entry is not None else {}
            )
            try:
                if _files is not None:
                    response = self.session.post(url, data=kwargs, files=_files,
                                                 timeout=_read_timeout, **extra)
                else:
                    response = self.session.post(url, json=kwargs, timeout=_read_timeout, **extra)
                response.raise_for_status()
                self._note_success(proxy_entry)
                return response.json()
            except requests.RequestException as e:
                # Connection-level failure (proxy down, host unreachable):
                # rotate the pool so the next retry hits another endpoint.
                # HTTP 4xx means the API itself answered — not a proxy issue.
                if isinstance(e, requests.ConnectionError):
                    self._note_conn_failure(proxy_entry)
                    if proxy_entry is not None:
                        self._mark_proxy_dead(proxy_entry)
                        logger.warning(
                            f"Proxy {self._safe_proxy_label(proxy_entry)} marked dead "
                            f"for {self.PROXY_COOLDOWN_SEC}s, rotating"
                        )
                # Sanitize error message to prevent token leak in logs and exceptions
                error_msg = str(e)
                error_msg = self._sanitize_url(error_msg)
                # Pull the Telegram-returned description, which is the actually
                # useful bit ("can't parse entities", "chat not found", etc.).
                # Skipping this is why "400 Bad Request" alone tells us nothing.
                tg_description = ''
                if response is not None and response.status_code >= 400:
                    try:
                        body = response.json()
                        tg_description = body.get('description', '') if isinstance(body, dict) else ''
                    except Exception:
                        tg_description = (response.text or '')[:200]
                # Also log a short hint about the request payload so we can
                # tell which message blew up.
                payload_hint = ''
                try:
                    if 'chat_id' in kwargs:
                        payload_hint = f"chat_id={kwargs['chat_id']}"
                    if 'message_thread_id' in kwargs:
                        payload_hint += f" thread={kwargs.get('message_thread_id')}"
                    if 'text' in kwargs:
                        payload_hint += f" text={kwargs['text'][:60]!r}"
                    if 'reply_markup' in kwargs:
                        payload_hint += " has_keyboard"
                except Exception:
                    pass
                logger.warning(
                    f"API request failed (attempt {attempt + 1}/{self.MAX_RETRIES}): {method} "
                    f"{error_msg} | tg='{tg_description}' | {payload_hint}"
                )

                # Entity-parse failures are deterministic — retrying the same
                # payload can't succeed. Drop parse_mode and deliver the text
                # raw instead of losing the message entirely.
                if "can't parse entities" in tg_description and kwargs.get('parse_mode'):
                    logger.warning(f"{method}: dropping parse_mode after entity parse failure")
                    kwargs.pop('parse_mode')
                    continue

                if attempt < self.MAX_RETRIES - 1:
                    delay = self.RETRY_DELAY_BASE * (2 ** attempt)
                    logger.info(f"Retrying in {delay} seconds...")
                    time.sleep(delay)
                else:
                    logger.error(f"API request failed after {self.MAX_RETRIES} attempts")
                    # Re-raise with sanitized message to prevent token leak in tracebacks.
                    # Telegram's own description rides along: a caller that must
                    # tell "message thread not found" from a dead proxy reads it.
                    sanitized_error = self._sanitize_url(str(e))
                    failure = requests.RequestException(sanitized_error)
                    failure.tg_description = tg_description
                    raise failure from None
        
        return {}  # Should not reach here
    
    def get_updates(
        self,
        offset: Optional[int] = None,
        limit: int = 100,
        timeout: int = 30,
        allowed_updates: Optional[list] = None,
    ) -> tuple[list[dict], Optional[int]]:
        """Fetch updates from Telegram.

        Args:
            offset: Update ID offset
            limit: Maximum number of updates
            timeout: Long polling timeout
            allowed_updates: Optional list — when set, Telegram only
                pushes the listed update types. Needed for
                ``pre_checkout_query`` (off by default) to flow
                through; otherwise Stars payments never confirm.

        Returns:
            Tuple of (updates list, new offset or None)
        """
        params = {'limit': limit, 'timeout': timeout}
        if offset is not None:
            params['offset'] = offset
        if allowed_updates is not None:
            params['allowed_updates'] = json.dumps(allowed_updates)
        
        try:
            result = self._request('getUpdates', _read_timeout=timeout + 10, **params)  # Long poll timeout + buffer
            
            if result.get('ok'):
                updates = result.get('result', [])
                new_offset = None
                if updates:
                    new_offset = max(u['update_id'] for u in updates) + 1
                return updates, new_offset
            else:
                logger.error(f"API error: {result.get('description')}")
                return [], None
                
        except requests.RequestException as e:
            logger.error(f"Failed to get updates: {e}")
            return [], None
    
    def send_message(
        self,
        chat_id: str,
        text: str,
        parse_mode: Optional[str] = None,
        reply_markup: Optional[dict] = None,
        reply_to_message_id: Optional[int] = None,
        message_thread_id: Optional[int] = None,
        **kwargs
    ) -> Optional[dict]:
        """Send a text message.
        
        Args:
            chat_id: Target chat ID
            text: Message text
            parse_mode: Parse mode (HTML, Markdown)
            reply_markup: Keyboard markup
            reply_to_message_id: Message to reply to
            message_thread_id: Forum topic ID
            **kwargs: Additional parameters
            
        Returns:
            Sent message dict or None
        """
        params = {'chat_id': chat_id, 'text': text, **kwargs}
        
        if parse_mode:
            params['parse_mode'] = parse_mode
        if reply_markup:
            params['reply_markup'] = json.dumps(reply_markup)
        if reply_to_message_id:
            params['reply_to_message_id'] = reply_to_message_id
        if message_thread_id:
            params['message_thread_id'] = message_thread_id
        
        try:
            result = self._request('sendMessage', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.error(f"Failed to send message: {result.get('description')}")
                return None
        except requests.RequestException as e:
            logger.error(f"Failed to send message: {e}")
            return None
    
    def close_forum_topic(
        self,
        chat_id: str,
        message_thread_id: int,
        **kwargs
    ) -> Optional[dict]:
        """Close a forum topic.
        
        Args:
            chat_id: Unique identifier for the target chat or username
            message_thread_id: Unique identifier for the target message thread
            **kwargs: Additional parameters
            
        Returns:
            True on success, None on failure
        """
        params = {'chat_id': chat_id, 'message_thread_id': message_thread_id, **kwargs}
        
        try:
            result = self._request('closeForumTopic', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.error(f"Failed to close forum topic: {result.get('description')}")
                return None
        except requests.RequestException as e:
            logger.error(f"Failed to close forum topic: {e}")
            return None
    
    def forward_message(
        self,
        chat_id: str,
        from_chat_id: str,
        message_id: int,
        **kwargs
    ) -> Optional[dict]:
        """Forward a message.
        
        Args:
            chat_id: Target chat ID
            from_chat_id: Source chat ID
            message_id: Message to forward
            **kwargs: Additional parameters
            
        Returns:
            Forwarded message dict or None
        """
        params = {
            'chat_id': chat_id,
            'from_chat_id': from_chat_id,
            'message_id': message_id,
            **kwargs
        }
        
        try:
            result = self._request('forwardMessage', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.error(f"Failed to forward message: {result.get('description')}")
                return None
        except requests.RequestException as e:
            logger.error(f"Failed to forward message: {e}")
            return None
    
    def download_file(self, file_id: str, dest_path: str) -> bool:
        """Download a Telegram file (photo/document/etc) by its ``file_id``
        into ``dest_path`` on the local filesystem.

        Two steps: ``getFile`` returns a relative ``file_path``; then we
        GET ``https://api.telegram.org/file/bot<token>/<file_path>`` and
        stream the bytes to disk. Used by AIHandler to ship admin-sent
        screenshots into ``/tmp/tg_media`` so the agent can read them off
        the shared mount.

        Returns True on success, False on any failure (logged).
        """
        try:
            info = self._request('getFile', file_id=file_id)
            if not info.get('ok'):
                logger.warning(f"getFile failed for {file_id}: {info.get('description')}")
                return False
            file_path = (info.get('result') or {}).get('file_path')
            if not file_path:
                logger.warning(f"getFile returned no file_path for {file_id}")
                return False
        except requests.RequestException as e:
            logger.warning(f"getFile request failed for {file_id}: {e}")
            return False

        url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
        import os as _os
        try:
            _os.makedirs(_os.path.dirname(dest_path) or '.', exist_ok=True)
            with self.session.get(url, stream=True, timeout=60) as r:
                if r.status_code != 200:
                    logger.warning(f"download_file: HTTP {r.status_code} for {file_id}")
                    return False
                with open(dest_path, 'wb') as fh:
                    for chunk in r.iter_content(chunk_size=64 * 1024):
                        if chunk:
                            fh.write(chunk)
            return True
        except (OSError, requests.RequestException) as e:
            logger.warning(f"download_file write failed for {file_id} -> {dest_path}: {e}")
            return False

    def send_invoice(
        self,
        chat_id: str,
        title: str,
        description: str,
        payload: str,
        currency: str,
        prices: list,
        provider_token: str = "",
        **kwargs,
    ) -> Optional[dict]:
        """Send a Telegram invoice — used for in-app Stars payments.

        ``currency="XTR"`` + empty ``provider_token`` means Telegram
        Stars (no external payment provider). Each ``prices`` entry
        is ``{"label": str, "amount": int}`` where amount is the
        integer number of Stars to charge for that line item.
        ``payload`` is an internal opaque string echoed back in
        ``pre_checkout_query`` / ``successful_payment`` so we can
        attribute the payment to the right user + plan.
        """
        params = {
            'chat_id': chat_id,
            'title': title,
            'description': description,
            'payload': payload,
            'provider_token': provider_token,
            'currency': currency,
            'prices': json.dumps(prices),
            **kwargs,
        }
        try:
            result = self._request('sendInvoice', **params)
            if result.get('ok'):
                return result.get('result')
            logger.warning(f"sendInvoice failed: {result.get('description')}")
            return None
        except requests.RequestException as e:
            logger.warning(f"sendInvoice request failed: {e}")
            return None

    def answer_pre_checkout_query(
        self,
        pre_checkout_query_id: str,
        ok: bool,
        error_message: Optional[str] = None,
    ) -> bool:
        """Confirm / reject a pending invoice. Telegram requires this
        within 10 seconds of receiving ``pre_checkout_query`` or the
        charge is auto-cancelled.
        """
        params = {'pre_checkout_query_id': pre_checkout_query_id, 'ok': ok}
        if error_message:
            params['error_message'] = error_message
        try:
            result = self._request('answerPreCheckoutQuery', **params)
            return bool(result.get('ok'))
        except requests.RequestException as e:
            logger.warning(f"answerPreCheckoutQuery failed: {e}")
            return False

    def copy_message(
        self,
        chat_id: str,
        from_chat_id: str,
        message_id: int,
        **kwargs
    ) -> Optional[dict]:
        """Copy a message into another chat / topic, without the "Forwarded
        from" header. Used to ship attachments from a closed support topic
        into the Solved-issues archive.
        """
        params = {
            'chat_id': chat_id,
            'from_chat_id': from_chat_id,
            'message_id': message_id,
            **kwargs,
        }
        try:
            result = self._request('copyMessage', **params)
            if result.get('ok'):
                return result.get('result')
            logger.warning(f"copyMessage failed: {result.get('description')}")
            return None
        except requests.RequestException as e:
            logger.warning(f"copyMessage request failed: {e}")
            return None

    def edit_forum_topic(
        self,
        chat_id: str,
        message_thread_id: int,
        name: Optional[str] = None,
        icon_custom_emoji_id: Optional[str] = None,
    ) -> bool:
        """Rename a forum topic (used to flag closed tickets in the title)."""
        params = {'chat_id': chat_id, 'message_thread_id': message_thread_id}
        if name is not None:
            params['name'] = name
        if icon_custom_emoji_id is not None:
            params['icon_custom_emoji_id'] = icon_custom_emoji_id
        try:
            result = self._request('editForumTopic', **params)
            return bool(result.get('ok'))
        except requests.RequestException as e:
            logger.warning(f"editForumTopic request failed: {e}")
            return False

    def send_chat_action(
        self,
        chat_id: str,
        action: str = "typing",
        message_thread_id: Optional[int] = None,
    ) -> bool:
        """Show a 'typing…' (or other) status indicator in the chat.

        Used by AIHandler so the admin sees something is happening while
        The agent takes its 5–30s to produce a long answer.
        """
        kwargs = {"chat_id": chat_id, "action": action}
        if message_thread_id:
            kwargs["message_thread_id"] = message_thread_id
        try:
            result = self._request("sendChatAction", **kwargs)
            return bool(result.get("result", False))
        except Exception as e:
            logger.debug(f"sendChatAction failed (non-fatal): {e}")
            return False

    def answer_callback_query(
        self,
        callback_query_id: str,
        text: Optional[str] = None,
        show_alert: bool = False,
        **kwargs
    ) -> bool:
        """Answer a callback query.
        
        Args:
            callback_query_id: Callback query ID
            text: Notification text
            show_alert: Show as alert
            **kwargs: Additional parameters
            
        Returns:
            True if successful
        """
        params = {
            'callback_query_id': callback_query_id,
            'show_alert': show_alert,
            **kwargs
        }
        if text:
            params['text'] = text
        
        try:
            result = self._request('answerCallbackQuery', **params)
            return result.get('ok', False)
        except requests.RequestException:
            return False
    
    def create_forum_topic(
        self,
        chat_id: str,
        name: str,
        **kwargs
    ) -> Optional[int]:
        """Create a forum topic.
        
        Args:
            chat_id: Forum group ID
            name: Topic name
            **kwargs: Additional parameters
            
        Returns:
            Topic ID or None
        """
        params = {'chat_id': chat_id, 'name': name, **kwargs}
        
        try:
            result = self._request('createForumTopic', **params)
            if result.get('ok'):
                return result.get('result', {}).get('message_thread_id')
            else:
                logger.error(f"Failed to create topic: {result.get('description')}")
                return None
        except requests.RequestException as e:
            logger.error(f"Failed to create topic: {e}")
            return None

    def send_document(
        self,
        chat_id: str,
        document: str,
        caption: Optional[str] = None,
        **kwargs
    ) -> Optional[dict]:
        """Send a file from disk (the agent's ``[[SEND_FILE]]``).

        Reads the file and goes through ``send_document_bytes`` — the
        upload used to be a bare ``session.post`` that skipped the retry
        loop and the TG_PROXY_URLS pool (with the pool configured the
        session ignores HTTPS_PROXY, so the upload went direct — and the
        entry node cannot reach api.telegram.org directly).

        Args:
            chat_id: Target chat ID
            document: Path to the file
            caption: Optional caption
            **kwargs: Additional parameters

        Returns:
            Sent message dict or None
        """
        try:
            with open(document, 'rb') as f:
                content = f.read()
        except OSError as e:
            logger.error(f"Failed to send document: {e}")
            return None
        return self.send_document_bytes(
            chat_id, os.path.basename(document) or 'file', content,
            caption=caption, **kwargs,
        )

    def send_document_bytes(
        self,
        chat_id: str,
        filename: str,
        content: bytes,
        caption: Optional[str] = None,
        parse_mode: Optional[str] = None,
        raise_errors: bool = False,
        **kwargs
    ) -> Optional[dict]:
        """Upload ``content`` as a document named ``filename`` (multipart
        sendDocument) — the offline kit's profile files. Same retry and
        proxy rules as every other call (``_request``). Returns the sent
        message dict or None; never raises, unless ``raise_errors``: then a
        failure raises ``requests.RequestException`` with ``tg_description``
        (the service backup tells a deleted topic from a dead proxy by it).
        """
        if isinstance(content, str):
            content = content.encode('utf-8')
        params: Dict[str, Any] = {'chat_id': chat_id, **kwargs}
        if caption:
            params['caption'] = caption
        if parse_mode:
            params['parse_mode'] = parse_mode
        if isinstance(params.get('reply_markup'), dict):
            params['reply_markup'] = json.dumps(params['reply_markup'])
        params = {k: v for k, v in params.items() if v is not None}
        try:
            result = self._request(
                'sendDocument', _read_timeout=TIMEOUT_API_FILE_UPLOAD,
                _files={'document': (filename, content)}, **params,
            )
            if result.get('ok'):
                return result.get('result')
            logger.error(f"Failed to send document: {result.get('description')}")
            if raise_errors:
                failure = requests.RequestException('sendDocument: not ok')
                failure.tg_description = str(result.get('description') or '')
                raise failure
            return None
        except Exception as e:     # RequestException, or a non-JSON reply
            if raise_errors:
                if isinstance(e, requests.RequestException):
                    raise
                failure = requests.RequestException(self._sanitize_url(str(e)))
                failure.tg_description = ''
                raise failure from None
            logger.error(f"Failed to send document: {self._sanitize_url(str(e))}")
            return None

    def get_chat_member(self, chat_id: str, user_id: str) -> Optional[dict]:
        """Get information about a member of a chat.

        Args:
            chat_id: Target chat ID
            user_id: User ID

        Returns:
            ChatMember object or None
        """
        params = {'chat_id': chat_id, 'user_id': user_id}

        try:
            result = self._request('getChatMember', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.error(f"Failed to get chat member: {result.get('description')}")
                return None
        except Exception as e:
            logger.error(f"Failed to get chat member: {e}")
            return None

    def get_chat(self, chat_id: str) -> Optional[dict]:
        """Get information about a chat/user.

        Args:
            chat_id: Target chat ID (can be user ID for private chats)

        Returns:
            Chat object with fields like username, bio, etc. or None
        """
        params = {'chat_id': chat_id}

        try:
            result = self._request('getChat', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.warning(f"Failed to get chat info: {result.get('description')}")
                return None
        except Exception as e:
            logger.warning(f"Failed to get chat info: {e}")
            return None

    def get_user_profile_photos(self, user_id: str, offset: int = 0, limit: int = 1) -> Optional[dict]:
        """Get user's profile photos.

        Args:
            user_id: Target user ID
            offset: Offset for pagination (default 0)
            limit: Number of photos to fetch (default 1, max 100)

        Returns:
            Dict with 'total_count' and 'photos' array or None
        """
        params = {'user_id': user_id, 'offset': offset, 'limit': min(limit, 100)}

        try:
            result = self._request('getUserProfilePhotos', **params)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.warning(f"Failed to get user photos: {result.get('description')}")
                return None
        except Exception as e:
            logger.warning(f"Failed to get user photos: {e}")
            return None

    def delete_message(
        self,
        chat_id: str,
        message_id: int,
        **kwargs
    ) -> bool:
        """Delete a message.
        
        Args:
            chat_id: Target chat ID
            message_id: Message to delete
            **kwargs: Additional parameters
            
        Returns:
            True if successful
        """
        params = {'chat_id': chat_id, 'message_id': message_id, **kwargs}
        
        try:
            result = self._request('deleteMessage', **params)
            return result.get('ok', False)
        except requests.RequestException as e:
            logger.error(f"Failed to delete message: {e}")
            return False

    def set_my_commands(self, commands: list) -> bool:
        """Register the bot's command menu (the "/" hint list clients
        show). ``commands``: [{'command': 'start', 'description': ...}].
        """
        try:
            result = self._request('setMyCommands',
                                   commands=json.dumps(commands))
            if result.get('ok'):
                logger.info(f"Command menu set ({len(commands)} commands)")
                return True
            logger.error(f"setMyCommands failed: {result.get('description')}")
            return False
        except requests.RequestException as e:
            logger.error(f"setMyCommands failed: {e}")
            return False

    def set_chat_menu_button(
        self,
        chat_id: Optional[str] = None,
        menu_button: Optional[dict] = None
    ) -> bool:
        """Set menu button for a chat or default for all chats.
        
        Args:
            chat_id: Target chat ID (None for default button)
            menu_button: Menu button config, e.g.
                {"type": "web_app", "text": "Dashboard", "web_app": {"url": "..."}}
                
        Returns:
            True if successful
        """
        params = {}
        if chat_id:
            params['chat_id'] = chat_id
        if menu_button:
            params['menu_button'] = json.dumps(menu_button)
        
        try:
            result = self._request('setChatMenuButton', **params)
            if result.get('ok'):
                logger.info(f"Menu button set for chat {chat_id}")
                return True
            else:
                logger.error(f"Failed to set menu button: {result.get('description')}")
                return False
        except requests.RequestException as e:
            logger.error(f"Failed to set menu button: {e}")
            return False

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        parse_mode: Optional[str] = None,
        reply_markup: Optional[dict] = None
    ) -> Optional[dict]:
        """Edit message text.
        
        Args:
            chat_id: Target chat ID
            message_id: Message to edit
            text: New text
            parse_mode: Parse mode (HTML, Markdown)
            reply_markup: New keyboard markup (None to remove)
            
        Returns:
            Updated message dict or None
        """
        payload = {
            'chat_id': chat_id,
            'message_id': message_id,
            'text': text
        }
        if parse_mode:
            payload['parse_mode'] = parse_mode
        if reply_markup is not None:
            payload['reply_markup'] = json.dumps(reply_markup)
        
        try:
            result = self._request('editMessageText', **payload)
            if result.get('ok'):
                return result.get('result')
            else:
                logger.warning(f"Failed to edit message: {result}")
                return None
        except Exception as e:
            logger.error(f"Error editing message: {e}")
            return None
