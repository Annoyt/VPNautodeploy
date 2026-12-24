#!/usr/bin/env bash
# Install the reverse SSH tunnel to entry on EXIT or DE (AGENTS.md §64, §70, §80;
# docs/runbooks/entry_new_address.md). Run as root from a copy of the repo:
#
#     bash install_revssh.sh --role exit --entry ADDR [--host-key 'ssh-ed25519 AAAA…'] [--key FILE]
#     bash install_revssh.sh --role de   --entry ADDR [--host-key 'ssh-ed25519 AAAA…'] [--key FILE]
#
# Entry's address lives in one file, /etc/nekovpn-revssh/ssh_config, and its
# host key in /etc/nekovpn-revssh/known_hosts under the alias entry-node
# (HostKeyAlias). A new address of entry is a re-run with the new --entry; a
# new host key is --host-key, read from entry itself (the runbook), never
# trusted on first use. The units are restarted and must stay up:
#   exit: nekovpn-revssh (users' traffic) and nekovpn-revssh-ctl (control);
#   DE:   nekovpn-revssh-de.
# A unit's -L forward needs its local port: when something else on the host
# holds it, nothing is installed (ExitOnForwardFailure would keep the tunnel
# down, and with it everything it carries).
# A restart drops the tunnel's connections for a few seconds; users reconnect.
#
# The tunnels dial through a root-owned COPY of scripts/sf_proxycommand.py
# (/usr/local/lib/nekovpn-revssh/sf.py): the server speaks first (§64).
set -euo pipefail

LIB_DIR="${REVSSH_LIB_DIR:-/usr/local/lib/nekovpn-revssh}"
CONF_DIR="${REVSSH_CONF_DIR:-/etc/nekovpn-revssh}"
UNIT_DIR="${REVSSH_UNIT_DIR:-/etc/systemd/system}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
SS="${SS:-ss}"
WAIT_S="${REVSSH_WAIT_S:-2}"     # tests: 0
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ALIAS=entry-node

die() { echo "ERROR: $*" >&2; exit 1; }
usage() {
    echo "usage: $0 --role exit|de --entry ADDR [--host-key 'TYPE BASE64'] [--key FILE]" >&2
    exit 2
}

role='' entry='' host_key='' key=''
while [ $# -gt 0 ]; do
    case "$1" in
        --role) [ $# -ge 2 ] || usage; role="$2"; shift 2 ;;
        --entry) [ $# -ge 2 ] || usage; entry="$2"; shift 2 ;;
        --host-key) [ $# -ge 2 ] || usage; host_key="$2"; shift 2 ;;
        --key) [ $# -ge 2 ] || usage; key="$2"; shift 2 ;;
        *) usage ;;
    esac
done

case "$role" in
    exit)
        units=(nekovpn-revssh.service nekovpn-revssh-ctl.service)
        user=root
        key="${key:-/root/.ssh/entry_node_kimi}"
        ;;
    de)
        units=(nekovpn-revssh-de.service)
        user=nekovpn-de
        key="${key:-/root/.ssh/nekovpn_de_revssh}"
        ;;
    *) usage ;;
esac

if [ "$(id -u)" != "0" ] && [ "${REVSSH_ALLOW_NONROOT:-0}" != "1" ]; then
    die "run as root"
