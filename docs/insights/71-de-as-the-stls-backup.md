# §71. DE as the stls backup: when exit's tunnel is down, stls goes to DE (2026-11-25)

On 2026-11-25 the hosting powered exit off for 37 minutes (11:53–12:30 UTC), and nothing that goes through exit worked. The owner asked to send users through DE in such a case, all users and not only the paid ones: «давай в случае сбоя всех». This covers stls, the main protocol since 2026-11-19.

It was set up by hand. Since 2026-12-26 its two scripts, their units and an installer are in the repo, and the list of people comes from the panel's database. How to install, move and take off: [the runbook](../runbooks/de_backup.md). The steps are drawn in part 12 of [flow 11](../flows/11-monitoring-dpi.md). Until the runbook has been gone through, the servers run what was set up by hand.

## Why a copy of the keys on DE

Inside stls is Shadowsocks-2022 (`2022-blake3-aes-128-gcm`, multi-user): one server key plus one key per user, on exit's inbound :8444. DE knew none of them: its panel only holds the paid users' VLESS Reality keys (§70). So DE got its own Shadowsocks-2022 inbound with the same keys, and entry got a switch in front of the two.

## The path

```
client -> entry :443 shadow-tls -> 127.0.0.1:19443 haproxy (frontend/backend stls_out)
            server exit 127.0.0.1:19442  (sshd -R from exit, nekovpn-revssh) -> exit :8444
            server de   172.17.0.1:19544 backup (sshd -R from DE, nekovpn-revssh-de) -> DE 127.0.0.1:18444
```

## On DE

- `nekovpn-de-backup.service` runs `/usr/local/x-ui/bin/xray-linux-amd64 run -c /etc/nekovpn-de-backup/config.json`.
  - It is the xray of DE's own panel (26.6.22).
  - The settings are `MemoryMax=200M` and `ConditionPathExists` on the config.
  - The inbound listens on 127.0.0.1:18444 only. Users reach it through the tunnel and nothing else.
  - Its log level is `warning`, with no access log.
- `scripts/de_backup_apply.py`, there as `/usr/local/sbin/nekovpn-de-backup-apply`, makes that config from the list on stdin.
  - It is the forced command of exit's push key in root's `authorized_keys`: `restrict,from="<exit's address>",command="/usr/local/sbin/nekovpn-de-backup-apply"`.
  - Only the people and the keys come from exit. The inbound, the outbounds and the routing are written in the script, so a compromised exit cannot open anything but this loopback inbound.
  - One thing wrong with the list, and all of it is refused. The backup goes on with the list it has.
  - It runs `xray run -test` before the swap, and restarts the backup only when the config changed: a restart cuts whoever is on it.
- **People on the backup do not get to DE's own services.**
  - Ports 62789, 11111 and 8081, private addresses and bittorrent are closed by routing, as in DE's own xray (§52).
  - DE's public addresses are closed on the way out, by `finalRules` of the freedom outbound. A routing rule sees what the client asked for, and a name that points at DE gets past it; `finalRules` sees the address xray dials.
  - The script asks the host for its addresses at every list, so a move of DE needs nothing here.
- The tunnel (`nekovpn-revssh-de`, §70) got a fourth forward, `-R 172.17.0.1:19544:127.0.0.1:18444`.

## On exit

`nekovpn-de-backup-push.timer` runs `scripts/de_backup_push.py`, there as `/usr/local/sbin/nekovpn-de-backup-push`, every 5 minutes and 3 minutes after boot.

- **Who is on the list comes from the panel's database**, read-only, by the rule of the user sync (§87); a test keeps the two equal.
  - Until December 2026 it came from `bin/config.json`, and the panel writes that file when xray starts, not on an edit. On the stand a new client is in the running xray 23 s after the edit and never in the file.
  - Compared on 2026-12-26: DE did not know one person whose key is on, and knew one whose key is off.
