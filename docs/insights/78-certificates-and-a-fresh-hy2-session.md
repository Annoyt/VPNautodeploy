# §78. Certificates and a fresh hy2 session in the healthcheck; no repeats for what the operator already acted on (2026-12-04)

**What happened.** On 2026-12-04 from 10:47 to 14:01 UTC new hy2 sessions failed and /sub was dark. The healthcheck said «[hy2] OK» the whole time.

- acme.sh on exit installed two domains into the same files, `/etc/ssl/hy2/{fullchain,key}.pem`. One was `radar.nekoweather.xyz`, the name hy2 clients and entry's :8443 use. The other was the old `happycloudfriends.duckdns.org`. Its renewal overwrote radar.
- hysteria 2.9.2 reloads its certificate file by itself. Its sniGuard then refused every handshake for radar; clients saw `CRYPTO_ERROR 0x150 (remote): tls: internal error`. Old sessions lived on.
- exit's `nekovpn-push-certs.path` copied the same file to entry's `/etc/ssl/decoy` and reloaded nginx. :8443 served duckdns: /sub, the rule lists and the NekoVPN handles stopped, 0 requests instead of 13–34 an hour.
- **Why nobody was told.**
  - The probe's sing-box keeps one QUIC session for days: its last «client connected» was on 12-03 at 15:14, so the rows stayed 30/30.
  - The healthcheck reads «client connected за 1ч: 0» as normal.
  - Nothing compared a certificate with the name clients send.
  - The alerts that did come every two hours were known noise: dead ws, the direct SSH path, and reality, which is switched off.

**Certificates** (`scripts/protocol_healthcheck.py`). A wrong name, an expired certificate or a chain clients refuse is critical. Fewer than 20 days left (`CERT_WARN_DAYS`) is warn: Let's Encrypt renews at 30, so renewals have failed for days. Fewer than 7 (`CERT_CRIT_DAYS`) is critical.
- **`entry_tls:sub`, layer B.** The address is `SUB_PUBLIC_URL` (§60). The check makes a TLS handshake on 127.0.0.1 at its port, with its host as SNI and the system's CAs, like a client.
  - If the certificate is refused, a second handshake without verification names what is served instead (`collect_entry_tls`).
  - No https address: nothing to check.
- **`exit_tls:<unit>`, layer C.** The file is `tls.cert` from each hysteria config: the unit's `-c` path, a YAML block or JSON. The check decodes the first certificate in it (`hy_tls_facts`, `cert_file_facts`).
  - The name to cover is `HY2_SNI`, else `HY2_HOST`, from the bot's `.env` (`collect_env` reads only those keys and `SUB_PUBLIC_URL`).
  - A unit of a protocol switched off in the cascade (hy2t) or a stopped unit serves nobody: nothing to say.
  - What could not be read leaves the key as it was and is named in `exit_tls_unread` (warn).
- **`acme_paths`, layer C, critical.** acme.sh's per-domain confs `/root/.acme.sh/*/<domain>.conf` are read (`acme_installs`). Only `Le_Domain`, `Le_Alt`, `Le_NextRenewTimeStr` and the four `Le_Real*Path` are read: the file also holds the reload command, and `account.conf` the Cloudflare token.
  - It pages when two domains are installed into one file, or when a domain installed into a file a hysteria serves does not cover hy2's name.
  - The title names the next renewal of each domain involved.
  - A conf acme.sh no longer renews (`--remove` renames it `.conf.removed`) is not read.
- The certificate helpers live in `GUARD_HELPERS`, which is sent to exit ahead of layer C. This module also runs them on entry, so one decoder serves both nodes.
  - The decoder is Python's own `ssl._ssl._test_decode_cert` (3.12 on entry, 3.13 on exit); where it is missing, the helpers parse openssl's text instead.
  - `parse_exit_json` keeps `tls` and `acme`: a layer-C fact without its key there is dropped and is «not looked at» forever (§50).

