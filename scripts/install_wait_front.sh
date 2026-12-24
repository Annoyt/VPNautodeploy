#!/usr/bin/env bash
# Install the waiting front on ENTRY (AGENTS.md §86). Run as root from a copy
# of the repo:
#
#     bash install_wait_front.sh            # install or update
#     bash install_wait_front.sh --check    # does the installed front work?
#     bash install_wait_front.sh --remove   # stop it and take it out
#
# The front is an haproxy of its own on 2453 and 2454 that speaks first, and an
# nft table that sends users' connections to 443 and 8443 there. shadow-tls and
# the main haproxy keep their ports and are never touched: with the front
# stopped, 443 and 8443 lead straight to them again. Connections that are
# already open stay where they are when it starts. An update reloads the front
# and drops nobody; a stop closes the connections it carries.
#
# Nothing is switched on unless both services behind it are up, and a front
# an ordinary client does not get through is stopped again.
set -euo pipefail

ETC_DIR="${WF_ETC_DIR:-/etc/nekovpn-wait-front}"
UNIT_DIR="${WF_UNIT_DIR:-/etc/systemd/system}"
MAIN_CFG="${WF_MAIN_CFG:-/etc/haproxy/haproxy.cfg}"
WAIT_S="${WF_WAIT_S:-1}"     # tests: 0
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UNIT=nekovpn-wait-front.service
TABLE=nekovpn_wait_front
FILES=(haproxy.cfg speak_first.lua redirect.nft)
# public port, the front's port, the service behind it
ROUTES=("443 2453 443" "8443 2454 12443")

if [ "$(id -u)" != "0" ]; then
    echo "run as root" >&2
    exit 1
fi

# An ordinary client gets through the front, and the rules send the public
# ports to it. One line per fault, exit code 1 if any.
check() {
    local bad=0 rules route public own _
    if [ "$(systemctl is-active "$UNIT" 2>/dev/null || true)" != "active" ]; then
        echo "$UNIT is not running" >&2
        return 1
    fi
    rules="$(nft list table inet "$TABLE" 2>/dev/null || true)"
    for route in "${ROUTES[@]}"; do
        read -r public own _ <<<"$route"
        case "$(ask "$own")" in
            ok) ;;
            dead) echo "port $own speaks first, but nothing answers TLS behind it" >&2; bad=1 ;;
            *) echo "port $own does not speak first" >&2; bad=1 ;;
        esac
        if ! grep -Eq "tcp dport $public .*redirect to :$own( |\$)" <<<"$rules"; then
            echo "port $public is not sent to the front: the nft table $TABLE lacks the rule" >&2
            bad=1
        fi
    done
    if ! grep -q "tcp window set 0" <<<"$rules"; then
        echo "clients are not held back: the nft table $TABLE lacks the window rule" >&2
        bad=1
    fi
    return "$bad"
}

# A port on loopback as an ordinary client meets it: "silent" (no first line to
# a client that says nothing), "dead" (a TLS handshake after the line does not
# finish) or "ok". The name is one shadow-tls serves; haproxy has a decoy for any.
ask() {
    python3 -I - "$1" <<'PY' || true
import socket
import ssl
import sys

want, got, word = bytes.fromhex('15030100020170'), b'', 'silent'
at = ('127.0.0.1', int(sys.argv[1]))
try:
    with socket.create_connection(at, 3) as s:
        while len(got) < len(want):
            more = s.recv(len(want) - len(got))
            if not more:
                break
            got += more
    if got == want:
        word = 'dead'
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
        with socket.create_connection(at, 5) as s, ctx.wrap_socket(s, server_hostname='ya.ru'):
            word = 'ok'
except (OSError, ValueError):
    pass
print(word)
PY
}

listening() {   # port: does something listen on it, on loopback or on every address?
    ss -Hltn "( sport = :$1 )" 2>/dev/null \
        | awk -v p="$1" '{ if ($4 == "127.0.0.1:"p || $4 == "0.0.0.0:"p || $4 == "*:"p || $4 == "[::]:"p) f = 1 } END { exit !f }'
}

