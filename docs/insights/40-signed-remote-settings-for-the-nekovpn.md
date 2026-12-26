# §40. Signed remote settings for the NekoVPN app (2026-10-25, client plan E14)

`GET /neko/settings` serves `bot/neko/settings.json` byte for byte (`public, max-age=300`, 404 when the file is missing). The file is signed OFFLINE: the Ed25519 key is `~/.config/nekovpn-signing/neko-settings-ed25519.pem` on the dev machine, next to the APK key, and never on a server. Neither a mirror, a CDN edge nor this server can forge settings. The app accepts only a document signed with the public key it was built with (`scripts/neko_settings.py` `PUBLIC_KEY` = client `nekoSettingsPublicKey`), and only with a bigger `version`.

- **Edit, sign, publish:**
  1. Edit `bot/neko/settings.source.json`.
  2. Run `python3 scripts/neko_settings.py sign`. It validates, sets `version` = signed version + 1 and `signed_at`, and writes `settings.json` as `{kid, doc: base64(compact sorted JSON), sig}`.
  3. Run `python3 scripts/neko_settings.py verify`.
  4. Commit and deploy (`scripts/deploy_to_entry.sh`).

  `test_is_the_source_signed` fails while source and signed file differ.
- **Fields (schema 1):**
  - `endpoints`: 1–10 https origins.
    - The app asks each one in order for `/neko/settings`. SOS reports go to them in order too (§41).
    - Network diagnostics (§67) use only the first one, and only through the VPN: the `ours` probe and the upload.
    - Since v3 (2026-12-01) the list is exit's domain `autonekovpn.duckdns.org:9443`, then the users' address on entry `radar.nekoweather.xyz:8443` (§60), then the CF mirror `sub.nekoweather.xyz:2096`.
    - **Keep exit's domain first.** The Clash profile sends entry's address DIRECT, and since 2026-12-25 the mirror too when no server answers (§85). Diagnostics sent there would see a working channel with the tunnel down, and entry's nginx would log the phone's own address. Through exit, entry's address is closed anyway (§62). For the same reason exit's domain stays out of `SUB_PUBLIC_URL` and `SUB_MIRROR_URLS`, and the first is never left empty on prod (it then falls back to `WEBAPP_URL`, exit's domain): the profile opens the hosts named there past a dead tunnel.
    - `test_the_users_address_is_named_but_not_first` checks the order.
  - `min_version`: `x.y.z-neko.n` or null; below it the app asks the user to update.
  - `message`: `{id, ru, en?, url?}` or null; shown once per `id`, so give every new message a new id.
  - `flags`: bool / number / string values that later features read. `flags.netstat` must be a bool: `false` stops the app's network diagnostics (NEKO6 D2); no key means on.
  - `bypass_apps` (NEKO6 D1, optional; older apps skip it): Android package names the app sends past the VPN, each `^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$`, none twice, at most 300.
    - Since v2 (2026-11-20): the white-list services, research in `docs/data/whitelist_ru_services.json`.
    - Since v4 (2026-12-01): also every app of the smartphone preinstall lists 2021–2027, on the owner's word of 25.11. The lists are in `docs/data/preinstall_ru_apps.json`, one decree a year. A new decree is added there first: `test_every_preinstall_app_stays_out_of_the_vpn` names the packages the list lacks.
  - `mail` (NEKO6 D1, optional): the service mailbox for the app's `mailto:` links, or null. Only letters, digits and `._+-` before the `@`: nothing that ends the address or adds a header to the link.
- **Key loss or rotation** needs a client release carrying the new public key first, because apps trust only the key they carry. Back up the key offline with the APK key.
- **Tests:** `tests/integration/test_neko_settings.py`. It checks the committed file against the key and the source, the validation, a round trip and tampering, the version, and the endpoint. 12 mutants killed with a positional restore; `TestNeko6Fields` (the D1 fields, 2026-11-20) 12 more. `cryptography` is in requirements-dev.txt only, never in the image.
