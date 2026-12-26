# 13. Погода для сайта: ключ OpenWeather

На адресе entry стоит сайт с живой погодой: его видит тот, кто открыл `https://radar.nekoweather.xyz/` браузером. Погоду страница берёт из открытых источников сама. Для OpenWeather нужен ключ, а ключ нельзя отдавать браузеру, поэтому владелец вводит его в настройках бота, а к OpenWeather ходит бот.
Запускают владелец (дашборд) и страница сайта у гостя.
Кончается погодой OpenWeather на странице. Без ключа и при любом сбое страница остаётся на Open-Meteo: сайт от ключа не зависит.
Что ещё есть у сайта на entry и как его переносить — в [entry_new_address.md](../runbooks/entry_new_address.md).

## Схема: часть 1 — ключ из дашборда

```mermaid
flowchart TD
    S1["Владелец: дашборд, Настройки → «Погода для сайта»"] --> S2["Ключ запечатан на странице"]
    S2 --> S3{"Похож на ключ, OpenWeather ответил?"}
    S3 -->|нет| S4["Отказ с причиной, всё как было"]
    S3 -->|да| S5{"OpenWeather принял ключ?"}
    S5 -->|да| S7["Ключ — в secrets/openweather.json"]
    S5 -->|"401: не принял"| S6{"Прежний ключ работает?"}
    S6 -->|да| S4
    S6 -->|нет| S8["Сохранён и ждёт: новый ключ включают до двух часов"]
    S7 --> S9["Блок показывает: принят ли, есть ли One Call, когда спрашивал сайт"]
    S8 --> S9
    S10["Владелец: «Убрать ключ»"] --> S11["Файл удалён, сайт — на Open-Meteo"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class S1,S10 ext
```

## Схема: часть 2 — запрос погоды

