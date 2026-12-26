# §85. The names the provider reads: DNS in the profiles (2026-12-24)

The provider reads plain DNS. Until 2026-12-24 the bot's own profiles told it which foreign sites a user opens.

## What was wrong

`GEOIP,RU,DIRECT` needs an address, so the core asks for the name of every site no earlier rule matched. The normal Clash profile had one resolver for everything, `77.88.8.8` in the clear. fake-ip does not help: it hides the name from the app's own lookup, the rule still asks. The comment in the code said nothing leaked.

A stand opened a dozen sites with the profile as served. In the clear went rutracker.org, meduza.io, www.bbc.com, signal.org and every other name outside the lists, and for QUIC youtube, instagram and chatgpt too: the first rule, Russian QUIC direct, also looks at the address.

The sing-box profile did the same in two places: `final` was the provider's resolver, and a DNS rule with `geoip-ru` makes sing-box ask that resolver about every site, to see whether the answer is Russian.

## Who is asked now

| Names | Normal profile | Lockdown, `emergency=1` |
|---|---|---|
| no rule knows them | DNS over HTTPS through the tunnel: 1.1.1.1 and 8.8.8.8 in Clash, 1.1.1.1 in sing-box | the same, 1.1.1.1 |
| Russian (`geosite:category-ru`: .ru, .su and .рф whole, VK, Yandex) | 77.88.8.8 in Clash, the provider's own resolver in sing-box | through the tunnel |
| a site that goes DIRECT by its address | through the tunnel; Clash then asks 77.88.8.8 for the address to dial | through the tunnel |
| our own servers | in the clear | in the clear |
| our own pages, when they open past the tunnel | 77.88.8.8 in Clash; in sing-box the provider's own resolver, tunnel or not | 1.1.1.1 past the tunnel and the system's resolver in Clash; the same as normal in sing-box |

Russian names stay in the clear on purpose. Those sites open past the tunnel, so the provider reads the name in the connection anyway, and Yandex takes a foreign resolver for a VPN.

**Our own servers must not be asked for through the tunnel**: it would wait for itself. entry's server has a name (`ENTRY_PUBLIC_HOST`, §63). In Clash that is `proxy-server-nameserver`; without it nothing opens. In sing-box it is the rule `outbound: any`, first in the list. The lockdown sing-box profile had no such rule and carried nothing: «DNS query loopback in transport[remote]». Found on the same stand, fixed with it.

## Our own pages open with every server dead (2026-12-25)

While the VPN is on, the app's refresh and SOS go through the core, by the profile's rules: the profile's own address, then the mirrors, for SOS the settings' endpoints too, 20 s for each (§39, §41). After the change above a VPN turned on with every server dead let neither through:

- **entry's address** (`radar…:8443`) is a Russian one, and `GEOIP,RU` used to send it DIRECT at once. With the names asked for through the tunnel, the rule waited for the dead one and gave up after 10 s, unless the core had looked this name up before.
- **The mirror** (`sub…:2096`), the profile's own address since 2026-12-23 (§81), had never had a way past the tunnel.

**What both profiles say now** about the hosts of `SUB_PUBLIC_URL` and `SUB_MIRROR_URLS` (`SubscriptionService.own_hosts`; the way is drawn in `docs/flows/06-subscription-serving.md`, part 5):

- **Their rules come before all others.** Any rule that needs an address makes the core ask for the name, `GEOIP` inside an `AND` too.
- **The mirror goes through the first live server, and directly when there is none.**
  - Clash: the hidden group `Own`, a `fallback` of `PASS` and then Cascade's own servers, channels and check address, with a DIRECT rule right after it. `PASS` never passes the check, so the group answers with it only when every server has failed; the core then skips the rule and takes the next one.
  - sing-box has no such group: it is the urltest `own`, `direct` last.
- **entry's address goes directly, always.** Exit does not always reach entry (§59, §64), and a refresh past the tunnel is how /sub learns the user's network (§29).
- **TCP alone.** A server without UDP (stls) would make mihomo skip the rule, and a browser's QUIC to our page would leave past a live tunnel.
- **Exit's domain is not among them and stays out.** The app's diagnostics go there and may only go through the tunnel (§40, §67).

