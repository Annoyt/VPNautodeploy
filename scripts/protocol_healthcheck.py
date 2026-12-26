#!/usr/bin/env python3
"""Deterministic protocol health check — run FIRST when anyone suspects an outage.

WHY THIS EXISTS
---------------
2026-09-01 00:01 UTC: the monthly quota job blanked ``flow`` on the
VLESS-Reality clients. Reality served ZERO connections for FOUR DAYS.
The probe suite saw it immediately (reality went from ~7/10 to 0/10
every 15 minutes), the panel audit would have named the exact field —
and when an operator asked the Hermes agent "какой протокол не
работает?" it spent 105 s poking ports, iptables and container states,
found all of them "alive" and answered that everything was fine. Ports
were open; nobody could complete a handshake. None of the things the
agent improvised can see that class of failure.

This script is the fixed, boring first step that replaces the
improvisation. It reads the THREE signals that actually distinguish
"the tunnel works" from "the port answers":

  A) the bot's own probe rows (``outbound_health``), recent alerts,
     bot /health, and the panel audit (``verify_panel_client_fields.py``);
  B) the entry host: shadow-tls / haproxy / the probe sidecars up
     (probe-proxy, probe-proxy-mihomo), the UDP rules that carry Hysteria
     to exit (a DNAT straight to exit, or since 2026-11-19 a REDIRECT to the
     wstunnel relay that carries it through the tunnel: ``entry_udp_gaps()``),
     and the reverse SSH tunnels from exit that end here:
     each session's open files against its limit, each forwarded port's
     accept queue (``entry_tunnels()``);
  C) the exit host (ONE ssh round-trip): hysteria daemons, xray RUNTIME
     users per inbound (``xray api inbounduser``) vs the panel's database
     (``exit_users_verdict()``, AGENTS.md §87) and config.json, recent
     accepted connections per inbound, hop REDIRECT rules, hysteria
     connections in the last hour, the Reality dest certificate size
     (the 2026-07-20 outage: cert > 8192 bytes kills Reality for all),
     free RAM, and what a tunnel user can reach on exit itself: the
     hysteria ACLs, a listener on :2019 (Caddy's admin), the panel xray's
     routing towards its own API (AGENTS.md §52; ``exit_guard()``).

Each layer is collected in isolation with its own timeout, so a dead
exit link never hides a flow wipe and vice versa. A layer that could
not be collected is reported as FAILED — never as "OK".

The verdict logic lives in ``assess()`` — a pure function over the three
layer dicts — so the rules are unit-tested without any host
(tests/unit/test_protocol_healthcheck.py).

LIVENESS RULE (same as bot/services/alert_manager.py)
-----------------------------------------------------
A probe row proves the tunnel works if ``latency_ms IS NOT NULL`` OR
``status = 'ok'``. An HTTP 418 that came back THROUGH the tunnel has a
latency. The 2026-09-01 rows had latency NULL: nothing ever connected.
Normal is 10/10 ok per protocol per run since 2026-11 (the two targets that
never passed through the exit, vk.com and sberbank.ru, were replaced); the
thresholds are bot/services/probe_rules.py, shared with the pager.

HY2T (Hysteria Turbo) COVERAGE IS DYNAMIC
-----------------------------------------
The sidecar gets a hy2t inbound (:18085) only on deployments with
HY2T_PORT set (HealthChecker.probe_tags_for / gen_probe_config.py). This
script runs on the host without the bot's config, so "is hy2t probed
here?" is read off the rows: layer A lists a tag only when outbound_health
has rows for it in the window. Rows present → hy2t is judged like hy2
(probe verdict first, layer C evidence second, hysteria suspects). No
rows → the pre-2026-09-05 path: layer C (+ entry NAT) is the only
source and the evidence says "no probe coverage". Either way a definite
layer-C failure (daemon not active, entry NAT :8402 gone) is DOWN —
probe coverage adds a signal, it never removes one.

THE DE RESERVE AND THE SSH EMERGENCY PATH
-----------------------------------------
Probed where the deployment has them (rows decide, as for hy2t): the DE
reserve (``de``) and the SSH path to the ssh-exit container on exit
(``ssh``, through the mihomo sidecar since 2026-11-15), and the same SSH
server through the relay on entry (``ssh-entry``, since 2026-11-16). Each is
judged from its own rows and counts in the exit code and the ИТОГ line, but
none is a cascade protocol (``probe_rules.NON_CASCADE_TAGS``): none takes
part in "every protocol dark", and none proves the channel up — the reserve
is meant to outlive exit, the SSH path reaches exit without entry. The pager
agrees. Where the bot's .env sets SSH_ENTRY_PORT, layer B also checks the
relay's container (``ssh-relay``, scripts/setup_ssh_entry_relay.sh).

PROTOCOLS SWITCHED OFF IN THE CASCADE ARE "OFF"
-----------------------------------------------
``probe_rules.operator_disabled`` — the pager's, the monitor's and
/protocols' rule, i.e. the cascade editor's own answer: hy2t since
2026-09-21, and an opt-in protocol (xhr) until the operator switches it
on (its server lists nobody until then, so its probe is dark by
construction). Such a protocol keeps its facts as evidence, but its state
is OFF: outside the exit code, the ИТОГ line and "every protocol dark".
Answers through it still prove the channel up, as for the pager. Without
layer A the cascade is unknown and nothing is OFF.

CERTIFICATES AND A FRESH hy2 SESSION (AGENTS.md §78)
----------------------------------------------------
2026-12-04 10:47-14:01 UTC acme.sh on exit renewed an old domain into the
files hysteria reads and exit pushes to entry's :8443: every NEW hy2
handshake failed and /sub went dark, while this script said "[hy2] OK". The
probe's QUIC session had been up since the day before, and nothing compared
a certificate with the name clients send. Now:

  * the certificate entry serves for the users' address (SUB_PUBLIC_URL, read
    on loopback) and the file each hysteria serves (layer C) must cover the
    name clients send (the address's host; HY2_SNI, else HY2_HOST) and stay
    valid: ``entry_tls:sub``, ``exit_tls:<unit>``, and since 2026-12-24
    ``exit_tls:sub``, the users' address exit's Caddy serves to Cloudflare. A
    wrong name or an expired certificate is critical, fewer than
    CERT_WARN_DAYS left warn, fewer than CERT_CRIT_DAYS critical;
  * acme.sh on exit installs no two domains into one file, and what it
    installs into hysteria's certificate covers the hy2 name: ``acme_paths``;
  * every run a throwaway sing-box in the probe sidecar, with a copy of the
    probe's hy2 outbound, makes a NEW session (``collect_hy2_fresh``). Two
    attempts failed: hy2 is DOWN whatever the probe rows say, and
    ``entry_fresh:hy2`` pages.

HOW TO RUN (as root on the ENTRY host; plain python3, no bot imports)
---------------------------------------------------------------------
    python3 /opt/vpn-bot/scripts/protocol_healthcheck.py          # human report (RU)
    python3 /opt/vpn-bot/scripts/protocol_healthcheck.py --json   # machine-readable

From the dev box:  ssh entry 'python3 /opt/vpn-bot/scripts/protocol_healthcheck.py'

EXIT CODES
----------
    0  every protocol OK (protocols switched off in the cascade — OFF — do
       not count, here or below)
    1  at least one protocol DEGRADED or DOWN (see ПОДОЗРЕВАЕМЫЕ for the
       ranked suspects, each with the concrete next command). DEGRADED
       also covers: the newest probe run fully dark while older runs were
       fine (an outage that started < 45 min ago), and a BROKEN panel
       audit on that protocol's inbound while the probes are green (the
       probe's own client may be the one survivor — 2026-09-01 was 1/81).
    2  could not assess — no probe verdict (layer A failed / probe
       pipeline stale / that tag's rows stale), or a layer whose facts
       are needed for a verdict is missing (exit ssh or entry iptables
       for hy2t) and no other layer found a definite failure.
       A 2 must not be read as a pass.

Total runtime target < 60 s: the three layers run concurrently and every
subprocess has a timeout.
"""

import argparse
import ipaddress
import json
import os
import random
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Constants (mirror bot/services/alert_manager.py + health_checker.py)
# ---------------------------------------------------------------------------

