# §81. NekoVPN straight to exit, past entry; the bot's links on the mirror (2026-12-23)

Entry's address, 157.22.231.40, had been filtered from Russia since 2026-12-15 (§80) and was never changed. This section is about what still worked eight days later and what was built on it.

## What was measured on 2026-12-23

**Who was alive.** Five users, all paying, all on the NekoVPN app, all through one port: entry's `:2444`, the server-first front in front of shadow-tls (§62). It carried 8.7 GB from 18.12 to 23.12. On 2026-12-19 the paying users had been said to live on DE; that was wrong.

**From Russian home networks** (Globalping, tag `eyeball-network`, 12 probes each):

| Target | TCP opens | TLS finishes |
|---|---|---|
| entry `:8443` and `:2444` | 12 | 0 |
| exit `:2096` (217.216.140.182) | 12 | 2 |
| DE `:443` (217.216.141.245) | 1 | 1 |
| the mirror through Cloudflare, `sub…:2096` | not measured apart | 11 |

- **exit `:22`**, where sshd speaks first: the bytes of all 12 probes reached sshd (12 «invalid format» lines), and 7 of the 12 saw its banner. The probes speak at once, so this is the hard case.
- So exit's address is filtered like entry's: a connection in which the server speaks first passes. DE's is dropped at the TCP handshake, so nothing on DE can help.
  Measured closer on 2026-12-24 (§86): in Tomsk, MTS, MGTS and one Vimpelcom network a second filter on exit's address drops a ClientHello after the banner too. There this path most likely does not work, and entry's does.
- DE had moved to 217.216.141.245, and the profiles still name its old address.
- The plain list of Russian probes is mostly datacentres. It had called DE fine on 2026-12-19, 12 of 12.

**The living profile had no server for calls.** ShadowTLS carries no UDP, and hy2 is UDP to entry. UDP over TCP inside SS-2022 is no way out: xray 26.6.22 dials `sp.v2.udp-over-tcp.arpa` as a name (checked on a stand).

**Everything spare hung on `radar`,** entry's name: the bot's links, the `emergency` provider, `mirror-1`, the telemetry and the rule lists. A new user could not add a subscription at all.

## NekoVPN straight to exit

```
app -> exit:10022  scripts/server_first_front.py, PROXY v2
    -> 172.17.0.1:19461  the unit rt1 (§77): xray, VLESS + Reality
```

- **No app release.** From 0.9.2-neko.5 the app dials any server of the profile that carries `neko-server-first: true` through its helper.
- **The server** is `<user>-exit-sf` (`bot/services/exit_direct.py`, `SubscriptionService._with_exit_direct`):
  - in Cascade and Auto, right after the last `-sf` twin;
  - in Calls, after hy2 and before the rest: VLESS carries UDP;
  - in VPN, as `exit-sf → Cascade` (§79).
