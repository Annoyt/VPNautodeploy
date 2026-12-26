# §90. The site's weather: an OpenWeather key in the dashboard (2026-12-26)

A browser that opens `https://radar.nekoweather.xyz/` sees a site with live weather (`docs/runbooks/entry_new_address.md`, section 7). The owner asked for OpenWeather there, with the key in the bot's settings: Settings → «Погода для сайта». Code: `bot/services/site_weather.py`, `bot/config/secret_store.py`, the `openweather` routes and `handle_site_weather` in `bot/core/web_server.py`. Steps, and what checks each: `docs/flows/13-site-weather.md`.

**State on 2026-12-26.** No real key has been tried yet: the tests' OpenWeather answers as its documentation says. Whether entry runs this code, `version` in `/health` tells.

## Who asks whom

- **The page cannot hold the key**: whatever a page holds, every visitor has. So the page asks entry's nginx (`/weather/<lat>/<lon>`), nginx asks the bot (`GET /api/site/weather/<lat>/<lon>`), and the bot asks OpenWeather.
- **The site does not depend on it.** The page asks Open-Meteo at the same moment and shows that weather on any failure: no key, no bot, an old nginx file. The bot, nginx's snippet and the site's files can go out in any order.
- **A place is a step of 0.1°**, about 10 km. Neighbours share an answer, nginx keeps it 10 minutes, and neither the bot nor OpenWeather learns where exactly a visitor is. The route writes no access log line (`unlogged()`), nginx keeps none for this path either.
- **The route is for entry's nginx only.** A request with a header that a proxy adds gets the 404 of an unknown path: Caddy on exit and Cloudflare must not serve it.
- **`/sub` must not wait for OpenWeather.** The calls have two threads of their own, not asyncio's default pool; the ninth request that would wait gets 503.

## The key travels in the address

OpenWeather takes the key only as `appid=` in the URL, next to the visitor's place. It can leak in three places, and each has a test:

- **Exceptions.** requests puts the URL into its messages. `ask` raises its own exceptions, which say what kind of failure it was and nothing else.
- **urllib3's log.** It writes the path at DEBUG for each request, and at WARNING when it cannot parse a header of the answer (`urllib3.connection`: "Failed to parse headers (url=…)"). A filter on its four loggers drops every record with `appid=`.
- **OpenWeather's own answers.** One Call 4.0 returns `next` and `prev`, full links with the key in them. So an answer is never passed on whole: `_pick` takes the fields by name.

The key is in `secrets/openweather.json` (0600) and nowhere else: not in the database, the log or the admin journal. The nightly backup takes it along with the rest of `secrets/` (§58).

## What OpenWeather is like

- **A new key answers 401 for up to two hours**, exactly as a typo does. So a refused key is kept and tried again every 10 minutes, unless it would replace one that works. The owner types it once.
- **One Call is a separate subscription, with a card.** The first 1000 calls of a UTC day are free, each one after that costs, and OpenWeather's own default stop is at 2000. The bot stops at 900. The count is in `app_settings` and survives a restart; a retry is counted too.
- **Without it, the free endpoints answer:** the weather now, and a forecast in steps of three hours. They have no storm warnings and no UV index.
- **A 401 from One Call says nothing about the key** while the key itself is not active yet. The bot remembers "no subscription" (6 h) only for a key the free endpoint accepts. ⟳ in the dashboard asks at once.
- **Straight from entry, not through the proxy.** `HTTPS_PROXY` in the container is the way to Telegram. The session has `trust_env = False`.
- **Their licence (ODbL) wants a credit in sight:** the logo, a link and "Weather data provided by OpenWeather". The site shows them in its «?» window while the weather is theirs.

## Changing it

- The answer's shape (`{at, api, current, hourly | forecast, alerts}`) is a contract with the site's project: `shared/providers/openweather.js` reads it, `deploy/nginx-static/weather.conf` is nginx's side.
- nginx must not remember a 404. It did for a minute on the stand: the page opened right after the key was typed got the old 404, and a page does not ask again for an hour after one.
- **Tests:** `tests/integration/test_site_weather.py` (a fake OpenWeather over real HTTP), `TestSiteWeatherSettings` in tests/e2e, `LIMITED` in `tests/integration/test_admin_rate_limit.py`, `tests/unit/test_flow_docs.py`.
