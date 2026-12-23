# §40. Signed remote settings for the NekoVPN app (2026-10-25, client plan E14)

`GET /neko/settings` serves `bot/neko/settings.json` byte for byte (`public, max-age=300`, 404 when the file is missing). The file is signed OFFLINE: the Ed25519 key is `~/.config/nekovpn-signing/neko-settings-ed25519.pem` on the dev machine, next to the APK key, and never on a server. Neither a mirror, a CDN edge nor this server can forge settings. The app accepts only a document signed with the public key it was built with (`scripts/neko_settings.py` `PUBLIC_KEY` = client `nekoSettingsPublicKey`), and only with a bigger `version`.

- **Edit, sign, publish:**
  1. Edit `bot/neko/settings.source.json`.
  2. Run `python3 scripts/neko_settings.py sign`. It validates, sets `version` = signed version + 1 and `signed_at`, and writes `settings.json` as `{kid, doc: base64(compact sorted JSON), sig}`.
  3. Run `python3 scripts/neko_settings.py verify`.
  4. Commit, merge and deploy (`scripts/deploy_to_entry.sh`).
  5. Run `python3 scripts/neko_settings.py check`: what each address in the file serves now, `FAIL` for a dead one or another version.

  `test_is_the_source_signed` fails while source and signed file differ.
  **A merge to main already publishes the file**: the `copies` below are this repo's main on GitHub. An app that reads them takes the new version before the deploy.
- **Fields (schema 1):**
  - `endpoints`: 1–10 https origins.
    - The app asks each one in order for `/neko/settings`. SOS reports go to them in order too (§41).
    - Network diagnostics (§67) use only the first one, and only through the VPN: the `ours` probe and the upload.
    - Since v3 (2026-12-01) the list is exit's domain `autonekovpn.duckdns.org:9443`, then the users' address on entry `radar.nekoweather.xyz:8443` (§60), then the CF mirror `sub.nekoweather.xyz:2096`.
    - **Keep exit's domain first.** The Clash profile sends entry's address DIRECT (`GEOIP,RU,DIRECT`; current geodata puts 157.22.231.40 in RU). Diagnostics sent there would see a working channel with the tunnel down, and entry's nginx would log the phone's own address. Through exit, entry's address is closed anyway (§62).
    - `test_the_users_address_is_named_but_not_first` checks the order.
  - `min_version`: `x.y.z-neko.n` or null; below it the app asks the user to update.
  - `message`: `{id, ru, en?, url?}` or null; shown once per `id`, so give every new message a new id.
  - `flags`: bool / number / string values that later features read. `flags.netstat` must be a bool: `false` stops the app's network diagnostics (NEKO6 D2); no key means on.
  - `bypass_apps` (NEKO6 D1, optional; older apps skip it): Android package names the app sends past the VPN, each `^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$`, none twice, at most 300.
    - Since v2 (2026-11-20): the white-list services, research in `docs/data/whitelist_ru_services.json`.
    - Since v4 (2026-12-01): also every app of the smartphone preinstall lists 2021–2027, on the owner's word of 25.11. The lists are in `docs/data/preinstall_ru_apps.json`, one decree a year. A new decree is added there first: `test_every_preinstall_app_stays_out_of_the_vpn` names the packages the list lacks.
  - `mail` (NEKO6 D1, optional): the service mailbox for the app's `mailto:` links, or null. Only letters, digits and `._+-` before the `@`: nothing that ends the address or adds a header to the link.
  - The address book (since v5, 2026-12-23; optional, and apps up to 0.9.5-neko.2 skip it): where the app turns when our own addresses are out of reach.
    - `copies`: 1–5 whole https addresses of this signed file outside our servers. Today they are GitHub raw and jsDelivr, both serving this public repo's main. **They die if the repo becomes private or the file moves**; `test_the_copies_are_this_file_on_main` checks the path only.
    - `sub_origins`: 1–5 https origins that serve `/sub/<token>`, for a profile whose own address and mirrors do not answer. The CF mirror comes first: entry's address is filtered from Russia (§80).
    - `hosts`: `{"radar.nekoweather.xyz": {"ips": [...], "until": "YYYY-MM-DD"}}`, 1–4 public IPv4 addresses, for that name only. `sign` wants `until` within 90 days.
      - **They are spares.** The app asks DNS first and dials these only when that got it nowhere. mihomo's `hosts:` answers before DNS, so the app must not put them there as they are: after a move of entry, which is one DNS record, it would stay on the dead address.
      - There are none yet: entry's address is the one being filtered. Add the new one after the move (`docs/runbooks/entry_new_address.md`, step 5).
- **Key loss or rotation** needs a client release carrying the new public key first, because apps trust only the key they carry. Back up the key offline with the APK key.
- **Tests:** `tests/integration/test_neko_settings.py`. It checks the committed file against the key and the source, the validation, a round trip and tampering, the version, and the endpoint. 12 mutants killed with a positional restore; `TestNeko6Fields` (the D1 fields, 2026-11-20) 12 more. `cryptography` is in requirements-dev.txt only, never in the image.
