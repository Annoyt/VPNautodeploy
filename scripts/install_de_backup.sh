#!/usr/bin/env bash
# Install the spare entrance of stls on DE, and on EXIT the job that keeps its
# list of people (AGENTS.md §71; docs/runbooks/de_backup.md). Run as root from
# a copy of the repo:
#
#   on exit
#     bash install_de_backup.sh --role exit --de ADDR --host-key 'ssh-ed25519 AAAA…'
#     bash install_de_backup.sh --role exit             # update; the address and the pin stay
#     bash install_de_backup.sh --role exit --de ADDR   # DE moved, its host key is the same
#     bash install_de_backup.sh --role exit --disable   # stop the timer; DE keeps its last list
#   on DE
#     bash install_de_backup.sh --role de
#
# --enable (exit) starts the timer as well; without it a timer that runs goes
# on running, with the new script. --key FILE is the push key, by default
# /root/.ssh/de_backup_push.
#
# DE's address is in one file on exit, /etc/nekovpn-de-backup/ssh_config, and
# its host key beside it under the alias de-node. A host key is read on DE
# itself (the runbook), never trusted on first use.
#
# DE hosts other people's services: there this writes its own script, its own
# unit and its own directory. root's authorized_keys, where exit's push key is
# tied to exit's address and to that script, is only read.
set -euo pipefail

CONF_DIR="${DE_BACKUP_CONF_DIR:-/etc/nekovpn-de-backup}"
BIN_DIR="${DE_BACKUP_BIN_DIR:-/usr/local/sbin}"
UNIT_DIR="${DE_BACKUP_UNIT_DIR:-/etc/systemd/system}"
STATE_DIR="${DE_BACKUP_STATE_DIR:-/var/lib/nekovpn-de-backup}"
AUTH_KEYS="${DE_BACKUP_AUTH_KEYS:-/root/.ssh/authorized_keys}"
XRAY="${DE_BACKUP_XRAY:-/usr/local/x-ui/bin/xray-linux-amd64}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ALIAS='de-node'
PUSH=nekovpn-de-backup-push
APPLY=nekovpn-de-backup-apply
SPARE=nekovpn-de-backup.service

die() { echo "ERROR: $*" >&2; exit 1; }
usage() {
    echo "usage: $0 --role exit [--de ADDR] [--host-key 'TYPE BASE64'] [--key FILE] [--enable]" >&2
    echo "       $0 --role exit --disable" >&2
    echo "       $0 --role de" >&2
    exit 2
}

role='' mode=install de='' host_key='' key=''
while [ $# -gt 0 ]; do
    case "$1" in
        --role) [ $# -ge 2 ] || usage; role="$2"; shift 2 ;;
        --de) [ $# -ge 2 ] || usage; de="$2"; shift 2 ;;
        --host-key) [ $# -ge 2 ] || usage; host_key="$2"; shift 2 ;;
        --key) [ $# -ge 2 ] || usage; key="$2"; shift 2 ;;
        --enable) mode=enable; shift ;;
        --disable) mode=disable; shift ;;
        *) usage ;;
    esac
done
case "$role" in
    exit) ;;
    de) [ "$mode$de$host_key$key" = install ] || usage ;;
    *) usage ;;
esac
if [ "$(id -u)" != "0" ] && [ "${DE_BACKUP_ALLOW_NONROOT:-0}" != "1" ]; then
    die "run as root"
fi

# install_script SRC NAME: a root-owned copy, swapped in whole: the timer or
# a login of the push key may start it at any moment.
install_script() {
    install -m 0755 -o root -g root "$1" "$BIN_DIR/$2.new"
    mv -f "$BIN_DIR/$2.new" "$BIN_DIR/$2"
}
# One that does not even compile would fail every five minutes.
compiles() {
    python3 -I -c 'import sys; compile(open(sys.argv[1], "rb").read(), sys.argv[1], "exec")' "$1" \
        || die "$1 does not compile"
}