def _load_probe_rules():
    """bot/services/probe_rules.py, loaded by its path: this script runs on
    the entry HOST, outside the container and without the bot's packages,
    and that module is stdlib-only for exactly this reader. The timer runs
    a root-owned copy with the module next to it
    (scripts/install_protocol_healthcheck.sh); a run from the repo (the
    agent's STEP 0) finds it in bot/services, rsynced with the rest of bot/."""
    import importlib.util
    from pathlib import Path
    here = Path(__file__).resolve().parent
    path = here / 'probe_rules.py'
    if not path.exists():
        path = here.parent / 'bot' / 'services' / 'probe_rules.py'
    spec = importlib.util.spec_from_file_location('nekovpn_probe_rules', str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe_rules = _load_probe_rules()

PROBED = ['reality', 'hy2', 'ws', 'stls']      # what the probe sidecar ALWAYS speaks
# Probed only where the deployment has them — decided per run by
# probed_tags(): hy2t with HY2T_PORT, the DE reserve with FALLBACK_NODE_*,
# xhr with XHR_SNI, the SSH emergency path with SSH_EXIT_HOST & co., the
# same path through entry's relay with SSH_ENTRY_PORT.
PROBED_OPTIONAL = ['hy2t', probe_rules.RESERVE_TAG, 'xhr', probe_rules.SSH_TAG,
                   probe_rules.SSH_ENTRY_TAG]
PROTOCOLS = ['reality', 'hy2', 'hy2t', 'ws', 'stls']   # what we always report on
# ...plus the DE reserve (B6), xhr and the SSH path (E4) where they are
# probed: each joins the report only with probe rows of its own, judged from
# them (the DE reserve and the SSH path are no cascade protocols:
# probe_rules.NON_CASCADE_TAGS, outside "every protocol dark").
REPORT_ORDER = PROTOCOLS + [probe_rules.RESERVE_TAG, 'xhr', probe_rules.SSH_TAG,
                            probe_rules.SSH_ENTRY_TAG]
# The sidecar each probe goes through (layer B inspects both): xhr and the
# SSH paths ride the mihomo one (scripts/gen_probe_config_mihomo.py).
MIHOMO_SIDECAR = 'probe-proxy-mihomo'
SIDECAR_FOR = {'xhr': MIHOMO_SIDECAR, probe_rules.SSH_TAG: MIHOMO_SIDECAR,
               probe_rules.SSH_ENTRY_TAG: MIHOMO_SIDECAR}
# The relay on entry in front of ssh-exit (scripts/setup_ssh_entry_relay.sh):
# expected where the bot's .env sets SSH_ENTRY_PORT.
SSH_RELAY = 'ssh-relay'
# The reverse SSH tunnels that end on entry: exit dials in and forwards its
# ports with -R since 2026-11-19, when entry lost every way abroad
# (docs/insights/64-the-exit-entry-tunnel-users-and-control-apart.md). Every
# forwarded connection is an open file of entry's sshd session; at the
# session's limit it accepts nothing on any of its ports.
TUNNEL_PROCS = ('sshd', 'sshd-session')
TUNNEL_FD_SHARE = 0.5          # a session past half its open-files limit: page
TUNNEL_QUEUE_GAP_S = 2.0       # the accept queues are read twice, this far apart
TUNNEL_KEYS = ('entry_tunnel:fd', 'entry_tunnel:queue')
# Users' first bytes that never reach entry (IMPROVEMENT_PLAN G6; AGENTS.md
# §80). The filter lets the TCP handshake through and drops the client's first
# payload, so haproxy gets no ClientHello, learns no SNI and hands the
# connection to its decoy, which sends nothing back. From 11:00 UTC on
# 2026-12-15 every connection from outside on :8443 ended so (about 2,800 a
# day) and none carried data; until 09:00 UTC 100–190 an hour carried data and
# one or two a day were empty. The probes run on entry and stayed green.
FRONT_LOGS = ('/var/log/haproxy.log.1', '/var/log/haproxy.log')   # older first
# haproxy's frontends on :8443: the main one, and the waiting front before it
# (§86), which logs only the clients that sent nothing
FRONT_NAMES = ('xray_in', 'wait_https')
FRONT_WINDOW_MIN = 120        # night hours on 15.12 had 6–29 empty an hour
FRONT_SILENT_MIN = 15           # empty connections from outside in the window
FRONT_DATA_SHARE = 0.05         # ... and fewer than this share carried data
FRONT_TAIL_BYTES = 4 * 1024 * 1024
FRONT_KEY = 'entry_front:silent'
FRONT_NEXT = ("docs/runbooks/entry_new_address.md (§80): проверить из РФ (Globalping, HTTPS на "
              "radar:8443); если TLS висит у всех — адрес entry режут, нужен новый (AdminVPS)")
# The waiting front (scripts/install_wait_front.sh; AGENTS.md §86): on 443 and
# 8443 the server speaks first, or ordinary clients in Russia (Clash Mi on an
# iPhone, FlClash, Karing) do not pass the filter in front of entry. Users'
# whole way in on these ports goes through it. Looked at only where the
# installer has enabled its unit.
WAIT_FRONT_UNIT = 'nekovpn-wait-front'
WAIT_FRONT_TABLE = 'nekovpn_wait_front'
WAIT_FRONT_PORTS = ((443, 2453), (8443, 2454))     # the public port, the front's own
WAIT_FRONT_HELLO = bytes.fromhex('15030100020170')  # scripts/wait_front/speak_first.lua
WAIT_FRONT_SNI = 'ya.ru'            # shadow-tls serves it; haproxy gives any name its decoy
WAIT_FRONT_RETRY_S = 3              # a service behind it may be restarting
WAIT_FRONT_KEY = 'entry_front:wait'
WAIT_FRONT_NEXT = ('/opt/vpn-bot/scripts/install_wait_front.sh --check; systemctl status '
                   'nekovpn-wait-front --no-pager; journalctl -u nekovpn-wait-front -n 30 '
                   '--no-pager  # docs/insights/86')
# A look from Russia (IMPROVEMENT_PLAN G6, the check point outside our
# servers; §80): Globalping's probes in Russia make an HTTPS HEAD to each
# target, as a user's phone would. The probes on entry cannot see a filter in
# front of it, and haproxy's log (entry_front:silent) sees only what comes.
# Users' networks only (the tag): on 2026-12-23 DE's new address opened from 5
# of 12 datacentre probes and from 1 of 12 home ones. The plain RU list is
# mostly datacentres; on 2026-12-19 it had called DE fine, 12 of 12.
# Off unless the bot's .env sets RU_REACH_TARGETS (comma-separated
# host:port[/path], at most RU_REACH_MAX): every run sends those names to
# Globalping, a third party.
RU_REACH_API = 'https://api.globalping.io/v1/measurements'
RU_REACH_MAX = 3
RU_REACH_PROBES = 6
RU_REACH_TAGS = ['eyeball-network']
RU_REACH_MIN_RESULTS = 4        # fewer finished probes: not looked
RU_REACH_BLOCKED_SHARE = 2 / 3  # this share or more timed out: page
RU_REACH_WAIT_S = 60
RU_REACH_POLL_S = 3
# Entry's own connections out are filtered too: on 2026-12-19 about one in
# three to Globalping's API hung in the TLS handshake. A request that fails is
# tried again until the wait runs out; the measurement goes on meanwhile.
RU_REACH_REQUEST_S = 8
# Six probes ask in the same second. One look that meets the bot while it
# restarts reads as six 5xx, so such an answer is measured once more.
RU_REACH_AGAIN_S = 25
RU_REACH_PREFIX = 'entry_ru:'
RU_REACH_NEXT = ("docs/runbooks/entry_new_address.md (§80): адрес режут в РФ — нужен новый "
                 "(entry: AdminVPS); другие точки — то же по их хостеру")
RU_BROKEN_NEXT = ("docker ps --filter name=vpn-bot; curl -sk https://127.0.0.1:8448/health; "
                  "ssh exit-node 'journalctl -u caddy -n 20 --no-pager'  # §81: зеркало — это "
                  "Cloudflare → Caddy на exit → бот")

# One definition with the pager, the monitor and /protocols (probe_rules,
# IMPROVEMENT_PLAN F, B5). Until 2026-11 this script called a window
# DEGRADED below 35 % (half of a 7/10 norm) while the pager said 25 %.
PROBE_DOMAINS = probe_rules.PROBE_DOMAINS
PROBE_RUNS = probe_rules.PROBE_RUNS
PROBE_LIMIT = PROBE_RUNS * PROBE_DOMAINS
PROBE_WINDOW_H = probe_rules.PROBE_WINDOW_H
PROBE_STALE_MIN = probe_rules.PROBE_STALE_MIN
RUN_SPAN_MIN = 5             # rows within 5 min of the newest row = one run (a run writes 10 rows in ms)
DEGRADED_BELOW = probe_rules.PROBE_DEGRADED_OK_RATIO
DEGRADED_MIN_SAMPLES = probe_rules.PROBE_DEGRADED_MIN_SAMPLES
ALERT_WINDOW_H = 6
AUDIT_LINES_MAX = 45         # BROKEN summary + up to 40 problem lines + "… and N more"

# The Reality dest TLS Certificate record must fit xtls/reality's
# hardcoded 8192-byte buffer; microsoft's grew to 8273 on 2026-07-20 and
# killed Reality for everyone. Flag well before the edge.
CERT_LIMIT_BYTES = 8000

# The certificates clients check (§78): the users' address on entry and the
# file hysteria serves on exit. Let's Encrypt renews 30 days before the end,
# so fewer than CERT_WARN_DAYS left means the renewal has failed for days.
CERT_WARN_DAYS = 20
CERT_CRIT_DAYS = 7
# The bot's .env keys that name what clients send: hy2's SNI is HY2_SNI, else
# HY2_HOST (bot/config/settings.py); the users' address is SUB_PUBLIC_URL (§60).
ENV_NAMES = ('HY2_SNI', 'HY2_HOST', 'SUB_PUBLIC_URL', 'SUB_MIRROR_URLS', 'ENTRY_PUBLIC_HOST',
             'RU_REACH_TARGETS', 'SF_EXIT_HOST', 'SF_EXIT_PORT', 'SF_EXIT_UNIT')

# A fresh hy2 session every run (§78): a throwaway sing-box in the probe
# sidecar with a copy of the outbound the probe's hy2 inbound routes to. The
# probe's own sing-box keeps one QUIC session for days, so its rows never see
# a handshake fail. Two attempts, each a new process, each its own target.
PROBE_SIDECAR = 'probe-proxy'
PROBE_SIDECAR_CONFIG = '/etc/sing-box/config.json'
FRESH_INBOUND = 'probe-in-hy2'
FRESH_TARGETS = ('http://www.gstatic.com/generate_204', 'http://cp.cloudflare.com/generate_204')
FRESH_PORTS = (18900, 18999)     # the sidecar's loopback; the probe's own are 18081..18089
FRESH_RUN_S = 20                 # the throwaway sing-box lives at most this long
FRESH_WGET_S = 12
FRESH_GAP_S = 5                  # between the two attempts
# Keys whose values are secrets in a sing-box outbound: scrubbed from what the
# throwaway sing-box prints before a line of it reaches the report.
SECRET_KEYS = ('password', 'uuid', 'private_key', 'pre_shared_key', 'psk', 'auth_str', 'token')

# Which exit inbound serves which probed protocol (xhttp inbound-2054
# is not probed — sing-box has no XHTTP transport).
INBOUND_FOR = {'reality': 'inbound-443', 'ws': 'inbound-2053', 'stls': 'inbound-8444'}
PROTOCOL_OF_INBOUND = {v: k for k, v in INBOUND_FOR.items()}

# Entry-side UDP expectations: (dport, exit port). All must exist. Two forms
# carry a port (``entry_udp_gaps``): a DNAT straight to that exit port, or a
# REDIRECT to a local port where a relay listens and forwards to it.
ENTRY_DNAT_FOR = {
    'hy2':  [('443', '8400'), ('8400', '8400'), ('20000:40000', '8400')],
    'hy2t': [('8402', '8402'), ('40001:50000', '8402')],
}
# Exit-side hop REDIRECT expectations: (dport range, local port).
EXIT_HOP_FOR = {
    'hy2':  [('20000:40000', '8400')],
    'hy2t': [('40001:50000', '8402')],
}
HYSTERIA_UNIT = {'hy2': 'hysteria', 'hy2t': 'hysteria-turbo'}
# The relay that entry's REDIRECT hands hy2 to since 2026-11-19: wstunnel's
# client (container nekovpn-hy2wst) carries the datagrams through the reverse
# tunnel to hysteria on exit (docs/insights/64). Its ``-L udp://`` forwards
# say which exit port each local port goes to.
UDP_RELAY_PROCS = ('wstunnel',)

BOT_CONTAINER = 'vpn-bot'
BOT_DB = '/var/lib/vpn-bot/bot.db'
BOT_ENV = '/opt/vpn-bot/.env'
HEALTH_URL = 'http://127.0.0.1:8080/health'
EXIT_SSH_HOST = 'exit-node'
DEFAULT_SNI = 'www.bing.com'

# Per-layer wall-clock budgets (seconds). Layers run concurrently, so the
# total is ~max(), not the sum.
TIMEOUT_A = 50
TIMEOUT_B = 20
TIMEOUT_C = 45

# OFF = switched off in the cascade: outside every verdict (see the docstring).
STATE_ORDER = {'DOWN': 3, 'DEGRADED': 2, 'UNKNOWN': 1, 'OK': 0, 'OFF': -1}


# ---------------------------------------------------------------------------
# Layer A — runs INSIDE the bot container (python3 -c). Stdlib only; it must
# work on the prod image's python 3.11. Prints one JSON blob.
# ---------------------------------------------------------------------------

INLINE_A = r'''
import json, sqlite3, subprocess, sys
from datetime import datetime, timedelta
DB = %(db)r
out = {"probes": {}, "newest_ts": None, "alerts": [], "audit": {}, "cascade_order": None}
now = datetime.utcnow()
cutoff = (now - timedelta(hours=%(window_h)d)).isoformat()
try:
    conn = sqlite3.connect(DB, timeout=5)
    out["newest_ts"] = conn.execute(
        "SELECT MAX(ts) FROM outbound_health").fetchone()[0]
    tags = [r[0] for r in conn.execute(
        "SELECT DISTINCT outbound_tag FROM outbound_health WHERE ts >= ?",
        (cutoff,))]
    for tag in tags:
        rows = conn.execute(
            "SELECT ts, status, latency_ms FROM outbound_health "
            "WHERE outbound_tag = ? AND ts >= ? ORDER BY ts DESC LIMIT %(limit)d",
            (tag, cutoff)).fetchall()
        last_alive = conn.execute(
            "SELECT MAX(ts) FROM outbound_health WHERE outbound_tag = ? "
            "AND (latency_ms IS NOT NULL OR status = 'ok')", (tag,)).fetchone()[0]
        out["probes"][tag] = {"rows": [list(r) for r in rows],
                              "last_alive": last_alive}
    # fired_at is CURRENT_TIMESTAMP ("YYYY-MM-DD HH:MM:SS"); normalise a
    # possible ISO 'T' so the string comparison cannot silently drop rows.
    acut = (now - timedelta(hours=%(alert_h)d)).strftime("%%Y-%%m-%%d %%H:%%M:%%S")
    out["alerts"] = [list(r) for r in conn.execute(
        "SELECT key, severity, title, fired_at, acked_at FROM alert_history "
        "WHERE replace(fired_at, 'T', ' ') >= ? "
        "AND (key LIKE 'protocol_down:%%' OR key LIKE 'dpi_%%') "
        "ORDER BY fired_at DESC LIMIT 20", (acut,))]
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'cascade_protocol_order'").fetchone()
    out["cascade_order"] = row[0] if row else None
except Exception as e:
    out["db_error"] = str(e)[:300]
try:
    p = subprocess.run([sys.executable, "/app/scripts/verify_panel_client_fields.py"],
                       capture_output=True, text=True, timeout=35)
    out["audit"] = {"rc": p.returncode,
                    "lines": (p.stdout + p.stderr).splitlines()[:%(audit_lines)d]}
except Exception as e:
    out["audit"] = {"rc": None, "error": str(e)[:300]}
print(json.dumps(out))
''' % {'db': BOT_DB, 'window_h': PROBE_WINDOW_H, 'limit': PROBE_LIMIT,
       'alert_h': ALERT_WINDOW_H, 'audit_lines': AUDIT_LINES_MAX}


# ---------------------------------------------------------------------------
# Layer C — runs on the EXIT host via `ssh exit-node python3 -` (script on
# stdin, ONE round-trip). Stdlib only. Prints one JSON blob. %(sni)s is
# substituted before sending.
# ---------------------------------------------------------------------------

REMOTE_C = r'''
import json, re, subprocess, threading
def sh(cmd, timeout=15):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:
        return -1, "", str(e)
out = {"errors": {}}
# The front and the unit behind it, looked at while the rest is read (it may
# wait for seconds). FRONT_LOOK comes from layer_c_script().
look = {}
def look_at_front(front):
    try:
        look.update(front_look(front["port"], front["unit"]))
    except Exception as ex:
        look.update(state="error", error=str(ex)[:160])
looker = None
if globals().get("FRONT_LOOK"):
    looker = threading.Thread(target=look_at_front, args=(FRONT_LOOK,), daemon=True)
    looker.start()
svc = {}
for u in ("hysteria", "hysteria-turbo", "hy2-traffic-collector", "hy2-traffic-collector-turbo",
          "hy2-auth-relay", "server-first-front", "caddy"):
    rc, o, e = sh("systemctl is-active " + u, 10)
    svc[u] = (o.strip().splitlines() or [e.strip() or "unknown"])[0]
out["services"] = svc
# RUNTIME users = what xray actually authenticates right now. The panel
# hot-applies client edits as RemoveUser+AddUser and the AddUser can fail
# silently: whoever its database has on and xray does not let in is lost
# (AGENTS.md 87).
def running(tag):
    rc, o, e = sh("docker exec 3x-ui sh -c '/app/bin/xray-linux-amd64 api inbounduser "
                  "-s 127.0.0.1:62789 -tag %%s'" %% tag, 15)
    try:
        return json.loads(o).get("users") or []
    except Exception as ex:
        raise RuntimeError((e.strip() or str(ex))[:200])
rt, asked = {}, {}
for tag in ("inbound-443", "inbound-2053", "inbound-8444", "inbound-2054"):
    try:
        users = asked[tag] = running(tag)
        rt[tag] = {"count": len(users),
                   "with_flow": sum(1 for u in users if (u.get("account") or {}).get("flow"))}
    except Exception as ex:
        asked[tag] = ex
        rt[tag] = {"error": str(ex)}
out["runtime"] = rt
def let_in(tag):
    # The first look takes what was just answered, a failure too (xray that
    # hangs costs 3 s a question, and this script has 45 s); the second asks.
    users = asked.pop(tag) if tag in asked else running(tag)
    if isinstance(users, Exception):
        raise users
    return {u.get("email") for u in users}
out["users"] = {}
try:
    db = panel_db()
    out["users"]["inbounds"] = users_lost(db, let_in)
    out["users"]["unfit_keys"] = unfit_keys(db)
except Exception as ex:
    out["users"]["error"] = str(ex)[:200]
try:
    out["users"]["sync"] = user_sync_facts(USER_SYNC_STATE)
except Exception as ex:
    out["users"]["sync"] = {"looked_s": None, "error": "state file: " + str(ex)[:160], "lost_s": None}
cfg = {}
xcfg = None
rc, o, e = sh("docker exec 3x-ui cat /app/bin/config.json", 15)
try:
    xcfg = json.loads(o)
    for ib in xcfg.get("inbounds") or []:
        clients = (ib.get("settings") or {}).get("clients") or []
        cfg[ib.get("tag")] = {"count": len(clients), "protocol": ib.get("protocol"),
                              "with_flow": sum(1 for c in clients if c.get("flow"))}
except Exception as ex:
    out["errors"]["config"] = (e.strip() or str(ex))[:200]
out["config"] = cfg
acc, last = {}, {}
rc, o, e = sh("docker exec 3x-ui sh -c 'grep -h accepted /etc/x-ui/access.log | tail -5000'", 25)
for line in o.splitlines():
    m = re.search(r"\[(inbound-\d+)", line)
    if not m:
        continue
    acc[m.group(1)] = acc.get(m.group(1), 0) + 1
    last[m.group(1)] = line[:19]
out["accepted"] = acc
out["last_accepted"] = last
rc, o, e = sh("iptables -t nat -S PREROUTING", 10)
out["nat_prerouting"] = o.splitlines()
if rc != 0 or not o.strip():
    # An empty list must read as "iptables did not answer", never as "no rules".
    out["errors"]["nat"] = (e.strip() or "rc=%%s" %% rc)[:200]
conns = {}
for u in ("hysteria", "hysteria-turbo"):
    rc, o, e = sh("journalctl -u %%s --since -1h --no-pager | grep -c 'client connected'" %% u, 15)
    try:
        conns[u] = int(o.strip() or 0)
    except ValueError:
        conns[u] = None
out["hy2_connections_1h"] = conns
rc, o, e = sh("timeout 20 openssl s_client -connect %(sni)s:443 -servername %(sni)s "
              "-tls1_3 -msg </dev/null 2>/dev/null | grep -A1 'Certificate$'", 25)
out["cert_sni"] = %(sni)r
out["cert_lines"] = o.splitlines()[:4]
rc, o, e = sh("free -m | awk '/Mem:/{print $7}'", 5)
try:
    out["free_ram_mb"] = int(o.strip())
except ValueError:
    out["free_ram_mb"] = None
# What a tunnel user can reach on exit itself (AGENTS.md 52). Only the facts
# the verdict needs leave the host: the hysteria configs also hold the auth
# URL, the obfs password and the stats secret; config.json holds every key.
guard = {"hysteria": {}}
try:
    for u in ("hysteria", "hysteria-turbo"):
        rc, o, e = sh("systemctl cat " + u, 10)
        if rc != 0:
            guard["hysteria"][u] = {"missing": (e.strip() or "rc=" + str(rc))[:160]}
            continue
        guard["hysteria"][u] = guard_hysteria(o, guard_read)
    rc, o, e = sh("ss -ltnH", 10)
    guard["listen_2019"] = guard_listen(o, 2019) if rc == 0 else None
    rc, o, e = sh("docker exec 3x-ui /app/bin/xray-linux-amd64 version", 15)
    guard["xray_version"] = (o.strip().splitlines() or [""])[0][:160]
    guard["xray"] = guard_xray_view(xcfg) if isinstance(xcfg, dict) else None
except Exception as ex:
    guard["error"] = str(ex)[:200]
out["guard"] = guard
# The certificate each hysteria serves, and where acme.sh installs every
# domain it renews (AGENTS.md 78). Only paths, names and dates leave the
# host: the configs also hold the auth URL and the obfs password, acme.sh's
# confs the reload commands.
tls = {}
for u in ("hysteria", "hysteria-turbo"):
    try:
        rc, o, e = sh("systemctl cat " + u, 10)
        tls[u] = hy_tls_facts(o, guard_read) if rc == 0 else {
            "missing": (e.strip() or "rc=" + str(rc))[:160]}
    except Exception as ex:
        tls[u] = {"error": str(ex)[:200]}
out["tls"] = tls
try:
    out["acme"] = acme_installs(ACME_HOME)
except Exception as ex:
    out["acme"] = {"error": str(ex)[:200]}
# The servers setup_ssh_exit.sh / setup_xhr_exit.sh run (AGENTS.md 51): raw
# answers only, judged on entry (exit_servers()).
srv = {}
rc, o, e = sh("cat /proc/uptime", 5)
srv["uptime"] = o.strip()[:60] if rc == 0 else None
for name in ("ssh-exit", "xhr-exit"):
    rc, o, e = sh("docker inspect -f '{{.State.Status}} {{.State.Restarting}}' " + name, 10)
    ins = {"rc": rc, "out": o.strip()[:120], "err": e.strip()[:160]}
    rc, o, e = sh("systemctl show " + name + "-sync.service " + name + "-sync.timer -p Id "
                  "-p LoadState -p ActiveState -p Result -p ExecMainExitTimestampMonotonic", 10)
    srv[name] = {"inspect": ins, "show_rc": rc, "show": o[:1500], "show_err": e.strip()[:160]}
out["exit_servers"] = srv
# The users' address that is not entry's: Cloudflare comes to this host for it
# (AGENTS.md 60, 81). MIRROR_LOOK comes from layer_c_script().
if globals().get("MIRROR_LOOK"):
    try:
        out["tls_mirror"] = tls_look(MIRROR_LOOK["host"], MIRROR_LOOK["port"])
    except Exception as ex:
        out["errors"]["tls_mirror"] = str(ex)[:200]
if looker is not None:
    looker.join(20)
    out["front_look"] = dict(look) or {"state": "error", "error": "not finished"}
print(json.dumps(out))
'''

# Helpers of the layer-C script, sent ahead of it (not %-formatted): the exit
# guard's (§52) and the certificates' (§78). They are plain functions so the
# tests can run them on sample text, and this module runs the certificate
# ones on entry too (``_HELPERS`` below). ASCII only: the remote python reads
# them from stdin.
GUARD_HELPERS = r'''
import json as _gjson
import base64 as _gb64
import os as _gos
import re as _gre
import socket as _gsock
import ssl as _gssl
import subprocess as _gsub
import tempfile as _gtmp
import time as _gtime


def guard_read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read(262144)


def yaml_top_block(text, key):
    """A top-level block of a YAML text (``key:`` and the lines under it)."""
    out, inside = [], False
    for line in (text or "").splitlines():
        if not inside:
            if _gre.match(_gre.escape(key) + r"\s*:", line):
                inside = True
                out.append(line)
            continue
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and line[:1] not in (" ", "\t"):
            break
        out.append(line)
    return out


def guard_acl_block(text):
    """The top-level `acl` block of a hysteria YAML config, as lines."""
    return yaml_top_block(text, "acl")


def hy_config_path(unit_text):
    """The -c/--config path on a unit's ExecStart (``systemctl cat``)."""
    path = None
    for line in (unit_text or "").splitlines():
        if line.startswith("ExecStart="):
            m = _gre.search(r"\s(?:-c|--config)(?:\s+|=)(\S+)", line)
            if m:
                path = m.group(1).strip("\"'")
    return path


# The auth relay's URL in a hysteria config: http on loopback (AGENTS.md 56).
GUARD_RELAY_URL = _gre.compile(
    r"^[^#]*http://(127\.[0-9.]+|\[::1\]|localhost)(:[0-9]+)?/api/hy2t?/auth", _gre.M)


def guard_hysteria(unit_text, read):
    """The ACL facts of one hysteria unit: its config path and the `acl`
    block (or, for a JSON config, the `acl` object), plus the rules file the
    block names. ``read(path)`` returns a file's text or raises."""
    path = hy_config_path(unit_text)
    if not path:
        return {"error": "no -c/--config in ExecStart"}
    try:
        text = read(path)
    except Exception as e:
        return {"config": path, "error": str(e)[:200]}
    fpath = None
    # whether hysteria asks the auth relay on loopback; only the answer
    # leaves the host, never the URL
    relay = bool(GUARD_RELAY_URL.search(text))
    if path.endswith(".json"):
        try:
            acl = _gjson.loads(text).get("acl")
        except Exception as e:
            return {"config": path, "error": "config json: " + str(e)[:160]}
        info = {"config": path, "auth_relay": relay,
                "acl_json": acl if isinstance(acl, dict) or acl is None else str(acl)[:200]}
        if isinstance(acl, dict) and acl.get("file"):
            fpath = str(acl.get("file"))
    else:
        block = guard_acl_block(text)
        info = {"config": path, "auth_relay": relay, "acl_lines": block[:400]}
        for line in block:
            m = _gre.match(r"\s+file\s*:\s*(\S+)", line)
            if m:
                fpath = m.group(1).strip("\"'")
    if fpath:
        info["acl_file"] = fpath
        try:
            info["acl_file_lines"] = read(fpath).splitlines()[:2000]
        except Exception as e:
            info["acl_file_error"] = str(e)[:200]
    return info


def guard_listen(ss_text, port):
    """Local addresses of the TCP listeners on ``port`` in ``ss -ltnH``."""
    found = []
    for line in ss_text.splitlines():
        f = line.split()
        if len(f) >= 4 and f[3].rsplit(":", 1)[-1] == str(port):
            found.append(f[3])
    return found


def guard_xray_view(cfg):
    """What decides whether a tunnel user reaches the panel xray's API: the
    routing, the outbounds' kinds and final rules, the inbounds' kinds. No
    client, key or password leaves the host; a rule's other conditions are
    kept by name only."""
    rt = cfg.get("routing") or {}
    kept = ("inboundTag", "outboundTag", "balancerTag", "port", "network", "ip")
    rules = []
    for r in rt.get("rules") or []:
        if not isinstance(r, dict):
            continue
        v = {k: r[k] for k in kept if k in r}
        if isinstance(v.get("ip"), list):
            v["ip"] = [str(x) for x in v["ip"]][:64]
        v["other"] = sorted(k for k in r if k not in kept + ("type", "ruleTag"))
        rules.append(v)
    outs = []
    for ob in cfg.get("outbounds") or []:
        if not isinstance(ob, dict):
            continue
        st = ob.get("settings") or {}
        o = {"tag": ob.get("tag"), "protocol": ob.get("protocol")}
        if ob.get("protocol") in ("freedom", "direct"):
            fr = st.get("finalRules")
            if isinstance(fr, list):
                o["finalRules"] = [{k: x.get(k) for k in ("action", "network", "port", "ip")}
                                   for x in fr if isinstance(x, dict)]
            elif fr is not None:
                o["finalRules"] = str(fr)[:200]
        outs.append(o)
    api = cfg.get("api") or {}
    met = cfg.get("metrics") or {}
    return {
        "domainStrategy": rt.get("domainStrategy"),
        "rules": rules,
        "balancers": [{"tag": b.get("tag"), "selector": b.get("selector")}
                      for b in rt.get("balancers") or [] if isinstance(b, dict)],
        "outbounds": outs,
        "inbounds": [{"tag": ib.get("tag"), "protocol": ib.get("protocol"),
                      "listen": ib.get("listen"), "port": ib.get("port")}
                     for ib in cfg.get("inbounds") or [] if isinstance(ib, dict)],
        "api": {"tag": api.get("tag"), "listen": api.get("listen")},
        "metrics": {"tag": met.get("tag"), "listen": met.get("listen")},
    }


# --- certificates (AGENTS.md 78) ---------------------------------------

def cert_names(decoded):
    """The DNS names of a certificate in the ``ssl`` module's shape: its
    subjectAltName, else the subject's commonName."""
    names = [v for k, v in decoded.get("subjectAltName") or () if k == "DNS"]
    if not names:
        names = [v for rdn in decoded.get("subject") or () for k, v in rdn if k == "commonName"]
    return names


def cert_file_facts(path):
    """``{"names", "not_after"}`` (epoch seconds) of the first certificate in
    a PEM file, or ``{"error"}``. Python's own decoder; openssl's text where
    this Python has none."""
    try:
        decoded = _gssl._ssl._test_decode_cert(path)
    except AttributeError:
        decoded = None
    except Exception as e:
        return {"error": (str(e) or type(e).__name__)[:200]}
    if decoded is not None:
        try:
            return {"names": cert_names(decoded),
                    "not_after": int(_gssl.cert_time_to_seconds(decoded["notAfter"]))}
        except Exception as e:
            return {"error": "decode: " + str(e)[:160]}
    try:
        p = _gsub.run(["openssl", "x509", "-in", path, "-noout", "-subject", "-enddate",
                       "-ext", "subjectAltName"], capture_output=True, text=True, timeout=10)
    except Exception as e:
        return {"error": str(e)[:200]}
    m = _gre.search(r"notAfter=(.+)", p.stdout)
    if p.returncode != 0 or not m:
        return {"error": (p.stderr.strip() or "openssl rc=" + str(p.returncode))[:200]}
    names = _gre.findall(r"DNS:([^,\s]+)", p.stdout)
    if not names:
        names = _gre.findall(r"CN\s*=\s*([^,/\s]+)", p.stdout)[:1]
    return {"names": names, "not_after": int(_gssl.cert_time_to_seconds(m.group(1).strip()))}


def der_facts(der):
    """``cert_file_facts`` of a DER certificate (a TLS peer's)."""
    fd, path = _gtmp.mkstemp(suffix=".pem")
    try:
        with _gos.fdopen(fd, "w") as fh:
            fh.write(_gssl.DER_cert_to_PEM_cert(der))
        return cert_file_facts(path)
    finally:
        _gos.unlink(path)


def tls_look(host, port, cafile=None, timeout=8.0):
    """What a client of ``host:port`` gets from this machine: a TLS handshake
    on its loopback, ``host`` as SNI. ``verified``: a client with the system's
    CAs (``cafile`` in tests) takes the certificate for that name: chain, name
    and dates; either way ``names`` and ``not_after`` say what it is.
    ``error``: no TLS answer at all."""
    out = {"host": host, "port": port}
    try:
        ctx = _gssl.create_default_context(cafile=cafile)
        with _gsock.create_connection(("127.0.0.1", port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                cert = tls.getpeercert()
        out.update(verified=True, names=cert_names(cert),
                   not_after=int(_gssl.cert_time_to_seconds(cert["notAfter"])))
        return out
    except _gssl.SSLCertVerificationError as e:
        out["verified"] = False
        out["verify_error"] = str(getattr(e, "verify_message", "") or e)[:200]
    except (OSError, ValueError, KeyError) as e:
        out["error"] = (str(e) or type(e).__name__)[:200]
        return out
    try:
        ctx = _gssl.SSLContext(_gssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = _gssl.CERT_NONE
        with _gsock.create_connection(("127.0.0.1", port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                der = tls.getpeercert(binary_form=True)
        facts = der_facts(der)
    except (OSError, ValueError) as e:
        facts = {"error": (str(e) or type(e).__name__)[:200]}
    if "error" in facts:
        out["decode_error"] = facts["error"]
    else:
        out.update(facts)
    return out


def hy_tls_facts(unit_text, read):
    """The certificate a hysteria unit serves: its config's ``tls.cert`` (a
    YAML block or a JSON object) with the names and the end date of the first
    certificate in that file. ``{"acme": True}`` for a config that gets its
    certificate by ACME itself: nothing on disk to look at."""
    path = hy_config_path(unit_text)
    if not path:
        return {"error": "no -c/--config in ExecStart"}
    try:
        text = read(path)
    except Exception as e:
        return {"config": path, "error": str(e)[:200]}
    cert = None
    if path.endswith(".json"):
        try:
            data = _gjson.loads(text)
        except Exception as e:
            return {"config": path, "error": "config json: " + str(e)[:160]}
        data = data if isinstance(data, dict) else {}
        tls = data.get("tls")
        if isinstance(tls, dict) and tls.get("cert"):
            cert = str(tls["cert"])
        acme = bool(data.get("acme"))
    else:
        for line in yaml_top_block(text, "tls"):
            m = _gre.match(r"\s+cert\s*:\s*(\S+)", line)
            if m:
                cert = m.group(1).strip("\"'")
        acme = any(_gre.match(r"acme\s*:", line) for line in text.splitlines())
    if not cert:
        if acme:
            return {"config": path, "acme": True}
        return {"config": path, "error": "no tls.cert in the config"}
    info = {"config": path, "cert": cert}
    info.update(cert_file_facts(cert))
    return info


# acme.sh's home, and the fields of its per-domain conf that are read: the
# file also holds the reload command and the hooks.
ACME_HOME = _gos.environ.get("NEKO_ACME_HOME") or "/root/.acme.sh"
ACME_FIELDS = {"Le_Domain": "domain", "Le_Alt": "alt", "Le_NextRenewTimeStr": "next",
               "Le_RealFullChainPath": "fullchain", "Le_RealKeyPath": "key",
               "Le_RealCertPath": "cert", "Le_RealCACertPath": "ca"}


def acme_installs(home):
    """Every domain acme.sh renews here and the files each renewal is
    installed to: ``{"home", "installs": [{"domain", "alt", "next",
    "paths": {kind: path}}]}``; home None where there is no acme.sh. A domain
    acme.sh no longer renews (``--remove`` renames its conf ``.removed``) is
    not read."""
    if not _gos.path.isdir(home):
        return {"home": None, "installs": []}
    installs = []
    for name in sorted(_gos.listdir(home)):
        domain = name[:-4] if name.endswith("_ecc") else name
        conf = _gos.path.join(home, name, domain + ".conf")
        if not _gos.path.isfile(conf):
            continue
        vals = {}
        with open(conf, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _gre.match(r"\s*(Le_\w+)\s*=\s*(.*?)\s*$", line)
                if m and m.group(1) in ACME_FIELDS:
                    vals[ACME_FIELDS[m.group(1)]] = m.group(2).strip("'\"")
        alt = vals.get("alt") or ""
        installs.append({
            "domain": vals.get("domain") or domain,
            "alt": [] if alt in ("", "no") else [a for a in alt.split(",") if a],
            "next": vals.get("next") or None,
            "paths": {k: vals[k] for k in ("fullchain", "key", "cert", "ca") if vals.get(k)},
        })
    return {"home": home, "installs": installs}


# Where the unit agent keeps the units (AGENTS.md 77): the file also holds
# their private keys, and only the server's name is taken from it.
UNITS_SPEC = _gos.environ.get("NEKO_UNITS_SPEC") or "/etc/nekovpn-units/units.json"
# How long the look at the front goes on before it says "fail", in seconds;
# layer C waits 20 for it.
FRONT_LOOK_S = float(_gos.environ.get("NEKO_FRONT_LOOK_S") or 18)


def unit_server_name(path, unit):
    """The first server name of ``unit`` in the agent's file, or None."""
    for spec in _gjson.loads(guard_read(path)).get("units") or []:
        if spec.get("name") == unit:
            return (spec.get("server_names") or [None])[0]
    return None


def front_try(port, name, limit):
    """One go at the NekoVPN app's way to a unit: the server-first front's
    line on ``port`` of this host, then a TLS handshake on the same
    connection. Reality hands a stranger's handshake on to its destination, so
    one that finishes says the front, the PROXY header, the unit and its way
    out all work. Whose certificate comes back is not looked at.
    ``(None, "")``, or where it stopped (connect, banner, tls) and why."""
    end = _gtime.monotonic() + limit
    at, sock = "connect", None
    try:
        sock = _gsock.create_connection(("127.0.0.1", port), timeout=limit)
        at, line = "banner", b""
        while not line.endswith(b"\n") and len(line) < 256:
            sock.settimeout(max(0.1, end - _gtime.monotonic()))
            got = sock.recv(1)
            if not got:
                return at, "closed without the line"
            line += got
        at = "tls"
        ctx = _gssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = _gssl.CERT_NONE
        sock.settimeout(max(0.1, end - _gtime.monotonic()))
        sock = ctx.wrap_socket(sock, server_hostname=name)
        return None, ""
    except (OSError, ValueError) as ex:      # ssl.SSLError and a timeout are OSErrors
        return at, (type(ex).__name__ + ": " + str(ex))[:160]
    finally:
        if sock is not None:
            sock.close()


def front_look(port, unit, spec=None, within=None, limit=8.0, gap=3.0):
    """The front and the unit behind it as the app sees them (AGENTS.md 81):
    ``{"state": "ok"}``, ``{"state": "fail", "at", "error"}`` when every try
    of ``within`` seconds failed (the agent recreating the unit takes it away
    for a few, and that pages nobody), or ``{"state": "error"}`` when it could
    not be tried."""
    try:
        name = unit_server_name(spec or UNITS_SPEC, unit)
    except Exception as ex:
        return {"state": "error", "error": "units: " + type(ex).__name__}
    if not name:
        return {"state": "fail", "at": "unit", "error": "no such unit in the agent's file"}
    end = _gtime.monotonic() + (FRONT_LOOK_S if within is None else within)
    while True:
        at, why = front_try(port, name, min(limit, max(1.0, end - _gtime.monotonic())))
        if at is None:
            return {"state": "ok"}
        if _gtime.monotonic() + gap >= end:
            return {"state": "fail", "at": at, "error": why}
        _gtime.sleep(gap)


# Whom the running xray should let in, by the panel's own records (AGENTS.md
# 87). The same rule as WANTED_SQL in scripts/xray_user_sync.py (a test keeps
# the two equal), here for every protocol xray serves: MTProto runs beside it.
# bin/config.json is no source: it is written when the xray process starts, not
# on an edit.
PANEL_USERS_SQL = """
SELECT i.tag, c.email, c.password
  FROM inbounds i
  JOIN client_inbounds l ON l.inbound_id = i.id
  JOIN clients c ON c.id = l.client_id
  LEFT JOIN client_traffics t ON t.email = c.email
 WHERE i.enable AND i.node_id IS NULL AND i.protocol <> 'mtproto'
   AND c.enable AND COALESCE(t.enable, 1)
   AND NOT (COALESCE(t.total, 0) > 0 AND t.up + t.down >= t.total)
   AND NOT (COALESCE(t.expiry_time, 0) > 0 AND t.expiry_time <= :now_ms)
"""
PANEL_DB_MOUNT = '{{range .Mounts}}{{if eq .Destination "/etc/x-ui"}}{{.Source}}{{end}}{{end}}'
USER_SYNC_STATE = _gos.environ.get("NEKO_USER_SYNC_STATE") or "/var/lib/nekovpn-user-sync/state.json"


def panel_db():
    """The panel's x-ui.db on this host: where its container mounts it from."""
    p = _gsub.run(["docker", "inspect", "-f", PANEL_DB_MOUNT, "3x-ui"],
                  capture_output=True, text=True, timeout=10)
    if p.returncode or not p.stdout.strip():
        raise RuntimeError("no x-ui.db: " + (p.stderr.strip() or "nothing at /etc/x-ui")[:120])
    return _gos.path.join(p.stdout.strip(), "x-ui.db")


def panel_rows(path, sql):
    import sqlite3
    db = sqlite3.connect("file:" + path + "?mode=ro", uri=True, timeout=5)
    try:
        return db.execute(sql, {"now_ms": int(_gtime.time() * 1000)}).fetchall()
    finally:
        db.close()


def panel_users(path):
    """{tag: {client name}} by the panel's records."""
    out = {}
    for tag, name, key in panel_rows(path, PANEL_USERS_SQL):
        out.setdefault(tag, set()).add(name)
    return out


def unfit_keys(path):
    """How many Shadowsocks-2022 keys in the panel xray would not start with:
    one keeps every inbound down. The rule is key_fits in
    scripts/xray_user_sync.py (a test keeps the two equal)."""
    methods = {tag: str(_gjson.loads(settings or "{}").get("method") or "") for tag, settings in
               panel_rows(path, "SELECT tag, settings FROM inbounds WHERE protocol = 'shadowsocks'")}
    unfit = 0
    for tag, name, key in panel_rows(path, PANEL_USERS_SQL):
        method = methods.get(tag, "")
        if not method.startswith("2022-"):
            continue
        try:
            size = len(_gb64.b64decode(key or "", validate=True))
        except ValueError:
            size = 0
        unfit += size < (16 if "aes-128" in method else 32)
    return unfit


def users_lost(path, ask, sleep=None):
    """{tag: {"on", "lost"}} for every inbound the panel has clients on: how
    many, and how many of them the running xray does not let in; "error"
    instead of "lost" where it did not answer. ``ask(tag)`` is whom it lets
    in. On an edit the panel takes a user out for a moment, so only a user
    missing twice, 5 s apart, is lost. Counts only: no name leaves the host."""
    def look():
        seen = {}
        for tag, on in panel_users(path).items():
            try:
                seen[tag] = {"on": len(on), "gone": on - ask(tag)}
            except Exception as ex:
                seen[tag] = {"on": len(on), "error": str(ex)[:120]}
        return seen
    first = last = look()
    if any(i.get("gone") for i in first.values()):
        (sleep or _gtime.sleep)(5)
        last = look()
    out = {}
    for tag, i in last.items():
        before = first.get(tag) or {"gone": set()}
        why = i.get("error") or before.get("error")
        out[tag] = ({"on": i["on"], "error": why} if why else
                    {"on": i["on"], "lost": len(i["gone"] & before["gone"])})
    return out


def user_sync_facts(path):
    """What scripts/xray_user_sync.py last wrote here, ages by this host's
    clock; None where it was never installed."""
    try:
        doc = _gjson.loads(guard_read(path))
    except FileNotFoundError:
        return None
    now = _gtime.time()
    since = list((doc.get("lost") or {}).values())
    return {"looked_s": int(now - doc["looked_at"]) if doc.get("looked_at") else None,
            "error": str(doc.get("error") or "")[:200],
            "lost_s": int(now - min(since)) if since else None}
'''

# The certificate helpers serve entry too: the certificate its own address
# serves is looked at by the same code as the mirror's on exit.
_HELPERS: dict = {}
exec(GUARD_HELPERS, _HELPERS)
cert_names = _HELPERS['cert_names']
cert_file_facts = _HELPERS['cert_file_facts']
tls_look = _HELPERS['tls_look']


# ---------------------------------------------------------------------------
# Small pure helpers (unit-tested)
# ---------------------------------------------------------------------------

def _run(cmd: List[str], timeout: int, stdin: Optional[str] = None) -> Tuple[int, str, str]:
    """subprocess wrapper that never raises: (rc, stdout, stderr).
    rc -1 = timeout / not found, so a callers' "failed" branch is uniform."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           input=stdin)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, '', f'timeout after {timeout}s: {" ".join(cmd[:3])}'
    except (OSError, ValueError) as e:
        return -1, '', str(e)


def _minutes_since(ts_str, now: datetime) -> float:
    """Minutes between an ISO/CURRENT_TIMESTAMP string and ``now``; inf if
    unparsable (so an unparsable "newest row" reads as stale, not fresh)."""
    try:
        ts = datetime.fromisoformat(str(ts_str).replace('Z', '').replace(' ', 'T'))
    except (TypeError, ValueError):
        return float('inf')
    return max(0.0, (now - ts).total_seconds() / 60.0)


def _humanize(mins: float) -> str:
    if mins == float('inf'):
        return '—'
    mins = int(mins)
    if mins < 60:
        return f'{mins} мин'
    hours, m = divmod(mins, 60)
    if hours < 24:
        return f'{hours}ч {m:02d}мин'
    days, hours = divmod(hours, 24)
    return f'{days}д {hours}ч'


def parse_cert_record_len(lines) -> Optional[int]:
    """Bytes of the TLS Certificate handshake record from ``openssl -msg``.

    The line looks like ``<<< TLS 1.3, Handshake [length 0f47], Certificate``
    — the hex after ``length`` is the record size. None if absent (dest
    unreachable / TLS 1.2 only / grep found nothing)."""
    for line in lines or []:
        m = re.search(r'Handshake \[length ([0-9a-fA-F]+)\],\s*Certificate\b', str(line))
        if m:
            return int(m.group(1), 16)
    return None


def parse_dnat_rules(lines) -> set:
    """{(dport, target_port)} from ``iptables -t nat -S PREROUTING`` UDP DNAT lines."""
    found = set()
    for line in lines or []:
        m = re.search(r'-p udp .*--dport (\S+) .*-j DNAT --to-destination \S+?:(\d+)', str(line))
        if m:
            found.add((m.group(1), m.group(2)))
    return found


def parse_redirect_rules(lines) -> set:
    """{(dport, to_port)} from UDP REDIRECT lines (exit-side hop rules)."""
    found = set()
    for line in lines or []:
        m = re.search(r'-p udp .*--dport (\S+) .*-j REDIRECT --to-ports (\d+)', str(line))
        if m:
            found.add((m.group(1), m.group(2)))
    return found


def parse_exit_json(text: str) -> dict:
    """Tolerant parser for the layer-C blob: always returns a dict with every
    key present (empty defaults), ``ok`` False + ``error`` when the text is
    not the JSON we expect. A half-broken exit must still yield the keys
    that DID come back."""
    base = {'ok': False, 'error': None, 'services': {}, 'runtime': {}, 'config': {},
            'accepted': {}, 'last_accepted': {}, 'nat_prerouting': [],
            'hy2_connections_1h': {}, 'cert_lines': [], 'cert_sni': None,
            'free_ram_mb': None, 'errors': {}, 'guard': {}, 'exit_servers': {},
            'tls': {}, 'acme': {}, 'front_look': {}, 'tls_mirror': {}, 'users': {}}
    text = (text or '').strip()
    # ssh banners / MOTD may precede the blob: take the last line that parses.
    candidate = None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith('{'):
            candidate = line
            break
    if candidate is None:
        base['error'] = 'no JSON in exit output' if text else 'empty exit output'
        return base
    try:
        data = json.loads(candidate)
    except ValueError as e:
        base['error'] = f'exit JSON unparsable: {e}'
        return base
    if not isinstance(data, dict):
        base['error'] = 'exit JSON is not an object'
        return base
    for k, default in base.items():
        if k not in data:
            continue
        # Typed defaults ({} / []) guard the readers below from a stray
        # string; a None default means "scalar, take whatever came".
        if default is None or isinstance(data[k], type(default)):
            base[k] = data[k]
    try:                                   # the one numeric scalar readers format
        base['free_ram_mb'] = int(base['free_ram_mb'])
    except (TypeError, ValueError):
        base['free_ram_mb'] = None
    base['ok'] = True
    base['error'] = None
    return base


def _read_env_value(path: str, key: str) -> Optional[str]:
    """One value from a KEY=VALUE .env file. Reads only the requested key;
    the file also holds the bot token, which must never be echoed."""
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if line.startswith(key + '='):
                    return line.split('=', 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        return None
    return None


def _read_env_values(path: str, keys) -> Optional[Dict[str, str]]:
    """``{key: value}`` for those of ``keys`` the .env sets to something (the
    first line wins, as in ``_read_env_value``); None when the file cannot be
    read. Only these keys are read: the file also holds the bot token."""
    found: Dict[str, str] = {}
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                for key in keys:
                    if line.startswith(key + '=') and key not in found:
                        value = line.split('=', 1)[1].strip().strip('"').strip("'")
                        if value:
                            found[key] = value
    except OSError:
        return None
    return found


def parse_https_url(url) -> Optional[Tuple[str, int]]:
    """``(host, port)`` of an https URL, None for anything else. Pure."""
    try:
        parts = urllib.parse.urlsplit(str(url or '').strip())
        port = parts.port or 443
    except ValueError:
        return None
    if parts.scheme != 'https' or not parts.hostname:
        return None
    return parts.hostname, port


def scrub(text, secrets=()) -> str:
    """``text`` without the given secret values and without anything shaped
    like a key or a token: a uuid, 32+ hex digits, 32+ base64 characters."""
    text = str(text or '')
    for value in sorted({str(s) for s in secrets or () if s and len(str(s)) >= 4},
                        key=len, reverse=True):
        text = text.replace(value, '‹скрыто›')
    text = re.sub(r'\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b',
                  '‹uuid›', text)
    text = re.sub(r'[0-9a-fA-F]{32,}', '‹hex›', text)
    return re.sub(r'[A-Za-z0-9+_-]{32,}={0,2}', '‹…›', text)


def _secret_values(obj) -> List[str]:
    """Every string under a SECRET_KEYS key, at any depth."""
    out: List[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in SECRET_KEYS and isinstance(value, str) and value:
                out.append(value)
            else:
                out.extend(_secret_values(value))
    elif isinstance(obj, list):
        for value in obj:
            out.extend(_secret_values(value))
    return out


def fresh_config(probe_cfg, port: int, inbound: str = FRESH_INBOUND):
    """``(config, secrets, sni)`` for the throwaway sing-box of a fresh hy2
    session: the outbound the probe's ``inbound`` routes to (and the detours
    it names), unchanged, behind an HTTP inbound on loopback ``port``; every
    request goes through it. None: the probe config has no such route. Pure."""
    if not isinstance(probe_cfg, dict):
        return None
    tag = None
    for rule in (probe_cfg.get('route') or {}).get('rules') or []:
        if not isinstance(rule, dict):
            continue
        inbounds = rule.get('inbound')
        inbounds = [inbounds] if isinstance(inbounds, str) else inbounds or []
        if inbound in inbounds and isinstance(rule.get('outbound'), str):
            tag = rule['outbound']
            break
    by_tag = {o.get('tag'): o for o in probe_cfg.get('outbounds') or [] if isinstance(o, dict)}
    if tag not in by_tag:
        return None
    chain, cur = [], tag
    while isinstance(cur, str) and cur in by_tag and cur not in {o['tag'] for o in chain}:
        chain.append(json.loads(json.dumps(by_tag[cur])))
        cur = by_tag[cur].get('detour')
    sni = (chain[0].get('tls') or {}).get('server_name')
    config = {
        'log': {'level': 'warn', 'timestamp': False},
        'inbounds': [{'type': 'http', 'tag': 'hc-fresh-in', 'listen': '127.0.0.1',
                      'listen_port': int(port)}],
        'outbounds': chain,
        'route': {'final': tag},
    }
    return config, _secret_values(chain), sni


# Inside the probe sidecar (alpine, busybox): the config arrives on stdin and
# lives in its /tmp only while the throwaway sing-box runs. The listener is
# awaited in /proc/net/tcp (127.0.0.1:<port>, state LISTEN). wget's status 0
# is a 2xx: an error status may be the HTTP inbound's own 502 for a dial that
# failed, never proof the tunnel works.
FRESH_SH = r'''
f=$(mktemp /tmp/hc-fresh.XXXXXX) || { echo "FRESH=nomktemp"; exit 0; }
trap 'rm -f "$f" "$f.log" "$f.out"' EXIT
cat > "$f"
timeout %(run_s)d sing-box run -c "$f" > "$f.log" 2>&1 &
pid=$!
up=0
i=0
while [ $i -lt 50 ]; do
  if grep -q "0100007F:%(hex)s 00000000:0000 0A" /proc/net/tcp 2>/dev/null; then up=1; break; fi
  kill -0 $pid 2>/dev/null || break
  sleep 0.1
  i=$((i+1))
done
echo "FRESH=ran"
echo "UP=$up"
if [ $up -eq 1 ]; then
  http_proxy=http://127.0.0.1:%(port)d wget -q -S -O /dev/null -T %(wget_s)d '%(target)s' > "$f.out" 2>&1
  echo "RC=$?"
fi
kill $pid 2>/dev/null
wait $pid 2>/dev/null
echo "--- wget"
head -c 800 "$f.out" 2>/dev/null
echo
echo "--- singbox"
head -c 3000 "$f.log"
'''

# sing-box's log line: level, the seconds counter, the connection's id and age.
_SB_LINE = re.compile(r'^(?:\x1b\[[0-9;]*m)*(FATAL|ERROR|WARN)(?:\x1b\[[0-9;]*m)*'
                      r'(?:\[\d+\])?\s*(?:\[\d+ [^\]]*\]\s*)?(.*)$')
# What a finished request leaves in the log of a session that worked.
_SB_BENIGN = ('use of closed network connection',)


def _singbox_error(log_text) -> Optional[str]:
    """The first FATAL/ERROR line of a sing-box log (else the first WARN),
    without its prefix and the HTTP inbound's "process connection from …"."""
    found: Dict[str, str] = {}
    for line in str(log_text or '').splitlines():
        m = _SB_LINE.match(line.strip())
        if not m or any(b in m.group(2) for b in _SB_BENIGN):
            continue
        msg = re.sub(r'inbound/http\[[^\]]*\]: process connection from \S+: ', '', m.group(2))
        found.setdefault('ERROR' if m.group(1) == 'FATAL' else m.group(1), msg.strip())
    return found.get('ERROR') or found.get('WARN')


