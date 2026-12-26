# §41. The NekoVPN app's SOS button: POST /api/neko/sos/<token> (2026-10-25, client plan E16/E23)

The app posts what it measured. The bot reports it like `/sos` (§33): a `user_failure_reports` row with target `sos_app`, which DPIMonitor R5 counts like any report, and one post to TOPIC_SUPPORT headed `SOS #id · приложение NekoVPN`. The post carries the usual facts plus `app_report_lines`: app version, platform, network, VPN on/off, profile age, settings version, and up to 30 proxy delays. The agent kick is the /sos one.

- **Answer** (`SosService.handle_app_sos`, `no-store`): `{status: reported|repeat|no_key, lines, emergency, report_id?}`.
  - `lines` are the SOS letter's plain «вы» status lines (`status_lines(rich=False)`) without the /sos-only "(шаг 2)".
  - `emergency` is the FlClash emergency profile URL.
  - One report per user per 10 min (`sos_app` row = limiter); a repeat still gets `lines` and `emergency`.
- **Gates:** the /sub token (404 / 410), a body of at most 16 KB checked before parsing (413 by Content-Length or by the read itself), JSON (400). Only known report fields are read, each cut short and HTML-escaped, because the body comes from the user's device.
- **Where the app sends it** (20 s per address):
  - **Up to 0.9.2-neko.6.** The app sends a report only for a profile on one of the signed settings' endpoints (§40), and posts to those endpoints in order.
    - Until settings v3 they named only exit's two addresses. Subscriptions issued on entry since 2026-11-18 (§60) got «no subscription», and no report arrived.
    - Settings v3 (2026-12-01) add entry's address, so these apps accept such profiles again. The first try still goes to exit's domain, which has been closed from Russia since 2026-11-18 (§59).
  - **From client PR #32 on.** A profile also counts on its own address once the bot named its plan (`nekovpn-plan`, §46), the rule network diagnostics use.
    - The report goes to the profile's own address first, then the mirrors its last answer named (`nekovpn-mirrors`, §39), then the settings endpoints, each origin once.
    - A link issued on entry tries `radar:8443` first, which needs neither exit nor the tunnel, then the CF mirror. A link issued since 2026-12-23 (§81) names the mirror, and the order is the other way round.
    - With the VPN on, the report goes through the core. With every server dead both addresses open past the tunnel (§85; `docs/flows/06-subscription-serving.md`, part 5). The DNS change of 2026-12-24 had closed that way, unless the core knew entry's address from before; fixed on 2026-12-25.
- **`t.me/<bot>?start=sos`** (`/start sos`) runs `/sos`. The app offers this link when it reached no origin.
- **Tests:** `tests/integration/test_neko_app_sos.py` (real sqlite); 16 mutants killed with a positional restore.
