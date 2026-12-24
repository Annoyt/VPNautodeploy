#!/usr/bin/env python3
"""The bot's watchdog (runs OUTSIDE entry: on the DE reserve node).

Everything that watches the service runs on entry and speaks through the
bot, so when the bot itself goes silent nobody is told: 19-20.11.2026 (the
tunnel jammed, ten hours), 21.11 and 25.11 (exit off). This oneshot (systemd
timer, every minute; IMPROVEMENT_PLAN G8 step 1, AGENTS.md §83,
docs/flows/11-monitoring-dpi.md parts 9 and 10):

  1. Asks the bot's /health by every configured path at once. On DE there
     are two: ``exit`` (the subscription mirror: Cloudflare -> Caddy on exit
     -> exit's control tunnel -> the bot) and ``de`` (a loopback port that
     DE's own tunnel carries to the bot's HTTPS listener, the hop's pinned
     certificate as the only trust anchor, §53).
  2. Makes one verdict of the answers:
       ok       every path answered;
       partial  the bot is alive, a path to it is down;
       mute     the bot answers but says the Bot API has given it no good
                answer for MUTE_AFTER_S (``telegram.ok_age_s`` in /health):
                its proxies are down, or its token is revoked;
       down     nothing answers.
  3. Says a verdict once: when it differs from what was last said and has
     held for CONFIRM_RUNS runs in a row (CONFIRM_RUNS_OK for a recovery).
     No repeats. The message goes straight from this host to the Bot API
     with the token of a SEPARATE bot; the main bot's token never leaves
     entry.
  4. Keeps its state in a file, so a reboot neither loses an open incident
     nor raises it again. A message Telegram did not take changes nothing:
     the next run tries again and says only what it sees itself, so this
     host's own network loss raises no false alarm.

Where the token comes from (part 10): the owner types it into the dashboard,
never into a terminal. Every run this script asks the bot for its settings
over the pinned path alone, with a key made on this host (the bot knows only
its sha256); it writes them to a file here and names the new version, and
the bot forgets the token. Root can also leave the settings in the manual
file, for the day the bot does not come back.

Config (JSON, written by scripts/install_bot_watchdog.sh):
    paths            [{name, label, url, kind: public|tunnel,
                       tls_name?, ca_file?, settings?}]
    state_dir        default: the unit's StateDirectory ($STATE_DIRECTORY)
    key_file         default: the unit's credential ``key``; run by hand as
                     root, the file ``key`` next to the config
    manual_settings  default: the unit's credential ``manual-settings``; by
                     hand, ``manual-settings.json`` next to the config
    telegram_api     default https://api.telegram.org

Standard library only; the unit runs a root-owned copy with ``python3 -I``.
"""

import hashlib
import http.client
import ipaddress
import json
import logging
import math
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from typing import Callable, Optional, Tuple

logger = logging.getLogger("bot-watchdog")

DEFAULT_CONFIG = "/etc/nekovpn-bot-watchdog/config.json"
DEFAULT_STATE_DIR = "/var/lib/nekovpn-bot-watchdog"
USER_AGENT = "nekovpn-bot-watchdog/1"
# The timer fires every 60 s and the unit kills a run at TimeoutStartSec, so
# every wait has a limit of its own and their sum stays under it: all paths
# together, each of the two settings requests, the hello and the verdict.
PATH_TIMEOUT_S = 8.0         # each step of one request: connect, TLS, the answer
RUN_DEADLINE_S = 20.0
SETTINGS_DEADLINE_S = 5.0
SEND_DEADLINE_S = 8.0
MAX_BODY = 64 * 1024
CONFIRM_RUNS = 2             # runs in a row before a failure is said
CONFIRM_RUNS_OK = 3          # ... before a recovery is said
STREAK_GAP_S = 180           # runs further apart are not "in a row"
MUTE_AFTER_S = 180           # Telegram silent for the bot this long = mute
TELEGRAM_API = "https://api.telegram.org"
MAX_PATHS = 4
STATE_VERSION = 1

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,15}")
TOKEN_RE = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,64}")
KEY_RE = re.compile(r"[0-9a-f]{64}")
VERSION_RE = re.compile(r"[\w.+-]{1,40}")
KINDS = ("public", "tunnel")


