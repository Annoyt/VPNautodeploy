# Runbook: the spare entrance of stls on DE (AGENTS.md §71)

While exit is down, entry's haproxy sends stls to DE, and DE lets in whoever is on the last list exit sent it. Exit sends the list every five minutes. The flow is part 12 of `docs/flows/11-monitoring-dpi.md`.

Every step on prod needs the owner's «да» first. DE hosts other people's services: touch nothing there but the files named here.

`DE_ADDR` and `EXIT_ADDR` below are the two nodes' present addresses.

## Before

In a checkout of `main` on the dev machine, in one shell for all the steps:

```bash
WAY="-i $HOME/.ssh/vkbot_deploy -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=212.60.153.208"
DE="ssh $WAY root@DE_ADDR"
KEY=$($DE 'cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub')
$DE 'chronyc tracking | grep -E "^(System time|Leap status)"'
```

- `HostKeyAlias` is DE's first address: its host key is the same since, and your `known_hosts` has it under that name.
- `$KEY` is what exit will know DE by. It is read on DE, over a connection your own machine vouches for, and never taken from whoever answers at the address.
- The clock: more than 30 s off, and Shadowsocks-2022 lets nobody in.

## 1. exit

Exit runs the hand-made job of 2025-11-25 or an earlier copy of this one. Stop its timer and keep its files:

```bash
ssh vpn-exit 'systemctl stop nekovpn-de-backup-push.timer; B=/root/nekovpn-de-backup.bak-$(date -u +%Y%m%d-%H%M%S) && mkdir -m 700 $B && cp -a /usr/local/sbin/nekovpn-de-backup-push /etc/nekovpn-de-backup /etc/systemd/system/nekovpn-de-backup-push.service /etc/systemd/system/nekovpn-de-backup-push.timer $B/ && echo $B'
```

Then install. `/opt/vpn-bot` on exit is a stale copy: never install from it.

```bash
D=$(ssh vpn-exit mktemp -d)
ssh vpn-exit "mkdir $D/scripts $D/systemd"
scp scripts/de_backup_push.py scripts/install_de_backup.sh "vpn-exit:$D/scripts/"
scp systemd/nekovpn-de-backup-push.service systemd/nekovpn-de-backup-push.timer "vpn-exit:$D/systemd/"
ssh vpn-exit "bash $D/scripts/install_de_backup.sh --role exit --de DE_ADDR --host-key '$KEY'"
```

Look first; this sends nothing:

```bash
ssh vpn-exit nekovpn-de-backup-push status
```

`the panel has N on now, 0 left out for a key that does not fit`. N is the number of keys that are on, the same as `nekovpn-user-sync status` says for `inbound-8444`.

Send it once, then start the timer:

```bash
ssh vpn-exit nekovpn-de-backup-push push
ssh vpn-exit "bash $D/scripts/install_de_backup.sh --role exit --enable && rm -rf $D"
```

`sent N; DE: installed N clients, backup active`. DE may still have its old script: the two understand each other, in either order.

## 2. DE

Keep the old files, then install:

```bash
$DE 'B=/root/nekovpn-de-backup.bak-$(date -u +%Y%m%d-%H%M%S) && mkdir -m 700 $B && cp -a /usr/local/sbin/nekovpn-de-backup-apply /etc/nekovpn-de-backup /etc/systemd/system/nekovpn-de-backup.service $B/ && echo $B'
D=$($DE mktemp -d)
$DE "mkdir $D/scripts $D/systemd"
scp $WAY scripts/de_backup_apply.py scripts/install_de_backup.sh "root@DE_ADDR:$D/scripts/"
scp $WAY systemd/nekovpn-de-backup.service "root@DE_ADDR:$D/systemd/"
$DE "bash $D/scripts/install_de_backup.sh --role de && rm -rf $D"
```

- The last line says which address DE lets the push key in from. It has to be `EXIT_ADDR`; if it is not, «Exit moved» below.
- The spare goes on as it is. The next list writes its config anew and restarts it once:

```bash
ssh vpn-exit 'nekovpn-de-backup-push push; nekovpn-de-backup-push push'
$DE 'python3 -c "import json; print(json.load(open(\"/etc/nekovpn-de-backup/config.json\"))[\"outbounds\"][0])"'
```

- `installed N clients, backup active`, then `unchanged, N clients, backup active`.
- The way out has a `block` rule with every public address of DE, and nothing secret.

## 3. Does it let people in

From entry, through DE's tunnel, with the probe user's key. Nobody else's traffic is touched:

```bash
ssh entry sh <<'EOF'
python3 -c '
import json
ss = next(o for o in json.load(open("/opt/vpn-bot/probe-proxy/config.json"))["outbounds"] if o["type"] == "shadowsocks")
del ss["detour"]
ss.update(server="172.17.0.1", server_port=19544)
print(json.dumps({"inbounds": [{"type": "http", "listen": "127.0.0.1", "listen_port": 18999}], "outbounds": [ss]}))' |
docker run --rm -i --network host --entrypoint sh "$(docker inspect -f '{{.Config.Image}}' probe-proxy)" -c '
cat > /tmp/spare.json
sing-box run -c /tmp/spare.json & sleep 2
http_proxy=http://127.0.0.1:18999 wget -q -T 10 -O - http://api.ipify.org; echo
kill $!'
EOF
```