- **A key that does not fit** (not 16 bytes) is left out and counted. DE refuses a whole list for one such key.
- **An empty list never goes:** it would put everybody out of DE.
- **Names stay on exit.** To DE, in the log and in the state file a person is `n` and 12 hex of sha256 of the panel's name for the client.
- **DE's address is in one file**, `/etc/nekovpn-de-backup/ssh_config`. DE's host key is pinned beside it in `known_hosts`, under the alias `de-node`. The installer writes both.
- **What came of each run** is in `/var/lib/nekovpn-de-backup/state.json`; `nekovpn-de-backup-push status` prints it.
- When exit is down nothing is sent, and DE keeps the last list.

## On entry

- `/etc/ssh/sshd_config.d/61-nekovpn-de.conf` lets `nekovpn-de` hold 172.17.0.1:19544 as well (§70).
- haproxy: frontend and backend `stls_out` (block at the end of `haproxy.cfg`; backup `haproxy.cfg.bak-stls-failover-20261125-140900`):
  - `server exit 127.0.0.1:19442 check inter 10s fall 2 rise 2 observe layer4 error-limit 10 on-error mark-down`;
  - `server de 172.17.0.1:19544 check inter 30s fall 2 rise 2 backup`;
  - `no log`: one line per stls connection would be too much. Server state changes still go to `/var/log/haproxy.log` as `stls_out/exit is DOWN/UP`.
  - The checks are TCP connects to the sshd listeners. exit's xray logs nothing for such an empty connection (checked on 2026-11-25), so the DPI reporter (§66) does not count them as rejects.
- `shadow-tls.service`: `--server 127.0.0.1:19443`, was 19442. Backup `/root/shadow-tls.service.bak-stls-failover-20261125-140941`. The NekoVPN server-first twin (`:2444`, §62) goes through shadow-tls and gets the same failover.

## How it behaves

- **When exit's tunnel closes cleanly** (exit reboots, its sshd stops), entry's sshd drops the listener 19442 at once. haproxy marks `exit` DOWN after two checks, about 20 s, and new stls connections go to DE.
- **After a hard power-off,** as on 2026-11-25, entry's sshd holds the dead session until ClientAlive gives up (15 s × 4). Until then connections hang. The failover comes about 1.5 minutes after the cut.
- **When exit comes back,** its tunnel reconnects and `exit` is UP again after two checks. New connections go to exit; sessions already on DE stay there until the client reconnects.
- **Not covered:**
  - hy2: it exists only on exit;
  - Reality and ws: off;
  - xhr;
  - the SSH emergency path.
- **During a failover:**
  - traffic through DE is not counted against quotas: exit's panel counts, DE's backup does not;
  - users created since the last push cannot connect: at most five minutes' worth.
- **The stls probe goes the users' way,** so during a failover it reads OK through DE. Exit's outage shows on `reach:via:tun`, hy2 and the other protocols. The bot's alerts get out through DE's proxy (§70).
- **DE is small:** 1 CPU, 925 MB, and other people's services on it. It carries everyone for a short outage, not for days.

## When the list does not get there

The healthcheck reads the state file every 15 minutes. `exit_spare:push` is critical when DE has taken no list for 3 hours, exit's own downtime not counted. A late list cuts nobody off today, and until exit goes down nothing else would tell. So it goes to Telegram, but once per incident: the finding carries `repeat: false`, and `check_healthcheck` passes it on. The text has the last error.

It needed watching. DE has not had the right list, or not let anybody in, three times:

| When | What happened | For how long |
|---|---|---|
| 18–19 December 2026 | Exit was down, and the backup let nobody in: DE's clock was 61 s off, and Shadowsocks-2022 takes 30 s. Nothing on DE set the clock; chrony does since. | the whole outage, 15 hours |
| 19 December 2026 | Exit came back with another address, and `from=` on DE had the old one: «Permission denied». | 113 runs, almost 10 hours |
| from 21 December 2026 | DE moved, and its address was written in the script. | five days when it was found |