class ConfigError(Exception):
    pass


class PinUnreadable(Exception):
    """The pinned certificate of a path is missing or does not load."""


# ---- config -----------------------------------------------------------------

def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _endpoint(url, what: str) -> dict:
    """``url`` as what a request needs, or ConfigError. Plain http only to
    loopback: nothing this script sends may cross the internet in clear."""
    if not isinstance(url, str):
        raise ConfigError(f"{what}: not a string")
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ConfigError(f"{what}: not a URL") from None
    if scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ConfigError(f"{what}: not a plain http(s) URL")
    if scheme == "http" and not _is_loopback(host):
        raise ConfigError(f"{what}: plain http to another host")
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    return {"scheme": scheme, "host": host, "port": port or (443 if scheme == "https" else 80),
            "target": target}


def parse_config(doc) -> dict:
    """The config as the rest of the script uses it. Strict: an unknown key
    is a typo, and a typo here is a watchdog that looks elsewhere."""
    if not isinstance(doc, dict):
        raise ConfigError("the config is not an object")
    unknown = set(doc) - {"paths", "state_dir", "key_file", "manual_settings", "telegram_api"}
    if unknown:
        raise ConfigError(f"unknown keys: {sorted(unknown)}")
    raw = doc.get("paths")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PATHS:
        raise ConfigError(f"paths: a list of 1..{MAX_PATHS}")
    paths, seen = [], set()
    for i, p in enumerate(raw):
        what = f"paths[{i}]"
        if not isinstance(p, dict):
            raise ConfigError(f"{what}: not an object")
        unknown = set(p) - {"name", "label", "url", "kind", "tls_name", "ca_file", "settings"}
        if unknown:
            raise ConfigError(f"{what}: unknown keys {sorted(unknown)}")
        name = p.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name) or name in seen:
            raise ConfigError(f"{what}: name must be unique, a-z 0-9 '-', up to 16")
        seen.add(name)
        end = _endpoint(p.get("url"), f"{what}.url")
        label = p.get("label", name)
        if not isinstance(label, str) or not 1 <= len(label) <= 60 or "\n" in label:
            raise ConfigError(f"{what}.label: one line, up to 60")
        kind = p.get("kind", "public")
        if kind not in KINDS:
            raise ConfigError(f"{what}.kind: one of {KINDS}")
        tls_name, ca_file = p.get("tls_name"), p.get("ca_file")
        for key, value in (("tls_name", tls_name), ("ca_file", ca_file)):
            if value is not None and (not isinstance(value, str) or not value):
                raise ConfigError(f"{what}.{key}: a non-empty string")
            if value is not None and end["scheme"] != "https":
                raise ConfigError(f"{what}.{key}: only with an https url")
        settings = p.get("settings", False)
        if not isinstance(settings, bool):
            raise ConfigError(f"{what}.settings: true or false")
        # The key goes out and the token comes back by this path: only over
        # a pinned certificate (or loopback), never through a public CA's
        # chain, where a CDN in the middle reads both.
        if settings and not (ca_file or end["scheme"] == "http"):
            raise ConfigError(f"{what}: settings only over a pinned path (ca_file)")
        paths.append({"name": name, "label": label, "kind": kind, "tls_name": tls_name,
                      "ca_file": ca_file, "settings": settings, **end})
    if sum(p["settings"] for p in paths) > 1:
        raise ConfigError("paths: at most one carries the settings")
    api = _endpoint(doc.get("telegram_api", TELEGRAM_API), "telegram_api")
    out = {"paths": paths, "telegram_api": api}
    for key in ("state_dir", "key_file", "manual_settings"):
        value = doc.get(key)
        if value is not None and (not isinstance(value, str) or not value.startswith("/")):
            raise ConfigError(f"{key}: an absolute path")
        out[key] = value
    return out


def load_config(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror or e}") from None
    except ValueError:
        raise ConfigError(f"{path}: not JSON") from None
    cfg = parse_config(doc)
    # Under the unit both secrets are credentials (LoadCredential) and the
    # state is its StateDirectory. Run by hand, root reads the files the
    # credentials are loaded from, next to the config.
    cred = os.environ.get("CREDENTIALS_DIRECTORY", "")
    here = os.path.dirname(os.path.abspath(path))
    cfg["state_dir"] = (cfg["state_dir"] or os.environ.get("STATE_DIRECTORY", "").split(":")[0]
                        or DEFAULT_STATE_DIR)
    cfg["key_file"] = cfg["key_file"] or os.path.join(cred or here, "key")
    cfg["manual_settings"] = cfg["manual_settings"] or (
        os.path.join(cred, "manual-settings") if cred
        else os.path.join(here, "manual-settings.json"))
    return cfg


