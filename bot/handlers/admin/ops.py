"""Operational admin commands: status, protocols, cascade, find, recent, repair, topics, quota, expire, whoami.

These cover the gap between the dashboard (rich UI, mouse-friendly) and
inline ops where you just need a quick text answer in the same forum
topic — e.g. "what's the bot's RAM right now", "find user with uuid
starting with abc", "set @ivan's quota to 50", "which protocol is dead".
"""

import html
import importlib
import inspect
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from bot.config.constants import BYTES_PER_GB
from .base import AdminHandlerBase
from bot.utils.user_label import user_label
from bot.services import exit_direct, probe_rules, units

logger = logging.getLogger(__name__)


def _fmt_bytes(n: float) -> str:
    """Render bytes as GB / MB / KB."""
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(n)} B"


def _fmt_uptime(seconds: float) -> str:
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, _ = divmod(s, 60)
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    if m or not parts:
        parts.append(f"{m}m")
    return " ".join(parts)


# ----- /protocols helpers -----
# Twins of the closures inside alert_manager.build_default_checks (they
# are not importable from there). Keep the semantics identical: the card
# and the pager must agree on what "alive" and "how long" mean.

def _probe_alive(row) -> bool:
    """LIVENESS RULE. The tunnel carried something if the probe either
    succeeded or failed AFTER a round trip (a latency means bytes came
    back — e.g. an HTTP 418 from a site that blocks our exit IP). Only
    "nothing ever connected" leaves both empty, which is what the
    2026-09-01 outage rows looked like."""
    status, latency = row[0], row[1]
    return latency is not None or status == 'ok'


def _minutes_since(ts_str, now: datetime) -> float:
    """Minutes between an ISO-UTC-naive timestamp string and ``now``;
    ``inf`` when unparsable so callers can treat it as 'never'."""
    try:
        ts = datetime.fromisoformat(str(ts_str).replace('Z', ''))
    except (TypeError, ValueError):
        return float('inf')
    return max(0.0, (now - ts).total_seconds() / 60.0)


def _humanize_minutes(mins: float) -> str:
    if mins == float('inf'):
        return '—'
    mins = int(mins)
    if mins < 60:
        return f"{mins} мин"
    hours, mins = divmod(mins, 60)
    if hours < 24:
        return f"{hours} ч {mins:02d} мин"
    days, hours = divmod(hours, 24)
    return f"{days} д {hours} ч"


def probe_verdict(info: Optional[dict], *, min_samples: int) -> str:
    """The /protocols judgement of one protocol's probe window (the dict
    ``read_probe_state`` builds per tag), shared with the user-facing
    /sos summary so the card and what users are told cannot disagree.
    The window verdict is ``probe_rules.judge_window`` — the pager's and
    the monitor's (IMPROVEMENT_PLAN F, B5):

    ``down``     no sign of life across the window — protocol_down;
    ``degraded`` the tunnel comes up but fewer than a quarter of the
                 window's probes succeed — protocol_down:<tag>:degraded;
    ``silent``   the window is not judged bad yet, but the newest full run
                 had not a single ok: possibly the first minutes of an
                 outage (``probe_rules.last_run_dark``), never a verdict;
    ``ok``       otherwise;
    ``unknown``  no rows in the window at all.

    ``min_samples`` is kept for the callers; the threshold is the shared
    one (``probe_rules.PROBE_MIN_SAMPLES``).
    """
    if not info:
        return 'unknown'
    window = info.get('window') or {}
    verdict = window.get('verdict')
    if verdict == probe_rules.VERDICT_DARK:
        return 'down'
    if verdict == probe_rules.VERDICT_DEGRADED:
        return 'degraded'
    if info.get('last_run_dark'):
        return 'silent'
    return 'ok'


def _format_probe_line(tag: str, info: Optional[dict], now: datetime,
                       *, window_h: int, min_samples: int) -> str:
    """One card line per protocol, by ``probe_verdict``, in order of
    severity: 🔴 down · 🟡 silent / degraded · 🟢 ok · ⚪ no rows."""
    verdict = probe_verdict(info, min_samples=min_samples)
    if verdict == 'unknown':
        return f"⚪ <b>{tag}</b> — нет проб за {window_h} ч"
    rate = f"{info['last_ok']}/{info['last_n']} ok"
    if verdict == 'down':
        since = info.get('last_alive_ts')
        how_long = (_humanize_minutes(_minutes_since(since, now))
                    if since else 'всё время наблюдений')
        return (f"🔴 <b>{tag}</b> — {rate}, лежит {how_long} "
                f"(ни одного ответа за {info['rows']} попыток)")
    bulk = _bulk_note(info.get('bulk'))
    if verdict == 'silent':
        return f"🟡 <b>{tag}</b> — {rate}, последний прогон без единого ответа{bulk}"
    if verdict == 'degraded':
        window = info.get('window') or {}
        return (f"🟡 <b>{tag}</b> — {rate}, деградация: ok {window.get('ok')}/"
                f"{window.get('n')} ({probe_rules.degraded_threshold_text()}){bulk}")
    return f"🟢 <b>{tag}</b> — {rate}{bulk}"


def _format_off_line(tag: str, info: Optional[dict]) -> str:
    """A protocol switched off in the cascade (``probe_rules.operator_disabled``,
    the pager's and the monitor's rule): no verdict, nothing pages, so no
    red line either. The newest run stays as a fact. An opt-in protocol
    nobody switched on (xhr) is dark by construction: its server lists
    nobody until it is on."""
    if not info:
        return f"⏸ <b>{tag}</b> — выключен в каскаде, проб нет"
    return (f"⏸ <b>{tag}</b> — выключен в каскаде, алертов нет; "
            f"последний прогон {info['last_ok']}/{info['last_n']} ok")


def _bulk_note(bulk) -> str:
    """The newest bulk probe (B1) in a few words: nothing when it passed,
    "128 КБ за 0,4 с" style is noise on a green card."""
    if not bulk:
        return ''
    status, got = bulk[0], int(bulk[1] or 0)
    if status == 'ok':
        return ''
    if status == 'partial':
        return f"; объёмная проба оборвалась на {got // 1024} КБ"
    return f"; объёмная проба: {status}"


def read_probe_state(db, config, now: datetime, *, window_h: int,
                     runs: int) -> dict:
    """Newest ``runs`` runs per protocol from outbound_health.

    A "run" is one row per target domain (HealthChecker writes them
    with per-row timestamps, so runs are recovered by count, exactly
    as the alert check does). Tags = what HealthChecker probes on
    THIS deployment (config-driven: hy2t only with HY2T_PORT) so a
    protocol with NO rows at all still gets a line, plus whatever
    else has rows in the window — a tag added to the checker shows
    up here without a code change. Shared by /protocols and /sos.
    ``disabled`` = the protocols switched off in the cascade
    (``probe_rules.operator_disabled``, the pager's rule).
    """
    try:
        from bot.services.health_checker import HealthChecker as _HC
        expected = _HC.probe_tags_for(config)
        per_run = len(_HC.TARGET_DOMAINS)
    except Exception:      # keep the card alive even if that import breaks
        expected, per_run = ['reality', 'hy2', 'ws', 'stls'], 10

    cutoff = (now - timedelta(hours=window_h)).isoformat()
    limit = runs * per_run
    per_tag: dict = {}
    with db._connect() as conn:
        newest = conn.execute(
            "SELECT MAX(ts) FROM outbound_health").fetchone()[0]
        seen = [r[0] for r in conn.execute(
            "SELECT DISTINCT outbound_tag FROM outbound_health WHERE ts >= ?",
            (cutoff,)).fetchall()]
        tags = expected + sorted(t for t in seen if t not in expected)
        for tag in tags:
            rows = conn.execute(
                "SELECT status, latency_ms, ts FROM outbound_health "
                "WHERE outbound_tag = ? AND ts >= ? "
                "ORDER BY ts DESC LIMIT ?",
                (tag, cutoff, limit),
            ).fetchall()
            if not rows:
                continue
            last_run = rows[:per_run]
            info = {
                'rows': len(rows),
                'alive_window': sum(1 for r in rows if _probe_alive(r)),
                'last_n': len(last_run),
                'last_ok': sum(1 for r in last_run if r[0] == 'ok'),
                'last_alive': sum(1 for r in last_run if _probe_alive(r)),
                'last_alive_ts': None,
                # The shared verdicts (probe_rules, B5).
                'window': probe_rules.judge_window(rows),
                'last_run_dark': probe_rules.last_run_dark(rows),
                'bulk': None,
            }
            if info['alive_window'] == 0:
                # "How long" is anchored on the last row that showed
                # life — looked up only for dark tags (rare).
                info['last_alive_ts'] = conn.execute(
                    "SELECT MAX(ts) FROM outbound_health WHERE "
                    "outbound_tag = ? AND (latency_ms IS NOT NULL "
                    "OR status = 'ok')",
                    (tag,),
                ).fetchone()[0]
            try:
                bulk = conn.execute(
                    "SELECT status, bytes, duration_ms FROM outbound_bulk "
                    "WHERE outbound_tag = ? AND ts >= ? ORDER BY ts DESC LIMIT 1",
                    (tag, cutoff),
                ).fetchone()
            except Exception:       # an old db without the table
                bulk = None
            info['bulk'] = tuple(bulk) if bulk else None
            per_tag[tag] = info
        # Read in the same connection as the rows, as the pager does.
        try:
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'cascade_protocol_order'"
            ).fetchone()
            cascade = row[0] if row else None
        except Exception:       # unreadable: only the opt-in protocols are off
            cascade = None
    return {'newest': newest, 'tags': tags, 'per_tag': per_tag,
            'disabled': probe_rules.operator_disabled(cascade)}


# ----- /cascade helpers -----
# app_settings keys shared with bot/services/dpi_monitor.py (the writer)
# and MyKeyAnswerHandler.get_auto_demotions (the reader on the /sub
# path). The command and the dashboard endpoint parse the keys HERE,
# not through the monitor: the operator must see the truth — and be
# able to undo it — precisely when the monitor module is the thing
# that is broken or missing. The JSON shapes are the contract:
#   cascade_auto      {"global": {proto: {"since", "reason", "evidence"}},
#                      "asn": {"AS31133": {proto: {...}}}}
#                     reason = the rule id the monitor keys hysteresis on
#                     (probe_dark, reality_asn, …); evidence = the human
#                     sentence. The card shows evidence — an operator
#                     reading "probe_dark" at 03:00 learns nothing.
#   dpi_monitor_state {"targets": {...}, "last_run": iso, "runs": int}
#   dpi_monitor_enabled  "1" / "0" (absent = Settings.DPI_MONITOR_ENABLED)
CASCADE_AUTO_KEY = 'cascade_auto'
DPI_MONITOR_STATE_KEY = 'dpi_monitor_state'
DPI_MONITOR_ENABLED_KEY = 'dpi_monitor_enabled'


def _load_json_dict(db, key: str) -> dict:
    """A JSON-object setting, or ``{}`` when missing / not JSON / not
    an object. The keys are hand-editable in an emergency, so a typo
    in one must degrade to "nothing auto-demoted", never take the
    operator surface (or the /sub path) down with it."""
    try:
        raw = db.get_setting(key)
    except Exception as e:      # get_setting already swallows sqlite errors; mocks may not
        logger.warning(f"get_setting({key!r}) failed: {e}")
        return {}
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning(f"{key}: not valid JSON, treating as empty")
        return {}
    return parsed if isinstance(parsed, dict) else {}


def load_cascade_auto(db) -> dict:
    """Effective DPIMonitor demotions, normalised so every level is a
    dict of dicts: ``{'global': {proto: meta}, 'asn': {'AS…': {proto:
    meta}}}``. ASN keys are upper-cased and ASNs with no protocols are
    dropped (the monitor may leave an empty map behind after a
    restore)."""
    raw = _load_json_dict(db, CASCADE_AUTO_KEY)

    def _protos(m) -> dict:
        if not isinstance(m, dict):
            return {}
        return {str(p): (v if isinstance(v, dict) else {}) for p, v in m.items()}

    per_asn = raw.get('asn')
    asn_map = {}
    if isinstance(per_asn, dict):
        for a, m in per_asn.items():
            protos = _protos(m)
            if protos:
                asn_map[str(a).upper()] = protos
    return {'global': _protos(raw.get('global')), 'asn': asn_map}


def load_dpi_monitor_state(db) -> dict:
    return _load_json_dict(db, DPI_MONITOR_STATE_KEY)


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ('0', 'false', 'off', 'no', '')


