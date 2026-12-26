"""Units: each protocol in a docker container of its own, its users from the
bot (IMPROVEMENT_PLAN G1, AGENTS.md §77). Step 1 is the testers, and nothing
here touches the quota or billing: it only counts.

A unit is one xray, pinned by digest, with one inbound, in its own container
on a node (``exit`` first). A root agent on the node (``scripts/unit_agent.py``,
a timer every minute) asks the bot whom each unit carries, applies that
through xray's API and reports back. Both requests carry the exit reporters'
token (``X-DPI-Token``).

* **Who** (``GET /api/units/users``, ``users_payload``): the chat_ids in
  ``app_settings.unit_testers`` (separated by commas or spaces) whose status
  holds a key (demo, paid, support_topic) and whose uuid is well formed;
  every unit gets the same list. Dates and quotas are not looked at: a
  lapsed payer (still status paid) is listed. The word ``paid`` among them
  adds every payer whose date has not passed (``ru_exit._eligible``, the
  rule of xhr and the SSH path). ``[{"uuid", "label"}]``: VLESS
  checks the uuid itself, and the label (``ssh_exit.username_for``, ``n`` +
  12 hex of sha256(uuid)) is the user's name inside xray, what it counts and
  lists them under. A read error raises: the endpoint answers 503, never an
  empty list (the agent would drop every user).
* **What comes back** (``POST /api/units/report``, ``store_report``), one
  transaction per report:

  - each unit's status (``unit_status``). Its public half (pbk, short ids,
    SNI) is the one the unit last RAN with: only a ``running`` report
    replaces it. After a new spec that did not come up the agent reports
    the new spec's half while the previous config runs;
  - who is online, from which addresses (``unit_presence``, a row per node,
    unit and label): a report replaces the addresses of every unit it names,
    and a label it leaves out keeps its last_seen with no addresses;
  - per-user traffic in batches, added up per UTC day of the batch's ts
    (``unit_traffic``). A batch counts once, by its id
    (``unit_report_batches``, kept 14 days): the agent keeps a batch until
    an answer acks it, and a batch seen before is acked again, not added.

  A label resolves to the chat_id of the keyed user whose uuid hashes to it,
  NULL when none does.
* **Who reads it in the bot** (§81): ``running_public`` (the profile's
  server); ``month_traffic`` / ``counted`` (added to what the panel counted
  in the app's quota card, the bot's screens and the 80 % warning; nobody is
  cut by it); ``seen_since`` (/onlines, a report's facts, the /sos answer);
  ``health`` (the alert).
* **The dashboard** (``GET /api/admin/units``, ``admin_summary``): per unit
  its status, how many are online now and today's traffic. Counts and sums
  only: no uuid, label or address.

What a report may hold, and what happens to the rest:

* 400 (``BadReport``, nothing stored): not an object, a node that is not a
  name, ``units`` / ``online`` / ``traffic`` that is not a list, a batch
  that is not an object or whose id, ts or rows are off. That is a broken
  agent, never data.
* Over a cap, left out: units past 32, online entries past 5000, addresses
  past the 16 latest of a label. Batches past 1440 are not looked at and not
  acked: they come again in the next report. A batch of more than 5000 rows
  is neither stored nor acked, its rows counted as skipped: a batch is
  stored whole or not at all.
* Left out one by one: a unit entry without a valid name, an online entry
  with a bad unit or label or no valid address, an address the
  ``ipaddress`` module does not read. A traffic row with a bad unit, label,
  up or down is skipped and counted in the answer's ``skipped``.

The tables are created here on first use; ``init_db()`` does not know them.
Backups carry them (``scripts/service_backup.py``), addresses included.
"""

import ipaddress
import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from bot.services.neko_client import KEY_STATUSES
from bot.services.ru_exit import _eligible
from bot.services.ssh_exit import username_for

logger = logging.getLogger(__name__)

NAME_RE = re.compile(r'^[a-z][a-z0-9-]{0,31}$')      # unit and node names
LABEL_RE = re.compile(r'^n[0-9a-f]{12}$')            # ssh_exit.username_for
BATCH_ID_RE = re.compile(r'^[0-9a-f]{16,64}$')
# Lowercase only: the uuid is lowercased first. xray reads a VLESS id that is
# not a UUID as the name of a UUIDv5, some other id: a malformed one is skipped.
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')

