# §83. The bot's watchdog on DE: who says so when the bot is silent (2026-12-24, IMPROVEMENT_PLAN G8 step 1)

The probes, the alert tick and the healthcheck all run on entry and speak through the bot. When the bot itself is silent, nobody is told:
- 19–20.11: the tunnel jammed, and for ten hours the bot could not say so (§64);
- 21.11: exit's network was gone for 20 minutes, no alert;
- 25.11: the hosting powered exit off for 37 minutes, both of the bot's proxies were out (§70, §71).

Plan G8 gives the job to a watchdog on Telegram Serverless. On 2026-12-23 the owner had no access to that platform: Telegram opens it per bot on request, and BotFather's waitlist has no dates. The watchdog does not need it. This section is the watchdog on our own server.

**State on 2026-12-24.** The watchdog's own half is in the repo: the script, its unit and timer, the installer, the forward in DE's tunnel unit, the runbook. Nothing is installed on any server. The bot's half (part 10 of the flow: the token through the dashboard, the `/health` field) is drawn and not built.

## Where it runs and what it asks

- **A systemd timer on DE**, every minute: `scripts/bot_watchdog.py`, one run and out. Standard library only; the unit runs a root-owned copy with `python3 -I`.
- **It asks the bot's `/health` by two paths at once:**
  - `exit`: the subscription mirror. Cloudflare → Caddy on exit → the `-L 18448` of exit's control tunnel → the bot's HTTPS listener `:8448`. It existed already, and it is the path the apps fetch their subscription by.
  - `de`: `127.0.0.1:18448` on DE, a new `-L` in DE's own tunnel, to the same listener. The hop's certificate is the only trust anchor and `entry-hop.invalid` the name, as on exit (§53).
- **The verdict:**
  - both answer: fine;
  - one answers: «the bot is alive, one path is down»;
  - none: «nothing answers»;
  - the bot answers but its `/health` says Telegram has not answered it for 180 s: «alive but mute». The field is `telegram.ok_age_s`. The bot does not send it yet, and a bot without it is never mute.

## Why this design

**Poll, not a heartbeat from the bot.**
- A heartbeat is one signal. Its silence cannot tell a dead bot from a dead tunnel, and telling them apart was the point.
- A heartbeat needs a job in the bot, a new `-R` port on entry's docker bridge that every container there can reach (so a shared secret too), and a daemon on DE that always listens.
- The poll needs one `-L` in DE's tunnel and two sshd lines on entry.

**DE, not exit.**
- Exit already had the forward to the bot. But exit went down three times in a month (21.11, 25.11, and 18.12 for 15 hours), and a watchdog there goes down with it.
- Exit has one path to the bot. From DE there are two.
- The two paths ride the two tunnels the bot reaches Telegram by (exit's control tunnel, DE's tunnel). While one answers, the bot can speak for itself. When neither does, it cannot, and the watchdog must.

## What had to be opened

- **DE's tunnel unit** (`systemd/nekovpn-revssh-de.service`): `-L 127.0.0.1:18448:127.0.0.1:8448`. Until now that tunnel carried forwards from entry to DE only.
- **entry's sshd, for `nekovpn-de`:** `AllowTcpForwarding yes` (it was `remote`) and `PermitOpen 127.0.0.1:8448`. The account can now open exactly one destination. `PermitListen` is unchanged. That file is hand-made and not in the repo (§70); the runbook has the lines.
- **Nothing faces the internet.** The forward listens on DE's loopback.
- **The trap of `ExitOnForwardFailure`:** with a `-L` whose port is taken, ssh exits and the whole tunnel never comes up: the bot's second Telegram proxy, the stls backup, the DE panel. `scripts/install_revssh.sh` now refuses before it writes anything when another program holds the port. DE hosts other people's services.

## How it speaks