def dpi_monitor_enabled(db, config) -> bool:
    """Mirror of DPIMonitor.is_enabled (keep in step — the card and the
    job must never disagree about whether the monitor acts): the
    app_settings flag wins because /cascade on|off writes it, and a set
    flag means ON only when it is exactly ``'1'`` (a hand-typed 'true'
    keeps the job off, so the card must say off too); the env default
    (Settings.DPI_MONITOR_ENABLED, bool or '1'/'0'/true/false) applies
    until the operator has ever toggled; absent both = enabled."""
    try:
        raw = db.get_setting(DPI_MONITOR_ENABLED_KEY)
    except Exception:
        raw = None
    if isinstance(raw, str) and raw.strip():
        return raw.strip() == '1'
    return _truthy(getattr(config, 'DPI_MONITOR_ENABLED', '1'))


def _why(meta: dict) -> str:
    """Human reason of one demotion: the monitor's ``evidence`` sentence,
    falling back to ``reason`` (the rule id) for a hand-written or
    older entry, ``?`` when neither is there."""
    if not isinstance(meta, dict):
        return '?'
    return str(meta.get('evidence') or meta.get('reason') or '?')


def _fmt_since(iso, now: datetime) -> str:
    """``HH:MM UTC`` for today, ``DD.MM HH:MM UTC`` when older — a
    demotion that has been in effect for days must read as such, not
    look like it happened this afternoon."""
    s = str(iso or '')
    if len(s) < 16:
        return s or '?'
    hhmm = s[11:16]
    if s[:10] == now.strftime('%Y-%m-%d'):
        return f"{hhmm} UTC"
    return f"{s[8:10]}.{s[5:7]} {hhmm} UTC"


def _partition_demoted(order, demoted) -> list:
    """Stable partition: healthy first, auto-demoted after, relative
    order preserved inside each half — the same merge
    MyKeyAnswerHandler.get_cascade_order applies on the /sub path
    (never removes a protocol, only sinks it). Idempotent, so the card
    is right whether or not the order it starts from already had the
    merge applied."""
    order = list(order)
    return ([p for p in order if p not in demoted]
            + [p for p in order if p in demoted])


# ----- /lockdown helpers -----
# Whitelist / shutdown mode (IMPROVEMENT_PLAN B1+B5). Owned by
# bot/services/lockdown.py; the key layout is mirrored here so the
# operator's switch keeps working with that module missing or broken —
# the command that turns an emergency mode on and off must not depend
# on the code it controls (same stance as /cascade reset vs DPIMonitor).
#   lockdown_mode  {"mode": "auto"|"on"|"off", "active": bool,
#                   "since": iso|null,
#                   "by": "admin:<id>"|"auto:probe_signature"|"system",
#                   "reason": str, "streak_on": int, "streak_off": int,
#                   "last_change": iso|null}
#                  mode = who decides (auto = the probe-signature detector
#                  run from DPIMonitor's 10-min tick; on/off = pinned by
#                  the operator — the detector keeps counting but never
#                  flips); active = what get_cascade_order and /sub act
#                  on. Missing / bad JSON = mode auto, inactive.
#   cascade_lockdown  optional JSON list — the operator's own lockdown
#                  order; unknown names dropped, empty = LOCKDOWN_ORDER.
LOCKDOWN_MODE_KEY = 'lockdown_mode'
LOCKDOWN_ORDER_KEY = 'cascade_lockdown'
LOCKDOWN_MODES = ('auto', 'on', 'off')
# Mirror of lockdown.LOCKDOWN_ORDER: CF-fronted first (Cloudflare
# survives a whitelist, our entry IP does not), TCP-direct next, UDP
# last (UDP dies first under throttling). Used only when the module is
# not importable.
LOCKDOWN_ORDER_DEFAULT = ('ws', 'stls', 'reality', 'hy2', 'hy2t')
# Detector hysteresis (lockdown.evaluate_lockdown), shown on the card
# so the operator reads "1/2" as "one more bad tick and it flips":
# 2 consecutive 10-min evaluations with the signature → on, 12 healthy
# ones (~2 h) → off.
LOCKDOWN_ON_AFTER = 2
LOCKDOWN_OFF_AFTER = 12
_LOCKDOWN_CONTRACT = ('load_lockdown', 'set_mode', 'is_lockdown_active',
                      'LOCKDOWN_ORDER', 'apply_lockdown_order')


def _lockdown_module():
    """bot.services.lockdown when importable AND complete (every name
    of _LOCKDOWN_CONTRACT present), else None → the direct-key path."""
    try:
        mod = importlib.import_module('bot.services.lockdown')
    except ImportError:
        return None
    if not all(hasattr(mod, n) for n in _LOCKDOWN_CONTRACT):
        logger.warning("bot.services.lockdown lacks part of the contract; "
                       "/lockdown reads/writes the key directly")
        return None
    return mod


def _lockdown_default_state() -> dict:
    return {'mode': 'auto', 'active': False, 'since': None, 'by': 'system',
            'reason': '', 'streak_on': 0, 'streak_off': 0, 'last_change': None}


def _normalize_lockdown(raw) -> dict:
    """Coerce whatever is in the key (hand-edits included) to the
    documented shape: unknown mode → auto, a string ``active`` parsed
    like a flag, streaks → non-negative ints. Never raises."""
    st = _lockdown_default_state()
    if not isinstance(raw, dict):
        return st
    mode = str(raw.get('mode') or '').strip().lower()
    if mode in LOCKDOWN_MODES:
        st['mode'] = mode
    active = raw.get('active')
    if isinstance(active, str):
        active = active.strip().lower() in ('1', 'true', 'on', 'yes')
    st['active'] = bool(active)
    for k in ('since', 'last_change'):
        st[k] = str(raw[k]) if raw.get(k) else None
    st['by'] = str(raw.get('by') or 'system')
    st['reason'] = str(raw.get('reason') or '')
    for k in ('streak_on', 'streak_off'):
        try:
            st[k] = max(0, int(raw.get(k) or 0))
        except (TypeError, ValueError):
            st[k] = 0
    return st


def load_lockdown_state(db) -> dict:
    """Normalised ``lockdown_mode``: the module's reader when present
    (one definition of the defaults), the key itself otherwise. Never
    raises — the card must render during the very incident it is for."""
    mod = _lockdown_module()
    if mod is not None:
        try:
            return _normalize_lockdown(mod.load_lockdown(db))
        except Exception as e:
            logger.warning(f"lockdown.load_lockdown failed ({e}); reading the key directly")
    return _normalize_lockdown(_load_json_dict(db, LOCKDOWN_MODE_KEY))


def set_lockdown_mode(db, mode: str, *, by: str, reason: str) -> None:
    """Persist the operator's decision. Prefers lockdown.set_mode (one
    transition table); the writer below is that table for the
    module-less path — keep the two identical:
      on   → active now; ``since`` kept when already active (the
             lockdown has been in effect since then — only the owner
             changes), else now; by/reason = the operator
      off  → inactive, ``since`` cleared; by/reason = the operator
      auto → only ``mode`` moves. active/since/by/reason stay: the
             detector lifts only what it raised itself (``by`` =
             ``auto:…``), so re-affirming auto over an auto-raised
             lockdown must not re-own it as the operator's — that
             would silently pin it until /lockdown off.
    Streaks are never touched here (they are the detector's). The
    caller re-reads the key to confirm the write landed."""
    mod = _lockdown_module()
    if mod is not None:
        try:
            mod.set_mode(db, mode, by=by, reason=reason)
            return
        except Exception as e:
            logger.warning(f"lockdown.set_mode failed ({e}); writing the key directly")
    st = _normalize_lockdown(_load_json_dict(db, LOCKDOWN_MODE_KEY))
    now = datetime.utcnow().replace(microsecond=0).isoformat()
    st['mode'] = mode
    if mode == 'on':
        if not st['active']:
            st['since'] = now
        st['active'] = True
    elif mode == 'off':
        st['active'] = False
        st['since'] = None
    if mode != 'auto':
        st['by'] = by
        st['reason'] = reason
    st['last_change'] = now
    db.set_setting(LOCKDOWN_MODE_KEY, json.dumps(st, ensure_ascii=False))


def lockdown_order_preview(db, known) -> tuple:
    """``(order, is_override)`` — what lockdown puts on top: the
    operator's ``cascade_lockdown`` list projected onto ``known``
    protocol names, else the module's LOCKDOWN_ORDER (the mirror
    constant without the module)."""
    mod = _lockdown_module()
    default = tuple(getattr(mod, 'LOCKDOWN_ORDER', None) or LOCKDOWN_ORDER_DEFAULT)
    try:
        raw = db.get_setting(LOCKDOWN_ORDER_KEY)
        parsed = json.loads(raw) if raw else None
    except Exception:
        parsed = None
    if isinstance(parsed, list):
        seen, out = set(), []
        for p in parsed:
            if isinstance(p, str) and p in known and p not in seen:
                out.append(p)
                seen.add(p)
        if out:
            return tuple(out), True
    return default, False


def _project_lockdown(order, top) -> list:
    """The stable projection lockdown applies on the /sub path: ``top``
    protocols first in that order, the rest in their existing order."""
    order = list(order)
    return [p for p in top if p in order] + [p for p in order if p not in top]