TESTERS_KEY = 'unit_testers'
PAID_WORD = 'paid'                    # in unit_testers: every payer within the date
AUDIENCE = 'testers'

MAX_UNITS_ASKED = 16
MAX_REPORT_BYTES = 512 * 1024
MAX_UNITS = 32
MAX_ONLINE = 5000
MAX_IPS = 16
MAX_BATCHES = 1440
MAX_ROWS = 5000
MAX_PUBLIC_BYTES = 4096
# Bytes in one row or a unit's memory: a minute's counter is far below a
# PiB, and the sums stay well inside sqlite's 64-bit integers.
MAX_COUNTER = 1 << 50
TS_LIMIT = 1 << 32                    # unix seconds; a millisecond stamp is over it
BATCH_RETENTION_S = 14 * 86400
ONLINE_WINDOW_S = 300
# The status's free-text fields and how much of each is kept.
TEXT_FIELDS = (('kind', 32), ('state', 32), ('image', 256), ('started_at', 64),
               ('config_hash', 128))

_SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS unit_status (
        node TEXT NOT NULL,
        unit TEXT NOT NULL,
        kind TEXT,
        state TEXT,
        image TEXT,
        started_at TEXT,
        port INTEGER,
        public_json TEXT,
        users INTEGER,
        mem_kb INTEGER,
        config_hash TEXT,
        updated_at REAL,
        PRIMARY KEY (node, unit)
    )''',
    '''CREATE TABLE IF NOT EXISTS unit_traffic (
        day TEXT NOT NULL,           -- UTC date of the batch's ts
        node TEXT NOT NULL,
        unit TEXT NOT NULL,
        label TEXT NOT NULL,
        chat_id TEXT,                -- NULL: no keyed user has this label
        up INTEGER NOT NULL DEFAULT 0,
        down INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (day, node, unit, label)
    )''',
    '''CREATE TABLE IF NOT EXISTS unit_presence (
        node TEXT NOT NULL,
        unit TEXT NOT NULL,
        label TEXT NOT NULL,
        chat_id TEXT,
        ips_json TEXT NOT NULL DEFAULT '[]',   -- [{"ip", "last_seen"}], latest first
        last_seen REAL,
        updated_at REAL,
        PRIMARY KEY (node, unit, label)
    )''',
    '''CREATE TABLE IF NOT EXISTS unit_report_batches (
        id TEXT PRIMARY KEY,
        received_at REAL NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_unit_report_batches_received '
    'ON unit_report_batches(received_at)',
)


class BadReport(ValueError):
    """The report is not what the agent sends; the message names the field,
    never a value."""


def _create(conn) -> None:
    for statement in _SCHEMA:
        conn.execute(statement)


def ensure_tables(db) -> None:
    conn = db._connect()
    try:
        _create(conn)
        conn.commit()
    finally:
        conn.close()


def _is_name(value) -> bool:
    return isinstance(value, str) and NAME_RE.fullmatch(value) is not None


def _is_label(value) -> bool:
    return isinstance(value, str) and LABEL_RE.fullmatch(value) is not None


def _day(ts) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%d')


# ---------- who each unit carries ----------

def unit_names(values) -> Optional[list]:
    """The names of ``?unit=<name>&unit=<name>``, once each: 1-16 of them,
    each a NAME_RE; None when that is not so."""
    values = list(values)
    if not 1 <= len(values) <= MAX_UNITS_ASKED or not all(_is_name(v) for v in values):
        return None
    return list(dict.fromkeys(values))


def parse_testers(raw) -> set:
    """The chat_ids of ``unit_testers``, separated by commas or spaces. A
    JSON list (how ``client_testers`` is kept) reads the same."""
    parts = (p.strip('[]"\'') for p in re.split(r'[\s,]+', str(raw or '')))
    return {p for p in parts if p}


def _read_testers(db) -> list:
    """(chat_id, uuid, status) of the testers with a uuid, in one
    connection. Raises on any sqlite error: the tolerant ``db.get_setting``
    takes a failed read for "no testers"."""
    conn = db._connect()
    try:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?",
                           (TESTERS_KEY,)).fetchone()
        testers = parse_testers(row[0] if row else None)
        if not testers:
            return []
        rows = conn.execute(
            "SELECT chat_id, uuid, status, subscription_expiry, previous_state FROM users "
            "WHERE uuid IS NOT NULL AND uuid != ''").fetchall()
    finally:
        conn.close()
    payers = PAID_WORD in testers
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return [tuple(r[:3]) for r in rows
            if str(r[0]) in testers
            or (payers and _eligible(r[2], r[1], r[3], r[4], now))]


