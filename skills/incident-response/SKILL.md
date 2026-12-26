---
name: incident-response
description: Runbook for mass outages — prod down, en-masse client disconnects. Order of triage, who to notify, how to roll back.
type: prompt
whenToUse: User reports a mass outage (лежит, не работает у всех, массово отваливаются, прод down, outage, срочно), a suspected whitelist / shutdown (белые списки, шатдаун, lockdown, только ws работает), or anything implying an incident affecting many users at once
---

You run on **entry**; the bot is local, xray + 3x-ui are on **exit** (`ssh exit-node`). Shorthand:
`DC="docker compose -f /opt/vpn-bot/docker-compose.yml -f /opt/vpn-bot/docker-compose.entry.yml"`.

# First 60 seconds — run the healthcheck, then confirm scope. Don't act yet.

```sh
python3 /opt/vpn-bot/scripts/protocol_healthcheck.py     # ИТОГ per protocol + ranked suspects + next commands
```

Its **ИТОГ** decides which runbook you are in — read it before touching anything:

- **One protocol dead, the others alive** → **NOT a network incident.** It is an inbound / per-client-field
  problem on that one protocol (`flow` wiped on Reality, `password` missing on SS, hop-ports drifted on hy2, dest
  cert outgrew the 8192-B buffer). Ports, containers and iptables will all look fine — they did for four days in
  2026-09. Go to **`vpn-ops`** (STEP 0 + Reality section) and verify the suspects the healthcheck printed, in
  order. Same routing for a `protocol_down:<tag>` alert.
- **All direct protocols dead at once** → look at **`ws` before anything else** — it decides between two
  incidents that look identical from the servers' side:
  - **`ws` alive, every direct protocol (reality / hy2 / hy2t / stls) dark** → NOT upstream, and nothing to fix
    on exit: this is the **whitelist / shutdown signature**. The probe runs from entry, a RU VPS; under a
    whitelist the entry→exit hop to a foreign IP dies while entry→Cloudflare→exit keeps working. The bot's
    lockdown detector (inside DPIMonitor, every 10 min) flips `lockdown_mode` on after 2 such evaluations
    (~20 min): the AI topic gets «LOCKDOWN включён автоматически…», the pager gets `lockdown:active`, the
    cascade becomes `ws, stls, reality, hy2, hy2t` and the sing-box `/sub` sends DNS through the tunnel. Have
    the admin check **`/lockdown`** (you read `app_settings.lockdown_mode`, read-only — the query is in
    `vpn-ops`). If `active` is still false ~20 min in (mode `off`, probes stale, only one direct protocol
    probed, or the monitor paused by `/cascade off` — the detector rides its tick) → propose
    **`/lockdown on`** — the admin runs it, not you. Do NOT restart xray / 3x-ui / the
    sidecar: the servers are fine, the network around them is not. Users are NOT broadcast automatically —
    offer the broadcast below («включён устойчивый режим, обновите подписку»), send only on the admin's OK.
  - **Everything dark, `ws` included** → upstream, ONE incident: the probe-proxy sidecar on entry, the
    entry→exit link, or the exit host itself. Stay in this runbook, triage below. Same for
    `protocol_down:all` (the lockdown detector deliberately stays silent here — a dark `ws` is not a whitelist).
- **`Пробы не пишутся` / `protocol_down:probe_pipeline`** → the bot's HealthChecker stopped writing rows. You are
  BLIND, not necessarily down: check the bot container and probe-proxy first, then ask users.
- **Healthcheck all green, users still complain** → the break is between users and entry (ASN-level blocking,
  entry IP profiled) — that is `dpi-analysis`, not a server incident.

Then confirm scope: is this **one user, some users, or everyone?**

```sh
# How many users are paid/demo right now?
$DC exec -T vpn-bot python3 -c "
import sqlite3
c = sqlite3.connect('/var/lib/vpn-bot/bot.db')
for r in c.execute(\"SELECT status, COUNT(*) FROM users GROUP BY status\"): print(r)
"
# Bot health
curl -s http://127.0.0.1:8080/health | head -c 200
# Anyone connected to xray on exit right now?
ssh exit-node "ss -tn '( sport = :443 )' | wc -l"
```

If only 1-2 users complain → user-specific, use `vpn-ops`. If half+ complain → incident.

# Triage order (do NOT skip steps — stop at the first failure, fix, re-test)

```
0. Healthcheck ИТОГ           python3 /opt/vpn-bot/scripts/protocol_healthcheck.py    # one dark → vpn-ops; direct dark + ws alive → /lockdown; all dark → go on
```