- **Who gets it.** All of these must hold; otherwise the profile is byte for byte what it was:
  - the app drops the banner (`waits_for_server`: its version alone, so entry's front switched off or moved does not take this server along);
  - `SF_EXIT_HOST`, `SF_EXIT_PORT` and `SF_EXIT_UNIT` are set;
  - the unit runs, by its agent's last report. One failed round of the agent, or a new spec that did not come up while the old one runs, keeps the server: a profile is fetched every six hours, and a server left out for one minute was gone for six;
  - the unit carries this user: the same list the agent gets (`units.carries`).
- **The audience** is `app_settings.unit_testers`: chat_ids, and since now the word `paid` for every payer whose date has not passed.
- **exit's address** is in the profile of those users only. The sing-box, links, xray and provider forms never carry it.
- **What the bot shows of a unit's users** (2026-12-24, `bot/services/units.py`):
  - their traffic of the month is added to the panel's in the app's quota card, the bot's screens and the 80 % warning (`counted`);
  - `/onlines`, the facts under a user's report and the `/sos` answer know who came through a unit (`seen_since`), as «Reality (exit-sf)».
- **What is not there yet:** the panel does not cut anyone for that traffic, and the address limit does not see these connections. That is G1, step 3. Mind it before `unit_testers = paid`.

## One user must not slow another down (2026-12-24)

Exit has 1 GB, and the kernel gives the TCP buffers of the whole host 78 MB; from 52 MB on it squeezes every connection. Reviewers rebuilt exit as a VM (967 MB, 1 vCPU) and found that one payer's eight downloads (10 Mbit/s, a link that cannot keep up) took 41–54 MB of it:

| | another payer | a connection like the ssh tunnel to entry, sending / receiving |
|---|---|---|
| nobody downloads | 47.6 Mbit/s | 435 / 407 Mbit/s |
| eight downloads, as first shipped | 4.2 | 59 / 1 |
| with the three changes, up to 32 downloads | 47.6–47.7 | 623 / 468 |

- **The unit's own buffers**, 512 KB a connection at most: `--sysctl` on its container (`SYSCTLS` in `scripts/unit_agent.py`). They live in the container's network namespace. A sysctl for the whole host would do harm: the tunnel to entry is one connection for all of entry's users, and 512 KB cut it from 435 to 87 Mbit/s.
- **The unit on docker's bridge**, `172.17.0.1`, not on loopback. A port published on 127.0.0.1 goes through docker-proxy, a process that copies every byte with buffers of its own. On the bridge's address the host's connections are rewritten by the kernel and docker-proxy sees none. Tunnel users reach that address no more than loopback: hysteria's ACL, the panel's `geoip:private` rule and the units' own rules all refuse 172.16.0.0/12 (read on exit, 2026-12-24).
- **The front's limits**, 128 KB waiting on either socket, for a slow client and for a slow site alike (§62). Uploads count too: with the limit for downloads only, one payer's 12 uploads to slow sites took another payer's download to 24 Mbit/s at times; with both, 47.6–47.7 at 8 to 24 uploads.
- Either of the first two alone did not help (3.3–4.4 Mbit/s).

A stranger who opens hundreds of connections and reads nothing still slows a payer's request from 1.3 to 2–4 s: the kernel's memory for TCP is full then whatever the front does. Nothing failed and nothing was killed.

## The bot's links on the mirror

`SUB_PUBLIC_URL=https://sub.nekoweather.xyz:2096` in entry's `.env`. `SUB_MIRROR_URLS` keeps both addresses, so the app still tries `radar`.
- It moves the key card's links, `/open`, `/app`, `/apk`, the letters, the `emergency` provider, the telemetry and the rule lists.
- What goes there is small: the profile is 7–8 KB, `/app` 4 KB, `/neko/settings` 7 KB. Cloudflare freezes a connection from Russia after about 16–20 KB (§55); the APK itself comes from GitHub.
- **Except sing-box's rule sets**: `geoip-ru.srs` is 50 KB. A client without a copy did not start with half of it (stand, sing-box 1.11.15). Since 2026-12-24 they come from entry's own address (`direct_base_url`), as before the mirror. Until entry has an address that passes, a new sing-box client cannot fetch them either way.
- A fetch through Cloudflare says nothing about the user's network, so none is recorded (`CDN_HOP_ASNS`).
- **The healthcheck** looked at the certificate of `SUB_PUBLIC_URL` on entry's loopback. With the mirror there, nothing answers on `:2096`, and it would have paged. It now takes the first of `SUB_PUBLIC_URL` and `SUB_MIRROR_URLS` whose host is `ENTRY_PUBLIC_HOST` (`entry_sub_url`).
- **The look from Russia** (§80) now asks users' networks only, by the tag.
- **The mirror's certificate and Caddy on exit** are watched since 2026-12-24: `exit_tls:sub` (§78). Every link of the bot depended on them for a day with nothing looking.

## What watches the direct way (2026-12-24)

- **`exit_front`, the healthcheck, critical.** It asked systemd whether the front's service was active and nothing else: a front out of slots, one listening on entry's ports or a dead unit behind it all read as fine. Layer C now goes the app's way on exit (`front_look`): the banner on `SF_EXIT_PORT`, then a TLS handshake with the unit's own server name, which Reality hands on to its destination. It tries for 18 s, so a container being recreated pages nobody. A warn would never leave the dashboard.
- **Three `unit:` alerts, the bot, every minute** (`check_exit_unit`), each after three minutes in a row. The healthcheck looks at exit from entry every 15 minutes; these hear from exit itself.
  - `unit:<name>:silent`, critical: the agent has not named the unit for ten minutes. An open alert about the unit's state stays open then: nobody has seen it come back.
  - `unit:<name>:down`, critical: the container is gone, stopped or in a crash loop. The server leaves the profiles.
  - `unit:<name>:state`, warn, in the dashboard only: the container is up and one round of the agent failed, or a new spec did not come up and the old one runs. The server stays.
- **`inbound_drop:<protocol>`** («Подключения … на exit упали») says how many users the unit saw in those hours: some of the missing ones may have moved there.

## Rollout (each step on the owner's word)

1. Deploy the bot (`deploy_to_entry.sh`), then `install_protocol_healthcheck.sh` on entry.
2. On exit, from a fresh copy: `install_server_first_front.sh --exit` (docs/runbooks/unit_agent.md).
3. On entry: the `SF_EXIT_*` lines in the hand-kept compose and `.env`, `SUB_PUBLIC_URL`, `RU_REACH_TARGETS`; then `docker compose up -d --no-deps vpn-bot`.
4. `unit_testers`: the owner first, then `paid`.

**The hardening of 2026-12-24** goes in the same way: the bot; the healthcheck's and the backup's installers on entry; on exit the unit agent, rt1 onto the bridge and the front (docs/runbooks/unit_agent.md, «A unit from before 2026-12-24»); the front on entry.

**Roll back:** empty `SF_EXIT_HOST` and recreate the bot; `install_server_first_front.sh --remove` on exit. Put `radar` back into `SUB_PUBLIC_URL`. The front's version before, on entry or exit: the installer keeps it as `/usr/local/lib/nekovpn-sf-front/server_first_front.py.prev`; copy it over the script and restart `server-first-front.service`. A version from before 2026-12-24 refuses a config with a `max_per_ip` line.

**Tests:**
- `tests/integration/test_exit_direct.py`: who the unit carries, the settings, an unusable report, the place in every group, the handler, and the profile unchanged without it.
- `tests/integration/test_exit_direct_stand.py` (`requires_docker`): the profile's server through the real front and a real unit, TCP and UDP.
- `tests/unit/test_install_server_first_front_sh.py`: `--exit`.
- `tests/unit/test_healthcheck_certs.py`: entry's own address among the mirrors, `exit_front`, `exit_tls:sub`.
- `tests/integration/test_exit_front_look.py`: layer C's look through the real front to a TLS server that reads the PROXY header.
- `tests/integration/test_unit_visibility.py`: a unit's users in the quota card, the bot's screens, `/onlines`, reports and `/sos`; the `unit:` alerts.