def users_payload(db, units) -> dict:
    """``{"units": {name: {"audience": "testers", "users": [{"uuid",
    "label"}]}}}`` for the agent, the users sorted by label; raises on a
    read error."""
    uuids = set()
    for _chat_id, uuid, status in _read_testers(db):
        uuid = str(uuid).strip().lower()
        if status in KEY_STATUSES and UUID_RE.fullmatch(uuid):
            uuids.add(uuid)
    users = sorted(({'uuid': u, 'label': username_for(u)} for u in uuids),
                   key=lambda u: u['label'])
    return {'units': {name: {'audience': AUDIENCE, 'users': [dict(u) for u in users]}
                      for name in units}}


def carries(db, user) -> bool:
    """Do the units carry this user: the very list the agent gets, so a
    profile never names a unit that would refuse its owner. Raises on a read
    error, as the list does."""
    uuid = str(getattr(user, 'uuid', None) or '').strip().lower()
    return bool(uuid) and any(u['uuid'] == uuid
                              for u in users_payload(db, ['any'])['units']['any']['users'])


# What the agent says of a unit whose container is up, as far as it knows.
# ``error``: something in this minute's round failed (one docker or xray call
# that timed out is enough). ``spec-failed``: a new spec did not come up, the
# previous config runs. A profile is fetched every six hours, so a server
# left out for one such minute is gone for six; a dead one kept costs the
# app one failed check.
RUNNING_STATES = ('running', 'error', 'spec-failed')
SILENT_S = 600                        # ten of the agent's rounds


def _rows(db, sql: str, args=()) -> list:
    """The rows, or none while no report has made the tables yet. Raises on
    any other read error."""
    conn = db._connect()
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        if 'no such table' in str(e):
            return []
        raise
    finally:
        conn.close()


def running_public(db, node: str, unit: str) -> Optional[dict]:
    """The public parameters the unit last ran with (``pbk``, ``sids``,
    ``sni``, ...); None when it does not run (``RUNNING_STATES``), never
    reported or never ran. Raises on a read error."""
    row = next(iter(_rows(db, "SELECT state, public_json FROM unit_status "
                              "WHERE node = ? AND unit = ?", (node, unit))), None)
    if not row or row[0] not in RUNNING_STATES or not row[1]:
        return None
    try:
        public = json.loads(row[1])
    except ValueError:
        return None
    return public if isinstance(public, dict) else None


def month_traffic(db, now: Optional[float] = None) -> dict:
    """{chat_id: (up, down)} in bytes through every unit since the 1st,
    00:00 UTC: the window of the panel's own counters, which the monthly
    renewal zeroes then (§74). Raises on a read error."""
    first = _day(time.time() if now is None else float(now))[:8] + '01'
    return {str(chat_id): (int(up or 0), int(down or 0)) for chat_id, up, down in _rows(
        db, "SELECT chat_id, SUM(up), SUM(down) FROM unit_traffic "
            "WHERE day >= ? AND chat_id IS NOT NULL GROUP BY chat_id", (first,))}


def counted(db, chat_id, traffic):
    """The panel's counters of one user (``upload``, ``download``,
    ``total``) with this month's traffic through the units added: what the
    app and the bot show as used. The panel's answer as it is when there is
    none, nothing to add or no way to read it: a number beside the panel's
    is not worth an error."""
    if not isinstance(traffic, dict) or not traffic:
        return traffic
    try:
        up, down = month_traffic(db).get(str(chat_id), (0, 0))
    except Exception as e:                  # noqa: BLE001
        logger.warning(f'units: month traffic not read ({type(e).__name__})')
        return traffic
    if not up and not down:
        return traffic
    return {**traffic, 'upload': int(traffic.get('upload') or 0) + up,
            'download': int(traffic.get('download') or 0) + down}


def seen_since(db, since: float) -> dict:
    """{chat_id: when a unit last saw the user online, unix seconds}, those
    seen at ``since`` or later. Raises on a read error."""
    return {str(chat_id): float(seen) for chat_id, seen in _rows(
        db, "SELECT chat_id, MAX(last_seen) FROM unit_presence "
            "WHERE chat_id IS NOT NULL AND last_seen >= ? GROUP BY chat_id",
        (float(since),))}