- **Once per verdict.** A verdict is said when it differs from what was last said and has held for 2 runs in a row; a recovery takes 3. A failure is paged about two minutes after it starts. Nothing repeats, neither every minute nor every two hours.
- **Runs more than 3 minutes apart are not in a row.** After DE was off, the count starts again.
- **Every change is one message:** a second path going down under an open incident, one of two coming back.
- **The state is a file** (`state.json` in the unit's state directory). A reboot neither loses an open incident nor raises it again; the recovery still gives the outage's length.
- **A message Telegram did not take changes nothing.** The next run tries again, and a run says only the verdict it saw itself. So DE's own network loss raises no alarm: while DE is offline it cannot speak, and when it is back the paths answer.
- **What a run saw is stored before it speaks.** The unit kills a run at `TimeoutStartSec` (55 s); the script's own limits add up to less (20 s for all paths, 5 s per settings request, 8 s per message). A socket timeout bounds one step, not a call, so each call has a wall-clock limit of its own.
- **Straight from DE to the Bot API, with a separate bot's token.** The main bot's token never leaves entry.
- **The reason is in the message,** and on the tunnel path it says where it broke:
  - the local port closed: DE's tunnel is not up;
  - the port open and the connection dropped: entry is up, the bot's listener is not;
  - a timeout behind an open port: the bot hangs.

  From Cloudflare, 520–530 means exit does not answer; 502 from Caddy means exit is up and did not reach the bot.

## The token: never typed into a terminal

The owner's word of 2026-12-24: the second bot's token goes in through chat or the web panel. So:
- **The installer asks for no token** and has no flag for one.
- **It makes a key** on DE (32 random bytes, 0600, never printed) and prints its sha256. The bot will be given that fingerprint, never the key.
- **Every run the watchdog asks the bot for its settings**: `GET /api/watchdog/settings?have=<version>` with `Authorization: NekoWatchdog <key>`, over the `de` path alone. The config refuses a settings path without a pinned certificate: through Cloudflare the key and the token would be read in the middle.
- **A newer version is written to `settings.json`** (0600, the unit's own user), and the same run names it back, so the bot can forget the token.
- **Today's bot has no such route.** The question is a quiet 404, checked against the real bot.
- **Root's manual file** (`/etc/nekovpn-bot-watchdog/manual-settings.json`) wins when it holds a token: for the day the bot does not come back.
- **The bot's half is part 10 of the flow and is not built:** the dashboard block «Сторож бота», the token sealed on the page as the main bot's is (§54), held in memory for at most 15 minutes, handed out only to the right key and only to a request that came through no proxy.

## The unit

- `DynamicUser=yes`, no capabilities, `ProtectSystem=strict`: on a host with other people's services it can touch none of them.
- The key and root's manual settings reach it as credentials (`LoadCredential`, systemd 247+); the installer refuses an older systemd.
- Its state is `StateDirectory=nekovpn-bot-watchdog`, 0700.
- `nekovpn-bot-watchdog check | fingerprint | say-test | clear-manual` runs the same copy by hand. It refuses `run`: a run by hand would write the state as root under the unit's user.
- **Never started under a real systemd yet.** `systemd-analyze verify` (systemd 255, the dev machine) takes both unit files, and `systemd-analyze security --offline` rates the service 3.0, «OK». DE has systemd 252; the first real start is the install.
- **Root's manual file is emptied, never removed** (`clear-manual`): the unit is handed it as a credential and is not expected to start without it. The installer puts a missing one back.

## What it does not see

- **The watchdog itself down.** The bot pages a dead DE (`protocol_down:de`). A stopped timer nobody sees until the bot's half shows when the watchdog last asked.
- **An outage that takes DE and exit together.** The bot then has no way to Telegram and the watchdog is down. A second watchdog outside our servers covers that (G8, when the platform opens).
- **A filter between users and entry.** The watchdog reaches the bot from abroad through tunnels; what users in Russia see is G6 (§80).

## Lessons

- A watcher must not stand where the thing it watches stands, nor speak through it.
- Two paths that share nothing but the target turn «it does not answer» into a diagnosis.
- An `ExitOnForwardFailure` tunnel carries everything or nothing: check a new forward's port before the unit changes.

**Tests:**
- `tests/unit/test_bot_watchdog.py`: the verdict, the streak, whole runs with a clock the test moves (one message per verdict, a reboot, an untaken message, DE's own network loss), the settings from the bot, the token out of every log line, real sockets on loopback (the pin by the hop's name, another certificate, proxy variables ignored), and the script as the unit runs it.
- `tests/integration/test_bot_watchdog_stand.py`: the real bot with both listeners and a loopback Bot API: today's `/health`, the HTTPS listener gone, the bot gone and back, another certificate, the quiet 404.
- `tests/unit/test_install_bot_watchdog_sh.py`: the installer under a fake `systemctl` and tripwires: the key made once and never printed, no token asked, a private key never taken for the pin, nothing written when a check fails, the units' hardening, the run's limits under the unit's.
- `tests/unit/test_install_revssh_sh.py`: DE's forward, and the port that something else holds.
- `tests/unit/test_bot_watchdog_runbook.py`: the runbook names what exists.
- 51 mutants of the script on a throwaway copy: 49 killed at once, the other two after a test was added for each (an error status with a «healthy» body; a state file of another version).

**Install:** `docs/runbooks/bot_watchdog.md`, each step on the owner's word.
