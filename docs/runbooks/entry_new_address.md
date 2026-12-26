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

- `HOP_TLS_IP` stays 130.49.146.10: it is the address on the hop's certificate. Exit's REDIRECT takes that address into the tunnel (§53, §63).
- `/etc/hosts` maps the host name to entry's address. Change that line if the hoster did not.
- DNS on entry: after a reboot, `/etc/resolv.conf` comes back from `/etc/network/interfaces` with 195.208.5.1 and 8.8.4.4. 195.208.5.1 stopped answering on 2026-12-15, so every lookup waited 5 s and the probes' lookup of `radar` timed out. If `getent hosts ya.ru` is slow, put resolvers that answer first:
  ```bash
  printf 'nameserver 77.88.8.8\nnameserver 1.1.1.1\n' > /etc/resolv.conf
  ```
  A container copies this list when it starts and never looks again (§78). After the change, restart the ones that look names up; the healthcheck names those that still ask the old servers (`entry_dns:containers`):
  ```bash
  ssh entry 'docker restart probe-proxy probe-proxy-mihomo ru-exit'
  ```
  The bot's container is one of them if it was made before the change: `docker restart vpn-bot`, or change the list before the commands above.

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
- Within hours: `inbound_drop` closes, hy2 logins and stls connections return to their usual counts.

## Roll back

- Each edit leaves a backup next to its file.
- The old address works only for flows where the server speaks first. Going back to it is only for the tunnels.
