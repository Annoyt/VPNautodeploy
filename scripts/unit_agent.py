#!/usr/bin/env python3
"""Units on exit: each protocol in a container of its own, its users from the
bot (IMPROVEMENT_PLAN G1, AGENTS.md §77).

A unit is one xray, pinned by digest, in its own container, with one inbound.
The agent runs as root from a systemd timer every minute (``sync``):

1. Reads the units' specs from ``/etc/nekovpn-units/units.json`` (root-only:
   the Reality private keys live there and nowhere else; the bot gets the
   public half in the report).
2. Asks the bot which users each unit carries: ``GET /api/units/users``.
   Step 1 of the plan: the testers (``app_settings.unit_testers``).
3. Keeps each unit's container as its spec says. A user added or removed
   goes through xray's API (``adu``/``rmu``): no restart, nobody else is
   cut. A session already open stays open: xray never cuts one, and the panel
   does not either. A changed spec (port, keys, short ids, image) recreates
   the container: its counters are read first, the previous config is kept
   to roll back to.
4. Reads each unit's per-user traffic (``statsquery -reset``) and who is
   online from which addresses (``statsonlineiplist``) and posts both to the
   bot (``POST /api/units/report``). Traffic waits in a spool until the bot
   acknowledges its batch; the bot counts a batch once, by its id.

When the bot does not answer, users stay as they are. An empty list from the
bot never empties a unit that has users (UNIT_ALLOW_EMPTY=1 lets it). A unit
that is gone from the spec is left alone and reported as ``orphan``:
containers go only by ``remove-unit``.

Users are named in xray by a label, ``n`` + 12 hex of sha256(uuid) (the SSH
exit's name for the same user, bot/services/ssh_exit.py): what xray logs and
counts under, no address or chat id.

Stdlib only (exit runs Python 3.13); nothing is imported from the bot.

Environment (systemd reads /etc/exit-dpi.env and /etc/nekovpn-units.env as
data; no shell ever sources them):
    BOT_URL           default https://130.49.146.10:8448, the hop's listener.
                      Plain http only to loopback.
    BOT_CA_FILE       default /etc/nekovpn-hop/entry-hop.pem: the ONLY trust
                      anchor. Empty = the system's CAs (a public BOT_URL).
    DPI_REPORT_TOKEN  the exit reporters' token; without it nothing runs.
    UNIT_NODE         this node's name in the bot, default ``exit``.
    UNIT_SPEC         default /etc/nekovpn-units/units.json.
    UNIT_STATE_DIR    default /var/lib/nekovpn-units.
    UNIT_ALLOW_EMPTY  1 = the bot's empty list may empty a unit.

Commands:
    sync                      what the timer runs
    status                    the units, their containers and public params
    new-unit --name N --port P --dest HOST:PORT --sni NAME[,NAME…]
             [--short-ids K] [--image IMG] [--memory 96m] [--publish ADDR]
             [--no-proxy-protocol]
                              a VLESS + Reality unit with fresh keys; the next
                              sync starts it
    remove-unit --name N      counters read, container and state removed
"""

import argparse
import fcntl
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse

log = logging.getLogger("unit-agent")

DEFAULT_BOT_URL = "https://130.49.146.10:8448"
DEFAULT_CA_FILE = "/etc/nekovpn-hop/entry-hop.pem"
DEFAULT_SPEC = "/etc/nekovpn-units/units.json"
DEFAULT_STATE_DIR = "/var/lib/nekovpn-units"
LOCK_FILE = "/run/nekovpn-unit-agent.lock"
# xray 26.6.22, the exit's own version (setup_xhr_exit.sh), pinned by digest:
# mihomo does not keep Reality compatible with 26.7.11 and later.
DEFAULT_IMAGE = ("ghcr.io/xtls/xray-core:26.6.22@sha256:"
                 "7ec1ff2ea903a1e0999ada29557eadec1447588a59fd3afae64b46f9ae4b7953")
XRAY_UID = 65532          # the image's own unprivileged user
# Settings of the container's own network namespace; the host keeps its own.
# The buffers: left alone, the kernel lets one connection hold 4-6 MB, and
# exit's 1 GB gives all the connections of the host 52 MB together before it
# squeezes every one of them. In a copy of exit (2026-12-24) eight downloads
# of one user left another 4 of its 48 Mbit/s, and a connection like exit's
# ssh tunnel to entry 1 of 407. Half a megabyte still carries about 60 Mbit/s
# from a site 35 ms away, one connection. Never for the whole host: the
# tunnel is one connection for all of entry's users and needs the room.
IPV6_OFF = "net.ipv6.conf.all.disable_ipv6=1"
SYSCTLS = (IPV6_OFF,
           "net.ipv4.tcp_rmem=4096 131072 524288",
           "net.ipv4.tcp_wmem=4096 16384 524288")
