#!/usr/bin/env bash
# Install the bot's watchdog on DE (IMPROVEMENT_PLAN G8 step 1; AGENTS.md §83;
# docs/runbooks/bot_watchdog.md). Run as root from a copy of the repo:
#
#     bash install_bot_watchdog.sh --exit-url URL --pin FILE [--enable]
#     bash install_bot_watchdog.sh [--enable]     # update: the config, the pin and the key stay
#     bash install_bot_watchdog.sh --disable      # stop the timer; nothing else changes
#     bash install_bot_watchdog.sh --fingerprint  # the key's sha256 again; nothing changes
#
#   --exit-url URL   the bot's /health through exit: the subscription mirror,
#                    https://<mirror>/health
#   --pin FILE       the hop's certificate (on entry: hop_tls.py show --pem),
#                    the only trust anchor of the path through DE's tunnel
#   --tunnel-port N  the loopback port DE's tunnel forwards to the bot
#                    (default 18448, the -L of nekovpn-revssh-de.service)
#
# The timer runs a root-owned COPY of scripts/bot_watchdog.py in
# /usr/local/lib/nekovpn-bot-watchdog. Re-run after the script changes.
# `nekovpn-bot-watchdog check | fingerprint | say-test | clear-manual` runs the
# same copy by hand.
#
# No token is asked for here and none is printed. The watchdog bot's token
# comes from the dashboard (Settings -> «Сторож бота»): the watchdog fetches
# it over the tunnel with the key this installer makes. The key never leaves
# this host; the bot is given its sha256, which is printed below.
#
# DE hosts other people's services: this touches only its own directories,
# its own two units and nothing else. It installs no package and makes no user.
set -euo pipefail

LIB_DIR="${BW_LIB_DIR:-/usr/local/lib/nekovpn-bot-watchdog}"
CONF_DIR="${BW_CONF_DIR:-/etc/nekovpn-bot-watchdog}"
UNIT_DIR="${BW_UNIT_DIR:-/etc/systemd/system}"
BIN="${BW_BIN:-/usr/local/sbin/nekovpn-bot-watchdog}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE=nekovpn-bot-watchdog.service
TIMER=nekovpn-bot-watchdog.timer
SCRIPT="$SRC/scripts/bot_watchdog.py"

die() { echo "ERROR: $*" >&2; exit 1; }
usage() {
    echo "usage: $0 [--exit-url URL --pin FILE] [--tunnel-port N] [--enable]" >&2
    echo "       $0 --disable | --fingerprint" >&2
    exit 2
}

mode=install enable=0 exit_url='' pin='' port=18448 port_given=0
while [ $# -gt 0 ]; do
    case "$1" in
        --exit-url) [ $# -ge 2 ] || usage; exit_url="$2"; shift 2 ;;
        --pin) [ $# -ge 2 ] || usage; pin="$2"; shift 2 ;;
        --tunnel-port) [ $# -ge 2 ] || usage; port="$2"; port_given=1; shift 2 ;;
        --enable) enable=1; shift ;;
        --disable) mode=disable; shift ;;
        --fingerprint) mode=fingerprint; shift ;;
        *) usage ;;
    esac
done

if [ "$(id -u)" != "0" ] && [ "${BW_ALLOW_NONROOT:-0}" != "1" ]; then
    die "run as root"
fi

fingerprint() {
    python3 -I "$LIB_DIR/bot_watchdog.py" fingerprint --config "$CONF_DIR/config.json"
}

if [ "$mode" = disable ]; then
    "$SYSTEMCTL" disable --now "$TIMER" >/dev/null 2>&1 || true
    echo "$TIMER stopped; nothing else changed"
    exit 0
fi
if [ "$mode" = fingerprint ]; then
    [ -f "$LIB_DIR/bot_watchdog.py" ] && [ -f "$CONF_DIR/config.json" ] \
        || die "the watchdog is not installed here"
    fingerprint
    exit 0
fi

# ---- everything is checked before anything is written ----------------------
for f in "$SCRIPT" "$SRC/systemd/$SERVICE" "$SRC/systemd/$TIMER"; do
    [ -f "$f" ] || die "missing: $f"
done
# A copy that does not even compile would fail every minute, and a watchdog
# that fails is a watchdog that says nothing.
python3 -I -c 'import sys; compile(open(sys.argv[1], "rb").read(), sys.argv[1], "exec")' \
    "$SCRIPT" || die "scripts/bot_watchdog.py does not compile"
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || die "python3 is older than 3.11"
# The unit hands the key over with LoadCredential (systemd 247+).
ver="$("$SYSTEMCTL" --version 2>/dev/null | sed -n '1s/^systemd \([0-9][0-9]*\).*/\1/p')"
[ -n "$ver" ] && [ "$ver" -ge 247 ] || die "systemd ${ver:-?} here is older than 247"

