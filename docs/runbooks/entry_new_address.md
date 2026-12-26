# Runbook: entry gets a new address (AGENTS.md §80)

Entry's address was filtered from Russia twice: 130.49.146.10 on 2026-11-19, 157.22.231.40 on 2026-12-15. The filter lets a TCP connection open and drops it at the first payload the client sends. Flows where the server speaks first still pass. The fix both times was a new address. Since §86 there is a stopgap that needs none: `scripts/install_wait_front.sh` makes entry speak first on 443 and 8443, and ordinary clients pass from most home networks. It does not depend on the address and may stay on the new one.

Every step on prod needs the owner's «да» first.

## Signs

- `inbound_drop:stls` and `inbound_drop:hy2` alerts. Their wording: users stopped arriving while the probes are green. The probes run on entry itself and never cross the filter.
- Entry's haproxy log: connections from outside on :8443 that all end in `nginx_decoy` with 0 bytes. The client's ClientHello never arrives, so the SNI is unknown:
  ```bash
  ssh entry 'awk '"'"'{ip=$4; sub(/:[0-9]+$/,"",ip); if (ip ~ /^(127\.|172\.|10\.)/) next; print substr($1,1,13), ($9+0==0)?"zero":"data"}'"'"' /var/log/haproxy.log | sort | uniq -c | tail -12'
  ```
- From Russia, TLS to `radar.nekoweather.xyz:8443` hangs after the TCP handshake. Check with Globalping: an HTTPS HEAD from 12 Russian probes, `"locations": [{"country": "RU", "limit": 12}]`.
- From abroad, ssh to entry may hang in the banner exchange too. OpenSSH sends its banner first. To reach entry this way, dial through the helper that lets the server speak first:
  ```bash
  ssh -o ProxyCommand='python3 -I scripts/sf_proxycommand.py %h %p' entry
  ```

## 1. The address (owner)

In the AdminVPS panel, use «Добавить IP» if the panel offers it: there is no reboot, and the old address stays for the tunnels. Otherwise use «Сменить». That means a reboot and about two hours of waiting, as on 2026-11-19. The host key may change with it.

Check the new address from Russia before moving anything: Globalping, HTTPS HEAD on `NEW:8443`.

## 2. DNS

The names on entry are `radar` (DNS only), `cdn` (proxied) and `mqtt` (DNS only). `sub` belongs to exit. The token is acme.sh's on exit:

```bash
ssh vpn-exit 'python3 -I - show radar cdn mqtt' < scripts/cf_dns.py
ssh vpn-exit 'python3 -I - set NEW radar cdn mqtt' < scripts/cf_dns.py
```

The profiles name entry by `radar` (`ENTRY_PUBLIC_HOST`, §63), so users need no new links. Clients pick up the new address when their resolvers' TTL runs out: 5 minutes for DNS-only records.

## 3. The tunnels to entry (exit and DE)

The tunnels dial `entry-node`. The address is set in `/etc/nekovpn-revssh/ssh_config` and the host key is pinned under that alias. Read the key on entry itself, never from the network:

```bash
KEY=$(ssh entry 'cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub')
```

**Exit:**
```bash
D=$(ssh vpn-exit mktemp -d)
ssh vpn-exit "mkdir $D/scripts $D/systemd"
scp scripts/sf_proxycommand.py scripts/install_revssh.sh "vpn-exit:$D/scripts/"
scp systemd/nekovpn-revssh.service systemd/nekovpn-revssh-ctl.service "vpn-exit:$D/systemd/"
ssh vpn-exit "bash $D/scripts/install_revssh.sh --role exit --entry NEW --host-key '$KEY' && rm -rf $D"
```

**DE:** DE hosts other people's services; touch nothing else there.
```bash
DE="ssh -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes root@212.60.153.208"
D=$($DE mktemp -d)
$DE "mkdir $D/scripts $D/systemd"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes scripts/sf_proxycommand.py scripts/install_revssh.sh "root@212.60.153.208:$D/scripts/"
scp -i ~/.ssh/vkbot_deploy -o IdentitiesOnly=yes systemd/nekovpn-revssh-de.service "root@212.60.153.208:$D/systemd/"
$DE "bash $D/scripts/install_revssh.sh --role de --entry NEW --host-key '$KEY' && rm -rf $D"
```

