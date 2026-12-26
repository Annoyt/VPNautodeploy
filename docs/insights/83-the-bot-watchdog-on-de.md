# §83. The bot's watchdog on DE: who says so when the bot is silent (2026-12-24, IMPROVEMENT_PLAN G8 step 1)

The probes, the alert tick and the healthcheck all run on entry and speak through the bot. When the bot itself is silent, nobody is told:
- 19–20.11: the tunnel jammed, and for ten hours the bot could not say so (§64);
- 21.11: exit's network was gone for 20 minutes, no alert;
- 25.11: the hosting powered exit off for 37 minutes, both of the bot's proxies were out (§70, §71).

Plan G8 gives the job to a watchdog on Telegram Serverless. On 2026-12-23 the owner had no access to that platform: Telegram opens it per bot on request, and BotFather's waitlist has no dates. The watchdog does not need it. This section is the watchdog on our own server.

**State on 2026-12-24, 23:23 UTC.** Both halves are in the repo and on the servers. The watchdog's: the script, its unit and timer, the installer, the forward in DE's tunnel unit, the runbook. The bot's: the dashboard block «Сторож бота», the route the watchdog asks, the `/health` field.
- 13:16 UTC: the bot deployed with its half.
- 13:49 UTC: entry's sshd got the two lines for `nekovpn-de`.
- 23:17 UTC: DE's tunnel reinstalled from the repo with the forward, then the watchdog. Its timer runs since 23:18; every minute both paths answer.
- **Left to the owner:** the watchdog bot in @BotFather, then its token, the topic and the key's fingerprint in the dashboard. Until then the watchdog counts and says nothing.
- **Not seen on prod yet:** a message from the watchdog and the token's way to DE (both wait for that step), and an outage: none was provoked.

## Where it runs and what it asks

- **A systemd timer on DE**, every minute: `scripts/bot_watchdog.py`, one run and out. Standard library only; the unit runs a root-owned copy with `python3 -I`.
- **It asks the bot's `/health` by two paths at once:**
  - `exit`: the subscription mirror. Cloudflare → Caddy on exit → the `-L 18448` of exit's control tunnel → the bot's HTTPS listener `:8448`. It existed already, and it is the path the apps fetch their subscription by.
  - `de`: `127.0.0.1:18448` on DE, a new `-L` in DE's own tunnel, to the same listener. The hop's certificate is the only trust anchor and `entry-hop.invalid` the name, as on exit (§53).
- **The verdict:**
  - both answer: fine;
  - one answers: «the bot is alive, one path is down»;
  - none: «nothing answers»;
  - the bot answers but its `/health` says the Bot API gave it no good answer for 180 s: «alive but mute». The field is `telegram.ok_age_s`; a bot without it (an older deploy) is never mute.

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
- **Root's manual file** (`/etc/nekovpn-bot-watchdog/manual-settings.json`) wins when it holds a token: for the day the bot does not come back.