def parse_fresh_output(stdout, stderr, rc, secrets=()) -> dict:
    """One attempt of FRESH_SH: ``state`` ok (a 2xx came back through the
    session), fail (it did not; ``error`` = why, from sing-box's log or
    wget), or error (the check itself could not run: no sidecar, no
    sing-box, a config it refused). Everything shown is scrubbed. Pure."""
    text = str(stdout or '')
    lines = text.splitlines()
    head, _, rest = text.partition('--- wget')
    wget_out, _, singbox_log = rest.partition('--- singbox')
    if 'FRESH=ran' not in lines:
        why = 'mktemp в контейнере не сработал' if 'FRESH=nomktemp' in lines else (
            (str(stderr or '').strip().splitlines() or [f'docker exec rc={rc}'])[0])
        return {'state': 'error', 'error': scrub(why, secrets)[:200]}
    sb_err = _singbox_error(singbox_log)
    if 'UP=1' not in lines:
        why = 'временный sing-box не открыл порт' + (f': {sb_err}' if sb_err else '')
        return {'state': 'error', 'error': scrub(why, secrets)[:200]}
    m = re.search(r'^RC=(\d+)\s*$', head, re.M)
    status = re.search(r'HTTP/\d(?:\.\d)?\s+(\d{3})', wget_out)
    out = {'status': int(status.group(1)) if status else None}
    if m and m.group(1) == '0':
        out['state'] = 'ok'
        return out
    if m and m.group(1) == '127':
        return {'state': 'error', 'error': 'в контейнере нет wget'}
    wget_line = next((ln.strip() for ln in wget_out.splitlines()
                      if ln.strip() and not ln.strip().startswith('HTTP/')), '')
    why = sb_err or wget_line or f"wget rc={m.group(1) if m else '?'}"
    out.update(state='fail', error=scrub(why, secrets)[:200])
    return out


# ---------------------------------------------------------------------------
# Collectors (host side effects; not unit-tested beyond the parsers)
# ---------------------------------------------------------------------------

def entry_sub_url(vals: dict) -> Optional[str]:
    """The /sub address entry itself serves, whose certificate layer B looks
    at. ``SUB_PUBLIC_URL`` may be a mirror on another host (Cloudflare → exit
    since 2026-12-23, §81), where entry's loopback has nothing to answer with:
    then the first of it and ``SUB_MIRROR_URLS`` whose host is
    ``ENTRY_PUBLIC_HOST``. None: entry serves none of them. Without
    ``ENTRY_PUBLIC_HOST`` there is nothing to tell by, and it is
    ``SUB_PUBLIC_URL`` as before. Pure."""
    own = str(vals.get('ENTRY_PUBLIC_HOST') or '').strip().lower()
    if not own:
        return vals.get('SUB_PUBLIC_URL')
    return next((url for url, (host, _port) in _users_addresses(vals) if host.lower() == own), None)


def _users_addresses(vals: dict) -> List[Tuple[str, Tuple[str, int]]]:
    """The https addresses users' links lead to, as ``(url, (host, port))``:
    ``SUB_PUBLIC_URL``, then ``SUB_MIRROR_URLS`` in order. Pure."""
    urls = [str(vals.get('SUB_PUBLIC_URL') or '')]
    urls += str(vals.get('SUB_MIRROR_URLS') or '').split(',')
    pairs = ((url.strip(), parse_https_url(url.strip())) for url in urls)
    return [(url, target) for url, target in pairs if target]


def exit_mirror_from(vals: dict) -> Optional[dict]:
    """``{'host', 'port'}`` of the users' address Cloudflare brings to exit
    (its Caddy, §60): the first that is not entry's own. None: there is none,
    or no ``ENTRY_PUBLIC_HOST`` to tell by. Pure."""
    own = str(vals.get('ENTRY_PUBLIC_HOST') or '').strip().lower()
    if not own:
        return None
    return next(({'host': host, 'port': port} for _url, (host, port) in _users_addresses(vals)
                 if host.lower() != own), None)


def exit_front_from(vals: dict) -> Optional[dict]:
    """``{'port', 'unit'}`` of the front on exit the bot sends the app to, or
    None: any of SF_EXIT_* missing or unusable, and the bot offers no direct
    server (``exit_direct.configured``, the same rules). Pure."""
    host, port, unit = (str(vals.get(k) or '').strip()
                        for k in ('SF_EXIT_HOST', 'SF_EXIT_PORT', 'SF_EXIT_UNIT'))
    if not (host and port.isdigit() and 0 < int(port) < 65536 and _UNIT_NAME.fullmatch(unit)):
        return None
    return {'port': int(port), 'unit': unit}


def collect_env() -> dict:
    """The names clients send, from the bot's .env (ENV_NAMES only): hy2's
    SNI and the users' address. ``ok`` False: the file could not be read,
    and nothing that needs a name is judged. Never raises: it runs before
    the layers, and a bad byte in the .env must not cost the whole run."""
    try:
        vals = _read_env_values(BOT_ENV, ENV_NAMES)
    except Exception as e:                    # noqa: BLE001 - e.g. a non-UTF-8 .env
        return {'ok': False, 'error': f'{BOT_ENV} не прочитан: {type(e).__name__}'}
    if vals is None:
        return {'ok': False, 'error': f'{BOT_ENV} не прочитан'}
    return {'ok': True, 'hy2_sni': vals.get('HY2_SNI') or vals.get('HY2_HOST'),
            'sub_url': entry_sub_url(vals),
            'exit_front': exit_front_from(vals),
            'exit_mirror': exit_mirror_from(vals),
            'ru_reach': parse_ru_targets(vals.get('RU_REACH_TARGETS'))}


def collect_entry_tls(url, cafile: Optional[str] = None, timeout: float = 8) -> dict:
    """What a client gets from the users' address entry serves (§60), looked
    at on entry's loopback (``tls_look``). ``skip``: no https address to
    check."""
    target = parse_https_url(url)
    if target is None:
        return {'skip': True}
    return tls_look(*target, cafile=cafile, timeout=timeout)


def collect_hy2_fresh(run=None, sleep=time.sleep, pick_port=None) -> dict:
    """A NEW hy2 session, the way a user's next connection makes one (§78):
    a throwaway sing-box in the probe sidecar with a copy of the probe's hy2
    outbound, one request through it; a second attempt (a new process, the
    other target) only after a failure. ``ok`` True: a session came up;
    False: both attempts failed; None: the check could not run (``error``),
    ``absent`` when the probe has no hy2 at all. Nothing secret leaves:
    the config goes in on stdin, what comes back is scrubbed."""
    run = run or _run
    pick_port = pick_port or (lambda: random.randint(*FRESH_PORTS))
    rc, so, se = run(['docker', 'exec', PROBE_SIDECAR, 'cat', PROBE_SIDECAR_CONFIG], 15)
    if rc != 0:
        return {'ok': None, 'error': ('конфиг пробы не прочитан: '
                                      + (se.strip() or f'rc={rc}'))[:200]}
    try:
        probe_cfg = json.loads(so)
    except ValueError:
        return {'ok': None, 'error': 'конфиг пробы не JSON'}
    tries: List[dict] = []
    sni = None
    for i, target in enumerate(FRESH_TARGETS):
        if i:
            sleep(FRESH_GAP_S)
        port = pick_port()
        built = fresh_config(probe_cfg, port)
        if built is None:
            return {'ok': None, 'absent': True, 'error': f'в конфиге пробы нет {FRESH_INBOUND}'}
        config, secrets, sni = built
        script = FRESH_SH % {'run_s': FRESH_RUN_S, 'hex': '%04X' % port, 'port': port,
                             'wget_s': FRESH_WGET_S, 'target': target}
        started = time.monotonic()
        rc, so, se = run(['docker', 'exec', '-i', PROBE_SIDECAR, 'sh', '-c', script],
                         FRESH_RUN_S + 10, stdin=json.dumps(config))
        attempt = parse_fresh_output(so, se, rc, secrets)
        attempt.update(target=target, secs=round(time.monotonic() - started, 1))
        tries.append(attempt)
        if attempt['state'] != 'fail':
            break
    states = {t['state'] for t in tries}
    ok = True if 'ok' in states else (False if states == {'fail'} else None)
    out = {'ok': ok, 'sni': sni, 'tries': tries}
    if ok is None:
        out['error'] = next((t.get('error') for t in tries if t['state'] == 'error'), None)
    return out


def collect_layer_a() -> dict:
    """Probe rows + alerts + panel audit from inside the bot container, and
    the bot's /health from the host. The /health fetch is separate so a
    dead container still yields a clear 'bot down' instead of a stack."""
    out = {'ok': False, 'error': None, 'probes': {}, 'newest_ts': None,
           'alerts': [], 'audit': {}, 'health': {}, 'cascade_order': None}
    rc, so, se = _run(['docker', 'exec', '-e', 'PYTHONPATH=/app', BOT_CONTAINER,
                       'python3', '-c', INLINE_A], TIMEOUT_A)
    if rc != 0 and not so.strip():
        out['error'] = (se.strip() or f'docker exec rc={rc}')[:300]
    else:
        try:
            data = json.loads(so.strip().splitlines()[-1])
            out.update({k: data.get(k, out[k])
                        for k in ('probes', 'newest_ts', 'alerts', 'audit', 'cascade_order')})
            if data.get('db_error'):
                out['error'] = f"bot.db: {data['db_error']}"
            else:
                out['ok'] = True
        except (ValueError, IndexError) as e:
            out['error'] = f'layer A JSON unparsable: {e}'
    # /health — bypass any proxy env (api.telegram proxy must not eat 127.0.0.1)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(HEALTH_URL, timeout=5) as resp:
            h = json.loads(resp.read().decode('utf-8', 'replace'))
            out['health'] = {'status': h.get('status'), 'version': h.get('version'),
                             'database': h.get('database')}
    except Exception as e:                        # noqa: BLE001 - reported, not raised
        out['health'] = {'error': str(e)[:200]}
    return out


def collect_layer_b(env: Optional[dict] = None) -> dict:
    """Entry host: front daemons, sidecar containers, the UDP rules to exit
    and the relays behind them, the ssh relay, the reverse tunnels, and the
    certificate the users' address serves (``tls_sub``; None when the .env
    could not say which address that is)."""
    out = {'ok': True, 'error': None, 'services': {}, 'containers': {},
           'nat_prerouting': []}
    if env and env.get('ok'):
        try:
            out['tls_sub'] = collect_entry_tls(env.get('sub_url'))
        except Exception:                     # noqa: BLE001 - not looked, never "fine"
            out['tls_sub'] = None
    else:
        out['tls_sub'] = None
    errors = []
    for unit in ('shadow-tls', 'haproxy'):
        rc, so, se = _run(['systemctl', 'is-active', unit], 10)
        out['services'][unit] = (so.strip().splitlines() or [se.strip() or 'unknown'])[0]
    for name in ('probe-proxy', MIHOMO_SIDECAR, BOT_CONTAINER):
        rc, so, se = _run(['docker', 'inspect', '-f', '{{.State.Status}}', name], 10)
        out['containers'][name] = so.strip() if rc == 0 else f'missing ({se.strip()[:80]})'
    rc, so, se = _run(['iptables', '-t', 'nat', '-S', 'PREROUTING'], 10)
    if rc == 0:
        out['nat_prerouting'] = so.splitlines()
    else:
        errors.append(f'iptables: {se.strip()[:120] or rc}')
    try:
        out['udp_relays'] = collect_udp_relays(
            {port for _dport, port in parse_redirect_rules(out['nat_prerouting'])})
    except Exception:                         # noqa: BLE001 - not looked, never "fine"
        out['udp_relays'] = None
    out['ssh_relay'] = collect_ssh_relay()
    try:
        out['tunnels'] = collect_entry_tunnels()
    except Exception:                         # noqa: BLE001 - not looked, never "fine"
        out['tunnels'] = None
    try:
        out['front'] = collect_entry_front()
    except Exception:                         # noqa: BLE001 - not looked, never "fine"
        out['front'] = None
    try:
        out['wait_front'] = collect_wait_front()
    except Exception:                         # noqa: BLE001 - not looked, never "fine"
        out['wait_front'] = None
    if errors:
        out['ok'] = False
        out['error'] = '; '.join(errors)
    return out


def _rfc3339_utc(stamp) -> Optional[datetime]:
    """rsyslog's RFC 3339 stamp (``2026-12-17T07:34:32.613755+00:00``) as
    naive UTC; None for anything else, a stamp without an offset included."""
    try:
        ts = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if ts.tzinfo is None:
        return None
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


