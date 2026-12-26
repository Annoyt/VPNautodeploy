# Runbook: the unit agent on exit (AGENTS.md §77)

The agent keeps protocols in containers of their own on exit (`unit-<name>`). The bot decides their users; traffic and online addresses go back to it. Step 1 serves testers only. The panel and the users' tunnel are not touched.

Every step on prod needs the owner's «да» first.

## Before

- **The bot answers the routes.** `deploy_to_entry.sh` with this change.
- **The testers are set**, one-off, chat_ids separated by spaces:
  ```
  app_settings.unit_testers = "<chat_id> <chat_id>"
  ```
- **On exit the reporter's settings exist:** `/etc/exit-dpi.env` with `BOT_URL`, `BOT_CA_FILE`, `DPI_REPORT_TOKEN` (§53, §66).

## Install (exit, root, from a fresh copy)

`/opt/vpn-bot` on exit is a stale copy from August, owned by uid 1000: never install from it. The files go from the dev machine's checkout of `main` into a temporary directory, as for the hy2 relay:

```bash
D=$(ssh vpn-exit mktemp -d)
ssh vpn-exit "mkdir $D/scripts $D/systemd"
scp scripts/unit_agent.py scripts/install_unit_agent.sh "vpn-exit:$D/scripts/"
scp systemd/nekovpn-unit-agent.service systemd/nekovpn-unit-agent.timer "vpn-exit:$D/systemd/"
ssh vpn-exit "bash $D/scripts/install_unit_agent.sh"
```

Keep `$D` until the timer is started (below). This installs `/usr/local/lib/nekovpn-units/unit_agent.py`, `/usr/local/sbin/nekovpn-unit-agent`, the service and the timer. The timer does not start yet.

## The first unit

Pick a port free on exit's loopback that nothing else uses: not 443, 8444, 2026, 62789, 9979, 8400, 8402, 22022, 19460 or 8888 (the agent refuses these). Then:

```bash
nekovpn-unit-agent new-unit --name rt1 --port 19461 --publish 172.17.0.1 --dest www.google.com:443 --sni www.google.com
nekovpn-unit-agent status
```

- Do not take `www.microsoft.com` as a dest. Its certificate chain outgrew xray's buffer (§23); the stand of 2026-12-03 failed on it.
- `--publish 172.17.0.1` is for a unit behind the front on exit (below): the address of docker's own bridge, closed to tunnel users as loopback is (§52). Without it the port is on 127.0.0.1.
- Behind entry's haproxy the unit expects a PROXY v2 header, as Reality does. `--no-proxy-protocol` is only for a direct test.
- `new-unit` prints the public half (pbk, short ids). The private key stays in `/etc/nekovpn-units/units.json` (0600).

## Start

```bash
ssh vpn-exit "bash $D/scripts/install_unit_agent.sh --enable && rm -rf $D"
systemctl start nekovpn-unit-agent.service; journalctl -u nekovpn-unit-agent -n 20 --no-pager
docker ps --filter label=nekovpn.unit --format '{{.Names}} {{.Status}} {{.Ports}}'
```

The journal shows `unit rt1: starting`, then nothing on a quiet minute.

## Check

```bash
nekovpn-unit-agent status
docker exec unit-rt1 xray api inboundusercount -s 127.0.0.1:10085 -tag=unit-in
```

- The count equals the testers who hold a key.
- In the dashboard, `GET /api/admin/units` shows the unit `running`, its users, `online_now` and today's bytes.

## The way in from the app (§81)

The NekoVPN app reaches the unit on exit directly, past entry, through the server-first front on exit. Install the front from the same kind of fresh copy:

```bash
D=$(ssh vpn-exit mktemp -d)
ssh vpn-exit "mkdir $D/scripts $D/systemd"
scp scripts/server_first_front.py scripts/install_server_first_front.sh "vpn-exit:$D/scripts/"
scp systemd/server-first-front.service systemd/nekovpn-sf-front*.conf.example "vpn-exit:$D/systemd/"
ssh vpn-exit "bash $D/scripts/install_server_first_front.sh --exit && rm -rf $D"
```

