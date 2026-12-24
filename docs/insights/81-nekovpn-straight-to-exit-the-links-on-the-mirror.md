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
    -> 127.0.0.1:19461  the unit rt1 (§77): xray, VLESS + Reality
```

- **No app release.** From 0.9.2-neko.5 the app dials any server of the profile that carries `neko-server-first: true` through its helper.
- **The server** is `<user>-exit-sf` (`bot/services/exit_direct.py`, `SubscriptionService._with_exit_direct`):
  - in Cascade and Auto, right after the last `-sf` twin;
  - in Calls, after hy2 and before the rest: VLESS carries UDP;
  - in VPN, as `exit-sf → Cascade` (§79).
- **Who gets it.** All of these must hold; otherwise the profile is byte for byte what it was:
  - the app drops the banner (`server_first_for`);
  - `SF_EXIT_HOST`, `SF_EXIT_PORT` and `SF_EXIT_UNIT` are set;
  - the unit runs, by its agent's last report;
  - the unit carries this user: the same list the agent gets (`units.carries`).
- **The audience** is `app_settings.unit_testers`: chat_ids, and since now the word `paid` for every payer whose date has not passed.
- **exit's address** is in the profile of those users only. The sing-box, links, xray and provider forms never carry it.
- **What is not there yet for a unit's users:** their traffic is counted in `unit_traffic`, not in the panel's quota; the address limit and `/onlines` do not see them. That is G1, step 3.
- **The healthcheck** warns (`exit_front`) when the front on exit is down while `SF_EXIT_HOST` is set.

## The bot's links on the mirror

`SUB_PUBLIC_URL=https://sub.nekoweather.xyz:2096` in entry's `.env`. `SUB_MIRROR_URLS` keeps both addresses, so the app still tries `radar`.
- It moves the key card's links, `/open`, `/app`, `/apk`, the letters, the `emergency` provider, the telemetry and the rule lists.
- Everything there is small: the profile is 7–8 KB, `/app` 4 KB, `/neko/settings` 7 KB. Cloudflare freezes a connection from Russia after about 16–20 KB (§55); the APK itself comes from GitHub.
- A fetch through Cloudflare says nothing about the user's network, so none is recorded (`CDN_HOP_ASNS`).
- **The healthcheck** looked at the certificate of `SUB_PUBLIC_URL` on entry's loopback. With the mirror there, nothing answers on `:2096`, and it would have paged. It now takes the first of `SUB_PUBLIC_URL` and `SUB_MIRROR_URLS` whose host is `ENTRY_PUBLIC_HOST` (`entry_sub_url`).
- **The look from Russia** (§80) now asks users' networks only, by the tag.

## Rollout (each step on the owner's word)

1. Deploy the bot (`deploy_to_entry.sh`), then `install_protocol_healthcheck.sh` on entry.
2. On exit, from a fresh copy: `install_server_first_front.sh --exit` (docs/runbooks/unit_agent.md).
3. On entry: the `SF_EXIT_*` lines in the hand-kept compose and `.env`, `SUB_PUBLIC_URL`, `RU_REACH_TARGETS`; then `docker compose up -d --no-deps vpn-bot`.
4. `unit_testers`: the owner first, then `paid`.

**Roll back:** empty `SF_EXIT_HOST` and recreate the bot; `install_server_first_front.sh --remove` on exit. Put `radar` back into `SUB_PUBLIC_URL`.

**Tests:**
- `tests/integration/test_exit_direct.py`: who the unit carries, the settings, an unusable report, the place in every group, the handler, and the profile unchanged without it.
- `tests/integration/test_exit_direct_stand.py` (`requires_docker`): the profile's server through the real front and a real unit, TCP and UDP.
- `tests/unit/test_install_server_first_front_sh.py`: `--exit`.
- `tests/unit/test_healthcheck_certs.py`: entry's own address among the mirrors, `exit_front`.
