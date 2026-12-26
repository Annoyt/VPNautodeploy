# AGENTS.md — VPN Bot

> Agent-focused guidance. For project overview, see `docs/PROJECT.md`.
> Operational insights §1–§87, §89–§91: index at the end of this file, text in `docs/insights/`.

---

## Project Overview

Python Telegram bot for VPN service management. Supports forum-group mode (structured topics) and PM-only mode.

**Current test status (2026-09-06):**
```bash
python3 -m pytest tests/ -q      # 2591 passed (unit + integration; e2e excluded via norecursedirs)
python3 -m pytest tests/e2e -q   # 6 passed — Playwright browser smoke, SEPARATE stage
                                 # (playwright's sync API poisons pytest-asyncio if mixed)
```
Four test levels (unit+mutmut / real-sqlite integration / Playwright E2E /
deploy sha-smoke) — see §27 ([docs/insights/27-dashboard-hardening-test-strategy-2026-08.md](docs/insights/27-dashboard-hardening-test-strategy-2026-08.md)) for what each catches.
E2E deps: `pip install -r requirements-dev.txt && playwright install chromium`.

---

## Architecture

```
bot/
├── config/              # Settings, constants, messages
├── core/
│   ├── database.py      # Legacy Database facade → repositories
│   ├── state_machine.py # StateMachine (sync only)
│   ├── cluster/         # Multi-node cluster code (election, routing, sync API)
│   └── repositories/    # Repository layer (User, Ticket, Node, MessageMap + async adapters)
├── handlers/
│   ├── callbacks/       # Modular callback handlers (sync only)
│   ├── admin/           # Admin command handlers (base, users, broadcast, stats)
│   ├── commands.py      # User commands
│   ├── messages.py      # Message forwarding / support
│   └── base.py          # Base handler
├── services/
│   ├── xui_service.py   # Unified X-UI service (HTTP API + DB fallback)
│   ├── vpn.py           # VLESS key generation
│   ├── notifications.py # Notification service (sync)
│   └── node_cluster.py  # Cluster coordination manager
└── utils/               # Helpers, validators, metrics, callback_router
```

**Removed (legacy async stack):**
- `database_async.py`, `bot_aiogram.py`, `main_async.py` — deleted
- `handlers/callbacks/*_async.py` — deleted
- `services/notifications_async.py` — deleted
- `AsyncStateMachine` — removed from `state_machine.py`

---

## Key Patterns & Constraints

### 1. Legacy Deprecation Policy

The `Database` class in `bot/core/database.py` is a **backward-compatibility facade**. All direct DB access methods emit `DeprecationWarning` and delegate to repositories:

```python
# Legacy (deprecated, emits warning)
self.db.get_user(chat_id)

# Correct way
from bot.core.repositories.user import UserRepository
repo = UserRepository(self.db.db_path)
repo.get_by_id(chat_id)
```

**DO NOT refactor all handlers at once** — many unit tests mock `self.db.get_user()`. Change handler + its tests together.

### 2. X-UI Service Sync Wrappers

`XUIService._run_sync()` uses `ThreadPoolExecutor` + `asyncio.run()` fallback. Never call `loop.run_until_complete()` from async handlers.

### 3. DB Schema Changes

If you modify `database.py` `init_db()` schema, also update:
- `tests/integration/test_migration.py`
- `tests/unit/test_database.py`

### 4. Rate Limiting & IDOR

`DemoRequestHandler` implements 60-second rate limiting via `_demo_request_times` dict. Clear it in tests:
```python
from bot.handlers.callbacks.user import DemoRequestHandler
DemoRequestHandler._demo_request_times.clear()
```

All user-facing callbacks enforce **IDOR protection** — users can only act on their own `chat_id` unless admin.

### 5. Saving a user writes that user's row and nothing else (2026-11-15)

`UserRepository.save()` (also `db.save_user` and the async adapter) updates the user's row in place, or inserts it when there is none. Until 2026-11-15 it was an `INSERT OR REPLACE`, which had two effects:
- In the repo's schema `users.uuid` and `users.email` are UNIQUE, so a save carrying a uuid or panel email that another row held deleted that row silently, with its status, paid-until date and contact email. This hit tests and any database built from the repo's schema.
- Every save reset the columns it does not write to their defaults. On prod that zeroed `traffic_up` / `traffic_down` until the next mirror run; nothing reads them today.

**Prod's users table is older than the repo's schema** (read-only check, 2026-11-15, 160 rows):
- its only unique index is the chat_id primary key: uuid and email are not UNIQUE there, so a shared uuid is stored twice rather than deleting anyone;
- no two rows share one today: 87 rows hold a uuid and 87 an email, none twice, none in another case or with spaces (a second read-only count, same day);
- it has `traffic_up` / `traffic_down` (`DEFAULT 0`), which the repo's `CREATE TABLE` lacks, and no `xui_synced`;
- it has no NOT NULL column and no `''` uuid or email.

Code that needs one row per uuid must not count on the constraint: prod does not have it. A `CREATE UNIQUE INDEX` on either column would succeed there today. Adding one is a schema change on prod and the owner's call, and only with the 2026-11-15 `save()` deployed: under the old REPLACE the index would bring the silent deletion to prod.

Now:
- **A clash is refused where the schema has the constraint.** `save()` returns False and writes nothing. The log names the column and the user who holds it, never the value: the uuid is the user's key. To move a key to another user, clear it on the old row first. No code does that today.
- **`''` is stored as NULL** for uuid and email. Two empty strings clash; two NULLs do not.
- **A user without a chat_id (None or `''`) is refused.** Such a row belongs to nobody (the §27 zombie), and with a NULL every save added another.
- **A NULL for a NOT NULL column with a default** is written as that default, as REPLACE did. The repo's schema has no such column; prod's older table may.
- **Columns `save()` does not list keep their values.** `SAVE_COLUMNS` in `bot/core/repositories/user.py` is the one list, each value read from the user's attribute of the same name; a column missing from it is never written by a save.

Tests: `tests/integration/test_user_save.py` (real sqlite: the repo's schema, prod's table as read, and other older shapes built by hand).

### 6. Every process is drawn in docs/flows; a flow change starts there (2026-12-01)

The owner's rule: the process diagrams are what we orient by, and future flow changes are proposed by redrawing them.

- **Where.** `docs/flows/NN-*.md`, one file per process (index: `docs/flows/README.md`). Each file has mermaid diagrams, «Шаги и код» (`file` · `symbol` per step), «Как проверено» (tests per step) and «Пробелы в тестах».
- **Order of work.**
  1. Propose the change as an edit of the diagram and its tables; screens also on the ui-board.
  2. The owner looks at the diagram.
  3. Code, tests and the diagram change in one PR.
- **The check.** `tests/unit/test_flow_docs.py` fails when a diagram names code or a test that does not exist, a step of the tables is not drawn, or a node of a flowchart has no row in «Шаги и код». Whether mermaid can draw it: mermaid-cli (README there).

---

## Testing Guidelines

```bash
# Full suite
PYTHONPATH=$(pwd) pytest -q

# Specific file
PYTHONPATH=$(pwd) pytest tests/unit/test_vpn.py -v
```

**CI** (`.github/workflows/ci.yml`; every PR into `main` and push to `main`, Python 3.11): job `tests` runs
`pytest tests/ -m "not requires_docker and not requires_network"`, job `e2e` runs `pytest tests/e2e` on headless
Chromium with `E2E_REQUIRE_BROWSER=1` (a missing browser fails instead of skipping). The suite must pass in a clean
venv with no network: mark live-stack/internet tests `requires_docker`/`requires_network` (pytest.ini), bind test
servers to port 0, put test-only imports in requirements-dev.txt (GeoIP is stubbed for every test in tests/conftest.py).

