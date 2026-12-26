#!/usr/bin/python3 -I
"""DE takes the list of whom to let into stls while exit is down (AGENTS.md §71).

The forced command of exit's push key in root's ``authorized_keys``: whoever
logs in with that key gets this and nothing else. The list comes on stdin
(scripts/de_backup_push.py sends it every five minutes):

    {"method": …, "password": <server key>, "clients": [{"email": …, "password": …}, …]}

and becomes the config of ``nekovpn-de-backup``: Shadowsocks-2022 on
127.0.0.1:18444, where people arrive by the DE -> entry tunnel once entry's
haproxy finds exit's down. Only the people and the keys are exit's: the
inbound, the ways out and what is closed are written here, so a compromised
exit cannot open anything else on this host. One thing wrong with the list,
and all of it is refused; the spare goes on with the one it has.

The spare is restarted only when its config changed: a restart cuts whoever is
on it. The answer is one line without names or keys: ``installed N clients,
backup active``, ``unchanged, N clients, backup active`` or ``refused: <why>``.
A spare that does not take connections is ``backup down``.

Stdlib only (DE runs Python 3.11); scripts/install_de_backup.sh --role de
installs it.
"""

import base64
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time

DIR = "/etc/nekovpn-de-backup"
CFG = os.path.join(DIR, "config.json")
PORT = 18444                            # the end of the tunnel's -R (nekovpn-revssh-de)
UNIT = "nekovpn-de-backup"
XRAY = "/usr/local/x-ui/bin/xray-linux-amd64"       # DE's own panel's
ENV = {"XRAY_LOCATION_ASSET": os.path.dirname(XRAY), "PATH": "/usr/sbin:/usr/bin:/sbin:/bin"}
KEY_BYTES = {"2022-blake3-aes-128-gcm": 16, "2022-blake3-aes-256-gcm": 32}
NAME = re.compile(r"[A-Za-z0-9_.@+-]{1,128}")
UP_WITHIN_S = 10


def refuse(why: str):
    print("refused: " + why)
    sys.exit(1)


def run(*command):
    return subprocess.run(command, capture_output=True, text=True, env=ENV, timeout=30)


def fits(key, size: int) -> bool:
    try:
        return isinstance(key, str) and len(base64.b64decode(key, validate=True)) == size
    except ValueError:
        return False


def read_list(raw: bytes):
    """(method, server key, clients), or a refusal that names nobody."""
    try:
        doc = json.loads(raw)
    except ValueError:
        refuse("not json")
    if not isinstance(doc, dict) or doc.get("method") not in KEY_BYTES:
        refuse("method")
    method, server_key, clients = doc["method"], doc.get("password"), doc.get("clients")
    size = KEY_BYTES[method]
    if not fits(server_key, size):
        refuse("server key")
    if not isinstance(clients, list) or not 1 <= len(clients) <= 5000:
        refuse("client list")
    out = {}
    for client in clients:
        name, key = (client.get("email"), client.get("password")) if isinstance(client, dict) else (None, None)
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in out:
            refuse("client name")
        if not fits(key, size):
            refuse("client key")
        out[name] = key
    return method, server_key, [{"email": n, "password": k} for n, k in out.items()]


def own_addresses() -> list:
    """This host's public addresses, asked of the host: they stay right when
    DE moves."""
    r = run("hostname", "-I")           # all but loopback and link-local
    try:
        found = {ipaddress.ip_address(a) for a in r.stdout.split()}
    except ValueError:
        found = set()
    if r.returncode != 0 or not found:
        refuse("this host's own addresses do not read")
    return sorted(str(a) for a in found if a.is_global)


def spare_config(method: str, server_key: str, clients: list, own: list) -> dict:
    direct = {"domainStrategy": "AsIs"}
    if own:
        # People on the spare have no business with this host's panel, proxy
        # or other services, and its firewall does not see a connection from
        # the host to itself. A routing rule would see what the client asked
        # for, and a name that points here gets past it; this sees the address
        # xray dials. Private addresses freedom refuses by itself (§52).
        direct["finalRules"] = [{"action": "block", "ip": own}]
    return {
        "log": {"loglevel": "warning", "access": "none"},
        "inbounds": [{
            "tag": "stls-backup", "listen": "127.0.0.1", "port": PORT, "protocol": "shadowsocks",
            "settings": {"method": method, "password": server_key, "network": "tcp,udp",
                         "clients": clients},
            "sniffing": {"enabled": True, "destOverride": ["http", "tls"]},
        }],
        "outbounds": [
            {"tag": "direct", "protocol": "freedom", "settings": direct},
            {"tag": "blocked", "protocol": "blackhole", "settings": {}},
        ],
        # The guards of DE's own xray (§52): its API, metrics and Bot API.
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"type": "field", "port": "62789,11111,8081", "outboundTag": "blocked"},
            {"type": "field", "ip": ["geoip:private"], "outboundTag": "blocked"},
            {"type": "field", "protocol": ["bittorrent"], "outboundTag": "blocked"},
        ]},
    }


def listens() -> bool:
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=2).close()
        return True
    except OSError:
        return False


def main() -> int:
    method, server_key, clients = read_list(sys.stdin.buffer.read(4_000_000))
    config = spare_config(method, server_key, clients, own_addresses())
    data = (json.dumps(config, indent=1) + "\n").encode()
    try:
        with open(CFG, "rb") as f:
            changed = f.read() != data
    except FileNotFoundError:
        changed = True
    if changed:
        fd, tmp = tempfile.mkstemp(dir=DIR, prefix=".config.", suffix=".json")  # 0600
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            r = run(XRAY, "run", "-test", "-c", tmp)
            if r.returncode != 0:
                said = (r.stdout + r.stderr).strip().splitlines() or [f"exit {r.returncode}"]
                refuse("xray -test: " + said[-1][:200])
            os.replace(tmp, CFG)
        except BaseException:
            os.unlink(tmp)
            raise
    up = listens()
    if changed or not up:
        run("systemctl", "restart", UNIT)
        # systemd calls a unit active that dies right after every start.
        until = time.monotonic() + UP_WITHIN_S
        while not (up := listens()) and time.monotonic() < until:
            time.sleep(0.25)
    print(f"{'installed' if changed else 'unchanged,'} {len(clients)} clients, "
          f"backup {'active' if up else 'down'}")
    return 0 if up else 1


if __name__ == "__main__":
    sys.exit(main())