if [ -n "$exit_url" ] || [ -n "$pin" ]; then
    [ -n "$exit_url" ] && [ -n "$pin" ] || die "--exit-url and --pin go together"
    # Both land in a JSON file a root timer reads: one plain https URL and one
    # plain port, nothing that could be anything else.
    [ "${#exit_url}" -le 200 ] && [[ "$exit_url" =~ ^https://[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/health$ ]] \
        || die "--exit-url is not https://<host>[:port]/health"
    [[ "$port" =~ ^[0-9]{4,5}$ ]] && [ "$port" -ge 1024 ] && [ "$port" -le 65535 ] \
        || die "--tunnel-port is not a port from 1024 to 65535"
    [ -f "$pin" ] || die "no such file: $pin"
    grep -q -- '-----BEGIN CERTIFICATE-----' "$pin" || die "--pin is not a PEM certificate"
    if grep -q -- 'PRIVATE KEY-----' "$pin"; then
        die "--pin holds a private key: give the certificate alone (hop_tls.py show --pem)"
    fi
    python3 -I -c 'import ssl, sys; ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cafile=sys.argv[1])' \
        "$pin" 2>/dev/null || die "--pin does not load as a certificate"
elif [ "$port_given" = 1 ]; then
    # An update keeps the config as it is: a port given alone would be
    # dropped without a word.
    die "--tunnel-port goes with --exit-url and --pin: the three make the config"
elif [ ! -f "$CONF_DIR/config.json" ]; then
    echo "the first install needs --exit-url and --pin" >&2
    usage
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
if [ -n "$exit_url" ]; then
    python3 -I - "$exit_url" "$port" "$CONF_DIR/entry-hop.pem" > "$tmp/config.json" <<'PY'
import json
import sys

url, port, pin = sys.argv[1:4]
json.dump({"paths": [
    {"name": "exit", "label": "через exit (зеркало Cloudflare)", "kind": "public", "url": url},
    {"name": "de", "label": "через туннель DE", "kind": "tunnel",
     "url": f"https://127.0.0.1:{port}/health", "tls_name": "entry-hop.invalid",
     "ca_file": pin, "settings": True},
]}, sys.stdout, ensure_ascii=False, indent=1)
print()
PY
    new_config="$tmp/config.json"
else
    new_config="$CONF_DIR/config.json"
fi
python3 -I "$SCRIPT" check-config --config "$new_config" >/dev/null \
    || die "the config does not pass this script's check: re-run with --exit-url and --pin"

# ---- the writes -------------------------------------------------------------
install -d -m 0755 -o root -g root "$LIB_DIR" "$CONF_DIR"
install -m 0644 -o root -g root "$SCRIPT" "$LIB_DIR/bot_watchdog.py.new"
mv -f "$LIB_DIR/bot_watchdog.py.new" "$LIB_DIR/bot_watchdog.py"
cat > "$tmp/wrapper" <<EOF
#!/bin/sh
# nekovpn-bot-watchdog check | check-config | fingerprint | say-test | clear-manual
# (docs/runbooks/bot_watchdog.md). The runs themselves are the timer's: they
# write the state as the unit's own user.
case "\${1:-}" in
    check|check-config|fingerprint|say-test|clear-manual) ;;
    *) echo "usage: nekovpn-bot-watchdog check | check-config | fingerprint | say-test | clear-manual" >&2; exit 2 ;;
esac
exec /usr/bin/python3 -I $LIB_DIR/bot_watchdog.py "\$1" --config $CONF_DIR/config.json
EOF
install -m 0755 -o root -g root "$tmp/wrapper" "$BIN"

if [ -n "$exit_url" ]; then
    install -m 0644 -o root -g root "$pin" "$CONF_DIR/entry-hop.pem.new"
    mv -f "$CONF_DIR/entry-hop.pem.new" "$CONF_DIR/entry-hop.pem"
    install -m 0644 -o root -g root "$tmp/config.json" "$CONF_DIR/config.json"
fi
# The key is made once: a re-run must not change the fingerprint the bot holds.
# It goes from the generator into a root-only file and is never printed.
if [ ! -s "$CONF_DIR/key" ]; then
    (umask 077; python3 -I -c 'import secrets; print(secrets.token_hex(32))' > "$tmp/key")
    install -m 0600 -o root -g root "$tmp/key" "$CONF_DIR/key"
fi
# Root's own settings for the day the bot is gone; "{}" means "ask the bot".
# The unit loads the file as a credential and does not start without it: it
# is put back here whenever it is missing.
if [ ! -e "$CONF_DIR/manual-settings.json" ]; then
    printf '{}\n' > "$tmp/manual"
    install -m 0600 -o root -g root "$tmp/manual" "$CONF_DIR/manual-settings.json"
fi
install -m 0644 -o root -g root "$SRC/systemd/$SERVICE" "$UNIT_DIR/$SERVICE"
install -m 0644 -o root -g root "$SRC/systemd/$TIMER" "$UNIT_DIR/$TIMER"
"$SYSTEMCTL" daemon-reload

if [ "$enable" = 1 ]; then
    "$SYSTEMCTL" enable --now "$TIMER" >/dev/null
    echo "installed: $LIB_DIR/bot_watchdog.py, $TIMER running (every minute)"
else
    echo "installed: $LIB_DIR/bot_watchdog.py; $TIMER is not started (--enable starts it)"
fi
echo "the key's fingerprint, for the dashboard (Settings -> «Сторож бота»):"
fingerprint
if [ -n "$exit_url" ] && command -v ss >/dev/null 2>&1 \
        && ! ss -Hltn "sport = :$port" 2>/dev/null | grep -q .; then
    echo "note: nothing listens on 127.0.0.1:$port yet: the path through DE's tunnel will read" \
         "«порт закрыт» until the tunnel carries the -L forward (install_revssh.sh --role de)"
fi
echo "look once by hand: $(basename "$BIN") check"