API_PORT = 10085          # xray's API on the container's own loopback
INBOUND_TAG = "unit-in"
CONTAINER_PREFIX = "unit-"
VISION = "xtls-rprx-vision"

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
LABEL_RE = re.compile(r"^n[0-9a-f]{12}$")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DIGEST_RE = re.compile(r"^[A-Za-z0-9.:/_-]+@sha256:[0-9a-f]{64}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})+$")
SID_RE = re.compile(r"^(?:[0-9a-f]{2}){1,8}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
MEMORY_RE = re.compile(r"^[0-9]{2,5}m$")

# Ports the exit already uses: a unit on one of them would not start, or
# worse, would start in place of what is there (AGENTS.md §52, §56, §64).
RESERVED_PORTS = frozenset({22, 80, 443, 2026, 2096, 8400, 8402, 8443, 8444, 8888,
                            9443, 9979, 10085, 11111, 19460, 22022, 62789})

CONNECT_TIMEOUT_S = 15.0
DOCKER_TIMEOUT_S = 60.0
MAX_ANSWER_BYTES = 4 * 1024 * 1024
REPORT_MAX_BYTES = 400 * 1024     # the bot takes 512 KB
MAX_SPOOL_BATCHES = 7 * 1440      # a week of minutes while the bot is away
RETRY_FAILED_S = 30 * 60          # a new spec that failed on a running unit


class SpecError(Exception):
    """units.json is unusable: nothing runs."""


class BotError(Exception):
    """The bot did not answer, or answered something unusable."""


class UnitError(Exception):
    """One unit failed; the others go on."""


class RolledBack(UnitError):
    """A new spec failed and the previous config runs again."""


def label_for(uuid: str) -> str:
    """The user's name inside xray (bot/services/ssh_exit.py username_for)."""
    return "n" + hashlib.sha256(str(uuid).encode("utf-8")).hexdigest()[:12]


def container_name(unit: str) -> str:
    return CONTAINER_PREFIX + unit


# ------------------------------------------------------------------ specs ---

def check_spec(raw) -> dict:
    """A unit's spec, checked; SpecError says what is wrong (never a key)."""
    if not isinstance(raw, dict):
        raise SpecError("a unit spec is not an object")
    name = raw.get("name")
    if not (isinstance(name, str) and NAME_RE.match(name)):
        raise SpecError(f"unit name {name!r}: lowercase letters, digits and '-', 32 at most")
    where = f"unit {name}"
    if raw.get("kind") != "vless-reality":
        raise SpecError(f"{where}: kind {raw.get('kind')!r}; only 'vless-reality' so far")
    port = raw.get("port")
    if type(port) is not int or not 1024 <= port <= 65535 or port in RESERVED_PORTS:
        raise SpecError(f"{where}: port {port!r} is not a free port above 1023")
    if port == API_PORT:
        raise SpecError(f"{where}: port {port} is the port of xray's own API")
    dest = raw.get("dest")
    host, _, dport = (dest or "").rpartition(":") if isinstance(dest, str) else ("", "", "")
    if not ((HOST_RE.match(host) or _is_address(host.strip("[]")))
            and dport.isdigit() and 0 < int(dport) < 65536):
        raise SpecError(f"{where}: dest {dest!r} is not host:port")
    names = raw.get("server_names")
    if not (isinstance(names, list) and names and all(isinstance(n, str) and HOST_RE.match(n)
                                                    for n in names)):
        raise SpecError(f"{where}: server_names must be a list of host names")
    for k in ("private_key", "public_key"):
        if not (isinstance(raw.get(k), str) and KEY_RE.match(raw[k])):
            raise SpecError(f"{where}: {k} is not an x25519 key")
    sids = raw.get("short_ids")
    if not (isinstance(sids, list) and sids and all(isinstance(s, str) and SID_RE.match(s)
                                                   for s in sids)):
        raise SpecError(f"{where}: short_ids must be hex strings of 2 to 16 characters")
    image = raw.get("image", DEFAULT_IMAGE)
    if not (isinstance(image, str) and DIGEST_RE.match(image)):
        raise SpecError(f"{where}: image must be pinned by digest (…@sha256:<64 hex>)")
    memory = raw.get("memory", "96m")
    if not (isinstance(memory, str) and MEMORY_RE.match(memory)):
        raise SpecError(f"{where}: memory like '96m'")
    publish = raw.get("publish", "127.0.0.1")
    try:
        ipaddress.ip_address(publish)
    except (ValueError, TypeError):
        raise SpecError(f"{where}: publish {publish!r} is not an address") from None
    proxy = raw.get("proxy_protocol", True)
    if not isinstance(proxy, bool):
        raise SpecError(f"{where}: proxy_protocol is true or false")
    return {"name": name, "kind": "vless-reality", "port": port, "dest": dest,
            "server_names": list(names), "private_key": raw["private_key"],
            "public_key": raw["public_key"], "short_ids": list(sids), "image": image,
            "memory": memory, "publish": publish, "proxy_protocol": proxy}


def _is_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def load_specs(path: str) -> list:
    try:
        with open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise SpecError(f"{path} does not read as JSON: {e}") from None
    units = doc.get("units") if isinstance(doc, dict) else None
    if not isinstance(units, list):
        raise SpecError(f"{path}: no 'units' list")
    specs = [check_spec(u) for u in units]
    seen_names, seen_ports = set(), set()
    for s in specs:
        if s["name"] in seen_names:
            raise SpecError(f"unit {s['name']} twice")
        if s["port"] in seen_ports:
            raise SpecError(f"port {s['port']} twice")
        seen_names.add(s["name"])
        seen_ports.add(s["port"])
    return specs


def save_specs(path: str, specs: list) -> None:
    atomic_write(path, json.dumps({"units": specs}, indent=2, sort_keys=True) + "\n",
                 mode=0o600)


# ----------------------------------------------------------------- config ---

def inbound(spec: dict, users: dict) -> dict:
    """The unit's one inbound; ``users`` is {label: uuid}."""
    clients = [{"id": users[label], "email": label, "flow": VISION}
               for label in sorted(users)]
    return {
        "tag": INBOUND_TAG, "listen": "0.0.0.0", "port": spec["port"], "protocol": "vless",
        "settings": {"clients": clients, "decryption": "none"},
        "streamSettings": {
            "network": "tcp", "security": "reality",
            "realitySettings": {
                "show": False, "dest": spec["dest"], "serverNames": spec["server_names"],
                "privateKey": spec["private_key"], "shortIds": spec["short_ids"],
            },
            # entry's haproxy sends PROXY v2: the users' own addresses
            "sockopt": {"acceptProxyProtocol": spec["proxy_protocol"]},
        },
        # sniffed only to tell BitTorrent apart; destinations stay as sent
        "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"],
                     "routeOnly": True},
    }