```mermaid
flowchart TD
    G1["Страница у гостя: место с шагом 0,1°"] --> G2{"У nginx есть ответ моложе 10 мин?"}
    G2 -->|да| G3["Странице — ответ из кэша nginx"]
    G2 -->|нет| G4["Бот: GET /api/site/weather/‹широта›/‹долгота›"]
    G4 --> G5{"Запрос с самой entry, ключ есть и не отвергнут?"}
    G5 -->|нет| G6["404: страница час не спрашивает"]
    G5 -->|да| G7{"Меньше 50 вызовов за минуту?"}
    G7 -->|нет| G8["429"]
    G7 -->|да| G9{"One Call по подписке и меньше 900 вызовов за сутки?"}
    G9 -->|да| G10["One Call 4.0: сейчас, по часам, предупреждения"]
    G9 -->|нет| G11["Бесплатное: погода и прогноз по 3 часа"]
    G10 -->|"отказ, лимит или нет ответа"| G11
    G10 --> G12["Ответ странице, nginx хранит его 10 мин"]
    G11 --> G12
    G11 -->|"401"| G13["Ключ отвергнут: 10 мин не спрашиваем"]
    G11 -->|"429"| G8
    G11 -->|"нет ответа"| G14["502"]
    G13 --> G6
    G8 --> G15{"У nginx остался прежний ответ, не старше часа?"}
    G14 --> G15
    G15 -->|да| G3
    G15 -->|нет| G16["Страница показывает погоду Open-Meteo"]
    G6 --> G16
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class G1,G10,G11,G16 ext
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| S1 | Дашборд, «Настройки» → «Погода для сайта», ниже «Сторожа бота». Ключа в ответах нет, только первые четыре знака: по ним видно, который это ключ. | `bot/core/web_server.py` · `WebAppServer.handle_admin_openweather_get`; `bot/services/site_weather.py` · `SiteWeather.status` |
| S2 | Страница запечатывает ключ так же, как токен бота (§54): одноразовая доля, 10 мин. Токен бота, вставленный сюда по ошибке, страница не отправляет вовсе. | `bot/core/web_server.py` · `WebAppServer.handle_admin_openweather_challenge`; `bot/utils/token_envelope.py` · `ChallengeStore.new` |
| S3 | От 16 до 64 латинских букв, цифр, `-` и `_`. Затем вопрос к OpenWeather с этим ключом: погода в Лондоне, место от гостей не зависит. | `bot/services/site_weather.py` · `SiteWeather.apply`; `bot/services/site_weather.py` · `KEY_RE`; `bot/services/site_weather.py` · `ask` |
| S4 | Причина словами. Файл с прежним ключом не тронут. | `bot/services/site_weather.py` · `SiteWeather.apply` |
| S5 | Ответ 200 — принят. 401 и 403 — нет: опечатка или ключ ещё не включён; OpenWeather отвечает на них одинаково. Вторым вопросом бот узнаёт, есть ли подписка One Call. | `bot/services/site_weather.py` · `SiteWeather.apply`; `bot/services/site_weather.py` · `Refused` |
| S6 | Рабочий ключ не меняют на тот, который OpenWeather не принимает. | `bot/services/site_weather.py` · `SiteWeather.apply` |
| S7 | Файл 0600 рядом с bot.db, владелец — пользователь бота; он попадает в зашифрованный ночной бэкап вместе с остальным `secrets/`. Строка в журнале действий админа, без ключа. | `bot/services/site_weather.py` · `SiteWeather.apply`; `bot/config/secret_store.py` · `write_openweather_record` |
| S8 | То же место. Бот пробует ключ снова раз в 10 минут, когда о погоде спрашивает сайт или открыт этот блок. Вводить его второй раз не нужно. | `bot/services/site_weather.py` · `SiteWeather.apply`; `bot/services/site_weather.py` · `RETRY_REFUSED_S` |
| S9 | Принят ли ключ, подключён ли One Call и сколько его вызовов ушло за сутки, когда сайт спрашивал о погоде. Если последнему ответу OpenWeather больше минуты, блок спрашивает его заново. | `bot/services/site_weather.py` · `SiteWeather.status` |
| S10 | Кнопка видна, когда ключ есть; перед удалением — вопрос. | `bot/core/web_server.py` · `WebAppServer.handle_admin_openweather_clear` |
| S11 | Файл удалён, строка в журнале. Уже готовые ответы nginx живут ещё до 10 минут. | `bot/services/site_weather.py` · `SiteWeather.clear`; `bot/config/secret_store.py` · `remove_openweather_record` |
| G1 | Код страницы — в проекте сайта. Место округлено до 0,1° (около 10 км): соседям хватает одного ответа, а точного места гостя не узнаёт ни бот, ни OpenWeather. | `bot/services/site_weather.py` · `PLACE_RE` |
| G2, G3 | nginx на entry, файл `snippets/cloud-kittens-weather.conf` (проект сайта, `deploy/nginx-static/weather.conf`). Заголовков гостя и его адреса бот не получает, журналы nginx для этого пути выключены. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather` |
| G4 | Публичный путь без токена: в ответе только погода. В журнал запросов не пишется (`unlogged()`): в адресе место гостя. Работает в своих двух потоках, чтобы `/sub` не ждал OpenWeather; больше восьми ожидающих — сразу 503, дальше как в G8. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather`; `bot/core/web_server.py` · `SITE_WEATHER_MAX_WAITING`; `bot/utils/unlogged.py` · `unlogged` |
| G5 | Заголовок, который ставит прокси (`X-Forwarded-For` и подобные), значит, что запрос пришёл через Caddy или Cloudflare: этот путь только для nginx на самой entry. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather`; `bot/services/watchdog_link.py` · `PROXY_HEADERS`; `bot/services/site_weather.py` · `SiteWeather.answer` |
| G6 | Теми же словами, что у несуществующего адреса. nginx этот ответ не хранит: новый ключ виден странице сразу после обновления, а открытой раньше — в течение часа. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather` |
| G7 | У бесплатного ключа предел 60 вызовов в минуту, на все места вместе. | `bot/services/site_weather.py` · `FREE_PER_MINUTE` |
| G8 | nginx этот ответ не хранит: следующий гость спросит снова. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather` |
| G9 | Есть ли подписка, бот узнаёт по ответу. Отказ помнит 6 часов, исчерпанный лимит — час, сбой — 10 минут; кнопка ⟳ в дашборде спрашивает сразу. Первая тысяча вызовов в сутки бесплатна, дальше OpenWeather берёт деньги, поэтому бот останавливается на 900. Счёт хранится в `app_settings` (`site_weather_calls`) и переживает перезапуск. | `bot/services/site_weather.py` · `SiteWeather._one_call_is_due`; `bot/services/site_weather.py` · `ONE_CALL_PAUSE_S`; `bot/services/site_weather.py` · `ONE_CALL_DAY_CAP` |
| G10 | Два вызова на место, ещё по одному на каждое новое предупреждение: не больше трёх, потом они 6 часов в памяти. | `bot/services/site_weather.py` · `SiteWeather._from_one_call`; `bot/services/site_weather.py` · `SiteWeather._alerts_of` |
| G11 | Два вызова на место: погода сейчас и прогноз. Предупреждений и ультрафиолета у бесплатного ключа нет. | `bot/services/site_weather.py` · `SiteWeather._from_free` |
| G12 | Поля выбраны по именам. Как есть ответ отдавать нельзя: в One Call ссылки `next` и `prev` содержат ключ. Названия города и текстов предупреждений в ответе тоже нет. К виду сцены числа приводит страница. | `bot/services/site_weather.py` · `SiteWeather.answer`; `bot/services/site_weather.py` · `_pick` |
| G13 | Отвергнутый ключ снова пробуют через 10 минут. | `bot/services/site_weather.py` · `RETRY_REFUSED_S` |
| G14 | На всё про всё 8 секунд, на соединение 2,5: у OpenWeather несколько адресов, и повтор часто попадает на другой. Непонятный ответ — тоже 502. В журнал идёт вид ошибки и ничего больше: в адресе запроса ключ и место. | `bot/services/site_weather.py` · `ask`; `bot/services/site_weather.py` · `NoAnswer` |
| G15 | Прежний ответ nginx отдаёт и тогда, когда бот перезапускается. Возраст проверяет страница. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather` |
| G16 | Страница спрашивает Open-Meteo одновременно с ботом, поэтому гость не ждёт. Из него же она берёт то, чего у OpenWeather нет: глубину снега, дым и пыль. | `bot/core/web_server.py` · `WebAppServer.handle_site_weather` |

## Как проверено

| Шаг | Тесты |
|---|---|
| S1 | `tests/integration/test_site_weather.py::TestTheDashboardsRoutes`; `tests/e2e/test_dashboard_playwright.py::TestSiteWeatherSettings` |
| S2 | `tests/unit/test_token_envelope.py`; `tests/e2e/test_dashboard_playwright.py::TestSiteWeatherSettings::test_the_browser_seals_and_the_site_gets_its_weather`; `tests/e2e/test_dashboard_playwright.py::TestSiteWeatherSettings::test_a_bot_token_never_leaves_the_page` |
| S3 | `tests/integration/test_site_weather.py::TestApply::test_what_is_not_a_key`; `tests/integration/test_site_weather.py::TestAsk` |
| S4 | `tests/integration/test_site_weather.py::TestApply::test_no_answer_changes_nothing` |
| S5 | `tests/integration/test_site_weather.py::TestApply::test_a_good_key_is_checked_and_kept` |
| S6 | `tests/integration/test_site_weather.py::TestApply::test_a_working_key_is_not_changed_for_a_refused_one` |
| S7 | `tests/integration/test_site_weather.py::TestApply::test_the_key_is_in_its_file_and_nowhere_else` |
| S8 | `tests/integration/test_site_weather.py::TestApply::test_a_key_that_is_not_active_yet_waits`; `tests/integration/test_site_weather.py::TestAnswer::test_a_waiting_key_turns_on_by_itself` |
| S9 | `tests/integration/test_site_weather.py::TestStatus` |
| S10, S11 | `tests/integration/test_site_weather.py::TestClear`; `tests/e2e/test_dashboard_playwright.py::TestSiteWeatherSettings::test_the_key_is_taken_away` |
| G1 | `tests/integration/test_site_weather.py::TestTheSitesRoute::test_what_is_not_a_place` |
| G4 | `tests/integration/test_site_weather.py::TestTheSitesRoute::test_no_trace_of_the_place_in_the_logs`; `tests/integration/test_site_weather.py::TestTheSitesRoute::test_a_queue_is_refused_at_once` |
| G5, G6 | `tests/integration/test_site_weather.py::TestTheSitesRoute::test_through_a_proxy_there_is_no_such_route`; `tests/integration/test_site_weather.py::TestTheSitesRoute::test_without_a_key_there_is_no_such_route` |
| G7, G8 | `tests/integration/test_site_weather.py::TestAnswer::test_the_minutes_cap`; `tests/integration/test_site_weather.py::TestAnswer::test_openweathers_own_limit` |
| G9 | `tests/integration/test_site_weather.py::TestAnswer::test_no_subscription_is_remembered`; `tests/integration/test_site_weather.py::TestAnswer::test_one_call_that_fails_gives_way_to_the_free_weather`; `tests/integration/test_site_weather.py::TestAnswer::test_the_days_cap_holds_across_a_restart` |
| G10 | `tests/integration/test_site_weather.py::TestAnswer::test_one_call_with_its_alerts`; `tests/integration/test_site_weather.py::TestAnswer::test_a_warning_that_does_not_come_is_left_out` |
| G11, G12 | `tests/integration/test_site_weather.py::TestAnswer::test_a_free_key`; `tests/integration/test_site_weather.py::TestAnswer::test_an_answer_of_another_shape_is_no_answer` |
| G13 | `tests/integration/test_site_weather.py::TestAnswer::test_a_refused_key_is_left_alone_for_a_while` |
| G14 | `tests/integration/test_site_weather.py::TestAsk`; `tests/integration/test_site_weather.py::TestTheSitesRoute::test_what_the_page_is_told` |

## Пробелы в тестах

- G2, G3, G15 — nginx в тестах бота не участвует. Его кусок лежит в проекте сайта; 26.12.2026 он проверен на стенде: nginx 1.24, этот код и поддельный OpenWeather.
- G10, G11 — ответы OpenWeather в тестах составлены по его документации. С настоящим ключом бот ещё не работал.
- G16 — страница сайта в этом репозитории не лежит; её тесты — в проекте сайта.