**An e2e test waits for the value it asserts** (`tests/e2e`). A dashboard action writes the user in more than one
save (the status, then the quota of a paid grant or the reject count), and a test that waited for the status and
asserted another column read the row between the two (CI, 2026-12-19).
`E2EStack.wait_user(chat_id, status=…, quota_gb=…)` polls until every named column holds and names the late one.
Each test also starts with its own admin rate-limit budget (60 requests a minute per admin, one limiter for the
process, and the whole stage signs in as one admin; §82), and its pages are closed when it ends, failed or not: two
pages left open by failed tests spent the budget of a third.

Some tests suppress expected `DeprecationWarning` from the legacy Database facade:
```python
pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)
```

Files with this mark: `test_database.py`, `test_security.py`, `test_state_machine.py`, `test_handlers.py`, `test_full_flow.py`, `test_migration.py`, `test_code_review_fixes.py`

**A test that prints or compares a time of day pins the clock.** The /cascade and /lockdown cards print `HH:MM UTC`
for today and `DD.MM HH:MM UTC` for any other day, so three tests that counted "30 minutes ago" from the real clock
failed in the first minutes of every UTC day (found 2026-12-19). The `clock` fixture in
`tests/unit/test_admin_cascade_cmd.py` is the pattern: the module under test gets a `datetime` whose `utcnow()` is
fixed, the test counts its own times from the same moment, and one test puts that moment just after midnight.

---

## Common Pitfalls

1. **Do not change `StateMachine` to use `UserRepository`** without updating all tests that mock `db.get_user` / `db.update_status`.
2. **XUI_DB_PATH must match the Docker volume** used by the `3x-ui` container. Current correct path: `/var/lib/docker/volumes/vpn-bot_3xui-data/_data/x-ui.db`.
3. **Always run `validate_db_path_sync()` before DB operations** to detect path mismatches early.
4. **Any edit of a client in exit's panel drops that client from stls** while the panel shows the key on. After an edit check the running xray (`nekovpn-user-sync status` on exit), not the panel. Delete clients through the bot: the panel's own page leaves them in the running xray on all their inbounds but the last (§87).
5. **A network call in a scheduler job needs a time limit of its own.** A job that never returns is skipped from then on (`maximum number of running instances reached`), and nothing but the log says so: from 2026-12-15 the mail job ran only in the first minutes after each start of the bot (§89).
6. **`imaplib` and `smtplib` take any certificate unless they are given a context.** Pass `ssl.create_default_context()`: without it the password goes to whoever answered. `urllib`, `http.client`, `requests` and aiohttp check by themselves (§91).

---

## Files to Update Together

