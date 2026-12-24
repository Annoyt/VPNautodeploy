# Runbook: the bot's watchdog on DE (AGENTS.md §83)

Everything that watches the service runs on entry and speaks through the bot. The watchdog stands outside: a timer on DE asks the bot's `/health` every minute by two paths and pages the owner through a separate bot when the bot goes silent. The flow is parts 9 and 10 of `docs/flows/11-monitoring-dpi.md`.

Every step on prod needs the owner's «да» first. DE hosts other people's services: touch nothing there but the files named here.

## What goes where

| Where | What | Who can undo it |
|---|---|---|
| entry | two lines in sshd's block for `nekovpn-de` | the backup of that file |
| DE | the tunnel's unit with its `-L` forward | the backup of the old unit |
| DE | the watchdog: a copy of the script, its config, its key, two units | `--disable`, then the files below |
| the bot on entry | a deploy with the «Сторож бота» block and its routes | a deploy of the commit before |
| the dashboard | the watchdog bot's token, the topic, the key's fingerprint | a new entry replaces the old one |

## Before

- **The bot answers the watchdog's routes:** `./scripts/deploy_to_entry.sh` with this change. Until then the dashboard has no «Сторож бота» block, the watchdog's question for its settings gets a 404, and `/health` says nothing about Telegram; the watchdog itself runs either way.
- **The watchdog's own bot:** @BotFather → `/newbot`, then add it to the forum group, with the right to write in the topic. The owner does this; its token goes into the dashboard in step 4 and nowhere else.
- **The hop's certificate**, the public half, read on entry:
  ```bash
  ssh entry 'docker exec -w /app vpn-bot python3 scripts/hop_tls.py show --pem' > /tmp/entry-hop.pem
  ```
- **The mirror's address.** The one of `SUB_MIRROR_URLS` in entry's `.env` that goes through exit: today `https://sub.nekoweather.xyz:2096`. The watchdog asks `<that>/health`.
- **DE's address.** It changed on 2026-12-23; take the current one. Below it is `DE_ADDR`.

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

`systemd/nekovpn-revssh-de.service` has `-L 127.0.0.1:18448:127.0.0.1:8448`. Keep the unit that runs now, then install as in `docs/runbooks/entry_new_address.md`, step 3:

```bash
DE="ssh -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes root@DE_ADDR"
$DE 'cp -a /etc/systemd/system/nekovpn-revssh-de.service /root/nekovpn-revssh-de.service.bak-$(date -u +%Y%m%d-%H%M%S)'
KEY=$(ssh entry 'cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub')
D=$($DE mktemp -d)
$DE "mkdir $D/scripts $D/systemd"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes scripts/sf_proxycommand.py scripts/install_revssh.sh "root@DE_ADDR:$D/scripts/"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes systemd/nekovpn-revssh-de.service "root@DE_ADDR:$D/systemd/"
$DE "bash $D/scripts/install_revssh.sh --role de --entry ENTRY_ADDR --host-key '$KEY'"
$DE 'ss -Hltn "sport = :18448"'
```

- On 2026-12-19 DE still ran the hand-made unit of §70. The first install replaces it under the same name and needs `--host-key`: nothing is trusted on first use.
- The installer refuses when something else on DE holds port 18448. Nothing is changed then.
- The restart drops what the tunnel carries for a few seconds: the bot's second Telegram proxy, the stls backup, the DE panel.
- `ss` shows ssh listening on `127.0.0.1:18448`.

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

Start the timer when both paths answer:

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

- **The script changed:** re-run `install_bot_watchdog.sh` on DE with no arguments. The config, the pin and the key stay.
- **Entry's address changed:** `install_revssh.sh --role de` (`entry_new_address.md`). The watchdog's config names no address of entry.
- **The hop's certificate changed** (`hop_tls.py init --force`): re-run with `--exit-url` and the new `--pin`.
- **The mirror moved:** re-run with the new `--exit-url` and `--pin`.
- **DE was reinstalled:** a new key, so a new fingerprint for the dashboard.

## Roll back

- **The watchdog:** `bash install_bot_watchdog.sh --disable`. To remove it: `/etc/systemd/system/nekovpn-bot-watchdog.{service,timer}`, `/usr/local/lib/nekovpn-bot-watchdog`, `/usr/local/sbin/nekovpn-bot-watchdog`, `/etc/nekovpn-bot-watchdog`, `/var/lib/private/nekovpn-bot-watchdog`, then `systemctl daemon-reload`.
- **The tunnel:** put the backup of step 2 back, `systemctl daemon-reload && systemctl restart nekovpn-revssh-de`.
- **entry:** put the backup of step 1 back, `sshd -t && systemctl reload ssh`.