# ---- one request ------------------------------------------------------------

class _Conn(http.client.HTTPConnection):
    """A connection that owes nothing to the environment: no proxy
    variables, and TLS with the context and the name this script chose (the
    hop's certificate carries ``entry-hop.invalid``, while the tunnel is
    dialled at 127.0.0.1)."""

    def __init__(self, host, port, timeout, context=None, tls_name=None):
        super().__init__(host, port, timeout=timeout)
        self._context, self._tls_name = context, tls_name

    def connect(self):
        super().connect()
        if self._context is not None:
            self.sock = self._context.wrap_socket(
                self.sock, server_hostname=self._tls_name or self.host)


def _context(end: dict) -> Optional[ssl.SSLContext]:
    if end["scheme"] != "https":
        return None
    if end.get("ca_file"):
        # The pinned certificate is the only trust anchor: no system CA can
        # stand in for it, whatever it issued for that name or address.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        try:
            ctx.load_verify_locations(cafile=end["ca_file"])
        except (OSError, ssl.SSLError):
            # Not "the bot is down": this host lost its own pin.
            raise PinUnreadable(end["ca_file"]) from None
        return ctx
    return ssl.create_default_context()


def bounded(seconds: float, fn: Callable, *args, **kw):
    """``fn`` under a wall-clock limit. A socket timeout bounds each step
    (connect, handshake, every read), not the call; a run that outlives its
    unit's limit is killed before it stores what it saw."""
    box: dict = {}

    def work():
        try:
            box["value"] = fn(*args, **kw)
        except BaseException as e:  # noqa: BLE001: re-raised in the caller
            box["error"] = e

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"no answer in {seconds:g} s")
    if "error" in box:
        raise box["error"]
    return box["value"]


def fetch(end: dict, target: str, *, method: str = "GET", body: Optional[bytes] = None,
          headers: Optional[dict] = None, timeout: float = PATH_TIMEOUT_S) -> Tuple[int, bytes]:
    """One request to ``end``: ``(status, body)``. Raises what the socket,
    TLS or HTTP layer raised; no exception text carries the target."""
    conn = _Conn(end["host"], end["port"], timeout, _context(end), end.get("tls_name"))
    try:
        conn.request(method, target, body=body,
                     headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                              "Connection": "close", **(headers or {})})
        resp = conn.getresponse()
        return resp.status, resp.read(MAX_BODY + 1)
    finally:
        conn.close()


def why(exc: BaseException, kind: str = "public") -> str:
    """A failed request in the owner's words. On a tunnel path the kind of
    failure says where it broke: a closed local port is the tunnel itself,
    an accepted connection that dies or hangs is what lies behind it."""
    tunnel = kind == "tunnel"
    if isinstance(exc, PinUnreadable):
        return "закреплённый сертификат на DE не читается"
    if isinstance(exc, socket.gaierror):
        return "имя не находится"
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "сертификат не тот"
    if isinstance(exc, TimeoutError):
        return "таймаут: порт туннеля открыт, ответа нет" if tunnel else "таймаут"
    if isinstance(exc, ConnectionRefusedError):
        return "порт закрыт: туннель не поднят" if tunnel else "порт закрыт"
    if isinstance(exc, (ConnectionResetError, BrokenPipeError, ssl.SSLEOFError,
                        ssl.SSLZeroReturnError, http.client.RemoteDisconnected,
                        http.client.IncompleteRead)):
        return ("соединение оборвано: порт туннеля открыт, порт бота за ним закрыт"
                if tunnel else "соединение оборвано")
    if isinstance(exc, ssl.SSLError):
        return "ошибка TLS"
    if isinstance(exc, http.client.HTTPException):
        return "ответ не HTTP"
    if isinstance(exc, OSError):
        code = getattr(exc, "errno", None)
        name = os.strerror(code) if code else type(exc).__name__
        return f"нет связи: {name}"
    return f"ошибка: {type(exc).__name__}"