- The installer restarts the tunnels. Users' connections through them drop for a few seconds. The bot loses Telegram for those seconds as well.
- A tunnel that does not stay up fails the run and names its unit.
- Check on entry: each forwarded port has a listener.
  ```bash
  ssh entry 'ss -Hltn | grep -oE "(127\.0\.0\.1|172\.17\.0\.1):19[0-9]{3}" | sort'
  ```
  Expect:
  - exit, users: 19441, 19442, 19422, 19460;
  - exit, control: 19426, 19888, 19423;
  - DE, on 172.17.0.1: 19988, 19526, 19541, 19544.

  exit's own 127.0.0.1:18448 is the hop. DE's own 127.0.0.1:18448 is the bot watchdog's path to the same listener (§83, `docs/runbooks/bot_watchdog.md`): `ss -Hltn "sport = :18448"` on DE.
- With «Добавить IP», the tunnels may stay on the old address: the server speaks first on them, so they pass the filter.

## 4. Entry

```bash
ssh entry 'cp -a /opt/vpn-bot/.env /opt/backups/env.bak-$(date -u +%Y%m%d-%H%M%S) && sed -i -E "s/^ENTRY_NODE_IP=.*/ENTRY_NODE_IP=NEW/" /opt/vpn-bot/.env'
ssh entry 'cd /opt/vpn-bot && ./scripts/deploy_entry_bot.sh'          # --no-deps: 3x-ui untouched
ssh entry 'docker restart probe-proxy probe-proxy-mihomo'
```

- The site at `https://radar.nekoweather.xyz/` needs nothing here: nginx listens on 127.0.0.1 and the site goes by name, so it moves with the DNS records. A new machine is another matter: section 7.
- `HOP_TLS_IP` stays 130.49.146.10: it is the address on the hop's certificate. Exit's REDIRECT takes that address into the tunnel (§53, §63).
- `/etc/hosts` maps the host name to entry's address. Change that line if the hoster did not.
- DNS on entry: after a reboot, `/etc/resolv.conf` comes back from `/etc/network/interfaces` with 195.208.5.1 and 8.8.4.4. 195.208.5.1 stopped answering on 2026-12-15, so every lookup waited 5 s and the probes' lookup of `radar` timed out. If `getent hosts ya.ru` is slow, put resolvers that answer first:
  ```bash
  printf 'nameserver 77.88.8.8\nnameserver 1.1.1.1\n' > /etc/resolv.conf
  ```

## 5. Elsewhere

- The dev machine: `HostName` of `Host entry` in `~/.ssh/config`.
- The owner:
  - the MikroTik of the kzstomsk site dials SSTP by address (`/interface sstp-client set sstp-vpn connect-to=NEW`);
  - the cavitator's `PUBLIC_IP` is set in its own project.

## 6. Check

- Globalping from Russia: HTTPS HEAD on `radar.nekoweather.xyz:8443/health`. Expect HTTP answers, not TLS timeouts.
- Entry's haproxy: data on :8443 from outside again (the one-liner in Signs).
- The hop from exit:
  ```bash
  ssh vpn-exit 'curl -sS -o /dev/null -w "%{http_code}\n" --cacert /etc/nekovpn-hop/entry-hop.pem --capath /dev/null --resolve entry-hop.invalid:8448:130.49.146.10 https://entry-hop.invalid:8448/health'
  ```
- The site, at both of its addresses: 200 twice. Ask on entry itself: from a home network in Russia curl may hang although browsers pass (§86).
  ```bash
  ssh entry 'curl -sS -o /dev/null -o /dev/null -w "%{http_code} %{url_effective}\n" https://radar.nekoweather.xyz/ https://radar.nekoweather.xyz:8443/'
  ```
- Within hours: `inbound_drop` closes, hy2 logins and stls connections return to their usual counts.

## 7. The site, when entry is a new machine

Skip this when only the address changed.