fi
# Everything below lands in an ssh config: one token each, nothing that could
# start a second line or a second option.
[ -n "$entry" ] || usage
[ "${#entry}" -le 253 ] && [[ "$entry" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] \
    || die "--entry is not an address or a host name: $entry"
[[ "$key" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "--key is not a plain absolute path"
[ -f "$key" ] || die "no key file $key"
if [ -n "$host_key" ]; then
    [[ "$host_key" =~ ^(ssh-ed25519|ecdsa-sha2-nistp(256|384|521)|ssh-rsa)\ [A-Za-z0-9+/]+={0,3}$ ]] \
        || die "--host-key is not 'TYPE BASE64' (the line of entry's /etc/ssh/ssh_host_*_key.pub without its comment)"
elif ! grep -qE "^$ALIAS " "$CONF_DIR/known_hosts" 2>/dev/null; then
    die "no host key of entry is pinned yet: give --host-key (docs/runbooks/entry_new_address.md)"
fi

for f in "$SRC/scripts/sf_proxycommand.py" "${units[@]/#/$SRC/systemd/}"; do
    [ -f "$f" ] || die "missing: $f"
done
# A copy that does not even compile would take the tunnel down for good.
python3 -I -c 'import sys; compile(open(sys.argv[1], "rb").read(), sys.argv[1], "exec")' \
    "$SRC/scripts/sf_proxycommand.py" || die "scripts/sf_proxycommand.py does not compile"
# A -L the unit installed here already carries is the tunnel's own listener.
# A new one must find its port free: ssh would exit on the failed forward,
# come back every few seconds and never carry anything.
for u in "${units[@]}"; do
    while read -r lport; do
        [ -n "$lport" ] || continue
        if grep -qs -- "-L 127.0.0.1:$lport:" "$UNIT_DIR/$u"; then
            continue
        fi
        if command -v "$SS" >/dev/null 2>&1 && "$SS" -Hltn "sport = :$lport" 2>/dev/null | grep -q .; then
            die "port $lport on this host is taken, and $u needs it for its -L forward"
        fi
    done < <(grep -oE -- '-L 127\.0\.0\.1:[0-9]+:' "$SRC/systemd/$u" | grep -oE '[0-9]+:$' | tr -d ':')
done

install -d -m 0755 -o root -g root "$LIB_DIR" "$CONF_DIR"
install -m 0644 -o root -g root "$SRC/scripts/sf_proxycommand.py" "$LIB_DIR/sf.py.new"
mv -f "$LIB_DIR/sf.py.new" "$LIB_DIR/sf.py"

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
if [ -n "$host_key" ]; then
    printf '%s %s\n' "$ALIAS" "$host_key" > "$tmp"
    install -m 0644 -o root -g root "$tmp" "$CONF_DIR/known_hosts"
fi
cat > "$tmp" <<EOF
# Written by scripts/install_revssh.sh --role $role (AGENTS.md §64, §70, §80).
# Entry's address is here and only here; re-run the installer to change it.
Host $ALIAS
    HostName $entry
    User $user
    IdentityFile $key
    IdentitiesOnly yes
    HostKeyAlias $ALIAS
    UserKnownHostsFile $CONF_DIR/known_hosts
    GlobalKnownHostsFile /dev/null
    StrictHostKeyChecking yes
    UpdateHostKeys no
    ProxyCommand /usr/bin/python3 -I $LIB_DIR/sf.py %h %p
    BatchMode yes
    ExitOnForwardFailure yes
    ServerAliveInterval 15
    ServerAliveCountMax 3
EOF
install -m 0644 -o root -g root "$tmp" "$CONF_DIR/ssh_config"
for u in "${units[@]}"; do
    install -m 0644 -o root -g root "$SRC/systemd/$u" "$UNIT_DIR/$u"
done
"$SYSTEMCTL" daemon-reload
for u in "${units[@]}"; do
    "$SYSTEMCTL" enable "$u" >/dev/null
    "$SYSTEMCTL" restart "$u"
done

# Restart=always is "active" between its retries too: a tunnel that cannot
# log in exits and comes back every few seconds. It must still be the same
# process a few seconds later.
sleep "$WAIT_S"
declare -A pid
for u in "${units[@]}"; do
    pid[$u]="$("$SYSTEMCTL" show -p MainPID --value "$u" 2>/dev/null || true)"
done
sleep "$((WAIT_S * 2))"
failed=()
for u in "${units[@]}"; do
    if [ "$("$SYSTEMCTL" is-active "$u" 2>/dev/null || true)" != "active" ] || [ -z "${pid[$u]}" ] \
            || [ "${pid[$u]}" = 0 ] || [ "$("$SYSTEMCTL" show -p MainPID --value "$u" 2>/dev/null || true)" != "${pid[$u]}" ]; then
        failed+=("$u")
    fi
done
if [ ${#failed[@]} -gt 0 ]; then
    echo "does not stay up: ${failed[*]} (journalctl -u ${failed[0]} -n 30)" >&2
    exit 1
fi
echo "installed: $ALIAS = $entry, running: ${units[*]}"
