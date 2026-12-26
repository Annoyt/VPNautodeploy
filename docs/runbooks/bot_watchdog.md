# Runbook: the bot's watchdog on DE (AGENTS.md §83)

Everything that watches the service runs on entry and speaks through the bot. The watchdog stands outside: a timer on DE asks the bot's `/health` every minute by two paths and pages the owner through a separate bot when the bot goes silent. The flow is parts 9 and 10 of `docs/flows/11-monitoring-dpi.md`.

Every step on prod needs the owner's «да» first. DE hosts other people's services: touch nothing there but the files named here.

The watchdog runs on DE since 2026-12-24: steps 1–3 were done that day (§83). They stay here for a reinstall and for what each one changed.

## What goes where

| Where | What | Who can undo it |
|---|---|---|
| entry | two lines in sshd's block for `nekovpn-de` | the backup of that file |
| DE | the tunnel's unit with its `-L` forward, entry's address and host key beside it | the backup of step 2: the unit, `/etc/nekovpn-revssh`, the helper |
| DE | the watchdog: a copy of the script, its config, its key, two units | `--disable`, then the files below |
| the bot on entry | a deploy with the «Сторож бота» block and its routes | a deploy of the commit before |
| the dashboard | the watchdog bot's token, the topic, the key's fingerprint | a new entry replaces the old one |

## Before

- **A clean copy of `main`.** The blocks below send files from the current directory. Run them in a fresh checkout of `origin/main`, not in a working copy with other work in it.
- **The bot answers the watchdog's routes:** `./scripts/deploy_to_entry.sh` with this change (on prod since 2026-12-24). Until then the dashboard has no «Сторож бота» block, the watchdog's question for its settings gets a 404, and `/health` says nothing about Telegram; the watchdog itself runs either way.
- **The watchdog's own bot:** @BotFather → `/newbot`, then add it to the forum group, with the right to write in the topic. The owner does this; its token goes into the dashboard in step 4 and nowhere else.
- **The hop's certificate**, the public half, read on entry:
  ```bash
  ssh entry 'docker exec -w /app vpn-bot python3 scripts/hop_tls.py show --pem' > /tmp/entry-hop.pem
  ```
- **The mirror's address.** The one of `SUB_MIRROR_URLS` in entry's `.env` that goes through exit: today `https://sub.nekoweather.xyz:2096`. The watchdog asks `<that>/health`.
- **DE's address.** It changed on 2026-12-23; take the current one. Below it is `DE_ADDR`. DE kept its host key through the move. Where the machine you work from has that key under the old address, add `-o HostKeyAlias=<the old address> -o StrictHostKeyChecking=yes` to every `ssh` and `scp` to DE below: the key is checked then, and a new one is never accepted on first use.

## 1. entry: DE's account may open the bot's listener

The file is hand-made and not in the repo (§70). Back it up, then make its `Match User nekovpn-de` block read `AllowTcpForwarding yes` where it reads `remote`, and add `PermitOpen 127.0.0.1:8448`. `PermitListen` stays as it is.

```bash
ssh entry 'cp -a /etc/ssh/sshd_config.d/61-nekovpn-de.conf /root/61-nekovpn-de.conf.bak-$(date -u +%Y%m%d-%H%M%S)'
ssh entry 'sshd -t && systemctl reload ssh'
ssh entry 'sshd -T -C user=nekovpn-de,host=x,addr=127.0.0.1 | grep -E "^(allowtcpforwarding|permitopen|permitlisten) "'
```

Expect:
- `allowtcpforwarding yes`
- `permitopen 127.0.0.1:8448`
- `permitlisten` with the four `172.17.0.1` ports, as before.

A reload does not drop the tunnels. DE's running session keeps the old rules until it reconnects; step 2 restarts it.

## 2. DE: the tunnel carries the forward

`systemd/nekovpn-revssh-de.service` has `-L 127.0.0.1:18448:127.0.0.1:8448`. In this order: keep what runs now, try a second session, then install as in `docs/runbooks/entry_new_address.md`, step 3.

