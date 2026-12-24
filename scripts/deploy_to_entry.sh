#!/usr/bin/env bash
# One-command deploy from the dev repo to the prod vpn-bot on entry,
# with a version stamp and a post-deploy smoke check.
#
# Why: /opt/vpn-bot on entry is an rsync copy, not a git checkout.
# Fixes landed in the repo but never rsynced simply don't exist in prod
# (65b9b4c sat undeployed for 11 days while everyone debugged a "bug").
# This script stamps the deploy with the git sha, ships the code, runs
# the remote rebuild, then verifies /health reports that exact sha.
#
# Usage:
#   ./scripts/deploy_to_entry.sh              # full bot/ + scripts/ + systemd/
#   ./scripts/deploy_to_entry.sh bot/core/web_server.py bot/webapp/app.js
#
# NEVER pass compose files or .env here — entry keeps hand-tuned copies
# (see project-deploy-entry-bot memory / AGENTS.md).
#
# The link to entry drops: a NEW connection hangs or is closed about every
# second time, an open one holds (measured 2026-12-24). So:
#   - the whole deploy rides one connection of its own, dialled again when it
#     is cut;
#   - nothing is rebuilt until rsync itself says that every file is there;
#   - the rebuild runs on entry apart from ssh. A cut (or Ctrl-C) here cannot
#     stop it between removing the old container and starting the new one; its
#     output is picked up again from the byte where it stopped.
set -euo pipefail

cd "$(dirname "$0")/.."

sha=$(git rev-parse --short HEAD)
if ! git diff --quiet -- bot/ scripts/ || ! git diff --cached --quiet -- bot/ scripts/; then
    sha="${sha}-dirty"
fi
stamp="${sha} $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "$stamp" > bot/version.txt
echo "==> Version stamp: $stamp"

