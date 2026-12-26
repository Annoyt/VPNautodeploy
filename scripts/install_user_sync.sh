#!/usr/bin/env bash
# Install the user sync on EXIT (AGENTS.md §87; docs/runbooks/user_sync.md).
# Run as root from a copy of the repo:
#
#     bash install_user_sync.sh            # install or update; the timer is not started
#     bash install_user_sync.sh --enable   # the same, and start the timer
#     bash install_user_sync.sh --disable  # stop the timer; the panel is left as it is
#
# The timer runs a root-owned COPY of scripts/xray_user_sync.py in
# /usr/local/lib/nekovpn-user-sync, never a file another account can change
# (AGENTS.md §36). Re-run after the script changes. `nekovpn-user-sync` runs
# the same copy by hand: status, status --names, sync.
set -euo pipefail

LIB_DIR="${USER_SYNC_LIB_DIR:-/usr/local/lib/nekovpn-user-sync}"
UNIT_DIR="${USER_SYNC_UNIT_DIR:-/etc/systemd/system}"
STATE_DIR="${USER_SYNC_STATE_DIR:-/var/lib/nekovpn-user-sync}"
BIN="${USER_SYNC_BIN:-/usr/local/sbin/nekovpn-user-sync}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE=nekovpn-user-sync.service
TIMER=nekovpn-user-sync.timer

die() { echo "ERROR: $*" >&2; exit 1; }

if [ "$(id -u)" != "0" ] && [ "${USER_SYNC_ALLOW_NONROOT:-0}" != "1" ]; then
    die "run as root"
fi
case "${1:-}" in
    '') mode=install ;;
    --enable) mode=enable ;;
    --disable) mode=disable ;;
    *) echo "usage: $0 [--enable | --disable]" >&2; exit 2 ;;
esac

if [ "$mode" = disable ]; then
    "$SYSTEMCTL" disable --now "$TIMER" >/dev/null 2>&1 || true
    # Without the state file the healthcheck knows it was taken off, not that
    # it broke. A run under way would write one after the removal: the timer's
    # is stopped, one started by hand is waited for (the lock).
    "$SYSTEMCTL" stop "$SERVICE" >/dev/null 2>&1 || true
    "$SYSTEMCTL" reset-failed "$SERVICE" >/dev/null 2>&1 || true
    if [ -d "$STATE_DIR" ]; then
        flock -w 120 "$STATE_DIR/lock" rm -f "$STATE_DIR/state.json" \
            || die "a run holds $STATE_DIR/lock; the timer is stopped, remove state.json by hand"
    fi
    echo "$TIMER stopped; whom an edit in the panel drops from Shadowsocks now stays out until xray restarts"
    exit 0
fi

for f in "$SRC/scripts/xray_user_sync.py" "$SRC/systemd/$SERVICE" "$SRC/systemd/$TIMER"; do
    [ -f "$f" ] || die "missing: $f"
done
# A copy that does not even compile would fail every minute.
python3 -I -c 'import sys; compile(open(sys.argv[1], "rb").read(), sys.argv[1], "exec")' \
    "$SRC/scripts/xray_user_sync.py" || die "scripts/xray_user_sync.py does not compile"
command -v docker >/dev/null || die "no docker here"

install -d -m 0755 -o root -g root "$LIB_DIR"
install -m 0644 -o root -g root "$SRC/scripts/xray_user_sync.py" "$LIB_DIR/xray_user_sync.py.new"
mv -f "$LIB_DIR/xray_user_sync.py.new" "$LIB_DIR/xray_user_sync.py"
tmp="$(mktemp)"
printf '#!/bin/sh\n# nekovpn-user-sync status [--names] | sync (docs/runbooks/user_sync.md)\nexec /usr/bin/python3 -I %s/xray_user_sync.py "$@"\n' \
    "$LIB_DIR" > "$tmp"
install -m 0755 -o root -g root "$tmp" "$BIN"
rm -f "$tmp"
install -m 0644 -o root -g root "$SRC/systemd/$SERVICE" "$UNIT_DIR/$SERVICE"
install -m 0644 -o root -g root "$SRC/systemd/$TIMER" "$UNIT_DIR/$TIMER"
"$SYSTEMCTL" daemon-reload

if [ "$mode" = enable ]; then
    "$SYSTEMCTL" enable --now "$TIMER" >/dev/null
    echo "installed: $LIB_DIR/xray_user_sync.py, $TIMER running (every minute)"
else
    echo "installed: $LIB_DIR/xray_user_sync.py; $TIMER is not started (--enable starts it)"
fi