def health(db, node: str, unit: str, now: Optional[float] = None) -> Optional[tuple]:
    """None while the unit runs and its agent says so every minute; else
    ``('silent', seconds since the agent last named it; None: never)`` or
    ``('state', what the agent says instead of "running")``. Raises on a
    read error."""
    row = next(iter(_rows(db, "SELECT state, updated_at FROM unit_status "
                              "WHERE node = ? AND unit = ?", (node, unit))), None)
    if row is None:
        return 'silent', None
    age = (time.time() if now is None else float(now)) - float(row[1] or 0)
    if age > SILENT_S:
        return 'silent', age
    return None if row[0] == 'running' else ('state', row[0] or '?')


# ---------- the report ----------

@dataclass
class _Report:
    node: str
    statuses: list = field(default_factory=list)   # unit_status rows
    named: set = field(default_factory=set)        # units whose presence it replaces
    presence: list = field(default_factory=list)   # (unit, label, ips_json, last_seen)
    batches: list = field(default_factory=list)    # (id, day, rows or None, bad rows)
    left_out: dict = field(default_factory=dict)   # what was dropped: counts, for the log

    def drop(self, what: str, n: int = 1) -> None:
        if n:
            self.left_out[what] = self.left_out.get(what, 0) + n


def _list(payload: dict, key: str, cap: int, what: str, report: _Report) -> list:
    items = payload.get(key)
    if items is None:
        return []
    if not isinstance(items, list):
        raise BadReport(f'{key}: a list')
    report.drop(f'{what} past {cap}', max(0, len(items) - cap))
    return items[:cap]


def _text(value, limit: int) -> Optional[str]:
    return value[:limit] if isinstance(value, str) and value else None


def _int(value, low: int, high: int) -> Optional[int]:
    return value if type(value) is int and low <= value <= high else None


def _public(value) -> Optional[str]:
    """The unit's public parameters as JSON, when they are an object of at
    most MAX_PUBLIC_BYTES."""
    if not isinstance(value, dict):
        return None
    try:
        text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    except (ValueError, RecursionError):
        return None
    return text if len(text.encode('utf-8')) <= MAX_PUBLIC_BYTES else None


def _ip(entry):
    """(address, last_seen) of one ``{"ip", "last_seen"}``, None when either
    is off. An IPv4-mapped IPv6 address is the IPv4 one."""
    if not isinstance(entry, dict):
        return None
    raw, seen = entry.get('ip'), entry.get('last_seen')
    # NaN and the infinities fail the range check
    if type(seen) not in (int, float) or not 0 <= seen < TS_LIMIT:
        return None
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return None
    if addr.version == 6:
        if addr.scope_id:
            return None
        addr = addr.ipv4_mapped or addr
    return str(addr), seen


def _statuses(items: list, report: _Report, now: float) -> None:
    for item in items:
        name = item.get('name') if isinstance(item, dict) else None
        if not _is_name(name):
            report.drop('unit entries')
            continue
        text = {key: _text(item.get(key), limit) for key, limit in TEXT_FIELDS}
        report.statuses.append((
            report.node, name, text['kind'], text['state'], text['image'],
            text['started_at'], _int(item.get('port'), 1, 65535),
            _public(item.get('public')) if text['state'] == 'running' else None,
            _int(item.get('users'), 0, MAX_COUNTER),
            _int(item.get('mem_kb'), 0, MAX_COUNTER), text['config_hash'], now))
        report.named.add(name)


def _online(items: list, report: _Report) -> None:
    merged = {}                                   # (unit, label) -> {ip: last_seen}
    for item in items:
        if not isinstance(item, dict):
            report.drop('online entries')
            continue
        unit, label, ips = item.get('unit'), item.get('label'), item.get('ips')
        if not _is_name(unit) or not _is_label(label) or not isinstance(ips, list):
            report.drop('online entries')
            continue
        seen = merged.setdefault((unit, label), {})
        for entry in ips:
            got = _ip(entry)
            if got is None:
                report.drop('addresses')
            elif got[1] > seen.get(got[0], -1):
                seen[got[0]] = got[1]
    for (unit, label), seen in merged.items():
        if not seen:
            report.drop('online entries')
            continue
        latest = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
        report.drop('addresses', max(0, len(latest) - MAX_IPS))
        latest = latest[:MAX_IPS]
        ips_json = json.dumps([{'ip': ip, 'last_seen': ts} for ip, ts in latest],
                              separators=(',', ':'))
        report.presence.append((unit, label, ips_json, latest[0][1]))
        report.named.add(unit)