paths=("$@")
if [ ${#paths[@]} -eq 0 ]; then
    # scripts/ ships whole: the Dockerfile bakes it into the image, so a
    # helper that only exists locally is invisible to `docker exec`
    # (that is how the panel audit failed its first deploy).
    # systemd/ ships too: host installers read their unit files from it
    # (scripts/install_protocol_healthcheck.sh failed its first run on
    # entry, 2026-11-11, because only bot/ and scripts/ were there).
    # Nothing is installed by shipping it.
    paths=(bot/ scripts/ systemd/)
fi
# version.txt must always ship, whatever subset is deployed.
paths+=(bot/version.txt)

for p in "${paths[@]}"; do
    case "$p" in
        bot/*|bot|scripts/*|systemd/*) ;;
        *) echo "ERROR: refusing to deploy '$p' — only bot/, scripts/ and systemd/ belong here." >&2
           exit 1 ;;
    esac
done

run=$(mktemp -d)        # the connection's socket, the rebuild's output so far
# Every command goes through the connection dial() opened, and only through
# it: with ProxyCommand=false ssh fails at once when that is gone, where it
# would quietly dial a new one. -o is read before ~/.ssh/config.
via=(ssh -o "ControlPath=$run/ssh" -o ControlMaster=no -o ProxyCommand=false)

# What a deploy that stops here leaves on prod: the last thing it says. Empty
# means it passed; $? would not tell, after Ctrl-C it may be 0.
prod="Nothing was rebuilt: prod runs the image it had. /opt/vpn-bot on entry may
       hold a part of the new files, so run the deploy again."

finish() {
    # shellcheck disable=SC2046  # what still runs, if anything: a dial, a command
    kill $(jobs -p) 2>/dev/null || true
    "${via[@]}" -O exit entry 2>/dev/null || true
    rm -rf "$run"
    [ -z "$prod" ] || echo "       $prod" >&2
}
trap finish EXIT
# ssh takes Ctrl-C for itself and exits as after a cut: bash would go on.
trap 'exit 130' INT

# Opens the connection unless it is there. A dead link is noticed in 15 s.
dial() {
    local try why
    "${via[@]}" -O check entry 2>/dev/null && return
    for try in {1..12}; do
        rm -f "$run/ssh"
        # ControlPersist=no: when it is on, ssh throws away what a jump host
        # answers. In the background: Ctrl-C does not reach what runs under
        # timeout, and bash would sit out the dial before it obeys.
        timeout 12 ssh -o "ControlPath=$run/ssh" -o ControlMaster=yes -o ControlPersist=no \
            -o BatchMode=yes -o ServerAliveInterval=5 -o ServerAliveCountMax=3 \
            -fN entry </dev/null >/dev/null 2>"$run/dial" &
        wait $! && return
        # A refusal, by entry or by a host on the way there, is no drop, and
        # repeating it can get the address banned.
        if why=$(grep -m 1 -E 'Permission denied|Host key verification failed|Too many authentication failures' "$run/dial"); then
            echo "ERROR: the login to entry is refused: $why" >&2
            return 1
        fi
        why=$(head -n 1 "$run/dial")
        echo "    no connection to entry, try $try: ${why:-no answer in 12 s}" >&2
        sleep 1
    done
    echo "ERROR: entry cannot be reached." >&2
    return 1
}

# ask COMMAND: runs it on entry, leaves its output in $answer and returns its
# exit code; 255 = entry cannot be reached. A command that the link cut is run
# again, so it has to be one that may run twice, and the cut answer is thrown
# away. (Not $(ask ...): Ctrl-C would not get out of the subshell.)
answer=
ask() {
    local rc
    for _ in {1..5}; do
        dial || return 255
        rc=0
        "${via[@]}" -n entry "$1" >"$run/answer" || rc=$?
        if [ "$rc" -ne 255 ]; then
            answer=$(cat "$run/answer")
            return "$rc"
        fi
        sleep 1
    done
    echo "ERROR: entry was cut off five times in a row." >&2
    return 255
}

echo "==> Rsync to entry:/opt/vpn-bot (itemized — watch for unexpected drift)"
# *.local holds untracked operator secrets (see deploy_hermes_skills.sh);
# it has no business on a prod box. .rotation_snapshot*.json is the
# operator-local state of rotate_reality_dest.py — it would get baked
# into the image along with scripts/.
#
# rsync's own exit code decides, not the filter's: bot/version.txt may arrive
# before the code does, and then /health below would call an image built from
# a part of the files a good one.
for try in {1..5}; do
    dial || exit 1
    rc=0
    rsync -aviR --exclude='*.local' --exclude='__pycache__' --exclude='.rotation_snapshot*.json' \
        -e "${via[*]}" "${paths[@]}" entry:/opt/vpn-bot/ | { grep -v '/$' || true; } || rc=$?
    case $rc in
        10|12|30|35|255) echo "    rsync was cut (code $rc), try $try" >&2; sleep 1 ;;
        *) break ;;
    esac
done
if [ "$rc" -ne 0 ]; then
    echo "ERROR: rsync did not deliver every file (code $rc)." >&2
    exit 1
fi

echo "==> Remote rebuild (--no-deps)"
# JOB is the rebuild's directory on entry, named here, so that a start whose
# answer was lost with the link can be asked for again: it finds JOB there and
# starts nothing. Either way it returns once the rebuild has left its pid, in a
# session of its own. One rebuild at a time: a deploy waits for the one that an
# interrupted deploy left running. rc appears whole or not at all.
job=/run/vpn-bot-deploy.$(date -u +%Y%m%dT%H%M%SZ).${run##*.}
# shellcheck disable=SC2016  # expands on entry
start='if mkdir JOB 2>/dev/null; then
    cd /opt/vpn-bot && : >JOB/log || exit
    setsid sh -c "
        echo \$\$ >JOB/pid
        exec 9>/run/vpn-bot-deploy.lock
        flock -n 9 || { echo \"==> Another rebuild is running on entry, waiting for it\"; flock 9; }
        ./scripts/deploy_entry_bot.sh 9>&-
        echo \$? >JOB/rc.part; mv JOB/rc.part JOB/rc
    " </dev/null >>JOB/log 2>&1 &
fi
for _ in $(seq 100); do [ -s JOB/pid ] && exit; sleep 0.1; done
exit 1'
# The output from byte FROM to the end of the rebuild: tail leaves with it, or
# at once when the result is there.
# shellcheck disable=SC2016  # expands on entry
follow='tail -c +FROM $([ -e JOB/rc ] || echo "-f --pid=$(cat JOB/pid)") JOB/log'

nothing_done=$prod
prod="A rebuild that has started goes on by itself on entry. Its output is there in
       $job/log,
       its exit code will be in rc next to it. Nothing was checked after it: run the
       deploy again, it waits for that rebuild."
rc=0
ask "${start//JOB/$job}" || rc=$?
[ "$rc" -ne 255 ] || exit 1             # it may have started all the same
if [ "$rc" -ne 0 ]; then
    prod=$nothing_done
    echo "ERROR: the rebuild could not be started on entry." >&2
    exit 1
fi
: >"$run/log"
for _ in {1..99}; do
    dial || exit 1
    rest=${follow//FROM/$(($(wc -c <"$run/log") + 1))}
    rc=0
    "${via[@]}" -n entry "${rest//JOB/$job}" | tee -a "$run/log" || rc=$?
    [ "$rc" -eq 255 ] || break
    echo "    the link was cut, the rebuild was not: reading on" >&2
    sleep 1
done
[ "$rc" -ne 255 ] || exit 1
rc=0
ask "cat $job/rc" || rc=$?
built=$answer
[ "$rc" -ne 255 ] || exit 1
prod="The rebuild ended badly: its output above says what is left of vpn-bot."
if [ "$rc" -ne 0 ]; then
    echo "ERROR: the rebuild left no result on entry. Did entry restart?" >&2
    exit 1
fi
"${via[@]}" -n entry "rm -rf $job" || true
if [ "$built" != 0 ]; then
    echo "ERROR: the rebuild failed on entry (exit code $built)." >&2
    exit 1
fi

prod="The rebuild went through and the new container runs, but the checks after it
       did not all pass."
echo "==> Smoke: /health version must match the stamp"
rc=0
ask "curl -s --max-time 10 http://127.0.0.1:8080/health" || rc=$?
health=$answer
if [ "$rc" -ne 0 ]; then
    echo "ERROR: /health did not answer (code $rc)." >&2
    exit 1
fi
if ! deployed=$(printf '%s' "$health" \
    | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('version','?')); exit(0 if d.get('status')=='healthy' else 1)"); then
    echo "ERROR: /health is not healthy: $health" >&2
    exit 1
fi
echo "    deployed: $deployed"
if [ "$deployed" != "$stamp" ]; then
    echo "ERROR: version mismatch — prod runs '$deployed', expected '$stamp'." >&2
    exit 1
fi

# The hop's HTTPS listener (AGENTS.md §53): once its certificate exists, exit's
# Caddy, hysteria and DPI reporter reach the bot only through it, so a bot
# that comes back without it cuts off every subscription refresh, new hy2
# connections and the reports while /health on 8080 above looks fine. The
# check dials it from inside the container with the pinned certificate as
# the only trust anchor. No certificate yet = "off", nothing to check.
echo "==> Smoke: the hop's HTTPS listener (8448)"
rc=0
ask "docker exec -w /app vpn-bot python3 scripts/hop_tls.py check" || rc=$?
hop=$answer
[ "$rc" -ne 255 ] || exit 1
hop_state=$(printf '%s' "$hop" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('state','?'))" 2>/dev/null || echo '?')
case "$hop_state" in
    off)
        echo "    off: $(printf '%s' "$hop" | python3 -c "import json,sys; print(json.load(sys.stdin).get('reason',''))")"
        ;;
    ok)
        hop_version=$(printf '%s' "$hop" | python3 -c "import json,sys; print(json.load(sys.stdin).get('version','?'))")
        echo "    over TLS: $hop_version"
        if [ "$hop_version" != "$stamp" ]; then
            echo "ERROR: the HTTPS listener answers '$hop_version', expected '$stamp'." >&2
            exit 1
        fi
        ;;
    *)
        echo "ERROR: the hop's HTTPS listener failed its check: $hop" >&2
        echo "       Exit reaches the bot only through it (docs/runbooks/entry_hop_tls.md)." >&2
        exit 1
        ;;
esac

# Panel audit: every client on every enabled inbound must still carry the
# fields its protocol needs. Cheap (one API read per inbound) and it is
# the only check here that looks at the PANEL rather than at our own
# code. 2026-09-01: 80 clients lost `flow` on the Reality inbound and
# nothing — not the tests, not /health — noticed for four days.
# Exit 2 = "could not check": that is a failure too, not a pass.
echo "==> Smoke: panel client fields"
# PYTHONPATH=/app: the image has no installed package, `bot` is importable
# only from the app root, and the script lives one level down.
audit_rc=0
ask "docker exec -e PYTHONPATH=/app vpn-bot python3 /app/scripts/verify_panel_client_fields.py" || audit_rc=$?
echo "$answer"
if [ "$audit_rc" -eq 1 ]; then
    echo "ERROR: the panel holds unusable clients (code IS deployed)." >&2
    echo "       Repair with scripts/restore_reality_flow.py --apply," >&2
    echo "       then force a panel-side Xray restart." >&2
    exit 1
elif [ "$audit_rc" -ne 0 ]; then
    echo "ERROR: could not run the panel audit (rc=$audit_rc) — this is" >&2
    echo "       NOT a pass. Panel unreachable, or the script never" >&2
    echo "       reached the image (is scripts/ in the deployed paths?)." >&2
    exit 1
fi

prod=
echo "==> Deploy verified: $sha is live."