- It listens on `:10022` and leads to `172.17.0.1:19461`, rt1. Another unit or port goes into `/etc/nekovpn-sf-front.conf` on exit, then `systemctl restart server-first-front.service`: the front reads the file only when it starts.
- Both example configs go along: the installer compares the config with each to refuse the other node's. Always with `--exit` there. Without it a run stops only where the front was installed with `--exit` before; on a fresh exit it installs entry's config.
- In entry's `.env`, and as three lines in its hand-kept compose, then `docker compose up -d --no-deps vpn-bot`:
  ```
  SF_EXIT_HOST=<exit's public address>
  SF_EXIT_PORT=10022
  SF_EXIT_UNIT=rt1
  ```
- The users the unit carries get the server at the app's next refresh (within 6 hours, or by hand in the app).
- Every payer instead of single testers: `app_settings.unit_testers = "paid"`. Chat_ids may stand beside the word.
- When exit's address changes, change `SF_EXIT_HOST`.

## A unit from before 2026-12-24: from loopback to the bridge

rt1 was made without `--publish`, and the front led to `127.0.0.1:19461`. There docker passes every byte through a proxy process of its own, and one payer's downloads slow the others down (§81). The unit and the front's route move together. In between, the direct server is away for a minute or two; the app goes on through entry.

The programs first, both on the old address:

1. The new agent (`install_unit_agent.sh`, as above). Within a minute it recreates rt1 with buffer limits of its own; `docker inspect -f '{{json .HostConfig.Sysctls}}' unit-rt1` shows three settings.
2. The new front: `install_server_first_front.sh --exit` from a fresh copy, as above.

Then the move, in one go. Every unit on loopback moves, and today that is rt1 alone:

```bash
cp -p /etc/nekovpn-units/units.json /root/units.json.bak-$(date +%Y%m%d)
cp -p /etc/nekovpn-sf-front.conf /root/nekovpn-sf-front.conf.bak-$(date +%Y%m%d)
sed -i 's/"publish": "127\.0\.0\.1"/"publish": "172.17.0.1"/' /etc/nekovpn-units/units.json
sed -i 's/ 127\.0\.0\.1:19461 / 172.17.0.1:19461 /' /etc/nekovpn-sf-front.conf
systemctl start nekovpn-unit-agent.service
systemctl restart server-first-front.service
ss -ltn 'sport = :19461'
```

Look from entry: `systemctl start protocol-healthcheck.service`, and no `exit_front` in the report.

Back: the two copies in `/root` over the files, then the same `systemctl start` and `systemctl restart`. The new front works on the old address too. Its previous version is `/usr/local/lib/nekovpn-sf-front/server_first_front.py.prev`; that one refuses a config with a `max_per_ip` line.

## When something is off

- **`spec-failed` in the report.** A changed spec did not come up. The previous config runs and the agent retries after 30 min. Fix the spec (`/etc/nekovpn-units/units.json`, then a sync); a fixed spec goes in at once.
- **`no user list from the bot`.** Users stay as they are. Look at the hop (§53) and the bot.
- **`report not taken`.** Traffic waits in `/var/lib/nekovpn-units/spool.json`, up to a week. It goes when the bot answers, each batch counted once.
- **`the bot lists nobody … kept`.** The bot's list is empty and the unit has users. If that is meant, put `UNIT_ALLOW_EMPTY=1` in `/etc/nekovpn-units.env` for one sync.

## Roll back

The users' way first, or the bot pages and goes on offering a server that is gone:

1. In entry's `.env`, empty `SF_EXIT_HOST`, then `docker compose up -d --no-deps vpn-bot`.
2. On exit, `install_server_first_front.sh --remove` from a copy.

Then the unit, on exit:

```bash
systemctl disable --now nekovpn-unit-agent.timer
nekovpn-unit-agent remove-unit --name rt1
```

- Stopping the timer alone leaves the containers running as they are (`install_unit_agent.sh --disable` does the same from a copy). About 13 minutes later the bot pages `unit:rt1:silent` while `SF_EXIT_HOST` is set.
- `remove-unit` reads the unit's counters, removes its container, configs and spec, and reports it removed.