def _status_hint(status: int, kind: str) -> str:
    if kind != "public":
        return ""
    if 520 <= status <= 530:
        return ": Cloudflare не достучался до exit"
    if status in (502, 503, 504):
        return ": exit жив, до бота не достучался"
    return ""


def read_health(status: int, body: bytes, kind: str = "public") -> dict:
    """The bot's /health answer as ``{ok, reason, version, tg_age}``.
    Answered = HTTP 200 and ``status: healthy``; anything else is a failure
    with its reason."""
    doc = None
    if len(body) <= MAX_BODY:
        try:
            doc = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("status"), str):
        if status == 200:
            return _fail("ответ не похож на /health")
        return _fail(f"HTTP {status}{_status_hint(status, kind)}")
    word = doc["status"]
    if status != 200 or word != "healthy":
        word = word if VERSION_RE.fullmatch(word) else "?"
        return _fail(f"бот отвечает «{word}» (HTTP {status})")
    # deploy_to_entry.sh stamps "<sha> <time>": the sha is the version.
    version = doc.get("version")
    version = (version.split() or [""])[0] if isinstance(version, str) else ""
    version = version if VERSION_RE.fullmatch(version) else None
    age = None
    telegram = doc.get("telegram")
    if isinstance(telegram, dict):
        raw = telegram.get("ok_age_s")
        if isinstance(raw, (int, float)) and not isinstance(raw, bool) \
                and math.isfinite(raw) and raw >= 0:
            age = float(raw)
    return {"ok": True, "reason": "", "version": version, "tg_age": age}


def _fail(reason: str) -> dict:
    return {"ok": False, "reason": reason, "version": None, "tg_age": None}


def probe(path: dict, now: Optional[float] = None, get: Callable = fetch) -> dict:
    """One GET of the bot's /health by one path."""
    target = path["target"]
    if path["kind"] == "public":
        # A cached "healthy" from a CDN would be the worst answer there is.
        stamp = int(time.time() if now is None else now)
        target += ("&" if "?" in target else "?") + f"_={stamp}"
    try:
        status, body = get(path, target, headers={"Cache-Control": "no-cache"})
    except Exception as e:  # noqa: BLE001: every failure is a reason, never a crash
        return _fail(why(e, path["kind"]))
    return read_health(status, body, path["kind"])


def probe_all(paths: list, probe_one: Callable = probe, now: Optional[float] = None,
              deadline: float = RUN_DEADLINE_S) -> dict:
    """Every path at once; a path that has not finished by the deadline did
    not answer."""
    answers: dict = {}

    def work(p):
        try:
            answers[p["name"]] = probe_one(p, now)
        except Exception as e:  # noqa: BLE001
            answers[p["name"]] = _fail(f"ошибка: {type(e).__name__}")

    threads = [threading.Thread(target=work, args=(p,), daemon=True) for p in paths]
    for t in threads:
        t.start()
    end = time.monotonic() + deadline
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    return {p["name"]: dict(answers.get(p["name"]) or _fail(f"не ответил за {int(deadline)} с"))
            for p in paths}


# ---- the verdict and its streak ---------------------------------------------

def verdict(answers: dict) -> str:
    """``ok`` | ``partial:<failed>`` | ``mute:<failed>`` | ``down``. The
    failed paths are part of the key: a second path going down under an open
    incident is news."""
    failed = sorted(n for n, a in answers.items() if not a["ok"])
    alive = [a for a in answers.values() if a["ok"]]
    if not alive:
        return "down"
    ages = [a["tg_age"] for a in alive if a.get("tg_age") is not None]
    if ages and min(ages) >= MUTE_AFTER_S:
        return "mute:" + ",".join(failed)
    if failed:
        return "partial:" + ",".join(failed)
    return "ok"


def kind_of(key: str) -> str:
    return key.split(":", 1)[0]


def fresh_state() -> dict:
    return {"v": STATE_VERSION, "paths": {}, "candidate": None,
            "announced": {"key": "ok", "ts": 0, "incident_since": None},
            "hello_version": None}


