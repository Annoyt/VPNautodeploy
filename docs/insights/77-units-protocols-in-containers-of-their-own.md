# §77. Units: each protocol in a container of its own, its users from the bot (2026-12-03)

**Why.** The owner's decision of 2026-11-19 (IMPROVEMENT_PLAN G): leave the 3x-ui panel. A protocol should be a unit that the code runs, rebuilds and moves on its own, with parameters that change after the censor's probes. On 2026-12-03 the owner asked three things before starting: will it fit on our servers, can user parameters change quickly on what we have, and can the change be asynchronous, since it is unknown whether the censor would follow users from one protocol to the next. He chose containers.

## Measured on 2026-12-03

**Prod, read-only**, 2026-12-02 22:00 UTC (night). Real memory = anon + swap. File pages are the binary's, and the kernel drops them under pressure.

| on exit (929 MB) | real memory |
|---|---|
| the panel, `x-ui` | ~220 MB |
| the panel's xray, every protocol | ~42 MB |
| `xhr-exit`, a unit already | ~7 MB |
| hysteria, two | 5 MB and 13 MB |
| `containerd-shim`, per container | 5–6 MB |
| MemAvailable | 203 MB |

- Without the panel, exit gets about 200 MB back. The units together cost what the one xray costs now: the connections are the same, ~100 KB per active one.
- Entry has 893 MB available. Its PSI io reads ~99%, but that is one `hermes-gateway_` thread in D state on a futex; the disk is idle.