**Keep what runs now, all of it.** The installer rewrites the unit, entry's address and host key in `/etc/nekovpn-revssh`, and the helper in `/usr/local/lib/nekovpn-revssh`. The unit alone does not bring the old tunnel back (Roll back).

```bash
DE="ssh -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes root@DE_ADDR"
B=/root/nekovpn-backups/revssh-de-$(date -u +%Y%m%d-%H%M%S)
$DE "mkdir -p $B && cp -a /etc/systemd/system/nekovpn-revssh-de.service $B/ && cp -a /etc/nekovpn-revssh $B/etc-nekovpn-revssh && cp -a /usr/local/lib/nekovpn-revssh $B/lib-nekovpn-revssh && find $B -type f"
```

**Try a second session before the unit is replaced.** The restart trades a session that holds for a new login. Until that login passes, nothing the tunnel carries works: the bot's second Telegram proxy, the stls backup, the DE panel. So log in once more beside it first, with the installed settings and only the watchdog's forward, on a spare port. The running tunnel is not touched.

```bash
$DE 'bash -s' <<'EOF'
ss -Hltn "sport = :18449" | grep -q . && { echo "port 18449 is taken here: take another"; exit 1; }
T=$(mktemp -d)
printf '{"paths": [{"name": "try", "label": "вторая сессия", "kind": "tunnel", "url": "https://127.0.0.1:18449/health", "tls_name": "entry-hop.invalid", "ca_file": "/etc/nekovpn-bot-watchdog/entry-hop.pem"}]}\n' > "$T/try.json"
timeout 90 ssh -F /etc/nekovpn-revssh/ssh_config -N -L 127.0.0.1:18449:127.0.0.1:8448 entry-node &
for i in $(seq 60); do ss -Hltn "sport = :18449" | grep -q . && break; kill -0 $! 2>/dev/null || break; sleep 1; done
python3 -I /usr/local/lib/nekovpn-bot-watchdog/bot_watchdog.py check --config "$T/try.json"
kill $! 2>/dev/null; rm -rf "$T"
EOF
```

Expect `try (вторая сессия): отвечает, версия …` and `вердикт: ok`: the login passed, entry opened the forward (step 1), and the certificate is the pinned one. Otherwise:
- `порт закрыт: туннель не поднят` — the session did not log in; ssh's own words are above that line. Run it again. A unit installed now would retry the same login every 5 s, with the tunnel down meanwhile.
- `соединение оборвано: порт туннеля открыт, порт бота за ним закрыт` — it logged in and the forward did not open. ssh's line above it says which: `administratively prohibited` is entry's refusal (step 1), `connect failed` is the bot's listener down. A missing step 1 never shows at login: ssh opens its local port either way.
- `сертификат не тот` — the listener's certificate is not the pinned one (§53).

After the verdict ssh may add `client_loop: send disconnect: Broken pipe`: that is the second session told to go, not the running tunnel.

The trial reads the watchdog's installed script and pin (step 3). A rebuilt DE has no tunnel to lose: skip the trial there.

On 2026-12-24, over the hand-made unit of §70, the trial ran with a copy of the settings the installer writes: the login passed at the first try, and both paths answered. The block as it is written here has run only on a stand, `tests/integration/test_bot_watchdog_runbook_stand.py` (a real ssh and sshd, each of the answers above), not on prod.

**Install:**

```bash
KEY=$(ssh entry 'cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub')
D=$($DE mktemp -d)
$DE "mkdir $D/scripts $D/systemd"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes scripts/sf_proxycommand.py scripts/install_revssh.sh "root@DE_ADDR:$D/scripts/"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes systemd/nekovpn-revssh-de.service "root@DE_ADDR:$D/systemd/"
$DE "bash $D/scripts/install_revssh.sh --role de --entry ENTRY_ADDR --host-key '$KEY'"
$DE 'ss -Hltn "sport = :18448"'
```

- Since 2026-12-24 DE runs this unit. Until then it ran the hand-made unit of §70; that set is kept on DE in `/root/nekovpn-backups/revssh-de-20261224-231714`.
- `--host-key` is entry's key as read on entry itself: nothing is trusted on first use.
- The installer refuses when something else on DE holds port 18448. Nothing is changed then.
- The restart drops what the tunnel carries for a few seconds: the bot's second Telegram proxy, the stls backup, the DE panel.
- `ss` shows ssh listening on `127.0.0.1:18448`.
- On entry DE's four ports listen again: the check of `docs/runbooks/entry_new_address.md`, step 3.

