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

Russian names stay in the clear on purpose. Those sites open past the tunnel, so the provider reads the name in the connection anyway, and Yandex takes a foreign resolver for a VPN.

**Our own servers must not be asked for through the tunnel**: it would wait for itself. entry's server has a name (`ENTRY_PUBLIC_HOST`, §63). In Clash that is `proxy-server-nameserver`; without it nothing opens. In sing-box it is the rule `outbound: any`, first in the list. The lockdown sing-box profile had no such rule and carried nothing: «DNS query loopback in transport[remote]». Found on the same stand, fixed with it.

## What it costs

- The first visit to a site no rule knows waits for one round trip through the tunnel instead of one to Yandex. Answers are cached for their TTL; a stale one is served while it is refreshed.
- A site on a Russian address with a name outside the list needs the tunnel to be recognised. While the tunnel is dead it does not open; before, it did. `.ru`, VK and Yandex are matched by name and do not depend on the tunnel.
- A site that gives a foreign resolver a foreign address now goes through the VPN.

## What the provider still sees

The node's address, the volume and the time; the names of sites that go DIRECT; the name of our own server. In NekoVPN and FlClash the switch «append system DNS» (off by default) puts the provider's resolver beside ours, and the names are in the clear again.

## Whom it reaches

NekoVPN and FlClash use the profile's DNS section unless the user has set their own; Clash Mi is installed with `overwrite=false` (§69). FlClash's new core, Concord (since 0.9.6), reads the same keys (its config parser at v0.9.7). Hiddify drops the section and uses its own. A client gets it with the next refresh of the profile: NekoVPN within 6 h, FlClash within a day.

**Roll back:** deploy the previous bot; the next refresh brings the old section back.

**Tests:** `tests/integration/test_dns_names_stand.py` (`requires_docker`, 25 s, no internet): both profiles in mihomo v1.19.33 and sing-box 1.11.15, a server with a name, DNS over HTTPS as in the profile; the old section on the same stand must leak. `tests/integration/test_clash_profile.py::TestRulesAndDns`, `tests/integration/test_subscription_service.py::TestSubscriptionService::test_dns_what_the_provider_may_be_asked`.
