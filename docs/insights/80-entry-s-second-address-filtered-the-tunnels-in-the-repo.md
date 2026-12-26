# §80. Entry's second address filtered from Russia; the tunnels to entry and the address change in the repo (2026-12-15 … 12-17)

From about 10:00 UTC on 2026-12-15, the filter dropped flows to 157.22.231.40 whose first payload came from the client. That address had been entry's since 2026-11-19, and the filter treated it exactly as it had treated 130.49.146.10 on 2026-11-19 (§62–§64). The address lasted 26 days.

## What was measured

- **Entry's haproxy, :8443 from outside.**
  - Until 09:00 UTC on 15.12, 100–190 connections an hour carried data.
  - From 11:00 UTC, none did. About 2,800 a day ended in `nginx_decoy` with 0 bytes: the ClientHello never arrived, so haproxy never learnt the SNI.
  - Daily: 3,955–4,861 connections with data on 10.12–14.12; 1,234 with data and 1,131 empty on 15.12; 2 with data and 2,773 empty on 16.12.
- **stls.** Connections from outside on :443 were established, but none went on into the tunnel: shadow-tls never got a ClientHello.
- **hy2 logins** (`hy2_auth_log`):
  - 13.12: 858 logins by 8 users;
  - 14.12: 1,115 by 9;
  - 15.12: 206 by 6;
  - 16.12: 85 by 1.
- **Globalping, 2026-12-17 07:45 UTC**, HTTPS HEAD to `radar.nekoweather.xyz:8443` from 12 Russian probes (Moscow, St Petersburg, Novosibirsk, Tomsk, Obninsk, Taganrog): 0 of 12 answered. All 12 timed out in the TLS handshake.
- **From the dev machine abroad**, ssh to entry hung in the banner exchange: OpenSSH sends its own banner first. Through `scripts/sf_proxycommand.py`, which waits for the server's banner, it worked.

**What kept working.** Everything where the server speaks first:
- exit's and DE's tunnels to entry;
- with them the bot, whose Telegram goes through the control tunnel (§64);
- the server-first front for NekoVPN (§62).

The subscription mirror through Cloudflare, `sub.nekoweather.xyz:2096` on exit, never touches entry's address.

**The alerts said so; the probes did not.** Critical alerts paged on 15–16.12:
- `inbound_drop:stls`: 876 connections in 8 h against about 6,907;
- `inbound_drop:hy2`: 21 logins against about 271.

Both read "the probes from the datacentre do not see this". The probes run on entry and never cross the filter, so they stayed green.

**A second fault on the way: entry's DNS.**
- Since the reboot of 2026-11-19, `/etc/resolv.conf` has come from `/etc/network/interfaces`: 195.208.5.1, then 8.8.4.4.
- 195.208.5.1 stopped answering. Every lookup on entry waited 5 s before it went on to 8.8.4.4, and the probe sidecar's lookup of `radar` timed out.
- Result: `healthcheck:entry_fresh:hy2` paged every few hours from 15.12 17:00 UTC, while hy2 itself was fine.
- 195.208.4.1, 8.8.4.4, 77.88.8.8 and 1.1.1.1 answered from entry.

## The fix

