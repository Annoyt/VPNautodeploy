# §82. The dashboard's rate limit: each admin's own, counted after the credentials (2026-12-23)

Found on 2026-12-19, in passing: the limiter's one budget had failed an unrelated e2e test (#122). Established from the repo and on a local server and a local Docker. Prod was not read.

Until this change `WebAppServer._validate_admin_with_rate_limit` counted a request before it read the credentials, and under `request.remote`: 60 a minute, one limiter for the process (`bot/utils/rate_limit.py`).

- **`request.remote` is one address for everybody.** It is whoever opened the TCP connection to the bot, and the app has no middleware that reads `X-Forwarded-For` into it.
  - Until the tunnel it was exit's address for everything Caddy passed on (§53 says so).
  - Since 2026-11-20 it is entry itself. Caddy on exit reaches the hop through `-L 18448 → 127.0.0.1:8448` (`systemd/nekovpn-revssh-ctl.service`, §64). Entry's 8448 is held by `docker-proxy` (the `ss` snapshot in `tests/integration/test_entry_tunnel_watch.py`), and what the proxy passes on reaches the container from the gateway of its network: 172.20.0.1 for `vpn-net`.
  - On a local Docker 29, two clients on the host, each with its own `X-Forwarded-For`, reached a container's published port from that gateway.
  - Hermes's calls from entry's host (`curl http://127.0.0.1:8080/api/admin/…` in `skills/billing-ops` and `skills/incident-response`) come from the same address.
- **What that allowed.** 60 requests a minute to a limited route, with no credentials, from anyone who knew the dashboard's address or the mirror's (`:9443` and `sub.nekoweather.xyz:2096`; both Caddy sites pass every path, while entry's nginx on :8443 passes no `/api/admin/`, §60). Each got 401 and was counted. For as long as they kept coming, every admin got 429 on the Users, Health and Stats lists and on nine actions: the user action, the plans, the reminders and their manual send, the alert and report acks, the bot-token change, the broadcast. The Telegram commands and the other tabs went on working.
  - The admins, every tab of theirs and Hermes also spent that one budget between them. A Users tab on «только онлайн» takes 12 requests a minute by itself: it re-reads the list on every `online` push, one each 5 s.
- **Now: who is asking, then that admin's budget.**
  - The credentials are read first. Without an admin's, the answer is 401 and nothing is counted.
  - An admin's request is counted under the id the credentials proved, as a string: initData carries a number and an admin token a string, and both are one admin.
  - 60 a minute each. The 429 and its body are what they were.
  - Hermes spends the budget of the admin whose token it mints.
- **No count for requests without credentials.**
  - Refusing one costs two HMACs and no database.
  - A count would guard nothing: an admin token and initData carry a full HMAC-SHA256, and the 23 admin GETs outside the limit take any number of attempts anyway.
  - A count by the address in `X-Forwarded-For` is a table anyone can grow (nothing calls the limiter's `cleanup_old_entries`), and only Caddy makes that header worth reading.
  - A flood is Caddy's to stop, not the bot's.
- **The same order as `handle_neko_netstat`** (§67): the token first, then the limit by it.
- **What the limit covers did not change:** GET `/api/admin/users`, `/health` and `/stats`, and nine POSTs. The other 23 GETs, the WebSocket and two POSTs (`cascade_order`, `key_texts`) check the credentials alone.
- **A test that needs a whole budget takes a new limiter, never a reset of one key:** `monkeypatch.setattr(rate_limit, '_admin_rate_limiter', rate_limit.RateLimiter())`. That is `_fresh_admin_budget` in `tests/e2e/conftest.py` (every e2e test signs in as one admin) and the `fresh_admin_rate_limit` fixtures of the integration tests. The e2e stage's reset by the old key, `reset('127.0.0.1')`, raised no error after this change and reset nothing: the stage, one admin for all its tests, spent 56 of the 60 by the end of one test, and the next got `Rate limit exceeded for 1652899` and timed out (two runs of two). With a new limiter per test no test spends more than 6.
- **Tests:** `tests/integration/test_admin_rate_limit.py`, the real server on `make_runner()` with the real limiter, every caller from one address:
  - requests of every kind that is no admin's (none, garbage, another bot's token or initData, an expired token, a user's token or initData) leave the admin's budget whole and are never answered 429;
  - an admin's 61st request in a minute is refused, and another admin's is not;
  - initData and the admin token of one admin spend one budget;
  - each of the twelve limited routes refuses an admin over the limit, and a route outside it spends nothing.

  With the old validator put back, five of the eight fail. Five more mutants (the address as the key after the credentials, the id not made a string, nobody refused, a count and a 429 for requests without credentials, a refused request counted under the admin its token names) fail one to six each.
