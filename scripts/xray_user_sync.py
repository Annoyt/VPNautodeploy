#!/usr/bin/env python3
"""Users the panel's xray lost come back (AGENTS.md §87).

The panel on exit (3x-ui 3.4.0) applies an edit of a client to the running
xray as "remove the user, add the user". On a Shadowsocks-2022 inbound the
second half always fails ("Unknown account type: ServerConfig"). A term or a
quota is not in xray's config, so the panel sees nothing to restart for, and
the user stays out of stls until some later edit makes the panel build the
inbound anew. 2–4 December 2026: 79 users, 44 hours.

This runs as root on exit from a systemd timer every minute (``sync``):

1. Asks the running xray whom each Shadowsocks-2022 inbound lets in, then the
   panel's database whom it should. In that order: whether a key is on is the
   last thing read before it is added.
2. When somebody is missing, looks again SETTLE_S later, both places. On every
   edit the panel takes the user out for a moment, and when a key runs out it
   leaves xray first and the database second.
3. Adds those missing both times through xray's own API (``adu``): no restart,
   nobody else's connection is cut.
4. Reads the database once more: whoever was turned off or given a new key
   while being added is taken out again; the new key goes in with the next
   run. It removes nobody else, ever.
5. Writes what it saw to the state file. The healthcheck on entry reads it
   (``user_sync_facts`` in scripts/protocol_healthcheck.py).

The panel's database is opened read-only, where the panel's container has it
mounted from: a fixed path would go on reading the old file after the panel
moved, and bring back users turned off since. ``bin/config.json`` is no source:
it is written when the xray process starts, not on an edit. Names and keys stay
out of the log, the state file and the command line of ``adu``: a user is
``n`` + 12 hex of sha256(the panel's name for the client).

Stdlib only (exit runs Python 3.13); nothing is imported from the bot.

Environment, all optional:
    USER_SYNC_CONTAINER   the panel's container, default ``3x-ui``
    USER_SYNC_DB          the panel's x-ui.db, instead of asking docker
    USER_SYNC_API         xray's API inside it, default ``127.0.0.1:62789``
    USER_SYNC_STATE_DIR   default /var/lib/nekovpn-user-sync

Commands:
    sync                  what the timer runs
    status [--names]      one look, nothing is changed: who is not let in and
                          who should not be; --names prints the panel's names
                          instead of labels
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

log = logging.getLogger("user-sync")

XRAY = "/app/bin/xray-linux-amd64"
DB_MOUNT = '{{range .Mounts}}{{if eq .Destination "/etc/x-ui"}}{{.Source}}{{end}}{{end}}'
STATE_DIR = "/var/lib/nekovpn-user-sync"
SETTLE_S = 5
DOCKER_TIMEOUT_S = 20
DB_TIMEOUT_S = 10

# Whom the panel puts into xray's config (GetXrayConfig in 3x-ui): attached to
# the inbound, on in ``clients`` and not off in ``client_traffics``. The last
# two lines are the panel's own rule for turning a key off (disableInvalid-
# Clients): it runs every few seconds, a key it is about to drop is not added.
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
    """This run could not look or act; the message says why, without names."""


def label_for(email: str) -> str:
    return "n" + hashlib.sha256(email.encode("utf-8")).hexdigest()[:12]


def key_bytes(method: str) -> int:
    return 16 if "aes-128" in method else 32


def key_fits(method: str, key: str) -> bool:
    """A key that does not fit is never sent: xray takes it, lists its user,
    and from then on lets nobody new into that inbound, listed or not (the
    stand, §87). With such a key in its config it does not start at all."""
    try:
        return len(base64.b64decode(key, validate=True)) >= key_bytes(method)
    except ValueError:
        return False


def last_line(text: str) -> str:
    lines = [l.strip() for l in (text or "").strip().splitlines() if l.strip()]
    return lines[-1][:200] if lines else ""


# ------------------------------------------------------- the panel's records ---

def wanted(db_path: str, now: float) -> dict:
    """{tag: {"method": …, "users": {email: key}}} of the enabled
    Shadowsocks-2022 inbounds of this node."""
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=DB_TIMEOUT_S)
    except sqlite3.Error as e:
        raise Trouble(f"the panel's database does not open: {e}") from None
    try:
        out = {}
        for inbound, tag, settings in db.execute(
                "SELECT id, tag, settings FROM inbounds "
                "WHERE enable AND node_id IS NULL AND protocol = 'shadowsocks'").fetchall():
            method = str(json.loads(settings or "{}").get("method") or "")
            if not method.startswith("2022-"):
                continue
            rows = db.execute(WANTED_SQL, {"inbound": inbound, "now_ms": int(now * 1000)})
            out[tag] = {"method": method,
                        "users": {email: key or "" for email, key in rows if email}}
        return out
    except (sqlite3.Error, ValueError, AttributeError, TypeError) as e:
        # Never the exception's own text of a JSON error: it may quote keys.
        why = str(e) if isinstance(e, sqlite3.Error) else e.__class__.__name__
        raise Trouble(f"the panel's database does not read: {why}") from None
    finally:
        db.close()


# --------------------------------------------------------- the running xray ---

class Xray:
    """``xray api`` inside the panel's container: it listens on the
    container's own loopback."""

    def __init__(self, container: str = "3x-ui", api: str = "127.0.0.1:62789",
                 docker: str = "docker"):
        self.container, self.api, self.docker = container, api, docker

    def run(self, what: str, args: list, stdin=None):
        try:
            return subprocess.run([self.docker, *args], input=stdin, capture_output=True,
                                  text=True, timeout=DOCKER_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError) as e:
            raise Trouble(f"{what}: {e.__class__.__name__}") from None

    def database(self) -> str:
        """The panel's x-ui.db on this host."""
        r = self.run("docker inspect", ["inspect", "-f", DB_MOUNT, self.container])
        if r.returncode != 0 or not r.stdout.strip():
            raise Trouble(f"docker inspect {self.container}: "
                          f"{last_line(r.stderr) or 'nothing is mounted at /etc/x-ui'}")
        return os.path.join(r.stdout.strip(), "x-ui.db")

    def call(self, command: str, *args, stdin=None) -> str:
        r = self.run(f"xray api {command}", [
            "exec", *(["-i"] if stdin is not None else []), self.container,
            XRAY, "api", command, f"--server={self.api}", *args], stdin)
        if r.returncode != 0:
            # adu and rmu may name the user in what they print.
            said = "" if command in ("adu", "rmu") else last_line(r.stderr) or last_line(r.stdout)
            raise Trouble(f"xray api {command}: {said or f'exit {r.returncode}'}")
        return r.stdout

    def users(self, tag: str) -> set:
        """The names the running inbound lets in. An inbound that does not
        exist is an error of the call, not an empty one."""
        raw = self.call("inbounduser", f"-tag={tag}").strip()
        try:
            return {u["email"] for u in json.loads(raw or "{}").get("users") or []}
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Trouble("xray api inbounduser: an answer that does not read") from None

    def add(self, tag: str, method: str, users: dict) -> None:
        """``adu`` reads an inbound and adds its clients to the running one
        with the same tag. Only the tag and the clients count: the server key
        here is zeros, the inbound keeps its own. The answer names each user
        with a result; whoever is not in afterwards was refused, so it is not
        read (it holds the names)."""
        body = {"inbounds": [{
            "tag": tag, "port": 1, "protocol": "shadowsocks",
            "settings": {
                "method": method,
                "password": base64.b64encode(bytes(key_bytes(method))).decode(),
                "clients": [{"email": e, "password": k} for e, k in users.items()],
            }}]}
        self.call("adu", "stdin:", stdin=json.dumps(body))

    def remove(self, tag: str, email: str) -> bool:
        """Was the user in? ``rmu`` exits 0 either way and says how many it
        removed."""
        return "Removed 1 user" in self.call("rmu", f"-tag={tag}", email)


