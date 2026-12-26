#!/usr/bin/python3 -I
"""Whom DE lets into stls while exit is down (AGENTS.md §71).

stls ends in the panel's Shadowsocks-2022 inbound on exit. While exit is down
entry's haproxy sends stls to DE, and DE lets in whoever is on the last list it
got. This brings the list, as root on exit, from a systemd timer every five
minutes (``push``):

1. Reads the panel's database, read-only: the inbound's method and server key,
   and whom the panel puts into xray's config (the rule of
   scripts/xray_user_sync.py, a test keeps the two equal). ``bin/config.json``
   is no source: the panel writes it when xray starts, not on an edit (§87),
   and a new person got to DE only after the next restart.
2. Leaves out whoever's key is not as long as the method wants, and says how
   many: DE refuses the whole list for one such key.
3. Sends the rest over ssh. DE's address and its pinned host key are in the
   settings directory (scripts/install_de_backup.sh writes them). The key it
   logs in with runs one command there: scripts/de_backup_apply.py.
4. Writes what came of it to the state file; the healthcheck on entry reads it
   (``spare_push_facts`` in scripts/protocol_healthcheck.py).

If any of it fails, DE goes on with the list it has. People's names stay on
exit: to DE, in the log and in the state file a person is ``n`` + 12 hex of
sha256(the panel's name for the client). Keys go to DE only, through stdin.

Stdlib only (exit runs Python 3.13); nothing is imported from the bot.

Environment, all optional:
    DE_PUSH_CONTAINER   the panel's container, default ``3x-ui``
    DE_PUSH_CONF_DIR    default /etc/nekovpn-de-backup
    DE_PUSH_STATE_DIR   default /var/lib/nekovpn-de-backup

Commands:
    push                what the timer runs
    status [--names]    one look, nothing is sent: when DE took the last list,
                        how many the panel has on now and who is left out;
                        --names prints the panel's names instead of labels
"""

import argparse
import base64
import fcntl
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing

log = logging.getLogger("de-backup-push")

STLS_PORT = 8444                        # the panel's inbound stls ends in
KEY_BYTES = {"2022-blake3-aes-128-gcm": 16, "2022-blake3-aes-256-gcm": 32}
DE = "de-node"                          # the Host in ssh_config
DB_MOUNT = '{{range .Mounts}}{{if eq .Destination "/etc/x-ui"}}{{.Source}}{{end}}{{end}}'
# Together under the unit's TimeoutStartSec.
DOCKER_TIMEOUT_S = 20
DB_TIMEOUT_S = 10
SSH_TIMEOUT_S = 90

# Whom the panel puts into xray's config: word for word WANTED_SQL of
# scripts/xray_user_sync.py, where it is explained.
WANTED_SQL = """
SELECT c.email, c.password
  FROM clients c
  JOIN client_inbounds l ON l.client_id = c.id
  LEFT JOIN client_traffics t ON t.email = c.email
 WHERE l.inbound_id = :inbound AND c.enable AND COALESCE(t.enable, 1)
   AND NOT (COALESCE(t.total, 0) > 0 AND t.up + t.down >= t.total)
   AND NOT (COALESCE(t.expiry_time, 0) > 0 AND t.expiry_time <= :now_ms)
"""


class Trouble(Exception):
    """The list did not get to DE; the message says why, without names."""


def label_for(email: str) -> str:
    return "n" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:12]


def fits(key, size: int) -> bool:
    try:
        return len(base64.b64decode(key, validate=True)) == size
    except (TypeError, ValueError):
        return False


def last_line(text: str) -> str:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    return lines[-1][:200] if lines else ""


# ------------------------------------------------------------- the people ---

def database(container: str) -> str:
    """The panel's x-ui.db on this host, where the container has it mounted
    from: a fixed path would go on reading the old file after a move."""
    try:
        r = subprocess.run(["docker", "inspect", "-f", DB_MOUNT, container],
                           capture_output=True, text=True, timeout=DOCKER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        raise Trouble(f"docker inspect: {e.__class__.__name__}") from None
    if r.returncode != 0 or not r.stdout.strip():
        raise Trouble(f"docker inspect {container}: "
                      f"{last_line(r.stderr) or 'nothing is mounted at /etc/x-ui'}")
    return os.path.join(r.stdout.strip(), "x-ui.db")


def people(db_path: str, now: float):
    """(what DE is sent, the panel's names of those left out)."""
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True,
                                     timeout=DB_TIMEOUT_S)) as db:
            inbounds = db.execute(
                "SELECT id, settings FROM inbounds WHERE enable AND node_id IS NULL "
                "AND protocol = 'shadowsocks' AND port = ?", (STLS_PORT,)).fetchall()
            on = [(email, key) for inbound, _ in inbounds for email, key in db.execute(
                WANTED_SQL, {"inbound": inbound, "now_ms": int(now * 1000)}) if email]
    except sqlite3.Error as e:
        raise Trouble(f"the panel's database does not read: {e}") from None
    if len(inbounds) != 1:
        raise Trouble(f"the panel has {len(inbounds)} Shadowsocks inbounds on "
                      f"port {STLS_PORT} turned on, not one")
    try:
        settings = json.loads(inbounds[0][1])
        method, server_key = settings["method"], settings["password"]
        size = KEY_BYTES[method]
    except (ValueError, KeyError, TypeError):
        # Not the exception's own text: it may quote a key.
        raise Trouble(f"the settings of the panel's inbound on port {STLS_PORT} "
                      f"are not those of Shadowsocks-2022") from None
    fit = {label_for(email): key for email, key in on if fits(key, size)}
    left_out = sorted(email for email, key in on if not fits(key, size))
    if not fit:
        # Never an empty list: it would put everybody out of DE.
        raise Trouble(f"nobody to send: the panel has {len(on)} on, and the keys of "
                      f"{len(left_out)} do not fit")
    # Always in one order: another order is another config, and DE restarts
    # the spare for it.
    return {"method": method, "password": server_key, "clients": [
        {"email": label, "password": fit[label]} for label in sorted(fit)]}, left_out