**The bot's half** (`bot/services/watchdog_link.py`, Settings → «Сторож бота» in the dashboard):
- **The page seals the token** as it seals the main bot's (§54), and sends neither the main bot's token nor a request without a fingerprint.
- **The bot checks before it keeps anything:**
  - it is another bot's token. The main bot's must never leave entry, and a watchdog that speaks with it says nothing once it is revoked;
  - Telegram accepts it (getMe through the bot's proxies);
  - it can post: a test line goes to the topic with it. A bot that was not added to the forum is found at the form, not at the first outage.
- **What is kept:** the chat, the topic, the watchdog bot's name, the fingerprint and a version number in `app_settings`; an audit row. The token is held in the process's memory only, for 15 minutes at most. No setting, no audit row, no log line and no answer to the dashboard carries it; it reaches neither entry's disk nor the backup.
- **What the watchdog is handed:**
  - 404, in the words of a route that is not there, until a fingerprint was given;
  - 403 to any other key, and to any request with a header a proxy adds (`X-Forwarded-For`, `CF-Ray` and the like): through exit's Caddy and Cloudflare the token would be read on the way;
  - to the right key, the new version: the chat, the topic and the token together.
- **A version never travels without its token.** Once the token is gone from the bot (nobody came in time, the bot restarted), the watchdog is told nothing new and the block asks for the token again. So when the watchdog names a version back, it holds that version's token: the bot drops its copy and writes down when it was taken, also when it restarted in between.
- **Every change comes with the token.** The bot does not keep it, so it cannot test another topic without it, and a reinstalled DE has neither key nor token.
- **The bot sees the watchdog.** The block shows when it last asked: «на связи N с назад». There is no alert on it.

**`/health` says how Telegram hears the bot.** `telegram.ok_age_s` is the seconds since the Bot API last gave the bot a 2xx answer, counted from its first request while none has come. The long poll returns every 30 s with or without updates, so on a healthy bot it stays under a minute. A process that never called Telegram says nothing. Dead proxies and a revoked token read the same: no good answer.

## The unit

- `DynamicUser=yes`, no capabilities, `ProtectSystem=strict`: on a host with other people's services it can touch none of them.
- The key and root's manual settings reach it as credentials (`LoadCredential`, systemd 247+); the installer refuses an older systemd.
- Its state is `StateDirectory=nekovpn-bot-watchdog`, 0700.
- `nekovpn-bot-watchdog check | fingerprint | say-test | clear-manual` runs the same copy by hand. It refuses `run`: a run by hand would write the state as root under the unit's user.
- **Its first start under a real systemd was the install.** Before it, `systemd-analyze verify` (systemd 255, the dev machine) took both unit files, and `systemd-analyze security --offline` rates the service 3.0, «OK». On DE (systemd 252) the unit was started once by hand before its timer: `Result=success` within a second, the state directory made for the dynamic user (0700), `state.json` in it (0600), both credentials handed over. The runbook keeps that start as a step.
- **Root's manual file is emptied, never removed** (`clear-manual`): the unit is handed it as a credential and is not expected to start without it. The installer puts a missing one back.

## What it does not see

- **The watchdog itself down.** The bot pages a dead DE (`protocol_down:de`). A stopped timer shows only in the dashboard block («не выходил на связь N мин»); nothing pages it.
- **An outage that takes DE and exit together.** The bot then has no way to Telegram and the watchdog is down. A second watchdog outside our servers covers that (G8, when the platform opens).
- **A filter between users and entry.** The watchdog reaches the bot from abroad through tunnels; what users in Russia see is G6 (§80).

## Lessons

- A watcher must not stand where the thing it watches stands, nor speak through it.
- Two paths that share nothing but the target turn «it does not answer» into a diagnosis.
- An `ExitOnForwardFailure` tunnel carries everything or nothing: check a new forward's port before the unit changes.
- A restart of the tunnel trades a session that holds for a new login. Log in once more beside it first, with only the new forward: on 2026-12-24 that second session showed the sshd lines, the pin and the login itself before the running tunnel was touched.
- A `-L` that entry does not allow never shows at login. ssh opens its local port either way, and the refusal comes with the first connection through it: «соединение оборвано».
- The backup of a unit is everything the unit reads. The hand-made unit looked entry's host key up by address; the installer keeps it under the alias `entry-node`. Put back alone, the old unit ends in `Host key verification failed`. The runbook's roll back restores the unit, `/etc/nekovpn-revssh` and the helper together.

**Tests:**
- `tests/unit/test_bot_watchdog.py`: the verdict, the streak, whole runs with a clock the test moves (one message per verdict, a reboot, an untaken message, DE's own network loss), the settings from the bot, the token out of every log line, real sockets on loopback (the pin by the hop's name, another certificate, proxy variables ignored), and the script as the unit runs it.
- `tests/integration/test_bot_watchdog_stand.py`: the real bot with both listeners and a loopback Bot API: today's `/health`, the HTTPS listener gone, the bot gone and back, another certificate, the quiet 404.
- `tests/unit/test_install_bot_watchdog_sh.py`: the installer under a fake `systemctl` and tripwires: the key made once and never printed, no token asked, a private key never taken for the pin, nothing written when a check fails, the units' hardening, the run's limits under the unit's.
- `tests/unit/test_install_revssh_sh.py`: DE's forward, and the port that something else holds.
- `tests/unit/test_bot_watchdog_runbook.py`: the runbook names what exists.
- `tests/integration/test_bot_watchdog_runbook_stand.py` (docker; CI skips it, run it by hand): the runbook's blocks for DE as they are written, on a real ssh and sshd. The tunnel's set kept, the tunnel and the watchdog installed, the second session with each of its answers, the unit put back alone, the roll back. 23 spoiled versions of the runbook, the installers and the tunnel's unit: each turns it red at the step it spoils.
- `tests/integration/test_watchdog_link.py` (real sqlite, the real WebAppServer for the routes): every refusal of the form keeps nothing; the token on no disk, in no log and in no answer; the handout to the right key only and never through a proxy; a version only with its token; a restart between the handout and the answer; `/health`'s field.
- The stand again, both ends real: a token given to the bot's service is fetched by the script over the pinned listener, written on its side, named back and forgotten by the bot; another key gets nothing; the bot's word on Telegram reads as mute.
- `TestWatchdogSettings` in `tests/e2e`: Chromium seals the token, the bot opens it, the watchdog's question fetches it and the page says so; the main bot's token and a missing fingerprint never leave the page.
- Mutants on throwaway copies. 51 of the script: 49 killed at once, the other two after a test was added for each (an error status with a «healthy» body; a state file of another version). 44 of the bot's half (the service, its routes, the Telegram age): 42 killed at once; one needed a test (a 200 from Telegram's side without `ok: true`), and one was no mutant as written and was killed once it noted the caller before the key check.

**Install:** `docs/runbooks/bot_watchdog.md`, each step on the owner's word. Done on 2026-12-24 (the state above); what the install showed is in the runbook: the whole set to keep before the tunnel's unit is replaced, the second session, the unit's first start by hand. Its blocks for DE run as they are written on the stand above.