A browser or a probe that opens `radar.nekoweather.xyz` sees a site, Cloud Kittens: live weather with cats. Until 2026-12-24 it was a proxy to wttr.in. On :443 shadow-tls hands whoever asks for this name to nginx; on :8443 haproxy hands nginx every name it does not know. The site is static files. The only thing it asks of ours is the weather (`docs/flows/13-site-weather.md`), and it works without that too.

**Copy its settings from the old machine while that one still runs.** The nightly backup holds neither `/etc/nginx`, nor `/etc/ssl/decoy`, nor `/var/www` (checked 2026-12-26). `/etc/nginx` matters beyond the site: `decoy.conf` also sends what users fetch (`/sub`, `/lists`, `/open`, `/app`, `/apk`, `/neko`; §60) to the bot, and without it :8443 gives no subscriptions.

| On entry | What it does | Where to take it |
|---|---|---|
| `--tls` in `/etc/systemd/system/shadow-tls.service` | The site at the plain address: the list starts with `radar.nekoweather.xyz:127.0.0.1:18444;`. The names after it stay as they are; the last one answers for any name not in the list. | the unit, in the backup |
| `/etc/nginx/sites-available/cloud-kittens.conf`, linked in `sites-enabled` | nginx's server for the plain address, 127.0.0.1:18444 | the text below |
| `/etc/nginx/sites-available/decoy.conf`, linked in `sites-enabled` | nginx's server for :8443, 127.0.0.1:18443. The site is its line `include snippets/cloud-kittens.conf;` | the old machine; §60 describes the rest |
| `/etc/nginx/conf.d/cloud-kittens.conf` | the site's limits and caches | the site's project, `deploy/nginx-static/http.conf` |
| `/etc/nginx/snippets/cloud-kittens.conf` | the page, `/health` and the planes at `/air/` | the site's project, `deploy/nginx-static/site.conf` |
| `/etc/nginx/snippets/cloud-kittens-weather.conf` | the weather at `/weather/`, from the bot at 127.0.0.1:8080 | the site's project, `deploy/nginx-static/weather.conf` |
| `/etc/ssl/decoy/fullchain.pem`, `key.pem` | the certificate of `radar.nekoweather.xyz` | exit renews it and pushes it here: `nekovpn-push-certs.path` on exit, `/usr/local/sbin/nekovpn-install-cert` on entry (§60) |
| `/var/www/cloud-kittens` | the site's files | the site's project, step 2 below |

The OpenWeather key is in the bot's volume, which the backup holds.

`/etc/nginx/sites-available/cloud-kittens.conf`:

```nginx
server {
    listen 127.0.0.1:18444 ssl http2;
    server_name radar.nekoweather.xyz;

    ssl_certificate     /etc/ssl/decoy/fullchain.pem;
    ssl_certificate_key /etc/ssl/decoy/key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_ciphers HIGH:!aNULL:!MD5;

    include snippets/cloud-kittens.conf;
}
```

Every visitor reaches this server from 127.0.0.1, so it has the site only. What the bot serves to users stays at :8443, where nginx sees the visitors' addresses.

In this order, so that shadow-tls never names a server that does not answer:

1. The certificate and nginx's files, then:
   ```bash
   ssh entry 'nginx -t && systemctl reload nginx'
   ```
2. The files, from the folder of the site's project on the dev machine:
   ```bash
   SITE_URL=https://radar.nekoweather.xyz deploy/push-static.sh entry
   ```
3. The site answers inside the machine:
   ```bash
   ssh entry 'curl -sS -o /dev/null -w "%{http_code}\n" --resolve radar.nekoweather.xyz:18444:127.0.0.1 https://radar.nekoweather.xyz:18444/'
   ```
4. Only now the name in `--tls`. The restart drops the stls users' connections; their clients reconnect in seconds.
   ```bash
   ssh entry 'systemctl daemon-reload && systemctl restart shadow-tls && systemctl is-active shadow-tls'
   ```

To take the site off the plain address, go backwards: first the name out of `--tls` and the restart, then the link out of `sites-enabled` and nginx's reload.

## Roll back

- Each edit leaves a backup next to its file.
- The old address works only for flows where the server speaks first. Going back to it is only for the tunnels.