# -------------------------------------------------------------- the state ---

def load_state(path: str) -> dict:
    try:
        with open(path) as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: str, state: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ---------------------------------------------------------------- one run ---

class Sync:
    def __init__(self, env, xray=None, clock=time.time, sleep=time.sleep):
        self.db = env.get("USER_SYNC_DB") or ""
        self.state_dir = env.get("USER_SYNC_STATE_DIR") or STATE_DIR
        self.xray = xray or Xray(env.get("USER_SYNC_CONTAINER") or "3x-ui",
                                 env.get("USER_SYNC_API") or "127.0.0.1:62789")
        self.clock, self.sleep = clock, sleep

    @property
    def state_path(self) -> str:
        return os.path.join(self.state_dir, "state.json")

    def records(self) -> dict:
        self.db = self.db or self.xray.database()
        return wanted(self.db, self.clock())

    def look(self) -> dict:
        """{tag: {"method", "users", "missing": {email: key}, "extra": {email}}}.
        xray first, the records second (the docstring's step 1)."""
        running = {tag: self.xray.users(tag) for tag in self.records()}
        out = {}
        for tag, want in self.records().items():
            if tag not in running:
                continue                    # turned on just now: the next run's
            have = running[tag]
            out[tag] = dict(want, extra=have - set(want["users"]), missing={
                e: k for e, k in want["users"].items() if e not in have})
        return out

    def bring_back(self, first: dict) -> int:
        """Add who is missing in ``first`` and still is; how many are back."""
        self.sleep(SETTLE_S)
        back = 0
        for tag, now in self.look().items():
            was = (first.get(tag) or {}).get("missing") or {}
            # A key that does not fit stays missing, and the healthcheck says so.
            users = {e: k for e, k in now["missing"].items()
                     if e in was and key_fits(now["method"], k)}
            if not users:
                continue
            self.xray.add(tag, now["method"], users)
            still = (self.records().get(tag) or {}).get("users") or {}
            for email, key in users.items():
                if still.get(email) == key:
                    back += 1
                    continue
                was_in = self.xray.remove(tag, email)
                log.info("%s: %s was turned off or given a new key meanwhile, %s", tag,
                         label_for(email), "taken out again" if was_in else "the panel took it out")
        return back

    def sync(self) -> int:
        old = load_state(self.state_path)
        since = old.get("lost") if isinstance(old.get("lost"), dict) else {}
        state = {"v": 1, "ok": True, "error": "", "lost": since,
                 "looked_at": old.get("looked_at"), "back": old.get("back"),
                 "back_at": old.get("back_at")}
        try:
            seen = self.look()
            if any(i["missing"] for i in seen.values()):
                back = self.bring_back(seen)
                seen = self.look()
                if back:
                    log.warning("brought back %d user(s) xray had lost", back)
                    state.update(back=back, back_at=int(self.clock()))
            now = int(self.clock())
            lost = {label_for(e) for i in seen.values() for e in i["missing"]}
            state.update(
                looked_at=now, lost={l: since.get(l) or now for l in sorted(lost)},
                wanted=sum(len(i["users"]) for i in seen.values()),
                extra=sum(len(i["extra"]) for i in seen.values()))
            if lost:
                log.error("%d user(s) are still not let in: %s", len(lost), " ".join(sorted(lost)))
        except Trouble as e:
            log.error("%s", e)
            state.update(ok=False, error=str(e))
        state["at"] = int(self.clock())
        save_state(self.state_path, state)
        return 0 if state["ok"] and not state["lost"] else 1

    def status(self, names: bool) -> int:
        state = load_state(self.state_path)
        age = int(self.clock()) - state["looked_at"] if state.get("looked_at") else None
        print("last look: " + ("never" if age is None else f"{age} s ago")
              + (f"; last run failed: {state['error']}" if state.get("error") else ""))
        missing = 0
        for tag, i in self.look().items():
            missing += len(i["missing"])
            print(f"{tag}: the panel has {len(i['users'])} on, xray does not let in "
                  f"{len(i['missing'])}, lets in {len(i['extra'])} it should not")
            for email, key in sorted(i["missing"].items()):
                print("  not let in: " + (email if names else label_for(email))
                      + ("" if key_fits(i["method"], key) else " (the key in the panel does not fit)"))
            for email in sorted(i["extra"]):
                print("  should not be in: " + (email if names else label_for(email)))
        return 1 if missing else 0


def main(argv=None, env=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="nekovpn-user-sync")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sync")
    sub.add_parser("status").add_argument("--names", action="store_true")
    args = p.parse_args(argv)
    run = Sync(os.environ if env is None else env)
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
        return run.sync()


if __name__ == "__main__":
    sys.exit(main())