## Checked on 2026-11-25

- **DE directly** (a throwaway sing-box with the probe user's stls key, to 172.17.0.1:19544): `generate_204` 204; the address seen outside is 212.60.153.208; Telegram answers 302.
- **Through haproxy** (127.0.0.1:19443): 204; the address seen outside is exit's 84.75.76.109, the primary.
- **After switching shadow-tls,** the stls probe through the users' real path answered 204 from exit's address. Within seconds there were 35 new connections, no errors.
- **Pushes:** 88 clients went to DE. The second push answered `unchanged`.
- **No forced failover drill was run.** It needs either a dead exit or a runtime switch for haproxy (there is no stats socket).

## Checked on 2026-12-26

On the stand (`tests/integration/test_de_backup_stand.py`): the panel 3x-ui 3.4.0, a real sshd as DE with the script and the unit from the installer, xray 26.6.22 on both sides.

- A person added in the panel gets through DE after the next push, and one turned off does not. Exit's xray is the same process, and `bin/config.json` still has the old list.
- A push without news leaves the backup's process alone; a download through it is whole.
- One key that does not fit is left out, and the rest get in. The same list with that key in it is refused.
- DE's own service does not answer people on the backup: not by its address, not by a name that points at it, not with such a name in `Host`, not on loopback. Straight, it answers.
- The push key runs the script and nothing else. From another address: «Permission denied». With another pinned host key: nothing is sent. The backup goes on with its list.

The runbook, on two containers with a real systemd that started as the servers are today (the hand-made scripts and units, exit with DE's first address):

- Its steps 1 and 2, word for word, leave the timer and the backup running, and DE's `authorized_keys` as it was.
- `--disable` stops a run that hangs. A killed backup is back within 5 s. The old script and unit go back on DE and work.

## Rollback

- entry: put back the shadow-tls backup (`--server 127.0.0.1:19442`), `systemctl daemon-reload && systemctl restart shadow-tls`.
- entry: remove the `stls_out` block, `haproxy -c -f /etc/haproxy/haproxy.cfg && systemctl reload haproxy`.
- exit: `install_de_backup.sh --role exit --disable`.
- DE: `systemctl disable --now nekovpn-de-backup`, and remove the line with `nekovpn-de-backup-apply` from root's `authorized_keys`.
- Drop the fourth `-R` from `nekovpn-revssh-de` and `172.17.0.1:19544` from `61-nekovpn-de.conf`.

The scripts as they were set up by hand are in this section's text before 2026-12-26: `git show 912409b:docs/insights/71-de-as-the-stls-backup.md`.

## Troubleshooting

- Which way stls goes now:
  - `ss -tn state established '( dport = :19442 )'` counts the connections to exit;
  - `ss -tn state established '( dport = :19544 )'` counts the connections to DE;
  - `grep stls_out /var/log/haproxy.log` shows the state changes.
- The list, on exit: `nekovpn-de-backup-push status`, `journalctl -u nekovpn-de-backup-push`. What each error means is in [the runbook](../runbooks/de_backup.md).
- The backup, on DE: `systemctl status nekovpn-de-backup`, and `/etc/nekovpn-de-backup/config.json` (root only, it holds the keys).
- **The backup is up, has the list and lets nobody in:** compare the clocks. More than 30 s apart, and Shadowsocks-2022 refuses everybody.

**Tests:** `tests/integration/test_de_backup_stand.py` (`requires_docker`, 30 s, no internet once its image is built; CI skips it: run it by hand after a change), `tests/unit/test_de_backup_push.py`, `tests/unit/test_de_backup_apply.py`, `tests/unit/test_install_de_backup_sh.py`, `tests/unit/test_healthcheck_exit_spare.py`, `TestHealthcheckAlerts` in `tests/integration/test_adviser.py`.