def render(spec: dict, users: dict) -> dict:
    """The whole config, deterministic: the same spec and users, the same
    bytes (the same rules as setup_xhr_exit.sh's render)."""
    return {
        "log": {"loglevel": "warning", "access": "none"},
        "stats": {},
        "api": {"tag": "api", "listen": f"127.0.0.1:{API_PORT}",
                "services": ["HandlerService", "StatsService"]},
        "policy": {"levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True,
                                    "statsUserOnline": True}}},
        "inbounds": [inbound(spec, users)],
        "outbounds": [
            {"tag": "direct", "protocol": "freedom", "settings": {"domainStrategy": "UseIPv4"}},
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            # a name is resolved and its addresses checked too
            "domainStrategy": "IPIfNonMatch",
            "rules": [
                {"type": "field", "outboundTag": "block",
                 "ip": ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                        "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
                        "224.0.0.0/4", "240.0.0.0/4", "::1/128", "fc00::/7", "fe80::/10"]},
                {"type": "field", "outboundTag": "block", "protocol": ["bittorrent"]},
                {"type": "field", "outboundTag": "block", "port": "25"},
                # The API's port, by port: a name checked as public may point
                # at loopback when it is dialed, and a user who reached the API
                # could add users or reset counters.
                {"type": "field", "outboundTag": "block", "port": str(API_PORT)},
            ],
        },
    }


def dumps(obj) -> str:
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def static_hash(spec: dict) -> str:
    """What recreating the container is about: the config without its users,
    and what it is started with. Users alone change through the API."""
    blob = (dumps(render(spec, {})) + spec["image"] + spec["memory"] + spec["publish"]
            + "\n".join(SYSCTLS))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def run_params(spec: dict) -> dict:
    """What a container is started with besides its config."""
    return {"image": spec["image"], "memory": spec["memory"], "publish": spec["publish"],
            "port": spec["port"], "sysctls": list(SYSCTLS)}


def public_params(spec: dict) -> dict:
    """What a profile needs about the unit; nothing secret."""
    return {"pbk": spec["public_key"], "sids": spec["short_ids"],
            "sni": spec["server_names"], "dest": spec["dest"], "flow": VISION,
            "network": "tcp", "security": "reality", "port": spec["port"]}


def users_in_config(path: str) -> dict:
    """{label: uuid} of a config file on disk; {} when there is none."""
    try:
        with open(path) as f:
            cfg = json.load(f)
        clients = cfg["inbounds"][0]["settings"]["clients"]
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        raise UnitError(f"{path} does not read ({e.__class__.__name__})") from None
    return {c["email"]: c["id"] for c in clients}


# ------------------------------------------------------------------ files ---

def readable_mode() -> int:
    """A file the unit's container reads: its user's alone when root sets it
    up (prod); world-readable for a test run as an ordinary user, which
    cannot give a file to the image's user."""
    return 0o400 if os.geteuid() == 0 else 0o444


def atomic_write(path: str, text: str, mode: int = 0o600, uid=None) -> None:
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        if uid is not None and os.geteuid() == 0:
            os.chown(tmp, uid, uid)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def unit_dir(state_dir: str, unit: str) -> str:
    """Mounted read-only at /etc/xray in the unit's container: the image's
    user reads it, nobody else on the host."""
    d = os.path.join(state_dir, unit)
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(d, XRAY_UID, XRAY_UID)
        os.chmod(d, 0o500)
    else:
        os.chmod(d, 0o755)
    return d


def load_spool(path: str) -> dict:
    try:
        with open(path) as f:
            doc = json.load(f)
    except FileNotFoundError:
        return {"batches": [], "failed": {}}
    except (OSError, ValueError) as e:
        # Unacknowledged traffic is in there: never overwrite it blindly.
        raise SpecError(f"{path} does not read ({e}); move it aside to start over") from None
    batches = doc.get("batches") if isinstance(doc, dict) else None
    failed = doc.get("failed") if isinstance(doc, dict) else None
    return {"batches": batches if isinstance(batches, list) else [],
            "failed": failed if isinstance(failed, dict) else {}}


def save_spool(path: str, spool: dict) -> None:
    atomic_write(path, json.dumps(spool, sort_keys=True), mode=0o600)


def add_batch(spool: dict, rows: list, now: float) -> None:
    """One batch per read; past the cap the two oldest merge into one."""
    if not rows:
        return
    spool["batches"].append({"id": secrets.token_hex(16), "ts": int(now), "rows": rows})
    while len(spool["batches"]) > MAX_SPOOL_BATCHES:
        a, b = spool["batches"][0], spool["batches"][1]
        merged = {}
        for r in a["rows"] + b["rows"]:
            m = merged.setdefault((r["unit"], r["label"]), [0, 0])
            m[0] += r["up"]
            m[1] += r["down"]
        spool["batches"][:2] = [{"id": secrets.token_hex(16), "ts": b["ts"],
                                 "rows": [{"unit": u, "label": l, "up": v[0], "down": v[1]}
                                          for (u, l), v in sorted(merged.items())]}]
        log.warning("spool over %d batches: the two oldest merged", MAX_SPOOL_BATCHES)