def _traffic_row(row):
    """(unit, label, up, down), or None when anything in it is off."""
    if not isinstance(row, dict):
        return None
    unit, label = row.get('unit'), row.get('label')
    up = _int(row.get('up'), 0, MAX_COUNTER)
    down = _int(row.get('down'), 0, MAX_COUNTER)
    if not _is_name(unit) or not _is_label(label) or up is None or down is None:
        return None
    return unit, label, up, down


def _traffic(items: list, report: _Report) -> None:
    for i, batch in enumerate(items):
        if not isinstance(batch, dict):
            raise BadReport(f'traffic[{i}]: an object')
        bid, ts, rows = batch.get('id'), batch.get('ts'), batch.get('rows')
        if not (isinstance(bid, str) and BATCH_ID_RE.fullmatch(bid)):
            raise BadReport(f'traffic[{i}].id: 16-64 lowercase hex digits')
        if type(ts) is not int or not 0 <= ts < TS_LIMIT:
            raise BadReport(f'traffic[{i}].ts: unix time in seconds')
        if not isinstance(rows, list):
            raise BadReport(f'traffic[{i}].rows: a list')
        if len(rows) > MAX_ROWS:
            report.batches.append((bid, None, None, len(rows)))
            continue
        good = [r for r in map(_traffic_row, rows) if r is not None]
        report.batches.append((bid, _day(ts), good, len(rows) - len(good)))


def parse_report(payload, now: float) -> _Report:
    """The report as rows to store; raises BadReport when it is malformed."""
    if not isinstance(payload, dict):
        raise BadReport('the body: an object')
    node = payload.get('node')
    if not _is_name(node):
        raise BadReport('node: a name, [a-z][a-z0-9-]{0,31}')
    report = _Report(node=node)
    # every list is checked before anything else is read
    statuses = _list(payload, 'units', MAX_UNITS, 'unit entries', report)
    online = _list(payload, 'online', MAX_ONLINE, 'online entries', report)
    batches = _list(payload, 'traffic', MAX_BATCHES, 'batches (not acked)', report)
    _traffic(batches, report)
    _statuses(statuses, report, now)
    _online(online, report)
    return report


def _labels(conn) -> dict:
    """{label: chat_id} over every keyed user. Where two rows share a uuid,
    the one whose status holds a key, then the lower chat_id."""
    marks = ', '.join('?' * len(KEY_STATUSES))
    rows = conn.execute(
        "SELECT chat_id, uuid FROM users WHERE uuid IS NOT NULL AND uuid != '' "
        f"ORDER BY status IN ({marks}) DESC, chat_id", KEY_STATUSES).fetchall()
    out = {}
    for chat_id, uuid in rows:
        out.setdefault(username_for(str(uuid).strip().lower()), str(chat_id))
    return out


