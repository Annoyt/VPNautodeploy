# 06. Как приложение получает подписку

Приложение пользователя (NekoVPN, FlClash, Clash Mi, Hiddify, Karing) само запрашивает `GET /sub/<token>`: по расписанию, по кнопке «Обновить» или сразу после добавления подписки. Бот находит пользователя по токену, узнаёт сеть запроса, строит порядок протоколов и отдаёт профиль в формате этого клиента с заголовками. Заканчивается ответом 200 с профилем или отказом 404, 410, 403, 503.
Кнопка карточки ключа ведёт не на /sub, а на страницы `/open/<token>` и `/app/<token>` (часть 4): с них приложение добавляет ту же подписку в форме Clash.
Когда VPN в приложении включён, обновление и SOS идут через ядро, по правилам полученного профиля (часть 5): им нужен путь и тогда, когда ни один сервер не отвечает.
Решения DPIMonitor о понижениях описаны в [11-monitoring-dpi.md](11-monitoring-dpi.md), учёт трафика — в [10-traffic-accounting.md](10-traffic-accounting.md).

## Схема: часть 1

Запрос, статус и сеть клиента.

```mermaid
flowchart TD
    A1["Приложение: GET /sub/токен"] --> A2{"Токен чей-то?"}
    A2 -->|нет| A3["404 Not found"]
    A2 -->|да| A4{"Статус demo, paid, support_topic?"}
    A4 -->|нет| A5["410 Subscription inactive"]
    A4 -->|да| A6{"mode=abroad, не clash-proxies?"}
    A6 -->|да| A7{"Платящий для RU-зоны?"}
    A7 -->|нет| A8["403 RU-zone: paid only"]
    A7 -->|да| A9{"RU-выход настроен?"}
    A9 -->|нет| A10["404 RU-zone not available"]
    A9 -->|да| A11["Адрес клиента из заголовков"]
    A6 -->|нет| A11
    A11 --> A12{"Адрес наш?"}
    A12 -->|да| A16["Сеть не записывается"]
    A12 -->|нет| A13["Геолокация: страна, ASN, город"]
    A13 --> A14{"ASN Cloudflare?"}
    A14 -->|да| A16
    A14 -->|нет| A15{"Запрос профиля, не clash-proxies?"}
    A15 -->|да| A17["users.last_* и строка sub_fetches"]
    A15 -->|нет| A18["Порядок протоколов: часть 2"]
    A16 --> A18
    A17 --> A18
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class A1 ext
```

## Схема: часть 2

Порядок протоколов: тот же расчёт, что для карточки ключа.

```mermaid
flowchart TD
    B1["Сеть запроса или сохранённая"] --> B2["Включённые протоколы оператора"]
    B2 --> B3{"Порядок для ASN задан?"}
    B3 -->|да| B6["Наложить порядок на включённые"]
    B3 -->|нет| B4{"Порядок для страны есть?"}
    B4 -->|да| B6
    B4 -->|нет| B5["Глобальный порядок оператора"]
    B6 --> B7{"Локдаун или emergency=1?"}
    B5 --> B7
    B7 -->|да| B8["Порядок локдауна: ws первым"]
    B7 -->|нет| B9["Понижения DPIMonitor и ручные в хвост"]
    B8 --> B9
    B9 --> B10{"Статус paid или support_topic?"}
    B10 -->|да| B11["Все протоколы порядка"]
    B10 -->|нет| B12["Только free: stls, ws, hy2"]
    B11 --> B13["Формат и заголовки: часть 3"]
    B12 --> B13
```

## Схема: часть 3

Формат профиля и заголовки ответа.

```mermaid
flowchart TD
    C1{"format=clash-proxies?"} -->|да| C2["Только список серверов, no-store"]
    C1 -->|нет| C3{"Статус paid или support_topic?"}
    C3 -->|да| C4["DE в фоне: плательщику до срока добавить клиента, иначе снять"]
    C3 -->|нет| C5{"User-Agent NekoVPN/v…?"}
    C4 --> C5
    C5 -->|да| C6["Фон: client_apps, демо до 10 ГБ"]
    C5 -->|нет| C7{"mode=abroad?"}
    C6 --> C7
    C7 -->|да| C8{"format=clash?"}
    C8 -->|да| C9["Clash RU-зоны"]
    C8 -->|нет| C10["sing-box RU-зоны"]
    C9 --> C11{"Профиль RU-зоны собран?"}
    C10 --> C11
    C11 -->|нет| C12["503 RU-zone not available"]
    C11 -->|да| C20
    C7 -->|нет| C13{"Какой формат?"}
    C13 -->|clash| C14["Clash: понижения сети и личные"]
    C13 -->|links или UA Happ| C15["Ссылки построчно, text/plain"]
    C13 -->|xray| C16["Xray JSON"]
    C13 -->|иначе| C17{"User-Agent Hiddify?"}
    C17 -->|да| C18["sing-box: понижения сети, метка §hide§"]
    C17 -->|нет| C19["sing-box: понижения сети и личные"]
    C14 --> C25{"NekoVPN ждёт первым сервер, юнит несёт пользователя?"}
    C25 -->|да| C26["Плюс сервер прямо на exit, мимо entry"]
    C25 -->|нет| C20["profile-update-interval и profile-title"]
    C26 --> C20
    C15 --> C20
    C16 --> C20
    C18 --> C20
    C19 --> C20
    C20 --> C21{"format=clash?"}
    C21 -->|да| C22["content-disposition, nekovpn-mirrors, nekovpn-plan"]
    C21 -->|нет| C23["Панель exit: трафик ключа"]
    C22 --> C23
    C23 --> C24["subscription-userinfo, ответ 200"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class C4,C23 ext
```

## Схема: часть 4

Страницы, которые открывает кнопка карточки ключа: `/open`, `/app`, `/apk`, `/neko/windows`.

```mermaid
flowchart TD
    D1["Кнопка «Подключить» на Android"] --> D2["GET /open/токен"]
    D2 --> D3{"Токен чей-то?"}
    D3 -->|нет| D4["404 Not found"]
    D3 -->|да| D5{"Статус demo, paid, support_topic?"}
    D5 -->|нет| D6["410 Subscription inactive"]
    D5 -->|да| D7{"Публичный адрес бота известен?"}
    D7 -->|нет| D8["503 Not configured"]
    D7 -->|да| D9["Страница: кнопка для Android или компьютера и копирование"]
    D9 --> D10{"NekoVPN установлен?"}
    D10 -->|да| D11["NekoVPN: «Добавить профиль?»"]
    D10 -->|нет| D13["GET /app/токен или /app"]
    D12["Кнопка «Подключить»: iPhone, компьютер"] --> D13
    D13 --> D14{"Токен в пути?"}
    D14 -->|да| D15{"Токен чей-то, статус с ключом?"}
    D15 -->|нет| D16["404 или 410"]
    D15 -->|да| D17["Язык и подписка пользователя"]
    D14 -->|нет| D18["Язык по Accept-Language"]
    D17 --> D19["GitHub: последний релиз, кэш"]
    D18 --> D19
    D19 --> D20["Страница выбора: раздел устройства открыт"]
    D20 --> D21["Скачать: GET /apk или /neko/windows, 302"]
    D21 --> D22["GitHub: APK, установщик Windows или страница релизов"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class D11,D19,D22 ext
```