| If you change... | Also update... |
|------------------|----------------|
| `bot/core/state_machine.py` | `tests/unit/test_state_machine.py` |
| `bot/handlers/callbacks/user*.py` | Corresponding unit + integration callback tests |
| What the admin's request buttons and commands do: /approve and /reject (`bot/handlers/admin/users.py`), `RejectUserHandler` / `ResetApprovalHandler` / `MailRequestHandler` in `bot/handlers/callbacks/admin.py`, `reject_reason` in `bot/services/admin_notifications.py`, `address_owner` and the request card in `bot/services/mail_intake.py`, who may close a ticket (`CloseTicketHandler`, the /close check in `ForumHandler.handle`) | `tests/integration/test_admin_request_handlers.py` (real sqlite: the row a user is left with), `tests/unit/test_admin_users_handlers.py`, `tests/unit/test_mail_intake.py`; `docs/flows/05-request-handling-admin.md` (A14–A17, B4–B10, B15–B19, B24–B25) `12-email-channels.md` (B17, C9, C14, C15, C18, C19, C25–C28) and `08-support-tickets.md` (B2, B13, B25–B27); §76 |
| `bot/utils/user_label.py` (how an admin sees a user) | `userLabel` in `bot/webapp/app.js` (the same rule), `tests/integration/test_email_user_labels.py`, `TestEmailUsers` in `tests/e2e/test_dashboard_playwright.py` |
| `bot/services/xui_service.py` | `tests/integration/test_xui_service.py`, `tests/integration/test_code_review_fixes.py`; `_run_sync` (a sync call closes the panel session it opened, never another loop's): `tests/integration/test_panel_session_closed.py` |
| The monthly renewal: `_reset_demo_quota_sync`, `_reset_paid_quota_sync`, `_recheck_renewed_sync` in `bot/services/notifications.py`, `XUIService._renew_client_async` / `renewal_problems_sync` / `client_rows_sync`, the hold in `_send_quota_threshold_alerts`; its calendar and catch-up: `bot/services/monthly_renewal.py` (the demo expiry of a renewal and of a grant: `demo_key_expiry`, `demo_grant_expiry_ms`; `catch_up_due`), `_plan_monthly_catch_up` / `_catch_up_monthly_renewal_sync` / the `demo_quota_reset` job in `start_scheduler`, `scripts/demo_expiry.py` | `tests/integration/test_monthly_renew_race.py` (the panel turns clients off between the bot's calls), `tests/integration/test_demo_expiry.py` (the same panel on a fixed clock), `tests/integration/test_demo_first_grant.py` (a new key, a mail request, a lost key put back), `tests/unit/test_monthly_renewal.py`, `tests/unit/test_notifications_helpers.py`, `tests/integration/test_xui_client_field_preservation.py`; `docs/flows/10-traffic-accounting.md` (parts 1 and 2); §73, §74 |
| `bot/services/billing.py` | `tests/unit/test_billing.py`, `tests/integration/test_limit_ip.py`, `tests/integration/test_mykey_lost_key.py` (the key re-add uses its values); `extended_paid_until` and the subscriptions row: `tests/integration/test_paid_until_extension.py`, `tests/integration/test_expiry_reminder.py` (§75) |
| `bot/services/stars_payments.py` (one grant per Stars charge), `PaymentHandler._on_successful_payment` | `tests/integration/test_stars_charge_once.py`, `tests/unit/test_payments.py`; the `stars_payments` table stays in the backup, out of `BOT_DB_LEFT_OUT` in `scripts/service_backup.py` (a test checks it); §75 |
| The DE reserve's gate: `reserve_allowed` / `reserve_closed` / `sync_client` / `drop_client` / `sweep` / `_login` in `bot/services/fallback_node.py`, its callers in `bot/services/subscription.py`, `WebAppServer._schedule_fallback_provisioning`, `SosService.send_kit`, the hourly `NotificationService._sweep_fallback_node_sync` | `tests/integration/test_sub_fallback_provisioning.py` (`TestLapsedPayer`, `TestDemoTicket`, `TestSweep`, `TestSweepJob`, `TestWhatTheLogShows`), `tests/unit/test_fallback_node.py`; payers only, the rule of `ru_exit.is_eligible` (`TestReserveGate::test_the_rule_is_the_ru_zones` keeps them equal), so a demo user's ticket gets none; the sweep never removes a client whose uuid is not a bot user's; every sweep logs how it ended, a refused login only its status code; §75 |
| `bot/core/database.py` schema | `tests/integration/test_migration.py`, `tests/unit/test_database.py` |
| `bot/core/repositories/user.py` `save()` / `SAVE_COLUMNS` | `tests/integration/test_user_save.py`, `tests/unit/test_repositories_user.py` |
| `bot/services/netstat.py` (the D2 body, the `NekoToken` header, `netstat_events`), `handle_neko_netstat` in `bot/core/web_server.py`, `bot/utils/unlogged.py`, `bot/utils/request_body.py` | `tests/integration/test_neko_netstat.py`, `tests/integration/test_neko_app_sos.py` (the SOS report reads its body the same way); a change to D2 needs the app's sender (client plan C3) and `docs/NEKO6_PLAN.md`; a new table there needs `BOT_DB_LEFT_OUT` in `scripts/service_backup.py` (a test keeps them equal); §67 |
| Any step a `docs/flows/NN-*.md` diagram names (its «Шаги и код» table) | that diagram: the steps, the code and the tests; `tests/unit/test_flow_docs.py` checks the references (§72, Key Patterns 6) |
| The bot's screens: the key card (`build_key_delivery_message`), the welcome and the device row (`bot/utils/keyboards.py`), the menu (`notify_main_menu`, `bot/services/user_status.py`), the old «🆘 Не работает» picker, the «/» menu (`Bot.USER_COMMANDS`) | `tests/integration/test_bot_flow.py`, `tests/integration/test_clash_profile.py`, `tests/integration/test_ios_clash_mi.py`; the ui-board `bot-flow` when a screen changes; §72 |
| Where a message to the bot goes (`MessageHandler.handle` in `bot/handlers/messages.py`: any private message is a question for support since 2026-12-01), the ticket's first post (`notify_new_support_ticket`), the close (`ForumHandler.handle_close_ticket`), who can be banned (`STATE_TRANSITIONS`) | `TestSupportByMessage` in `tests/integration/test_bot_flow.py`, `tests/unit/test_forum_close_ticket.py`, `tests/unit/test_state_machine.py`; `docs/flows/08-support-tickets.md` and `01-status-lifecycle.md`; §72 |
| `/start app` (`CommandHandler._send_app_open`), `neko_client.open_page_url` / `open_button_label` | `tests/integration/test_start_app.py`, `tests/integration/test_neko_client.py`; the app's «Нужна подписка» link is `t.me/<bot>?start=app` (§67) |
| NekoVPN for Windows: `neko_client.pick_release` (`WINDOWS_SUFFIX`), `windows_redirect`, `WINDOWS_PATH`, `render_open_page`, `render_download_page`; the computer's steps in `connect_steps`; `windows_url` in `scripts/client_release_notify.py` | `tests/integration/test_neko_download.py`, `tests/integration/test_neko_client.py`, `tests/integration/test_clash_profile.py`, `tests/integration/test_client_release_notify.py`; the file's name comes from the client repo (`.github/workflows/neko-release.yaml`); a stable link stays under a path entry's nginx passes (§60); §84 |
| `docs/data/preinstall_ru_apps.json` (a new yearly preinstall decree) | `bypass_apps` in `bot/neko/settings.source.json`, then `scripts/neko_settings.py sign` (`test_every_preinstall_app_stays_out_of_the_vpn` keeps every package in); §40 |
| What an iPhone user reads: `clash_mi_text` in `bot/handlers/callbacks/user.py`, `neko_client.CLASH_MI_URL` / `clash_mi_link` / `clash_mi_button_label`, the key card's `connect_button_row` (§72), the iPhone branches of `bot/services/sos.py` and `bot/services/email_service.py` | `tests/integration/test_ios_clash_mi.py` (no other app for iPhone), `scripts/ios_clash_mi_notify.py` and `tests/integration/test_ios_clash_mi_notify.py`; §69 |
| `bot/models/vpn_node.py` | All cluster tests using `VPNNode` |
| `scripts/hermes_model_guard.py` (`GuardIO`, `parse_env_file`, `effective_bot_token`, `save_state`) | `scripts/hermes_release_notice.py` loads them from its own directory, `tests/unit/test_hermes_release_notice.py` |
| `bot/services/exit_reach.py` (the PROXY header's marker, `MARK_SRC`) | `WebAppServer._dpi_exit_rows` drops that source, `tests/integration/test_exit_reach.py` |
| `scripts/exit_dpi_reporter.py` (a reject's `origin`, the users' addresses), `WebAppServer._dpi_exit_rows` (`hsfail_users`, `user_ips_json`), the DPI handshake checks in `bot/services/alert_manager.py` | `tests/unit/test_exit_dpi_reporter.py`, `tests/integration/test_hsfail_users.py`, `skills/dpi-analysis/SKILL.md`; the reporter runs on exit, installed by hand (§66) |
| The healthcheck's certificates and fresh hy2 session in `scripts/protocol_healthcheck.py`: `collect_entry_tls`, `collect_hy2_fresh` / `fresh_config` / `FRESH_SH` / `parse_fresh_output`, the certificate helpers in `GUARD_HELPERS` (`hy_tls_facts`, `acme_installs`, `cert_file_facts`), `entry_tls_verdict`, `exit_tls_verdict`, `acme_verdict`, `entry_fresh_verdict` | `tests/unit/test_healthcheck_certs.py`, `tests/integration/test_healthcheck_certs.py` (real certificates and TLS, the layer-C script under fake systemctl: no secret comes back); a new layer-C fact needs its key in `parse_exit_json`, a new entry key starts with `entry_` (`_finding_layer` in `bot/services/alert_manager.py` reads it as layer B); `docs/flows/11-monitoring-dpi.md` (C4, C25, C26); re-run `install_protocol_healthcheck.sh` on entry after the script changes; §78 |
| Which alerts repeat and which close quietly: `repeat` in `check_protocol_probe_down`, the switched-off protocols in `check_inbound_drop`, `demotion_spans.switched_off_since`, a long incident's close (`INBOUND_DROP_AGED_DAYS`), the quiet set and its notes in `AlertManager.run_once` / `_closing` / `_mark_healthy` | `TestInboundDropSwitchedOff`, `TestInboundDropLongIncident`, `TestProtocolDownRepeats`, `TestQuietClose` in `tests/integration/test_alert_no_verdict.py`, `tests/unit/test_demotion_spans.py`; `docs/flows/11-monitoring-dpi.md` (A13, A22–A23, B7, F26–F29); §78 |
| `bot/services/tunnel_jam.py` (what counts as our tunnel's jam), `TUNNEL_KEYS` in `scripts/protocol_healthcheck.py`, R3's freeze in `bot/services/dpi_monitor.py` (`TUNNEL_JAM_COLLECTORS`) | `tests/integration/test_dpi_monitor.py::TestTunnelJam`, `tests/integration/test_hsfail_users.py` (a test keeps the keys and the prefix equal) |
| `bot/utils/public_url.py` (`entry_public_host`), the entry-address builders in `bot/services/subscription.py`, `vpn.py`, `ssh_exit.py` | `tests/integration/test_entry_public_host.py` (every entry server follows `ENTRY_PUBLIC_HOST`; unset is byte-identical) |
| The `dns` section or the RU-direct rules in `build_clash_config` / `_clash_rules` / `build_singbox_config` | `tests/integration/test_dns_names_stand.py` (docker; run it by hand, CI skips it), `tests/integration/test_clash_profile.py::TestRulesAndDns`, `tests/integration/test_subscription_service.py` (its DNS tests); a rule that needs an address makes the core ask for the name, §85 |
| `bot/services/hop_tls.py`, `scripts/caddy_entry_hop.py`, `systemd/hysteria-entry-hop.conf` | `tests/integration/test_hop_tls.py`, `tests/integration/test_hop_tls_stand.py`, `docs/runbooks/entry_hop_tls.md` (its blocks run in the tests) |
| `bot/services/hy2_keys.py`, the hy2 callback in `bot/core/web_server.py`, `scripts/hy2_auth_relay.py`, `scripts/install_hy2_auth_relay.sh`, `systemd/hy2-auth-relay.service` | `tests/integration/test_hy2_auth_relay.py` (the key list must equal what the live callback lets in), `tests/unit/test_hy2_auth_relay.py`, `tests/unit/test_install_hy2_auth_relay_sh.py`, `tests/integration/test_hy2_auth_relay_stand.py`, `docs/runbooks/hy2_auth_relay.md` (its blocks run in the tests) |
| `scripts/xray_user_sync.py`, `scripts/install_user_sync.sh`, `systemd/nekovpn-user-sync.{service,timer}` (the users exit's panel drops from the running Shadowsocks); the look at the same thing in `scripts/protocol_healthcheck.py` (`PANEL_USERS_SQL`, `users_lost`, `unfit_keys`, `user_sync_facts`, `user_sync_state`, `exit_users_verdict`); `bot/services/exit_users.py` and `_after_renewal_sync` in `bot/services/notifications.py` | `tests/unit/test_xray_user_sync.py`, `tests/unit/test_healthcheck_exit_users.py` (who must be let in and which key fits are written twice, tests keep the two equal), `tests/unit/test_install_user_sync_sh.py`, `tests/integration/test_renewal_exit_users.py`, `tests/integration/test_user_sync_stand.py` (`requires_docker`, the real panel; run it by hand after a change and before a panel update), `docs/runbooks/user_sync.md`, U1–U22 in `docs/flows/11-monitoring-dpi.md`, B31–B33 in `docs/flows/10-traffic-accounting.md`; re-run `install_user_sync.sh` on exit and `install_protocol_healthcheck.sh` on entry after the scripts change; §87 |
| `scripts/unit_agent.py`, `scripts/install_unit_agent.sh`, `systemd/nekovpn-unit-agent.{service,timer}`, `bot/services/units.py` and the `/api/units/*` routes in `bot/core/web_server.py` (the users a unit carries, the report) | `tests/unit/test_unit_agent.py` (the label equals `ssh_exit.username_for`), `tests/integration/test_unit_agent_stand.py` (`requires_docker`), `tests/unit/test_install_unit_agent_sh.py`, `tests/integration/test_units_api.py`, `tests/integration/test_units_contract.py` (the agent's `sync` against the bot's routes), `docs/runbooks/unit_agent.md`; re-run `install_unit_agent.sh` on exit after the script changes (§77) |
| `scripts/service_backup.py` (what goes in), `bot/services/backups.py`, `scripts/backup_send.py`, `scripts/install_service_backup.sh`, `systemd/nekovpn-backup.{service,timer}` | `tests/unit/test_service_backup.py`, `tests/integration/test_backup_send.py`, `tests/integration/test_backup_alert.py`, `tests/unit/test_install_service_backup_sh.py`, `docs/runbooks/backup_restore.md` (its check block runs in the tests); re-run `install_service_backup.sh` on entry after the script changes |
| `skills/` (a new Hermes skill) | `HERMES_SKILLS` in `scripts/service_backup.py` (a test keeps them equal) |
| `scripts/server_first_front.py`, `systemd/server-first-front.service`, `systemd/nekovpn-sf-front{,-exit}.conf.example`, `scripts/install_server_first_front.sh` | `tests/unit/test_server_first_front.py`, `tests/unit/test_install_server_first_front_sh.py`; re-run the installer on entry, and with `--exit` on exit, after the script changes (§62, §81) |
| `scripts/wait_front/` (`haproxy.cfg`, `redirect.nft`, `speak_first.lua`), `systemd/nekovpn-wait-front.service`, `scripts/install_wait_front.sh` (the waiting front on entry); `bind 127.0.0.1:12443 accept-proxy` in entry's main haproxy and shadow-tls's port 443 are behind it | `tests/unit/test_wait_front.py` (the files, the healthcheck's `WAIT_FRONT_*` and the installer agree), `tests/integration/test_wait_front_stand.py` (`requires_docker`), `tests/integration/test_wait_front_watch.py`, `FRONT_NAMES` in `scripts/protocol_healthcheck.py` (the front's log line), C27 and C34 in `docs/flows/11-monitoring-dpi.md`; re-run the installer on entry after a change (it drops nobody); §86 |
| `bot/services/exit_direct.py` (NekoVPN straight to exit), `units.carries` / `units.running_public`, `public_params` in `scripts/unit_agent.py`, `SubscriptionService._with_exit_direct` | `tests/integration/test_exit_direct.py`, `tests/integration/test_exit_direct_stand.py` (`requires_docker`), C25–C26 in `docs/flows/06-subscription-serving.md`, `docs/runbooks/unit_agent.md`; the marker is the client repo's (`core/neko_server_first.go`); §81 |
| `scripts/install_revssh.sh`, `scripts/sf_proxycommand.py`, `systemd/nekovpn-revssh{,-ctl,-de}.service` (the tunnels to entry from exit and DE) | `tests/unit/test_install_revssh_sh.py` (the forwards the rest expects), `tests/unit/test_sf_proxycommand.py`, `docs/runbooks/entry_new_address.md` and `tests/unit/test_entry_new_address_runbook.py`; a changed forward also needs entry's haproxy fronts, `PermitListen` for `nekovpn-de` (§70; `PermitOpen` for its `-L`, §83) and the healthcheck's tunnel watch (§64); a new `-L` must find its port free on the host (`TestInstall::test_de_does_not_take_a_port_something_else_holds`); re-run the installer on exit and DE after a change (§80) |
| `scripts/bot_watchdog.py`, `scripts/install_bot_watchdog.sh`, `systemd/nekovpn-bot-watchdog.{service,timer}` (the bot's watchdog on DE), the `-L` of `systemd/nekovpn-revssh-de.service` it asks through | `tests/unit/test_bot_watchdog.py`, `tests/integration/test_bot_watchdog_stand.py` (the real bot's listeners), `tests/unit/test_install_bot_watchdog_sh.py` (the script's limits stay under the unit's `TimeoutStartSec`, the credentials' names are the script's), `docs/runbooks/bot_watchdog.md` and `tests/unit/test_bot_watchdog_runbook.py`, W1–W19 and X6, X13, X14 in `docs/flows/11-monitoring-dpi.md`; what it reads of `/health` (`WebAppServer.handle_health`: `status`, `version`, `telegram.ok_age_s`) and the settings route it asks (`/api/watchdog/settings`, the `NekoWatchdog` header) are a contract with the bot (next row); re-run `install_bot_watchdog.sh` on DE after the script changes; §83 |
| `bot/services/watchdog_link.py` (the watchdog bot's token on its way to DE: `apply`, `handout`, `fingerprint_of`, `PROXY_HEADERS`), `handle_watchdog_settings` and the `/api/admin/watchdog*` routes in `bot/core/web_server.py`, the «Сторож бота» block in `bot/webapp/index.html` and `app.js`, `ok_age_s` / `TG_API_SEEN` in `bot/core/telegram_client.py` and the `telegram` field of `/health` | `tests/integration/test_watchdog_link.py` (the token on no disk and in no log; `fingerprint_of` equals the script's `fingerprint`), `TestTheSettingsContract` in `tests/integration/test_bot_watchdog_stand.py` (the script against the real route), `TestWatchdogSettings` in `tests/e2e/test_dashboard_playwright.py`, `LIMITED` in `tests/integration/test_admin_rate_limit.py`, X1–X14 and W18 in `docs/flows/11-monitoring-dpi.md`, `docs/runbooks/bot_watchdog.md`; `TG_API_SEEN` is process-wide and `tests/conftest.py` empties it around every test; a version is handed out only with its token, so the script may take «it named the version» for «it holds the token»; §83 |
| `bot/services/site_weather.py` (OpenWeather for the site on entry: the key's check, One Call and its daily stop, what goes to the page), the `/api/admin/openweather*` routes and `handle_site_weather` in `bot/core/web_server.py`, `*_openweather_record` in `bot/config/secret_store.py`, the «Погода для сайта» block in `bot/webapp/index.html` and `app.js` | `tests/integration/test_site_weather.py` (the key in no log and in no answer), `TestSiteWeatherSettings` in `tests/e2e/test_dashboard_playwright.py`, `LIMITED` in `tests/integration/test_admin_rate_limit.py`, `docs/flows/13-site-weather.md`; the answer's shape is a contract with the site's own project (its `shared/providers/openweather.js` and `deploy/nginx-static/weather.conf`); what the site keeps on entry: `docs/runbooks/entry_new_address.md`, section 7; §90 |
| `scripts/deploy_to_entry.sh`, `scripts/deploy_entry_bot.sh` | `tests/unit/test_deploy_to_entry_drops.py` (a link that hangs, refuses or is cut anywhere; what the script runs on entry runs for real there), `tests/unit/test_deploy_to_entry_hop.py` (the smoke of 8448); a command given to `ask` may run twice, so it only reads, or changes nothing the second time |
| `scripts/cf_dns.py` (the service's names in Cloudflare) | `tests/unit/test_cf_dns.py`, `docs/runbooks/entry_new_address.md` |
| `collect_entry_front` / `entry_front_verdict` (users' first bytes on entry's :8443; the log format of haproxy and of the waiting front, §86) and `collect_ru_reach` / `ru_reach_verdict` (the look from Russia, `RU_REACH_TARGETS`) in `scripts/protocol_healthcheck.py` | `tests/integration/test_entry_front_silent.py`, `tests/integration/test_ru_reach.py`, C27–C28 in `docs/flows/11-monitoring-dpi.md`, §80; re-run `install_protocol_healthcheck.sh` on entry |
| VPN's manual picks in the Clash profile (`SubscriptionService._clash_manual_picks`, the groups of `build_clash_config`) | `tests/integration/test_clash_channels.py`, `tests/integration/test_clash_profile.py`, `tests/integration/test_server_first_profile.py`, `tests/integration/test_clash_manual_pick_stand.py` (`requires_docker`, a real mihomo); `docs/flows/06-subscription-serving.md` (C14); the client's `nekoSelectionOf` (lib/neko/zones.dart) reads VPN's members (§79) |
| `bot/services/client_mode.py` (the NekoVPN app's `neko_mode`, kept per user), `WebAppServer._schedule_neko_app`, the «Выбор сервера» row of the dashboard's user card | `tests/integration/test_client_mode.py`; the client's `nekoModeOf` (lib/neko/zones.dart) sends the same values; `docs/flows/06-subscription-serving.md` (C6); §79 |
| `SubscriptionService.SERVER_FIRST_MARKER` / the `-sf` twins | the client repo's `nekoServerFirstMarker` (core/neko_server_first.go, the same string), `tests/integration/test_server_first_profile.py` |
| The mailbox's time limits and what a run does with a connection that is gone: `OP_TIMEOUT_S`, `RUN_DEADLINE_S`, `_RunLimit`, `_Mailbox`, `MailIntakeService._read_mailbox` / `_fetch` / `_letter_body` in `bot/services/mail_intake.py`; `SMTP_TIMEOUT_S` in `bot/services/email_service.py` | `tests/integration/test_mail_intake_stall.py` (a mailbox on loopback that goes silent, answers a byte at a time or closes at a named step; the job on a real scheduler), `TestLostConnection` and `TestRunLimit` in `tests/unit/test_mail_intake.py`, C29–C30 in `docs/flows/12-email-channels.md`; a new read of the mailbox goes through `_fetch`, and before the letter's first effect: a lost connection must leave the letter for the next run, not skip it; §89 |
| Whom the bot gives its mail password to: the `ssl_context` of `_Mailbox` in `bot/services/mail_intake.py`, the `context` of `SMTP_SSL` and `starttls` in `EmailService._send` (`bot/services/email_service.py`); the image's root certificates (`Dockerfile`) | `tests/integration/test_mail_tls.py` (a certificate from an unknown authority, one for another name, a relay that hides STARTTLS), `tests/unit/test_email_service.py`; the authority of the mail stands is in `tests/integration/test_mail_intake_stall.py` and reaches the client through `SSL_CERT_FILE`; C2, C29, C30, B18 and B19 in `docs/flows/12-email-channels.md`; before a rollout run the check of §91 on entry: a certificate that does not pass stops all mail; §91 |
| `bot/services/email_link.py` (codes, the link rules), the email prompts in `bot/handlers/messages.py`, `EmailLoginHandler` / `EmailCodeFlowHandler` / `arm_email_prompt` | `tests/integration/test_email_link.py`, `tests/unit/test_pending_email.py`; its table stays in `BOT_DB_LEFT_OUT` in `scripts/service_backup.py` (a test keeps them equal); §68 |
| A route with a token in its path or a credential in its query | `_TOKEN_AFTER` / `SECRET_PARAMS` in `bot/utils/access_log.py` (the access log redacts them, §65), `tests/unit/test_access_log.py`, `tests/integration/test_access_log_redaction.py` |
| `WebAppServer._validate_admin_with_rate_limit` (the credentials first, then the budget of the admin they proved), `bot/utils/rate_limit.py`, an admin route put under the limit or taken out | `tests/integration/test_admin_rate_limit.py` (`LIMITED` lists the routes under the limit); a test that needs a whole budget takes a new limiter, never a reset of one key: `_fresh_admin_budget` in `tests/e2e/conftest.py`, the `fresh_admin_rate_limit` fixtures; §82 |
| `authHeader` in `bot/webapp/app.js` (the dashboard's `Authorization: NekoAdmin` header) | `_dashboard_credentials` in `bot/core/web_server.py`, `TestCredentialsStayOutOfUrls` in `tests/e2e/test_dashboard_playwright.py`, the curl lines in `skills/billing-ops`, `skills/incident-response` and `hermes/AGENTS.md` |

---

## Deployment

**Active production (as of 2026-08-30; flipped since the May notes — the bot moved to ENTRY on 2026-07-19):**
- **Entry node** (`ssh entry`) — the **vpn-bot container** lives HERE (`/opt/vpn-bot`), plus a LOCAL `3x-ui` for CF-fronted inbounds, ingress :443, dashboard API :8080 (and the same app over HTTPS on :8448 for exit, §53), and the Hermes `/ai` agent (:4097, systemd `hermes-api.service`; v0.23.1 since 2026-11-16, update and rollback in `docs/runbooks/hermes_update.md`).
- **Exit node** (`ssh vpn-exit`) — the real x-ui panel :2026 + xray :443 (the backend the bot manages over HTTP API), Caddy :9443 → entry (dashboard TLS; the hop to entry is TLS to :8448 with a pinned certificate since the §53 cutover of 2026-11-11, and :8080 is closed to exit since 2026-11-12), tinyproxy :8888 (bot's Telegram egress).
- **GitHub**: `git@github.com:Annoyt/VPNautodeploy.git` — `origin/main` is the source of truth.
- **`/opt/vpn-bot` on entry is NOT a git checkout** — it's an rsync target. `git pull/reset` there is impossible; code that isn't rsynced doesn't exist in prod (a fix once sat undeployed for 11 days while everyone debugged "a bug").

**Canonical deploy (2026-08-30+), from the dev machine:**
```bash
./scripts/deploy_to_entry.sh                 # full bot/ sync
./scripts/deploy_to_entry.sh bot/core/web_server.py   # or a subset
```
It stamps the git sha into `bot/version.txt`, rsyncs ONLY `bot/` + `scripts/` + `systemd/` (unit files for host installers, installed by nobody on the way)
(never compose/.env — entry keeps hand-tuned copies), runs the remote
`deploy_entry_bot.sh` (hardcoded `--no-deps` so 3x-ui is never recreated —
see the 2026-07-19 incident), then FAILS unless `/health` reports that
exact sha, and, once the hop's certificate exists, unless the HTTPS listener
on 8448 answers the same sha through the pin (§53). Commit before deploying
or the stamp says `-dirty`.

**The link to entry drops, the deploy does not (2026-12-24).** A new ssh connection to entry hangs or is closed about
every second time; an open one holds. So the script:
- **rides one connection of its own** (a socket in its temp dir, on top of `~/.ssh/config`), dialled up to 12 times and
  again after every cut. A refusal (`Permission denied`, a wrong host key) is not repeated: that can get the address banned;
- **rebuilds nothing until rsync itself returned 0.** rsync sends `bot/version.txt` third, before nearly all the code:
  the script used to build from whatever had arrived, and `/health` then showed the new sha over the old code;
- **runs the rebuild on entry apart from ssh**, one at a time, in `/run/vpn-bot-deploy.<time>.<id>/` (`log`, `pid`,
  `rc`). A cut or Ctrl-C cannot stop it between removing the old container and starting the new one; its output is
  read on from the same byte;
- **repeats a check only when the link was cut** (ssh's 255). The panel audit's 1 and 2 are answers.

When it gives up, its last lines say what prod is left with. Running it again is safe: it waits for a rebuild that is
still going.

- Compose project name is pinned to `vpn-bot` via `name: vpn-bot` — must not change (volume names derive from it).
- Volumes on entry: `vpn-bot_3xui-data` (local 3x-ui), `vpn-bot_vpn-bot-data` (bot.db at `/var/lib/vpn-bot/`), `vpn-bot_vpn-bot-logs`.
- The bot talks to BOTH panels via HTTP API only; `xui.db` direct access is dead on entry (the May notes about making x-ui.db group-writable are historical).
- **Backup subscription domain (2026-10-08, IMPROVEMENT_PLAN E5):** `https://sub.nekoweather.xyz:2096` — Cloudflare-proxied A record to exit, Caddy site block on exit `:2096` (a port CF proxies end-to-end) reverse-proxying entry (`:8448` over pinned TLS since the §53 cutover of 2026-11-11) + the `/rule-sets/` mirror; cert from acme.sh `dns_cf` installed to `/etc/ssl/sub` with reloadcmd `chgrp caddy … && chmod 640 … && systemctl reload caddy` (acme.sh writes the key 600 root — without the hook every renewal breaks the Caddy reload). Caddyfile backups: `/etc/caddy/Caddyfile.bak-*`.

**Backups before risky operations:**
```bash
# On prod
mkdir -p /opt/backups
TS=$(date +%Y%m%d-%H%M%S)
tar --exclude="/opt/vpn-bot/venv" --exclude="*/__pycache__" -czf "/opt/backups/vpn-bot-files-${TS}.tar.gz" /opt/vpn-bot
for vol in vpn-bot_3xui-data vpn-bot_vpn-bot-data vpn-bot_vpn-bot-logs; do
  docker run --rm -v ${vol}:/data:ro -v /opt/backups:/backup \
    alpine tar czf "/backup/volume-${vol}-${TS}.tar.gz" -C /data .
done
```

---

## Operational Insights — index

Sections §1–§62 live in [`docs/insights/`](docs/insights/), one file per section; their text was moved out of this file unchanged on 2026-11-19. Code, alerts and docs cite them as `§NN`, and the number is the file's prefix. Before working on a topic, open its section from this index or find it by search: the MCP tool `qmd` (`query`, collection `vpn-docs`) where it is installed, or grep over `docs/insights/`.

A new insight goes into `docs/insights/NN-<slug>.md` under the next free number, with a line in this index.

**Operational Insights (2026-05-12).** These are bear traps that bit during the prod consolidation. Read them before touching deploy/compose.

- §1. x-ui binds to 2026 internally, not 2053 — [docs/insights/01-x-ui-binds-to-2026-internally.md](docs/insights/01-x-ui-binds-to-2026-internally.md)
- §2. x-ui DB needs writable group access for the bot — [docs/insights/02-x-ui-db-needs-writable-group.md](docs/insights/02-x-ui-db-needs-writable-group.md)
- §3. Compose project name = volume prefix — [docs/insights/03-compose-project-name-volume-prefix.md](docs/insights/03-compose-project-name-volume-prefix.md)
- §4. Multiple legacy bot.db files on host — [docs/insights/04-multiple-legacy-bot-db-files-on.md](docs/insights/04-multiple-legacy-bot-db-files-on.md)
- §5. Failover code exists but is not wired — [docs/insights/05-failover-code-exists-but-is-not.md](docs/insights/05-failover-code-exists-but-is-not.md)
- §6. Compose must pass SID_VALUE / SNI_VALUE / DEMO_* explicitly — [docs/insights/06-compose-must-pass-sid-value-sni.md](docs/insights/06-compose-must-pass-sid-value-sni.md)
- §7. Phase 1 hardening of GetKeyHandler (deployed 2026-05-12) — [docs/insights/07-phase-1-hardening-of-getkeyhandler-deployed.md](docs/insights/07-phase-1-hardening-of-getkeyhandler-deployed.md)

**Operational Insights (2026-05-29 session).** A long session covering: lifecycle helper unification, dashboard expansion, TLS reverse proxy, group-mode admin UX, kimi-code agent integration. Notes below in chronological order so an agent can re-create the same outcome step-by-step.

- §8. One revoke path through `services/user_lifecycle.py` — [docs/insights/08-one-revoke-path-through-services-user.md](docs/insights/08-one-revoke-path-through-services-user.md)
- §9. Status guard on key issuance — [docs/insights/09-status-guard-on-key-issuance.md](docs/insights/09-status-guard-on-key-issuance.md)
- §10. Dashboard now covers every status — [docs/insights/10-dashboard-now-covers-every-status.md](docs/insights/10-dashboard-now-covers-every-status.md)
- §11. Dashboard broadcast endpoint — [docs/insights/11-dashboard-broadcast-endpoint.md](docs/insights/11-dashboard-broadcast-endpoint.md)
- §12. TLS reverse proxy for the admin Mini App — [docs/insights/12-tls-reverse-proxy-for-the-admin.md](docs/insights/12-tls-reverse-proxy-for-the-admin.md)
- §13. Admin UX in forum groups — [docs/insights/13-admin-ux-in-forum-groups.md](docs/insights/13-admin-ux-in-forum-groups.md)
- §14. Telegram API errors are mute unless you pull `description` — [docs/insights/14-telegram-api-errors-are-mute-unless.md](docs/insights/14-telegram-api-errors-are-mute-unless.md)
- §15. AI agent: kimi-code via a host-side HTTP bridge — [docs/insights/15-ai-agent-kimi-code-via-a.md](docs/insights/15-ai-agent-kimi-code-via-a.md)
- §16. Why not give Kimi full root over the prod box? — [docs/insights/16-why-not-give-kimi-full-root.md](docs/insights/16-why-not-give-kimi-full-root.md)
- §17. Backup state — [docs/insights/17-backup-state.md](docs/insights/17-backup-state.md)
- §18. Support-ticket rework (2026-05-31) — [docs/insights/18-support-ticket-rework-2026-05-31.md](docs/insights/18-support-ticket-rework-2026-05-31.md)
- §19. Kimi domain-aware skill routing — [docs/insights/19-kimi-domain-aware-skill-routing.md](docs/insights/19-kimi-domain-aware-skill-routing.md)
- §20. Server-side keys for Kimi (/root/.kimi-code/.env) — [docs/insights/20-server-side-keys-for-kimi-root.md](docs/insights/20-server-side-keys-for-kimi-root.md)
- §21. Photo ingestion + self-healing schedulers (2026-06-01) — [docs/insights/21-photo-ingestion-self-healing-schedulers-2026.md](docs/insights/21-photo-ingestion-self-healing-schedulers-2026.md)
- §22. AI agent: kimi-code → OpenCode (2026-07-04) — [docs/insights/22-ai-agent-kimi-code-opencode-2026.md](docs/insights/22-ai-agent-kimi-code-opencode-2026.md)
- §23. Reality mass outage: Microsoft's cert outgrew xray's 8192-byte buffer (2026-07-20) — [docs/insights/23-reality-mass-outage-microsoft-s-cert.md](docs/insights/23-reality-mass-outage-microsoft-s-cert.md)
- §24. Telegram-egress failover + reserve DE node for paid users (2026-07-25) — [docs/insights/24-telegram-egress-failover-reserve-de-node.md](docs/insights/24-telegram-egress-failover-reserve-de-node.md)
- §25. Client-app churn: Happ out, Karing in; multiple /sub formats (2026-07-25) — [docs/insights/25-client-app-churn-happ-out-karing.md](docs/insights/25-client-app-churn-happ-out-karing.md)
- §26. Architecture snapshot — 2026-08-19 (большой ремонт учёта/биллинга) — [docs/insights/26-architecture-snapshot-2026-08-19.md](docs/insights/26-architecture-snapshot-2026-08-19.md)
- §27. Dashboard hardening + test strategy (2026-08-30 session) — [docs/insights/27-dashboard-hardening-test-strategy-2026-08.md](docs/insights/27-dashboard-hardening-test-strategy-2026-08.md)
- §28. Agent runbook, alert→agent diagnosis, free-model guard (2026-09-05 session) — [docs/insights/28-agent-runbook-alert-agent-diagnosis-free.md](docs/insights/28-agent-runbook-alert-agent-diagnosis-free.md)
- §29. DPIMonitor — the feedback loop is closed (2026-09-06 session) — [docs/insights/29-dpimonitor-the-feedback-loop-is-closed.md](docs/insights/29-dpimonitor-the-feedback-loop-is-closed.md)
- §30. Lockdown mode + shutdown auto-detect (2026-09-06 session) — [docs/insights/30-lockdown-mode-shutdown-auto-detect-2026.md](docs/insights/30-lockdown-mode-shutdown-auto-detect-2026.md)
- §31. FlClash rule lists — the profile as a remote control (2026-10-08 session) — [docs/insights/31-flclash-rule-lists-the-profile-as.md](docs/insights/31-flclash-rule-lists-the-profile-as.md)
- §32. FlClash profile channels — client-side cascade, own probes, emergency/mirror providers (2026-10-08) — [docs/insights/32-flclash-profile-channels-client-side-cascade.md](docs/insights/32-flclash-profile-channels-client-side-cascade.md)
- §33. SOS channels: /sos, SOS by mail, offline kit, /share, /nudge_sub (2026-10-08) — [docs/insights/33-sos-channels-sos-sos-by-mail.md](docs/insights/33-sos-channels-sos-sos-by-mail.md)
- §34. Per-protocol client telemetry (E8) → DPIMonitor R6 `client_dark` → reverse SOS (E21) (2026-10-09) — [docs/insights/34-per-protocol-client-telemetry-e8-dpimonitor.md](docs/insights/34-per-protocol-client-telemetry-e8-dpimonitor.md)
- §35. Client health dashboard — protocol × operator, seen from the clients (2026-10-10) — [docs/insights/35-client-health-dashboard-protocol-operator-seen.md](docs/insights/35-client-health-dashboard-protocol-operator-seen.md)
- §36. RU-zone — Russian sites from abroad, paid users only (2026-10-10) — [docs/insights/36-ru-zone-russian-sites-from-abroad.md](docs/insights/36-ru-zone-russian-sites-from-abroad.md)
- §37. NekoVPN client releases: the bot's message with «Что нового» (2026-10-15) — [docs/insights/37-nekovpn-client-releases-the-bot-s.md](docs/insights/37-nekovpn-client-releases-the-bot-s.md)
- §38. One-tap import into NekoVPN: `/open/<token>` (2026-10-25) — [docs/insights/38-one-tap-import-into-nekovpn-open.md](docs/insights/38-one-tap-import-into-nekovpn-open.md)
- §39. NekoVPN reads the profile's headers: refresh interval, mirrors (2026-10-25) — [docs/insights/39-nekovpn-reads-the-profile-s-headers.md](docs/insights/39-nekovpn-reads-the-profile-s-headers.md)
- §40. Signed remote settings for the NekoVPN app (2026-10-25, client plan E14) — [docs/insights/40-signed-remote-settings-for-the-nekovpn.md](docs/insights/40-signed-remote-settings-for-the-nekovpn.md)
- §41. The NekoVPN app's SOS button: POST /api/neko/sos/<token> (2026-10-25, client plan E16/E23) — [docs/insights/41-the-nekovpn-app-s-sos-button.md](docs/insights/41-the-nekovpn-app-s-sos-button.md)
- §42. Address limits: paid 5, demo 2 (2026-10-30, demo 2026-11-01) — [docs/insights/42-address-limits-paid-5-demo-2.md](docs/insights/42-address-limits-paid-5-demo-2.md)
- §43. Demo allowance by client app: 10 GB with NekoVPN, 5 GB otherwise (2026-10-30) — [docs/insights/43-demo-allowance-by-client-app-10.md](docs/insights/43-demo-allowance-by-client-app-10.md)
- §44. «🔑 Мой ключ»: a lost key comes back with its tier, a lapsed payer's stays off (2026-10-30) — [docs/insights/44-a-lost-key-comes-back-with.md](docs/insights/44-a-lost-key-comes-back-with.md)
- §45. The app chooser: /app, /app/<token>, /apk (2026-11-01, client plan E35) — [docs/insights/45-the-app-chooser-app-app-token.md](docs/insights/45-the-app-chooser-app-app-token.md)
- §46. The NekoVPN app's quota card: the `nekovpn-plan` header and `/start buy` (2026-11-01) — [docs/insights/46-the-nekovpn-app-s-quota-card.md](docs/insights/46-the-nekovpn-app-s-quota-card.md)
- §47. Calls get a second UDP path; the hy2 callback stops blocking (2026-11-11, plan F, package A) — [docs/insights/47-calls-get-a-second-udp-path.md](docs/insights/47-calls-get-a-second-udp-path.md)
- §48. Probes and alerts: one definition, users' connections, state that survives a restart (2026-11-11, plan F, package B) — [docs/insights/48-probes-and-alerts-one-definition-users.md](docs/insights/48-probes-and-alerts-one-definition-users.md)
- §49. A demotion that reaches every client (2026-11-11, plan F, package C) — [docs/insights/49-a-demotion-that-reaches-every-client.md](docs/insights/49-a-demotion-that-reaches-every-client.md)
- §50. The healthcheck on a timer, the agent as an adviser, usage and hy2 sessions (2026-11-11, plan F, package D) — [docs/insights/50-the-healthcheck-on-a-timer-the.md](docs/insights/50-the-healthcheck-on-a-timer-the.md)
- §51. New protocols and fingerprints: per-user TLS fingerprint, VLESS XHTTP Reality, SSH emergency path (2026-11-11, plan F, package E) — [docs/insights/51-new-protocols-and-fingerprints-per-user.md](docs/insights/51-new-protocols-and-fingerprints-per-user.md)
- §52. What a tunnel user can reach on exit itself: the panel's xray API, hysteria, Caddy's admin (2026-11-11) — [docs/insights/52-what-a-tunnel-user-can-reach.md](docs/insights/52-what-a-tunnel-user-can-reach.md)
- §53. TLS on the exit → entry hop: the bot's own HTTPS listener, pinned on exit (2026-11-11) — [docs/insights/53-tls-on-the-exit-entry-hop.md](docs/insights/53-tls-on-the-exit-entry-hop.md)
- §54. The bot token from the dashboard: Settings → «Токен бота» (2026-11-11) — [docs/insights/54-the-bot-token-from-the-dashboard.md](docs/insights/54-the-bot-token-from-the-dashboard.md)
- §55. ws through Cloudflare freezes from Russian networks; DPIMonitor `probe_bulk` (2026-11-13) — [docs/insights/55-ws-through-cloudflare-freezes-from-russian.md](docs/insights/55-ws-through-cloudflare-freezes-from-russian.md)
- §56. The hy2 auth relay on exit: hysteria keeps letting users in while the bot is down (2026-11-15, plan F, A6) — [docs/insights/56-the-hy2-auth-relay-on-exit.md](docs/insights/56-the-hy2-auth-relay-on-exit.md)
- §57. A second front: what passes from Russia, measured from entry (2026-11-15) — [docs/insights/57-a-second-front-what-passes-from.md](docs/insights/57-a-second-front-what-passes-from.md)
- §58. Daily encrypted backup of the whole service → the «Бэкапы» topic (2026-11-17) — [docs/insights/58-daily-encrypted-backup-of-the-whole.md](docs/insights/58-daily-encrypted-backup-of-the-whole.md)
- §59. Exit's IPv4 blocked from Russia; entry reaches exit through the DE reserve (2026-11-18) — [docs/insights/59-exit-s-ipv4-blocked-from-russia.md](docs/insights/59-exit-s-ipv4-blocked-from-russia.md)
- §60. The users' address apart from the dashboard: `SUB_PUBLIC_URL` (2026-11-18) — [docs/insights/60-the-users-address-apart-from-the.md](docs/insights/60-the-users-address-apart-from-the.md)
- §61. A new connection to exit every minute: the reach check (2026-11-19) — [docs/insights/61-a-new-connection-to-exit-every.md](docs/insights/61-a-new-connection-to-exit-every.md)
- §62. The server-first front: a banner first, for the NekoVPN app (2026-11-19, IMPROVEMENT_PLAN G4) — [docs/insights/62-the-server-first-front-a-banner.md](docs/insights/62-the-server-first-front-a-banner.md)
- §63. Entry's address for clients, apart from the node's own: `ENTRY_PUBLIC_HOST`, `HOP_TLS_IP` (2026-11-19) — [docs/insights/63-entry-s-address-for-clients-apart.md](docs/insights/63-entry-s-address-for-clients-apart.md)
- §64. The exit → entry tunnel: users and control apart, open-file limits, the watchdog (2026-11-20) — [docs/insights/64-the-exit-entry-tunnel-users-and-control-apart.md](docs/insights/64-the-exit-entry-tunnel-users-and-control-apart.md)
- §65. Credentials out of the access log: the dashboard's Authorization header, initData for a day (2026-11-20) — [docs/insights/65-credentials-out-of-the-access-log.md](docs/insights/65-credentials-out-of-the-access-log.md)
- §66. Handshake failures from users' own addresses are not probing: `dpi_hsfail` and `dpi_hsfail_users` (2026-11-20) — [docs/insights/66-handshake-failures-from-users-addresses-are-not-probing.md](docs/insights/66-handshake-failures-from-users-addresses-are-not-probing.md)
- §67. The NekoVPN app's network diagnostics, `/start app` and the new settings fields (2026-11-20, NEKO6) — [docs/insights/67-the-nekovpn-app-s-network-diagnostics.md](docs/insights/67-the-nekovpn-app-s-network-diagnostics.md)
- §68. Email and Telegram as one account: a code mailed to the address (2026-11-24) — [docs/insights/68-email-and-telegram-as-one-account.md](docs/insights/68-email-and-telegram-as-one-account.md)
- §69. iPhone: Clash Mi only (2026-11-25) — [docs/insights/69-iphone-clash-mi-only.md](docs/insights/69-iphone-clash-mi-only.md)
- §70. DE through its own reverse tunnel: entry reaches the reserve again (2026-11-25) — [docs/insights/70-de-through-its-own-reverse-tunnel.md](docs/insights/70-de-through-its-own-reverse-tunnel.md)
- §71. DE as the stls backup: when exit's tunnel is down, stls goes to DE (2026-11-25) — [docs/insights/71-de-as-the-stls-backup.md](docs/insights/71-de-as-the-stls-backup.md)
- §72. The bot's flow: the device at /start, one key card, the plan in the menu (2026-12-01) — [docs/insights/72-the-bot-flow-device-at-start-one-key-card.md](docs/insights/72-the-bot-flow-device-at-start-one-key-card.md)
- §73. The monthly renewal: counters first, a re-read after it, quota alerts that wait (2026-12-01) — [docs/insights/73-the-monthly-renewal-counters-first.md](docs/insights/73-the-monthly-renewal-counters-first.md)
- §74. A demo key lasts to the 8th of next month; a missed renewal is caught up at start (2026-12-01) — [docs/insights/74-demo-expiry-by-the-calendar.md](docs/insights/74-demo-expiry-by-the-calendar.md)
- §75. Paid access: a charge grants once, one date rule, the reserve follows the date, every payer reminded (2026-12-01) — [docs/insights/75-paid-access-a-charge-grants-once.md](docs/insights/75-paid-access-a-charge-grants-once.md)
- §76. The admin's side of requests: each button and command does what it says (2026-12-01) — [docs/insights/76-admin-request-handlers-do-what-they-say.md](docs/insights/76-admin-request-handlers-do-what-they-say.md)
- §77. Units: each protocol in a container of its own, its users from the bot (2026-12-03) — [docs/insights/77-units-protocols-in-containers-of-their-own.md](docs/insights/77-units-protocols-in-containers-of-their-own.md)
- §78. Certificates and a fresh hy2 session in the healthcheck; no repeats for what the operator already acted on (2026-12-04) — [docs/insights/78-certificates-and-a-fresh-hy2-session.md](docs/insights/78-certificates-and-a-fresh-hy2-session.md)
- §79. A manual pick keeps a way out: each server in VPN is «server → Cascade» (2026-12-04) — [docs/insights/79-a-manual-pick-keeps-a-way-out.md](docs/insights/79-a-manual-pick-keeps-a-way-out.md)
- §80. Entry's second address filtered from Russia; the tunnels to entry and the address change in the repo (2026-12-15 … 12-17) — [docs/insights/80-entry-s-second-address-filtered-the-tunnels-in-the-repo.md](docs/insights/80-entry-s-second-address-filtered-the-tunnels-in-the-repo.md)
- §81. NekoVPN straight to exit, past entry; the bot's links on the mirror (2026-12-23) — [docs/insights/81-nekovpn-straight-to-exit-the-links-on-the-mirror.md](docs/insights/81-nekovpn-straight-to-exit-the-links-on-the-mirror.md)
- §82. The dashboard's rate limit: each admin's own, counted after the credentials (2026-12-23) — [docs/insights/82-the-dashboard-rate-limit-is-each-admin-s-own.md](docs/insights/82-the-dashboard-rate-limit-is-each-admin-s-own.md)
- §83. The bot's watchdog on DE: who says so when the bot is silent (2026-12-24, IMPROVEMENT_PLAN G8 step 1) — [docs/insights/83-the-bot-watchdog-on-de.md](docs/insights/83-the-bot-watchdog-on-de.md)
- §84. NekoVPN for Windows: what the bot does for it (2026-12-23) — [docs/insights/84-nekovpn-for-windows.md](docs/insights/84-nekovpn-for-windows.md)
- §85. The names the provider reads: DNS in the profiles (2026-12-24) — [docs/insights/85-the-names-the-provider-reads.md](docs/insights/85-the-names-the-provider-reads.md)
- §86. The server speaks first to ordinary clients: what the filter looks at, and the waiting front on entry (2026-12-24) — [docs/insights/86-the-server-speaks-first-to-ordinary-clients.md](docs/insights/86-the-server-speaks-first-to-ordinary-clients.md)
- §87. An edit in the panel drops the user from stls; the user sync brings them back (2026-12-24) — [docs/insights/87-an-edit-in-the-panel-drops-the-user-from-stls.md](docs/insights/87-an-edit-in-the-panel-drops-the-user-from-stls.md)
- §89. A mailbox that stops answering no longer stops the mail job (2026-12-26) — [docs/insights/89-a-mailbox-that-stops-answering.md](docs/insights/89-a-mailbox-that-stops-answering.md)
- §90. The site's weather: an OpenWeather key in the dashboard (2026-12-26) — [docs/insights/90-the-site-s-weather-an-openweather-key-in-the-dashboard.md](docs/insights/90-the-site-s-weather-an-openweather-key-in-the-dashboard.md)
- §91. The mail servers prove who they are before the bot gives its password (2026-12-26) — [docs/insights/91-the-mail-servers-prove-who-they-are.md](docs/insights/91-the-mail-servers-prove-who-they-are.md)