switch_off() {   # the ports lead straight to their services again
    systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
    nft delete table inet "$TABLE" 2>/dev/null || true
}

case "${1:-}" in
    --remove)
        switch_off
        for f in "${FILES[@]}"; do
            rm -f "${ETC_DIR:?}/${f:?}"
        done
        rmdir "${ETC_DIR:?}" 2>/dev/null || true
        rm -f "${UNIT_DIR:?}/${UNIT:?}"
        systemctl daemon-reload
        echo "removed: 443 and 8443 lead straight to their services"
        exit 0 ;;
    --check)
        check || exit 1
        echo "the front speaks first on 443 and 8443"
        exit 0 ;;
    "") ;;
    *)
        echo "usage: $0 [--check | --remove]" >&2
        exit 2 ;;
esac

for f in "${FILES[@]/#/$SRC/scripts/wait_front/}" "$SRC/systemd/$UNIT"; do
    [ -f "$f" ] || { echo "missing: $f" >&2; exit 1; }
done
# Not `haproxy -vv | grep -q`: grep's early exit would fail the pipe.
features="$(haproxy -vv 2>/dev/null || true)"
if [[ "$features" != *USE_LUA=1* ]]; then
    echo "haproxy is missing here or was built without Lua: nothing installed" >&2
    exit 1
fi

# Both files are checked before anything on the host changes.
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp:?}"' EXIT
cp "${FILES[@]/#/$SRC/scripts/wait_front/}" "$tmp/"
sed -i "s#/etc/nekovpn-wait-front/#$tmp/#" "$tmp/haproxy.cfg"
haproxy -c -q -f "$tmp/haproxy.cfg" || { echo "haproxy.cfg is not valid: nothing installed" >&2; exit 1; }
nft -c -f "$tmp/redirect.nft" || { echo "redirect.nft is not valid: nothing installed" >&2; exit 1; }

# With the redirect on, a service that is not there cuts its port off for
# everyone, not only for Russia.
for route in "${ROUTES[@]}"; do
    read -r public _ target <<<"$route"
    if ! listening "$target"; then
        echo "nothing listens on 127.0.0.1:$target, where port $public must lead: nothing installed" >&2
        exit 1
    fi
done
if ! awk '$1 == "bind" && $2 == "127.0.0.1:12443" { for (i = 3; i <= NF; i++) if ($i == "accept-proxy") f = 1 }
          END { exit !f }' "$MAIN_CFG" 2>/dev/null; then
    echo "$MAIN_CFG has no 'bind 127.0.0.1:12443 accept-proxy' (§62): nothing installed" >&2
    exit 1
fi
active="$(systemctl is-active "$UNIT" 2>/dev/null || true)"
if [ "$active" != "active" ]; then
    for route in "${ROUTES[@]}"; do
        read -r _ own _ <<<"$route"
        if listening "$own"; then
            echo "port $own is taken by something else: nothing installed" >&2
            exit 1
        fi
    done
fi

install -d -m 0755 -o root -g root "$ETC_DIR"
for f in "${FILES[@]}"; do
    install -m 0644 -o root -g root "$SRC/scripts/wait_front/$f" "$ETC_DIR/$f.new"
    mv -f "$ETC_DIR/$f.new" "$ETC_DIR/$f"
done
install -m 0644 -o root -g root "$SRC/systemd/$UNIT" "$UNIT_DIR/$UNIT"
systemctl daemon-reload
systemctl enable "$UNIT" >/dev/null 2>&1
if [ "$active" = "active" ]; then
    systemctl reload "$UNIT" || true
else
    systemctl start "$UNIT" || true
fi

# Several looks: one unanswered handshake is no reason to stop a front that
# carries users.
for look in 1 2 3 4; do
    sleep "$WAIT_S"
    check 2>"$tmp/faults" && break
    if [ "$look" = 4 ]; then
        cat "$tmp/faults" >&2
        switch_off
        echo "stopped again: 443 and 8443 lead straight to their services; journalctl -u $UNIT -n 30" >&2
        exit 1
    fi
done
echo "installed: the front speaks first on 443 and 8443"