# ----------------------------------------------------------------- docker ---

class Docker:
    def __init__(self, binary: str = "docker"):
        self.binary = binary

    def run(self, args, timeout=DOCKER_TIMEOUT_S):
        try:
            r = subprocess.run([self.binary] + list(args), stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=timeout)
        except (OSError, subprocess.SubprocessError) as e:
            return 125, "", str(e)
        return (r.returncode, r.stdout.decode("utf-8", "replace"),
                r.stderr.decode("utf-8", "replace"))

    def inspect(self, name: str):
        """None when there is no such container."""
        rc, out, err = self.run(["inspect", "--type", "container", name])
        if rc != 0:
            if "No such" in err or "no such" in err:
                return None
            raise UnitError(f"docker inspect {name}: {last_line(err)}")
        try:
            c = json.loads(out)[0]
            state = c["State"]
            # docker calls a container that waits for its next restart running
            return {"id": c["Id"],
                    "running": bool(state.get("Running")) and not state.get("Restarting"),
                    "started_at": state.get("StartedAt") or "",
                    "restarts": int(c.get("RestartCount") or 0),
                    "labels": (c.get("Config") or {}).get("Labels") or {},
                    "image": (c.get("Config") or {}).get("Image") or ""}
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise UnitError(f"docker inspect {name}: unreadable ({e.__class__.__name__})") from None

    def api(self, name: str, *args, timeout=30.0):
        """``xray api …`` inside the unit's container: its API listens on the
        container's own loopback."""
        rc, out, err = self.run(["exec", name, "xray", "api", args[0],
                                 "-s", f"127.0.0.1:{API_PORT}"] + list(args[1:]),
                                timeout=timeout)
        if rc != 0 or "rpc error" in err or "failed" in err.lower():
            raise UnitError(f"xray api {args[0]} in {name}: {last_line(err) or f'exit {rc}'}")
        return out


def docker_error(text: str) -> str:
    """The line of docker's stderr that says what went wrong: it ends with a
    hint ("Run 'docker run --help'…") that says nothing."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for l in lines:
        if "rror" in l:
            return l[:300]
    return lines[-1][:300] if lines else ""


def last_line(text: str) -> str:
    lines = [l.strip() for l in (text or "").strip().splitlines() if l.strip()]
    return lines[-1][:300] if lines else ""


def api_json(raw: str) -> dict:
    raw = raw.strip()
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError:
        raise UnitError("xray api answered something that is not JSON") from None
    if not isinstance(doc, dict):
        raise UnitError("xray api answered something that is not an object")
    return doc


def parse_inbound_users(raw: str) -> dict:
    """{label: uuid} from ``inbounduser``."""
    out = {}
    for u in api_json(raw).get("users") or []:
        try:
            out[u["email"]] = u["account"]["id"]
        except (KeyError, TypeError):
            raise UnitError("inbounduser: an entry without email or id") from None
    return out


def parse_traffic(raw: str):
    """({label: [up, down]}, other names) from ``statsquery``. xray leaves a
    zero value out; protobuf JSON may write an int64 as a string."""
    stats = api_json(raw).get("stat") or []
    if not isinstance(stats, list):
        raise UnitError("statsquery: 'stat' is not a list")
    out, other = {}, set()
    for s in stats:
        stat = s.get("name") if isinstance(s, dict) else None
        parts = stat.split(">>>") if isinstance(stat, str) else []
        if len(parts) != 4 or parts[0] != "user" or parts[2] != "traffic" \
                or parts[3] not in ("uplink", "downlink"):
            continue
        v = s.get("value", 0)
        if isinstance(v, str) and v.isdigit():
            v = int(v)
        if type(v) is not int or v < 0:
            raise UnitError(f"statsquery: {stat} = {v!r}")
        if not LABEL_RE.match(parts[1]):
            other.add(parts[1])
            continue
        pair = out.setdefault(parts[1], [0, 0])
        pair[0 if parts[3] == "uplink" else 1] += v
    return {k: v for k, v in out.items() if v[0] or v[1]}, other


def parse_online(raw: str) -> list:
    """[{label, ips: [{ip, last_seen}]}] from ``statsonlineiplist -all``."""
    out = []
    for u in api_json(raw).get("users") or []:
        label = u.get("email") if isinstance(u, dict) else None
        if not (isinstance(label, str) and LABEL_RE.match(label)):
            continue
        ips = []
        for e in (u.get("ips") or [])[:16]:
            try:
                ip = str(ipaddress.ip_address(e["ip"]))
                seen = int(e.get("lastSeen") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            ips.append({"ip": ip, "last_seen": seen})
        if ips:
            out.append({"label": label, "ips": ips})
    return out


# -------------------------------------------------------------------- bot ---

def client_context(ca_file: str) -> ssl.SSLContext:
    """The pin as the ONLY trust anchor when there is one; the name is
    checked; TLS 1.3, as the bot's listener (hy2_auth_relay.py)."""
    if ca_file:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.load_verify_locations(cafile=ca_file)
    else:
        ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Bot:
    def __init__(self, url: str, ca_file: str, token: str, timeout: float = 30.0):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme == "http" and not _is_loopback(parts.hostname or ""):
            raise SpecError(f"BOT_URL {url} is plain http to another host (AGENTS.md §53)")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SpecError(f"BOT_URL {url!r} is not an http(s) URL")
        if not token:
            raise SpecError("DPI_REPORT_TOKEN is not set")
        self.https = parts.scheme == "https"
        self.host, self.port = parts.hostname, parts.port or (443 if self.https else 80)
        self.prefix = parts.path.rstrip("/")
        self.context = client_context(ca_file) if self.https else None
        self.token, self.timeout = token, timeout

    def _request(self, method: str, path: str, body=None):
        if self.https:
            conn = http.client.HTTPSConnection(self.host, self.port, timeout=CONNECT_TIMEOUT_S,
                                               context=self.context)
        else:
            conn = http.client.HTTPConnection(self.host, self.port, timeout=CONNECT_TIMEOUT_S)
        headers = {"X-DPI-Token": self.token, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, self.prefix + path, body=data, headers=headers)
            conn.sock.settimeout(self.timeout)
            r = conn.getresponse()
            raw = r.read(MAX_ANSWER_BYTES + 1)
        except (OSError, http.client.HTTPException, ssl.SSLError) as e:
            raise BotError(f"{method} {path}: {e.__class__.__name__}: {e}") from None
        finally:
            conn.close()
        if len(raw) > MAX_ANSWER_BYTES:
            raise BotError(f"{method} {path}: the answer is over {MAX_ANSWER_BYTES} bytes")
        if r.status != 200:
            raise BotError(f"{method} {path}: HTTP {r.status}")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise BotError(f"{method} {path}: the answer is not JSON") from None
        if not (isinstance(doc, dict) and doc.get("ok") is True):
            raise BotError(f"{method} {path}: the answer is not ok")
        return doc

    def users(self, names: list) -> dict:
        """{unit: {label: uuid}} for the units the bot answered about; a unit
        it left out is not in the result (its users stay as they are)."""
        if not names:
            return {}
        query = urllib.parse.urlencode([("unit", n) for n in names])
        doc = self._request("GET", "/api/units/users?" + query)
        units = doc.get("units")
        if not isinstance(units, dict):
            raise BotError("users: no 'units' object")
        out = {}
        for name in names:
            entry = units.get(name)
            if entry is None:
                continue
            users = entry.get("users") if isinstance(entry, dict) else None
            if not isinstance(users, list):
                raise BotError(f"users: unit {name} has no user list")
            got = {}
            for u in users:
                uuid = u.get("uuid") if isinstance(u, dict) else None
                if not (isinstance(uuid, str) and UUID_RE.match(uuid)):
                    raise BotError(f"users: unit {name} lists something that is not a uuid")
                label = label_for(uuid)
                if u.get("label") not in (None, label):
                    raise BotError(f"users: unit {name}: the bot's label for a user is not ours")
                got[label] = uuid
            out[name] = got
        return out

    def report(self, payload: dict) -> set:
        doc = self._request("POST", "/api/units/report", payload)
        acked = doc.get("acked")
        if not isinstance(acked, list):
            raise BotError("report: no 'acked' list")
        return {a for a in acked if isinstance(a, str)}