class AdminOpsMixin(AdminHandlerBase):
    """In-chat ops commands."""

    # ----- /status -----

    def show_status(self, chat_id: str, args: list) -> None:
        """Compact health card: services, host metrics, user counts.

        Per-source indicators:
        ✓ = source available
        ✗ = source failed (error shown inline)
        """
        from bot.services.system_stats import SystemStatsService

        # Track data source status for display
        source_status = {}

        # System stats
        sys_stats = {}
        sys_error = None
        try:
            sys_stats = SystemStatsService.get_stats() or {}
            source_status['sys'] = '✓'
        except Exception as e:
            sys_error = str(e)
            source_status['sys'] = f'✗ ({type(e).__name__})'
            logger.warning(f"/status: system_stats failed: {e}")

        cpu = (sys_stats.get('cpu') or {}).get('percent', '—')
        ram = sys_stats.get('ram') or {}
        ram_pct = ram.get('percent', '—')
        ram_used = ram.get('used', 0)
        ram_total = ram.get('total', 0)
        disk = sys_stats.get('disk') or {}
        disk_pct = disk.get('percent', '—')
        disk_used = disk.get('used', 0)
        disk_total = disk.get('total', 0)
        uptime = _fmt_uptime(sys_stats.get('uptime', 0))

        # Service checks — anything that has a sync ping endpoint
        xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
        # DB mode or API mode both count as "X-UI reachable" — the old
        # db-only check showed "missing" forever on the entry node.
        xui_ok = bool(xui and (getattr(xui, 'db', None)
                               or getattr(xui, 'api', None)))
        source_status['xui_db'] = '✓' if xui_ok else '✗'

        ai_status = '—'
        ai_error = None
        try:
            from bot.services.agent_client import AgentUnavailable
            from bot.services.agent_factory import build_agent_client, get_agent_url
            ocu = get_agent_url(self.config)
            if ocu:
                client = build_agent_client(self.config, self.config.DB_PATH)
                try:
                    h = client.ping()
                    ai_status = h.get('status', '?')
                    source_status['ai'] = '✓'
                except AgentUnavailable as e:
                    ai_status = f'down'
                    ai_error = str(e)
                    source_status['ai'] = f'✗'
            else:
                source_status['ai'] = '—'
        except Exception as e:
            ai_status = f'err'
            ai_error = str(e)
            source_status['ai'] = f'✗'
            logger.warning(f"/status: opencode check failed: {e}")

        # User counts from bot DB
        try:
            counts = {}
            for row in self.db.get_stats().get('by_status', {}).items():
                counts[row[0]] = row[1]
            source_status['bot_db'] = '✓'
        except Exception as e:
            counts = {}
            source_status['bot_db'] = f'✗ ({type(e).__name__})'
            logger.warning(f"/status: bot db stats failed: {e}")

        active = counts.get('demo', 0) + counts.get('paid', 0) + counts.get('support_topic', 0)
        pending = counts.get('pending_demo', 0) + counts.get('platform_select', 0)
        total = sum(counts.values()) if counts else 0

        # Build lines with source indicators
        lines = [
            "🩺 <b>Status</b>",
            f"• Bot: <b>up</b> · Uptime <code>{uptime}</code> {source_status.get('sys', '?')}",
            f"• X-UI: {'<b>ok</b>' if xui_ok else '<b>missing</b>'} {source_status.get('xui_db', '?')}",
            f"• OpenCode: <b>{ai_status}</b> {source_status.get('ai', '?')}",
        ]

        # Add agent error details if available
        if ai_error:
            lines.append(f"  <i>OpenCode error: {ai_error[:60]}</i>")

        # System metrics — hide if completely unavailable
        if sys_error and not sys_stats:
            lines.append(f"💻 System metrics: <i>{sys_error[:60]}</i>")
        else:
            lines.append(
                f"💻 CPU <b>{cpu}%</b> · RAM <b>{ram_pct}%</b> "
                f"({ram_used:.1f}/{ram_total:.1f} GB) · "
                f"Disk <b>{disk_pct}%</b> ({disk_used:.0f}/{disk_total:.0f} GB)"
            )

        lines.append("")  # blank line

        # User counts — show error summary if unavailable
        if '✗' in source_status.get('bot_db', ''):
            lines.append(f"👥 Users: <i>{source_status['bot_db']}</i>")
        else:
            lines.append(
                f"👥 Users: <b>{total}</b> total · <b>{active}</b> active "
                f"(demo {counts.get('demo', 0)} / paid {counts.get('paid', 0)} / "
                f"support {counts.get('support_topic', 0)}) · "
                f"<b>{pending}</b> pending · <b>{counts.get('rejected', 0)}</b> rejected · "
                f"<b>{counts.get('banned', 0)}</b> banned {source_status.get('bot_db', '')}"
            )

        self.bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /protocols -----

    # The pager's window and thresholds (bot/services/probe_rules.py,
    # IMPROVEMENT_PLAN F, B5) — the card and the pager must agree on what
    # "dark" means, or the admin sees a red line the pager never fired on
    # (or vice versa). Class attrs so tests can shrink them.
    PROTO_RUNS = probe_rules.PROBE_RUNS              # probe runs shown per protocol
    PROTO_WINDOW_H = probe_rules.PROBE_WINDOW_H      # only rows this recent count
    PROTO_STALE_MIN = probe_rules.PROBE_STALE_MIN    # 3 missed runs at the 15-min cadence
    PROTO_MIN_SAMPLES = probe_rules.PROBE_MIN_SAMPLES  # fewer rows cannot be "DOWN"
    PROTO_ALERT_HOURS = 6       # alert_history lookback
    PROTO_AUDIT_TIMEOUT_S = 40  # panel-audit subprocess budget
    # /cascade: the monitor ticks every 10 min (DPI_MONITOR_INTERVAL_MIN);
    # three missed ticks + slack means the job is not running.
    CASCADE_MONITOR_STALE_MIN = 35

    def show_protocols(self, chat_id: str, args: list) -> "threading.Thread":
        """Deterministic per-protocol health card — no LLM involved, so
        it works when the agent is down (which is exactly when you need
        it). Three read-only sources:

        * ``outbound_health`` — the probe rows, judged by the LIVENESS
          RULE (see ``_probe_alive``);
        * the panel field audit (``scripts/verify_panel_client_fields.py``)
          — catches a blanked ``flow``/``password`` on the panel, i.e.
          the 2026-09-01 root cause, independently of the probes;
        * ``alert_history`` — what the pager already said in the last 6 h.

        The audit is a subprocess with a 40-s budget and handlers run on
        the polling thread, so the whole card is built on a worker and
        posted afterwards (same pattern as /addmail). The topic id is
        captured up front: ``_current_update`` may point at a different
        command by the time the worker finishes. The thread is returned
        so tests can join it; the dispatcher ignores the value.
        """
        thread_id = self._get_thread_id(chat_id)

        def _worker() -> None:
            try:
                text = self._build_protocols_report()
            except Exception as e:      # belt and braces — must always answer
                logger.exception("/protocols failed")
                text = f"❌ /protocols: {html.escape(str(e))[:200]}"
            # Same discipline as AIHandler._reply: a Telegram hiccup on a
            # worker thread must be logged, not left as an unhandled
            # thread exception on stderr.
            try:
                self._send(chat_id=chat_id, text=text, parse_mode='HTML',
                           message_thread_id=thread_id)
            except Exception as e:
                logger.warning(f"/protocols: reply send failed: {e}")

        t = threading.Thread(target=_worker, daemon=True,
                             name=f"protocols-{chat_id}")
        t.start()
        return t

    def _build_protocols_report(self) -> str:
        now = datetime.utcnow()
        lines = ["📡 <b>Протоколы</b>"]

        try:
            probes = self._read_probe_state(now)
        except Exception as e:
            logger.warning(f"/protocols: outbound_health read failed: {e}")
            probes = None

        if probes is None:
            # Covers every protocol, hy2t included — no separate hy2t
            # line here: with the table unreadable we cannot even say
            # whether it is probed on this deployment.
            lines.append("⚠️ outbound_health недоступна — состояние проб неизвестно")
        else:
            lines.extend(self._probe_header_lines(probes['newest'], now))
            disabled = probes.get('disabled') or frozenset()
            for tag in probes['tags']:
                if tag in disabled:
                    lines.append(_format_off_line(tag, probes['per_tag'].get(tag)))
                    continue
                lines.append(_format_probe_line(
                    tag, probes['per_tag'].get(tag), now,
                    window_h=self.PROTO_WINDOW_H,
                    min_samples=self.PROTO_MIN_SAMPLES,
                ))
            if 'hy2t' not in probes['tags']:
                # hy2t is probed only where HY2T_PORT is set (sidecar
                # inbound :18085, HealthChecker.probe_tags_for). Not in
                # the tag list = neither expected by config nor a single
                # row in the window — say so instead of showing a blank.
                # When it IS expected, the loop above already rendered a
                # real line (grey "нет проб" until the first run writes).
                lines.append(_format_off_line('hy2t', None) if 'hy2t' in disabled
                             else "⚪ <b>hy2t</b>: без проб, см. /ai")
        hy2 = self._hy2_sessions_line(now)
        if hy2:
            lines.append(hy2)
        reach = self._exit_reach_line()
        if reach:
            lines.append(reach)
        lines.append("")
        lines.append(self._panel_audit_line())
        lines.append("")
        lines.extend(self._recent_alert_lines(now))

        text = "\n".join(lines)
        if len(text) > 3900:  # Telegram cap is 4096
            text = text[:3900] + "\n…(обрезано)"
        return text

    @staticmethod
    def _exit_reach_line() -> Optional[str]:
        """§61: the alert tick's last new connection to exit, directly and
        through each transit. None while there is no recent one."""
        try:
            from bot.services import exit_reach
            line = exit_reach.reach_line(exit_reach.snapshot())
        except Exception as e:
            logger.warning(f"/protocols: reach line failed: {e}")
            return None
        return html.escape(line) if line else None

    HY2_SESSIONS_WINDOW_H = 24
    HY2_LONG_SESSION_S = 30 * 60

    def _hy2_sessions_line(self, now: datetime) -> Optional[str]:
        """D4: how long users' hy2 sessions last, from the hysteria journal
        on exit (``hy2_sessions``) — the probes cannot see a session that
        connects and then dies. None without data."""
        since = (now - timedelta(hours=self.HY2_SESSIONS_WINDOW_H)).isoformat()
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT duration_s, reason FROM hy2_sessions WHERE ended_at >= ? "
                    "AND (instance = 'hysteria' OR instance IS NULL OR instance = '')",
                    (since,)).fetchall()
        except Exception:
            return None
        if not rows:
            return None
        durations = sorted(int(r[0]) for r in rows)
        median = durations[len(durations) // 2]
        long_share = sum(1 for d in durations if d >= self.HY2_LONG_SESSION_S) / len(durations)
        reasons: dict = {}
        for _d, reason in rows:
            reasons[reason or 'none'] = reasons.get(reason or 'none', 0) + 1
        top, n_top = max(reasons.items(), key=lambda kv: kv[1])
        return (f"⏱ hy2 сессии за {self.HY2_SESSIONS_WINDOW_H} ч: {len(durations)}, медиана "
                f"{_humanize_minutes(median / 60)}, ≥ 30 мин — {long_share:.0%}; "
                f"чаще всего кончаются: {html.escape(top)} ({n_top * 100 // len(durations)}%)")

    # ----- /usage (D3) -----

    USAGE_DEFAULT_DAYS = 7
    USAGE_MAX_ASNS = 15

    def show_usage(self, chat_id: str, args: list) -> None:
        """Who used which protocol, per operator (IMPROVEMENT_PLAN F, D3):
        distinct users per (network, protocol) over the last N days, from
        the exit report's presence (every xray client, Hiddify included)
        and hy2 auth allows. The network is ``users.last_asn`` — the last
        profile fetch's; users who never fetched one sit under «?»."""
        try:
            days = int(args[0]) if args else self.USAGE_DEFAULT_DAYS
        except ValueError:
            days = self.USAGE_DEFAULT_DAYS
        days = max(1, min(days, 30))
        try:
            text = self._usage_report(days)
        except Exception as e:
            logger.exception("/usage failed")
            text = f"❌ /usage: {html.escape(str(e))[:200]}"
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')

    # A user counts under an xray protocol that carried at least this share
    # of their accepted connections in the period: a client's url test
    # through every server is a handful of connections, real traffic is many.
    USAGE_MIN_SHARE = 0.2

    def _usage_report(self, days: int) -> str:
        now = datetime.utcnow()
        day0 = (now - timedelta(days=days - 1)).strftime('%Y-%m-%d')
        cells: dict = {}
        with self.db._connect() as conn:
            per_user: dict = {}
            for proto, asn, chat, conns in conn.execute(
                    "SELECT p.proto, COALESCE(NULLIF(UPPER(TRIM(u.last_asn)), ''), '?'), "
                    "p.chat_id, SUM(p.conns) "
                    "FROM protocol_usage p LEFT JOIN users u ON u.chat_id = p.chat_id "
                    "WHERE p.day >= ? GROUP BY p.chat_id, p.proto", (day0,)):
                per_user.setdefault((asn, chat), {})[proto] = int(conns or 0)
            for (asn, chat), by_proto in per_user.items():
                total = sum(by_proto.values()) or 1
                for proto, n in by_proto.items():
                    if n / total >= self.USAGE_MIN_SHARE:
                        cells.setdefault(asn, {}).setdefault(proto, set()).add(chat)
            # Calendar days, like the xray columns (hy2_auth_log.ts is
            # CURRENT_TIMESTAMP, a SPACE format date() reads).
            for asn, chat in conn.execute(
                    "SELECT COALESCE(NULLIF(UPPER(TRIM(u.last_asn)), ''), '?'), h.chat_id "
                    "FROM hy2_auth_log h LEFT JOIN users u ON u.chat_id = h.chat_id "
                    "WHERE h.decision = 'allow' AND date(h.ts) >= ? AND h.chat_id IS NOT NULL "
                    "AND h.chat_id != 'probe_internal'", (day0,)):
                cells.setdefault(asn, {}).setdefault('hy2', set()).add(chat)
        if not cells:
            return (f"📊 <b>Протоколы по операторам</b> за {days} д: данных нет — "
                    f"отчёты exit ещё не пришли")
        protos = [p for p in ('reality', 'cf-ws', 'ss2022', 'xhttp', 'hy2')
                  if any(p in v for v in cells.values())]
        protos += sorted({p for v in cells.values() for p in v} - set(protos))
        short = {'reality': 'real', 'cf-ws': 'ws', 'ss2022': 'stls', 'xhttp': 'xh', 'hy2': 'hy2'}
        users = {asn: set().union(*v.values()) for asn, v in cells.items()}
        order = sorted(cells, key=lambda a: (-len(users[a]), a))[:self.USAGE_MAX_ASNS]
        head = f"{'сеть':<10}" + ''.join(f"{short.get(p, p)[:5]:>6}" for p in protos) + f"{'всего':>7}"
        lines = [head]
        for asn in order:
            row = f"{asn[:10]:<10}" + ''.join(f"{len(cells[asn].get(p, ())):>6}" for p in protos)
            lines.append(row + f"{len(users[asn]):>7}")
        rest = len(cells) - len(order)
        out = [f"📊 <b>Протоколы по операторам</b> за {days} д (уникальных пользователей):",
               "<pre>" + html.escape("\n".join(lines)) + "</pre>"]
        if rest > 0:
            out.append(f"<i>ещё сетей: {rest}</i>")
        out.append(f"<i>xray: протокол, на который пришлось ≥ {int(self.USAGE_MIN_SHARE * 100)} % "
                   f"подключений пользователя (url-тесты клиентов не в счёт); hy2 — была "
                   f"авторизация (вместе с hy2t). «?» — профиль ни разу не обновлялся из своей сети</i>")
        return "\n".join(out)

    def _read_probe_state(self, now: datetime) -> dict:
        """``read_probe_state`` with this card's window (class attrs so
        tests can shrink them)."""
        return read_probe_state(self.db, self.config, now,
                                window_h=self.PROTO_WINDOW_H,
                                runs=self.PROTO_RUNS)

    def _probe_header_lines(self, newest, now: datetime) -> list:
        """Staleness first: rows that stopped arriving mean the probe
        pipeline died, and every per-protocol line below is then history,
        not status — the first version of the pager was blind to this."""
        if not newest:
            return ["⚠️ outbound_health пуст — пробы ни разу не писались"]
        age = _minutes_since(newest, now)
        if age > self.PROTO_STALE_MIN:
            return [f"⚠️ пробы не пишутся уже {_humanize_minutes(age)} — "
                    f"HealthChecker или probe-proxy встали, строки ниже устарели"]
        return [f"<i>последний прогон {str(newest)[11:16]} UTC "
                f"({int(age)} мин назад) · норма 7/10: vk/yandex/sber "
                f"не ходят через туннель</i>"]

    def _run_panel_audit(self):
        """Run scripts/verify_panel_client_fields.py as a subprocess.

        Returns ``(returncode, first_lines)``; returncode is None when
        the script could not be run at all (missing, timed out, failed
        to spawn). The script is not importable (scripts/ is not a
        package) and needs the panel creds from this process's env, so
        it runs with our environment plus PYTHONPATH=<app root> — that
        is /app in the container and the repo root on a dev box.
        """
        root = Path(__file__).resolve().parents[3]
        script = root / 'scripts' / 'verify_panel_client_fields.py'
        if not script.exists():
            return None, f"скрипт не найден: {script}"
        env = dict(os.environ)
        env['PYTHONPATH'] = (f"{root}{os.pathsep}{env['PYTHONPATH']}"
                             if env.get('PYTHONPATH') else str(root))
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                capture_output=True, text=True,
                timeout=self.PROTO_AUDIT_TIMEOUT_S, env=env,
            )
        except subprocess.TimeoutExpired:
            return None, (f"таймаут {self.PROTO_AUDIT_TIMEOUT_S} с "
                          f"(панель не отвечает?)")
        except Exception as e:
            return None, f"не запустился: {e}"
        out = (proc.stdout or '').strip() or (proc.stderr or '').strip()[-300:]
        return proc.returncode, out

    def _panel_audit_line(self) -> str:
        try:
            rc, out = self._run_panel_audit()
        except Exception as e:      # _run_panel_audit is defensive; this is paranoia
            rc, out = None, f"ошибка: {e}"
        text_lines = [ln.strip() for ln in (out or '').splitlines() if ln.strip()]
        first = text_lines[0] if text_lines else ''
        if rc == 0:
            return f"✅ Аудит панели: {html.escape(first or 'OK')}"
        if rc == 1:
            # Show the headline plus the first few offenders — enough to
            # see WHICH inbound/field, without pasting 80 lines.
            body = html.escape(first or 'BROKEN')
            for p in text_lines[1:4]:
                body += f"\n   <code>{html.escape(p)}</code>"
            return f"🔴 Аудит панели: {body}"
        # rc == 2 (script says it cannot check) or None (we could not run it).
        reason = first or out or '?'
        return f"⚠️ Аудит панели: не удалось проверить — {html.escape(reason)[:200]}"

    def _recent_alert_lines(self, now: datetime) -> list:
        """What the pager already said about protocols/DPI recently, so
        the admin does not have to scroll the topic to correlate."""
        # fired_at defaults to CURRENT_TIMESTAMP ('YYYY-MM-DD HH:MM:SS'),
        # so the cutoff must use the same shape for the string compare.
        cutoff = (now - timedelta(hours=self.PROTO_ALERT_HOURS)
                  ).strftime('%Y-%m-%d %H:%M:%S')
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT fired_at, key, title, acked_at, kimi_at "
                    "FROM alert_history "
                    "WHERE (key LIKE 'protocol_down:%' OR key LIKE 'dpi_%') "
                    "AND fired_at >= ? "
                    "ORDER BY fired_at DESC, id DESC LIMIT 8",
                    (cutoff,),
                ).fetchall()
        except Exception as e:
            return [f"⚠️ alert_history недоступна: {html.escape(str(e))[:80]}"]
        if not rows:
            return [f"🔔 Алертов protocol_down / dpi за {self.PROTO_ALERT_HOURS} ч: нет"]
        out = [f"🔔 <b>Алерты за {self.PROTO_ALERT_HOURS} ч</b> "
               f"({len(rows)}; ✅ = ack, 🤖 = есть разбор агента):"]
        for fired_at, key, title, acked_at, kimi_at in rows:
            when = str(fired_at or '')[11:16]
            flags = (' ✅' if acked_at else '') + (' 🤖' if kimi_at else '')
            out.append(f"• <code>{when}</code> {html.escape(str(key))} — "
                       f"{html.escape(str(title))}{flags}")
        return out

    # ----- /cascade -----

    CASCADE_USAGE = (
        "🔁 <b>/cascade</b> — каскад протоколов и авто-понижения DPIMonitor\n"
        "• <code>/cascade</code> — эффективный глобальный порядок + все авто-понижения\n"
        "• <code>/cascade AS31133</code> — порядок, который получают юзеры этого ASN\n"
        "• <code>/cascade reset</code> — снять все авто- и ручные понижения (streaks обнуляются)\n"
        "• <code>/cascade demote hy2 [AS31133] [6h]</code> — понизить вручную, на срок (по умолчанию 6 ч, до 7 д)\n"
        "• <code>/cascade restore hy2 [AS31133]</code> — снять ручное понижение\n"
        "• <code>/cascade off</code> / <code>/cascade on</code> — пауза / запуск монитора"
    )

    def show_cascade(self, chat_id: str, args: list) -> None:
        """Operator surface of the DPIMonitor feedback loop
        (IMPROVEMENT_PLAN A1). The monitor sinks protocols in the
        user-facing cascade on its own — probe DARK/DEGRADED, per-ASN
        Reality handshake failures, hy2 reconnect storms, clustered
        failure reports — and restores them with hysteresis. This is
        where the operator sees what it did and undoes it in one move:

          /cascade            effective global order + every auto-demotion
          /cascade AS31133    the order users of that ASN receive
          /cascade reset      drop all auto-demotions and the streaks
          /cascade off | on   pause / resume the monitor

        Pure app_settings reads, answers on the polling thread in
        milliseconds — no subprocess, no LLM, no worker thread. The
        2026-09-01 flow-wipe ran four days because nobody could see
        what the monthly job had done; an automatic actor without a
        one-command view and undo is not shipped here.
        """
        sub = (args[0] if args else '').strip()
        low = sub.lower()
        try:
            if not sub:
                text = self._cascade_overview()
            elif low == 'reset':
                text = self._cascade_reset()
            elif low == 'demote':
                text = self._cascade_demote(args[1:])
            elif low == 'restore':
                text = self._cascade_restore(args[1:])
            elif low in ('on', 'off'):
                text = self._cascade_toggle(low == 'on')
            elif re.fullmatch(r'(as)?\d{1,10}', low):
                text = self._cascade_for_asn('AS' + low.lstrip('as'))
            else:
                text = self.CASCADE_USAGE
        except Exception as e:      # must always answer — this is the undo path
            logger.exception("/cascade failed")
            text = f"❌ /cascade: {html.escape(str(e))[:200]}"
        if len(text) > 3900:  # Telegram cap is 4096
            # Cut on a line boundary: every line closes the tags it
            # opens, a cut inside ``<b>…`` makes Telegram reject the
            # whole message and the operator gets no card at all.
            cut = text.rfind('\n', 0, 3900)
            text = text[:cut if cut > 0 else 3900] + "\n…(обрезано)"
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')

    def _cascade_overview(self) -> str:
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        now = datetime.utcnow()
        auto = load_cascade_auto(self.db)
        state = load_dpi_monitor_state(self.db)
        enabled = dpi_monitor_enabled(self.db, self.config)

        lines = ["🔁 <b>Каскад протоколов</b>",
                 self._monitor_status_line(enabled, state, now), ""]
        # The operator's enabled global order (user=None = before the
        # tier filter) with the monitor's global demotions sunk to the
        # tail. Partitioning here as well as in get_cascade_order keeps
        # the card truthful during a partial deploy of either side.
        base = MK.get_cascade_order(self.db)
        order = _partition_demoted(base, set(auto['global']))
        lines.append("<b>Глобальный порядок</b> (эффективный, до тир-фильтра):")
        lines.extend(self._order_lines(order, auto['global'], now, MK))
        disabled = [c['name'] for c in MK.get_cascade_config(self.db)
                    if not c.get('enabled')]
        if disabled:
            lines.append(f"<i>выключены оператором: "
                         f"{html.escape(', '.join(disabled))}</i>")
        lines.append("")
        lines.extend(self._asn_auto_lines(auto['asn'], now))
        lines.extend(self._manual_lines(now))
        if not enabled and (auto['global'] or auto['asn']):
            lines.append("")
            lines.append("⚠️ монитор выключен, но авто-понижения продолжают "
                         "действовать — снять: /cascade reset")
        lines.append("")
        lines.append("<i>/cascade AS31133 · /cascade demote|restore · /cascade reset · "
                     "/cascade off|on</i>")
        return "\n".join(lines)

    def _monitor_status_line(self, enabled: bool, state: dict, now: datetime) -> str:
        flag = "🟢 вкл" if enabled else "⏸ выкл"
        last = state.get('last_run')
        if last:
            age = _minutes_since(last, now)
            when = (f"последний прогон {str(last)[11:16]} UTC "
                    f"({_humanize_minutes(age)} назад)")
            if enabled and age > self.CASCADE_MONITOR_STALE_MIN:
                when += " ⚠️ давно не запускался"
        else:
            when = "ещё не запускался"
        runs = state.get('runs')
        runs_s = f", прогонов: {runs}" if isinstance(runs, int) else ""
        return f"монитор: {flag} · {when}{runs_s}"

    def _order_lines(self, order, demoted: dict, now: datetime, MK) -> list:
        """``1. hy2t (paid)`` per protocol; a demoted one carries the
        monitor's reason and since-when. ``demoted[proto]`` may carry a
        ``scope`` (the ASN view mixes global and per-ASN entries)."""
        out = []
        for i, p in enumerate(order, 1):
            tier = MK.PROTOCOL_TIER.get(p, 'paid')
            line = f"{i}. <b>{html.escape(p)}</b> ({tier})"
            meta = demoted.get(p)
            if meta is not None:
                scope = meta.get('scope')
                tag = f" ({html.escape(str(scope))})" if scope else ""
                reason = html.escape(_why(meta))
                line += (f" ⬇︎ авто{tag}: {reason}, "
                         f"с {_fmt_since(meta.get('since'), now)}")
            out.append(line)
        if not out:
            out.append("<i>пусто — все протоколы выключены оператором</i>")
        return out

    def _asn_auto_lines(self, per_asn: dict, now: datetime) -> list:
        if not per_asn:
            return ["<b>Авто по ASN:</b> нет"]
        out = [f"<b>Авто по ASN</b> ({len(per_asn)}):"]
        for asn in sorted(per_asn):
            org = self._asn_org(asn)
            label = html.escape(asn) + (f" ({html.escape(org)})" if org else "")
            items = [
                f"{html.escape(p)} ⬇︎ {html.escape(_why(m))}, "
                f"с {_fmt_since(m.get('since'), now)}"
                for p, m in per_asn[asn].items()
            ]
            out.append(f"• {label} — " + "; ".join(items))
        return out

    def _asn_org(self, asn: str) -> Optional[str]:
        """Latest as_org GeoIP recorded for this ASN. dpi_metrics is the
        only table with a populated asn column (hy2_auth_log.asn is
        NULL on every row — the auth call arrives from the hysteria
        server, not the client). Best effort: None when unknown."""
        try:
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT as_org FROM dpi_metrics WHERE asn = ? "
                    "AND as_org IS NOT NULL AND as_org != '' "
                    "ORDER BY id DESC LIMIT 1", (asn,),
                ).fetchone()
            return str(row[0]) if row and row[0] else None
        except Exception:
            return None

    def _users_with_asn(self, asn: str) -> Optional[int]:
        """How many users a per-ASN entry reaches (users.last_asn is set
        on /sub fetch only — most of the base is still NULL, which is
        why global demotions exist at all)."""
        try:
            with self.db._connect() as conn:
                return int(conn.execute(
                    "SELECT COUNT(*) FROM users WHERE UPPER(last_asn) = ?",
                    (asn,)).fetchone()[0])
        except Exception:
            return None

    def _cascade_for_asn(self, asn: str) -> str:
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        now = datetime.utcnow()
        auto = load_cascade_auto(self.db)
        own = auto['asn'].get(asn, {})
        # Global demotions apply to every ASN; the ASN's own entry wins
        # the label when both name the same protocol.
        demoted = {p: dict(m, scope='глобально') for p, m in auto['global'].items()}
        demoted.update({p: dict(m, scope=asn) for p, m in own.items()})
        base = MK.get_cascade_order(self.db, asn=asn)
        order = _partition_demoted(base, set(demoted))

        org = self._asn_org(asn)
        head = f"🔁 <b>Каскад для {html.escape(asn)}</b>"
        if org:
            head += f" ({html.escape(org)})"
        src = ("оператор (cascade_by_asn)" if MK.get_asn_cascade(self.db, asn)
               else "глобальный (override для ASN не задан)")
        lines = [head, f"базовый порядок: {src}"]
        n_users = self._users_with_asn(asn)
        if n_users is not None:
            lines.append(f"юзеров с этим ASN: {n_users}")
        lines.append("")
        lines.extend(self._order_lines(order, demoted, now, MK))
        lines.append("")
        lines.append("авто для этого ASN: "
                     + (html.escape(", ".join(sorted(own))) if own else "нет"))
        if auto['global']:
            lines.append("глобальные авто (действуют и здесь): "
                         + html.escape(", ".join(sorted(auto['global']))))
        lines.extend(self._manual_lines(now, asn=asn))
        return "\n".join(lines)

    def _manual_lines(self, now: datetime, asn: Optional[str] = None) -> list:
        """The operator's live /cascade demote entries (C6), if any —
        every one, or with ``asn`` the global ones and that network's."""
        from bot.services import cascade_manual
        manual = cascade_manual.load(self.db, now)
        items = [(None, p, m) for p, m in sorted(manual['global'].items())]
        items += [(a, p, m) for a, ps in sorted(manual['asn'].items())
                  if asn is None or a == asn
                  for p, m in sorted(ps.items())]
        if not items:
            return []
        out = ["", f"<b>Ручные понижения</b> ({len(items)}):"]
        for a, p, m in items:
            where = html.escape(a) if a else 'глобально'
            until = str(m.get('until') or '')
            out.append(f"• {html.escape(p)} ({where}) до {html.escape(until[:16].replace('T', ' '))} UTC"
                       f" — {html.escape(str(m.get('by') or '?'))}")
        return out

    @staticmethod
    def _as_prefixed_asn(token) -> Optional[str]:
        """``AS31133`` / ``as31133`` → ``AS31133``; a bare number is not
        an ASN in /cascade demote|restore."""
        from bot.services import cascade_manual
        if not isinstance(token, str) or not token.strip().upper().startswith('AS'):
            return None
        return cascade_manual.normalize_asn(token)

    def _cascade_demote(self, rest: list) -> str:
        """``/cascade demote <proto> [ASN] [ttl]`` (C6)."""
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        from bot.services import cascade_manual
        if not rest or rest[0].strip().lower() not in MK.PROTOCOL_METHOD_MAP:
            return ("⚠️ " + "протокол: " + html.escape(', '.join(MK.PROTOCOL_METHOD_MAP))
                    + "\n" + self.CASCADE_USAGE)
        proto = rest[0].strip().lower()
        asn = ttl = None
        for token in rest[1:]:
            # An ASN needs its "AS" prefix here: a bare "30" was read as
            # AS30, when the admin most likely meant 30 minutes.
            tok_asn = self._as_prefixed_asn(token)
            tok_ttl = cascade_manual.parse_ttl(token)
            if tok_asn and not asn:
                asn = tok_asn
            elif tok_ttl and not ttl:
                ttl = tok_ttl
            elif tok_asn or tok_ttl:
                return f"⚠️ «{html.escape(token)}» — второй раз: один ASN и один срок"
            else:
                return (f"⚠️ не понял «{html.escape(token)}»: ASN с префиксом (AS31133) "
                        f"или срок с единицей (30m, 6h, 2d)")
        ttl = ttl or cascade_manual.DEFAULT_TTL
        admin_id = self._caller_admin_id()
        entry = cascade_manual.demote(self.db, proto, asn, ttl, by=f'admin:{admin_id}')
        target = f"{'asn:' + asn if asn else 'global'}:{proto}"
        self.db.log_admin_action(admin_id, 'cascade_manual_demote', target,
                                 f"until {entry['until']}")
        where = f"для {asn}" if asn else "глобально"
        undo = f"/cascade restore {proto}" + (f" {asn}" if asn else "")
        return (f"⬇️ <b>{html.escape(proto)} → в конец каскада</b> ({where}) до "
                f"{entry['until'][:16].replace('T', ' ')} UTC.\n"
                f"Монитор это понижение не снимет; снять раньше — <code>{html.escape(undo)}</code>. "
                f"До клиентов дойдёт при обновлении профиля.")

    def _cascade_restore(self, rest: list) -> str:
        """``/cascade restore <proto> [ASN]`` (C6): drops the hand demotion
        only — a monitor demotion of the same target stays."""
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        from bot.services import cascade_manual
        if not rest or rest[0].strip().lower() not in MK.PROTOCOL_METHOD_MAP:
            return self.CASCADE_USAGE
        proto = rest[0].strip().lower()
        if len(rest) > 2:
            return f"⚠️ лишнее: «{html.escape(' '.join(rest[2:]))}» — /cascade restore <протокол> [AS…]"
        asn = self._as_prefixed_asn(rest[1]) if len(rest) > 1 else None
        if len(rest) > 1 and not asn:
            return f"⚠️ не понял «{html.escape(rest[1])}»: нужен ASN с префиксом (AS31133)"
        was, _after = cascade_manual.restore(self.db, proto, asn)
        admin_id = self._caller_admin_id()
        target = f"{'asn:' + asn if asn else 'global'}:{proto}"
        self.db.log_admin_action(admin_id, 'cascade_manual_restore', target,
                                 'removed' if was else 'nothing to remove')
        where = f"для {asn}" if asn else "глобально"
        text = (f"✅ Ручное понижение {html.escape(proto)} ({where}) снято."
                if was else f"ℹ️ Ручного понижения {html.escape(proto)} ({where}) не было.")
        auto = load_cascade_auto(self.db)
        held = proto in (auto['asn'].get(asn, {}) if asn else auto['global'])
        if held:
            text += "\nАвто-понижение монитора по нему действует — снять всё: /cascade reset"
        return text

    def _cascade_reset(self) -> str:
        from bot.services import cascade_manual
        before = load_cascade_auto(self.db)
        cleared = [f"{p} (глобально)" for p in before['global']]
        cleared += [f"{asn}: {p}" for asn, m in sorted(before['asn'].items())
                    for p in m]
        manual = cascade_manual.clear(self.db)
        cleared += [f"{p} (глобально, вручную)" for p in manual['global']]
        cleared += [f"{asn}: {p} (вручную)" for asn, m in sorted(manual['asn'].items())
                    for p in m]
        admin_id = self._caller_admin_id()
        how = self._reset_auto_state(admin_id)
        details = (("cleared: " + ", ".join(cleared)) if cleared
                   else "nothing was demoted") + f" [{how}]"
        self.db.log_admin_action(admin_id, 'cascade_auto_reset', None, details)
        if cleared:
            lines = ["✅ <b>Понижения сняты</b>",
                     "снято: " + html.escape(", ".join(cleared))]
        else:
            lines = ["ℹ️ <b>Авто-понижений не было</b> — состояние монитора обнулено"]
        if dpi_monitor_enabled(self.db, self.config):
            lines.append("монитор включён: если сигнал сохранится, понизит снова "
                         "через ~20 мин (2 прогона подряд); остановить — /cascade off")
        else:
            lines.append("монитор выключен — порядок теперь чисто операторский")
        return "\n".join(lines)

    def _reset_auto_state(self, admin_id: str) -> str:
        """Clear both keys. Prefer DPIMonitor.reset() (one definition of
        "clean"); write empty objects ourselves when the module is
        missing, its reset raises, or it leaves demotions behind — the
        undo command must not depend on the code it is undoing.
        ``DPIMonitor.reset`` writes its own admin_actions row under
        ``actor`` — it must carry the admin who typed the command, or
        the audit reads as if the monitor undid itself.
        Returns which path ran, for the audit row."""
        try:
            from bot.services.dpi_monitor import DPIMonitor
        except ImportError:
            DPIMonitor = None
        if DPIMonitor is not None:
            try:
                DPIMonitor(self.db, self.config, bot=None).reset(actor=admin_id)
                after = load_cascade_auto(self.db)
                if not after['global'] and not after['asn']:
                    return 'DPIMonitor.reset'
                logger.warning("/cascade reset: DPIMonitor.reset left demotions "
                               "behind; clearing keys directly")
            except Exception as e:
                logger.warning(f"/cascade reset: DPIMonitor.reset failed ({e}); "
                               f"clearing keys directly")
        for key in (CASCADE_AUTO_KEY, DPI_MONITOR_STATE_KEY):
            self.db.set_setting(key, '{}')
        return 'direct'

    def _cascade_toggle(self, on: bool) -> str:
        self.db.set_setting(DPI_MONITOR_ENABLED_KEY, '1' if on else '0')
        self.db.log_admin_action(self._caller_admin_id(),
                                 'dpi_monitor_on' if on else 'dpi_monitor_off',
                                 None, None)
        if on:
            return ("▶️ <b>Монитор каскада включён</b> — следующий прогон в течение "
                    "10 мин; понижение = 2 плохих прогона подряд, восстановление = 6 хороших")
        auto = load_cascade_auto(self.db)
        n = len(auto['global']) + sum(len(m) for m in auto['asn'].values())
        # Pausing stops NEW changes only — the operator must know the
        # current demotions stay in effect until reset.
        tail = (f"\n⚠️ действующих авто-понижений: {n} — они остаются, "
                f"снять: /cascade reset" if n else "\nавто-понижений сейчас нет")
        return "⏸ <b>Монитор каскада выключен</b> — новых авто-изменений не будет" + tail

    def _caller_admin_id(self) -> str:
        """The admin who typed the command, for the audit row; falls
        back to SUPER_ADMIN_ID on paths without a stored update."""
        upd = getattr(self, '_current_update', None) or {}
        try:
            uid = self._get_user_id(upd)
        except Exception:
            uid = None
        return str(uid or getattr(self.config, 'SUPER_ADMIN_ID', '') or 'admin')

    # ----- /lockdown -----

    LOCKDOWN_USAGE = (
        "🔒 <b>/lockdown</b> — режим белых списков (региональный шатдаун)\n"
        "• <code>/lockdown</code> — режим, статус, детектор, эффективные каскады\n"
        "• <code>/lockdown on</code> — включить и зафиксировать (детектор не снимет)\n"
        "• <code>/lockdown off</code> — снять и зафиксировать (детектор не включит)\n"
        "• <code>/lockdown auto</code> — вернуть решение детектору"
    )
    LOCKDOWN_MANUAL_REASON = {
        'on': 'включено оператором (/lockdown on)',
        'off': 'снято оператором (/lockdown off)',
        'auto': 'решение возвращено детектору (/lockdown auto)',
    }

    def show_lockdown(self, chat_id: str, args: list) -> None:
        """Operator surface of the whitelist / shutdown mode
        (IMPROVEMENT_PLAN B1+B5). Under a regional whitelist only
        allowed destinations pass: direct connections to our entry IP
        die, the Cloudflare-fronted path (ws) survives. Lockdown flips
        the user-facing cascade to fronted-first (get_cascade_order)
        and sends every DNS lookup through the tunnel (/sub sing-box
        profile). DPIMonitor's detector raises it on its own from the
        probe signature (all direct protocols dark, ws alive); this is
        where the operator sees that decision and overrides it in one
        move:

          /lockdown        mode, status, detector streaks, effective cascades
          /lockdown on     pin active (the detector will not lift it)
          /lockdown off    pin inactive (the detector will not raise it)
          /lockdown auto   hand the decision back to the detector

        Pure app_settings reads/writes on the polling thread — no
        subprocess, no LLM. Works with bot.services.lockdown missing
        (same JSON, written here): the switch of an emergency mode must
        not depend on the code it switches, and the 2026-09-01 flow-wipe
        ran four days for want of a one-command view and undo.
        """
        sub = (args[0] if args else '').strip().lower()
        try:
            if not sub:
                text = self._lockdown_overview()
            elif sub in LOCKDOWN_MODES:
                text = self._lockdown_set(sub)
            else:
                text = self.LOCKDOWN_USAGE
        except Exception as e:      # must always answer — this is the override path
            logger.exception("/lockdown failed")
            text = f"❌ /lockdown: {html.escape(str(e))[:200]}"
        self._send(chat_id=chat_id, text=text, parse_mode='HTML')

    def _lockdown_overview(self) -> str:
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        now = datetime.utcnow()
        st = load_lockdown_state(self.db)
        lines = ["🔒 <b>Lockdown</b> — режим белых списков (шатдаун)",
                 self._lockdown_status_line(st, now)]
        if st['reason']:
            lines.append(f"причина: {html.escape(st['reason'])}")
        lines.append(self._lockdown_detector_line(st, now))
        if st['active'] and st['mode'] == 'auto' and not st['by'].startswith('auto:'):
            lines.append("⚠️ включён вручную при режиме auto — детектор сам не снимет, "
                         "только /lockdown off")
        lines.append("")
        head = "<b>Эффективный каскад сейчас</b>"
        if st['active']:
            head += " (lockdown: CF-фронт первым, DNS через туннель)"
        lines.append(head)
        lines.extend(self._lockdown_order_lines(
            self._lockdown_effective_orders(MK, st['active'])))
        if not st['active']:
            top, override = lockdown_order_preview(self.db, MK.PROTOCOL_METHOD_MAP)
            lines.append("при включении наверх: " + html.escape(", ".join(top))
                         + (" (override cascade_lockdown)" if override else ""))
        try:
            from bot.services.lockdown import front_evidence_enabled
            front_evidence = front_evidence_enabled(self.db)
        except Exception:          # the card renders without the module
            front_evidence = False
        if front_evidence:
            lines.append("<i>lockdown_front_evidence=1: ws первым только в сетях, где "
                         "CDN-фронт виден за сутки; в остальных — после TCP-прямых</i>")
        lines.append("")
        lines.append("<i>/lockdown on · /lockdown off · /lockdown auto · "
                     "оповестить юзеров: /broadcast</i>")
        return "\n".join(lines)

    def _lockdown_status_line(self, st: dict, now: datetime) -> str:
        mode_txt = {
            'auto': 'auto (решает детектор)',
            'on': 'on (зафиксирован оператором)',
            'off': 'off (зафиксирован оператором)',
        }[st['mode']]
        if st['active']:
            status = (f"🔴 АКТИВЕН с {_fmt_since(st['since'], now)} "
                      f"({html.escape(st['by'])})")
        else:
            status = "⚪️ не активен"
        return f"режим: {mode_txt} · статус: {status}"

    def _lockdown_detector_line(self, st: dict, now: datetime) -> str:
        last = st['last_change']
        return (f"детектор: сигнатура шатдауна {st['streak_on']}/{LOCKDOWN_ON_AFTER} "
                f"прогонов подряд · здоровых {st['streak_off']}/{LOCKDOWN_OFF_AFTER} · "
                f"последнее изменение: {_fmt_since(last, now) if last else 'не было'}")

    def _lockdown_effective_orders(self, MK, active: bool) -> dict:
        """What users of each tier receive right now: get_cascade_order
        with a stub user (status only; RU, ASN unknown — the common
        case), i.e. the exact /sub pipeline including the tier filter."""
        # Deploy-window guard: while get_cascade_order predates the
        # lockdown layer (no ``apply_lockdown`` kwarg yet) the card
        # would read "АКТИВЕН" over an unchanged order — project here
        # so it shows the order lockdown imposes instead of
        # contradicting itself. Dead once both halves are deployed.
        layered = 'apply_lockdown' in inspect.signature(MK.get_cascade_order).parameters
        top = lockdown_order_preview(self.db, MK.PROTOCOL_METHOD_MAP)[0]
        out = {}
        for tier in ('paid', 'demo'):
            stub = SimpleNamespace(status=tier, last_asn=None, last_country='RU')
            order = list(MK.get_cascade_order(self.db, user=stub))
            if active and not layered:
                order = _project_lockdown(order, top)
            out[tier] = order
        return out

    @staticmethod
    def _lockdown_order_lines(orders: dict) -> list:
        return [f"• {tier}: {html.escape(' → '.join(order)) if order else '—'}"
                for tier, order in orders.items()]

    def _lockdown_set(self, mode: str) -> str:
        from bot.handlers.callbacks.user import MyKeyAnswerHandler as MK
        admin_id = self._caller_admin_id()
        before = load_lockdown_state(self.db)
        set_lockdown_mode(self.db, mode, by=f"admin:{admin_id}",
                          reason=self.LOCKDOWN_MANUAL_REASON[mode])
        after = load_lockdown_state(self.db)
        if after['mode'] != mode:
            # A swallowed sqlite error (set_setting returns False) or a
            # module that ignored us — the operator must not walk away
            # believing the mode flipped.
            raise RuntimeError(f"lockdown_mode не записался (режим остался {after['mode']})")

        def _fmt(s: dict) -> str:
            return f"{s['mode']}/{'active' if s['active'] else 'inactive'}"
        self.db.log_admin_action(admin_id, 'lockdown_set', mode,
                                 f"{_fmt(before)} -> {_fmt(after)}")

        order_lines = self._lockdown_order_lines(
            self._lockdown_effective_orders(MK, after['active']))
        if mode == 'on':
            head = ("🔒 <b>LOCKDOWN включён оператором</b>" if not before['active']
                    else "🔒 <b>LOCKDOWN зафиксирован оператором</b> "
                         f"(был активен: {html.escape(before['by'])})")
            lines = [head, "каскад теперь (CF-фронт первым):", *order_lines,
                     "DNS клиентов — через туннель; клиенты подтянут /sub сами "
                     "(sing-box ≈ 6 ч), urltest и так обходит мёртвые outbound-ы",
                     "детектор не снимет сам — снять: /lockdown off · "
                     "вернуть авто: /lockdown auto",
                     "оповестить юзеров: /broadcast"]
        elif mode == 'off':
            head = ("🔓 <b>LOCKDOWN снят оператором</b>" if before['active']
                    else "ℹ️ <b>Lockdown не был активен</b> — зафиксирован off")
            lines = [head, "каскад теперь:", *order_lines,
                     "детектор не включит сам, пока режим off — "
                     "вернуть авто: /lockdown auto"]
        else:
            lines = ["🔁 <b>Lockdown: auto</b> — решает детектор "
                     f"(сигнатура {LOCKDOWN_ON_AFTER} прогона подряд → включит; "
                     f"{LOCKDOWN_OFF_AFTER} здоровых → снимет)",
                     "сейчас: " + ("🔴 активен" if after['active'] else "⚪️ не активен")]
            if after['active'] and not after['by'].startswith('auto:'):
                lines.append("⚠️ активен по решению оператора — детектор сам не снимет, "
                             "только /lockdown off")
            lines += ["каскад сейчас:", *order_lines]
        return "\n".join(lines)

    # ----- /whoami -----

    def show_whoami(self, chat_id: str, args: list) -> None:
        """Echo back the caller's id + admin flag — useful when callback
        ids look wrong or you wonder if your forum-group send is admin-
        gated correctly."""
        lines = [
            "🆔 <b>whoami</b>",
            f"• chat_id: <code>{chat_id}</code>",
            f"• super_admin_id: <code>{getattr(self.config, 'SUPER_ADMIN_ID', '?')}</code>",
            f"• forum group id: <code>{getattr(self.config, 'FORUM_GROUP_ID', '?')}</code>",
            f"• you are admin here: <b>yes</b>",
        ]
        self.bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /onlines -----

    # How stale a presence row may be and still count as "right now".
    # The exit reporter ticks every 5 min, so a fresh row can already
    # be that old; 12 min means one missed tick doesn't blank the
    # column, while a user who actually left ages out within ~2 ticks.
    PRESENCE_WINDOW_MIN = 12

    # Short labels for the protocol column. Keys are the normalised
    # proto names web_server._EXIT_TAG_PROTO emits, plus 'hy2'.
    _PROTO_LABEL = {
        'reality': 'Reality',
        'cf-ws': 'WS',
        'ss2022': 'ShadowTLS',
        'xhttp': 'XHTTP',
        'hy2': 'Hy2',
        'hy2t': 'Hy2-Turbo',
        'xhr': 'XHTTP-R',
    }

    def _unit_ages(self, window_s: float) -> dict:
        """email → seconds since a unit on exit (§81) last saw the user, for
        those seen within ``window_s``. The panel knows nothing of a unit:
        neither its /onlines nor lastOnline has these users. ``{}`` on any
        read error."""
        try:
            now = time.time()
            seen = units.seen_since(self.db, now - window_s)
            if not seen:
                return {}
            with self.db._connect() as conn:
                rows = conn.execute("SELECT chat_id, email FROM users "
                                    "WHERE email IS NOT NULL AND email != ''").fetchall()
            return {email: max(0.0, now - seen[str(cid)])
                    for cid, email in rows if str(cid) in seen}
        except Exception as e:
            logger.warning(f"/onlines: units lookup failed: {e}")
            return {}

    def _protocol_by_email(self) -> dict:
        """email → protocol label, for the /onlines protocol column.

        Three feeds, because no single source knows every transport:

        - ``user_presence`` — the xray inbounds (Reality / WS /
          ShadowTLS / XHTTP). Only the EXIT node's access.log carries
          the inbound tag, so this arrives via its 5-min report. The
          panel can't substitute: client_traffics is UNIQUE(email), so
          lastOnline and up/down are shared across inbounds and
          attribute a user to all of them at once.
        - ``hy2_auth_log`` — Hysteria2 is a separate binary that never
          writes to that log. Its auth callback fires on connect, so a
          recent row means "came up on hy2". It does NOT repeat during
          a long quiet session, so an old row ages out and the user
          reads as unknown protocol rather than as offline.
        - ``unit_presence`` — the server straight on exit (§81). The app
          checks every server it holds, so its row only fills a gap: a user
          the other two name keeps their protocol.

        Returns ``{}`` on any DB error — the caller renders '—' and the
        rest of /onlines still works.
        """
        out: dict = {}
        window = f'-{self.PRESENCE_WINDOW_MIN} minutes'
        try:
            with self.db._connect() as conn:
                for email, proto in conn.execute(
                    "SELECT email, proto FROM user_presence "
                    "WHERE datetime(seen_at) >= datetime('now', ?)",
                    (window,),
                ):
                    if email and proto:
                        out[email] = self._PROTO_LABEL.get(proto, proto)

                # hy2 overrides an xray row: a user can hold both (the
                # sing-box config keeps every outbound alive), but UDP
                # and calls only ride hy2, so that's the interesting one.
                rows = conn.execute(
                    "SELECT DISTINCT chat_id FROM hy2_auth_log "
                    "WHERE decision IN ('allow', 'ok') "
                    "  AND ts >= datetime('now', ?)",
                    (window,),
                ).fetchall()
                if rows:
                    ids = {str(r[0]) for r in rows if r[0] is not None}
                    for cid, email in conn.execute(
                        "SELECT chat_id, email FROM users "
                        "WHERE email IS NOT NULL AND email != ''"
                    ):
                        if str(cid) in ids and email:
                            out[email] = self._PROTO_LABEL['hy2']
        except Exception as e:
            logger.warning(f"/onlines: presence lookup failed: {e}")
            return {}
        for email in self._unit_ages(self.PRESENCE_WINDOW_MIN * 60):
            out.setdefault(email, exit_direct.LABEL)
        return out

    def show_onlines(self, chat_id: str, args: list) -> None:
        """Live snapshot of who's connected right now.

        Aggregates four sources: access.log (xray_log.summarize_activity)
        for emails + per-IP counts, 3x-ui's /onlines API for the panel
        signal, the units on exit (§81) for those who go past the panel,
        and the xray-reload sidecar's /tcp-stats for per-IP RTTs from
        `ss -tin` on the entry node. Output mirrors what the
        dashboard shows so the admin doesn't have to leave the chat to
        check who's live.
        """
        # Track data source status for diagnostics
        source_status = {
            'xray_log': '✗',
            'xui_api': '✗',
            'tcp_stats': '✗',
            'geoip': '✗',
            'presence': '— (not checked)',
        }
        source_errors = {}

        # Try xray_log (access.log parsing)
        try:
            from bot.services.xray_log import summarize_activity
            from bot.services.xui_reload import get_tcp_stats
            activity = summarize_activity()
            if activity is not None:
                source_status['xray_log'] = '✓'
            else:
                activity = {}
        except PermissionError as e:
            activity = {}
            source_status['xray_log'] = '✗ (perm denied)'
            source_errors['xray_log'] = f"Permission denied: {e}"
            logger.warning(f"/onlines: log permission denied: {e}")
        except FileNotFoundError as e:
            activity = {}
            source_status['xray_log'] = '✗ (not found)'
            source_errors['xray_log'] = f"File not found: {e}"
            logger.warning(f"/onlines: log file not found: {e}")
        except Exception as e:
            activity = {}
            source_status['xray_log'] = f'✗ ({type(e).__name__})'
            source_errors['xray_log'] = str(e)[:100]
            logger.warning(f"/onlines: log parse failed: {e}")

        # Try X-UI API
        try:
            xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
            panel_emails: set = set()
            if xui and hasattr(xui, 'api') and xui.api:
                panel_result = xui.api.get_online_clients_sync()
                panel_emails = set(panel_result)
                if panel_result is not None:
                    source_status['xui_api'] = '✓'
            else:
                source_status['xui_api'] = '— (not configured)'
        except ConnectionRefusedError as e:
            panel_emails = set()
            source_status['xui_api'] = '✗ (conn refused)'
            source_errors['xui_api'] = f"Connection refused: {e}"
            logger.warning(f"/onlines: xui api connection refused: {e}")
        except Exception as e:
            panel_emails = set()
            source_status['xui_api'] = f'✗ ({type(e).__name__})'
            source_errors['xui_api'] = str(e)[:100]
            logger.warning(f"/onlines: xui api failed: {e}")

        # lastOnline from the panel's accounting rows. The fork's
        # /onlines endpoint returns [] — but clientStats.lastOnline is
        # maintained live by the panel stats job (and by the hy2 bridge
        # for hysteria-only users), so it is the authoritative "online"
        # signal in API mode.
        last_online_min: dict = {}
        try:
            if xui and getattr(xui, 'api', None):
                import time as _time
                now_ms = _time.time() * 1000
                for ib in (xui._run_sync(xui.api.get_inbounds()) or []):
                    for cs in (ib.get('clientStats') or []):
                        lo = cs.get('lastOnline') or 0
                        if lo and now_ms - lo < 5 * 60 * 1000:
                            em = cs.get('email')
                            age = int((now_ms - lo) / 60000)
                            if em and (em not in last_online_min
                                       or age < last_online_min[em]):
                                last_online_min[em] = age
                source_status['xui_api'] = '✓'
        except Exception as e:
            logger.warning(f"/onlines: lastOnline fetch failed: {e}")
        for em, age_s in self._unit_ages(units.ONLINE_WINDOW_S).items():
            age = int(age_s / 60)
            if em not in last_online_min or age < last_online_min[em]:
                last_online_min[em] = age

        # Try TCP stats
        try:
            rtt_by_ip = get_tcp_stats()
            if rtt_by_ip:
                source_status['tcp_stats'] = '✓'
            else:
                rtt_by_ip = {}
                source_status['tcp_stats'] = '— (no data)'
        except ConnectionRefusedError as e:
            rtt_by_ip = {}
            source_status['tcp_stats'] = '✗ (conn refused)'
            source_errors['tcp_stats'] = "Connection refused to xray-reload sidecar"
            logger.warning(f"/onlines: tcp stats connection refused: {e}")
        except Exception as e:
            rtt_by_ip = {}
            source_status['tcp_stats'] = f'✗ ({type(e).__name__})'
            source_errors['tcp_stats'] = str(e)[:100]

        # GeoIP (soft import — works even if maxminddb is missing)
        try:
            from bot.services.geoip import lookup as geo_lookup
            if geo_lookup:
                source_status['geoip'] = '✓'
        except Exception:
            geo_lookup = None

        emails = sorted(
            set(activity.keys()) | panel_emails | set(last_online_min)
        )

        # Check if all primary sources failed
        all_sources_failed = (
            source_status['xray_log'].startswith('✗') and
            source_status['xui_api'].startswith('✗')
        )

        if not emails:
            # No online users - show diagnostic info
            diag_lines = [
                "⚪ <b>Сейчас никто не подключён.</b>\n",
                "📊 <b>Статус источников данных:</b>\n",
                f"• access.log (xray_log): {source_status['xray_log']}",
                f"• X-UI API: {source_status['xui_api']}",
                f"• TCP stats: {source_status['tcp_stats']}",
                f"• GeoIP: {source_status['geoip']}",
                f"• Протокол (presence): "
                f"{'✓' if self._protocol_by_email() else '— (нет свежих данных)'}",
            ]

            # Add error details if available
            if source_errors:
                diag_lines.append("\n<b>Ошибки:</b>")
                for src, err in source_errors.items():
                    diag_lines.append(f"• {src}: <code>{err[:80]}</code>")

            # Add fix hints when all sources failed
            if all_sources_failed:
                diag_lines.append("\n💡 <b>Возможные решения:</b>")
                if source_status['xray_log'].startswith('✗'):
                    diag_lines.append("• <b>access.log:</b> sudo chmod +r /var/lib/docker/volumes/vpn-bot_3xui-data/_data/access.log")
                if source_status['xui_api'].startswith('✗'):
                    diag_lines.append("• <b>X-UI:</b> curl http://127.0.0.1:2026/this_is_fine/")

            self.bot.send_message(
                chat_id=chat_id,
                text="\n".join(diag_lines),
                parse_mode='HTML',
                message_thread_id=self._get_thread_id(chat_id),
            )
            return

        # Map email → user row (for username + consumed_gb).
        users_by_email = {}
        try:
            for u in self.db.get_all_users():
                if u.email:
                    users_by_email[u.email] = u
        except Exception as e:
            logger.warning(f"/onlines: users fetch failed: {e}")

        # Per-email traffic from x-ui
        traffic_by_email = {}
        try:
            if xui:
                traffic_by_email = xui.get_all_traffic() or {}
        except Exception as e:
            logger.warning(f"/onlines: traffic fetch failed: {e}")

        # Which transport each user is on right now.
        proto_by_email = self._protocol_by_email()
        source_status['presence'] = '✓' if proto_by_email else '— (no data)'

        lines = [f"🟢 <b>Сейчас онлайн: {len(emails)}</b>"]

        # Add source status indicators when data is degraded
        degraded_sources = [k for k, v in source_status.items() if v.startswith('✗')]
        if degraded_sources:
            src_summary = ", ".join([f"{k}: {source_status[k]}" for k in degraded_sources])
            lines.append(f"<i>⚠️ Данные неполные: {src_summary}</i>\n")
        else:
            lines.append("")
        for email in emails:
            user = users_by_email.get(email)
            uname = user_label(user) if user else email[:30]
            act = activity.get(email, {})
            seen = last_online_min.get(email)
            seen_str = (' (только что)' if seen == 0
                        else f' ({seen} мин назад)' if seen is not None
                        else '')
            ips = act.get('ips') or []
            # Build "🇷🇺 91.246… , 🇰🇿 95.55…" with flags when GeoIP
            # is available — useful to spot one-key-two-countries.
            geo_per_ip = []
            cc_set = set()
            for ip in ips:
                if geo_lookup:
                    g = geo_lookup(ip)
                    if g:
                        cc, flag = g
                        cc_set.add(cc)
                        geo_per_ip.append(f"{flag} {ip}")
                        continue
                geo_per_ip.append(ip)
            ips_str = ", ".join(geo_per_ip) if geo_per_ip else "—"
            sharing_marker = " 🚨" if len(cc_set) > 1 else ""
            ip_count = act.get('distinct_ips') or 0
            limit = (user.limit_ip if user else None) or '—'
            conns = act.get('active_connections') or 0
            dests = act.get('distinct_destinations') or 0
            # Avg RTT across user's IPs
            rtts = [rtt_by_ip[ip] for ip in ips if ip in rtt_by_ip]
            rtt_str = f"{round(sum(rtts) / len(rtts), 1)} ms" if rtts else "—"
            # Consumption (bot DB knows quota, x-ui DB knows actual usage)
            t = traffic_by_email.get(email) or {}
            consumed = (t.get('upload', 0) + t.get('download', 0)) / (1024 ** 3)
            quota = user.quota_gb if user else None
            traffic_str = (
                f"{consumed:.2f}/{quota} GB" if quota
                else f"{consumed:.2f} GB"
            )
            proto_str = proto_by_email.get(email, '—')
            lines.append(
                f"• {uname}{sharing_marker}{seen_str} "
                f"· 🔐 {proto_str} "
                f"· 🔢 {ip_count}/{limit} IP "
                f"· 📶 {rtt_str} "
                f"· 📊 {traffic_str}\n"
                f"   <code>{ips_str}</code> "
                f"· {conns} соед. · {dests} назн."
            )

        text = "\n".join(lines)
        if len(text) > 3900:  # Telegram cap is 4096
            text = text[:3900] + "\n…(обрезано)"
        self.bot.send_message(
            chat_id=chat_id, text=text, parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /find <text> -----

    def find_user(self, chat_id: str, args: list) -> None:
        """Fuzzy search across username / chat_id / email / uuid prefix."""
        if not args:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Формат: /find <текст>\n"
                     "Ищет по username, chat_id, email и uuid (префикс).",
            )
            return

        query = ' '.join(args).strip().lstrip('@')
        if len(query) < 2:
            self.bot.send_message(chat_id=chat_id, text="❌ Минимум 2 символа.")
            return

        like = f"%{query}%"
        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT chat_id, username, status, email, uuid, quota_gb, "
                    "       contact_email "
                    "FROM users "
                    "WHERE chat_id LIKE ? COLLATE NOCASE "
                    "   OR username LIKE ? COLLATE NOCASE "
                    "   OR email LIKE ? COLLATE NOCASE "
                    "   OR uuid LIKE ? COLLATE NOCASE "
                    "   OR contact_email LIKE ? COLLATE NOCASE "
                    "ORDER BY (status='paid') DESC, (status='demo') DESC, chat_id "
                    "LIMIT 20",
                    (like, like, like, like, like),
                ).fetchall()
        except Exception as e:
            logger.exception(f"find_user query failed: {e}")
            self.bot.send_message(chat_id=chat_id, text=f"❌ DB error: {e}")
            return

        if not rows:
            self.bot.send_message(
                chat_id=chat_id,
                text=f"🔍 Ничего не найдено по <code>{query}</code>.",
                parse_mode='HTML',
            )
            return

        lines = [f"🔍 <b>Найдено {len(rows)} (топ 20)</b>"]
        for r in rows:
            cid, uname, status, email, uuid, quota, contact = r
            uname_part = user_label(username=uname, chat_id=cid,
                                    contact_email=contact, fallback="—")
            email_short = email or "—"
            uuid_short = (uuid[:8] + "…") if uuid else "—"
            lines.append(
                f"• <code>{cid}</code> · {uname_part} · {status} · "
                f"{quota or 0}GB · <code>{uuid_short}</code> · {email_short}"
            )
        self.bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /recent [N] -----

    def show_recent_actions(self, chat_id: str, args: list) -> None:
        """Last N admin_actions rows (default 15, max 50)."""
        try:
            n = int(args[0]) if args else 15
        except (ValueError, IndexError):
            n = 15
        n = max(1, min(n, 50))

        try:
            with self.db._connect() as conn:
                rows = conn.execute(
                    "SELECT admin_id, action, target_id, created_at "
                    "FROM admin_actions ORDER BY id DESC LIMIT ?",
                    (n,),
                ).fetchall()
        except Exception as e:
            self.bot.send_message(chat_id=chat_id, text=f"❌ DB error: {e}")
            return

        if not rows:
            self.bot.send_message(chat_id=chat_id, text="📭 Журнал пуст.")
            return

        lines = [f"📜 <b>Последние {len(rows)} действий</b>"]
        for r in rows:
            adm, act, tgt, when = r
            when_short = (when or '')[5:16].replace('T', ' ')  # MM-DD HH:MM
            tgt_short = f" → <code>{tgt}</code>" if tgt else ""
            lines.append(f"• <code>{when_short}</code> {act}{tgt_short} <i>(by {adm})</i>")
        self.bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /repair_stuck -----

    def repair_stuck_support(self, chat_id: str, args: list) -> None:
        """Manually trigger the support_state_repair scheduler job.

        Reverts users whose ``status=support_topic`` AND
        ``support_topic_id IS NULL`` back to their previous_state
        (or DEMO/NEW based on whether a key was issued). Useful when
        you don't want to wait for the next hourly tick.
        """
        notifier = (
            self.bot.services.get('notifications')
            if hasattr(self.bot, 'services') else None
        )
        if not notifier:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ NotificationService недоступен — попроси агента (/ai) перезапустить бота.",
            )
            return
        try:
            before_count = 0
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE status='support_topic' AND support_topic_id IS NULL"
                ).fetchone()
                if row:
                    before_count = row[0]
            notifier._repair_stuck_support_users_sync()
            with self.db._connect() as conn:
                row = conn.execute(
                    "SELECT COUNT(*) FROM users WHERE status='support_topic' AND support_topic_id IS NULL"
                ).fetchone()
                after_count = row[0] if row else 0
            fixed = before_count - after_count
            self.bot.send_message(
                chat_id=chat_id,
                text=(
                    f"🩹 Восстановлено: <b>{fixed}</b> юзеров.\n"
                    f"До: {before_count} застрявших · после: {after_count}"
                ),
                parse_mode='HTML',
                message_thread_id=self._get_thread_id(chat_id),
            )
        except Exception as e:
            logger.exception("repair_stuck_support failed")
            self.bot.send_message(chat_id=chat_id, text=f"❌ {e}")

    # ----- /topics -----

    def show_topics(self, chat_id: str, args: list) -> None:
        """Dump current TOPIC_* env values + the forum group id.

        Handy after forum_bootstrap re-created topics with new ids."""
        cfg = self.config
        forum_id = getattr(cfg, 'FORUM_GROUP_ID', None)
        topic_attrs = [
            'TOPIC_REQUESTS', 'TOPIC_USERS', 'TOPIC_DEMO',
            'TOPIC_REJECTED', 'TOPIC_STATS', 'TOPIC_PAYMENTS',
            'TOPIC_SUPPORT', 'TOPIC_SOLVED', 'TOPIC_AI',
        ]
        lines = [
            "📋 <b>Forum topology</b>",
            f"• Group: <code>{forum_id}</code>",
            f"• Enabled: <b>{getattr(cfg, 'FORUM_ENABLED', False)}</b>",
            "",
        ]
        for name in topic_attrs:
            val = getattr(cfg, name, None)
            mark = '✓' if val else '✗'
            lines.append(f"{mark} <code>{name}</code> = {val}")
        self.bot.send_message(
            chat_id=chat_id, text="\n".join(lines), parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /quota @user N -----

    def set_quota(self, chat_id: str, args: list) -> None:
        """Set arbitrary quota in GB (replaces, not adds — unlike grant_100gb)."""
        if len(args) < 2:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Формат: /quota @username N\n(N — лимит в ГБ; ставит, не прибавляет)",
            )
            return

        target = self._resolve_target(args[0])
        if not target:
            self.bot.send_message(chat_id=chat_id, text="❌ Пользователь не найден.")
            return

        try:
            gb = float(args[1])
        except ValueError:
            self.bot.send_message(chat_id=chat_id, text="❌ N должно быть числом.")
            return
        if gb < 0 or gb > 100000:
            self.bot.send_message(chat_id=chat_id, text="❌ N вне диапазона 0–100000.")
            return

        user = self.db.get_user(target.chat_id)
        if not user:
            self.bot.send_message(chat_id=chat_id, text="❌ Юзер исчез между запросом и записью.")
            return
        old = user.quota_gb or 0
        user.quota_gb = gb
        self.db.save_user(user)

        # Propagate to x-ui. In-place update — NOT add_client: re-adding
        # an existing email makes the service delete + re-add the client,
        # which wipes its accounted traffic (and with it the quota state).
        xui_msg = ''
        if user.email:
            xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
            if xui:
                try:
                    ok = xui.sync_client_settings_sync(
                        user.email, {'totalGB': int(gb * BYTES_PER_GB)})
                    xui_msg = ' (x-ui sync OK)' if ok else ' (x-ui sync FAILED)'
                except Exception as e:
                    xui_msg = f' (x-ui error: {e})'

        try:
            admin_id = str(self.config.SUPER_ADMIN_ID)
            self.db.log_admin_action(admin_id, 'cmd_quota', str(target.chat_id), f"{old} → {gb}")
        except Exception:
            pass

        uname = user_label(target)
        self.bot.send_message(
            chat_id=chat_id,
            text=f"⚙️ Квота {uname}: <b>{old}</b> → <b>{gb}</b> ГБ{xui_msg}",
            parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /expire @user YYYY-MM-DD -----

    def set_expire(self, chat_id: str, args: list) -> None:
        """Set ``subscription_expiry`` to an explicit date. Also updates
        the active row in ``subscriptions`` if one exists, so the
        dashboard buckets stay consistent.
        """
        if len(args) < 2:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Формат: /expire @username YYYY-MM-DD",
            )
            return

        target = self._resolve_target(args[0])
        if not target:
            self.bot.send_message(chat_id=chat_id, text="❌ Пользователь не найден.")
            return

        date_str = args[1].strip()
        try:
            dt = datetime.strptime(date_str, '%Y-%m-%d')
        except ValueError:
            self.bot.send_message(
                chat_id=chat_id,
                text="❌ Формат даты: YYYY-MM-DD (например, 2026-12-31).",
            )
            return

        # Store as ISO string at end-of-day for clarity
        new_expiry = (dt + timedelta(hours=23, minutes=59)).isoformat()

        user = self.db.get_user(target.chat_id)
        if not user:
            self.bot.send_message(chat_id=chat_id, text="❌ Юзер исчез между запросом и записью.")
            return
        old = user.subscription_expiry or '—'
        user.subscription_expiry = new_expiry
        self.db.save_user(user)

        # Mirror into subscriptions.expires_at if active row exists.
        subs_msg = ''
        try:
            with self.db._connect() as conn:
                cur = conn.execute(
                    "UPDATE subscriptions SET expires_at = ? "
                    "WHERE chat_id = ? AND is_active = 1",
                    (new_expiry, str(target.chat_id)),
                )
                if cur.rowcount:
                    subs_msg = f' (subscriptions: {cur.rowcount} row)'
        except Exception as e:
            subs_msg = f' (subscriptions sync error: {e})'

        # Mirror into the panel client — otherwise 3x-ui keeps the old
        # expiryTime and disables the key while the bot considers the
        # user paid (bit every paid user when the July grant lapsed).
        xui_msg = ''
        if user.email:
            xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
            if xui:
                try:
                    expiry_ms = int(
                        (dt + timedelta(hours=23, minutes=59)).timestamp() * 1000
                    )
                    ok = xui.sync_client_settings_sync(
                        user.email, {'expiryTime': expiry_ms, 'enable': True})
                    xui_msg = ' (x-ui OK)' if ok else ' (x-ui FAILED)'
                except Exception as e:
                    xui_msg = f' (x-ui error: {e})'

        try:
            admin_id = str(self.config.SUPER_ADMIN_ID)
            self.db.log_admin_action(
                admin_id, 'cmd_expire', str(target.chat_id),
                f"{old} → {date_str}",
            )
        except Exception:
            pass

        uname = user_label(target)
        self.bot.send_message(
            chat_id=chat_id,
            text=f"📅 Подписка {uname} до <b>{date_str}</b>{subs_msg}{xui_msg}",
            parse_mode='HTML',
            message_thread_id=self._get_thread_id(chat_id),
        )

    # ----- /addmail email@host [gb] [days] -----

    # Default grant for a manually-added email-only user. Chosen over the
    # 7-day demo because such a user can't easily re-request via Telegram —
    # a demo that silently expires would strand them.
    MAIL_DEFAULT_GB = 100
    MAIL_DEFAULT_DAYS = 30

    def add_mail_user(self, chat_id: str, args: list) -> None:
        """Create an email-only user (no Telegram account), register the
        key in X-UI, and email them the subscription link + setup guide.

        Usage: /addmail user@example.com [gb] [days]
        The address is both the delivery target and the user's stored
        contact_email. Re-running for the same address reuses the same
        user and UUID (installed keys keep working) and just re-sends.
        """
        thread_id = self._get_thread_id(chat_id)

        def reply(text: str) -> None:
            self.bot.send_message(chat_id=chat_id, text=text,
                                  parse_mode='HTML', message_thread_id=thread_id)

        if not args:
            reply("❌ Формат: <code>/addmail user@example.com [ГБ] [дней]</code>\n"
                  f"По умолчанию: {self.MAIL_DEFAULT_GB} ГБ, {self.MAIL_DEFAULT_DAYS} дней.")
            return

        from bot.utils.validators import validate_email
        email = args[0].strip()
        if not validate_email(email):
            reply("❌ Неверный формат email.")
            return

        gb = self.MAIL_DEFAULT_GB
        days = self.MAIL_DEFAULT_DAYS
        if len(args) >= 2:
            try:
                gb = int(args[1])
            except ValueError:
                reply("❌ ГБ должно быть числом.")
                return
        if len(args) >= 3:
            try:
                days = int(args[2])
            except ValueError:
                reply("❌ Дней должно быть числом.")
                return

        mailer = self.bot.services.get('email') if hasattr(self.bot, 'services') else None
        if mailer is None:
            from bot.services.email_service import EmailService
            mailer = EmailService(self.config)
        if not mailer.is_configured():
            reply("❌ Почта не настроена (SMTP_HOST). Заполни SMTP_* в .env и перезапусти бота.")
            return

        try:
            sub_url = self._provision_email_user(email, gb, days)
        except Exception as e:
            logger.exception("add_mail_user provisioning failed")
            reply(f"❌ Не удалось создать ключ: {str(e)[:200]}")
            return
        if not sub_url:
            reply("❌ Ключ создан, но не удалось собрать ссылку (проверь SUB_PUBLIC_URL / WEBAPP_URL).")
            return

        # SMTP handshake is seconds — send off the polling thread.
        import threading

        def _worker() -> None:
            ok = mailer.send_key(email, sub_url, lang='ru')
            if ok:
                reply(f"✉️ Готово. Пользователь <code>{email}</code> создан "
                      f"({gb} ГБ, {days} дн.), ключ и инструкция отправлены на почту.")
            else:
                reply(f"⚠️ Пользователь <code>{email}</code> создан, но письмо "
                      "не отправилось. Проверь SMTP и попробуй /addmail ещё раз.")

        threading.Thread(target=_worker, daemon=True,
                         name=f"addmail-{email}").start()

        try:
            self.db.log_admin_action(
                str(self.config.SUPER_ADMIN_ID), 'cmd_addmail', email,
                f"{gb}GB/{days}d")
        except Exception:
            pass

    def _provision_email_user(self, email: str, gb: int, days: int,
                              status: str = 'paid',
                              chat_id: Optional[str] = None) -> Optional[str]:
        """Create-or-update the email-only user + X-UI key. Returns the
        subscription URL. Raises on X-UI failure so the caller reports it.

        ``status``: 'paid' for the manual /addmail grant (default),
        'demo' for self-serve mail-intake approvals — freemium tier,
        renewed monthly by the quota job like every other demo user.

        ``chat_id``: the user to provision when the caller knows whose the
        address is («✅ Выдать» asks ``mail_intake.address_owner``, which
        reads ``contact_email`` with case and spaces aside, and its card
        names that user). Otherwise the exact ``contact_email`` match, or
        a new ``ext_`` user.
        """
        import asyncio
        import binascii
        from datetime import datetime, timedelta

        from bot.config.constants import UserState, Platform, BYTES_PER_GB
        from bot.models.user import User
        from bot.services.billing import demo_limit_ip, paid_limit_ip
        from bot.services.vpn import VPNService
        from bot.services.subscription import SubscriptionService

        # Stable synthetic id from the address: idempotent + can't collide
        # with a real Telegram chat id.
        existing = chat_id
        if existing is None:
            with self.db._connect() as c:
                row = c.execute(
                    "SELECT chat_id FROM users WHERE contact_email = ? LIMIT 1",
                    (email,),
                ).fetchone()
                if row:
                    existing = row[0]
        crc = binascii.crc32(email.encode()) & 0xFFFFFFFF
        target_chat = existing or f"ext_{crc:08x}"

        user = self.db.get_user(target_chat) or User(chat_id=target_chat, username=None)

        # Each tier's address limit: paid 5, demo 2 by default.
        tier_limit = demo_limit_ip if status == 'demo' else paid_limit_ip
        limit_ip = user.limit_ip = tier_limit(user, self.config)

        vpn = VPNService(self.config)
        if status == 'demo':
            # Past the next monthly renewal too: the days alone ran out on
            # the 31st for a key granted on the 1st of a 31-day month.
            from bot.services.monthly_renewal import demo_grant_expiry_ms
            expiry_ms = demo_grant_expiry_ms(days)
        else:
            expiry_ms = int((datetime.now() + timedelta(days=days)).timestamp() * 1000)
        if not user.uuid:
            client = vpn.create_client_config(
                chat_id=target_chat, username=None,
                traffic_gb=gb, expiry_days=days,
                comment=email,
            )
            client['limitIp'] = limit_ip
            client['expiryTime'] = expiry_ms
            user.uuid = client['id']
            user.email = client['email']
        else:
            # Re-issue: keep the UUID so an already-installed key still works.
            client = {
                "id": user.uuid, "flow": "xtls-rprx-vision", "email": user.email,
                "limitIp": limit_ip, "totalGB": gb * BYTES_PER_GB,
                "expiryTime": expiry_ms, "enable": True,
                "comment": email,
            }

        xui = self.bot.services.get('xui') if hasattr(self.bot, 'services') else None
        if xui is None:
            from bot.services.xui_service import XUIService
            xui = XUIService(self.config)
        if not asyncio.run(xui.sync_user(target_chat, client)):
            raise RuntimeError("X-UI sync failed")

        user.status = (UserState.DEMO.value if status == 'demo'
                       else UserState.PAID.value)
        user.platform = user.platform or Platform.ANDROID.value
        user.quota_gb = float(gb)
        # Demo is freemium: no paid-until date — the monthly job keeps
        # pushing the panel expiry forward like for every demo user.
        user.subscription_expiry = (
            None if status == 'demo'
            else (datetime.now() + timedelta(days=days)).isoformat()
        )
        user.contact_email = email
        self.db.save_user(user)

        return SubscriptionService(self.config).build_subscription_url(user)