def send(payload: dict, conf_dir: str) -> str:
    """DE's one-line answer. It took the list only if its spare is up."""
    try:
        r = subprocess.run(["ssh", "-F", os.path.join(conf_dir, "ssh_config"), "-T", DE],
                           input=json.dumps(payload), capture_output=True, text=True,
                           errors="replace", timeout=SSH_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise Trouble(f"DE: no answer in {SSH_TIMEOUT_S} s") from None
    except OSError as e:
        raise Trouble(f"ssh: {e.__class__.__name__}") from None
    said = last_line(r.stdout) or last_line(r.stderr) or f"ssh exit {r.returncode}"
    if r.returncode != 0 or not said.endswith("backup active"):
        raise Trouble(f"DE: {said}")
    return said


# -------------------------------------------------------------- the state ---

def load_state(path: str) -> dict:
    try:
        with open(path) as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: str, state: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")   # 0600
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ---------------------------------------------------------------- one run ---

class Push:
    def __init__(self, env, clock=time.time):
        self.container = env.get("DE_PUSH_CONTAINER") or "3x-ui"
        self.conf_dir = env.get("DE_PUSH_CONF_DIR") or "/etc/nekovpn-de-backup"
        self.state_dir = env.get("DE_PUSH_STATE_DIR") or "/var/lib/nekovpn-de-backup"
        self.state_path = os.path.join(self.state_dir, "state.json")
        self.clock = clock

    def push(self) -> int:
        old, now = load_state(self.state_path), int(self.clock())
        # first_at: how long DE has waited for a list it never got.
        state = {"v": 1, "at": now, "ok": False, "error": "",
                 "first_at": old.get("first_at") or now, "sent_at": old.get("sent_at"),
                 "people": old.get("people"), "left_out": old.get("left_out")}
        try:
            payload, left_out = people(database(self.container), now)
            state["left_out"] = len(left_out)
            if left_out:
                log.warning("%d left out: a key that does not fit "
                            "(nekovpn-de-backup-push status --names)", len(left_out))
            answer = send(payload, self.conf_dir)
            state.update(ok=True, sent_at=int(self.clock()), people=len(payload["clients"]))
            log.info("sent %d; DE: %s", len(payload["clients"]), answer)
        except Trouble as e:
            state["error"] = str(e)
            log.error("%s", e)
        save_state(self.state_path, state)
        return 0 if state["ok"] else 1

    def status(self, names: bool) -> int:
        state = load_state(self.state_path)
        if state.get("sent_at"):
            at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(state["sent_at"]))
            print(f"DE took the last list at {at}: {state.get('people')} people")
        else:
            print("DE has not taken a list yet")
        if state.get("error"):
            print(f"the last run failed: {state['error']}")
        payload, left_out = people(database(self.container), self.clock())
        print(f"the panel has {len(payload['clients']) + len(left_out)} on now, "
              f"{len(left_out)} left out for a key that does not fit")
        for email in left_out:
            print("  " + (email if names else label_for(email)))
        return 0


def main(argv=None, env=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="nekovpn-de-backup-push")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("push")
    sub.add_parser("status").add_argument("--names", action="store_true")
    args = p.parse_args(argv)
    run = Push(os.environ if env is None else env)
    if args.cmd == "status":
        try:
            return run.status(args.names)
        except Trouble as e:
            print(f"cannot look: {e}", file=sys.stderr)
            return 2
    # systemd makes it for the timer; a run by hand may come first.
    os.makedirs(run.state_dir, mode=0o700, exist_ok=True)
    # Closed, and so unlocked, when the run ends.
    with open(os.path.join(run.state_dir, "lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            log.info("another run holds the lock; this one stops")
            return 0
        return run.push()


if __name__ == "__main__":
    sys.exit(main())
