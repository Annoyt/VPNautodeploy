# Runbook: the user sync on exit (AGENTS.md §87)

Every minute it returns to the running xray the users the panel dropped from Shadowsocks on an edit. It restarts nothing and changes nothing in the panel.

Every step on prod needs the owner's «да» first.

## Install (exit, root, from a fresh copy)

`/opt/vpn-bot` on exit is a stale copy: never install from it. From the dev machine, in a checkout of `main`:

```bash
D=$(ssh vpn-exit mktemp -d)
ssh vpn-exit "mkdir $D/scripts $D/systemd"
scp scripts/xray_user_sync.py scripts/install_user_sync.sh "vpn-exit:$D/scripts/"
scp systemd/nekovpn-user-sync.service systemd/nekovpn-user-sync.timer "vpn-exit:$D/systemd/"
ssh vpn-exit "bash $D/scripts/install_user_sync.sh"
```

This installs `/usr/local/lib/nekovpn-user-sync/xray_user_sync.py`, `/usr/local/sbin/nekovpn-user-sync`, the service and the timer. The timer does not start yet. Look first; this changes nothing:

```bash
ssh vpn-exit nekovpn-user-sync status
```

`inbound-8444: the panel has N on, xray does not let in 0, lets in 0 it should not` is a quiet exit. N is the number of keys that are on. Whoever is not in, or should not be, is listed below that line.

## Start

```bash
ssh vpn-exit "bash $D/scripts/install_user_sync.sh --enable && rm -rf $D"
ssh vpn-exit "sleep 70; systemctl list-timers nekovpn-user-sync.timer --no-pager; nekovpn-user-sync status"
```

- `last look` is less than 70 s ago.
- On a quiet minute the journal holds only systemd's own lines: `journalctl -u nekovpn-user-sync -n 20 --no-pager`.

## Then on entry

- **The healthcheck**, from the deployed copy: `sudo /opt/vpn-bot/scripts/install_protocol_healthcheck.sh`. The next report has `"user_sync": "alive"`:
  ```bash
  ssh entry "sudo python3 /usr/local/lib/nekovpn-healthcheck/protocol_healthcheck.py --json | grep user_sync"
  ```
- **The bot**, by the usual deploy. Without a report that says `alive` it restarts xray once after the monthly renewal.

## When something is off

- **`healthcheck:exit_users:lost`.** Who it is: `nekovpn-user-sync status --names` on exit. The journal says why: `journalctl -u nekovpn-user-sync -n 30 --no-pager`.
  - `(the key in the panel does not fit)` beside the user: it is empty or too short. Issue the key anew. **Do not restart xray before that: it does not start with such a key, and nobody gets in.**
  - An inbound other than `inbound-8444`: the sync does not mend it. Restart xray in the panel; everybody's connection breaks for a moment.
- **`lets in N it should not`, N above 0 for more than a minute.** Most likely a client deleted on the panel's own page: it leaves them in the running xray on all their inbounds but the last. `nekovpn-user-sync status --names` says who. The sync does not remove them; restart xray in the panel. Delete clients through the bot: it takes them out of every inbound.
- **`healthcheck:exit_users:sync`.** `systemctl status nekovpn-user-sync.timer nekovpn-user-sync --no-pager`. The last error is also in `nekovpn-user-sync status`.
- **The panel is moved.** Nothing to do: the sync and the healthcheck ask docker where the container `3x-ui` keeps `/etc/x-ui`. **Renamed**: change the name in the repo, in `scripts/xray_user_sync.py` and `scripts/protocol_healthcheck.py`, and install both again.

## Take it off

```bash
bash install_user_sync.sh --disable     # from a copy, as above
```

It stops the timer and the run under way, and removes the state file, so the healthcheck does not call the sync broken. The bot then restarts xray after every monthly renewal, until the panel is 3.4.2 and that step is removed too (§87).