if [ "$role" = de ]; then
    for f in "$SRC/scripts/de_backup_apply.py" "$SRC/systemd/$SPARE"; do
        [ -f "$f" ] || die "missing: $f"
    done
    compiles "$SRC/scripts/de_backup_apply.py"
    [ -x "$XRAY" ] || die "no xray at $XRAY: the spare runs the one of DE's panel"
    hostname -I >/dev/null || die "hostname -I does not work here: the script asks it for this host's addresses"
    install -d -m 0755 -o root -g root "$CONF_DIR"
    install_script "$SRC/scripts/de_backup_apply.py" "$APPLY"
    install -m 0644 -o root -g root "$SRC/systemd/$SPARE" "$UNIT_DIR/$SPARE"
    "$SYSTEMCTL" daemon-reload
    "$SYSTEMCTL" enable "$SPARE" >/dev/null
    echo "installed: $BIN_DIR/$APPLY and $SPARE; the next list from exit starts it or changes it"
    line="$(grep -F "command=\"/usr/local/sbin/$APPLY\"" "$AUTH_KEYS" 2>/dev/null || true)"
    if [ -n "$line" ]; then
        echo "exit's push key is let in with $(grep -oE 'from="[^"]*"' <<<"$line" || echo 'no from=')"
    else
        echo "note: $AUTH_KEYS has no line for exit's push key yet (docs/runbooks/de_backup.md)"
    fi
    exit 0
fi

if [ "$mode" = disable ]; then
    "$SYSTEMCTL" disable --now "$PUSH.timer" >/dev/null 2>&1 || true
    # Without the state file the healthcheck knows it was taken off, not that
    # it broke. A run under way would write one after the removal: the timer's
    # is stopped, one started by hand is waited for (the lock).
    "$SYSTEMCTL" stop "$PUSH.service" >/dev/null 2>&1 || true
    "$SYSTEMCTL" reset-failed "$PUSH.service" >/dev/null 2>&1 || true
    if [ -d "$STATE_DIR" ]; then
        flock -w 150 "$STATE_DIR/lock" rm -f "$STATE_DIR/state.json" \
            || die "a run holds $STATE_DIR/lock; the timer is stopped, remove state.json by hand"
    fi
    echo "$PUSH.timer stopped; DE goes on with the last list it got"
    exit 0
fi

for f in "$SRC/scripts/de_backup_push.py" "$SRC/systemd/$PUSH.service" "$SRC/systemd/$PUSH.timer"; do
    [ -f "$f" ] || die "missing: $f"
done
compiles "$SRC/scripts/de_backup_push.py"
command -v docker >/dev/null || die "no docker here"
command -v ssh >/dev/null || die "no ssh here"
# What is given lands in an ssh config: one token each, nothing that could
# start a second line or a second option.
if [ -n "$de" ]; then
    [ "${#de}" -le 253 ] && [[ "$de" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] \
        || die "--de is not an address or a host name: $de"
    key="${key:-/root/.ssh/de_backup_push}"
    [[ "$key" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "--key is not a plain absolute path"
    [ -f "$key" ] || die "no key file $key"
elif [ -n "$key" ]; then
    die "--key goes with --de: the two make the ssh config"
elif [ ! -f "$CONF_DIR/ssh_config" ]; then
    die "DE's address is not written down here yet: give --de"
fi
if [ -n "$host_key" ]; then
    [[ "$host_key" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa)\ [A-Za-z0-9+/]+={0,3}$ ]] \
        || die "--host-key is not 'TYPE BASE64' (the line of DE's /etc/ssh/ssh_host_*_key.pub without its comment)"
elif ! grep -qE "^$ALIAS " "$CONF_DIR/known_hosts" 2>/dev/null; then
    die "no host key of DE is pinned under $ALIAS yet: give --host-key (docs/runbooks/de_backup.md)"
fi

install -d -m 0755 -o root -g root "$CONF_DIR"
tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
if [ -n "$host_key" ]; then
    printf '%s %s\n' "$ALIAS" "$host_key" > "$tmp"
    install -m 0644 -o root -g root "$tmp" "$CONF_DIR/known_hosts"
fi
if [ -n "$de" ]; then
    cat > "$tmp" <<EOC
# Written by scripts/install_de_backup.sh --role exit (AGENTS.md §71).
# DE's address is here and only here; re-run the installer to change it.
Host $ALIAS
    HostName $de
    User root
    IdentityFile $key
    IdentitiesOnly yes
    HostKeyAlias $ALIAS
    UserKnownHostsFile $CONF_DIR/known_hosts
    GlobalKnownHostsFile /dev/null
    StrictHostKeyChecking yes
    BatchMode yes
    ConnectTimeout 15
    ServerAliveInterval 15
    ServerAliveCountMax 3
EOC
    install -m 0644 -o root -g root "$tmp" "$CONF_DIR/ssh_config"
fi
install_script "$SRC/scripts/de_backup_push.py" "$PUSH"
install -m 0644 -o root -g root "$SRC/systemd/$PUSH.service" "$UNIT_DIR/$PUSH.service"
install -m 0644 -o root -g root "$SRC/systemd/$PUSH.timer" "$UNIT_DIR/$PUSH.timer"
"$SYSTEMCTL" daemon-reload
if [ "$mode" = enable ]; then
    "$SYSTEMCTL" enable --now "$PUSH.timer" >/dev/null
    echo "installed: $BIN_DIR/$PUSH, $PUSH.timer running (every five minutes)"
else
    echo "installed: $BIN_DIR/$PUSH; $PUSH.timer is left as it was (--enable starts it)"
fi
echo "look before it is sent: $PUSH status; send it now: $PUSH push"