It prints `DE_ADDR`. An error instead: the clock (above), the tunnel (`ss -Hltn "sport = :19544"` on entry has a listener), or the spare itself (`journalctl -u nekovpn-de-backup -n 30` on DE).

## 4. entry

From the dev machine, then on entry:

```bash
./scripts/deploy_to_entry.sh
ssh entry 'sudo /opt/vpn-bot/scripts/install_protocol_healthcheck.sh && sudo /opt/vpn-bot/scripts/install_service_backup.sh'
```

- The bot says `exit_spare:push` once per incident; one deployed before this change says it every two hours.
- The healthcheck looks at the list. The daily backup takes `/etc/nekovpn-de-backup` from exit.

## When something is off

`healthcheck:exit_spare:push` has the last error in it. `nekovpn-de-backup-push status` on exit has it too, and `journalctl -u nekovpn-de-backup-push -n 30 --no-pager` every run.

| It says | What it is |
|---|---|
| `No route to host`, `Connection timed out`, `no answer in` | DE is down, or has moved: «DE moved» |
| `Permission denied` | DE does not let the push key in: exit has a new address («Exit moved»), or the key's line is gone |
| `Host key verification failed` | DE was installed anew, or somebody else answers at its address. Read its host key on DE itself, then `--host-key` |
| `backup down` | the spare does not take connections: `journalctl -u nekovpn-de-backup -n 30` on DE |
| `refused: ` | DE does not take the list, and says which part. `this host's own addresses do not read`: `hostname -I` on DE |
| `Shadowsocks inbounds on port 8444 turned on` | the panel's stls inbound was turned off, removed or moved; users feel that first |
| `nobody to send` | nobody on the inbound is on, or no key fits |
| `left out for a key that does not fit` | a key in the panel is not 16 bytes: `nekovpn-de-backup-push status --names` says whose. Issue it anew (§87) |
| `отправка не запускалась` | the timer: `systemctl status nekovpn-de-backup-push.timer` on exit |

### DE moved

On exit, from a copy as in step 1. A DE that was installed anew also needs `--host-key`.

```bash
bash install_de_backup.sh --role exit --de DE_ADDR
```

Nothing changes on DE: it asks itself for its addresses at every list.

### Exit moved

On DE exit's address is in one place, the push key's line:

```bash
$DE 'cp -a /root/.ssh/authorized_keys /root/authorized_keys.bak-$(date -u +%Y%m%d-%H%M%S) && sed -i "/nekovpn-de-backup-apply/s/from=\"[^\"]*\"/from=\"EXIT_ADDR\"/" /root/.ssh/authorized_keys && grep -c "^restrict,from=\"EXIT_ADDR\",command=\"/usr/local/sbin/nekovpn-de-backup-apply\" " /root/.ssh/authorized_keys'
```

It prints `1`.

### Another server as DE, or a new push key

1. The tunnel to entry: `docs/runbooks/entry_new_address.md`, step 3. Entry's sshd lets `nekovpn-de` hold `172.17.0.1:19544` (§70).
2. The clock: `apt-get install chrony`.
3. An xray with `geoip.dat` beside it at `/usr/local/x-ui/bin/xray-linux-amd64`: the one of the reserve's panel (§24).
4. Step 2 above.
5. The push key, where it is lost: `ssh-keygen -t ed25519 -N "" -C exit-de-backup-push -f /root/.ssh/de_backup_push` on exit. Its public half goes into root's `authorized_keys` on DE, in one line:
   ```
   restrict,from="EXIT_ADDR",command="/usr/local/sbin/nekovpn-de-backup-apply" ssh-ed25519 AAAA… exit-de-backup-push
   ```
6. Step 1 above, with the new `--de` and `--host-key`.

## Take it off

```bash
bash install_de_backup.sh --role exit --disable     # on exit, from a copy as in step 1
```

It stops the timer and the run under way, and removes the state file, so the healthcheck does not call the job broken. DE goes on with the last list. How to take out the spare entrance itself: §71, «Rollback».

## Put the old ones back

On DE, when the spare does not work with its new config; `B` is what step 2 printed:

```bash
$DE 'B=/root/nekovpn-de-backup.bak-…; cp -a $B/nekovpn-de-backup-apply /usr/local/sbin/ && cp -a $B/nekovpn-de-backup.service /etc/systemd/system/ && cp -a $B/nekovpn-de-backup/config.json /etc/nekovpn-de-backup/ && systemctl daemon-reload && systemctl restart nekovpn-de-backup'
```

On exit there is nothing to go back to: the hand-made script has DE's first address in it and sends to nobody. `--disable` stops the new one.