def _outside(ip: str) -> bool:
    """A client address on the internet: not loopback, private, link-local
    (the bot, the probes, the server-first front, docker), nor unreadable."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return not (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_unspecified)


def parse_front_log(lines, since: datetime, frontends=FRONT_NAMES) -> Tuple[int, int, int]:
    """(data, zero, stamped) over haproxy's tcplog lines as rsyslog writes them:

        <stamp> <host> haproxy[<pid>]: <ip>:<port> [<accept date>] <frontend>
            <backend>/<server> <Tw/Tc/Tt> <bytes> <state> ...

    ``data``/``zero``: connections from outside to ``frontends`` logged at or
    after ``since`` (naive UTC) whose server sent the client some bytes / none.
    ``stamped``: lines whose stamp this reader understood, in or out of the
    window. Pure."""
    data = zero = stamped = 0
    for line in lines or ():
        parts = str(line).split()
        if len(parts) < 10:
            continue
        ts = _rfc3339_utc(parts[0])
        if ts is None:
            continue
        stamped += 1
        if ts < since or parts[5] not in frontends:
            continue
        host, sep, _port = parts[3].rpartition(':')
        if not sep or not _outside(host.strip('[]')):
            continue
        try:
            sent = int(parts[8])            # '+512' under logasap reads as 512
        except ValueError:
            continue
        if sent > 0:
            data += 1
        else:
            zero += 1
    return data, zero, stamped


def collect_entry_front(paths=FRONT_LOGS, now: Optional[datetime] = None,
                        tail_bytes: int = FRONT_TAIL_BYTES) -> Optional[dict]:
    """What haproxy saw of users' first bytes on :8443 over the last
    FRONT_WINDOW_MIN: ``{'window_min', 'data', 'zero'}``. The tails of the
    rotated and the current log are read (the window may cross midnight's
    rotation). None: no log could be read, or none of its lines carried a
    stamp this reader understands; the key then stays as it was."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    lines: List[str] = []
    readable = False
    for path in paths:
        try:
            with open(path, 'rb') as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - tail_bytes))
                chunk = fh.read()
        except OSError:
            continue
        readable = True
        # A line cut in two by the tail loses its stamp, and a line without a
        # stamp this reader understands is never counted.
        lines.extend(chunk.decode('utf-8', 'replace').splitlines())
    if not readable:
        return None
    data, zero, stamped = parse_front_log(lines, now - timedelta(minutes=FRONT_WINDOW_MIN))
    if lines and not stamped:
        return None
    return {'window_min': FRONT_WINDOW_MIN, 'data': data, 'zero': zero}


def _speaks_first(port: int, timeout: float = 3.0) -> bool:
    """Does 127.0.0.1:``port`` send the front's first line to a client that
    says nothing?"""
    got = b''
    try:
        with socket.create_connection(('127.0.0.1', port), timeout) as s:
            s.settimeout(timeout)
            while len(got) < len(WAIT_FRONT_HELLO):
                more = s.recv(len(WAIT_FRONT_HELLO) - len(got))
                if not more:
                    break
                got += more
    except OSError:
        return False
    return got == WAIT_FRONT_HELLO


def _ask_front(port: int, timeout: float = 5.0) -> str:
    """127.0.0.1:``port`` as an ordinary client meets it. ``silent``: no first
    line to a client that says nothing. ``dead``: the line comes, a TLS
    handshake after it does not finish, so nothing answers behind the front.
    ``ok``: the client is through."""
    if not _speaks_first(port):
        return 'silent'
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE         # the decoy's certificate, whatever it is
    try:
        with socket.create_connection(('127.0.0.1', port), timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=WAIT_FRONT_SNI):
                return 'ok'
    except (OSError, ValueError):
        return 'dead'


def collect_wait_front(ask=_ask_front, sleep=time.sleep) -> Optional[dict]:
    """The waiting front as an ordinary client meets it (§86):
    ``{'installed': False}``, or ``installed`` with ``state`` (systemd's word),
    ``silent`` (public ports whose front does not speak first), ``dead`` (it
    speaks, the service behind it does not answer), ``unrouted`` (public ports
    nothing sends to the front) and ``held`` (clients wait for the server).
    None: systemctl or nft could not be asked."""
    _rc, so, _se = _run(['systemctl', 'is-enabled', WAIT_FRONT_UNIT], 10)
    if not so.strip():
        return None                  # entry's systemd says "not-found" for a unit it has not
    if so.strip() != 'enabled':
        return {'installed': False}
    _rc, so, se = _run(['systemctl', 'is-active', WAIT_FRONT_UNIT], 10)
    state = so.strip() or se.strip()[:80] or 'unknown'
    rc, rules, se = _run(['nft', 'list', 'table', 'inet', WAIT_FRONT_TABLE], 10)
    if rc != 0:
        if 'No such file' not in se:
            return None
        rules = ''
    met = {public: ask(own) for public, own in WAIT_FRONT_PORTS}
    if set(met.values()) != {'ok'}:
        sleep(WAIT_FRONT_RETRY_S)
        met = {public: ask(own) for public, own in WAIT_FRONT_PORTS}
    return {
        'installed': True, 'state': state,
        'silent': [public for public, word in met.items() if word == 'silent'],
        'dead': [public for public, word in met.items() if word == 'dead'],
        'unrouted': [public for public, own in WAIT_FRONT_PORTS
                     if not re.search(rf'tcp dport {public} .*redirect to :{own}(?!\d)', rules)],
        'held': 'tcp window set 0' in rules,
    }


_RU_TARGET = re.compile(r'^([A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?):([0-9]{1,5})(/[A-Za-z0-9._~/-]*)?$')


def parse_ru_targets(raw) -> List[Tuple[str, int, str]]:
    """RU_REACH_TARGETS as ``[(host, port, path)]``: comma-separated
    ``host:port[/path]``; anything else is dropped, and so is everything past
    RU_REACH_MAX. Pure."""
    out: List[Tuple[str, int, str]] = []
    for item in str(raw or '').split(','):
        m = _RU_TARGET.fullmatch(item.strip())
        if not m or not 0 < int(m.group(3)) < 65536:
            continue
        target = (m.group(1).lower(), int(m.group(3)), m.group(4) or '/')
        if target not in out:
            out.append(target)
    return out[:RU_REACH_MAX]


def ru_reach_key(target: Tuple[str, int, str]) -> str:
    return f'{RU_REACH_PREFIX}{target[0]}:{target[1]}'


def summarize_ru_reach(measurement) -> dict:
    """Counts over a Globalping http measurement's results. ``answered``: the
    server sent an HTTP status below 500. ``broken``: 500 or above, which is
    what a front says when the bot behind it does not answer (Cloudflare's
    520-530, Caddy's and nginx's 502-504); ``status`` is the one seen most.
    ``blocked``: the request timed out before TLS finished, the filter's
    signature (TCP opens, the ClientHello never arrives). The rest (a TLS
    alert, a refused or reset connection, a slow first byte) is none of them.
    A probe still running is not counted. Pure."""
    probes = answered = blocked = 0
    errors: List[int] = []
    for r in (measurement or {}).get('results') or []:
        res = (r or {}).get('result') or {}
        if res.get('status') in (None, 'in-progress'):
            continue
        probes += 1
        code = res.get('statusCode')
        if code:
            if isinstance(code, int) and code >= 500:
                errors.append(code)
            else:
                answered += 1
            continue
        raw = str(res.get('rawOutput') or '').lower()
        if 'timed out' in raw and ('tls' in raw or 'connect' in raw):
            blocked += 1
    return {'probes': probes, 'answered': answered, 'blocked': blocked, 'broken': len(errors),
            'status': max(sorted(set(errors)), key=errors.count) if errors else None}


def _globalping(url: str, body=None, timeout: float = 20) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={'Content-Type': 'application/json', 'User-Agent': 'nekovpn-healthcheck/1'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def collect_ru_reach(targets, request=_globalping, sleep=time.sleep,
                     clock=time.monotonic) -> Dict[str, Optional[dict]]:
    """``{key: counts or None}`` for each target (``summarize_ru_reach``);
    None where Globalping never took the measurement or it did not finish
    within RU_REACH_WAIT_S: that key is not looked this run. A request that
    fails (entry's own connections are filtered, §80) is tried again until
    the wait runs out. A look with more 5xx than timeouts is taken once more
    RU_REACH_AGAIN_S later, within the same wait, and the second one counts:
    the first may have met the bot while it restarted. ``{}`` without
    targets."""
    def look(target, deadline) -> Optional[dict]:
        host, port, path = target
        body = {'type': 'http', 'target': host,
                'locations': [{'country': 'RU', 'tags': RU_REACH_TAGS, 'limit': RU_REACH_PROBES}],
                'measurementOptions': {'protocol': 'HTTPS', 'port': port,
                                       'request': {'method': 'HEAD', 'path': path}}}
        mid = None
        while mid is None and clock() < deadline:
            try:
                started = request(RU_REACH_API, body, timeout=RU_REACH_REQUEST_S)
                mid = str(started['id'])
            except Exception:                 # noqa: BLE001 - tried again, then not looked
                sleep(RU_REACH_POLL_S)
        while mid is not None and clock() < deadline:
            sleep(RU_REACH_POLL_S)
            try:
                measurement = request(f'{RU_REACH_API}/{mid}', timeout=RU_REACH_REQUEST_S)
            except Exception:                 # noqa: BLE001 - the measurement goes on
                continue
            if isinstance(measurement, dict) and measurement.get('status') != 'in-progress':
                return summarize_ru_reach(measurement)
        return None

    out: Dict[str, Optional[dict]] = {}
    for target in targets or []:
        deadline = clock() + RU_REACH_WAIT_S
        seen = look(target, deadline)
        if seen and seen['broken'] > seen['blocked']:
            sleep(RU_REACH_AGAIN_S)
            seen = look(target, deadline)
        out[ru_reach_key(target)] = seen
    return out


def collect_ssh_relay() -> dict:
    """The relay on entry: the port the bot hands out (SSH_ENTRY_PORT from
    its .env, that key only) and the container's state. ``state`` is the
    docker status, ``missing`` for no such container, None when docker
    could not be asked."""
    port = _read_env_value(BOT_ENV, 'SSH_ENTRY_PORT')
    if not port:
        return {'port': None, 'state': None}
    rc, so, se = _run(['docker', 'inspect', '-f', '{{.State.Status}}', SSH_RELAY], 10)
    if rc == 0 and so.strip():
        state = so.strip()
    elif 'no such' in (se or '').lower():
        state = 'missing'
    else:
        state = None
    return {'port': port, 'state': state}


_SS_PROC = re.compile(r'\("([^"]+)",pid=(\d+),fd=\d+\)')


def parse_tunnel_listeners(ss_text) -> Dict[int, Dict[int, int]]:
    """``ss -Hltnp`` → ``{pid: {port: accept queue}}`` for the loopback
    listeners an sshd process holds: the ports a reverse tunnel forwards
    (``-R 127.0.0.1:<port>:…``). On a LISTEN line Recv-Q is the number of
    connections waiting to be accepted. Pure."""
    out: Dict[int, Dict[int, int]] = {}
    for line in (ss_text or '').splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] != 'LISTEN' or not parts[1].isdigit():
            continue
        host, _, port = parts[3].rpartition(':')
        if not port.isdigit() or not (host.startswith('127.') or host == '[::1]'):
            continue
        for name, pid in _SS_PROC.findall(' '.join(parts[5:])):
            if name in TUNNEL_PROCS:
                out.setdefault(int(pid), {})[int(port)] = int(parts[1])
    return out


def parse_nofile_soft(limits_text) -> Optional[int]:
    """The soft «Max open files» of ``/proc/<pid>/limits``; None for
    unlimited or a text without the line. Pure."""
    for line in (limits_text or '').splitlines():
        if line.startswith('Max open files'):
            fields = line[len('Max open files'):].split()
            return int(fields[0]) if fields and fields[0].isdigit() else None
    return None


def collect_entry_tunnels(sleep=time.sleep, proc: str = '/proc') -> Optional[List[dict]]:
    """The reverse tunnels that end on entry: every sshd process holding a
    loopback listener, with its open files, its soft limit and each port's
    accept queue, read twice TUNNEL_QUEUE_GAP_S apart. ``[]``: no tunnel on
    this host. None: ss could not be asked (the keys stay as they were). A
    session that ended between the reads is left out: its successor is new."""
    samples = []
    for i in range(2):
        if i:
            sleep(TUNNEL_QUEUE_GAP_S)
        rc, so, _se = _run(['ss', '-Hltnp'], 10)
        if rc != 0:
            return None
        samples.append(parse_tunnel_listeners(so))
    first, second = samples
    out = []
    for pid in sorted(set(first) & set(second)):
        try:
            fds = len(os.listdir(f'{proc}/{pid}/fd'))
            with open(f'{proc}/{pid}/limits') as fh:
                limit = parse_nofile_soft(fh.read())
        except OSError:
            continue
        ports = sorted(set(first[pid]) & set(second[pid]))
        out.append({'pid': pid, 'fds': fds, 'limit': limit,
                    'listeners': [{'port': port, 'queue': [first[pid][port], second[pid][port]]}
                                  for port in ports]})
    return out


def parse_udp_listeners(ss_text) -> Dict[str, List[Tuple[str, int]]]:
    """``ss -Hulnp`` → ``{port: [(process, pid), …]}`` for the UDP sockets a
    REDIRECT can deliver to. REDIRECT rewrites the destination to the address
    of the interface the packet came in on, so a socket bound to loopback
    only never gets it. A socket ss shows without its process has ``[]``.
    Pure."""
    out: Dict[str, List[Tuple[str, int]]] = {}
    for line in (ss_text or '').splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0] != 'UNCONN' or not parts[1].isdigit():
            continue
        host, _, port = parts[3].rpartition(':')
        if not port.isdigit() or host.startswith(('127.', '[::1]')):
            continue
        procs = out.setdefault(port, [])
        procs.extend((name, int(pid)) for name, pid in _SS_PROC.findall(' '.join(parts[5:])))
    return out


_WSTUNNEL_UDP = re.compile(
    r'udp://(?:(?:\[[^\]]*\]|[^:/?\[\]]+):)?(\d+):(?:\[[^\]]*\]|[^:/?\[\]]+):(\d+)(?:[?/].*)?')


def parse_wstunnel_udp(argv) -> Dict[str, str]:
    """wstunnel's argv → ``{local port: remote port}`` of its UDP forwards:
    ``-L udp://[BIND:]PORT:HOST:PORT[?timeout_sec=N]`` (also ``-L=…``,
    ``-Ludp://…``, ``--local-to-remote``). The remote end is dialled by
    wstunnel's server: on exit, through the tunnel. Pure."""
    args = [str(a) for a in argv or ()]
    specs = []
    for i, arg in enumerate(args):
        if arg in ('-L', '--local-to-remote'):
            specs.append(args[i + 1] if i + 1 < len(args) else '')
        elif arg.startswith('--local-to-remote='):
            specs.append(arg.split('=', 1)[1])
        elif arg.startswith('-L') and not arg.startswith('--'):
            specs.append(arg[2:].lstrip('='))
    out: Dict[str, str] = {}
    for spec in specs:
        m = _WSTUNNEL_UDP.fullmatch(spec)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def collect_udp_relays(ports, proc: str = '/proc') -> Optional[Dict[str, Optional[str]]]:
    """Who takes the UDP that entry's REDIRECT rules send to ``ports``:
    ``{port: exit port}`` where a relay (UDP_RELAY_PROCS) listens and its
    argv says where that port goes; ``{port: None}`` for a listener that does
    not say (another program, an argv that could not be read). A port nobody
    listens on is left out. None: ss could not be asked. Only the forwards
    are taken from the argv, nothing else of it is kept."""
    ports = sorted({str(p) for p in ports or ()})
    if not ports:
        return {}
    rc, so, _se = _run(['ss', '-Hulnp'], 10)
    if rc != 0:
        return None
    listeners = parse_udp_listeners(so)
    out: Dict[str, Optional[str]] = {}
    for port in ports:
        if port not in listeners:
            continue
        target = None
        for name, pid in listeners[port]:
            if name not in UDP_RELAY_PROCS:
                continue
            try:
                with open(f'{proc}/{pid}/cmdline', 'rb') as fh:
                    argv = fh.read().decode('utf-8', 'replace').split('\0')
            except OSError:
                continue
            target = parse_wstunnel_udp(argv).get(port)
            if target:
                break
        out[port] = target
    return out


def layer_c_script(sni: str, front: Optional[dict] = None, mirror: Optional[dict] = None) -> str:
    """What runs on exit: the helpers, then REMOTE_C. The env's ``exit_front``
    has it look at the front the way the app comes, ``exit_mirror`` at the
    certificate of the users' address exit serves."""
    return (GUARD_HELPERS + f'\nFRONT_LOOK = {front!r}\nMIRROR_LOOK = {mirror!r}\n'
            + REMOTE_C % {'sni': sni})


def collect_layer_c(sni: str, front: Optional[dict] = None, mirror: Optional[dict] = None) -> dict:
    """Exit host in ONE ssh round-trip: the remote python script prints JSON."""
    rc, so, se = _run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                       EXIT_SSH_HOST, 'python3', '-'], TIMEOUT_C,
                      stdin=layer_c_script(sni, front, mirror))
    data = parse_exit_json(so)
    if not data['ok']:
        data['error'] = f"{data['error']} (ssh rc={rc}: {se.strip()[:160]})"
    data['cert_record_len'] = parse_cert_record_len(data.get('cert_lines'))
    return data


def collect_all(sni: str) -> dict:
    """The three layers, the fresh hy2 session (run beside them, kept in
    layer B: it is made on entry) and the names from the .env (``env``)."""
    env = collect_env()
    with ThreadPoolExecutor(max_workers=4) as pool:
        fa = pool.submit(collect_layer_a)
        fb = pool.submit(collect_layer_b, env)
        fc = pool.submit(collect_layer_c, sni, env.get('exit_front'), env.get('exit_mirror'))
        ff = pool.submit(collect_hy2_fresh)
        fr = pool.submit(collect_ru_reach, env.get('ru_reach') if env.get('ok') else [])
        layers = {'env': env}
        for name, fut in (('a', fa), ('b', fb), ('c', fc)):
            try:
                layers[name] = fut.result()
            except Exception as e:                # noqa: BLE001 - a layer must never take the run down
                layers[name] = {'ok': False, 'error': f'collector crashed: {e!r}'}
        try:
            layers['b']['hy2_fresh'] = ff.result()
        except Exception as e:                    # noqa: BLE001 - not looked, never "fine"
            layers['b']['hy2_fresh'] = {'ok': None, 'error': f'проверка упала: {e!r}'[:200]}
        try:
            layers['b']['ru_reach'] = fr.result()
        except Exception:                         # noqa: BLE001 - not looked, never "fine"
            layers['b']['ru_reach'] = None
    return layers


# ---------------------------------------------------------------------------
# Assessment (pure)
# ---------------------------------------------------------------------------

def probed_tags(probes) -> List[str]:
    """PROBED + the optional tags that actually have rows in the window.

    hy2t is probed only on deployments with HY2T_PORT set, and this
    script has no access to the bot's config — so the rows decide: layer
    A emits a tag only if outbound_health has rows for it in the last
    PROBE_WINDOW_H hours. No rows → hy2t is judged from layer C alone,
    exactly as before the :18085 inbound existed. Never hardcoded, so a
    deployment without turbo does not get a phantom UNKNOWN probe."""
    out = list(PROBED)
    for tag in PROBED_OPTIONAL:
        if ((probes or {}).get(tag) or {}).get('rows'):
            out.append(tag)
    return out


def _is_alive(row) -> bool:
    """LIVENESS RULE on one [ts, status, latency_ms] row."""
    return (len(row) > 2 and row[2] is not None) or (len(row) > 1 and row[1] == 'ok')


def _latest_run(rows, now: datetime) -> list:
    """The newest run's rows: newest-first rows within RUN_SPAN_MIN of the
    first one (HealthChecker writes a tag's 10 rows within milliseconds;
    runs are 15 min apart). Empty if the newest ts is unparsable."""
    if not rows or not rows[0]:
        return []
    head = _minutes_since(rows[0][0], now)
    if head == float('inf'):
        return []
    latest = []
    for r in rows:
        if not r or _minutes_since(r[0], now) - head > RUN_SPAN_MIN:
            break
        latest.append(r)
    return latest


def _probe_verdict(tag: str, probes: dict, now: datetime) -> dict:
    """State + evidence for one probed protocol from its recent rows.

    ``degraded_reason`` ∈ {probe_rate, dark_run} tells the suspect builder
    WHY (the rate over 3 runs is below half of normal / the newest full
    run had not a single ok)."""
    entry = (probes or {}).get(tag) or {}
    rows = entry.get('rows') or []
    last_alive = entry.get('last_alive')
    if not rows:
        return {'state': 'UNKNOWN', 'evidence': [f'пробы: нет строк за {PROBE_WINDOW_H}ч'],
                'down_for': None, 'ok_rate': None}
    newest_min = _minutes_since(rows[0][0], now) if rows[0] else float('inf')
    if newest_min > PROBE_STALE_MIN:
        # Other tags may still be written (the global pipeline check passed);
        # THIS tag's rows are too old to say anything about now.
        return {'state': 'UNKNOWN',
                'evidence': [f'пробы по {tag} не пишутся: последняя строка {_humanize(newest_min)} назад '
                             f'(порог {PROBE_STALE_MIN} мин) — вердикт по старым строкам не строится'],
                'down_for': None, 'ok_rate': None}
    alive = [r for r in rows if _is_alive(r)]
    ok = [r for r in rows if len(r) > 1 and r[1] == 'ok']
    sample = f'{len(rows)} строк за {PROBE_WINDOW_H}ч, последняя {_humanize(newest_min)} назад'
    if not alive:
        down_for = _humanize(_minutes_since(last_alive, now)) if last_alive else '—'
        ev = [f'пробы: 0/{len(rows)} живых ({sample}) — туннель не устанавливается',
              f'последний живой ответ: {last_alive or "нет в истории"}']
        if len(rows) < PROBE_DOMAINS:
            ev.append('тонкая выборка (< 1 полного прогона) — перепроверь через 15 мин')
        return {'state': 'DOWN', 'evidence': ev, 'down_for': down_for, 'ok_rate': '0/%d' % len(rows)}
    latest = _latest_run(rows, now)
    l_alive = sum(1 for r in latest if _is_alive(r))
    l_ok = sum(1 for r in latest if len(r) > 1 and r[1] == 'ok')
    run_line = f'последний прогон: ok {l_ok}/{len(latest)}, живых {l_alive}/{len(latest)}'
    rate = len(ok) / len(rows)
    ok_rate = f'{len(ok)}/{len(rows)}'
    if len(rows) >= DEGRADED_MIN_SAMPLES and rate < DEGRADED_BELOW:
        return {'state': 'DEGRADED', 'degraded_reason': 'probe_rate',
                'evidence': [f'пробы: ok {ok_rate} ({rate:.0%}; {probe_rules.degraded_threshold_text()}) — '
                             f'туннель жив ({len(alive)} с задержкой), но сайты не проходят; {run_line}; {sample}'],
                'down_for': None, 'ok_rate': ok_rate}
    if len(latest) >= PROBE_DOMAINS and l_ok == 0:
        # The 3-run window still looks fine, but the newest full run has
        # not a single ok (probe_rules.last_run_dark, the early sign
        # /protocols shows as "последний прогон без единого ответа"): an
        # outage that started within the last 45 min looks exactly like
        # this. Never "OK".
        how = ('туннель не установился ни разу' if l_alive == 0
               else f'туннель жив ({l_alive} с задержкой), но ни один сайт не прошёл')
        return {'state': 'DEGRADED', 'degraded_reason': 'dark_run',
                'evidence': [f'пробы: ok {ok_rate} за {PROBE_RUNS} прогона, но {run_line} — {how}; '
                             f'DOWN объявляется после {PROBE_RUNS} тёмных прогонов подряд, перепроверь через 15 мин; {sample}'],
                'down_for': None, 'ok_rate': ok_rate}
    return {'state': 'OK',
            'evidence': [f'пробы: ok {ok_rate}, живых {len(alive)}/{len(rows)}; {run_line}; {sample}'],
            'down_for': None, 'ok_rate': ok_rate}


def _audit_flags(audit: dict) -> dict:
    """Flags from verify_panel_client_fields.py output (rc 0/1/2, lines).

    ``broken_inbounds`` = inbound tags named on problem lines ("<tag> (id=N,
    proto): email has empty 'flow'" / "... must NOT carry 'flow'"), so a
    BROKEN audit can be pinned to the protocol it actually breaks."""
    audit = audit or {}
    lines = [str(x) for x in audit.get('lines') or []]
    text = '\n'.join(lines)
    rc = audit.get('rc')
    broken = set()
    if rc == 1:
        for ln in lines:
            if 'has empty' in ln or 'must NOT carry' in ln:
                m = re.search(r'\b(inbound-\d+)\b', ln)
                if m:
                    broken.add(m.group(1))
    if rc is None:
        fallback = 'аудит не запускался' + (f' ({audit["error"][:120]})' if audit.get('error') else '')
    else:
        fallback = f'rc={rc}'
    return {
        'rc': rc,
        'flow_missing': rc == 1 and "empty 'flow'" in text,
        'password_missing': rc == 1 and "empty 'password'" in text,
        'broken_inbounds': broken,
        'summary': next((ln for ln in lines if ln.startswith(('BROKEN', 'OK', 'CANNOT'))),
                        lines[0] if lines else fallback),
    }


def entry_udp_gaps(tag: str, b: dict) -> Optional[List[dict]]:
    """Where entry's NAT does not carry ``tag``'s UDP ports (ENTRY_DNAT_FOR)
    on to hysteria on exit. ``[]``: every port is carried. None: not judged,
    the ports go to REDIRECT rules but who listens behind them is unknown (ss
    failed). Two forms carry a port (docs/insights/64):

    * a DNAT straight to exit's port, the form until 2026-11-19;
    * a REDIRECT to a local port where a relay listens and forwards to that
      exit port (``udp_relays``): wstunnel through the reverse tunnel since
      2026-11-19. A listener that does not say where it forwards is taken as
      carrying the port.

    A gap is ``{'dport', 'port', 'why'}``: why ``none``, no rule for the port
    at all; ``deaf``, a REDIRECT to ``via`` where nobody listens; ``elsewhere``,
    the relay on ``via`` forwards to exit's ``to``. Pure."""
    rules = b.get('nat_prerouting')
    dnat = parse_dnat_rules(rules)
    redirect = parse_redirect_rules(rules)
    relays = b.get('udp_relays')
    gaps: List[dict] = []
    unknown = False
    for dport, port in ENTRY_DNAT_FOR[tag]:
        if (dport, port) in dnat:
            continue
        vias = sorted(local for d, local in redirect if d == dport)
        if not vias:
            gaps.append({'dport': dport, 'port': port, 'why': 'none'})
        elif not isinstance(relays, dict):
            unknown = True
        elif not any(via in relays and relays[via] in (None, port) for via in vias):
            via = vias[0]
            if via in relays:
                gaps.append({'dport': dport, 'port': port, 'why': 'elsewhere',
                             'via': via, 'to': relays[via]})
            else:
                gaps.append({'dport': dport, 'port': port, 'why': 'deaf', 'via': via})
    return None if unknown and not gaps else gaps


