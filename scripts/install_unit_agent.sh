#!/usr/bin/env bash
# Install the unit agent on EXIT (IMPROVEMENT_PLAN G1; AGENTS.md §77;
# docs/runbooks/unit_agent.md). Run as root from a copy of the repo:
#
#     bash install_unit_agent.sh            # install or update; the timer is not started
#     bash install_unit_agent.sh --enable   # the same, and start the timer
#     bash install_unit_agent.sh --disable  # stop the timer; the units run on as they are
#
# The timer runs a root-owned COPY of scripts/unit_agent.py in
# /usr/local/lib/nekovpn-units, never a file another account can change
# (AGENTS.md §36). Re-run after the script changes. `nekovpn-unit-agent`
# runs the same copy by hand: new-unit, status, remove-unit.
#
# It makes no unit and touches no container: a unit comes from `new-unit`,
# and its container from the next sync. The agent talks to the bot with the
# exit reporter's settings (/etc/exit-dpi.env), which must be in place.
set -euo pipefail

LIB_DIR="${UNITS_LIB_DIR:-/usr/local/lib/nekovpn-units}"
UNIT_DIR="${UNITS_UNIT_DIR:-/etc/systemd/system}"
SPEC_DIR="${UNITS_SPEC_DIR:-/etc/nekovpn-units}"
STATE_DIR="${UNITS_STATE_DIR:-/var/lib/nekovpn-units}"
BIN="${UNITS_BIN:-/usr/local/sbin/nekovpn-unit-agent}"
DPI_ENV="${UNITS_DPI_ENV:-/etc/exit-dpi.env}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVICE=nekovpn-unit-agent.service
TIMER=nekovpn-unit-agent.timer

die() { echo "ERROR: $*" >&2; exit 1; }

if [ "$(id -u)" != "0" ] && [ "${UNITS_ALLOW_NONROOT:-0}" != "1" ]; then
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
    echo "$TIMER stopped; the units run on as they are (remove-unit takes one away)"
    exit 0
fi

for f in "$SRC/scripts/unit_agent.py" "$SRC/systemd/$SERVICE" "$SRC/systemd/$TIMER"; do
    [ -f "$f" ] || die "missing: $f"
done
# A copy that does not even compile would fail every minute.
python3 -I -c 'import sys; compile(open(sys.argv[1], "rb").read(), sys.argv[1], "exec")' \
    "$SRC/scripts/unit_agent.py" || die "scripts/unit_agent.py does not compile"
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' \
    || die "python3 is older than 3.11"
command -v docker >/dev/null || die "no docker here"
# The reporter's settings are the agent's: read as data, never sourced.
[ -f "$DPI_ENV" ] || die "$DPI_ENV is missing: the exit reporter's settings (§53) come first"
grep -qE '^DPI_REPORT_TOKEN=.+' "$DPI_ENV" || die "$DPI_ENV has no DPI_REPORT_TOKEN"

install -d -m 0755 -o root -g root "$LIB_DIR"
install -m 0644 -o root -g root "$SRC/scripts/unit_agent.py" "$LIB_DIR/unit_agent.py.new"
mv -f "$LIB_DIR/unit_agent.py.new" "$LIB_DIR/unit_agent.py"
tmp="$(mktemp)"
printf '#!/bin/sh\n# nekovpn-unit-agent new-unit | status | remove-unit (docs/runbooks/unit_agent.md)\nexec /usr/bin/python3 -I %s/unit_agent.py "$@"\n' \
    "$LIB_DIR" > "$tmp"
install -m 0755 -o root -g root "$tmp" "$BIN"
rm -f "$tmp"
# The Reality private keys live in the spec; the units' configs in the state.
install -d -m 0700 -o root -g root "$SPEC_DIR"
install -d -m 0711 -o root -g root "$STATE_DIR"
install -m 0644 -o root -g root "$SRC/systemd/$SERVICE" "$UNIT_DIR/$SERVICE"
install -m 0644 -o root -g root "$SRC/systemd/$TIMER" "$UNIT_DIR/$TIMER"
"$SYSTEMCTL" daemon-reload

if [ "$mode" = enable ]; then
    "$SYSTEMCTL" enable --now "$TIMER" >/dev/null
    echo "installed: $LIB_DIR/unit_agent.py, $TIMER running (every minute)"
else
    echo "installed: $LIB_DIR/unit_agent.py; $TIMER is not started (--enable starts it)"
fi
