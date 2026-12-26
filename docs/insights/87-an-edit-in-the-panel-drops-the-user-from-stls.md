# §87. An edit in the panel drops the user from stls; the user sync brings them back (2026-12-24)

The panel on exit is 3x-ui 3.4.0. On every edit of a client it removes the client from the running xray and adds them again. On a Shadowsocks-2022 inbound the second half always fails (`Unknown account type: xray.proxy.shadowsocks_2022.ServerConfig`): the panel hands xray the inbound's settings in place of the user's key. Shadowsocks is what stls carries, and stls is the way in that works from Russia.

## Why it stays broken

- xray's config holds no term and no quota. When only those change, the panel sees nothing to rebuild for, and the user stays out.
- Two things bring everybody back by themselves, so the fault comes and goes by chance:
  - **somebody's key runs out of quota or term**: the panel restarts xray at once, for everybody (`restartXrayOnClientDisable`, on by default and on exit);
  - **a new client is added**: the panel builds the inbound anew from its database within 30 s.
- Deleting a client, or turning a key off and on again, brings nobody back (the stand, over a minute after each).
- vless and vmess are not affected: the user's app still shows a working key, and only stls does not connect.

What edits a client: a payment, /expire, /quota, the dashboard, the first profile NekoVPN fetches (a trial quota becomes 10 GB, §43), and the monthly renewal, which edits everybody.

| When | Who was out of stls | For how long |
|---|---|---|
| 2–4 December 2026, after the keys' dates were moved (§74) | 79 users | 44 h |
| 24 December 2026, after seven payers were extended | 7 payers | 7 h |
| Stand: the monthly renewal of 90 clients on 3.4.0 | 90 of 90 | until xray restarts |

Nobody was told. The healthcheck compared the running xray with `bin/config.json`, and the panel writes that file when the xray process starts, not on an edit. **`bin/config.json` is no source for who should be let in; the panel's database is.**

## The user sync on exit

`scripts/xray_user_sync.py`, every minute from a systemd timer, as root ([runbook](../runbooks/user_sync.md)):

1. It asks the running xray whom each Shadowsocks-2022 inbound lets in, then the panel's database whom it should.
2. Somebody is missing: it looks again 5 s later. The panel takes a user out for a moment on every edit.
3. Whoever is missing both times is added through xray's own API. No restart; nobody else's connection is cut. A key that is empty or too short is never sent: xray takes it, lists its user, and from then on lets nobody new in, while by its names all is well.
4. It reads the database once more and takes out whoever was turned off or given a new key meanwhile; the new key goes in with the next run. It removes nobody else.

On the stand, a renewal of 90 clients with the sync running: nobody lost at the end, 70 s out at the longest, 45 s in the middle.

It mends Shadowsocks only. The database is opened read-only, where the panel's container has it mounted from. Names and keys stay out of its log and its state file.

## After the monthly renewal

The bot asks the newest healthcheck report that could look at exit whether the sync is alive (`user_sync`, `bot/services/exit_users.py`). If it is not, or that report is older than 35 min, the bot restarts xray on exit once through the panel, after the last edit: everybody is in, and everybody's connection breaks for a moment. The admins are told either way it ends. The restart also stands between a dead sync and the 1st of the month.

## What the healthcheck says

It compares the running xray with the panel's database on every inbound, by the same rule as the sync (a test keeps the two equal), and looks twice too.

- `exit_users:lost`, critical: the panel has users on whom xray does not let in. Those out of Shadowsocks are left to a live sync for 3 minutes. Its next command restarts xray, except where the panel's database holds a Shadowsocks key that is empty or too short: xray does not start with one, and the restart would cut off everybody. The panel itself writes no such key; an edit of its database by hand can.
- `exit_users:sync`, warn: the sync has not looked for 5 minutes. Never installed, or taken off with `--disable`, is not a fault and gives no finding.

## Rules

- **After any edit of a client in exit's panel, by hand or by a script, check the running xray, not the panel**: `nekovpn-user-sync status` on exit.
- **Delete a client through the bot, not on the panel's page.** The page takes the client out of the running xray on the last of their inbounds only: on the others they get in until xray restarts. The bot's delete (`bulkDel`) takes them out of every one. `nekovpn-user-sync status --names` shows who is in Shadowsocks and should not be; the sync itself removes nobody it did not add.
- **DE's list of people (§71) comes from the panel's database too**, by the same rule, since `scripts/de_backup_push.py`. The job it replaces read `bin/config.json`: a user added since xray last started was not on DE.
- **3x-ui 3.4.2 fixes the fault** (xray 26.6.27). On the stand its renewal loses nobody. After that update `exit_users:lost` stays useful; the sync and the bot's restart can go together. The panel goes on writing `bin/config.json` only when xray starts, so DE's list (§71) keeps its source. Do not take off the sync alone: the bot would restart xray every month.

**Tests:** `tests/integration/test_user_sync_stand.py` (`requires_docker`, 40 s, no internet; CI skips it: run it by hand after a change and before a panel update) — the real panel 3.4.0 and its xray: an edit of a quota loses the user, one run brings them back and the panel counts their traffic as before, a download through another user's connection is whole, a key that does not fit keeps nobody else out. `tests/unit/test_xray_user_sync.py`, `tests/unit/test_healthcheck_exit_users.py`, `tests/integration/test_renewal_exit_users.py`, `tests/unit/test_install_user_sync_sh.py`.