Steps 1–9 are the **manual fallback**: run them only if the healthcheck cannot assess (exit 2 — its `Слои:` line
names the FAILED layer — / traceback / file missing) or its ИТОГ says *all* protocols are dark and points upstream. They collect by hand the same
evidence the script already ranks — and none of them can see a broken per-client field in the panel.

```
1. Bot container up?          $DC ps
2. Entry ingress listening?   ss -tlnp | grep :443
3. Exit reachable?            ssh exit-node 'uptime'
4. xray inbound on exit up?   ssh exit-node 'ss -tlnp | grep :443'
5. 3x-ui panel on exit up?    ssh exit-node 'ss -tlnp | grep :2026; docker ps | grep 3x-ui'
6. Reality params unchanged?  ssh exit-node 'docker exec 3x-ui cat /app/bin/config.json' | python3 -m json.tool | grep -E 'shortIds|serverNames|"dest"'   # config.json = what xray RUNS; never grep privateKey
7. Dashboard cert valid?      echo | openssl s_client -connect <dashboard-host>:9443 2>/dev/null | openssl x509 -noout -dates
8. Disk full (either node)?   df -h / /var/lib/docker ; ssh exit-node 'df -h /'
9. OOM killer fired?          dmesg -T | grep -iE 'killed|oom' | tail -5 ; ssh exit-node 'dmesg -T | grep -iE oom | tail -5'
```

Exit is the tight box (929 MB) — step 9 there is a frequent culprit.

# Communicate while you debug

If the incident lasts >5 min, broadcast. From CLI (bot is local on entry):

```sh
TOKEN=$($DC exec -T vpn-bot python3 -c "
from bot.config import Settings
from bot.utils.admin_token import make_admin_token
print(make_admin_token(Settings().BOT_TOKEN, '<super-admin-id>'))
")
# Preview first (confirm=false)
# the token goes in the header, never in the URL: the bot's access log keeps URLs (§65)
curl -s -X POST "http://127.0.0.1:8080/api/admin/broadcast" \
    -H "Authorization: NekoAdmin admin_token=$TOKEN" \
    -H 'Content-Type: application/json' \
    -d '{"text":"⚠️ Ведутся технические работы, восстановление в течение 15 минут.","audience":"active","confirm":false}'
# Send for real — ONLY after the user OKs the preview (confirm=true)
```

**Never broadcast without the user's explicit "OK, отправляй".** ~80 paid users get it per send.

Under lockdown the text differs and it is still manual: the bot never broadcasts by itself when it flips
lockdown on (sing-box clients re-read `/sub` within ~6 h and urltest already skips dead outbounds). If the
admin wants it faster, the message is «Включён устойчивый режим — обновите подписку», and it is their call.

# Rollback paths (least → most destructive)

1. **Restart the bot container** — fixes ~half of stuck-state / memory-leak incidents:
   `$DC restart vpn-bot`
2. **Restart xray / 3x-ui on exit** — if the break is exit-side. Lighter first: a **panel-side xray restart**
   (regenerates `config.json` from the panel DB, keeps the panel up) —
   `docker exec -e PYTHONPATH=/app vpn-bot python3 -c "import asyncio; from bot.config import Settings; from bot.services.xui_service import XUIService; x = XUIService(Settings()); print(asyncio.run(x.api.restart_xray()))"`;
   heavier: `ssh exit-node 'docker restart 3x-ui'` (confirm first). Note `reload_xray()` in `xui_reload.py`
   is neither — it hits ENTRY's sidecar.
3. **Revert a bad code deploy** — code is NOT git-managed on entry. If the incident started right after a
   redeploy, the fix is authored/reverted in the **dev repo** and re-rsynced by the human; you can't `git revert`
   here. As a stopgap you may hot-edit the offending file under `/opt/vpn-bot/bot/` + `$DC up -d --build vpn-bot`,
   then hand the change to the human. Confirm before rebuilding.
4. **Restore from backup** — only after the user confirms: `ls -lt /opt/backups/*.tar.gz | head -3`, show, get OK.

# Common-cause cheat sheet