def load_state(path: str) -> dict:
    """The state file, or a fresh state when it is missing or not ours. A
    damaged file costs at most one repeated message."""
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return fresh_state()
    except (OSError, ValueError) as e:
        logger.warning(f"state file unreadable ({type(e).__name__}): starting fresh")
        return fresh_state()
    if not isinstance(state, dict) or state.get("v") != STATE_VERSION \
            or not isinstance(state.get("paths"), dict) \
            or not isinstance(state.get("announced"), dict) \
            or not isinstance(state["announced"].get("key"), str) \
            or not isinstance(state.get("candidate"), (dict, type(None))):
        logger.warning("state file is not this version's: starting fresh")
        return fresh_state()
    return state


def _write_private(path: str, data: bytes) -> None:
    """Whole or not at all, and never readable by another account."""
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_state(path: str, state: dict) -> None:
    _write_private(path, json.dumps(state, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def advance(state: dict, answers: dict, now: float) -> str:
    """Fold this run's answers into the state: each path's "since", and the
    streak of equal verdicts. Returns this run's verdict."""
    old_paths = state.get("paths") or {}
    paths = {}
    for name, a in answers.items():
        old = old_paths.get(name)
        same = isinstance(old, dict) and bool(old.get("ok")) == a["ok"] \
            and isinstance(old.get("since"), (int, float))
        paths[name] = {"ok": a["ok"], "since": old["since"] if same else now,
                       "reason": a.get("reason") or "", "version": a.get("version")}
    state["paths"] = paths
    ages = [a["tg_age"] for a in answers.values() if a["ok"] and a.get("tg_age") is not None]
    state["tg_age"] = min(ages) if ages else None
    key = verdict(answers)
    cand = state.get("candidate")
    in_a_row = isinstance(cand, dict) and cand.get("key") == key \
        and isinstance(cand.get("last_ts"), (int, float)) \
        and 0 <= now - cand["last_ts"] <= STREAK_GAP_S
    if in_a_row:
        cand = {**cand, "runs": int(cand.get("runs", 0)) + 1, "last_ts": now}
    else:
        cand = {"key": key, "runs": 1, "first_ts": now, "last_ts": now}
    state["candidate"] = cand
    return key


def due(state: dict) -> Optional[str]:
    """The verdict to say now, or None: it is not what was last said, and it
    has held long enough. Only ever this run's own verdict."""
    cand = state.get("candidate")
    if not isinstance(cand, dict):
        return None
    key = cand["key"]
    if key == state["announced"].get("key", "ok"):
        return None
    need = CONFIRM_RUNS_OK if key == "ok" else CONFIRM_RUNS
    return key if cand.get("runs", 0) >= need else None


def mark_announced(state: dict, key: str, now: float) -> None:
    said = state["announced"]
    if key == "ok":
        incident = None
    elif said.get("key", "ok") == "ok" or said.get("incident_since") is None:
        incident = state["candidate"]["first_ts"]
    else:
        incident = said["incident_since"]
    state["announced"] = {"key": key, "ts": now, "incident_since": incident}


# ---- the words --------------------------------------------------------------

def clock(ts: float, now: float) -> str:
    """HH:MM UTC today, DD.MM HH:MM UTC any other day (as the bot's cards)."""
    t, n = time.gmtime(ts), time.gmtime(now)
    if (t.tm_year, t.tm_yday) == (n.tm_year, n.tm_yday):
        return time.strftime("%H:%M UTC", t)
    return time.strftime("%d.%m %H:%M UTC", t)


def lasted(seconds: float) -> str:
    minutes = int(max(0.0, seconds) // 60)
    if minutes < 1:
        return "меньше минуты"
    if minutes < 60:
        return f"{minutes} мин"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} ч {minutes:02d} мин"
    days, hours = divmod(hours, 24)
    return f"{days} д {hours} ч"


def path_lines(state: dict, paths: list, now: float, versions: bool = False) -> list:
    lines = []
    for p in paths:
        row = (state.get("paths") or {}).get(p["name"]) or {}
        if row.get("ok"):
            tail = f", версия {row['version']}" if versions and row.get("version") else ""
            lines.append(f"• {p['label']}: отвечает{tail}")
        else:
            since = row.get("since")
            when = f" с {clock(since, now)}" if isinstance(since, (int, float)) else ""
            reason = f" — {row['reason']}" if row.get("reason") else ""
            lines.append(f"• {p['label']}: не отвечает{when}{reason}")
    return lines


def compose(state: dict, key: str, paths: list, now: float) -> str:
    """The message for a verdict about to be said."""
    kind = kind_of(key)
    before = kind_of(state["announced"].get("key", "ok"))
    failed = [n for n in key.split(":", 1)[1].split(",") if n] if ":" in key else []
    if kind == "ok":
        head = ("✅ Telegram снова отвечает боту, и бот отвечает по всем путям."
                if before == "mute" else "✅ Бот снова отвечает по всем путям.")
        since = state["announced"].get("incident_since")
        if isinstance(since, (int, float)):
            head += f" Сбой длился {lasted(state['candidate']['first_ts'] - since)}."
    elif kind == "down":
        head = "🔴 Бот не отвечает ни по одному пути."
    elif kind == "mute":
        age = state.get("tg_age")
        how_long = f" уже {lasted(age)}" if isinstance(age, (int, float)) else ""
        # "does not answer it": a dead proxy and a revoked token read the
        # same from here, and either way the bot's own alerts do not arrive.
        head = (f"🟠 Бот жив, но Telegram не отвечает ему{how_long}. "
                f"Его тревоги сейчас не приходят.")
    else:
        what = ("один путь к нему" if len(failed) == 1 else f"{len(failed)} пути к нему")
        lies = "лежит" if len(failed) == 1 else "лежат"
        if before == "down":
            head = f"🟡 Бот снова отвечает, но {what} ещё {lies}."
        elif before == "mute":
            head = f"🟡 Telegram снова отвечает боту, но {what} {lies}."
        else:
            head = f"🟡 Бот жив, но {what} {lies}."
    return "\n".join([head, *path_lines(state, paths, now)])


def hello(state: dict, paths: list, now: float) -> str:
    return "\n".join(["🛡 Сторож бота подключён: пишу с DE в этот топик.",
                      *path_lines(state, paths, now, versions=True)])


# ---- the settings: the token, the chat, the topic ---------------------------

def clean_settings(doc) -> Optional[dict]:
    """``doc`` as settings, or None when it is not: ``version`` and
    ``chat_id`` are a must, the token may still be on its way."""
    if not isinstance(doc, dict):
        return None
    version, chat, thread, token = (doc.get("version", 0), doc.get("chat_id"),
                                    doc.get("thread_id"), doc.get("token"))
    ints = [version, chat] + ([thread] if thread is not None else [])
    if any(not isinstance(v, int) or isinstance(v, bool) for v in ints) or version < 0:
        return None
    if token is not None and (not isinstance(token, str) or not TOKEN_RE.fullmatch(token)):
        return None
    return {"version": version, "chat_id": chat, "thread_id": thread, "token": token}


def usable(settings: Optional[dict]) -> bool:
    return bool(settings and settings.get("token") and settings.get("chat_id"))


def _read_json(path: Optional[str]):
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning(f"{os.path.basename(path)} unreadable ({type(e).__name__})")
        return None


def settings_path(cfg: dict) -> str:
    return os.path.join(cfg["state_dir"], "settings.json")


def load_settings(cfg: dict) -> Tuple[Optional[dict], str]:
    """``(settings, where from)``. Root's manual file wins when it holds a
    token: it is there for the day the bot is gone."""
    raw = _read_json(cfg.get("manual_settings"))
    manual = clean_settings(raw)
    if usable(manual):
        return manual, "manual"
    if raw not in (None, {}):
        logger.warning("the manual settings file is not usable (chat_id, token): ignored")
    return clean_settings(_read_json(settings_path(cfg))), "bot"


def read_key(cfg: dict) -> Optional[str]:
    path = cfg.get("key_file")
    if not path:
        return None
    try:
        with open(path, encoding="ascii") as f:
            key = f.read().strip()
    except (OSError, ValueError):
        return None
    return key if KEY_RE.fullmatch(key) else None


def fingerprint(key: str) -> str:
    """What the bot is given instead of the key: the owner pastes it into
    the dashboard, and the bot compares it with the sha256 of what each
    request presents."""
    return hashlib.sha256(key.encode("ascii")).hexdigest()


def ask_settings(path: dict, key: str, have: int, get: Callable = fetch) -> Tuple[Optional[dict], str]:
    """GET the bot's settings for this watchdog: ``(doc, note)``. The key
    rides in a header, never in the target (§65)."""
    try:
        status, body = bounded(SETTINGS_DEADLINE_S, get, path,
                               f"/api/watchdog/settings?have={int(have)}",
                               headers={"Authorization": f"NekoWatchdog {key}",
                                        "Cache-Control": "no-store"})
    except Exception as e:  # noqa: BLE001
        return None, why(e, path["kind"])
    if status == 404:
        return None, "off"            # the bot has no fingerprint yet, or is older
    if status == 403:
        return None, "refused"
    if status != 200:
        return None, f"HTTP {status}"
    try:
        doc = json.loads(body.decode("utf-8")) if len(body) <= MAX_BODY else None
    except (UnicodeDecodeError, ValueError):
        doc = None
    if not isinstance(doc, dict) or not isinstance(doc.get("version"), int) \
            or isinstance(doc.get("version"), bool):
        return None, "not an answer"
    return doc, "ok"


def pull_settings(cfg: dict, have: Optional[dict], key: str,
                  get: Callable = fetch) -> Tuple[Optional[dict], str]:
    """Ask the bot; when it has a newer version, write it here and name it
    back, so the bot can forget the token. ``(new settings or None, note)``."""
    path = next((p for p in cfg["paths"] if p["settings"]), None)
    if path is None:
        return None, "no settings path"
    mine = have["version"] if have else 0
    doc, note = ask_settings(path, key, mine, get)
    if doc is None:
        return None, note
    if doc["version"] <= mine:
        return None, "current"
    new = clean_settings({"version": doc["version"], "chat_id": doc.get("chat_id"),
                          "thread_id": doc.get("thread_id"),
                          "token": doc.get("token") or (have or {}).get("token")})
    if new is None:
        return None, "not settings"
    _write_private(settings_path(cfg), json.dumps(new).encode("utf-8"))
    # The same run names the version it now holds: the bot keeps the token
    # only until it hears this. A lost answer here costs nothing: the next
    # run names it again.
    ask_settings(path, key, new["version"], get)
    return new, "new"


# ---- Telegram ---------------------------------------------------------------

def send(api: dict, settings: dict, text: str, post: Callable = fetch) -> Tuple[bool, str]:
    """sendMessage with the watchdog bot's token: ``(taken, why not)``. The
    token is in the request's target and nowhere else: no log line and no
    reason carries it."""
    payload = {"chat_id": settings["chat_id"], "text": text,
               "link_preview_options": {"is_disabled": True}}
    if settings.get("thread_id"):
        payload["message_thread_id"] = settings["thread_id"]
    try:
        status, body = bounded(SEND_DEADLINE_S, post, api,
                               f"/bot{settings['token']}/sendMessage", method="POST",
                               body=json.dumps(payload).encode("utf-8"),
                               headers={"Content-Type": "application/json"})
    except Exception as e:  # noqa: BLE001
        return False, why(e)
    try:
        doc = json.loads(body.decode("utf-8")) if len(body) <= MAX_BODY else {}
    except (UnicodeDecodeError, ValueError):
        doc = {}
    if status == 200 and isinstance(doc, dict) and doc.get("ok") is True:
        return True, ""
    description = doc.get("description") if isinstance(doc, dict) else None
    token = settings["token"]
    tail = f": {str(description).replace(token, '[token]')[:200]}" if description else ""
    return False, f"Telegram HTTP {status}{tail}"


# ---- one run ----------------------------------------------------------------

def state_path(cfg: dict) -> str:
    return os.path.join(cfg["state_dir"], "state.json")


def run_once(cfg: dict, now: Optional[float] = None, *, probe_one: Callable = probe,
             get: Callable = fetch, post: Callable = fetch) -> int:
    now = time.time() if now is None else now
    if not cfg.get("state_dir") or not os.path.isdir(cfg["state_dir"]):
        logger.error("no state directory (state_dir in the config, or the unit's StateDirectory)")
        return 2
    state = load_state(state_path(cfg))
    answers = probe_all(cfg["paths"], probe_one, now)
    key = advance(state, answers, now)
    # What this run saw is stored before anything slow: a run killed while
    # Telegram hangs must not lose its place in the streak.
    save_state(state_path(cfg), state)

    settings, source = load_settings(cfg)
    carrier = next((p for p in cfg["paths"] if p["settings"]), None)
    secret = read_key(cfg)
    if source == "bot" and carrier and secret and answers[carrier["name"]]["ok"]:
        new, note = pull_settings(cfg, settings, secret, get)
        if new is not None:
            settings = new
            logger.info(f"settings version {new['version']} taken from the bot"
                        f"{'' if new.get('token') else ' (no token in them yet)'}")
        elif note == "refused":
            logger.warning("the bot refused the watchdog's key: paste its fingerprint "
                           "into the dashboard (install_bot_watchdog.sh --fingerprint)")
        elif note not in ("current", "off"):
            logger.warning(f"settings not read: {note}")

    if usable(settings) and settings["version"] != state.get("hello_version"):
        taken, why_not = send(cfg["telegram_api"], settings, hello(state, cfg["paths"], now), post)
        if taken:
            state["hello_version"] = settings["version"]
        else:
            logger.warning(f"hello not delivered: {why_not}")

    say = due(state)
    if say and not usable(settings):
        logger.warning(f"nothing to say it with: verdict {say} is not announced "
                       f"(no token and topic here yet)")
    elif say:
        taken, why_not = send(cfg["telegram_api"], settings,
                              compose(state, say, cfg["paths"], now), post)
        if taken:
            mark_announced(state, say, now)
            logger.info(f"announced: {say}")
        else:
            logger.warning(f"not delivered, said again next run: {why_not}")

    save_state(state_path(cfg), state)
    if key != "ok" or say:
        seen = "; ".join(f"{n}: {'ok' if a['ok'] else a['reason']}" for n, a in answers.items())
        logger.info(f"verdict {key}, run {state['candidate']['runs']} in a row, "
                    f"announced {state['announced']['key']} ({seen})")
    return 0


def check(cfg: dict, out=sys.stdout) -> int:
    """One look by every path, printed; nothing is stored or sent."""
    answers = probe_all(cfg["paths"])
    for p in cfg["paths"]:
        a = answers[p["name"]]
        tail = (f"отвечает{', версия ' + a['version'] if a['version'] else ''}"
                if a["ok"] else f"не отвечает — {a['reason']}")
        print(f"{p['name']} ({p['label']}): {tail}", file=out)
    print(f"вердикт: {verdict(answers)}", file=out)
    return 0 if verdict(answers) == "ok" else 1


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    config = os.environ.get("BOT_WATCHDOG_CONFIG", DEFAULT_CONFIG)
    if "--config" in argv:
        i = argv.index("--config")
        if i + 1 >= len(argv):
            print("usage: bot_watchdog.py [run|check|check-config|fingerprint|say-test|"
                  "clear-manual] [--config FILE]", file=sys.stderr)
            return 2
        config = argv[i + 1]
        del argv[i:i + 2]
    command = argv[0] if argv else "run"
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    try:
        cfg = load_config(config)
    except ConfigError as e:
        print(f"config: {e}", file=sys.stderr)
        return 2
    if command == "check-config":
        print(f"ok: {len(cfg['paths'])} paths ({', '.join(p['name'] for p in cfg['paths'])})")
        return 0
    if command == "check":
        return check(cfg)
    if command == "fingerprint":
        secret = read_key(cfg)
        if not secret:
            print("no key here (key_file, or the unit's credential)", file=sys.stderr)
            return 2
        print(fingerprint(secret))
        return 0
    if command == "say-test":
        settings, source = load_settings(cfg)
        if not usable(settings):
            print("no token and topic here yet", file=sys.stderr)
            return 1
        taken, why_not = send(cfg["telegram_api"], settings,
                              f"🛡 Сторож бота: проверка связи с DE (настройки: {source}).")
        print("delivered" if taken else f"not delivered: {why_not}")
        return 0 if taken else 1
    if command == "clear-manual":
        # The unit loads this file as a credential and does not start
        # without it: it is emptied, never removed.
        _write_private(cfg["manual_settings"], b"{}\n")
        print("the manual settings are empty: the bot's settings are used again")
        return 0
    if command == "run":
        return run_once(cfg)
    print(f"unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