# ------------------------------------------------------------------- sync ---

class Agent:
    def __init__(self, env, docker=None, bot=None, clock=time.time):
        self.node = (env.get("UNIT_NODE") or "exit").strip()
        if not NAME_RE.match(self.node):
            raise SpecError(f"UNIT_NODE {self.node!r} is not a name")
        self.spec_path = env.get("UNIT_SPEC") or DEFAULT_SPEC
        self.state_dir = env.get("UNIT_STATE_DIR") or DEFAULT_STATE_DIR
        self.spool_path = os.path.join(self.state_dir, "spool.json")
        self.allow_empty = (env.get("UNIT_ALLOW_EMPTY") or "").strip() == "1"
        try:
            self.settle_s = float(env.get("UNIT_SETTLE_S") or 3)
        except ValueError:
            raise SpecError("UNIT_SETTLE_S is not a number of seconds") from None
        self.docker = docker or Docker(env.get("UNIT_DOCKER") or "docker")
        self._bot = bot
        self._env = env
        self.clock = clock

    @property
    def bot(self) -> Bot:
        if self._bot is None:
            self._bot = Bot((self._env.get("BOT_URL") or DEFAULT_BOT_URL).strip().rstrip("/"),
                            self._env.get("BOT_CA_FILE", DEFAULT_CA_FILE).strip(),
                            (self._env.get("DPI_REPORT_TOKEN") or "").strip())
        return self._bot

    # -- one unit ----------------------------------------------------------

    def read_traffic(self, spec: dict, spool: dict) -> None:
        """The running container's counters, read and reset, into the spool
        on disk before anything else can happen to them."""
        name = container_name(spec["name"])
        raw = self.docker.api(name, "statsquery", "-pattern", "user>>>", "-reset")
        try:
            got, other = parse_traffic(raw)
        except UnitError:
            # The counters may be reset already: the journal keeps what xray
            # said (labels and byte counts only).
            log.error("unit %s: unreadable counters, xray may have reset them: %s",
                      spec["name"], raw[:4000])
            raise
        if other:
            log.warning("unit %s: traffic of %d users the agent does not name, not counted",
                        spec["name"], len(other))
        rows = [{"unit": spec["name"], "label": lab, "up": up, "down": down}
                for lab, (up, down) in sorted(got.items())]
        add_batch(spool, rows, self.clock())
        try:
            save_spool(self.spool_path, spool)
        except OSError as e:
            log.error("unit %s: could not keep the counters (%s); not counted: %s",
                      spec["name"], e, json.dumps(rows))
            raise UnitError("spool not written") from None

    def check_config(self, spec: dict, d: str, fname: str) -> None:
        rc, out, err = self.docker.run([
            "run", "--rm", "--network", "none", "--user", f"{XRAY_UID}:{XRAY_UID}",
            "-v", f"{d}:/etc/xray:ro", spec["image"], "run", "-test", "-c", f"/etc/xray/{fname}"])
        if rc != 0:
            raise UnitError(f"xray -test failed, the live config is untouched: "
                            f"{last_line(err) or last_line(out)}")

    def start_container(self, unit: str, d: str, params: dict, static: str) -> None:
        """``params``: what the container is started with besides its config
        (run_params); a rollback passes the previous ones."""
        name = container_name(unit)
        # started before 2026-12-24: IPv6 off was all there was
        sysctls = [a for v in params.get("sysctls") or [IPV6_OFF] for a in ("--sysctl", v)]
        self.docker.run(["rm", "-f", name])
        rc, _, err = self.docker.run([
            "run", "-d", "--name", name, "--restart", "unless-stopped",
            "--label", f"nekovpn.unit={unit}", "--label", f"nekovpn.static={static}",
            "--user", f"{XRAY_UID}:{XRAY_UID}", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--memory", params["memory"], "--pids-limit", "256",
            "--log-driver", "json-file", "--log-opt", "max-size=10m", "--log-opt", "max-file=3",
            "--dns", "1.1.1.1", "--dns", "8.8.8.8", *sysctls,
            "-p", f"{params['publish']}:{params['port']}:{params['port']}/tcp",
            "-v", f"{d}:/etc/xray:ro",
            params["image"], "run", "-c", "/etc/xray/config.json"])
        if rc != 0:
            raise UnitError(f"docker run {name}: {docker_error(err)}")

    def container_up(self, unit: str) -> bool:
        """Running, and xray did not die and come back meanwhile."""
        time.sleep(self.settle_s)
        info = self.docker.inspect(container_name(unit))
        return bool(info and info["running"] and info["restarts"] == 0)

    def run_params_path(self, unit: str) -> str:
        """What the unit's running container was started with (root-only,
        outside the directory the container sees)."""
        return os.path.join(self.state_dir, f"{unit}.run.json")

    def recreate(self, spec: dict, users: dict, static: str) -> None:
        d = unit_dir(self.state_dir, spec["name"])
        # xray reads a config's format off its extension: .json last
        live, new, prev = (os.path.join(d, f) for f in ("config.json", "config.new.json",
                                                        "config.prev.json"))
        atomic_write(new, dumps(render(spec, users)), mode=readable_mode(), uid=XRAY_UID)
        self.check_config(spec, d, "config.new.json")
        try:
            with open(self.run_params_path(spec["name"])) as f:
                old_params = json.load(f)
        except (OSError, ValueError):
            old_params = None
        had_live = os.path.exists(live) and isinstance(old_params, dict)
        if had_live:
            with open(live) as f:
                atomic_write(prev, f.read(), mode=readable_mode(), uid=XRAY_UID)
        os.replace(new, live)
        params = run_params(spec)
        try:
            self.start_container(spec["name"], d, params, static)
            if self.container_up(spec["name"]):
                atomic_write(self.run_params_path(spec["name"]), json.dumps(params) + "\n")
                return
            why = "it did not stay up"
        except UnitError as e:
            why = str(e)
        rc, out, err = self.docker.run(["logs", "--tail", "20", container_name(spec["name"])])
        log.error("unit %s: the new container failed: %s%s", spec["name"], why,
                  f"; its log: {last_line(err or out)}" if rc == 0 and (err or out) else "")
        if had_live:
            os.replace(prev, live)
            try:
                # Labelled as no spec: a fixed spec recreates it at once.
                self.start_container(spec["name"], d, old_params, "rolled-back")
                back = self.container_up(spec["name"])
            except (UnitError, KeyError, TypeError):
                back = False
            if back:
                raise RolledBack(f"the new config did not come up ({why}); "
                                 f"rolled back to the previous one")
        raise UnitError(f"the container is not running ({why})")

    def apply_live(self, spec: dict, current: dict, desired: dict, keep_file=False) -> None:
        """Users through the API, then the file the next start reads; with
        ``keep_file`` the file stays as it is (it holds the previous spec,
        which runs, while a failed new one waits for its retry)."""
        name = container_name(spec["name"])
        d = unit_dir(self.state_dir, spec["name"])
        gone = sorted(l for l in current if l not in desired)
        fresh = {l: u for l, u in desired.items() if current.get(l) != u}
        if gone:
            self.docker.api(name, "rmu", f"-tag={INBOUND_TAG}", *gone)
        if fresh:
            adu = os.path.join(d, "adu.json")
            atomic_write(adu, dumps({"inbounds": [inbound(spec, fresh)]}),
                         mode=readable_mode(), uid=XRAY_UID)
            try:
                self.docker.api(name, "adu", "/etc/xray/adu.json")
            finally:
                try:
                    os.unlink(adu)
                except OSError:
                    pass
        live = parse_inbound_users(self.docker.api(name, "inbounduser", f"-tag={INBOUND_TAG}"))
        if live != desired:
            raise UnitError(f"the API left {len(live)} users where {len(desired)} were wanted")
        if not keep_file:
            atomic_write(os.path.join(d, "config.json"), dumps(render(spec, desired)),
                         mode=readable_mode(), uid=XRAY_UID)
        if gone or fresh:
            log.info("unit %s: +%d -%d users through the API, no restart",
                     spec["name"], len(fresh), len(gone))

    def sync_unit(self, spec: dict, wanted, spool: dict):
        """(status, online) of one unit; ``wanted`` is {label: uuid}, or None
        when the bot gave no list for it."""
        name = container_name(spec["name"])
        d = unit_dir(self.state_dir, spec["name"])
        static = static_hash(spec)
        info = self.docker.inspect(name)
        running = bool(info and info["running"])
        current = None
        if running:
            self.read_traffic(spec, spool)
            current = parse_inbound_users(self.docker.api(name, "inbounduser",
                                                          f"-tag={INBOUND_TAG}"))
        if current is None:
            current = users_in_config(os.path.join(d, "config.json"))
        desired = current if wanted is None else dict(wanted)
        if wanted is not None and not desired and current and not self.allow_empty:
            log.warning("unit %s: the bot lists nobody, the unit has %d users: kept "
                        "(UNIT_ALLOW_EMPTY=1 lets it)", spec["name"], len(current))
            desired = current
        changed = running and (info["labels"].get("nekovpn.static") != static
                               or info["image"] != spec["image"])
        failed = spool["failed"].get(spec["name"]) or {}
        waiting = False
        if changed and failed.get("static") == static \
                and self.clock() - float(failed.get("at") or 0) < RETRY_FAILED_S:
            # The same new spec failed a moment ago and the old config runs:
            # do not cut the unit's users every minute; users still go live.
            log.warning("unit %s: its new spec failed at %s, retried after %d min; the "
                        "previous config runs", spec["name"], int(failed["at"]),
                        RETRY_FAILED_S // 60)
            changed, waiting = False, True
        if not running or changed:
            log.info("unit %s: %s", spec["name"], "starting" if not info else
                     "not running, starting" if not running else "spec changed, recreating")
            try:
                self.recreate(spec, desired, static)
            except RolledBack:
                spool["failed"][spec["name"]] = {"static": static, "at": int(self.clock())}
                save_spool(self.spool_path, spool)
                raise
            if spool["failed"].pop(spec["name"], None) is not None:
                save_spool(self.spool_path, spool)
        elif current != desired:
            self.apply_live(spec, current, desired, keep_file=waiting)
        elif not waiting:
            on_disk = users_in_config(os.path.join(d, "config.json"))
            if on_disk != desired:
                atomic_write(os.path.join(d, "config.json"), dumps(render(spec, desired)),
                             mode=readable_mode(), uid=XRAY_UID)
        info = self.docker.inspect(name) or {}
        try:
            online = [dict(o, unit=spec["name"]) for o in
                      parse_online(self.docker.api(name, "statsonlineiplist", "-all"))]
        except UnitError as e:
            log.warning("unit %s: who is online is unknown this time: %s", spec["name"], e)
            online = []
        status = {"name": spec["name"], "kind": spec["kind"],
                  # the public params below are the new spec's, which does not run
                  "state": "spec-failed" if waiting else
                           "running" if info.get("running") else "stopped",
                  "image": spec["image"], "started_at": info.get("started_at", ""),
                  "port": spec["port"], "public": public_params(spec), "users": len(desired),
                  "mem_kb": memory_kb(info.get("id", "")), "config_hash": static}
        return status, online

    # -- a whole run -------------------------------------------------------

    def sync(self) -> int:
        specs = load_specs(self.spec_path)
        os.makedirs(self.state_dir, mode=0o711, exist_ok=True)
        spool = load_spool(self.spool_path)
        failed = False
        try:
            wanted = self.bot.users([s["name"] for s in specs])
        except BotError as e:
            log.warning("no user list from the bot, users stay as they are: %s", str(e))
            wanted = {}
        statuses, online = [], []
        for spec in specs:
            try:
                st, onl = self.sync_unit(spec, wanted.get(spec["name"]), spool)
                statuses.append(st)
                online.extend(onl)
            except (UnitError, OSError) as e:
                failed = True
                log.error("unit %s: %s", spec["name"], str(e))
                # "error" says the unit still serves its users and only this
                # round failed; the bot keeps it in the profiles (§81).
                try:
                    up = (self.docker.inspect(container_name(spec["name"])) or {}).get("running")
                except UnitError:
                    up = True                # docker did not say
                statuses.append({"name": spec["name"], "kind": spec["kind"],
                                 "state": "error" if up else "stopped",
                                 "image": spec["image"], "port": spec["port"],
                                 "public": public_params(spec), "error": str(e)[:300]})
        statuses.extend(self.orphans({s["name"] for s in specs}))
        if not self.send_report(statuses, online, spool):
            failed = True
        return 1 if failed else 0

    def orphans(self, known: set) -> list:
        rc, out, _ = self.docker.run(["ps", "-a", "--filter", "label=nekovpn.unit",
                                      "--format", "{{.Label \"nekovpn.unit\"}}"])
        if rc != 0:
            return []
        out_list = []
        for unit in sorted({l.strip() for l in out.splitlines() if l.strip()} - known):
            if NAME_RE.match(unit):
                log.warning("container %s has no spec: left alone (remove-unit removes it)",
                            container_name(unit))
                out_list.append({"name": unit, "kind": "", "state": "orphan"})
        return out_list

    def send_report(self, statuses: list, online: list, spool: dict) -> bool:
        batches, size = [], 0
        for b in spool["batches"]:
            n = len(json.dumps(b, separators=(",", ":")))
            if batches and size + n > REPORT_MAX_BYTES:
                break
            batches.append(b)
            size += n
        payload = {"node": self.node, "units": statuses, "online": online, "traffic": batches}
        try:
            acked = self.bot.report(payload)
        except BotError as e:
            log.warning("report not taken (%s); %d traffic batches wait", str(e),
                        len(spool["batches"]))
            return False
        spool["batches"] = [b for b in spool["batches"] if b.get("id") not in acked]
        try:
            save_spool(self.spool_path, spool)
        except OSError as e:
            log.error("could not drop the acknowledged batches (%s): the bot counts a batch "
                      "once, so they go again harmlessly", e)
            return False
        return True

    # -- by hand -----------------------------------------------------------

    def status(self) -> int:
        for spec in load_specs(self.spec_path):
            info = self.docker.inspect(container_name(spec["name"]))
            d = os.path.join(self.state_dir, spec["name"], "config.json")
            try:
                n = len(users_in_config(d))
            except UnitError:
                n = "?"
            state = "absent" if info is None else ("running" if info["running"] else "stopped")
            print(json.dumps({"unit": spec["name"], "container": state,
                              "started_at": (info or {}).get("started_at", ""),
                              "users_on_disk": n, "public": public_params(spec)},
                             sort_keys=True))
        return 0

    def new_unit(self, args) -> int:
        specs = load_specs(self.spec_path)
        image = args.image or DEFAULT_IMAGE
        rc, out, err = self.docker.run(["run", "--rm", "--network", "none",
                                        "--user", f"{XRAY_UID}:{XRAY_UID}", image, "x25519"])
        if rc != 0:
            raise SpecError(f"key generation failed: {last_line(err)}")
        priv = pub = None
        for line in out.splitlines():
            key, _, value = line.partition(":")
            key, value = key.strip().lower(), value.strip()
            if key in ("privatekey", "private key"):
                priv = value
            elif key in ("password (publickey)", "public key", "publickey"):
                pub = value
        raw = {"name": args.name, "kind": "vless-reality", "port": args.port,
               "dest": args.dest, "server_names": [s.strip() for s in args.sni.split(",")],
               "private_key": priv, "public_key": pub,
               "short_ids": [secrets.token_hex(8) for _ in range(args.short_ids)],
               "image": image, "memory": args.memory, "publish": args.publish,
               "proxy_protocol": not args.no_proxy_protocol}
        spec = check_spec(raw)
        if any(s["name"] == spec["name"] for s in specs):
            raise SpecError(f"unit {spec['name']} exists")
        if any(s["port"] == spec["port"] for s in specs):
            raise SpecError(f"port {spec['port']} is taken by another unit")
        os.makedirs(os.path.dirname(self.spec_path), mode=0o700, exist_ok=True)
        save_specs(self.spec_path, specs + [spec])
        print(json.dumps({"unit": spec["name"], "public": public_params(spec)}, sort_keys=True))
        return 0

    def remove_unit(self, name: str) -> int:
        specs = load_specs(self.spec_path)
        spec = next((s for s in specs if s["name"] == name), None)
        info = self.docker.inspect(container_name(name))
        spool = load_spool(self.spool_path)
        if spec and info and info["running"]:
            self.read_traffic(spec, spool)
        if info:
            rc, _, err = self.docker.run(["rm", "-f", container_name(name)])
            if rc != 0:
                raise UnitError(f"docker rm {container_name(name)}: {last_line(err)}")
        d = os.path.join(self.state_dir, name)
        for f in ("config.json", "config.prev.json", "config.new.json", "adu.json"):
            try:
                os.unlink(os.path.join(d, f))
            except FileNotFoundError:
                pass
        try:
            os.unlink(self.run_params_path(name))
        except FileNotFoundError:
            pass
        try:
            os.rmdir(d)
        except OSError:
            pass
        if spec:
            save_specs(self.spec_path, [s for s in specs if s["name"] != name])
        self.send_report([{"name": name, "kind": spec["kind"] if spec else "",
                           "state": "removed"}], [], spool)
        return 0


def memory_kb(container_id: str):
    """The container's memory from its cgroup (v2, systemd driver), or None."""
    if not re.match(r"^[0-9a-f]{64}$", container_id or ""):
        return None
    for path in (f"/sys/fs/cgroup/system.slice/docker-{container_id}.scope/memory.current",
                 f"/sys/fs/cgroup/docker/{container_id}/memory.current"):
        try:
            with open(path) as f:
                return int(f.read().strip()) // 1024
        except (OSError, ValueError):
            continue
    return None


def main(argv=None, env=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    env = os.environ if env is None else env
    p = argparse.ArgumentParser(prog="unit-agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync")
    sub.add_parser("status")
    n = sub.add_parser("new-unit")
    n.add_argument("--name", required=True)
    n.add_argument("--port", required=True, type=int)
    n.add_argument("--dest", required=True)
    n.add_argument("--sni", required=True)
    n.add_argument("--short-ids", type=int, default=2, choices=range(1, 9))
    n.add_argument("--image")
    n.add_argument("--memory", default="96m")
    n.add_argument("--publish", default="127.0.0.1",
                   help="the host's address the port is on; docker0's (172.17.0.1) for the "
                        "front on exit: docker passes loopback through a proxy of its own")
    n.add_argument("--no-proxy-protocol", action="store_true")
    r = sub.add_parser("remove-unit")
    r.add_argument("--name", required=True)
    args = p.parse_args(argv)
    try:
        agent = Agent(env)
        # Closed, and so unlocked, when the run ends: not whenever the file
        # object happens to be collected.
        with open(env.get("UNIT_LOCK") or LOCK_FILE, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                log.info("another run holds the lock; this one stops")
                return 0
            if args.cmd == "sync":
                return agent.sync()
            if args.cmd == "status":
                return agent.status()
            if args.cmd == "new-unit":
                return agent.new_unit(args)
            return agent.remove_unit(args.name)
    except (SpecError, UnitError, BotError) as e:
        log.error("%s", str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