## 3. DE: the watchdog

```bash
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes scripts/bot_watchdog.py scripts/install_bot_watchdog.sh "root@DE_ADDR:$D/scripts/"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes systemd/nekovpn-bot-watchdog.service systemd/nekovpn-bot-watchdog.timer "root@DE_ADDR:$D/systemd/"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes /tmp/entry-hop.pem "root@DE_ADDR:$D/entry-hop.pem"
$DE "bash $D/scripts/install_bot_watchdog.sh --exit-url https://sub.nekoweather.xyz:2096/health --pin $D/entry-hop.pem"
$DE 'nekovpn-bot-watchdog check'
```

- The installer prints the fingerprint of the key it made: the sha256, not the key. The key stays in `/etc/nekovpn-bot-watchdog/key` (0600) and is never printed. `--fingerprint` prints it again.
- It asks for no token.
- `check` looks once by both paths and stores nothing. Expect two lines with «отвечает» and `вердикт: ok`.

When both paths answer, start the unit once by hand, before its timer. `check` runs as root from a shell. The timer runs the unit, which has a user of its own (`DynamicUser`), is handed the key and the manual file as credentials and writes into a state directory of its own. Whether this host's systemd gives it all three shows only in a real start:

```bash
$DE 'systemctl start nekovpn-bot-watchdog.service; systemctl show nekovpn-bot-watchdog.service -p Result -p ExecMainStatus; ls -l /var/lib/private/nekovpn-bot-watchdog/'
```

- Expect `Result=success`, `ExecMainStatus=0` and a `state.json` in the directory. On DE (systemd 252) it was so on 2026-12-24.
- A failure here would repeat every minute under the timer, and a watchdog that fails says nothing. Its words: `journalctl -u nekovpn-bot-watchdog.service -n 20 --no-pager`.
- List that directory, never print its files: once the token is fetched, `settings.json` there holds it.

Then the timer:

```bash
$DE "bash $D/scripts/install_bot_watchdog.sh --enable && rm -rf $D"
$DE 'systemctl list-timers nekovpn-bot-watchdog.timer --no-pager; journalctl -u nekovpn-bot-watchdog -n 20 --no-pager'
```

The journal is quiet while every path answers. Without a token the watchdog counts and says nothing; a verdict it could not say is a line «nothing to say it with».

## 4. The token and the topic