| Symptom | Most likely cause | First check |
|---|---|---|
| ONE protocol dark in the healthcheck / `protocol_down:<tag>`, every port green | per-client field wiped in the panel (`flow` on Reality — 2026-09-01), dest cert > 8192 B, hy2 hop-ports drift | `python3 /opt/vpn-bot/scripts/protocol_healthcheck.py` → its suspects → `vpn-ops` |
| `hy2 DOWN` in the healthcheck while its probe rows are 30/30 («свежая сессия НЕ устанавливается»), or /sub and the NekoVPN handles fail on `radar…:8443` | the certificate hysteria serves (and exit pushes to entry's :8443) is for another name or expired — 2026-12-04 acme.sh renewed an old domain into `/etc/ssl/hy2` (§78); old sessions live on, new ones fail | the healthcheck's findings `exit_tls:hysteria`, `entry_tls:sub`, `acme_paths` → their next command; never restart hysteria before the right certificate is back |
| `entry_front:silent` / `entry_ru:*`: probes green, users' connections bring no data | a filter in front of entry's address drops whatever the client sends first (§80, §86); not a server fault, never restart anything | `/opt/vpn-bot/scripts/install_wait_front.sh --check`; then `docs/runbooks/entry_new_address.md`, the owner's call |
| `entry_front:wait` | the waiting front on entry's 443/8443 (haproxy + an nft table) is down or its rules are gone; ordinary clients in Russia cannot connect, NekoVPN on 2443/2444 is not touched (§86) | `install_wait_front.sh --check`; `journalctl -u nekovpn-wait-front -n 30 --no-pager` |
| `healthcheck:exit_users:lost`, or one user's stls does not connect while the panel shows the key on | an edit of a client in exit's panel drops them from the running Shadowsocks, and the panel does not put them back (§87) | `ssh exit-node 'nekovpn-user-sync status'`; the user sync returns them within a minute, without it — the panel-side xray restart (Rollback paths, 2; confirm first) |
| reality / hy2 / hy2t / stls dark, **`ws` alive** | whitelist / shutdown regime — the lockdown signature, not a server fault (entry→exit foreign hop cut, entry→CF→exit alive) | `/lockdown` (admin) — the detector should have flipped it within ~20 min; if not, propose `/lockdown on`; never restart anything |
| ALL protocols dark / `protocol_down:all` (`ws` too) | probe-proxy sidecar on entry, entry→exit link, or the exit host | `docker ps \| grep probe-proxy; ssh exit-node uptime` |
| `protocol_down:probe_pipeline` ("Пробы не пишутся") | HealthChecker job dead in the bot — you are blind, not down | `$DC logs vpn-bot --tail 200 \| grep -i health` |
| `exit_front`, `unit:<name>:down`, `unit:<name>:silent` | NekoVPN's own road to exit past entry (`:10022` → `server-first-front` → the container `unit-<name>`, §81) does not answer, its container is down, or its agent has been silent for 10 min. The app goes on through entry, so this alone is no mass outage; `silent` together with other exit alerts is the tunnel or exit itself | `ssh exit-node 'systemctl status server-first-front nekovpn-unit-agent.timer --no-pager; journalctl -u nekovpn-unit-agent -n 20 --no-pager; docker ps -a --filter name=unit-'` |
| `exit_tls:sub`, or subscription links do not open while the bot is up | Caddy on exit or its certificate: every link the bot gives goes through Cloudflare to it (§81), and Cloudflare looks fine from outside even when it is dead | `ssh exit-node 'systemctl status caddy --no-pager; openssl x509 -in /etc/ssl/sub/fullchain.pem -noout -subject -enddate'` |
| All users down, xray container down on exit | OOM / restart loop on the 929 MB exit | `ssh exit-node 'dmesg -T \| tail; docker ps -a \| grep 3x-ui'` |
| New keys "fail to connect", old ones work | `sid`/`pbk` env passthrough broken | `$DC exec -T vpn-bot env \| grep -E 'SID_VALUE\|REALITY'` |
| Bot polls but doesn't respond | Telegram rate limit / BOT_TOKEN revoked, or Telegram egress proxy down | `$DC logs vpn-bot \| grep -i '429\|401\|forbidden'` |
| Dashboard 502 | reverse proxy can't reach the bot (`:8080`, or `:8448` over TLS after the hop cutover) | `curl -s http://127.0.0.1:8080/health`; `docker exec -w /app vpn-bot python3 scripts/hop_tls.py check` |
| Mass disconnect every ~few min | entry NAT/conntrack timeout < client keepalive | `sysctl net.netfilter.nf_conntrack_*timeout*` |
| Panel/subscription HTTP 500 | schema drift between `database.py` and prod DB | `$DC logs vpn-bot \| grep 'no such column'` |

# After it's over

Note the **trigger**, the **detection delay**, and the **mitigation**. If the incident fired a `protocol_down:*`
alert, its row in `alert_history` (dashboard → Alerts) already carries an automatic agent diagnosis
(`kimi_analysis`) — start the post-mortem from that, and say where it was wrong. If there's a permanent lesson
(new check, schema invariant), tell the human to add it to the repo `AGENTS.md`. Incidents repeat when the
post-mortem is skipped.

# Do NOT during an incident
- `docker system prune` (wipes images mid-restart).
- Restart `hermes-api` (kills your own run/context).
- `systemctl restart docker` on either node (takes everything down at once).
- Ship a "quick fix" without showing the diff to the user first.