**A fresh hy2 session** (`collect_hy2_fresh`, run beside the three layers and kept in layer B). It makes a NEW session, as a user's next connection does.
- **How.** A throwaway sing-box runs inside the `probe-proxy` container. It gets a copy of the outbound the probe's `probe-in-hy2` routes to (`fresh_config`: unchanged, detours included) behind an HTTP inbound on 127.0.0.1:189xx, and `route.final` sends everything through it. One request goes through it: busybox `wget` to a 204 page.
  - A second attempt runs only after a failure: a new process, the other target, 5 s later.
  - Two failures: hy2 is DOWN whatever the probe rows say, and `entry_fresh:hy2` pages critical (not when both ended at the probe's own DNS: 2026-12-26, below). The suspects name the certificate first when `exit_tls:hysteria` found it.
  - A check that could not run (no container, a config it refused) changes no state and is `entry_fresh_unread:hy2` (warn).
  - Only a 2xx counts: on a failed dial sing-box's HTTP inbound answers 502 itself.
- **Secrets.** The config goes in on stdin and lives in the container's /tmp only while `timeout 20 sing-box run` does: `mktemp`, a `trap … EXIT` removes it. What comes back is scrubbed (`scrub`): the outbound's own passwords by value, then any uuid, 32+ hex digits or 32+ base64 characters. Only one line of sing-box's log is kept: the first error, without its prefix (`_singbox_error`).
- **Checked on prod on 2026-12-04** with the owner's OK: 204 in 1.1 s, and a new «client connected» on exit at 14:21:21 UTC.
  - Costs: about 1 s of each 15-min run, about 4 hy2 auths of the probe user an hour.
  - `udp_storm_asn` needs 30 in 2 h from one user and is far off.
  - On success sing-box logs «use of closed network connection»: that line is benign and is left out.
- **The bot.** Every `entry_*` key is layer B (`_finding_layer`). Without that, entry's new keys would read as exit's, and a run where entry could not look would heal them.

**The probe's DNS is not hy2 (2026-12-26).**
- **What happened.** On 2026-12-19 entry got DNS servers that answer (§80). A container copies the node's list when it starts and never looks again, and `probe-proxy` had been running since 2026-11-19: it went on asking the dead server first. In the week that followed, 60 runs ended with `lookup radar.nekoweather.xyz: i/o timeout` and were reported as «hy2: новая сессия не устанавливается», critical, with hy2 DOWN. hy2 was fine: 571 runs of the same week made their session. Its real outages (19.12, 22.12) had other words: `timeout: no recent network activity`, `authentication failed, status code: 404`.
- **The rule** (`_no_address`, `parse_fresh_output`, `collect_hy2_fresh`). An attempt that ended because sing-box had no address for its OWN server is `dns`, not `fail`. In the words of v1.11.15, the sidecar's version:
  - `lookup <server>: i/o timeout`: prod;
  - `lookup <server> on 127.0.0.11:53: server misbehaving`: the DNS is silent, broken or refuses;
  - `open outbound connection: name error`: the name does not exist. No "lookup" in it.
- **Only its own server's name counts.** When EXIT cannot look the site up, sing-box prints `remote error: resolve error: lookup www.gstatic.com …: no such host`. The session is there, but no site opens for anyone: that stays hy2's failure.
- **What two attempts add up to.**
  - Both `dns`: `entry_fresh_dns:hy2`, warn. hy2's state is what the probe rows say. `entry_fresh:hy2` is unjudged, so the bot neither opens nor closes it, as with `entry_fresh_unread:hy2`.
  - One `dns`, one that hy2 failed: hy2's failure, and the title shows hy2's words.
  - One `dns`, then a session: fine.
- **`entry_dns:containers`, warn, layer B** (`collect_container_dns`, `entry_dns_verdict`): `probe-proxy`, `probe-proxy-mihomo` or `ru-exit` asks other DNS servers than the node has now, or the same ones in another order. The finding names them and the command, `docker restart …`.
  - One `docker inspect` and the file Docker keeps on the node (`ResolvConfPath`): nothing runs inside a container.
  - On a network of its own a container asks 127.0.0.11, and the servers behind it are in the file's comment `# ExtServers: […]`. On the default bridge they are plain `nameserver` lines.
  - The file it was copied from is named there too: `/etc/resolv.conf`, or systemd-resolved's own on the default bridge. That one is compared.
  - Left out: loopback and IPv6 servers (Docker does not hand them on), a container with its own `--dns`, a missing or stopped one, and the bot's, which every deploy makes anew.
- **On the way:** sing-box colours its log even into a file, and the alert's title carried the codes and the connection's id. They are cut now.

**Alerts about what the operator already acted on.** Read on prod (read-only, 2026-12-04): in 15 days `protocol_down:ws` fired 177 times (critical), `protocol_down:ssh` 177 (warn) and `inbound_drop:reality` 165 (critical).
- **`inbound_drop` and a protocol switched off in the cascade** (`probe_rules.operator_disabled`).
  - reality is off since 2026-11-20 07:38. Its incident's own blocks are left out of the baseline, so "usual" stayed the days before it was switched off (~2478 in 8 h), and it paged every two hours.
  - Now the key is judged and says nothing. An open alert closes without «Восстановилось»: nothing recovered.
  - Its hours join the demotion journal `cascade_demotion_spans` (`demotion_spans.switched_off_since`, from the order's `updated_at`): they stay out of the baseline, and once the protocol is back on, the same tail as after a demotion gives no verdict.
  - The opt-in xhr has a span too: it is off until switched on.
- **`protocol_down`.** Only a critical alert of a protocol users are still handed first repeats every two hours.
  - A protocol demoted for everyone (`cascade_auto`, a live `cascade_manual`) pages once per incident (`repeat=False`). Its detail says since when, and that taking it from users means switching it off. Example: ws, demoted by `probe_bulk` since 11-13.
  - A warn (ssh, ssh-entry, every `:degraded`) only adds a dashboard row, so it is also once per incident.
  - Recoveries are still posted.
  - Demotions that cannot be read count as none, so the pager never goes quiet because of them.
  - A protocol switched off closes without «Восстановилось» (the quiet set).
- **The quiet set.** A multi-bucket check may return `(prefix, alerts, judged, quiet)`: a key in `quiet` closes without a message, and its pause and ack are cleared as on a recovery (`AlertManager.run_once`, `_mark_healthy(announce=False)`).
- **Left as it is, the owner's call.**
  - ws is enabled in the cascade (only demoted) and dark since 2026-11-18 21:08. Switching it off stops its alerts by the rule above.
  - The direct SSH path dials exit's IPv4, blocked from Russia since 11-18 (§59); `ssh-entry` works.

**A long `inbound_drop` incident (2026-12-06).** The baseline skips the key's own incident and looks at most 21 days back (`dpi_metrics` keeps 30), and it needs 4 usable days.
- **The trap.** After ~17 days open, fewer than 4 days were left. The key got no verdict ever again:
  - it stayed open for good, though silent;
  - it never posted «Восстановилось», even once users were back;
  - it was blind to the next drop, since the open incident kept growing over every day back.
- **Now.** An open incident 18 days old (`INBOUND_DROP_AGED_DAYS`, the incident's own age from `opened_ts`) with no baseline left is judged. Its alert closes with «⏹ Снято: …» and a note instead of «Восстановилось»: nothing recovered, there is nothing left to compare with.
  - The quiet set may carry a text per key (`AlertManager._closing`). The text goes only where the alert was announced.
  - Pause and ack are cleared as on a recovery.
  - The incident's blocks stay out of the baseline, so "usual" is built anew from the days after the close. A new drop pages once 4 of them are in.
- **What does not age out.**
  - A younger incident whose history is thin for another reason (a gap in the exit's reports before it) waits with no verdict, as before.
  - A gap inside an 18-day incident does not hold it longer.
  - An incident already closed is not closed again.
- **Why not the alternatives.**
  - Looking further back than 21 days only postpones the trap: `dpi_metrics` keeps 30 days.
  - Freezing the baseline from before the incident would page a protocol users have left for good for ever.

**Rollout.**
1. Deploy the bot (`./scripts/deploy_to_entry.sh`): `alert_manager`, `demotion_spans`.
   - Within ~15 min (its 10-min recompute, then five quiet ticks) the open `inbound_drop:reality` closes without a message.
   - `protocol_down:ws` stays open without repeats; the `protocol_down:ssh` rows stop.
2. On entry, re-run `sudo /opt/vpn-bot/scripts/install_protocol_healthcheck.sh`: the timer runs root copies (§50).
   - Nothing to install on exit: layer C goes there over ssh every run.
   - First run: the report shows «Сертификаты: адрес подписок radar…:8443: radar… до 2027-01-04» and hy2's «свежая сессия … новое рукопожатие проходит». It should have no new findings.
3. `./scripts/deploy_hermes_skills.sh`: `incident-response` gains the row «hy2 DOWN while its probe rows are 30/30».
4. radar renews on 2026-12-05 around 10:47 UTC. The next run should show the new end date on both lines.
5. The probe's DNS (2026-12-26): the script only, the bot is as it was. Deploy, then re-run `install_protocol_healthcheck.sh` on entry.
   - The first run should warn `entry_dns:containers` with the three containers.
   - `docker restart probe-proxy probe-proxy-mihomo ru-exit` closes it. ru-exit drops its users' open connections to Russian sites for a few seconds.

**Tests.**
- `tests/unit/test_healthcheck_certs.py`: names and dates, the verdicts on the 04.12 layers and today's, the throwaway config and its output, scrubbing, the collector with a fake `docker exec`.
- `tests/integration/test_healthcheck_certs.py`: real certificates from `cryptography`; a TLS server on loopback (right, 04.12, expired, an unknown CA, ending soon, nothing listening); exit's files as on 04.12 read by the helpers and by the whole layer-C script under fake systemctl. No password, token or reload command comes back. Entry's keys are kept while entry could not look.
- `TestInboundDropSwitchedOff`, `TestProtocolDownRepeats` and `TestQuietClose` in `tests/integration/test_alert_no_verdict.py`; `TestSwitchedOffSince` in `tests/unit/test_demotion_spans.py`.
- `TestInboundDropLongIncident` (2026-12-06), real sqlite:
  - an incident 18.7 days old closes with the note, and so does one whose users came back five days ago (both stayed open on the old code);
  - a reporting gap inside it does not hold it;
  - nobody told, nobody is told;
  - a young incident behind a gap and a closed one are left alone;
  - after the close a new drop pages again.
- The probe's DNS (2026-12-26):
  - `tests/unit/test_healthcheck_probe_dns.py`: whose failure each of sing-box's lines is, two attempts together, the report, both kinds of resolv.conf, the containers' lists against the node's;
  - `tests/integration/test_healthcheck_probe_dns.py`: the bot on real sqlite. A DNS run is a dashboard row and no message; an open `entry_fresh:hy2` outlives it and heals on a good run;
  - `tests/integration/test_probe_dns_stand.py` (docker, CI skips it): `FRESH_SH` in the sidecar's own sing-box against a DNS that is silent, broken, refuses or does not know the name, a hysteria that is not there or never answers, and an exit that cannot look the site up. Run it when the sidecar's version changes;
  - 49 mutants were killed, on copies.
- 20 mutants were killed, and 9 more of the long-incident rule. Each was restored by a positional reverse replacement with a hash check (§28).