def store_report(db, payload, now: Optional[float] = None) -> dict:
    """Store one report in one transaction: ``{"acked": [batch ids],
    "skipped": traffic rows not stored}``. Raises BadReport (nothing
    stored) when it is malformed, and on any sqlite error."""
    now = time.time() if now is None else float(now)
    report = parse_report(payload, now)
    acked, seen, skipped = [], set(), 0
    conn = db._connect()
    try:
        _create(conn)
        conn.commit()
        # The write lock first: a report sent twice at once must not find
        # the same batch new in both. Closing without the commit below rolls
        # the whole report back.
        conn.execute('BEGIN IMMEDIATE')
        conn.execute('DELETE FROM unit_report_batches WHERE received_at < ?',
                     (now - BATCH_RETENTION_S,))
        conn.executemany(
            "INSERT INTO unit_status (node, unit, kind, state, image, started_at, port, "
            "public_json, users, mem_kb, config_hash, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(node, unit) DO UPDATE SET kind = excluded.kind, "
            "state = excluded.state, image = excluded.image, "
            "started_at = excluded.started_at, port = excluded.port, "
            "public_json = CASE WHEN excluded.state = 'running' "
            "THEN excluded.public_json ELSE unit_status.public_json END, "
            "users = excluded.users, "
            "mem_kb = excluded.mem_kb, config_hash = excluded.config_hash, "
            "updated_at = excluded.updated_at",
            report.statuses)
        labels = _labels(conn) if report.presence or report.batches else {}
        conn.executemany(
            "UPDATE unit_presence SET ips_json = '[]', updated_at = ? "
            "WHERE node = ? AND unit = ?",
            [(now, report.node, unit) for unit in sorted(report.named)])
        conn.executemany(
            "INSERT INTO unit_presence (node, unit, label, chat_id, ips_json, last_seen, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(node, unit, label) DO UPDATE SET "
            "chat_id = COALESCE(excluded.chat_id, unit_presence.chat_id), "
            "ips_json = excluded.ips_json, last_seen = excluded.last_seen, "
            "updated_at = excluded.updated_at",
            [(report.node, unit, label, labels.get(label), ips_json, last_seen, now)
             for unit, label, ips_json, last_seen in report.presence])
        for bid, day, rows, bad in report.batches:
            if conn.execute('SELECT 1 FROM unit_report_batches WHERE id = ?',
                            (bid,)).fetchone():
                if bid not in seen:            # counted before: acked, not added
                    seen.add(bid)
                    acked.append(bid)
                continue
            skipped += bad
            if rows is None:
                continue                       # over MAX_ROWS: not stored, not acked
            conn.execute('INSERT INTO unit_report_batches (id, received_at) VALUES (?, ?)',
                         (bid, now))
            conn.executemany(
                "INSERT INTO unit_traffic (day, node, unit, label, chat_id, up, down) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(day, node, unit, label) DO UPDATE SET "
                "up = unit_traffic.up + excluded.up, "
                "down = unit_traffic.down + excluded.down, "
                "chat_id = COALESCE(excluded.chat_id, unit_traffic.chat_id)",
                [(day, report.node, unit, label, labels.get(label), up, down)
                 for unit, label, up, down in rows])
            seen.add(bid)
            acked.append(bid)
        conn.commit()
    finally:
        conn.close()
    # counts only: never a label, uuid or address
    parts = [f'{skipped} traffic rows skipped'] if skipped else []
    parts += [f'{n} {what} left out' for what, n in sorted(report.left_out.items())]
    if parts:
        logger.warning(f"units report from {report.node}: {'; '.join(parts)}")
    return {'acked': acked, 'skipped': skipped}


# ---------- the dashboard ----------

def admin_summary(db, now: Optional[float] = None) -> dict:
    """``{"day", "units": [{node, unit, kind, state, users, mem_kb,
    updated_at, public, online_now, today: {up, down}}]}``: online_now is
    the labels with addresses seen in the last ONLINE_WINDOW_S, today the
    UTC day's traffic. No uuid, label or address."""
    now = time.time() if now is None else float(now)
    day = _day(int(now))
    conn = db._connect()
    try:
        _create(conn)
        conn.commit()
        status = conn.execute(
            "SELECT node, unit, kind, state, users, mem_kb, updated_at, public_json "
            "FROM unit_status").fetchall()
        online = conn.execute(
            "SELECT node, unit, COUNT(*) FROM unit_presence "
            "WHERE ips_json != '[]' AND last_seen >= ? GROUP BY node, unit",
            (now - ONLINE_WINDOW_S,)).fetchall()
        today = conn.execute(
            "SELECT node, unit, SUM(up), SUM(down) FROM unit_traffic "
            "WHERE day = ? GROUP BY node, unit", (day,)).fetchall()
    finally:
        conn.close()
    by_unit = {(r[0], r[1]): r for r in status}
    online_by = {(r[0], r[1]): r[2] for r in online}
    today_by = {(r[0], r[1]): (r[2], r[3]) for r in today}
    units = []
    for key in sorted(set(by_unit) | set(online_by) | set(today_by)):
        row = by_unit.get(key)
        public = None
        if row is not None and row[7]:
            try:
                public = json.loads(row[7])
            except ValueError:
                public = None
        up, down = today_by.get(key, (0, 0))
        units.append({
            'node': key[0], 'unit': key[1],
            'kind': row[2] if row else None, 'state': row[3] if row else None,
            'users': row[4] if row else None, 'mem_kb': row[5] if row else None,
            'updated_at': row[6] if row else None, 'public': public,
            'online_now': online_by.get(key, 0),
            'today': {'up': int(up or 0), 'down': int(down or 0)},
        })
    return {'day': day, 'units': units}