def udp_gap_text(gaps: List[dict]) -> str:
    """``entry_udp_gaps`` in words, one phrase per REDIRECT target."""
    parts = []
    none = [f"{g['dport']}→:{g['port']}" for g in gaps if g['why'] == 'none']
    if none:
        parts.append(('нет правила ' if len(none) == 1 else 'нет правил ') + ', '.join(none))
    groups: Dict[tuple, List[str]] = {}
    for g in gaps:
        if g['why'] != 'none':
            groups.setdefault((g['why'], g['via'], g.get('to'), g['port']), []).append(g['dport'])
    for (why, via, to, port), dports in groups.items():
        head = f"REDIRECT {', '.join(dports)} → :{via}"
        if why == 'deaf':
            parts.append(f'{head}, но на :{via} никто не слушает')
        else:
            parts.append(f'{head}, а ретранслятор на :{via} ведёт на exit :{to}, не на :{port}')
    return '; '.join(parts)


def udp_gap_next(gaps: List[dict]) -> str:
    """What to look at on entry for these gaps."""
    cmd = "iptables -t nat -S PREROUTING | grep -E '8400|8402|dport 443'"
    vias = sorted({g['via'] for g in gaps if g.get('via')})
    if vias:
        cmd += (f"; ss -Hulnp | grep -E ':({'|'.join(vias)}) '; "
                "docker ps -a --filter name=nekovpn-hy2wst")
    return cmd + '  # docs/insights/64 (через туннель), 59 (DNAT через DE)'


def _hy2_suspects(tag: str, b: dict, c: dict, exit_hop: set) -> List[dict]:
    """Shared Hysteria diagnosis for hy2 and hy2t (both probe-driven when
    rows exist; hy2t falls back to layer C only when it has none)."""
    out = []
    unit = HYSTERIA_UNIT[tag]
    svc = (c.get('services') or {}).get(unit)
    if b.get('ok'):          # only judge NAT when iptables actually answered
        gaps = entry_udp_gaps(tag, b)
        if gaps:
            out.append({'rank': 10, 'protocol': tag,
                        'title': f'entry UDP path broken — {udp_gap_text(gaps)}',
                        'next': udp_gap_next(gaps)})
    if c.get('ok') and svc and svc != 'active':
        out.append({'rank': 5, 'protocol': tag,
                    'title': f'daemon down — {unit} на exit: {svc}',
                    'next': f"ssh exit-node 'systemctl status {unit} --no-pager; "
                            f"journalctl -u {unit} -n 40 --no-pager'"})
    if c.get('ok') and c.get('nat_prerouting'):    # [] = iptables did not answer, not "no rules"
        missing = [f'{d}→:{p}' for d, p in EXIT_HOP_FOR[tag] if (d, p) not in exit_hop]
        if missing:
            out.append({'rank': 30, 'protocol': tag,
                        'title': f'hop rules gone — нет REDIRECT {", ".join(missing)} на exit '
                                 '(основной порт работает, порт-хоп нет)',
                        'next': "ssh exit-node \"iptables -t nat -S PREROUTING | grep -E '8400|8402'\""})
    return out


def _hy2_cert_suspects(tag: str, fresh: Optional[dict], by_key: Dict[str, dict]) -> List[dict]:
    """hy2's suspects from §78's findings: a certificate hysteria serves for
    the wrong name, or expired (and acme.sh's shared files behind it), and,
    without such a finding, new sessions that fail while old ones live."""
    out = []
    cert = by_key.get(f'exit_tls:{HYSTERIA_UNIT[tag]}')
    if cert and cert.get('severity') == 'critical':
        out.append({'rank': 3, 'protocol': tag, 'title': cert['title'], 'next': cert['next']})
        acme = by_key.get('acme_paths')
        if acme:
            out.append({'rank': 6, 'protocol': tag, 'title': acme['title'], 'next': acme['next']})
    elif tag == 'hy2' and (fresh or {}).get('ok') is False:
        out.append({'rank': 4, 'protocol': tag,
                    'title': (f'новые сессии hy2 не устанавливаются ({fresh_failure(fresh)}), а старые '
                              'живут — сертификат hysteria (имя, срок), его sniGuard, hy2-auth-relay'),
                    'next': HY2_FRESH_NEXT})
    return out


# ---------------------------------------------------------------------------
# Exit guard (AGENTS.md §52): what a tunnel user can reach on exit itself.
# Pure functions over layer C's ``guard`` facts (GUARD_HELPERS collects them).
# ---------------------------------------------------------------------------

# xray's freedom checks the address it actually dials against a built-in
# default rule (Xray-core PR #5947, first released in v26.4.15) — for traffic
# from these inbound protocols only; configured finalRules come first.
XRAY_DEFAULT_RULE_SINCE = (26, 4, 15)
XRAY_DEFAULT_RULE_INBOUNDS = ('vless', 'vmess', 'trojan', 'hysteria', 'wireguard')
FREEDOM_PROTOCOLS = ('freedom', 'direct')
HY2_UNITS = ('hysteria', 'hysteria-turbo')
# hysteria runs on the HOST (root, no default block for private addresses):
# its ACL is all that keeps a hy2 user off the host's loopback (Caddy admin
# :2019, hysteria's stats APIs) and the docker bridge (the panel container).
HY2_LOOPBACK_TARGETS = ('127.0.0.1', '::1')
HY2_PRIVATE_TARGETS = ('10.0.0.1', '100.64.0.1', '169.254.169.254', '172.16.0.1',
                       '172.20.0.2', '192.168.0.1', 'fc00::1', 'fe80::1')
GUARD_KEYS_XRAY = ('xray_api_exposed', 'xray_api_polling')
# The hy2 auth relay (AGENTS.md §56): while it is down, a hysteria that asks
# it refuses every new hy2 connection.
RELAY_UNIT = 'hy2-auth-relay'
# The server-first front on exit (§81): NekoVPN's way past entry.
FRONT_UNIT = 'server-first-front'
EXIT_FRONT_KEY = 'exit_front'
MIRROR_UNIT = 'caddy'
MIRROR_KEY = 'exit_tls:sub'
_UNIT_NAME = re.compile(r'[a-z][a-z0-9-]{0,31}')     # scripts/unit_agent.py NAME_RE
# The users the panel has on and the running xray does not let in (§87).
USERS_KEY = 'exit_users:lost'
USER_SYNC_KEY = 'exit_users:sync'
USER_SYNC_MAX_AGE_S = 300    # it looks every minute
USERS_LOST_MIN_S = 180       # it brings a user back within about a minute
RESTART_XRAY = ('docker exec -e PYTHONPATH=/app vpn-bot python3 -c "import asyncio; from bot.config import Settings; '
                'from bot.services.xui_service import XUIService; x=XUIService(Settings()); '
                'print(asyncio.run(x.api.restart_xray()))"')
USERS_WHO = "Кто это: ssh exit-node 'nekovpn-user-sync status --names'"
RELAY_KEY = 'hy2_relay'
UNIT_RUNNING = ('active', 'activating', 'reloading', 'deactivating')
HY2_ACL_NEXT = ('AGENTS.md §52: в {config} блок acl: inline: с reject(127.0.0.0/8), reject(::1/128) '
                'и частными сетями, затем systemctl restart {unit}')


def parse_xray_version(text) -> Optional[Tuple[int, int, int]]:
    m = re.search(r'Xray (\d+)\.(\d+)\.(\d+)', str(text or ''))
    return tuple(int(x) for x in m.groups()) if m else None


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value]
    return [x.strip() for x in str(value).split(',') if x.strip()]


def port_spec_has(spec, port: int) -> bool:
    """xray's port syntax: 53 / "53" / "1000-2000" / "53,443,1000-2000"."""
    for part in _as_list(spec):
        lo, sep, hi = part.partition('-')
        try:
            if sep:
                if int(lo) <= port <= int(hi):
                    return True
            elif int(part) == port:
                return True
        except ValueError:
            continue
    return False


def _network_has_tcp(spec) -> bool:
    return spec is None or 'tcp' in [x.lower() for x in _as_list(spec)]


def _ip_entry_covers(entry: str, ip: str, unknown: bool) -> bool:
    """Does one routing / final-rule ``ip`` entry cover ``ip``? ``unknown`` is
    the answer for entries this script cannot evaluate (ext:…, geoip:xx): the
    caller picks the side that cannot hide an exposure."""
    entry = str(entry).strip().lower()
    if entry == 'geoip:private':
        return True
    if entry.startswith(('geoip:', 'ext:', 'ext-ip:')):
        return unknown
    try:
        net = ipaddress.ip_network(entry, strict=False)
    except ValueError:
        return unknown
    target = ipaddress.ip_address(ip)
    return target.version == net.version and target in net


def _host_port(listen) -> Tuple[Optional[str], Optional[int]]:
    """'127.0.0.1:11111' / '[::1]:62789' → (host, port)."""
    host, _, port = str(listen or '').rpartition(':')
    try:
        return host.strip('[]') or None, int(port)
    except ValueError:
        return None, None


def _is_loopback_listen(listen) -> bool:
    host = str(listen or '').strip('[]').lower()
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _freedom_guarded(ob: dict, inbound_proto: str, port: int, version) -> Tuple[bool, str]:
    """Does this freedom outbound refuse a dial to 127.0.0.1:``port`` for
    traffic from an ``inbound_proto`` inbound? Configured finalRules first,
    then xray's default rule."""
    rules = ob.get('finalRules')
    if isinstance(rules, str):
        return False, f'finalRules не читаются ({rules[:60]})'
    for fr in rules or []:
        if not isinstance(fr, dict):
            continue
        if not _network_has_tcp(fr.get('network')):
            continue
        if fr.get('port') not in (None, '') and not port_spec_has(fr['port'], port):
            continue
        action = str(fr.get('action') or '').lower()
        ips = _as_list(fr.get('ip'))
        # an allow we cannot read may cover loopback; a block we cannot read
        # is not credited
        if ips and not any(_ip_entry_covers(x, '127.0.0.1', unknown=(action == 'allow'))
                           for x in ips):
            continue
        if action == 'allow':
            return False, 'finalRules: allow перед встроенным правилом'
        if action == 'block':
            return True, 'finalRules: block'
    if version < XRAY_DEFAULT_RULE_SINCE:
        return False, 'xray {} старше 26.4.15 (нет встроенного правила)'.format(
            '.'.join(str(x) for x in version))
    proto = str(inbound_proto or '').lower()
    if proto not in XRAY_DEFAULT_RULE_INBOUNDS and not proto.startswith('shadowsocks'):
        return False, f'у {proto or "?"}-инбаунда нет встроенного правила'
    return True, 'встроенное правило'


def _reachable_outbounds(view: dict, inbound_tag: str, port: int) -> List[str]:
    """Outbound tags where a user's TCP request (from ``inbound_tag``, to a
    name of the user's choice, at ``port``) can end. A rule with conditions
    beyond inbound/port/network may or may not match — the user picks — so
    its outbound is reachable and the walk goes on; the first rule without
    them decides; nothing decisive → the first outbound (xray's default)."""
    outbounds = view.get('outbounds') or []
    balancers = {b.get('tag'): _as_list(b.get('selector')) for b in view.get('balancers') or []}
    reachable: List[str] = []

    def targets(rule):
        if rule.get('balancerTag'):
            prefixes = balancers.get(rule['balancerTag'])
            if prefixes is None:
                return [o.get('tag') for o in outbounds]
            return [o.get('tag') for o in outbounds
                    if any(str(o.get('tag') or '').startswith(p) for p in prefixes)]
        return [rule.get('outboundTag')]

    for rule in view.get('rules') or []:
        if 'inboundTag' in rule and inbound_tag not in _as_list(rule['inboundTag']):
            continue
        if 'port' in rule and not port_spec_has(rule['port'], port):
            continue
        if 'network' in rule and not _network_has_tcp(rule['network']):
            continue
        reachable.extend(targets(rule))
        if not rule.get('other') and 'ip' not in rule:
            return reachable
    if outbounds:
        reachable.append(outbounds[0].get('tag'))
    return reachable


def _inbound_port(ib: dict) -> Optional[int]:
    port = ib.get('port')
    if isinstance(port, int):
        return port
    return int(port) if isinstance(port, str) and port.isdigit() else None


def _local_service_ports(view: dict) -> Dict[int, str]:
    """{port: what} for the xray services on the container's loopback."""
    ports: Dict[int, str] = {}
    api = view.get('api') or {}
    if api.get('listen'):
        host, port = _host_port(api['listen'])
        if port:
            ports[port] = 'API'
    for tag in _api_inbound_tags(view):
        for ib in view.get('inbounds') or []:
            if ib.get('tag') == tag and _inbound_port(ib):
                ports[_inbound_port(ib)] = 'API'
    met = view.get('metrics') or {}
    if met.get('listen'):
        host, port = _host_port(met['listen'])
        if port and _is_loopback_listen(host):
            ports.setdefault(port, 'metrics')
    return ports


def _api_inbound_tags(view: dict) -> List[str]:
    """The inbounds the panel polls the API through: those a rule sends to
    the api outbound, and one tagged like it (3x-ui's ``api``) even when no
    rule does — then nothing serves its polling."""
    api_tag = (view.get('api') or {}).get('tag')
    tags: List[str] = []
    for rule in view.get('rules') or []:
        if api_tag and rule.get('outboundTag') == api_tag:
            tags.extend(_as_list(rule.get('inboundTag')))
    if api_tag and api_tag not in tags and any(
            ib.get('tag') == api_tag for ib in view.get('inbounds') or []):
        tags.append(api_tag)
    return tags


def xray_guard_verdict(view: dict, version) -> dict:
    """``exposed``: [(inbound, protocol, port, service, outbound, why)] —
    user inbounds whose traffic can dial a local xray service through a
    freedom that does not refuse loopback. ``polling``: the rule that takes
    the panel's own API traffic away from the api outbound (None = fine)."""
    out = {'exposed': [], 'polling': None, 'ports': _local_service_ports(view)}
    by_tag = {o.get('tag'): o for o in view.get('outbounds') or []}
    api_inbounds = set(_api_inbound_tags(view))
    for ib in view.get('inbounds') or []:
        tag = ib.get('tag')
        if not tag or tag in api_inbounds or _is_loopback_listen(ib.get('listen')):
            continue
        if str(ib.get('protocol') or '').lower() in ('dokodemo-door', 'tunnel'):
            continue                           # its client cannot pick the destination
        for port, what in sorted(out['ports'].items()):
            for ob_tag in _reachable_outbounds(view, tag, port):
                ob = by_tag.get(ob_tag) or {}
                proto = str(ob.get('protocol') or '').lower()
                if proto == 'loopback':
                    why = 'loopback-аутбаунд (трафик заходит в роутинг заново)'
                elif proto in FREEDOM_PROTOCOLS:
                    guarded, why = _freedom_guarded(ob, ib.get('protocol'), port, version)
                    if guarded:
                        continue
                else:
                    continue
                out['exposed'].append((tag, ib.get('protocol'), port, what, ob_tag, why))
                break
    api_tag = (view.get('api') or {}).get('tag')
    if api_inbounds and not (view.get('api') or {}).get('listen'):
        for tag in sorted(api_inbounds):
            port = next((_inbound_port(ib) for ib in view.get('inbounds') or []
                         if ib.get('tag') == tag), None)
            if not port:
                continue
            decided = None
            for i, rule in enumerate(view.get('rules') or []):
                if 'inboundTag' in rule and tag not in _as_list(rule['inboundTag']):
                    continue
                if 'port' in rule and not port_spec_has(rule['port'], port):
                    continue
                if 'network' in rule and not _network_has_tcp(rule['network']):
                    continue
                if rule.get('other'):
                    continue            # domain/user/source…: not this request, or not knowable
                if 'ip' in rule and not any(_ip_entry_covers(x, '127.0.0.1', unknown=False)
                                            for x in _as_list(rule['ip'])):
                    continue
                decided = (i, rule.get('outboundTag') or rule.get('balancerTag'))
                break
            if decided is None:
                outs = view.get('outbounds') or []
                decided = (None, outs[0].get('tag') if outs else None)
            if decided[1] != api_tag:
                out['polling'] = decided
                break
    return out


_HY_RULE = re.compile(r'([A-Za-z_][\w-]*)\s*\(([^()]*)\)')


def parse_hysteria_acl(info) -> Tuple[Optional[List[Tuple[str, str, str]]], Optional[str]]:
    """The ACL rules [(outbound, address, proto/port)] in order, or (None,
    why) when they could not be read. No acl → []: everything goes out."""
    if not isinstance(info, dict) or info.get('error') or info.get('missing'):
        info = info if isinstance(info, dict) else {}
        return None, str(info.get('error') or info.get('missing') or 'нет данных')[:160]
    texts: List[str] = []
    if 'acl_json' in info:
        acl = info['acl_json']
        if isinstance(acl, dict):
            inline = acl.get('inline') or []
            texts.extend(str(x) for x in (inline if isinstance(inline, list) else [inline]))
        elif acl is not None:
            return None, f'acl не объект: {str(acl)[:80]}'
    elif 'acl_lines' in info:
        texts.extend(str(line).split('#', 1)[0] for line in info.get('acl_lines') or [])
    else:
        return None, 'нет данных об acl'
    if info.get('acl_file'):
        if info.get('acl_file_error') or not isinstance(info.get('acl_file_lines'), list):
            return None, f"файл ACL {info['acl_file']}: {info.get('acl_file_error') or 'не прочитан'}"
        texts.extend(str(line).split('#', 1)[0] for line in info['acl_file_lines'])
    rules = []
    for text in texts:
        for m in _HY_RULE.finditer(text):
            args = [a.strip().strip('"\'').lower() for a in m.group(2).split(',')]
            rules.append((m.group(1).lower(), args[0] if args else '',
                          args[1] if len(args) > 1 else ''))
    return rules, None


def _hy_addr_matches(addr: str, ip: str) -> bool:
    if addr in ('all', '*'):
        return True
    try:
        net = ipaddress.ip_network(addr, strict=False)
    except ValueError:
        return False                       # names, wildcards, suffix:, geoip:, geosite:
    target = ipaddress.ip_address(ip)
    return target.version == net.version and target in net


def _hy_tcp_scope(protoport: str) -> str:
    """How much of TCP a rule's protocol/port part covers: all, some, none."""
    if protoport in ('', '*', '*/*', 'tcp', 'tcp/*'):
        return 'all'
    proto = protoport.partition('/')[0]
    return 'none' if proto == 'udp' else 'some'


def hysteria_uncovered(rules, targets) -> List[str]:
    """The ``targets`` a hy2 user still reaches over TCP: the first rule that
    covers all of TCP decides; an earlier non-reject for some ports leaves
    those ports open; nothing decisive → the default outbound (direct)."""
    out = []
    for ip in targets:
        decided = None
        for outbound, addr, protoport in rules:
            if not _hy_addr_matches(addr, ip):
                continue
            scope = _hy_tcp_scope(protoport)
            if scope == 'none':
                continue
            if scope == 'all':
                decided = outbound == 'reject'
                break
            if outbound != 'reject':
                decided = False
                break
        if decided is not True:
            out.append(ip)
    return out


def _relay_verdict(services: dict, hysteria: dict):
    """The hy2 auth relay (AGENTS.md §56): a critical finding when a running
    hysteria asks it and it is not active; ``'unread'`` when that cannot be
    told (a hysteria config or a unit state not read); None otherwise."""
    asking, unread = [], False
    for unit in HY2_UNITS:
        state = services.get(unit)
        if state in ('inactive', 'failed'):
            continue                           # a stopped hysteria asks nobody
        asks = (hysteria.get(unit) or {}).get('auth_relay')
        if state not in UNIT_RUNNING or not isinstance(asks, bool):
            unread = True
        elif asks:
            asking.append(unit)
    state = services.get(RELAY_UNIT)
    if state == 'active':
        return None
    if asking and state in ('inactive', 'failed', 'activating'):
        # activating: a Type=simple service is "active" once forked, so this
        # is its restart loop
        return {'key': RELAY_KEY, 'severity': 'critical', 'layer': 'c',
                'title': (f'{RELAY_UNIT} на exit: {state} — {", ".join(asking)} '
                          'спрашивают его: новые hy2-подключения отклоняются'),
                'next': f"ssh exit-node 'systemctl status {RELAY_UNIT} --no-pager; "
                        f"journalctl -u {RELAY_UNIT} -n 30 --no-pager'"}
    if asking or unread:
        return 'unread'
    return None