## Схема: часть 5

Дорога приложения к нашим адресам, пока VPN включён: обновление подписки и SOS.

```mermaid
flowchart TD
    E1["VPN включён, приложению нужен наш адрес: обновление или SOS"] --> E2["Следующий адрес: свой у профиля, потом запасные"]
    E2 --> E3{"Это хост entry?"}
    E3 -->|да| E7["Напрямую, мимо VPN"]
    E3 -->|"нет, зеркало"| E4["Скрытая группа Own: серверы Cascade и та же проверка"]
    E4 --> E5{"Хоть один сервер отвечает?"}
    E5 -->|да| E6["Через первый живой сервер"]
    E5 -->|"нет, туннель мёртв"| E7
    E7 --> E8["Имя адреса спрашивается мимо туннеля"]
    E6 --> E9{"Ответ пришёл за 20 с?"}
    E8 --> E9
    E9 -->|да| E10["Новый профиль (часть 1) или SOS принят"]
    E9 -->|нет| E11{"Адреса ещё есть?"}
    E11 -->|да| E2
    E11 -->|нет| E12["Отказ, прежний профиль остаётся"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class E1,E2,E9,E11,E12 ext
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Приложение запрашивает `GET /sub/<token>`: после добавления подписки, по «Обновить» и по расписанию (NekoVPN берёт интервал из заголовка, C20). Маршрут публичный: токен в пути и есть пропуск. | `bot/core/web_server.py` · `WebAppServer._setup_routes`; `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A2 | Токен — первые 32 hex-символа HMAC-SHA256 от uuid на закреплённом секрете подписки (§54). Строка другой формы отбрасывается без поиска; иначе перебор пользователей с uuid и сравнение за постоянное время. | `bot/services/subscription.py` · `SubscriptionService.find_user_by_token`; `bot/services/subscription.py` · `SubscriptionService.derive_token` |
| A3 | Токен ничей: 404 с телом «Not found», снаружи не видно, какие токены существуют. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A4 | Профиль отдаётся только статусам `demo`, `paid`, `support_topic`. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A5 | Любой другой статус (new, banned, rejected…): 410, клиент перестаёт обновлять профиль. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A6 | `?mode=abroad` (RU-зона, §36) проверяется раньше, чем запрос что-либо запишет о сети. При `format=clash-proxies` режим не действует, другие значения `mode` дают обычный профиль. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A7 | Правило RU-зоны (нужен uuid): `paid`, если дата оплаты не прошла (пустая дата — без срока); `support_topic` — с непрошедшей датой, а без даты — если прежний статус был paid. | `bot/services/ru_exit.py` · `is_eligible` |
| A8 | 403 «RU-zone: paid subscription only». Домашний профиль под этим адресом не отдаётся, у FlClash остаётся прежний. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A9 | Настройки RU-выхода из app_settings `ru_exit`: порт, SNI, ключ Reality. | `bot/services/ru_exit.py` · `load_ru_exit` |
| A10 | Выход не настроен: 404 «RU-zone is not available». | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A11 | Адрес клиента: первый адрес `X-Forwarded-For`, иначе `X-Real-IP`, иначе адрес соединения. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A12 | Адрес наш: внутренние сети (loopback, RFC 1918 с докер-мостами, CGNAT, link-local, IPv6 ULA) или IP узла из настроек ENTRY_NODE_IP, ENTRY_PUBLIC_HOST, EXIT_NODE_IP, HY2_HOST, FALLBACK_NODE_HOST (имена хостов не резолвятся). Так приходит обновление через туннель: геолокация не запрашивается, иначе ASN хостера попал бы пользователю и в правила DPIMonitor. | `bot/core/web_server.py` · `WebAppServer._is_own_address`; `bot/core/web_server.py` · `_INTERNAL_NETS`; `bot/core/web_server.py` · `_OWN_NODE_SETTINGS` |
| A13 | Страна, ASN, город и координаты по базам db-ip, в потоке. Ошибка поиска означает «сеть неизвестна». | `bot/services/geoip.py` · `lookup`; `bot/services/geoip.py` · `lookup_asn`; `bot/services/geoip.py` · `lookup_city` |
| A14 | AS13335 (Cloudflare: запасной домен подписки или WARP у пользователя) — промежуточный узел, а не сеть клиента. Всё найденное обнуляется, как для нашего адреса (§39). | `bot/core/web_server.py` · `CDN_HOP_ASNS`; `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A15 | Записывает только запрос профиля. `format=clash-proxies` (обновление провайдера Clash-профиля, до раза в 10 минут) сеть только читает: она упорядочивает серверы, но не сохраняется. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A16 | О сети ничего не записано. Порядок строится по сохранённым у пользователя last_asn и last_country. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A17 | Если страна, ASN или город сменились, у пользователя сохраняются last_country, last_asn, last_city, last_lat, last_lon: по ним работают карточка ключа и отчёты. Если сеть известна, пишется строка `sub_fetches` (страна, ASN, город, координаты): тепловая карта, карта и «возраст /sub» в отчётах о сбоях. | `bot/core/repositories/user.py` · `UserRepository.save`; `bot/core/web_server.py` · `WebAppServer._record_sub_fetch` |
| A18 | Сеть запроса (или пусто) передаётся в расчёт порядка, часть 2. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| B1 | Порядок считает тот же метод, что и для карточки ключа. ASN и страна запроса важнее сохранённых у пользователя; без них берутся сохранённые. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order` |
| B2 | Включённые протоколы из app_settings `cascade_protocol_order` (редактор дашборда). Без настройки — hy2t, stls, ws, hy2, reality; xhr включает только оператор. Протокол из кода, которого нет в сохранённой настройке, добавляется в конец включённым, а xhr — выключенным. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_config`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.DEFAULT_CASCADE_ORDER`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.OPT_IN_PROTOCOLS` |
| B3 | Порядок оператора для ASN (app_settings `cascade_by_asn`): настройка под конкретного оператора связи, она важнее страны. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_asn_cascade` |
| B4 | Порядок для страны: app_settings `cascade_by_country` (ключ страны, иначе `default`), иначе встроенные лестницы. Везде первым hy2t; дальше в RU, BY, IR, CN — stls и ws, в KZ, UA, KG, AM, GE — reality и hy2. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_country_cascade`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.COUNTRY_CASCADE_DEFAULTS` |
| B5 | Нет ни настройки ASN, ни страны: включённые протоколы в порядке оператора. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order` |
| B6 | Из выбранного порядка остаются только включённые протоколы; включённые, которых в нём нет, идут следом в порядке оператора. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order` |
| B7 | `?emergency=1` (ровно «1», не для clash-proxies; аварийные ссылки /sos) или активный локдаун из app_settings `lockdown_mode`. | `bot/services/lockdown.py` · `is_lockdown_active`; `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| B8 | Порядок проецируется на порядок локдауна (app_settings `cascade_lockdown`, по умолчанию ws, stls, xhr, reality, hy2, hy2t): набор тот же, меняется только порядок. Если включён `lockdown_front_evidence` и в этом ASN за сутки не видно, что CDN проходит, ws встаёт после прямых TCP-протоколов. | `bot/services/lockdown.py` · `load_lockdown_order`; `bot/services/lockdown.py` · `apply_lockdown_order`; `bot/services/lockdown.py` · `front_evidence_enabled`; `bot/services/lockdown.py` · `fronted_passes` |
| B9 | Понижения DPIMonitor (app_settings `cascade_auto`: общие и для этого ASN) и ручные `/cascade demote` (app_settings `cascade_manual`) уходят в хвост с сохранением порядка, ничего не удаляется. Битые данные читаются как «ничего не понижено». Личные понижения порядок не меняют (C14, C19). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_auto_demotions`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._manual_demotions`; `bot/services/cascade_manual.py` · `demoted_for` |
| B10 | Платящий тариф — статус `paid` или `support_topic`, в том числе демо-пользователь, пока у него открыт тикет (§36). Дата оплаты здесь не проверяется. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.PAID_USER_STATUSES` |
| B11 | Остаются все протоколы порядка. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order` |
| B12 | Остаются только бесплатные: stls, ws, hy2 (без hy2t, reality, xhr). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.PROTOCOL_TIER` |
| B13 | Готовый порядок идёт в построение профиля, часть 3. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C1 | `format=clash-proxies` — обновление провайдеров Clash-профиля: канал emergency раз в 10 минут, зеркала и телеметрия p-протокол раз в час (§32, §34). | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C2 | Ответ — только список proxies в порядке протоколов, text/plain, `cache-control: no-store`. `only=<протокол>` оставляет сервер одного протокола (`de` — резерв), `channel` только пишется в лог. Ни записи, ни запроса к панели, ни заголовков профиля. | `bot/services/subscription.py` · `SubscriptionService.build_clash_proxies` |
| C3 | Статусы `paid` и `support_topic`: фоновый вызов DE-резерва (C4). Сервер DE в профиле — только плательщику и только пока срок не прошёл (без даты — без ограничения, как в меню): истёкший плательщик сохраняет статус `paid`, а у клиента на DE своего срока нет. `support_topic` — тикет плательщика, если есть срок или до тикета был `paid` (правило RU-зоны); демо с открытым тикетом сервера не получает. | `bot/services/fallback_node.py` · `FALLBACK_ALLOWED_STATUSES`; `bot/services/fallback_node.py` · `reserve_allowed`; `bot/services/user_status.py` · `is_payer`; `bot/services/user_status.py` · `lapsed` |
| C4 | В фоне, ответ этого не ждёт: плательщику, пока срок не прошёл, клиент с тем же uuid добавляется на панель DE-резерва; истёкшему плательщику и демо с открытым тикетом — снимается с неё (delClient), если он там есть; после оплаты следующий запрос добавит его снова. Клиентов тех, чьё приложение профиль больше не запрашивает, снимает часовая зачистка ([09](09-payments.md), D16). Не больше одного вызова на uuid, отдельный поток. Определённый ответ панели помнится 10 минут, сбой не запоминается, молчащая панель пропускается 60 секунд. Отказ панели во входе пишется в bot.log её кодом ответа. Квоты и срока у клиента на DE нет. | `bot/core/web_server.py` · `WebAppServer._schedule_fallback_provisioning`; `bot/services/fallback_node.py` · `FallbackNodeService.sync_client`; `bot/services/fallback_node.py` · `reserve_closed`; `bot/services/fallback_node.py` · `FallbackNodeService.ensure_client`; `bot/services/fallback_node.py` · `FallbackNodeService.drop_client` |
| C5 | User-Agent начинается с `NekoVPN/v<версия>`. FlClash и самопроверка NekoVPN-selftest не считаются. | `bot/services/demo_tiers.py` · `neko_app_version` |
| C6 | В фоне: строка `client_apps` (версия, время). Если приложение прислало `neko_mode` (NekoVPN с 0.9.5-neko.2: cascade, auto, pick:<сервер>, server, zone), он запоминается в `client_modes` и виден в карточке пользователя на дашборде; server — ручной выбор без подстраховки (§79). Демо-ключ с квотой ниже DEMO_TRAFFIC_GB (10 ГБ) поднимается до неё на панели и в users.quota_gb (§43). | `bot/core/web_server.py` · `WebAppServer._schedule_neko_app`; `bot/services/demo_tiers.py` · `mark_app_seen`; `bot/services/client_mode.py` · `record`; `bot/services/demo_tiers.py` · `grant_app_allowance` |
| C7 | RU-зона, уже допущенная в A6–A10. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C8 | `format=clash` даёт Clash, любой другой формат (и без формата) — sing-box. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C9 | Clash RU-зоны: российские сайты через RU-zone (VLESS-Reality на российский адрес entry), остальное напрямую. | `bot/services/subscription.py` · `SubscriptionService.build_abroad_clash_config` |
| C10 | sing-box с тем же разделением. Hiddify его правила маршрутизации не применяет. | `bot/services/subscription.py` · `SubscriptionService.build_abroad_singbox_config` |
| C11 | Профиль RU-зоны не собирается без uuid или адреса выхода. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C12 | 503: под адресом RU-зоны никогда не отдаётся домашний профиль. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C13 | Формат выбирается по `?format` и User-Agent. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C14 | Clash (NekoVPN, FlClash, Clash Mi). Понижены протоколы DPIMonitor и ручные для сети плюс личные (клиент пользователя перестал через них проходить): их нет в Cascade и Auto, они остаются в ручном выборе VPN и уходят в конец Calls; понижение всех протоколов не убирает ничего. Ручной выбор в VPN — не голый сервер, а группа «сервер → Cascade» на каждый сервер: выбранный руками сервер работает, пока отвечает, потом трафик берёт Cascade; копий каналов в VPN нет (§79). xhr — только для NekoVPN. Двойники `-sf` (§62) — для NekoVPN не ниже NEKO_SF_MIN_VERSION, если заданы SF_REALITY_PORT или SF_STLS_PORT. Тестерам при `probe_big_testers` = 1 группы проверяются через /probe-big. DNS: российские имена — у Яндекса, остальные через туннель (§85). Наши адреса доступны и при мёртвом туннеле (часть 5). Локдаун или emergency=1: все имена через туннель, кроме серверов и наших адресов; платящим в конце SSH-серверы exit. | `bot/services/subscription.py` · `SubscriptionService.build_clash_config`; `bot/services/subscription.py` · `SubscriptionService._clash_manual_picks`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_auto_demotions`; `bot/services/personal_demotion.py` · `personal_dark`; `bot/services/subscription.py` · `SubscriptionService.server_first_for`; `bot/core/web_server.py` · `WebAppServer._big_check_for` |
| C15 | `format=links`, либо без формата и с «happ» в User-Agent: ссылки vless://, hysteria2://, vmess://, ss:// построчно, text/plain; платящим, пока срок не прошёл, — ссылка на DE. Порядок из части 2, понижения и DNS локдауна здесь не применяются. | `bot/services/subscription.py` · `SubscriptionService.build_links` |
| C16 | `format=xray`: Xray JSON из Reality, ws, xhr и DE для платящих до срока. hy2 и ShadowTLS xray не умеет, их нет. | `bot/services/subscription.py` · `SubscriptionService.build_xray_config` |
| C17 | Всё остальное (без формата и не Happ, или неизвестный формат) — sing-box JSON. «hiddify» в User-Agent включает ветку Hiddify. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C18 | Hiddify выбрасывает группы профиля, поэтому пониженные серверы помечаются §hide§ (только пока видимыми остаются хотя бы два), фронт ShadowTLS помечается всегда. Только понижения сети: личная телеметрия пришла с другого устройства. | `bot/services/subscription.py` · `SubscriptionService.build_singbox_config`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_auto_demotions` |
| C19 | sing-box для остальных (Karing и др.): понижения сети и личные уходят из `auto`, остаются в ручном `proxy` и в конце `calls`. Серверов xhr в sing-box нет. DNS: российские имена — у местного резолвера, остальные через туннель (§85). Наши адреса доступны и при мёртвом туннеле (E3, E4). Локдаун или emergency=1: все имена через туннель, кроме серверов и наших адресов; платящим в конце SSH-серверы exit. | `bot/services/subscription.py` · `SubscriptionService.build_singbox_config`; `bot/services/personal_demotion.py` · `personal_dark` |
| C20 | `profile-update-interval: 6` (часов). `profile-title`: «NekoVPN RU-zone» для RU-зоны, «NekoVPN SOS» для emergency=1, иначе «NekoVPN». | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C21 | Clash-профиль: `format=clash`, в том числе RU-зоны. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C22 | `content-disposition`: файл NekoVPN.yaml (NekoVPN-RU-zone.yaml, NekoVPN-SOS.yaml), по нему Clash называет профиль. `nekovpn-mirrors`: этот же профиль на каждом https-зеркале SUB_MIRROR_URLS (§39). `nekovpn-plan`: `plan=paid` или демо с обеими квотами (§46). | `bot/core/web_server.py` · `WebAppServer._profile_mirror_urls`; `bot/services/subscription.py` · `SubscriptionService.mirror_bases`; `bot/services/demo_tiers.py` · `plan_header` |
| C23 | Трафик ключа читается с панели exit прямо в запросе, не в фоне. | `bot/services/xui_service.py` · `XUIService.get_client_traffic` |
| C24 | `subscription-userinfo`: upload=0, download — отправлено и получено по панели, total — users.quota_gb в байтах, expire — дата оплаты. Ошибка — заголовок пропускается. Clash и ссылки уходят как text/plain, sing-box и Xray — как JSON. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C25 | Сервер прямо на exit (§81) получает только NekoVPN версии `NEKO_SF_MIN_VERSION` и новее, если заданы `SF_EXIT_HOST`, `SF_EXIT_PORT`, `SF_EXIT_UNIT`, юнит по последнему отчёту агента работает и несёт этого пользователя: тот же список `unit_testers` (chat_id или слово `paid` — платящие до срока), что получает агент. Сбой чтения — профиль без этого сервера. | `bot/services/exit_direct.py` · `server_for`; `bot/services/units.py` · `carries`; `bot/services/units.py` · `running_public`; `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C26 | `<имя>-exit-sf`: VLESS + Reality юнита за фронтом «первым говорит сервер» на exit. В Cascade и Auto — сразу после близнецов `-sf`, в Calls — после hy2 (несёт UDP, а ShadowTLS нет), в VPN — «exit-sf → Cascade». Понижений и телеметрии у него нет. | `bot/services/subscription.py` · `SubscriptionService._with_exit_direct` |
| D1 | Карточка ключа на Android: «📲 Подключить» ведёт на `/open/<token>`. Туда же, на любом устройстве, ведут «📲 Открыть в NekoVPN» из `/start app` и сообщения о выпуске. | `bot/services/neko_client.py` · `connect_button_row`; `bot/services/neko_client.py` · `connect_url`; `bot/services/neko_client.py` · `open_page_url` |
| D2 | Страница одного нажатия для NekoVPN (§38). | `bot/core/web_server.py` · `WebAppServer.handle_open` |
| D3 | Тот же поиск токена, что у /sub. | `bot/services/subscription.py` · `SubscriptionService.find_user_by_token` |
| D4 | 404 «Not found». | `bot/core/web_server.py` · `WebAppServer.handle_open` |
| D5 | Те же статусы, что у /sub. | `bot/services/neko_client.py` · `KEY_STATUSES` |
| D6 | 410 «Subscription inactive». | `bot/core/web_server.py` · `WebAppServer.handle_open` |
| D7 | Адрес Clash-профиля строится из публичного адреса бота (SUB_PUBLIC_URL, иначе WEBAPP_URL). | `bot/services/neko_client.py` · `profile_url`; `bot/utils/public_url.py` · `public_base_url` |
| D8 | Адреса нет: 503 «Not configured». | `bot/core/web_server.py` · `WebAppServer.handle_open` |
| D9 | На компьютере (по User-Agent) кнопка — сама ссылка `nekovpn://install-config`: intent его браузеры не понимают, а сюда ведёт и «Нужна подписка» из приложения для Windows (§84). На телефоне кнопка — Android intent на `nekovpn://install-config` с Clash-профилем `/sub/<token>?format=clash`, ниже ссылка «Скачать NekoVPN» на `/app/<token>` и поле для копирования. Сам в приложение не переходит. Заголовки: no-store, no-referrer, noindex, запрет фреймов, CSP с единственным скриптом по хешу. | `bot/services/neko_client.py` · `render_open_page`; `bot/services/neko_client.py` · `intent_link`; `bot/services/neko_client.py` · `OPEN_PAGE_SCRIPT` |
| D10 | Решает Android: приложение есть — открывается оно, нет — Chrome идёт по запасной ссылке intent на `/app/<token>`. | `bot/services/neko_client.py` · `intent_link`; `bot/services/neko_client.py` · `download_page_url` |
| D11 | Приложение (пакет com.nekovpn.client, схема nekovpn) спрашивает «Добавить профиль?» и загружает `/sub/<token>?format=clash` (часть 1, A1). | `bot/services/neko_client.py` · `PACKAGE`; `bot/services/neko_client.py` · `SCHEME` |
| D12 | Карточка ключа на iPhone и компьютере: «📲 Подключить» ведёт на `/app/<token>` (§72). Без токена `/app` открывают ссылки из демо-текстов. | `bot/services/neko_client.py` · `connect_url`; `bot/services/neko_client.py` · `download_page_url` |
| D13 | Страница выбора приложения (§45). | `bot/core/web_server.py` · `WebAppServer.handle_app` |
| D14 | С токеном или без. | `bot/core/web_server.py` · `WebAppServer.handle_app` |
| D15 | Тот же поиск токена и те же статусы, что у /sub. | `bot/services/subscription.py` · `SubscriptionService.find_user_by_token`; `bot/services/neko_client.py` · `KEY_STATUSES` |
| D16 | 404 или 410, как у /sub. | `bot/core/web_server.py` · `WebAppServer.handle_app` |
| D17 | Язык берётся у пользователя. На странице у каждого приложения будет «Добавить подписку» на его Clash-профиль: NekoVPN — intent с возвратом на эту же страницу, на компьютере `nekovpn://install-config`, FlClash — `clash://install-config`, Clash Mi — `clashmi://install-config` с `overwrite=false`; ниже адрес профиля для копирования. Строка о демо-квотах — только для демо. | `bot/services/neko_client.py` · `profile_url`; `bot/services/neko_client.py` · `flclash_link`; `bot/services/neko_client.py` · `clash_mi_link`; `bot/services/demo_tiers.py` · `demo_traffic_gb` |
| D18 | Без токена язык английский, если Accept-Language есть и не начинается с ru. Вместо ссылок — подсказка взять подписку в боте, плюс строка о демо-квотах. | `bot/core/web_server.py` · `WebAppServer.handle_app` |
| D19 | Последний выпуск NekoVPN с GitHub (не черновик, тег v…-neko.N, есть APK arm64-v8a) и отдельно последний установщик Windows: выпуск только для телефонов его не убирает. Ответ помнится 10 минут, ошибка — 1 минуту. | `bot/services/neko_client.py` · `ReleaseCache.get`; `bot/services/neko_client.py` · `pick_release` |
| D20 | Разделы Android (NekoVPN, FlClash), iPhone (Clash Mi), компьютер (NekoVPN для Windows, FlClash для macOS и Linux; пока установщика ни в одном выпуске нет — только FlClash); раздел устройства из User-Agent открыт. Заголовки как у /open, но без скриптов. | `bot/services/neko_client.py` · `render_download_page`; `bot/services/neko_client.py` · `platform_of`; `bot/core/web_server.py` · `WebAppServer._PAGE_HEADERS` |
| D21 | `GET /apk?abi=…` — постоянная ссылка на свежий APK, `GET /neko/windows` — на установщик для Windows: 302 без кэша. | `bot/core/web_server.py` · `WebAppServer.handle_apk`; `bot/services/neko_client.py` · `apk_redirect`; `bot/core/web_server.py` · `WebAppServer.handle_windows`; `bot/services/neko_client.py` · `windows_redirect` |
| D22 | APK нужной сборки (по умолчанию arm64-v8a), установщик `…-windows-x64-setup.exe` или, если GitHub не ответил, страница релизов. | `bot/services/neko_client.py` · `apk_redirect`; `bot/services/neko_client.py` · `RELEASES_URL` |
| E1 | Обновление (по расписанию C20 или по кнопке) и SOS ([07](07-not-working-sos.md), B1). При включённом VPN приложение отдаёт такой запрос своему ядру, и дорогу выбирают правила профиля. | `bot/core/web_server.py` · `WebAppServer.handle_subscription`; `bot/core/web_server.py` · `WebAppServer.handle_neko_sos` |
| E2 | Приложение берёт адреса по одному, до первого ответа: адрес самого профиля (с 23.12.2026 это зеркало за Cloudflare, §81), зеркала из `nekovpn-mirrors` (C22; среди них entry), а для SOS ещё адреса подписанных настроек (§40). | `bot/core/web_server.py` · `WebAppServer._profile_mirror_urls`; `bot/core/web_server.py` · `WebAppServer.handle_neko_settings` |
| E3 | Наши хосты берутся из SUB_PUBLIC_URL и SUB_MIRROR_URLS. Правила для них стоят в профиле первыми: любое правило, которому нужен адрес, спросило бы имя через туннель и при мёртвом туннеле не дождалось бы. Хост entry (ENTRY_PUBLIC_HOST) — российский адрес, exit до него доходит не всегда (§59, §64), поэтому он всегда напрямую. Правила только для TCP: UDP идёт как раньше, в Calls. | `bot/services/subscription.py` · `SubscriptionService.own_hosts`; `bot/services/subscription.py` · `SubscriptionService._own_host_rules`; `bot/utils/public_url.py` · `entry_public_host` |
| E4 | Clash: группа Own (`fallback`, `hidden` — в приложении не видна): `PASS`, за ним те же серверы и каналы, что в Cascade, и тот же адрес проверки. sing-box: urltest `own`, серверы по порядку, `direct` последним; проверяет, когда к нему обратились, а прошлой проверке больше 30 с. | `bot/services/subscription.py` · `SubscriptionService.build_clash_config`; `bot/services/subscription.py` · `SubscriptionService.build_singbox_config` |
| E5 | Решает последняя проверка. `PASS` её не проходит никогда, поэтому группа отвечает `PASS`, только когда не отвечает никто. Замер 25.12.2026: Clash замечает смерть туннеля через 12–18 с, если приложения всё время открывают соединения, иначе при следующей проверке (до 3 минут); до этого, как и в первые 5 с после включения, запрос к зеркалу падает через 5 с, и приложение идёт на адрес entry. sing-box: первый запрос падает, через 20–45 с дорога уже прямая и остаётся такой до перезапуска. | `bot/services/subscription.py` · `SubscriptionService.build_clash_config` |
| E6 | Провайдер видит только адрес сервера. Какой сервер выбран в VPN руками, здесь не важно. | `bot/services/subscription.py` · `SubscriptionService.build_clash_config` |
| E7 | Clash: выбор `PASS` — это «правило не подошло», и следующее пускает хост DIRECT. Если сервера нет ни одного, остаётся только DIRECT. | `bot/services/subscription.py` · `SubscriptionService._own_host_rules` |
| E8 | Clash: у `direct-nameserver` (Яндекс), в локдауне и при emergency=1 — у тех же резолверов, что имена серверов: 1.1.1.1 напрямую и системный. sing-box: у местного резолвера, при любом туннеле. | `bot/services/subscription.py` · `SubscriptionService.build_clash_config`; `bot/services/subscription.py` · `SubscriptionService.build_singbox_config` |
| E9 | На каждый адрес у приложения 20 с и одна попытка. | `bot/core/web_server.py` · `WebAppServer._profile_mirror_urls` |
| E10 | Ответ бота — часть 1 этой схемы, у SOS — часть 2 схемы [07](07-not-working-sos.md). | `bot/core/web_server.py` · `WebAppServer.handle_subscription`; `bot/core/web_server.py` · `WebAppServer.handle_neko_sos` |
| E11 | Очередь адресов из E2. | `bot/core/web_server.py` · `WebAppServer._profile_mirror_urls` |
| E12 | Обновление: профиль остаётся прежним, следующая попытка — по расписанию. SOS: приложение предлагает ссылку `t.me/<бот>?start=sos` и копию отчёта. | `bot/core/web_server.py` · `WebAppServer._profile_mirror_urls` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/integration/test_tokens_never_500.py::test_a_token_page_answers_404` |
| A2 | `tests/integration/test_subscription_service.py::TestSubscriptionService::test_find_user_by_token_success`; `tests/integration/test_subscription_service.py::TestSubscriptionService::test_find_user_by_token_refuses_what_derive_token_never_makes`; `tests/integration/test_subscription_service.py::TestSubscriptionService::test_token_derivation_deterministic` |
| A3 | `tests/integration/test_tokens_never_500.py::test_a_token_page_answers_404`; `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_same_gates_as_sub` |
| A4 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_same_gates_as_sub` |
| A5 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_same_gates_as_sub` |
| A6 | `tests/integration/test_ru_exit.py::TestSubHandler::test_provider_refresh_ignores_the_mode`; `tests/integration/test_ru_exit.py::TestSubHandler::test_other_mode_values_are_the_home_profile`; `tests/integration/test_ru_exit.py::TestSubHandler::test_refusal_records_nothing` |
| A7 | `tests/integration/test_ru_exit.py::TestEligibility` |
| A8 | `tests/integration/test_ru_exit.py::TestSubHandler::test_others_are_refused`; `tests/integration/test_ru_exit.py::TestSubHandler::test_refusal_records_nothing` |
| A9 | `tests/integration/test_ru_exit.py::TestParse` |
| A10 | `tests/integration/test_ru_exit.py::TestSubHandler::test_not_configured` |
| A11 | `tests/integration/test_sub_own_address.py::TestRecordsTheClientsNetwork::test_the_first_forwarded_address_counts`; `tests/integration/test_sub_own_address.py::TestRecordsTheClientsNetwork::test_the_peer_address_without_forwarding_headers` |
| A12 | `tests/integration/test_sub_own_address.py::TestOurOwnAddressesAreNotTheClientsNetwork`; `tests/integration/test_sub_own_address.py::TestIsOwnAddress` |
| A13 | `tests/integration/test_sub_own_address.py::TestRecordsTheClientsNetwork::test_a_real_address_is_recorded` |
| A14 | `tests/integration/test_sub_own_address.py::TestCdnHop` |
| A15 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_read_only` |
| A16 | `tests/integration/test_sub_own_address.py::TestOurOwnAddressesAreNotTheClientsNetwork::test_ordered_by_the_stored_network`; `tests/integration/test_sub_own_address.py::TestCdnHop::test_ordered_by_the_stored_network`; `tests/integration/test_clash_channels.py::TestProfileDemotions::test_falls_back_to_stored_asn` |
| A17 | `tests/integration/test_sub_own_address.py::TestRecordsTheClientsNetwork::test_a_real_address_is_recorded`; `tests/integration/test_sub_own_address.py::TestOurOwnAddressesAreNotTheClientsNetwork::test_a_tunnel_refresh_does_not_freshen_the_report_age`; `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_read_only` |
| A18 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_ordered_by_the_request_network` |
| B1 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_explicit_asn_wins_over_the_users_stored_one`; `tests/unit/test_cascade_auto_merge.py::TestMerge::test_asn_comes_from_the_user_when_not_passed` |
| B2 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_disabled_protocols_stay_disabled_regardless_of_auto`; `tests/integration/test_protocols_fingerprints.py::TestXhr::test_opt_in_in_the_cascade` |
| B3 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_operator_asn_override_stays_the_base_order`; `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_ordered_by_the_request_network` |
| B4 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_country_ladder_plus_global_demotion`; `tests/unit/test_hy2_turbo.py::TestCascade::test_country_ladders_lead_with_hy2t_for_paid` |
| B5 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_no_demotions_leaves_the_order_alone` |
| B6 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_apply_auto_false_returns_the_raw_operator_order` |
| B7 | `tests/integration/test_clash_channels.py::TestLockdownProfile`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_emergency_equals_the_active_lockdown_profile`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_normal_profile_is_byte_identical` |
| B8 | `tests/integration/test_sos_channels.py::TestForceLockdown`; `tests/integration/test_protocols_fingerprints.py::TestLockdownFront` |
| B9 | `tests/unit/test_cascade_auto_merge.py::TestGetAutoDemotions`; `tests/unit/test_cascade_auto_merge.py::TestMerge::test_partition_is_stable_for_several_demoted`; `tests/integration/test_demotion_acts.py::TestHandDemotions::test_cascade_order_sinks_them`; `tests/integration/test_clash_channels.py::TestProfileDemotions` |
| B10 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_tier_filter_runs_after_the_merge` |
| B11 | `tests/unit/test_hy2_turbo.py::TestCascade::test_paid_tier_defaults_to_hy2t` |
| B12 | `tests/unit/test_cascade_auto_merge.py::TestMerge::test_tier_filter_runs_after_the_merge`; `tests/unit/test_hy2_turbo.py::TestCascade::test_free_tier_gets_hy2_but_never_hy2t` |
| B13 | `tests/integration/test_clash_channels.py::TestProfileDemotions::test_request_asn_demotions_leave_cascade` |
| C1 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_channel_is_logged`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_provider_refresh_ignores_emergency` |
| C2 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_only_proxies_and_provider_headers`; `tests/integration/test_client_telemetry.py::TestOnlyThroughTheHandler`; `tests/integration/test_client_telemetry.py::TestOnly` |
| C3 | `tests/integration/test_sub_fallback_provisioning.py::TestProvisioningCache::test_provider_refreshes_and_demo_users_never_touch_the_panel`; `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_no_format_carries_the_reserve`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_no_format_carries_the_reserve`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_a_payers_ticket_keeps_it`; `tests/unit/test_fallback_node.py::TestReserveGate` |
| C4 | `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_their_client_comes_off_the_panel`; `tests/integration/test_sub_fallback_provisioning.py::TestWhatTheLogShows::test_every_caller_logs_a_refused_login`; `tests/integration/test_sub_fallback_provisioning.py::TestProvisioningCache`; `tests/integration/test_sub_fallback_provisioning.py::TestSubNeverWaitsForThePanel`; `tests/integration/test_sub_fallback_provisioning.py::TestDeadPanelCostsOneTimeout`; `tests/integration/test_sub_fallback_provisioning.py::TestDeadPanelNeverBreaksSub` |
| C5 | `tests/integration/test_demo_tiers.py::TestRecognisingTheApp`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_another_client_changes_nothing` |
| C6 | `tests/integration/test_demo_tiers.py::TestProfileFetch`; `tests/integration/test_demo_tiers.py::TestRaise`; `tests/integration/test_demo_tiers.py::TestAppRecord`; `tests/integration/test_client_mode.py::TestTheAppsFetch` |
| C7 | `tests/integration/test_ru_exit.py::TestSubHandler::test_without_mode_everyone_gets_the_home_profile` |
| C8 | `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_clash_profile`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_singbox_abroad_profile` |
| C9 | `tests/integration/test_ru_exit.py::TestAbroadClash`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_clash_profile` |
| C10 | `tests/integration/test_ru_exit.py::TestAbroadProfile`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_singbox_abroad_profile` |
| C11 | `tests/integration/test_ru_exit.py::TestSubHandler::test_no_address_is_503_not_the_home_profile` |
| C12 | `tests/integration/test_ru_exit.py::TestSubHandler::test_no_address_is_503_not_the_home_profile` |
| C13 | `tests/integration/test_clash_profile.py::TestSubHandler` |
| C14 | `tests/integration/test_clash_profile.py::TestSubHandler::test_format_clash`; `tests/integration/test_demotion_acts.py::TestPersonalDemotion::test_the_users_profiles_follow`; `tests/integration/test_calls_udp_paths.py::TestSubPassesTheDemotions::test_clash_profile_follows_it_too`; `tests/integration/test_protocols_fingerprints.py::TestXhrOnlyForTheApp`; `tests/integration/test_server_first_profile.py::TestTheHandler`; `tests/integration/test_server_first_profile.py::TestWhoGetsThem`; `tests/integration/test_public_url.py::TestUsersGetThePublicAddress::test_the_testers_big_check_is_on_the_public_address`; `tests/integration/test_protocols_fingerprints.py::TestBigCheck::test_testers_only_when_switched_on`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_clash_emergency_is_ws_first_with_dns_through_the_tunnel`; `tests/integration/test_clash_channels.py::TestCascadeGroup::test_a_server_picked_by_hand_has_cascade_behind_it`; `tests/integration/test_clash_manual_pick_stand.py::test_a_dead_server_picked_by_hand_hands_over_to_cascade` |
| C15 | `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_no_format_carries_the_reserve`; `tests/unit/test_fallback_node.py::TestReserveGate::test_every_profile_follows_the_date`; `tests/integration/test_sub_own_address.py::TestCdnHop::test_ordered_by_the_stored_network`; `tests/unit/test_links_format.py::TestLinksFormat` |
| C16 | `tests/unit/test_xray_config.py::TestXrayConfig`; `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_no_format_carries_the_reserve`; `tests/unit/test_fallback_node.py::TestReserveGate::test_every_profile_follows_the_date` |
| C17 | `tests/integration/test_clash_profile.py::TestSubHandler::test_default_is_still_singbox`; `tests/integration/test_demotion_acts.py::TestSubMarksForHiddifyOnly` |
| C18 | `tests/integration/test_demotion_acts.py::TestSubMarksForHiddifyOnly`; `tests/integration/test_demotion_acts.py::TestHiddifyGetsNoPersonalDemotion`; `tests/integration/test_demotion_acts.py::TestHiddifyKeepsTwoServers` |
| C19 | `tests/integration/test_demotion_acts.py::TestPersonalDemotion::test_the_users_profiles_follow`; `tests/integration/test_calls_udp_paths.py::TestSubPassesTheDemotions::test_singbox_profile_follows_the_request_network`; `tests/integration/test_demotion_acts.py::TestSingboxAuto`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_singbox_emergency_is_ws_first_with_dns_through_the_tunnel`; `tests/integration/test_protocols_fingerprints.py::TestSshExit::test_only_emergency_profiles_of_payers` |
| C20 | `tests/integration/test_clash_profile.py::TestSubHandler::test_format_clash`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_clash_emergency_is_ws_first_with_dns_through_the_tunnel`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_singbox_abroad_profile` |
| C21 | `tests/integration/test_clash_profile.py::TestSubHandler::test_default_is_still_singbox`; `tests/integration/test_clash_channels.py::TestMirrorsHeader::test_only_the_clash_profile_carries_it` |
| C22 | `tests/integration/test_clash_profile.py::TestSubHandler::test_format_clash`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_clash_profile`; `tests/integration/test_clash_channels.py::TestMirrorsHeader`; `tests/integration/test_demo_tiers.py::TestPlanHeader` |
| C23 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_read_only` |
| C24 | `tests/integration/test_clash_profile.py::TestSubHandler::test_format_clash`; `tests/integration/test_ru_exit.py::TestSubHandler::test_paid_user_gets_clash_profile` |
| C25 | `tests/integration/test_exit_direct.py::TestWhoTheUnitCarries`; `tests/integration/test_exit_direct.py::TestTheServer`; `tests/integration/test_exit_direct.py::TestTheHandler` |
| C26 | `tests/integration/test_exit_direct.py::TestTheProfile`; `tests/integration/test_exit_direct_stand.py::test_tcp_and_udp_pass_from_the_profile_to_the_unit` |
| D1 | `tests/integration/test_neko_client.py::TestButton`; `tests/integration/test_ios_clash_mi.py::TestTheLinks::test_android_opens_nekovpn_instead`; `tests/integration/test_start_app.py::TestKeyHolder` |
| D2 | `tests/integration/test_neko_client.py::TestOpenPage::test_page` |
| D3 | `tests/integration/test_neko_client.py::TestOpenPage::test_unknown_token`; `tests/integration/test_tokens_never_500.py::test_a_token_page_answers_404` |
| D4 | `tests/integration/test_neko_client.py::TestOpenPage::test_unknown_token` |
| D5 | `tests/integration/test_neko_client.py::TestOpenPage::test_inactive_user` |
| D6 | `tests/integration/test_neko_client.py::TestOpenPage::test_inactive_user` |
| D7 | `tests/integration/test_neko_client.py::TestOpenPage::test_page` |
| D8 | — |
| D9 | `tests/integration/test_neko_client.py::TestOpenPage::test_page`; `tests/integration/test_neko_client.py::TestOpenPage::test_on_a_computer_the_button_is_the_plain_link`; `tests/integration/test_neko_client.py::TestOpenPage::test_csp_allows_exactly_the_page_script`; `tests/integration/test_neko_client.py::TestOpenPage::test_english_page`; `tests/integration/test_neko_client.py::TestLinks` |
| D10 | `tests/integration/test_neko_client.py::TestLinks::test_intent_opens_the_app_with_the_profile`; `tests/integration/test_neko_download.py::TestPages::test_open_page_falls_back_to_the_download_page` |
| D11 | — |
| D12 | `tests/integration/test_neko_client.py::TestButton::test_elsewhere_the_app_page`; `tests/integration/test_ios_clash_mi.py::TestTheLinks::test_the_button_opens_the_app_page`; `tests/integration/test_neko_download.py::TestLinks::test_download_page_url` |
| D13 | `tests/integration/test_neko_download.py::TestPages::test_routes` |
| D14 | `tests/integration/test_neko_download.py::TestPages::test_android_opens_its_section_with_its_apps`; `tests/integration/test_neko_download.py::TestPages::test_with_the_token_every_app_adds_the_subscription` |
| D15 | `tests/integration/test_neko_download.py::TestPages::test_unknown_and_inactive_tokens`; `tests/integration/test_tokens_never_500.py::test_a_token_page_answers_404` |
| D16 | `tests/integration/test_neko_download.py::TestPages::test_unknown_and_inactive_tokens` |
| D17 | `tests/integration/test_neko_download.py::TestPages::test_with_the_token_every_app_adds_the_subscription`; `tests/integration/test_neko_download.py::TestPages::test_a_payer_sees_no_demo_line`; `tests/integration/test_neko_download.py::TestPages::test_import_links` |
| D18 | `tests/integration/test_neko_download.py::TestPages::test_iphone_and_computer_open_their_sections`; `tests/integration/test_neko_download.py::TestPages::test_android_opens_its_section_with_its_apps` |
| D19 | `tests/integration/test_neko_download.py::TestReleaseCache`; `tests/integration/test_neko_download.py::TestPickRelease`; `tests/integration/test_neko_download.py::TestPages::test_no_release_points_at_github` |
| D20 | `tests/integration/test_neko_download.py::TestPages::test_android_opens_its_section_with_its_apps`; `tests/integration/test_neko_download.py::TestPages::test_iphone_and_computer_open_their_sections`; `tests/integration/test_neko_download.py::TestPages::test_a_computer_gets_nekovpn_first`; `tests/integration/test_neko_download.py::TestPages::test_a_computer_without_a_windows_build`; `tests/integration/test_neko_download.py::TestLinks::test_platform`; `tests/integration/test_ios_clash_mi.py::TestNothingElseForApple::test_the_app_page_offers_clash_mi_alone_for_iphone` |
| D21 | `tests/integration/test_neko_download.py::TestPages::test_apk_redirects_to_the_build`; `tests/integration/test_neko_download.py::TestPages::test_windows_redirects_to_the_installer`; `tests/integration/test_neko_download.py::TestPages::test_the_windows_link_passes_entrys_nginx` |
| D22 | `tests/integration/test_neko_download.py::TestLinks::test_apk_redirect`; `tests/integration/test_neko_download.py::TestLinks::test_windows_redirect` |
| E1 | `tests/integration/test_neko_app_sos.py::TestEndpoint`; `tests/integration/test_dns_names_stand.py::test_our_own_addresses_open_with_a_dead_tunnel` |
| E2 | `tests/integration/test_clash_channels.py::TestMirrorsHeader` |
| E3 | `tests/integration/test_own_hosts.py::TestOurHosts`; `tests/integration/test_own_hosts.py::TestClashRules`; `tests/integration/test_own_hosts.py::TestSingbox::test_the_route_comes_before_any_other_site_rule` |
| E4 | `tests/integration/test_own_hosts.py::TestClashGroup`; `tests/integration/test_own_hosts.py::TestSingbox::test_the_mirror_takes_a_live_server_and_direct_last`; `tests/integration/test_dns_names_stand.py::test_our_mirror_goes_through_a_live_tunnel` |
| E5 | `tests/integration/test_own_hosts.py::TestClashGroup::test_pass_is_the_answer_only_when_no_server_is`; `tests/integration/test_dns_names_stand.py::test_our_own_addresses_open_with_a_dead_tunnel` |
| E6 | `tests/integration/test_dns_names_stand.py::test_our_mirror_goes_through_a_live_tunnel` |
| E7 | `tests/integration/test_own_hosts.py::TestClashRules`; `tests/integration/test_own_hosts.py::TestNoServers`; `tests/integration/test_dns_names_stand.py::test_our_own_addresses_open_with_a_dead_tunnel` |
| E8 | `tests/integration/test_own_hosts.py::TestNames`; `tests/integration/test_dns_names_stand.py::test_our_own_addresses_open_with_a_dead_tunnel` |
| E9 | — |
| E10 | `tests/integration/test_clash_profile.py::TestSubHandler::test_format_clash`; `tests/integration/test_neko_app_sos.py::TestEndpoint` |
| E11 | — |
| E12 | — |

## Пробелы в тестах

- A11 — запасной заголовок X-Real-IP (без X-Forwarded-For) не проверен.
- B4 — порядок оператора для страны (app_settings `cascade_by_country`, ключ страны и `default`) не проверен; проверены только встроенные лестницы.
- B10 — что статус `support_topic` получает платный набор протоколов (в том числе демо-пользователь с открытым тикетом), не проверено; тесты берут только demo и paid. DE-резерв для `support_topic` проверен (C3): тикет плательщика — с сервером, тикет демо — без.
- C8 — RU-зона с `format=links` или `format=xray` (отдаётся sing-box RU-зоны) не проверена.
- C15 — User-Agent Happ без формата → ссылки: через обработчик не проверено. `TestFormatDispatch` в `tests/unit/test_xray_config.py` сравнивает только строки и обработчик не вызывает. Для `format=links` через обработчик проверена лишь первая строка.
- C16 — `format=xray` через обработчик: проверено только отсутствие `nekovpn-mirrors`, тело ответа — нет.
- C20 — значение `profile-update-interval` (6) нигде не проверено.
- C23 — нет теста на медленную или молчащую панель exit: запрос профиля ждёт её прямо в обработчике.
- C24 — значение `subscription-userinfo` (download, total, expire) нигде не проверено, только его отсутствие у clash-proxies.
- D8 — 503 на /open без публичного адреса не проверен.
- D11 — сторона приложения (диалог и загрузка профиля) проверяется в репозитории клиента, не здесь.
- E9, E11, E12 — сторона приложения (20 с на адрес, порядок адресов, что показать при отказе) проверяется в репозитории клиента, не здесь.
- E5 — за сколько ядро замечает смерть туннеля, измерено на стенде руками 25.12.2026; теста на само переключение нет, стенд в наборе проверяет туннель, который мёртв с запуска.
