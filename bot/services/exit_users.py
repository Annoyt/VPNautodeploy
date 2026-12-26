"""Is the user sync on exit working (AGENTS.md §87)?

The panel on exit drops a client from the running Shadowsocks inbound on
every edit, and ``scripts/xray_user_sync.py`` on exit brings it back within
about a minute. The bot cannot see exit itself: the healthcheck on entry looks
every 15 minutes, and its report says ``user_sync``: ``alive``, ``silent``,
``absent`` or null (it could not look).
"""

import json
import sqlite3
from datetime import datetime, timedelta

# Two runs of the healthcheck's timer and a little: one report may be lost.
REPORT_MAX_AGE = timedelta(minutes=35)


def user_sync_alive(db_path: str, now: datetime = None) -> bool:
    """True only when the newest healthcheck report that could look at exit is
    fresh and says so. ``now``: naive UTC, like the reports' ``ts``."""
    now = now or datetime.utcnow()
    try:
        conn = sqlite3.connect(db_path)
        try:
            for ts, body in conn.execute("SELECT ts, report_json FROM healthcheck_reports "
                                         "ORDER BY id DESC"):
                if now - datetime.fromisoformat(ts) > REPORT_MAX_AGE:
                    break
                said = json.loads(body).get('user_sync')
                if said is not None:
                    return said == 'alive'
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, TypeError, AttributeError):
        pass
    return False
