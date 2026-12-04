# §78. A manual pick keeps a way out: each server in VPN is «server → Cascade» (2026-12-04)

**Why.** On 2026-12-04 hy2 refused every new handshake from 10:47 to 14:01 UTC: acme.sh wrote an old certificate over radar's. nia's NekoVPN stayed on hy2 the whole time, though her Cascade had stls first and stls was up. Exit's logs show why (read-only, 2026-12-04):
- **No traffic on stls.** Her stls connections that day were checks only (our /probe, gstatic), 0 real ones, before the outage and during it. Her traffic had gone through hy2.
- **Cascade was never in use.** It checked nothing through stls: a group is checked only while it is in use. The owner's phone, on Cascade, shows 54 real connections and 8 Cascade checks through stls in an hour.
- **Nothing reached her for three hours.** hy2 had no session from 10:46 to 14:01.

So hy2 itself was picked in the select group VPN. A select group never falls over. FlClash, and NekoVPN after it, keep a pick (`selectedMap`) across restarts and profile updates, so the pick held a dead server. The profile could not even reach the app: profile, emergency channel and /probe all go through radar, which had the wrong certificate.

## What the profile gives now

`build_clash_config`, `_clash_manual_picks`:
- **VPN is a select:** Cascade (still the default), Auto, then one group per server named `<server> → Cascade`. The name is the server's without the `<user>-` prefix all of a profile's servers share: `hy2 → Cascade`, `stls-sf → Cascade`, `de → Cascade`.
- **Each pick is a fallback group:** the server, then Cascade, checked like Cascade (gstatic, 180 s). The server picked by hand serves while it answers; when it does not, Cascade takes the traffic.
- **No bare server in VPN, and no channel copies** (`use`). A copy picked by hand would be a bare server again. The copies stay in Cascade, Auto and Calls.
- **An old pick does not stick.** The names are new, so a pick an older profile left (`u1-hy2`) names nothing in VPN, and mihomo refuses it (400). The app then runs VPN's default, Cascade. nia's pick, and anyone else's, goes at their next profile download: NekoVPN every 6 h, FlClash daily.

## Checked on a real core

`tests/integration/test_clash_manual_pick_stand.py`, `requires_docker`, mihomo v1.19.33. The groups are the builder's own; the servers are stand-ins, a dead HTTP proxy and mihomo's `direct`.
- `hy2 → Cascade` with hy2 dead serves the page through Cascade, on stls.
- A bare `u1-hy2` is refused by VPN.
- The old shape (a bare dead server in a select) serves nothing.
- A live server picked by hand is used.

## Not covered

- **The sing-box profile (Karing, Hiddify).** sing-box has no fallback group, so its selector still offers bare servers. Hiddify drops selectors anyway. iPhones are on Clash Mi (§69), which gets this profile.
- **NekoVPN's simple mode** (`nekoSelectionOf` in the client) counts any automatic group as «Авто», so it shows a pick as «Авто». The client's part is to show a pick as a pick and report the mode (Cascade, Auto or a pick) in its telemetry; it needs a client release.

Tests:
- `tests/integration/test_clash_channels.py` (`TestCascadeGroup`, `TestProviders`, `TestProfileDemotions`), `test_clash_profile.py`, `test_server_first_profile.py`.
- The stand above.
- 5 mutants killed: the bare servers back, a pick with nothing behind it, a pick behind Auto, the picks undefined, the user prefix kept.
