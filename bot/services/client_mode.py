"""How a user's NekoVPN app picks its server (AGENTS.md §78).

Since 2026-12-04 the Clash profile offers each server in VPN as
``<server> → Cascade``: picked by hand, with Cascade taking over when the
server stops answering. Before that a pick was a bare server, and a select
group never falls over: nia's app held a dead hy2 for three hours.

The app (client PR #39, NekoVPN 0.9.5-neko.2 and later) adds ``neko_mode``
to each download of its profile from our bot. The values:
  * ``cascade``, ``auto``: VPN's automatic groups;
  * ``pick:<server>``: a server picked by hand, Cascade behind it;
  * ``server``: a bare server, a pick from a profile older than §78 with
    nothing behind it. The one mode without a way out;
  * ``zone``: a country.
This module keeps the last one per user (``client_modes``) for the
dashboard. Nothing in the profile depends on it.
"""

import re
from datetime import datetime, timezone
from typing import Optional

TABLE = 'client_modes'
PARAM = 'neko_mode'
_MODE_RE = re.compile(r'^(cascade|auto|server|zone|pick(?::[a-z0-9-]{1,32})?)$')


def ensure_table(db) -> None:
    with db._connect() as conn:
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS {TABLE} ("
            "chat_id TEXT PRIMARY KEY, mode TEXT NOT NULL, updated_at TEXT NOT NULL)")
        conn.commit()


def parse(raw) -> Optional[str]:
    """The mode from the query parameter, or None for anything else."""
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    mode = raw.strip().lower()
    return mode if _MODE_RE.match(mode) else None


def record(db, chat_id, raw, now: Optional[datetime] = None) -> bool:
    """Keep the user's latest mode; an unreadable one changes nothing."""
    mode = parse(raw)
    if mode is None or not chat_id:
        return False
    at = (now or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ')
    ensure_table(db)
    with db._connect() as conn:
        conn.execute(
            f"INSERT INTO {TABLE} (chat_id, mode, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET mode = excluded.mode, "
            "updated_at = excluded.updated_at",
            (str(chat_id), mode, at))
        conn.commit()
    return True


def describe(mode: str) -> str:
    """What the admin reads about a mode."""
    if mode == 'cascade':
        return 'Cascade — сам выбирает живой сервер'
    if mode == 'auto':
        return 'Auto — самый быстрый сервер'
    if mode == 'zone':
        return 'страна, выбранная вручную'
    if mode == 'server':
        return 'сервер вручную, без подстраховки (старый профиль)'
    server = mode.split(':', 1)[1] if ':' in mode else ''
    return (f'{server} вручную, при сбое — Cascade' if server
            else 'сервер вручную, при сбое — Cascade')


def of(db, chat_id) -> Optional[dict]:
    """``{"mode", "text", "way_out", "updated_at"}`` of the user's latest
    report, None before the first one."""
    ensure_table(db)
    with db._connect() as conn:
        row = conn.execute(
            f"SELECT mode, updated_at FROM {TABLE} WHERE chat_id = ?",
            (str(chat_id),)).fetchone()
    if row is None:
        return None
    mode = row[0]
    return {'mode': mode, 'text': describe(mode), 'way_out': mode != 'server',
            'updated_at': row[1]}