**Through the dashboard** (part 10 of the flow), by the owner: Settings → «Сторож бота».
1. Paste the watchdog bot's token, the topic's number (the one the bot's alerts go to is offered) and the fingerprint from step 3.
2. «Подключить сторожа». The bot checks that it is another bot's token, asks Telegram, and posts a test line to the topic with it. A bot that was not added to the group is refused here, with Telegram's own words.
3. Within a minute or two the watchdog fetches the token over DE's tunnel, the block says «Сторож забрал токен», and the watchdog posts «🛡 Сторож бота подключён» to the topic from DE.

- The bot holds the token in memory only, for 15 minutes at most. If the watchdog did not come (the tunnel was down, the fingerprint is another host's), the block asks for the token again.
- The block also says when the watchdog last asked: «на связи N с назад». A watchdog that is installed and running asks every minute.
- A change of the topic, a new token or a reinstalled DE (a new fingerprint) is the same form again, with the token.
- In the journal on DE: `settings version N taken from the bot`. `the bot refused the watchdog's key` means the fingerprint in the dashboard is not this host's: `nekovpn-bot-watchdog fingerprint`.

**By hand**, for the day the bot does not come back. Root on DE writes the file the watchdog reads before anything the bot gave it:

```bash
install -m 0600 /dev/stdin /etc/nekovpn-bot-watchdog/manual-settings.json   # type the JSON, then Ctrl-D
nekovpn-bot-watchdog say-test
```

```json
{"chat_id": -1001234567890, "thread_id": 77, "token": "123456789:AAAA-the-watchdog-bots-token-AAAAAA"}
```

- The token is the watchdog bot's, never the main bot's.
- To go back to the bot's settings: `nekovpn-bot-watchdog clear-manual`. It leaves `{}` in the file. Never delete the file: the unit loads it as a credential and does not start without it. A re-run of the installer puts a missing one back.
- The file is root-only and reaches the unit as a credential; it is in no log.

## What a reason means

| In the message | What it is | Look at |
|---|---|---|
| `HTTP 52x: Cloudflare не достучался до exit` | exit is down, or its Caddy | exit; the bot pages `reach:via:tun` too, through DE |
| `HTTP 502: exit жив, до бота не достучался` | exit's control tunnel, or the bot's HTTPS listener | `nekovpn-revssh-ctl` on exit, `hop_tls.py check` on entry |
| `порт закрыт: туннель не поднят` | DE's tunnel is not up | `systemctl status nekovpn-revssh-de` on DE |
| `соединение оборвано: порт туннеля открыт, порт бота за ним закрыт` | entry is up, the bot's `:8448` is not; or step 1 is missing | the vpn-bot container on entry; `sshd -T` of step 1 |
| `таймаут: порт туннеля открыт, ответа нет` | the bot hangs, or the tunnel's session is half-dead | the bot's log; `journalctl -u nekovpn-revssh-de` |
| `сертификат не тот` | the hop's certificate was replaced (§53) | re-run the installer with the new `--pin` |
| `бот отвечает «unhealthy» (HTTP 503)` | the bot's database | the bot's log |

«Ничего не отвечает» is the bot down, entry down, or both tunnels down at once. In each case the bot cannot say so itself.

## After a change

- **A block of this runbook, an installer or the tunnel's unit changed:** run the stand, `python3 -m pytest tests/integration/test_bot_watchdog_runbook_stand.py`. It needs docker and takes half a minute; CI does not run it.
- **The script changed:** re-run `install_bot_watchdog.sh` on DE with no arguments. The config, the pin and the key stay.
- **Entry's address changed:** `install_revssh.sh --role de` (`entry_new_address.md`). The watchdog's config names no address of entry.
- **The hop's certificate changed** (`hop_tls.py init --force`): re-run with `--exit-url` and the new `--pin`.
- **The mirror moved:** re-run with the new `--exit-url` and `--pin`.
- **DE was reinstalled:** a new key, so a new fingerprint for the dashboard.

## Roll back

- **The watchdog:** `bash install_bot_watchdog.sh --disable`. To remove it: `/etc/systemd/system/nekovpn-bot-watchdog.{service,timer}`, `/usr/local/lib/nekovpn-bot-watchdog`, `/usr/local/sbin/nekovpn-bot-watchdog`, `/etc/nekovpn-bot-watchdog`, `/var/lib/private/nekovpn-bot-watchdog`, then `systemctl daemon-reload`.
- **The tunnel:** put the whole backup of step 2 back, not the unit alone. The installer keeps entry's host key under the alias `entry-node`. A unit from before it looks the key up by entry's address, finds none in the new `known_hosts` and never logs in.
  ```bash
  B=/root/nekovpn-backups/revssh-de-STAMP   # the directory step 2 made
  $DE "cp -a $B/nekovpn-revssh-de.service /etc/systemd/system/ && cp -a $B/etc-nekovpn-revssh/. /etc/nekovpn-revssh/ && cp -a $B/lib-nekovpn-revssh/. /usr/local/lib/nekovpn-revssh/ && systemctl daemon-reload && systemctl restart nekovpn-revssh-de"
  ```
  - The set from before the watchdog is `/root/nekovpn-backups/revssh-de-20261224-231714`. It was never put back: this block runs on the same stand (a unit of the hand-made shape) and is untried on prod. There the unit put back alone ends in ssh's `Host key verification failed`.
  - A unit without the `-L` leaves the watchdog's path through DE reading `порт закрыт`. Stop the watchdog first, or it pages that one path is down.
- **entry:** put the backup of step 1 back, `sshd -t && systemctl reload ssh`.