**Why not `[VPN, DIRECT]`**, the obvious group. It works when the tunnel is dead from the start. When a tunnel that worked dies, it was still on VPN four minutes later: a group inside a group is judged by the outer one's own check alone. With gstatic closed outside the tunnel DIRECT does not pass the check either, and it never left VPN. `PASS` needs no check, and a server Cascade found dead is dead in `Own` at once: the core keeps one state per server and check address.

Measured on 2026-12-25 without internet, on made-up addresses, in mihomo 1.19.33, the app's own core and Concord:

| | Before | Now |
|---|---|---|
| Every server dead; the same in lockdown | each address fails after 10 s | both open at once, directly |
| A live tunnel | the mirror through a server, entry directly | the same |
| The tunnel dies while apps keep opening connections | the mirror fails in 5 s for as long as it is dead; entry's address opens at once if the core knew it, else fails after 10 s | entry's address at once; the mirror directly after 12 to 17 s |
| The same on an idle phone | the same | entry's address at once; the mirror directly after the next check, up to 3 min |

Until the core notices, and for the first 5 s after a start, the mirror fails in 5 s and the app goes on to entry's address, which opens at once. In sing-box 1.11.15 both open at once with a dead tunnel; when it dies in use the first request fails, and 20 to 45 s later the way is direct.

**What is left:**

- In that window, where entry's address is closed past the tunnel as well (§80; with the waiting front of §86 on, in few networks), the first try fails after 25 s; the next one passes.
- sing-box keeps `direct` until a restart. With gstatic closed outside the tunnel `direct` does not pass the check, and the mirror waits for a dead server; entry's address opens.
- A link that still names exit's domain (issued before 2026-11-18, §60) waits about 10 s for it, then the app goes on to the mirrors.
- In the app's Global mode, where it lists every group, `Own` is seen.

## What it costs

- The first visit to a site no rule knows waits for one round trip through the tunnel instead of one to Yandex. Answers are cached for their TTL; a stale one is served while it is refreshed.
- A site on a Russian address with a name outside the list needs the tunnel to be recognised. While the tunnel is dead it does not open; before, it did. `.ru`, VK and Yandex are matched by name and do not depend on the tunnel.
- A site that gives a foreign resolver a foreign address now goes through the VPN.
- For the first milliseconds after a start, before any check, `Own` answers `PASS`: some of the rule lists (§31) are fetched directly then.

## What the provider still sees

The node's address, the volume and the time; the names of sites that go DIRECT; the name of our own server. The names of our own pages too, and not only with a dead tunnel: the refresh and SOS show them only when they go directly, but the profile's channels and telemetry are fetched past the tunnel at every start and then every 10 minutes to an hour (`proxy: DIRECT`, §32). In NekoVPN and FlClash the switch «append system DNS» (off by default) puts the provider's resolver beside ours, and the names are in the clear again.

## Whom it reaches

NekoVPN and FlClash use the profile's DNS section unless the user has set their own; Clash Mi is installed with `overwrite=false` (§69). FlClash's new core, Concord (since 0.9.6), reads the same keys (its config parser at v0.9.7). Hiddify drops the section and uses its own. A client gets it with the next refresh of the profile: NekoVPN within 6 h, FlClash within a day.

**Roll back:** deploy the previous bot; the next refresh brings the old section back.

**Tests:** `tests/integration/test_dns_names_stand.py` (`requires_docker`, about a minute, no internet): both profiles in mihomo v1.19.33 and sing-box 1.11.15, a server with a name, DNS over HTTPS as in the profile; the old section on the same stand must leak; our own pages with every server dead and with a live one. `tests/integration/test_own_hosts.py`: their rules, groups and names in both profiles. How fast the core notices a tunnel's death was measured by hand. `tests/integration/test_clash_profile.py::TestRulesAndDns`, `tests/integration/test_subscription_service.py::TestSubscriptionService::test_dns_what_the_provider_may_be_asked`.