- A new address, ordered by the owner in the AdminVPS panel.
- `docs/runbooks/entry_new_address.md`:
  - the names `radar`, `cdn` and `mqtt` (`scripts/cf_dns.py`, run on exit with acme.sh's Cloudflare token);
  - the tunnels (`scripts/install_revssh.sh`);
  - `ENTRY_NODE_IP`, `/etc/hosts` and resolvers that answer;
  - the bot and the probes.

The profiles name entry by `radar` (`ENTRY_PUBLIC_HOST`, §63), so nobody needed a new link.

## In the repo now (IMPROVEMENT_PLAN G0)

- **`scripts/sf_proxycommand.py`** is the `sf.py` that has run on exit and DE since 2026-11-19, byte for byte, with a docstring added.
- **`systemd/nekovpn-revssh.service`** (exit, users), **`nekovpn-revssh-ctl.service`** (exit, control) and **`nekovpn-revssh-de.service`** (DE) carry the same forwards as on prod.
  - They dial `entry-node` through one file, `/etc/nekovpn-revssh/ssh_config`, written by `scripts/install_revssh.sh --role exit|de --entry ADDR`.
  - Entry's host key is pinned under that alias (`HostKeyAlias`), so a new address keeps the pin.
  - Nothing is trusted on first use: a new key goes in with `--host-key`, read on entry itself.
  - The installer restarts the tunnels and fails when one does not stay up.
- **The hand-made versions** run on prod until the first install:
  - exit reads the address from root's `~/.ssh/config` (alias `entry-node`, known_hosts by address, `accept-new`);
  - DE has the address in its unit and the pin by address.

  The first install replaces them under the same unit names.
- **Not in the repo yet**, all on entry's side:
  - the wstunnel container `nekovpn-hy2wst` and the hy2 REDIRECTs;
  - haproxy's fronts for the bot;
  - the `nekovpn-de` account and its sshd `Match`;
  - `nekovpn-de-dnat`;
  - root's open-file limits.

## The healthcheck now sees it (IMPROVEMENT_PLAN G6)

- **The key.** `entry_front:silent`, critical, layer B; the bot pages it like any `entry_*` finding.
- **What it reads.** `collect_entry_front` in `scripts/protocol_healthcheck.py` reads the tails of `/var/log/haproxy.log.1` and `/var/log/haproxy.log`. It counts the connections from outside to `xray_in` (:8443) over the last 120 min: those whose server sent bytes back, and those that got none.
  - Loopback, private and link-local clients are not counted: the bot, the probes, the server-first front and docker.
  - A line counts only with rsyslog's RFC 3339 stamp.
- **When it pages.** At 15 or more empty connections, with fewer than 5 % of all of them carrying data.
- **The numbers it was set by.**
  - Normal days: thousands with data and one or two empty.
  - 15.12, 10:00–12:00 UTC: 1 with data, 129 empty.
  - The night hours after: 6–29 empty an hour. Hence a window of 120 min rather than 60.
- **Checked on entry's live log on 2026-12-19.** 1 with data and 244 empty over the last 120 min, and up to 1,369 at midnight: it pages.
- **When it cannot look:**
  - no log could be read;
  - no line of it had a stamp the reader understands.

  The key is then reported unjudged, and the bot keeps it as it was.
- **On entry.** The timer runs a root-owned copy of the script. Re-run `scripts/install_protocol_healthcheck.sh` on entry after the deploy.

**A look from Russia (G6, the check point outside our servers).** Beside the layers, the healthcheck can ask Globalping's probes in Russia for an HTTPS HEAD to each target, as a user's phone would.
- **Off by default:** it runs only with `RU_REACH_TARGETS` in the bot's `.env`, comma-separated `host:port[/path]`, at most three. Every run sends those names to Globalping, a third party.
- **The finding:** `entry_ru:<host>:<port>`, critical, when two thirds or more of 4+ finished probes (6 asked) timed out before TLS finished.
- **What counts as an answer:** any HTTP status below 500. A TLS alert, a refused connection or a slow first byte count as neither an answer nor a block.
- **5xx is a finding of its own** (2026-12-24): the mirror's address is Cloudflare's, and it answers 52x with nobody behind it, or passes on the 502 of exit's Caddy when the bot is away. Until then that read as "it opens from Russia". The same key, the same two thirds, another text: the address answers, with an error.
- **Not looked:** Globalping never taking the measurement, a measurement unfinished after 60 s, or fewer than 4 probes.
- **Retries.** Entry's own connections out are filtered too. On 2026-12-19 about one in three to Globalping's API hung in the TLS handshake, and the first run on prod lost radar's measurement to one failed poll. A failed request (8 s) is now tried again until the wait runs out; the measurement goes on meanwhile.
- **The measured case:** on 2026-12-17 and 12-19, 12 of 12 Russian probes timed out to `radar.nekoweather.xyz:8443`, while DE (`212.60.153.208:443`) answered 12 of 12.
- **Rate:** one run every 15 min with two targets is 48 probe results an hour. Globalping allows 250 an hour without a token.

## Lessons

- An address of entry lasts weeks. Keep the next one ready (G4): a second address or host before it is needed, with the names and the tunnels changed by one script each.
- The signal that saw it was the users' own connections (`inbound_drop`, §48). A probe from inside entry cannot see this filter (G6).

**Tests:**
- `tests/unit/test_install_revssh_sh.py` covers:
  - the forwards and that no unit names entry's address;
  - one file for the address, and the pin kept across a new one;
  - only an address, host name, key line or path reaches the config;
  - `ssh -G` reading the written config;
  - a tunnel that does not stay up.
- `tests/unit/test_sf_proxycommand.py`: nothing reaches the server before its line; the line goes to ssh whole; a half-close.
- `tests/unit/test_cf_dns.py`: `set` changes the address only; the token never reaches the output.
- `tests/unit/test_entry_new_address_runbook.py`: the runbook names what exists, and its ports are the units' forwards.
- `tests/integration/test_entry_front_silent.py` covers `entry_front:silent`:
  - the reader and the collector over logs in entry's shape;
  - the threshold and the morning of 15.12;
  - the wiring into the report;
  - the bot side: it reaches Telegram, and is kept while entry could not look.
- `tests/integration/test_ru_reach.py` covers `entry_ru:*`:
  - the setting parsed strictly;
  - the API's shapes: answered, blocked, neither;
  - a measurement as a user would ask, polled to its end, given up after the wait;
  - the two-thirds threshold;
  - the bot side.