def exit_front_verdict(c: dict, env: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the server-first front on exit
    (``exit_front``, §81), where the bot's .env sends the app to it
    (SF_EXIT_*). Critical, though the app's Cascade moves on to entry's
    front: the users lose their calls and the one way that does not depend
    on entry, and a warn never leaves the dashboard.

    A running service says little: until 2026-12-24 a front with no free
    slot, one listening on entry's ports, or a dead unit behind it all read
    as fine. So layer C goes the app's way too (``front_look``)."""
    front = (env or {}).get('exit_front')
    if not front:
        return [], []
    port, unit = front['port'], front['unit']
    state = (c.get('services') or {}).get(FRONT_UNIT)
    status = (f'systemctl status {FRONT_UNIT} --no-pager; '
              f'journalctl -u {FRONT_UNIT} -n 30 --no-pager')
    if state == 'active':
        look = c.get('front_look')
        look = look if isinstance(look, dict) else {}
        if look.get('state') == 'ok':
            return [], []
        if look.get('state') != 'fail':
            return [], [EXIT_FRONT_KEY]
        what = {
            'connect': f'запущен, но порт {port} не открывается',
            'banner': f'запущен, но на :{port} не здоровается: заняты все места '
                      f'или контейнер {unit} не отвечает',
            'tls': f'здоровается, но TLS через контейнер {unit} не завершается',
            'unit': f'запущен, но контейнера {unit} на exit нет',
        }.get(look.get('at'), 'запущен, но не пропускает')
        why = str(look.get('error') or '')[:120]
        if why:
            what += f' ({why})'
        status = f'nekovpn-unit-agent status; {status}'
    elif state in ('inactive', 'failed', 'activating', 'unknown'):
        what = f'не работает ({state})'
    else:
        return [], [EXIT_FRONT_KEY]
    return [{'key': EXIT_FRONT_KEY, 'severity': 'critical', 'layer': 'c',
             'title': (f'{FRONT_UNIT} на exit {what} — NekoVPN не попадёт на exit мимо entry, '
                       'звонки у него останутся без сервера (§81)'),
             'next': f"ssh exit-node '{status}'"}], []


def user_sync_state(c: dict) -> Optional[str]:
    """scripts/xray_user_sync.py on exit (§87): ``alive``, ``silent`` (its
    last good look is older than USER_SYNC_MAX_AGE_S) or ``absent`` (never
    installed, or taken off with --disable). None: this run did not look."""
    users = c.get('users') or {}
    if not c.get('ok') or 'sync' not in users:
        return None
    sync = users['sync']
    if sync is None:
        return 'absent'
    looked = sync.get('looked_s')
    return 'alive' if looked is not None and looked <= USER_SYNC_MAX_AGE_S else 'silent'


def restart_next(c: dict, note: str = '') -> str:
    """The command that brings back whom the running xray lost, with ``note``
    behind it. Not where a key in the panel would keep xray from starting:
    the restart would then cut off everybody (§87)."""
    unfit = (c.get('users') or {}).get('unfit_keys')
    if unfit:
        return (f'НЕ перезапускать xray: негодных ключей Shadowsocks в панели: {unfit}, с ними он не '
                f"запустится ни для кого. {USERS_WHO}; выдать этим людям ключ заново")
    return RESTART_XRAY + (f'  # {note}' if note else '')


def exit_users_verdict(c: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the users the panel on exit has on and
    the running xray does not let in (§87). Critical when there are any: their
    app shows a working key and does not connect. Those out of Shadowsocks are
    left to the user sync for USERS_LOST_MIN_S while it is alive; the other
    inbounds nobody mends. A user sync that stopped looking is a warn: the
    next edit in the panel would cut somebody off for good."""
    users = c.get('users') or {}
    findings: List[dict] = []
    unjudged: List[str] = []
    state = user_sync_state(c)
    sync = users.get('sync') or {}
    counts = users.get('inbounds')
    if counts is None or any('error' in n for n in counts.values()):
        unjudged.append(USERS_KEY)
    lost = {tag: n for tag, n in sorted((counts or {}).items()) if n.get('lost')}
    if state == 'alive' and (sync.get('lost_s') or 0) < USERS_LOST_MIN_S:
        lost.pop(INBOUND_FOR['stls'], None)
    if lost:
        where = ', '.join(f"{tag}{f' ({PROTOCOL_OF_INBOUND[tag]})' if tag in PROTOCOL_OF_INBOUND else ''} "
                          f"{n['lost']} из {n['on']}" for tag, n in lost.items())
        findings.append({
            'key': USERS_KEY, 'severity': 'critical', 'layer': 'c',
            'title': f'xray на exit не пускает людей, включённых в панели: {where} (§87)',
            'next': restart_next(c, 'перезапуск xray вернёт всех, связь прервётся на пару секунд. '
                                    + USERS_WHO)})
    if state is None:
        unjudged.append(USER_SYNC_KEY)
    elif state == 'silent':
        looked = sync.get('looked_s')
        ago = f'{_humanize(looked / 60)} назад' if looked is not None else 'ни разу'
        why = f": {sync['error']}" if sync.get('error') else ''
        findings.append({
            'key': USER_SYNC_KEY, 'severity': 'warn', 'layer': 'c',
            'title': f'сверка людей на exit не работает, последний раз смотрела {ago}{why} — '
                     'кого правка в панели выкинет из stls, тот не вернётся сам (§87)',
            'next': "ssh exit-node 'systemctl status nekovpn-user-sync.timer --no-pager; "
                    "journalctl -u nekovpn-user-sync -n 20 --no-pager'"})
    return findings, unjudged


def exit_guard(c: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) from layer C's ``guard`` facts. A key this
    run could not look at is ``unjudged``: the bot keeps its alert as it was
    instead of reading the missing finding as "fixed"."""
    guard = c.get('guard')
    all_keys = [f'hy2_acl:{u}' for u in HY2_UNITS] + list(GUARD_KEYS_XRAY) + [RELAY_KEY]
    if not isinstance(guard, dict) or not guard:
        return [], all_keys                    # a collector without the guard
    if guard.get('error'):
        return ([{'key': 'exit_guard_unreadable', 'severity': 'warn', 'layer': 'c',
                  'title': f"проверка доступа из туннеля к exit упала: {str(guard['error'])[:160]}",
                  'next': "ssh exit-node 'systemctl cat hysteria; ss -ltnH'"}], all_keys)
    findings: List[dict] = []
    unjudged: List[str] = []
    blind: List[str] = []
    listen = guard.get('listen_2019')
    caddy = ''
    if isinstance(listen, list) and listen:
        caddy = f"; Caddy admin слушает {', '.join(listen[:3])}"
    services = c.get('services') or {}
    for unit in HY2_UNITS:
        state = services.get(unit)
        if state in ('inactive', 'failed'):
            continue                           # a stopped hysteria serves nobody
        if state not in UNIT_RUNNING:
            unjudged.append(f'hy2_acl:{unit}')
            blind.append(f'{unit}: состояние юнита {str(state)[:60]!r}')
            continue
        info = (guard.get('hysteria') or {}).get(unit)
        rules, err = parse_hysteria_acl(info)
        if rules is None:
            unjudged.append(f'hy2_acl:{unit}')
            blind.append(f'{unit}: {err}')
            continue
        config = (info or {}).get('config') or '/etc/hysteria/config.yaml'
        nxt = HY2_ACL_NEXT.format(config=config, unit=unit)
        lo = hysteria_uncovered(rules, HY2_LOOPBACK_TARGETS)
        if lo:
            what = 'нет ACL' if not rules else f"ACL не закрывает {', '.join(lo)}"
            findings.append({'key': f'hy2_acl:{unit}', 'severity': 'critical', 'layer': 'c',
                             'title': (f'{unit}: {what} — hy2-юзеры достают loopback хоста exit'
                                       f'{caddy}'),
                             'next': nxt})
            continue
        priv = hysteria_uncovered(rules, HY2_PRIVATE_TARGETS)
        if priv:
            findings.append({'key': f'hy2_acl:{unit}', 'severity': 'warn', 'layer': 'c',
                             'title': f"{unit}: ACL не закрывает частные сети ({', '.join(priv)})",
                             'next': nxt})
    relay = _relay_verdict(services, guard.get('hysteria') or {})
    if relay == 'unread':
        unjudged.append(RELAY_KEY)
        blind.append(f'{RELAY_UNIT}: не понять, спрашивает ли его hysteria и жив ли он')
    elif relay:
        findings.append(relay)
    view = guard.get('xray')
    version = parse_xray_version(guard.get('xray_version'))
    if not isinstance(view, dict) or version is None:
        unjudged.extend(GUARD_KEYS_XRAY)
        blind.append('xray: ' + ('нет config.json' if not isinstance(view, dict)
                                 else f"версия не читается ({str(guard.get('xray_version'))[:60]})"))
    else:
        verdict = xray_guard_verdict(view, version)
        block_tag = next((o.get('tag') for o in view.get('outbounds') or []
                          if o.get('protocol') == 'blackhole'), '<blackhole>')
        ports = ','.join(str(p) for p in sorted(verdict['ports'])) or '62789'
        rule = f'{{"type": "field", "port": "{ports}", "outboundTag": "{block_tag}"}}'
        if verdict['exposed']:
            shown = '; '.join(f'{ib} ({proto}) → {ob} → :{port} {what}: {why}'
                              for ib, proto, port, what, ob, why in verdict['exposed'][:3])
            findings.append({'key': 'xray_api_exposed', 'severity': 'critical', 'layer': 'c',
                             'title': f'API xray панели достаётся из туннеля: {shown}',
                             'next': f'в шаблон xray панели сразу ПОСЛЕ api-правила: {rule} '
                                     '(AGENTS.md §52), затем перезапуск xray'})
        if verdict['polling']:
            index, outbound = verdict['polling']
            where = f'правило №{index + 1}' if index is not None else 'нет api-правила, маршрут по умолчанию'
            findings.append({'key': 'xray_api_polling', 'severity': 'critical', 'layer': 'c',
                             'title': (f'опрос API панелью уходит в {outbound} ({where}): '
                                       'учёт трафика стоит'),
                             'next': 'в шаблоне xray панели api-правило (inboundTag api → api) '
                                     'должно быть первым (AGENTS.md §52, §26)'})
    if blind:
        findings.append({'key': 'exit_guard_unreadable', 'severity': 'warn', 'layer': 'c',
                         'title': 'проверка доступа из туннеля к exit не прочитала: ' + '; '.join(blind),
                         'next': "ssh exit-node 'systemctl cat hysteria hysteria-turbo; "
                                 "docker exec 3x-ui /app/bin/xray-linux-amd64 version'"})
    return findings, unjudged


# The servers scripts/setup_ssh_exit.sh and setup_xhr_exit.sh run on exit
# (AGENTS.md §51): container name → the cascade protocol it serves (None =
# not a cascade protocol: SSH is only in the emergency profiles). Each has a
# root timer that syncs its users from the bot every 2 min (OnUnitActiveSec).
EXIT_SERVERS = {'ssh-exit': None, 'xhr-exit': 'xhr'}
EXIT_SYNC_STALE_S = 10 * 60          # five missed syncs


def parse_systemctl_show(text) -> Dict[str, Dict[str, str]]:
    """``{Id: {property: value}}`` from ``systemctl show`` of several units
    (one blank-line separated block per unit)."""
    units: Dict[str, Dict[str, str]] = {}
    cur: Dict[str, str] = {}
    for line in str(text or '').splitlines() + ['']:
        line = line.strip()
        if not line:
            if cur.get('Id'):
                units[cur['Id']] = cur
            cur = {}
            continue
        key, sep, value = line.partition('=')
        if sep:
            cur[key] = value
    return units


def _exit_server_state(name: str, info: dict, uptime_s: Optional[float]):
    """``(container, sync)`` for one server: each a finding title (str), ''
    for "fine", or None for "could not look". Pure."""
    ins = info.get('inspect') if isinstance(info.get('inspect'), dict) else {}
    units = parse_systemctl_show(info.get('show')) if info.get('show_rc') == 0 else {}
    svc, timer = units.get(f'{name}-sync.service'), units.get(f'{name}-sync.timer')
    sync_installed = None
    if svc and timer:
        sync_installed = not (svc.get('LoadState') == 'not-found'
                              and timer.get('LoadState') == 'not-found')
    # --- the container
    if ins.get('rc') == 0:
        status, _, restarting = str(ins.get('out') or '').partition(' ')
        if status == 'running':
            container = ''
        elif status:
            container = (f'контейнер {name} на exit: {status}'
                         + (' (перезапускается по кругу)' if restarting.strip() == 'true' else ''))
        else:
            container = None
    elif 'No such object' in str(ins.get('err') or ''):
        if sync_installed is False:
            return '', ''                      # never installed on this exit
        container = (f'контейнера {name} на exit нет, а его синхронизация стоит'
                     if sync_installed else None)
    else:
        container = None
    # --- its user sync
    if sync_installed is None:
        sync = None
    elif not sync_installed:
        sync = f'у {name} на exit нет таймера синхронизации юзеров'
    elif timer.get('ActiveState') != 'active':
        sync = f'таймер {name}-sync на exit: {timer.get("ActiveState") or "?"}'
    elif svc.get('ActiveState') in ('activating', 'deactivating', 'reloading'):
        sync = None                            # mid-run: no finished result to read
    elif svc.get('ActiveState') == 'failed' or svc.get('Result') != 'success':
        sync = f'синхронизация юзеров {name} падает ({svc.get("Result") or "?"})'
    elif uptime_s is None:
        sync = None
    else:
        try:
            exited = int(svc.get('ExecMainExitTimestampMonotonic') or 0) / 1e6
        except ValueError:
            return container, None
        age = uptime_s - exited               # exited 0 = not once since boot
        if age > EXIT_SYNC_STALE_S:
            sync = (f'синхронизация юзеров {name} не отрабатывала {_humanize(age / 60)}'
                    if exited else f'синхронизация юзеров {name} не запускалась с загрузки exit')
        else:
            sync = ''
    return container, sync


def exit_servers(c: dict, off) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the servers in ``EXIT_SERVERS``: the
    container (``exit_server:<name>``) and its user sync (``exit_sync:<name>``).
    ``off`` = the protocols switched off in the cascade, or None when layer A
    could not read it. A server whose protocol is switched off serves nobody
    on purpose: nothing to say. One that was never installed (no container,
    no sync unit) neither. xhr-exit down while xhr is on is critical: every
    xhr user is cut off; the rest is warn (SSH is only the emergency path, a
    stuck sync only freezes the user list)."""
    keys = [k for name in EXIT_SERVERS for k in (f'exit_server:{name}', f'exit_sync:{name}')]
    srv = c.get('exit_servers')
    if not isinstance(srv, dict):
        return [], keys                        # a collector without these facts
    try:
        uptime_s: Optional[float] = float(str(srv.get('uptime') or '').split()[0])
    except (ValueError, IndexError):
        uptime_s = None
    findings: List[dict] = []
    unjudged: List[str] = []
    for name, proto in EXIT_SERVERS.items():
        server_key, sync_key = f'exit_server:{name}', f'exit_sync:{name}'
        if proto is not None:
            if off is None:
                unjudged += [server_key, sync_key]   # whether it matters is unknown
                continue
            if proto in off:
                continue
        info = srv.get(name)
        if not isinstance(info, dict):
            unjudged += [server_key, sync_key]
            continue
        container, sync = _exit_server_state(name, info, uptime_s)
        if container is None:
            unjudged.append(server_key)
        elif container:
            findings.append({'key': server_key, 'layer': 'c',
                             'severity': 'critical' if proto else 'warn',
                             'title': container,
                             'next': f"ssh exit-node 'docker ps -a --filter name={name}; "
                                     f"docker logs --tail 40 {name}'"})
        if sync is None:
            unjudged.append(sync_key)
        elif sync:
            findings.append({'key': sync_key, 'layer': 'c', 'severity': 'warn',
                             'title': sync,
                             'next': f"ssh exit-node 'systemctl status {name}-sync.timer "
                                     f"{name}-sync.service --no-pager; "
                                     f"journalctl -u {name}-sync -n 40 --no-pager'"})
    return findings, unjudged


def entry_relay(b: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the relay on entry in front of ssh-exit
    (``entry_relay:ssh``). Nothing to say where the bot hands no such path
    out (no SSH_ENTRY_PORT). A container that is not running is a warn: the
    path is the emergency profile's last server. Docker that could not be
    asked leaves the key as it was."""
    key = 'entry_relay:ssh'
    relay = b.get('ssh_relay')
    if not isinstance(relay, dict):
        return [], [key]                       # a collector without this fact
    if not relay.get('port'):
        return [], []
    state = relay.get('state')
    if state is None:
        return [], [key]
    if state == 'running':
        return [], []
    what = 'нет контейнера' if state == 'missing' else f'контейнер {state}'
    return [{'key': key, 'layer': 'b', 'severity': 'warn',
             'title': (f'SSH через entry: ретранслятор {SSH_RELAY} не работает ({what}), '
                       f'а бот отдаёт этот путь на порту {relay["port"]}'),
             'next': f"docker ps -a --filter name={SSH_RELAY}; docker logs --tail 30 {SSH_RELAY}; "
                     f"/opt/vpn-bot/scripts/setup_ssh_entry_relay.sh"}], []


TUNNEL_FD_NEXT = ("ss -Htn state established | awk '{n = split($3, a, \":\"); print a[n]}' "
                  "| sort | uniq -c | sort -rn | head -5  # какой порт держит соединения "
                  "(docs/insights/64)")
TUNNEL_QUEUE_NEXT = ("ss -Hltnp | awk '$2 > 0'  # чья очередь; затем ls /proc/<pid>/fd | wc -l "
                     "и grep 'open files' /proc/<pid>/limits (docs/insights/64)")


def entry_tunnels(b: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the reverse SSH tunnels that end on
    entry (``collect_entry_tunnels``).

    ``entry_tunnel:fd``: a session holds TUNNEL_FD_SHARE or more of its
    open-files limit. At the limit it accepts nothing on any forwarded port:
    on 2026-11-19/20, 1008 of 1024 were hy2 sessions through wstunnel that
    never closed, and every protocol and the bot's Telegram went with them.
    ``entry_tunnel:queue``: connections wait to be accepted on a forwarded
    port in both reads, so the session is not taking them.

    Both critical: the pager sends only critical to Telegram, and a full
    tunnel takes every user at once. No tunnel on this host: nothing to say.
    Not looked (ss failed, or a collector without the fact): kept as is."""
    tunnels = b.get('tunnels')
    if not isinstance(tunnels, list):
        return [], list(TUNNEL_KEYS)
    out: List[dict] = []
    full = [t for t in tunnels
            if isinstance(t.get('fds'), int) and isinstance(t.get('limit'), int)
            and t['limit'] > 0 and t['fds'] >= t['limit'] * TUNNEL_FD_SHARE]
    if full:
        worst = max(full, key=lambda t: t['fds'] / t['limit'])
        ports = ', '.join(f":{lst.get('port')}" for lst in worst.get('listeners') or []) or '—'
        then = ('предел, новые соединения не принимаются ни на одном порту'
                if worst['fds'] >= worst['limit']
                else 'на пределе он перестанет принимать соединения на всех портах')
        out.append({'key': 'entry_tunnel:fd', 'layer': 'b', 'severity': 'critical',
                    'title': (f"туннель exit → entry занял {worst['fds']} из {worst['limit']} "
                              f"файлов ({worst['fds'] * 100 // worst['limit']}%, порты {ports}): {then}"),
                    'next': TUNNEL_FD_NEXT})
    stuck = []
    for t in tunnels:
        for lst in t.get('listeners') or []:
            queue = lst.get('queue')
            if (isinstance(queue, list) and len(queue) == 2
                    and all(isinstance(n, int) and n > 0 for n in queue)):
                stuck.append(f":{lst.get('port')} ({max(queue)})")
    if stuck:
        out.append({'key': 'entry_tunnel:queue', 'layer': 'b', 'severity': 'critical',
                    'title': ('туннель exit → entry не принимает соединения, ждут в очереди: '
                              + ', '.join(stuck)),
                    'next': TUNNEL_QUEUE_NEXT})
    return out, []


def entry_front_verdict(b: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for users' first bytes on entry's :8443
    (``collect_entry_front``; AGENTS.md §80, IMPROVEMENT_PLAN G6).

    ``entry_front:silent``, critical: over the window FRONT_SILENT_MIN or
    more connections from outside got nothing back and fewer than
    FRONT_DATA_SHARE of them carried data. That is a filter in front of
    entry's address: the TCP handshake passes, the ClientHello does not, and
    haproxy hands the connection to its decoy without an SNI. The probes run
    on entry itself and cannot see it. Not looked: kept as is."""
    f = b.get('front')
    if not isinstance(f, dict):
        return [], [FRONT_KEY]
    data, zero = f.get('data'), f.get('zero')
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in (data, zero)):
        return [], [FRONT_KEY]
    if zero >= FRONT_SILENT_MIN and data < (data + zero) * FRONT_DATA_SHARE:
        window = f.get('window_min') or FRONT_WINDOW_MIN
        return [{'key': FRONT_KEY, 'layer': 'b', 'severity': 'critical',
                 'title': (f'entry: за {window} мин {zero} подключений снаружи на :8443 без '
                           f'единого байта ответа, с данными {data}: TCP до entry доходит, '
                           f'первые байты клиентов нет — так режут адрес (§80)'),
                 'next': FRONT_NEXT}], []
    return [], []


def wait_front_verdict(b: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the waiting front (``collect_wait_front``;
    AGENTS.md §86).

    ``entry_front:wait``, critical: the front is enabled and an ordinary client
    would not get through it on 443 or 8443, so from Russia it does not
    connect. Every fault is named. Nothing where it is not installed. Not
    looked: kept as is."""
    f = b.get('wait_front')
    if not isinstance(f, dict) or not isinstance(f.get('installed'), bool):
        return [], [WAIT_FRONT_KEY]
    if not f['installed']:
        return [], []
    silent, dead, unrouted = f.get('silent'), f.get('dead'), f.get('unrouted')
    if not all(isinstance(x, list) for x in (silent, dead, unrouted)):
        return [], [WAIT_FRONT_KEY]
    faults = []
    if f.get('state') != 'active':
        faults.append(f"служба {f.get('state')}")
    if silent:
        faults.append('сервер не говорит первым на ' + ', '.join(f':{p}' for p in silent))
    if dead:
        faults.append('за приёмом не отвечает служба ' + ', '.join(f':{p}' for p in dead))
    if unrouted:
        faults.append('мимо приёма идут ' + ', '.join(f':{p}' for p in unrouted))
    if not f.get('held'):
        faults.append('клиент не ждёт сервера (нет правила окна)')
    if not faults:
        return [], []
    return [{'key': WAIT_FRONT_KEY, 'layer': 'b', 'severity': 'critical',
             'title': ('entry: приём обычных клиентов на :443 и :8443 не работает — '
                       + '; '.join(faults) + '. Из РФ они не подключаются (§86)'),
             'next': WAIT_FRONT_NEXT}], []


def ru_reach_verdict(b: dict, env: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the look from Russia
    (``collect_ru_reach``; IMPROVEMENT_PLAN G6, §80). Nothing without
    RU_REACH_TARGETS.

    ``entry_ru:<host>:<port>``, critical: of RU_REACH_MIN_RESULTS or more
    finished probes, RU_REACH_BLOCKED_SHARE or more got nowhere. Timed out
    before TLS finished: what a user in Russia sees when the address is
    filtered. A 5xx: the way is open, the bot behind it does not answer. The
    title says which there were more of. Fewer finished probes, or Globalping
    not answering: not looked."""
    targets = (env or {}).get('ru_reach') or []
    seen = b.get('ru_reach')
    findings: List[dict] = []
    unjudged: List[str] = []
    for target in targets:
        key = ru_reach_key(target)
        r = seen.get(key) if isinstance(seen, dict) else None
        if (not isinstance(r, dict)
                or not all(isinstance(r.get(k), int) and not isinstance(r.get(k), bool)
                           for k in ('probes', 'answered', 'blocked', 'broken'))
                or r['probes'] < RU_REACH_MIN_RESULTS):
            unjudged.append(key)
            continue
        if r['blocked'] + r['broken'] < r['probes'] * RU_REACH_BLOCKED_SHARE:
            continue
        where = f'{target[0]}:{target[1]}'
        if r['broken'] > r['blocked']:
            title = (f"из РФ {where} отвечает ошибкой {r.get('status')}: {r['broken']} из "
                     f"{r['probes']} проб Globalping, ответили {r['answered']} — дорога есть, "
                     f"бот за ней не отвечает (§81)")
            then = RU_BROKEN_NEXT
        else:
            title = (f"из РФ не открывается {where}: TLS не завершился у "
                     f"{r['blocked']} из {r['probes']} проб Globalping, ответили "
                     f"{r['answered']} — адрес режут (§80)")
            then = RU_REACH_NEXT
        findings.append({'key': key, 'layer': 'b', 'severity': 'critical',
                         'title': title, 'next': then})
    return findings, unjudged


# ---------------------------------------------------------------------------
# Certificates and a fresh hy2 session (§78): pure verdicts over what layer B
# (the users' address, the fresh session) and layer C (hysteria's
# certificate, acme.sh's installs) collected.
# ---------------------------------------------------------------------------

TLS_UNITS = (('hysteria', 'hy2'), ('hysteria-turbo', 'hy2t'))
HY2_CERT_NEXT = ("ssh exit-node \"openssl x509 -in {path} -noout -subject -ext subjectAltName "
                 "-enddate; grep -H '^Le_Real' /root/.acme.sh/*/*.conf\"  # §78: свой сертификат "
                 "назад — acme.sh --install-cert -d <имя hy2> --ecc --fullchain-file … --key-file …")
HY2_FRESH_NEXT = ("ssh exit-node 'openssl x509 -in /etc/ssl/hy2/fullchain.pem -noout -subject "
                  "-ext subjectAltName -enddate; systemctl is-active hysteria hy2-auth-relay; "
                  "journalctl -u hysteria -n 30 --no-pager'  # §78")
ACME_NEXT = ("ssh exit-node \"grep -H '^Le_Real' /root/.acme.sh/*/*.conf\"  # §78: лишний домен — "
             "acme.sh --remove -d <домен> --ecc; свой путь — acme.sh --install-cert -d <домен> "
             "--ecc --fullchain-file <файл> --key-file <файл>")


def name_covers(names, want) -> bool:
    """Does a certificate for ``names`` serve SNI ``want``: the same name in
    any case, or a wildcard one label deep. Pure."""
    want = str(want or '').strip().lower().rstrip('.')
    if not want:
        return False
    for name in names or ():
        name = str(name).strip().lower().rstrip('.')
        if name == want or (name.startswith('*.') and want.partition('.')[2] == name[2:]):
            return True
    return False


def _cert_end(facts) -> Optional[datetime]:
    """A certificate's end as naive UTC, None when unknown."""
    try:
        return datetime.fromtimestamp(int(facts['not_after']), timezone.utc).replace(tzinfo=None)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        return None


def cert_problem(facts: dict, want: str, now: datetime) -> Optional[Tuple[str, str, str]]:
    """``(severity, kind, what)`` wrong with a certificate for clients that
    send ``want``, or None. kind: ``name`` (issued for other names, critical),
    ``expired`` (critical), ``soon`` (fewer than CERT_CRIT_DAYS left critical,
    fewer than CERT_WARN_DAYS warn). ``facts``: ``names``, ``not_after``. Pure."""
    names = [str(n) for n in facts.get('names') or []]
    if not name_covers(names, want):
        shown = (', '.join(names[:3]) + (' …' if len(names) > 3 else '')) if names else 'без имён'
        return 'critical', 'name', f'выдан на {shown}, а клиенты ждут {want}'
    end = _cert_end(facts)
    if end is None:
        return None
    left = (end - now).total_seconds() / 86400
    day = end.strftime('%Y-%m-%d')
    if left <= 0:
        return 'critical', 'expired', f'истёк {day}'
    if left < CERT_CRIT_DAYS:
        return 'critical', 'soon', f'истекает через {int(left)} дн. ({day}), продление не проходит'
    if left < CERT_WARN_DAYS:
        return 'warn', 'soon', f'истекает через {int(left)} дн. ({day}), продление не проходит'
    return None


def cert_summary(facts: dict, now: datetime) -> str:
    """``radar.example.org до 2027-01-04 (31 дн.)`` — for the evidence."""
    names = [str(n) for n in facts.get('names') or []]
    shown = (', '.join(names[:3]) + (' …' if len(names) > 3 else '')) if names else 'без имён'
    end = _cert_end(facts)
    if end is None:
        return shown
    return f'{shown} до {end:%Y-%m-%d} ({int((end - now).total_seconds() // 86400)} дн.)'


def _hy2_name(env) -> Optional[str]:
    return (env or {}).get('hy2_sni') if (env or {}).get('ok') else None


def _address_verdict(key: str, layer: str, tls: dict, where: str, broken: str, nxt: str,
                     now: datetime) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the certificate an address of the users
    serves, from ``tls_look``. Critical when no client takes it (another name,
    expired, a chain the system's CAs refuse, no TLS at all); a warn or a
    critical as its end nears. Not looked: the key stays as it was."""
    def found(severity, title):
        return [{'key': key, 'severity': severity, 'layer': layer, 'title': title, 'next': nxt}], []

    if tls.get('error'):
        return found('critical', f'{where} не отвечает по TLS ({tls["error"]}): {broken}')
    if 'not_after' in tls:
        problem = cert_problem(tls, tls.get('host'), now)
        if problem:
            severity, kind, what = problem
            return found(severity, f'{where}: сертификат {what}'
                                   + (f' — {broken}' if kind in ('name', 'expired') else ''))
    if tls.get('verified') is False:
        return found('critical', f'{where}: клиент не принимает сертификат '
                                 f'({tls.get("verify_error") or "?"}) — {broken}')
    if 'not_after' not in tls:
        return [], [key]
    return [], []


def entry_tls_verdict(b: dict, now: datetime) -> Tuple[List[dict], List[str]]:
    """``entry_tls:sub``: the users' address entry serves (§60). /sub, the
    rule lists and the NekoVPN app's handles all go through it. No https
    address: nothing to say."""
    key = 'entry_tls:sub'
    tls = b.get('tls_sub')
    if not isinstance(tls, dict):
        return [], [key]
    if tls.get('skip'):
        return [], []
    host, port = tls.get('host'), tls.get('port')
    return _address_verdict(
        key, 'b', tls, f'адрес подписок {host}:{port} на entry',
        '/sub и ручки NekoVPN не открываются',
        f'openssl s_client -connect 127.0.0.1:{port} -servername {host} </dev/null 2>/dev/null '
        '| openssl x509 -noout -subject -ext subjectAltName -enddate; ls -l /etc/ssl/decoy  '
        '# копию кладёт exit из /etc/ssl/hy2 (nekovpn-push-certs, §60, §78)', now)


def mirror_tls_verdict(c: dict, env: dict, now: datetime) -> Tuple[List[dict], List[str]]:
    """``exit_tls:sub``: the users' address Cloudflare brings to exit's Caddy.
    Since 2026-12-23 every link the bot gives leads there (§81), and until
    2026-12-24 nothing looked at its certificate or at Caddy. No such address
    in the .env: nothing to say."""
    if not (env or {}).get('exit_mirror'):
        return [], []
    tls = c.get('tls_mirror')
    if not isinstance(tls, dict) or not tls.get('host'):
        return [], [MIRROR_KEY]
    state = str((c.get('services') or {}).get(MIRROR_UNIT) or '')
    where = f"зеркало подписок {tls['host']}:{tls.get('port')} на exit"
    if state and state != 'active':
        where += f' ({MIRROR_UNIT}: {state})'
    return _address_verdict(
        MIRROR_KEY, 'c', tls, where, 'ссылки на подписку через Cloudflare не открываются',
        f"ssh exit-node 'systemctl status {MIRROR_UNIT} --no-pager; openssl x509 -in "
        "/etc/ssl/sub/fullchain.pem -noout -subject -enddate'  # файл свежий, а отдаётся старый — "
        f'systemctl reload {MIRROR_UNIT}; файл старый — acme.sh (§60, §78)', now)


def exit_tls_verdict(c: dict, env: dict, off, now: datetime) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the certificate each hysteria serves
    (``exit_tls:<unit>``). hysteria 2.9 reloads its certificate file by
    itself, and its sniGuard refuses a handshake for a name the certificate
    lacks: a wrong file breaks every NEW hy2 session at once, and old ones
    live on (2026-12-04). The unit of a protocol switched off in the cascade,
    or a stopped one, serves nobody: nothing to say. What could not be read,
    or hy2's name with the .env unread, leaves the key as it was and is named
    in ``exit_tls_unread`` (warn)."""
    keys = [f'exit_tls:{unit}' for unit, _tag in TLS_UNITS]
    tls = c.get('tls')
    if not isinstance(tls, dict) or not tls:
        return [], keys + ['exit_tls_unread']          # a collector without these facts
    services = c.get('services') or {}
    want = _hy2_name(env)
    findings: List[dict] = []
    unjudged: List[str] = []
    blind: List[str] = []
    for unit, tag in TLS_UNITS:
        key = f'exit_tls:{unit}'
        if tag in off or services.get(unit) in ('inactive', 'failed'):
            continue
        info = tls.get(unit)
        if not isinstance(info, dict) or info.get('missing'):
            unjudged.append(key)
            blind.append(f"{unit}: {str((info or {}).get('missing') or 'нет данных')[:80]}")
            continue
        if info.get('acme') and not info.get('cert'):
            continue                               # hysteria's own ACME: nothing on disk
        if info.get('error') or 'not_after' not in info:
            unjudged.append(key)
            blind.append(f"{unit}: {str(info.get('error') or 'сертификат не разобран')[:100]}"
                         + (f" ({info['cert']})" if info.get('cert') else ''))
            continue
        if not (env or {}).get('ok'):
            unjudged.append(key)
            blind.append(f'{unit}: имя hy2 неизвестно ({(env or {}).get("error") or ".env не прочитан"})')
            continue
        if not want:
            continue                               # no hy2 for users: no name to serve
        problem = cert_problem(info, want, now)
        if problem:
            severity, kind, what = problem
            tail = (' — новые hy2-рукопожатия рвутся (так было 04.12)'
                    if kind in ('name', 'expired') else '')
            findings.append({'key': key, 'severity': severity, 'layer': 'c',
                             'title': f"{unit} на exit: сертификат {info.get('cert')} {what}{tail}",
                             'next': HY2_CERT_NEXT.format(path=info.get('cert'))})
    if blind:
        findings.append({'key': 'exit_tls_unread', 'severity': 'warn', 'layer': 'c',
                         'title': 'сертификат hysteria не проверен: ' + '; '.join(blind),
                         'next': "ssh exit-node 'systemctl cat hysteria | grep ExecStart; "
                                 "grep -A3 ^tls: /etc/hysteria/config.yaml'"})
    return findings, unjudged


def acme_verdict(c: dict, env: dict) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for acme.sh on exit (``acme_paths``,
    critical): no two domains are installed into one file — renewing one
    overwrites the other, as happycloudfriends.duckdns.org overwrote radar on
    2026-12-04 — and what is installed into a file a hysteria serves covers
    hy2's name. No acme.sh on exit: nothing to say."""
    key = 'acme_paths'
    acme = c.get('acme')
    if not isinstance(acme, dict) or 'installs' not in acme:
        return [], [key]
    if acme.get('home') is None:
        return [], []
    installs = [i for i in acme.get('installs') or [] if isinstance(i, dict)]
    by_path: Dict[str, set] = {}
    for inst in installs:
        for path in (inst.get('paths') or {}).values():
            if path:
                by_path.setdefault(str(path), set()).add(str(inst.get('domain')))
    shared: Dict[tuple, List[str]] = {}
    for path, domains in sorted(by_path.items()):
        if len(domains) > 1:
            shared.setdefault(tuple(sorted(domains)), []).append(path)
    problems = [f"ставит {' и '.join(domains)} в одни файлы ({', '.join(paths)})"
                for domains, paths in shared.items()]
    involved = {d for domains in shared for d in domains}
    want = _hy2_name(env)
    served = {str(i.get('cert')) for i in (c.get('tls') or {}).values()
              if isinstance(i, dict) and i.get('cert')}
    if want:
        for inst in installs:
            hits = sorted(p for kind, p in (inst.get('paths') or {}).items()
                          if kind in ('fullchain', 'cert') and p in served)
            if hits and not name_covers([inst.get('domain')] + list(inst.get('alt') or []), want):
                problems.append(f"ставит {inst.get('domain')} в {', '.join(hits)}, который отдаёт "
                                f"hysteria, а клиенты hy2 шлют {want}")
                involved.add(str(inst.get('domain')))
    if not problems:
        return [], []
    renew = [f"{i.get('domain')} {str(i.get('next'))[:10]}" for i in installs
             if str(i.get('domain')) in involved and i.get('next')]
    return [{'key': key, 'severity': 'critical', 'layer': 'c',
             'title': ('acme.sh на exit ' + '; '.join(problems)
                       + ': продление одного затрёт сертификат другого (04.12 так легли hy2 и /sub)'
                       + (f"; продления: {', '.join(renew)}" if renew else '')),
             'next': ACME_NEXT}], []


def fresh_failure(fresh: dict) -> str:
    """Why the fresh hy2 session failed, in a few words."""
    tries = [t for t in fresh.get('tries') or [] if isinstance(t, dict)]
    last = next((t.get('error') for t in reversed(tries) if t.get('error')), None)
    return f'{len(tries)} попытки через {PROBE_SIDECAR}' + (f': {last}' if last else '')


def fresh_evidence(fresh: dict) -> str:
    """The fresh session's line in hy2's evidence."""
    ok = fresh.get('ok')
    if ok:
        good = next((t for t in fresh.get('tries') or [] if t.get('state') == 'ok'), {})
        return (f"свежая сессия через {PROBE_SIDECAR}: ответ {good.get('status') or '2xx'} "
                f"за {good.get('secs', '?')} с — новое рукопожатие проходит")
    if ok is False:
        return f'свежая сессия НЕ устанавливается ({fresh_failure(fresh)}) — новые юзеры не подключатся'
    if fresh.get('absent'):
        return 'свежая сессия не проверялась: в конфиге пробы нет hy2'
    return f"свежая сессия не проверена: {fresh.get('error') or '?'}"


def entry_fresh_verdict(b: dict, off) -> Tuple[List[dict], List[str]]:
    """(findings, unjudged keys) for the fresh hy2 session (§78):
    ``entry_fresh:hy2`` critical when both attempts failed; a check that
    could not run is ``entry_fresh_unread:hy2`` (warn) and leaves the first
    key as it was. hy2 switched off in the cascade, or a probe without hy2:
    nothing to say."""
    key, unread = 'entry_fresh:hy2', 'entry_fresh_unread:hy2'
    fresh = b.get('hy2_fresh')
    if not isinstance(fresh, dict):
        return [], [key, unread]
    if 'hy2' in off or fresh.get('absent'):
        return [], []
    if fresh.get('ok') is None:
        return [{'key': unread, 'severity': 'warn', 'layer': 'b',
                 'title': f"свежая сессия hy2 не проверена: {fresh.get('error') or '?'}",
                 'next': f'docker ps -a --filter name={PROBE_SIDECAR}; '
                         f'docker exec {PROBE_SIDECAR} sing-box version  # §78'}], [key]
    if fresh.get('ok') is False:
        return [{'key': key, 'severity': 'critical', 'layer': 'b',
                 'title': (f'hy2: новая сессия не устанавливается ({fresh_failure(fresh)}); '
                           'живут только старые, пробы на своей долгой сессии этого не видят'),
                 'next': HY2_FRESH_NEXT}], []
    return [], []


def cert_lines(layers: dict, now: datetime) -> List[str]:
    """What each checked certificate is, one line each, for the report."""
    b = layers.get('b') or {}
    c = layers.get('c') or {}
    out = []
    for what, tls in (('адрес подписок', b.get('tls_sub')), ('зеркало на exit', c.get('tls_mirror'))):
        if not isinstance(tls, dict) or not tls.get('host'):
            continue
        where = f"{what} {tls['host']}:{tls.get('port')}"
        if tls.get('error'):
            out.append(f"{where}: TLS не отвечает ({tls['error']})")
        elif 'not_after' in tls:
            out.append(f'{where}: {cert_summary(tls, now)}'
                       + ('' if tls.get('verified') else f" — не проверяется: {tls.get('verify_error')}"))
        else:
            out.append(f"{where}: не разобран ({tls.get('decode_error') or tls.get('verify_error')})")
    if c.get('ok'):
        for unit, _tag in TLS_UNITS:
            info = (c.get('tls') or {}).get(unit)
            if isinstance(info, dict) and 'not_after' in info:
                out.append(f"{unit} ({info.get('cert')}): {cert_summary(info, now)}")
    return out


def _cascade_off(layers: dict):
    """The protocols switched off in the cascade, or None without layer A."""
    a = layers.get('a') or {}
    return probe_rules.operator_disabled(a.get('cascade_order')) if a.get('ok') else None


def unjudged_for(layers: dict, now: Optional[datetime] = None) -> List[str]:
    """Finding keys this run could not look at, while their layer did look."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    b = layers.get('b') or {}
    c = layers.get('c') or {}
    env = layers.get('env') or {}
    off = _cascade_off(layers) or frozenset()
    out: List[str] = []
    if b.get('ok'):
        out += entry_relay(b)[1] + entry_tunnels(b)[1] + entry_front_verdict(b)[1]
        out += wait_front_verdict(b)[1]
        out += [f'entry_dnat:{tag}' for tag in ENTRY_DNAT_FOR
                if tag not in off and entry_udp_gaps(tag, b) is None]
        out += entry_tls_verdict(b, now)[1] + entry_fresh_verdict(b, off)[1]
        out += ru_reach_verdict(b, env)[1]
    if c.get('ok'):
        out += exit_guard(c)[1] + exit_servers(c, _cascade_off(layers))[1]
        out += exit_tls_verdict(c, env, off, now)[1] + acme_verdict(c, env)[1]
        out += exit_front_verdict(c, env)[1] + mirror_tls_verdict(c, env, now)[1]
        out += exit_users_verdict(c)[1]
    return out


# Findings (IMPROVEMENT_PLAN F, D1): facts that break users BEFORE the probes
# go dark, judged on their own, whatever the probe verdict says. The bot turns
# each into an alert ``healthcheck:<key>`` when this script runs on its timer
# (systemd/protocol-healthcheck.timer, --post). Severity: what is already
# broken for users is critical, what is about to be is warn.
CERT_WARN_BYTES = 7000       # the dest cert is creeping towards the 8192 buffer


def findings_for(layers: dict, now: Optional[datetime] = None) -> List[dict]:
    """``[{key, severity, title, next, layer}]`` from the raw layers. Pure.
    ``layer`` is the one that looked ('a' bot db, 'b' entry, 'c' exit): the
    bot keeps a finding's alert as it is while its layer could not look.
    ``now`` (naive UTC) dates the certificates."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    a = layers.get('a') or {}
    b = layers.get('b') or {}
    c = layers.get('c') or {}
    env = layers.get('env') or {}
    out: List[dict] = []
    # Protocols the operator switched off (hy2t since 2026-09-21): their
    # units and rules may be gone on purpose, nothing to page about.
    off = probe_rules.operator_disabled(a.get('cascade_order')) if a.get('ok') else set()
    audit = _audit_flags(a.get('audit') or {}) if a.get('ok') else None
    if audit and audit['rc'] == 1:
        where = ', '.join(sorted(audit['broken_inbounds'])) or 'см. строки аудита'
        out.append({'key': 'panel_audit', 'severity': 'critical', 'layer': 'a',
                    'title': f'аудит панели: поля клиентов сломаны ({where})',
                    'next': 'docker exec -e PYTHONPATH=/app vpn-bot python3 '
                            '/app/scripts/verify_panel_client_fields.py'})
    if c.get('ok'):
        cert_len = c.get('cert_record_len')
        if cert_len is None:
            cert_len = parse_cert_record_len(c.get('cert_lines'))
        sni = c.get('cert_sni') or DEFAULT_SNI
        if cert_len is not None and cert_len > CERT_WARN_BYTES:
            over = cert_len > CERT_LIMIT_BYTES
            out.append({'key': 'reality_dest_cert', 'severity': 'critical' if over else 'warn',
                        'layer': 'c',
                        'title': (f'сертификат Reality-dest {sni}: {cert_len} байт '
                                  f'(предел xray 8192, порог {CERT_LIMIT_BYTES})'),
                        'next': 'scripts/rotate_reality_dest.py --sni <host>  # см. AGENTS.md §23'})
        for tag, unit in HYSTERIA_UNIT.items():
            svc = (c.get('services') or {}).get(unit)
            if svc and svc != 'active' and tag not in off:
                out.append({'key': f'unit:{unit}', 'layer': 'c',
                            'severity': 'critical' if tag == 'hy2' else 'warn',
                            'title': f'{unit} на exit: {svc}',
                            'next': f"ssh exit-node 'systemctl status {unit} --no-pager'"})
        if c.get('nat_prerouting'):
            hop = parse_redirect_rules(c.get('nat_prerouting'))
            for tag, rules in EXIT_HOP_FOR.items():
                missing = [f'{d}→:{p}' for d, p in rules if (d, p) not in hop]
                if missing and tag not in off:
                    out.append({'key': f'exit_hop:{tag}', 'severity': 'warn', 'layer': 'c',
                                'title': f'{tag}: нет REDIRECT {", ".join(missing)} на exit (порт-хоп)',
                                'next': "ssh exit-node \"iptables -t nat -S PREROUTING | grep -E '8400|8402'\""})
        out.extend(exit_guard(c)[0])
        out.extend(exit_servers(c, _cascade_off(layers))[0])
        out.extend(exit_tls_verdict(c, env, off, now)[0])
        out.extend(acme_verdict(c, env)[0])
        out.extend(exit_front_verdict(c, env)[0])
        out.extend(mirror_tls_verdict(c, env, now)[0])
        out.extend(exit_users_verdict(c)[0])
    # Their own looks, whatever entry's iptables answered (§78).
    out.extend(entry_tls_verdict(b, now)[0])
    out.extend(entry_fresh_verdict(b, off)[0])
    out.extend(ru_reach_verdict(b, env)[0])
    if b.get('ok'):
        for tag in ENTRY_DNAT_FOR:
            gaps = entry_udp_gaps(tag, b)
            if gaps and tag not in off:
                out.append({'key': f'entry_dnat:{tag}', 'layer': 'b',
                            'severity': 'critical' if tag == 'hy2' else 'warn',
                            'title': f'{tag}: UDP с entry не доходит до exit — {udp_gap_text(gaps)}',
                            'next': udp_gap_next(gaps)})
        out.extend(entry_relay(b)[0])
        out.extend(entry_tunnels(b)[0])
        out.extend(entry_front_verdict(b)[0])
        out.extend(wait_front_verdict(b)[0])
        stls = (b.get('services') or {}).get('shadow-tls')
        if stls and stls != 'active':
            out.append({'key': 'unit:shadow-tls', 'severity': 'critical', 'layer': 'b',
                        'title': f'shadow-tls на entry: {stls}',
                        'next': 'systemctl status shadow-tls --no-pager'})
    return out


def assess(layers: dict, now: Optional[datetime] = None) -> dict:
    """Pure: three layer dicts → report with per-protocol state, evidence,
    ranked suspects, verdict line and exit code. Never raises on missing
    keys — a half-collected layer must still produce a report."""
    # Naive UTC, like the rows HealthChecker writes (datetime.utcnow().isoformat()).
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    a = layers.get('a') or {}
    b = layers.get('b') or {}
    c = layers.get('c') or {}
    env = layers.get('env') or {}
    a_ok = bool(a.get('ok'))
    b_ok = bool(b.get('ok'))
    c_ok = bool(c.get('ok'))

    probes = a.get('probes') or {}
    probed = probed_tags(probes)          # PROBED (+ hy2t when it has rows)
    hy2t_probed = 'hy2t' in probed
    audit = _audit_flags(a.get('audit') or {})
    # None per tag: entry's UDP path not judged (layer B failed, or ss did not show the relays)
    entry_gaps = {tag: entry_udp_gaps(tag, b) if b_ok else None for tag in ENTRY_DNAT_FOR}
    exit_hop = parse_redirect_rules(c.get('nat_prerouting'))
    exit_nat_known = c_ok and bool(c.get('nat_prerouting'))   # a real dump always has '-P PREROUTING …'
    runtime = c.get('runtime') or {}
    config = c.get('config') or {}
    accepted = c.get('accepted') or {}
    last_acc = c.get('last_accepted') or {}
    cert_len = c.get('cert_record_len')
    if cert_len is None:
        cert_len = parse_cert_record_len(c.get('cert_lines'))
    cert_sni = c.get('cert_sni') or DEFAULT_SNI

    protocols: Dict[str, dict] = {}
    suspects: List[dict] = []

    # --- probe pipeline staleness (layer A) ---------------------------------
    newest = a.get('newest_ts')
    stale_min = _minutes_since(newest, now) if newest else float('inf')
    pipeline_stale = a_ok and (not newest or stale_min > PROBE_STALE_MIN)

    probe_state: Dict[str, str] = {}      # the probe verdict alone, before layer C / audit
    for tag in probed:
        if not a_ok:
            protocols[tag] = {'state': 'UNKNOWN', 'down_for': None, 'ok_rate': None,
                              'evidence': [f'слой A недоступен: {a.get("error") or "нет данных"} — '
                                           'вердикт по пробам невозможен']}
        elif pipeline_stale:
            age = _humanize(stale_min) if newest else 'никогда'
            protocols[tag] = {'state': 'UNKNOWN', 'down_for': None, 'ok_rate': None,
                              'evidence': [f'пробы не пишутся: последняя строка outbound_health — {age}']}
        else:
            protocols[tag] = _probe_verdict(tag, probes, now)
        protocols[tag]['probe_coverage'] = True
        probe_state[tag] = protocols[tag]['state']

    if pipeline_stale:
        suspects.append({'rank': 1, 'protocol': '*',
                         'title': 'probe pipeline dead — HealthChecker не пишет в outbound_health, '
                                  'падение любого протокола сейчас невидимо',
                         'next': "docker logs --since 2h vpn-bot 2>&1 | grep -iE 'health|probe|outbound' | tail -30; "
                                 "docker inspect -f '{{.State.Status}}' probe-proxy"})

    # --- layer C evidence per inbound (works even when A failed) ------------
    def _known(ib: str) -> dict:
        """``users_lost``'s counts for the inbound; {} when xray or the panel's
        database did not answer."""
        n = ((c.get('users') or {}).get('inbounds') or {}).get(ib) or {}
        return n if 'lost' in n else {}

    def _short(ib: str) -> Optional[str]:
        """How many users the running xray lacks, or None. By the panel's
        records (§87); by config.json, which is only written when xray
        starts, where they were not read."""
        rt = runtime.get(ib) or {}
        known = _known(ib)
        if known:
            return (f'рантайм без {known["lost"]} из {known["on"]} включённых в панели'
                    if known['lost'] else None)
        cf = config.get(ib) or {}
        if 'error' not in rt and cf and rt.get('count', 0) < cf.get('count', 0):
            return f'рантайм {rt.get("count")} против {cf.get("count")} в config.json'
        return None

    def _exit_evidence(tag: str) -> List[str]:
        ib = INBOUND_FOR.get(tag)
        if not ib or not c_ok:
            return []
        rt = runtime.get(ib) or {}
        cf = config.get(ib) or {}
        ev = []
        if 'error' in rt:
            ev.append(f'exit {ib}: xray api не ответил ({rt["error"][:80]})')
        else:
            line = f'exit {ib}: runtime {rt.get("count", "?")} юзеров'
            if tag == 'reality':
                line += f' / {rt.get("with_flow", "?")} с flow'
            line += f'; config.json {cf.get("count", "?")}'
            if tag == 'reality':
                line += f' / {cf.get("with_flow", "?")} с flow'
            known = _known(ib)
            if known:
                line += f'; в панели включено {known["on"]}, из них xray не пускает {known["lost"]}'
            ev.append(line)
        n = accepted.get(ib, 0)
        ev.append(f'accepted среди последних 5000 accepted-строк access.log: {n}'
                  + (f' (последний {last_acc[ib]} по часам exit)' if last_acc.get(ib) else ''))
        return ev

    for tag in ('reality', 'ws', 'stls'):
        protocols[tag]['evidence'].extend(_exit_evidence(tag))
    if 'reality' in protocols and c_ok:
        if cert_len is not None:
            protocols['reality']['evidence'].append(
                f'cert {cert_sni}: Certificate record {cert_len} байт (лимит {CERT_LIMIT_BYTES})')
        else:
            protocols['reality']['evidence'].append(f'cert {cert_sni}: размер не измерен (openssl не ответил)')
    if a_ok:
        protocols['reality']['evidence'].append(f'аудит панели: {audit["summary"]}')
        protocols['stls']['evidence'].append(f'аудит панели: {audit["summary"]}')
        # A BROKEN audit means real clients cannot use that inbound even
        # when the probe (one client of 81) is fine: 2026-09-01 left exactly
        # one Reality client with flow. Green probes must not outvote it.
        for ib in sorted(audit['broken_inbounds']):
            tag = PROTOCOL_OF_INBOUND.get(ib)
            if tag and tag in protocols:
                protocols[tag]['evidence'].append(
                    f'аудит панели BROKEN на {ib}: у части клиентов поле не годится для протокола — '
                    'они не подключатся, даже если зонд жив')
                if protocols[tag]['state'] == 'OK':
                    protocols[tag]['state'] = 'DEGRADED'
                    protocols[tag]['degraded_reason'] = 'audit'
    for tag in ('hy2', 'hy2t'):
        if c_ok:
            unit = HYSTERIA_UNIT[tag]
            protocols.setdefault(tag, {'state': 'UNKNOWN', 'evidence': [], 'down_for': None, 'ok_rate': None})
            conns = (c.get('hy2_connections_1h') or {}).get(unit)
            protocols[tag]['evidence'].append(
                f'exit: {unit} {(c.get("services") or {}).get(unit, "?")}, '
                f'client connected за 1ч: {"?" if conns is None else conns} '
                '(долгие QUIC-сессии → 0 не значит падение; новые проверяет свежая сессия)')
            info = (c.get('tls') or {}).get(unit)
            if isinstance(info, dict) and 'not_after' in info:
                protocols[tag]['evidence'].append(
                    f"сертификат {unit} ({info.get('cert')}): {cert_summary(info, now)}"
                    + (f', клиенты шлют {_hy2_name(env)}' if _hy2_name(env) else ''))

    # --- a fresh hy2 session (§78) -------------------------------------------
    # The probe's sing-box keeps one QUIC session for days: its rows stay
    # green while every NEW handshake fails (2026-12-04, 3 h). Two failed
    # attempts of a new session make hy2 DOWN whatever the rows say; a check
    # that could not run changes nothing.
    fresh = b.get('hy2_fresh') if isinstance(b.get('hy2_fresh'), dict) else None
    if fresh is not None and 'hy2' in protocols:
        line = fresh_evidence(fresh)
        if fresh.get('sni') and _hy2_name(env) and fresh['sni'] != _hy2_name(env):
            line += (f" (проба шлёт SNI {fresh['sni']}, клиенты — {_hy2_name(env)}: "
                     'перегенерируй конфиг пробы)')
        protocols['hy2']['evidence'].append(line)
        if fresh.get('ok') is False and protocols['hy2']['state'] != 'DOWN':
            protocols['hy2']['state'] = 'DOWN'
            protocols['hy2'].pop('degraded_reason', None)

    # --- hy2t: layer C (+ entry NAT) ---------------------------------------------
    # Without probe rows it is the ONLY source (pre-18085 behaviour). With
    # rows the probe verdict (set in the loop above) leads and layer C is a
    # FLOOR: a dead hysteria-turbo / missing NAT :8402 was DOWN before the
    # probe existed and stays DOWN — a live probe row proves the tunnel the
    # probe took, not that the daemon users are pointed at is up. Layer C
    # can only worsen the probe verdict, never lift it: UNKNOWN probes plus
    # a fine exit stay UNKNOWN (never a pass by omission).
    hy2t = protocols.setdefault('hy2t', {'state': 'UNKNOWN', 'evidence': [], 'down_for': None, 'ok_rate': None})
    hy2t['probe_coverage'] = hy2t_probed
    if not hy2t_probed:
        hy2t['evidence'].insert(0, f'no probe coverage — строк hy2t в outbound_health за {PROBE_WINDOW_H}ч нет '
                                   '(HY2T_PORT пуст или probe-proxy без inbound :18085 — '
                                   'см. scripts/gen_probe_config.py)')
    if c_ok:
        svc = (c.get('services') or {}).get('hysteria-turbo')
        # Without layer B the entry NAT is unverified; without the exit NAT
        # dump the hop rules are. Definite failures still win, but "OK"
        # needs every fact on the table — an unverified path is UNKNOWN.
        gap_ports = {g['dport'] for g in entry_gaps['hy2t'] or []}
        main_dnat_missing = '8402' in gap_ports
        hop_missing = (exit_nat_known and not all(x in exit_hop for x in EXIT_HOP_FOR['hy2t'])) or (
            '40001:50000' in gap_ports)
        c_note = None
        if svc != 'active' or main_dnat_missing:
            c_state = 'DOWN'
        elif hop_missing:
            c_state = 'DEGRADED'
        elif not b_ok:
            c_state = 'UNKNOWN'
            c_note = (f'entry NAT не проверен (слой B: {b.get("error") or "нет данных"}) — '
                      'демон активен, но путь с entry не подтверждён')
        elif entry_gaps['hy2t'] is None:
            c_state = 'UNKNOWN'
            c_note = ('entry NAT не проверен (ss на entry не показал, кто слушает за REDIRECT) — '
                      'демон активен, но путь с entry не подтверждён')
        elif not exit_nat_known:
            c_state = 'UNKNOWN'
            c_note = ('hop-правила на exit не проверены (iptables на exit не ответил: '
                      f'{(c.get("errors") or {}).get("nat") or "пустой вывод"})')
        else:
            c_state = 'OK'
        if not hy2t_probed:
            hy2t['state'] = c_state
            if c_note:
                hy2t['evidence'].append(c_note)
        elif c_state in ('DOWN', 'DEGRADED') and STATE_ORDER[c_state] > STATE_ORDER[hy2t['state']]:
            hy2t['state'] = c_state
            if c_state == 'DEGRADED':
                # Not a probe-rate problem: the hop suspect below names it,
                # the generic "ok ниже половины нормы" line must not.
                hy2t['degraded_reason'] = 'layer_c'
    else:
        hy2t['evidence'].append(f'слой C недоступен: {c.get("error") or "нет данных"}')

    # --- entry-side evidence ---------------------------------------------------
    if not b_ok:
        for tag in ('hy2', 'hy2t'):
            protocols[tag]['evidence'].append(f'entry NAT не проверен: слой B недоступен ({b.get("error") or "нет данных"})')
    if b.get('ok'):
        svc_b = b.get('services') or {}
        cont = b.get('containers') or {}
        protocols['stls']['evidence'].append(f'entry: shadow-tls {svc_b.get("shadow-tls", "?")}')
        protocols['reality']['evidence'].append(f'entry: haproxy {svc_b.get("haproxy", "?")}')
        for tag in ('hy2', 'hy2t'):
            gaps = entry_gaps[tag]
            protocols[tag]['evidence'].append(
                'entry NAT: ' + ('не проверен — ss не показал, кто слушает за REDIRECT' if gaps is None
                                 else udp_gap_text(gaps) if gaps else 'все правила на месте'))
        for tag in probed:
            sidecar = SIDECAR_FOR.get(tag, 'probe-proxy')
            if sidecar in cont and cont.get(sidecar) != 'running':
                protocols[tag]['evidence'].append(f'entry: контейнер {sidecar} {cont.get(sidecar)} — '
                                                  'пробы слепы независимо от протокола')

    # --- protocols switched off in the cascade (see the docstring) ----------
    off = probe_rules.operator_disabled(a.get('cascade_order')) if a_ok else frozenset()
    for tag in sorted(off):
        p = protocols.get(tag)
        if not p:
            continue
        p['evidence'].insert(0, f'выключен оператором в каскаде — вне вердикта '
                                f'(сам по себе был бы {p["state"]})')
        p['state'] = 'OFF'
        p['down_for'] = None
        p.pop('degraded_reason', None)
    # Answers through a switched-off protocol still prove the channel up (the
    # pager agrees); the DE reserve does not (it is meant to outlive exit),
    # nor the SSH path (it reaches exit without entry): NON_CASCADE_TAGS.
    alive_switched_off = any(probe_state.get(t) in ('OK', 'DEGRADED')
                             for t in off if t not in probe_rules.NON_CASCADE_TAGS)

    # --- suspects ---------------------------------------------------------------
    findings = findings_for(layers, now)
    findings_by_key = {f['key']: f for f in findings}
    states = {t: protocols[t]['state'] for t in REPORT_ORDER if t in protocols}
    # The DE reserve is meant to outlive exit, the SSH path skips entry:
    # alive while every cascade protocol is dark they are that same upstream
    # incident (the pager agrees).
    cascade_probed = [t for t in probed
                      if t not in probe_rules.NON_CASCADE_TAGS and t not in off]
    probed_down = [t for t in cascade_probed if states.get(t) == 'DOWN']
    all_dark = (len(cascade_probed) >= 2 and len(probed_down) == len(cascade_probed)
                and not alive_switched_off)

    if all_dark:
        pp = (b.get('containers') or {}).get('probe-proxy')
        hint = f' — контейнер probe-proxy: {pp}' if b.get('ok') and pp != 'running' else ''
        suspects.append({'rank': 1, 'protocol': '*',
                         'title': 'upstream: probe-proxy / entry→exit link / exit host — все протоколы '
                                  'молчат разом, это ОДИН инцидент, а не четыре inbound\'а' + hint,
                         'next': "docker inspect -f '{{.State.Status}}' probe-proxy; docker logs --tail 40 probe-proxy; "
                                 "ssh -o ConnectTimeout=8 exit-node 'uptime; docker ps --format \"{{.Names}} {{.Status}}\"'"})
    else:
        # Audit-driven suspects do not wait for the probes to go dark: the
        # probe is one client; the audit speaks for all of them.
        if audit['flow_missing']:
            suspects.append({'rank': 1, 'protocol': 'reality',
                             'title': 'flow wipe (месячная джоба / правка клиента) — у клиентов Reality пустой flow, '
                                      'без xtls-rprx-vision handshake невозможен',
                             'next': 'docker exec -e PYTHONPATH=/app vpn-bot python3 /app/scripts/restore_reality_flow.py --apply'
                                     '  # включает панельный restart_xray(); сначала бэкап: '
                                     "ssh exit-node 'docker cp 3x-ui:/etc/x-ui/x-ui.db /opt/backups/x-ui.db.$(date +%F-%H%M%S)'"})
        if audit['password_missing']:
            suspects.append({'rank': 8, 'protocol': 'stls',
                             'title': 'password wipe — у SS-2022 клиентов пустой password (аудит панели)',
                             'next': 'docker exec -e PYTHONPATH=/app vpn-bot python3 /app/scripts/verify_panel_client_fields.py'})
        if audit['rc'] == 1 and not audit['flow_missing'] and not audit['password_missing']:
            where = ', '.join(sorted(audit['broken_inbounds'])) or 'см. строки аудита'
            suspects.append({'rank': 12, 'protocol': '*',
                             'title': f'аудит панели BROKEN ({where}) — поле клиента не годится для протокола inbound\'а',
                             'next': 'docker exec -e PYTHONPATH=/app vpn-bot python3 /app/scripts/verify_panel_client_fields.py'})

        if states.get('reality') == 'DOWN':
            rt = runtime.get('inbound-443') or {}
            cf = config.get('inbound-443') or {}
            if audit['flow_missing']:
                pass                                    # already suspect #1 above
            elif audit['rc'] == 2 or audit['rc'] is None:
                suspects.append({'rank': 12, 'protocol': 'reality',
                                 'title': 'аудит панели не отработал — проверь flow вручную',
                                 'next': 'docker exec -e PYTHONPATH=/app vpn-bot python3 /app/scripts/verify_panel_client_fields.py'})
            if cert_len is not None and cert_len > CERT_LIMIT_BYTES:
                suspects.append({'rank': 15, 'protocol': 'reality',
                                 'title': f'Reality dest cert outgrew 8192 buffer — {cert_sni} отдаёт Certificate '
                                          f'{cert_len} байт; сменить dest/SNI в 3 местах (панель inbound-443 dest/serverNames, '
                                          'HAProxy ACL is_reality_sni на entry, SNI_VALUE в /opt/vpn-bot/.env + рестарт бота)',
                                 'next': "for h in www.bing.com dl.google.com www.cloudflare.com; do printf '%s ' $h; "
                                         "timeout 20 openssl s_client -connect $h:443 -servername $h -tls1_3 -msg </dev/null 2>/dev/null "
                                         "| grep -oE 'Handshake \\[length [0-9a-f]+\\], Certificate'; done  # взять тот, что <= 0x1f40"})
            if _short('inbound-443') or ('error' not in rt and cf
                                         and rt.get('with_flow', 0) < cf.get('with_flow', 0)):
                suspects.append({'rank': 20, 'protocol': 'reality',
                                 'title': f'panel hot-apply drift — {_short("inbound-443") or "flow"}; в рантайме xray '
                                          f'{rt.get("count")} юзеров / {rt.get("with_flow")} с flow, '
                                          f'в config.json {cf.get("count")} / {cf.get("with_flow")}; '
                                          'restart xray via panel',
                                 'next': restart_next(c)})
            if not any(s['protocol'] == 'reality' for s in suspects):
                suspects.append({'rank': 40, 'protocol': 'reality',
                                 'title': 'inbound-443 сам по себе (flow на месте, cert в норме, рантайм совпадает) — смотри error.log',
                                 'next': "ssh exit-node \"docker exec 3x-ui sh -c 'tail -300 /etc/x-ui/error.log | grep -i reality | tail -20'\""})

        if states.get('stls') == 'DOWN':
            if b.get('ok') and (b.get('services') or {}).get('shadow-tls') != 'active':
                suspects.append({'rank': 5, 'protocol': 'stls',
                                 'title': f'shadow-tls на entry: {(b.get("services") or {}).get("shadow-tls")} — фронт :443 не принимает',
                                 'next': 'systemctl status shadow-tls --no-pager; journalctl -u shadow-tls -n 40 --no-pager'})
            if _short('inbound-8444'):
                suspects.append({'rank': 20, 'protocol': 'stls',
                                 'title': f'shadowsocks hot-apply drift (Unknown account type: ...ServerConfig) — '
                                          f'{_short("inbound-8444")}; restart xray',
                                 'next': restart_next(c)})
            if not any(s['protocol'] == 'stls' for s in suspects):
                suspects.append({'rank': 40, 'protocol': 'stls',
                                 'title': 'inbound-8444 / shadow-tls мост — смотри error.log на exit',
                                 'next': "ssh exit-node \"docker exec 3x-ui sh -c 'tail -300 /etc/x-ui/error.log | grep -i shadowsocks | tail -20'\""})

        if states.get('ws') == 'DOWN':
            if _short('inbound-2053'):
                suspects.append({'rank': 20, 'protocol': 'ws',
                                 'title': f'panel hot-apply drift — inbound-2053: {_short("inbound-2053")}; restart xray',
                                 'next': restart_next(c)})
            else:
                suspects.append({'rank': 40, 'protocol': 'ws',
                                 'title': 'ws-путь (CF/entry 3x-ui → exit inbound-2053) — смотри error.log',
                                 'next': "ssh exit-node \"docker exec 3x-ui sh -c 'tail -300 /etc/x-ui/error.log | grep -iE \\\"httpupgrade|websocket|2053\\\" | tail -20'\""})

        for tag in ('hy2', 'hy2t'):
            if states.get(tag) in ('DOWN', 'DEGRADED'):
                found = (_hy2_suspects(tag, b, c, exit_hop)
                         + _hy2_cert_suspects(tag, fresh, findings_by_key))
                if not found and states.get(tag) == 'DOWN':
                    unit = HYSTERIA_UNIT[tag]
                    found = [{'rank': 40, 'protocol': tag,
                              'title': f'{unit} активен, NAT и hop на месте — смотри auth ↔ bot /api/{ "hy2" if tag == "hy2" else "hy2t"}/auth',
                              'next': f"ssh exit-node \"journalctl -u {unit} -n 60 --no-pager | grep -iE 'auth|error|fail' | tail -20\""}]
                suspects.extend(found)

        if states.get(probe_rules.SSH_TAG) == 'DOWN':
            # The SSH emergency path (E4): the probe user does not get in or
            # cannot forward. The findings exit_server:ssh-exit and
            # exit_sync:ssh-exit name a dead container or a stuck user sync.
            suspects.append({'rank': 40, 'protocol': probe_rules.SSH_TAG,
                             'title': 'SSH-выход на exit не пускает пробного пользователя — контейнер ssh-exit, '
                                      'его синхронизация пользователей, SSH_HOST_KEY / SSH_USER_SECRET в '
                                      '/opt/vpn-bot/.env на entry против сервера, порт в файрволе exit',
                             'next': "ssh exit-node 'docker ps -a --filter name=ssh-exit; "
                                     "docker logs --tail 40 ssh-exit; "
                                     "journalctl -u ssh-exit-sync -n 20 --no-pager'"})
        if (states.get(probe_rules.SSH_ENTRY_TAG) == 'DOWN'
                and states.get(probe_rules.SSH_TAG) in ('OK', 'DEGRADED')):
            # The same server answers directly: what is left is the relay
            # on entry (when both are down, the ssh suspect above names it).
            suspects.append({'rank': 40, 'protocol': probe_rules.SSH_ENTRY_TAG,
                             'title': 'SSH через entry молчит, а напрямую на exit пускает — ретранслятор '
                                      f'{SSH_RELAY} на entry: контейнер, порт SSH_ENTRY_PORT, файрвол entry',
                             'next': f"docker ps -a --filter name={SSH_RELAY}; docker logs --tail 30 {SSH_RELAY}; "
                                     "grep SSH_ENTRY_PORT /opt/vpn-bot/.env; ufw status | head -20"})

        rows_cmd = ('docker exec vpn-bot python3 -c "import sqlite3; c=sqlite3.connect(\'/var/lib/vpn-bot/bot.db\'); '
                    '[print(r) for r in c.execute(\\"SELECT ts,target_domain,status,latency_ms,error_msg FROM outbound_health '
                    'WHERE outbound_tag=\'%s\' ORDER BY ts DESC LIMIT 20\\")]"')
        for tag in probed:
            if states.get(tag) != 'DEGRADED':
                continue
            reason = protocols[tag].get('degraded_reason')
            if reason in ('audit', 'layer_c'):
                continue                # the audit / hop-rule suspect above names it
            if reason == 'dark_run':
                suspects.append({'rank': 35, 'protocol': tag,
                                 'title': f'{tag}: последний прогон проб без единого ok при живых прошлых — '
                                          'возможное НАЧАЛО падения (< 45 мин); смотри status/error_msg свежих строк',
                                 'next': rows_cmd % tag})
            else:
                suspects.append({'rank': 60, 'protocol': tag,
                                 'title': f'{tag} деградирован (туннель жив, ok ниже половины нормы) — смотри какие домены падают',
                                 'next': rows_cmd % tag})

    if not a_ok and not pipeline_stale:
        suspects.append({'rank': 2, 'protocol': '*',
                         'title': f'слой A (бот/пробы/аудит) недоступен: {a.get("error") or "?"} — '
                                  'без него вердикт по протоколам не строится',
                         'next': "docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' vpn-bot; docker logs --tail 40 vpn-bot"})
    if not b_ok:
        suspects.append({'rank': 50, 'protocol': '*',
                         'title': f'слой B (entry: systemd/docker/iptables) недоступен: {b.get("error") or "?"} — '
                                  'entry NAT для hy2/hy2t не проверен',
                         'next': 'iptables -t nat -S PREROUTING | head; systemctl is-active shadow-tls haproxy'})
    if not c_ok:
        suspects.append({'rank': 50, 'protocol': '*',
                         'title': f'слой C (exit по ssh) недоступен: {c.get("error") or "?"} — '
                                  'рантайм xray/hysteria/cert не проверены',
                         'next': 'ssh -o BatchMode=yes -o ConnectTimeout=8 exit-node uptime'})

    # Several rules can name the same (protocol, cause); the operator
    # must see each once. Stable sort keeps the first (highest-ranked)
    # occurrence, then renumber so the list reads 1..N.
    suspects.sort(key=lambda s: s['rank'])
    seen, unique = set(), []
    for s in suspects:
        ident = (s['protocol'], s['title'])
        if ident in seen:
            continue
        seen.add(ident)
        unique.append(s)
    suspects[:] = unique
    for i, s in enumerate(suspects, 1):
        s['rank'] = i

    # --- verdict + exit code ---------------------------------------------------
    exit_code = exit_code_for(states)
    verdict = _verdict_line(protocols, states, all_dark, pipeline_stale, a_ok, stale_min)

    health = a.get('health') or {}
    return {
        'verdict': verdict,
        'exit_code': exit_code,
        'protocols': protocols,
        'suspects': suspects,
        'findings': findings,
        'unjudged': unjudged_for(layers, now),
        'certs': cert_lines(layers, now),
        # The bot's monthly renewal asks (§87, bot/services/exit_users.py).
        'user_sync': user_sync_state(c),
        'layers': {
            'a': 'ok' if a_ok else f'FAILED: {a.get("error") or "нет данных"}',
            'b': 'ok' if b.get('ok') else f'FAILED: {b.get("error") or "нет данных"}',
            'c': 'ok' if c_ok else f'FAILED: {c.get("error") or "нет данных"}',
        },
        'context': {
            'bot_version': health.get('version'),
            'bot_health': health.get('status') or health.get('error'),
            'recent_alerts': a.get('alerts') or [],
            'audit_rc': audit['rc'],
            'audit_lines': ((a.get('audit') or {}).get('lines') or [])[:6],
            'free_ram_mb': c.get('free_ram_mb'),
            'probe_newest_ts': newest,
            'generated_at': now.isoformat(timespec='seconds'),
        },
    }


def exit_code_for(states: Dict[str, str]) -> int:
    """0 all OK / 1 any DEGRADED or DOWN / 2 cannot assess.

    Precedence: a definite failure anywhere wins (1) — even when probes
    are blind, a dead hysteria-turbo is still a fact. 0 requires EVERY
    protocol to be OK; any UNKNOWN (layer A failed, stale pipeline, exit
    unreachable for hy2t) is 2, because "we could not look" must never
    read as a pass — that is precisely how four days went by. OFF
    (switched off in the cascade) is left out."""
    vals = [states.get(t) for t in REPORT_ORDER if t in states and states.get(t) != 'OFF']
    if any(v in ('DOWN', 'DEGRADED') for v in vals):
        return 1
    if vals and all(v == 'OK' for v in vals):
        return 0
    return 2


def _verdict_line(protocols, states, all_dark, pipeline_stale, a_ok, stale_min) -> str:
    switched_off = [t for t in REPORT_ORDER if states.get(t) == 'OFF']
    off_tail = f'; выключены в каскаде: {", ".join(switched_off)}' if switched_off else ''
    if all_dark:
        return ('ИТОГ: ВСЕ протоколы DOWN — общий канал (probe-proxy / entry→exit / exit), '
                'не отдельный inbound' + off_tail)
    if pipeline_stale:
        return f'ИТОГ: пробы не пишутся {_humanize(stale_min)} — состояние протоколов НЕИЗВЕСТНО'
    if not a_ok:
        bad = [f'{t} {states[t]}' for t in REPORT_ORDER if states.get(t) in ('DOWN', 'DEGRADED')]
        return 'ИТОГ: слой A недоступен, вердикт по пробам невозможен' + (
            f'; по exit: {", ".join(bad)}' if bad else '')
    present = [t for t in REPORT_ORDER if t in states and states[t] != 'OFF']
    if not present:
        return f'ИТОГ: вердикта нет — все протоколы выключены в каскаде ({", ".join(switched_off)})'
    bad = []
    for t in present:
        st = states.get(t)
        if st in ('DOWN', 'DEGRADED'):
            df = protocols[t].get('down_for')
            bad.append(f'{t} {st}' + (f' {df}' if df and st == 'DOWN' else ''))
        elif st == 'UNKNOWN':
            bad.append(f'{t} UNKNOWN')
    if not bad:
        # Rates for whatever was actually probed this run; anything judged
        # from layer C alone (hy2t without rows) is named as such.
        rates = ', '.join(f'{t} {protocols[t].get("ok_rate")}' for t in present
                          if protocols[t].get('probe_coverage'))
        unprobed = [t for t in present if not protocols[t].get('probe_coverage')]
        tail = f'; {", ".join(unprobed)} active, без проб' if unprobed else ''
        return f'ИТОГ: все протоколы OK ({rates}{tail}){off_tail}'
    rest_ok = [t for t in present if states.get(t) == 'OK']
    tail = 'остальные OK' if len(rest_ok) == len(present) - len(bad) and rest_ok else 'остальных OK нет'
    return f'ИТОГ: {", ".join(bad)}, {tail}{off_tail}'


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def render_human(report: dict) -> str:
    out = [report['verdict']]
    ctx = report.get('context') or {}
    lay = report.get('layers') or {}
    out.append(f"Слои: A(бот/пробы/аудит) {lay.get('a')} · B(entry) {lay.get('b')} · C(exit) {lay.get('c')}"
               f" · бот {ctx.get('bot_version') or '?'}"
               + (f" · exit RAM {ctx['free_ram_mb']} MB свободно" if ctx.get('free_ram_mb') is not None else ''))
    certs = report.get('certs') or []
    if certs:
        out.append('Сертификаты: ' + '; '.join(certs))
    out.append('')
    for tag in REPORT_ORDER:
        p = (report.get('protocols') or {}).get(tag)
        if not p:
            continue
        head = f"[{tag}] {p['state']}"
        if p.get('down_for'):
            head += f" — лежит {p['down_for']}"
        out.append(head)
        for ev in p.get('evidence') or []:
            out.append(f'  {ev}')
    sus = report.get('suspects') or []
    out.append('')
    if sus:
        out.append('ПОДОЗРЕВАЕМЫЕ (по убыванию):')
        for s in sus:
            out.append(f" {s['rank']}. [{s['protocol']}] {s['title']}")
            out.append(f"    → {s['next']}")
    else:
        out.append('ПОДОЗРЕВАЕМЫЕ: нет — ничего чинить не надо')
    found = report.get('findings') or []
    if found:
        out.append('')
        out.append('НАХОДКИ (вне вердикта по протоколам):')
        for f in found:
            out.append(f" [{f.get('severity')}] {f.get('key')}: {f.get('title')}")
            out.append(f"    → {f.get('next')}")
    alerts = ctx.get('recent_alerts') or []
    if alerts:
        out.append('')
        out.append(f'Алерты за {ALERT_WINDOW_H}ч (protocol_down/dpi):')
        for row in alerts[:8]:
            row = list(row) + [None] * 5
            acked = 'квитирован' if row[4] else 'НЕ квитирован'
            out.append(f'  {row[3]} {row[1]} {row[0]} — {row[2]} ({acked})')
    return '\n'.join(out)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def post_report(url: str, report: dict, token: Optional[str] = None) -> bool:
    """POST the report (without the raw layers) to the bot's
    /api/healthcheck/report. True on a 2xx. Never raises: the report still
    goes to stdout and the exit code still tells what was found."""
    token = token or _read_env_value(BOT_ENV, 'DPI_REPORT_TOKEN') or ''
    if not token:
        print(f'healthcheck: DPI_REPORT_TOKEN not found in {BOT_ENV}', file=sys.stderr)
        return False
    body = json.dumps({k: v for k, v in report.items() if k != 'layers_raw'},
                      ensure_ascii=False, default=str).encode('utf-8')
    req = urllib.request.Request(url, data=body, method='POST', headers={
        'Content-Type': 'application/json', 'X-DPI-Token': token})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return 200 <= resp.status < 300
    except Exception as e:
        print(f'healthcheck: POST {url} failed: {e}', file=sys.stderr)
        return False


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='Deterministic protocol health check (run as root on entry).')
    ap.add_argument('--json', action='store_true', help='machine-readable report')
    ap.add_argument('--sni', default=None,
                    help=f'Reality dest to measure (default: SNI_VALUE from {BOT_ENV}, else {DEFAULT_SNI})')
    ap.add_argument('--post', default=None, metavar='URL',
                    help='POST the report to the bot (the timer: '
                         'http://127.0.0.1:8080/api/healthcheck/report); the token is '
                         f'DPI_REPORT_TOKEN from {BOT_ENV}')
    args = ap.parse_args(argv)

    sni = args.sni or _read_env_value(BOT_ENV, 'SNI_VALUE') or DEFAULT_SNI
    if not re.fullmatch(r'[A-Za-z0-9.-]+', sni):     # it is interpolated into a remote shell line
        print(f'bad SNI value: {sni!r}', file=sys.stderr)
        return 2
    layers = collect_all(sni)
    report = assess(layers)
    if args.post:
        if not post_report(args.post, report):
            print('healthcheck: report POST failed', file=sys.stderr)
    if args.json:
        report['layers_raw'] = layers
        print(json.dumps(report, ensure_ascii=False, indent=1, default=str))
    else:
        print(render_human(report))
    return report['exit_code']


if __name__ == '__main__':
    sys.exit(main())