**Stand**, the same image as exit: `ghcr.io/xtls/xray-core:26.6.22@sha256:7ec1ff2e…`.
- A user added or removed through the API: 10–11 ms, no restart. Works for VLESS, and for SS-2022 if the inbound had one client at start (with none it is single-user: "proxy is not a UserManager"). The new user gets through at once.
- A new inbound on another port: 11 ms. Rebuilding an inbound with new short ids (`rmi` + `adi`, the same tag): 23 ms.
- `rmu` and `rmi` never cut a session already open. A download through the rebuilt inbound finished whole. Only a restart cuts live sessions; the panel does not cut them either.
- A unit restart: 0.6 s to the first good request. A recreate (rm + run): 0.7 s. Only that unit's sessions drop: a download through the next unit, and through another inbound of the same xray, went on.
- Memory: ~100 KB per active Reality+Vision connection (300 of them: +29 MB); 10 000 users: +10 MB. GOMEMLIMIT did not lower the peak.
- `statsonlineiplist -all` gives each online user's addresses and lastSeen in one call. `statsUserOnline` has to be on.
- The panel is not slow for users either. In its log, 8 changes in 7 days went through the core API with no restart.
- **The client side is the slow part.** NekoVPN and FlClash pick up a new server through the emergency channel in ~10 min. The profile itself is refetched every 6 h (NekoVPN) or 24 h (FlClash), and Karing and Hiddify refetch on their own schedule. So the old parameters must keep working until the slow clients move (G2's overlap). An extra inbound costs nothing.

**Asynchronous change.** On 2026-11-19 everyone moved to the new entry address at once, by a broadcast. Two weeks later the address works: 4 users online at night on 2026-12-02.
- So far nothing shows the censor following users. The cheap guard against it is the one Tor uses against bridge enumeration: "zig-zag" (Dingledine, "Ten ways to discover Tor bridges", 2011, item 10).
- **Split the addresses into cells.** Following one cell's users finds only that cell's reserve. That means groups of users with parameters and a reserve of their own.
- **Move each user at a random moment** of a window.
- **Keep demo users apart from payers.** Anyone can take a demo, the censor included.
- **The loudest trace today is the client, not the switch.** Every Clash client checks every server of its cascade every 180 s (`_CLASH_GROUP_INTERVAL`), and every 600 s the telemetry providers and the emergency channel. Watching one subscriber for three minutes shows all our entries.

## The agent

`scripts/unit_agent.py` (stdlib only) runs on exit as root: `nekovpn-unit-agent.timer`, every minute. Install with `scripts/install_unit_agent.sh`; the steps are in `docs/runbooks/unit_agent.md`.

**A unit** is one xray in its own container, with one inbound (VLESS + Reality, Vision flow, for now). How it runs:
- pinned by digest;
- as the image's user 65532, read-only, `--cap-drop ALL`, a memory cap;
- published on `127.0.0.1:<port>`, where a tunnel lands, or on docker's bridge, where the front lands (`new-unit --publish 172.17.0.1`, §81). Never on a public address: a unit answers a plain ClientHello, and the filter reads those;
- the kernel's buffers of a connection capped at 512 KB, in the container's own network namespace (`SYSCTLS`, §81);
- its API only on the container's own loopback, and its port blocked for users by a routing rule, like the private ranges.

**The spec**, `/etc/nekovpn-units/units.json` (0600), holds each unit's port, dest, server names, short ids, image and memory, and the Reality key pair. The private key stays there; the bot only sees the public half. `nekovpn-unit-agent new-unit` makes a unit with fresh keys, `remove-unit` takes one away.

**A sync, unit by unit:**
1. If the container runs, read and reset its traffic counters (`statsquery -reset`) into the spool.
2. Ask the bot for the users: `GET /api/units/users?unit=<name>…`, the reporters' token over the pinned hop (§53).
3. If users changed: `adu`/`rmu` through the API, check the result with `inbounduser`, and write the config the next start reads. No restart, nobody else cut.
4. If the spec changed (the static hash in the container's label covers the config without users, plus the image, memory, address and sysctls): recreate.
   - xray checks the new config first (`run -test`).
   - The previous config and the previous run parameters (`<unit>.run.json`) are kept.
   - A container that does not stay up is replaced by the previous one, previous port included.
   - The failed spec is not tried again for 30 min. Users still go live meanwhile; the file on disk keeps the config that runs, and the unit reports `spec-failed`.
5. Read who is online (`statsonlineiplist -all`) and post the report: `POST /api/units/report`.
   - The report carries units, online addresses, and traffic batches with ids.
   - A batch leaves the spool when the bot acknowledges it. The bot counts each batch once, by its id.
   - A report is at most ~400 KB; the rest waits for the next run.

**Rules:**
- No answer from the bot, or no list for a unit: users stay as they are.
- An empty list never empties a unit that has users; `UNIT_ALLOW_EMPTY=1` lets it.
- A container whose spec is gone is reported `orphan` and left alone.
- Users are named in xray by the SSH exit's label (`ssh_exit.username_for`): no uuid, chat id or address leaves for the bot.

## The bot

`bot/services/units.py`; the routes are in `bot/core/web_server.py`.
- **`GET /api/units/users`.** Users per unit. Step 1 is the testers in `app_settings.unit_testers` who hold a key. A read error answers 503, never an empty list.
- **`POST /api/units/report`.** Stores into:
  - `unit_status`: per node and unit;
  - `unit_traffic`: per UTC day, unit and user;
  - `unit_presence`: the addresses of who is online now;
  - `unit_report_batches`: the batch ids, kept 14 days.
- **`GET /api/admin/units`.** The dashboard's view: no uuid, label or address.

- **What does not fit is not refused.** A 400 would stall the agent's spool for good, so the bot answers 400 only for a broken shape: not an object, a bad node, a block that is not a list, a batch with a bad id, ts or rows.
  - Batches past 1440 in one report are not acknowledged and come again.
  - A batch over 5000 rows is neither stored nor acknowledged.
  - A bad row is skipped and counted in `skipped`.
- **A report is stored in one transaction.** A batch seen before is acknowledged again, not added.
- **A label resolves to the chat_id of the keyed user whose uuid hashes to it.** Where two rows share a uuid (prod's users table has no UNIQUE on it), the one whose status holds a key wins.

Unit traffic is recorded but not counted in the quota yet. Since 2026-12-24 users see it in their figures, and the admins see who came through a unit (§81).

## Not yet

1. **A path for the testers.** A tunnel of its own exit → entry for units, so the users' tunnel is never restarted for them; a route on entry; the unit's server in the testers' profile.
2. **Moving the panel's protocols one by one.** The quota moves into the bot (unit traffic in it); the panel is stopped, not deleted.
3. **Groups and access versions (G2) and the switch after probes (G3).**
   - The agent makes the candidate: another port, short id or dest is a new spec.
   - The bot hands it out to a group over a window.
4. **limitIp from the units' online addresses.** Exit sees the user's own address only behind a PROXY header (Reality); for stls and hy2 it sees the tunnel.

## Tests

- `tests/unit/test_unit_agent.py`. A fake docker CLI keeps containers, users and counters the way xray's API does. 22 mutants killed, the bugs found on the stand among them:
  - a rollback started with the new spec's port;
  - the file on disk held the failed spec while it waited for its retry;
  - the lock lived as long as main()'s frame.
- `tests/integration/test_unit_agent_stand.py` (`requires_docker`): real docker and the pinned image, from `new-unit` to `remove-unit`.
- `tests/unit/test_install_unit_agent_sh.py`: the installer.
- `tests/integration/test_units_api.py`: the bot's routes, 78 tests, 14 mutants killed.
- `tests/integration/test_units_contract.py`: the agent's own `sync` against the bot's real routes and a real sqlite. It catches a drift on either side: another label, a batch counted twice, a field renamed, a timestamp in milliseconds (4 mutants killed).
