# 10. Учёт и анализ трафика

Байты каждого ключа считает панель 3x-ui на exit: xray сама, hy2-мост и синк xhr-exit доливают свои; сверх квоты или после срока панель ключ выключает. Бот по таймерам зеркалит счётчики, предупреждает о 80 % и 100 % квоты, 1-го числа обнуляет месяц и раз в 30 минут пробует снять историю для графика; приложение NekoVPN поднимает демо-квоту до 10 ГБ.
Пользователь видит цифры в меню, на экране /stats и в приложении (заголовки /sub), админ — в дашборде и командах. Всё кончается сообщением пользователю, записью в bot.db или ответом панели.
Оплата и продление — [09-payments.md](09-payments.md). В квоту не идут резерв DE (своя панель, без лимита), RU-зона (§36) и SSH-выход (§51).

## Схема: часть 1 — счётчики и предупреждения

```mermaid
flowchart TD
    A2["hy2-мост: байты hy2 раз в минуту"] -->|"up/down +="| A1["Панель exit: байты xray в client_traffics"]
    A3["xhr-exit: байты xhr раз в 2 мин"] -->|"up/down +="| A1
    A1 --> A4["Панель выключает: квота или срок"]
    A4 --> A5["hy2-мост рвёт живые сессии"]
    A4 --> A6["xhr-exit убирает ключ из конфига"]
    A4 --> A7["hy2: новое подключение — отказ по кэшу"]
    A8["Каждые 10 мин: зеркало трафика"] --> A9["Счётчики всех ключей из панели"]
    A1 -.-> A9
    A9 --> A10{"Панель ответила?"}
    A10 -->|нет| A11["Ничего не пишет и не шлёт"]
    A10 -->|да| A12["users.traffic_up/down в ГБ"]
    A12 --> A21{"Первые 6 ч месяца, сброс месяца не записан?"}
    A21 -->|да| A11
    A21 -->|нет| A13{"Активный ключ с лимитом?"}
    A13 -->|нет| A11
    A13 -->|да| A14{"Израсходовано ≥ 100 %?"}
    A14 -->|да| A15["«🚫 Месячный трафик исчерпан»"]
    A14 -->|нет| A16{"Израсходовано ≥ 80 %?"}
    A16 -->|нет| A11
    A16 -->|да| A17["«⚠️ Использовано N % трафика»"]
    A15 --> A18{"Уже слали в этом месяце?"}
    A17 --> A18
    A18 -->|да| A11
    A18 -->|нет| A19["Telegram или письмо ext_*"]
    A19 --> A20["Отметка quota80/100 с месяцем"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class A1,A4,A19 ext
    class A2,A3,A8 timer
```

## Схема: часть 2 — сбросы раз в месяц

```mermaid
flowchart TD
    B1["1-е число, 00:00 UTC: месячный сброс"] -->|сначала| B2["Платные: status paid с ключом"]
    B1 -->|затем| B10["Демо: status demo с ключом"]
    B27["Старт бота"] --> B28{"Продление месяца прошло или его уже догоняли?"}
    B28 -->|да| B29["До 1-го числа ничего"]
    B28 -->|нет| B30["Через 2 мин один догоняющий запуск, админам — в TOPIC_AI"]
    B30 -->|тот же сброс| B1
    B2 --> B3{"«Оплачено до» уже прошло?"}
    B3 -->|да| B4["Пропуск: вернёт только оплата"]
    B3 -->|нет| B5["Панель: обнулить счётчики, затем включить"]
    B5 --> B6{"Панель приняла?"}
    B6 -->|нет| B7["Строка в логе, сообщение админам"]
    B6 -->|да| B22["Через 20 с перечитать панель"]
    B22 --> B23{"Включён, не на квоте, с flow?"}
    B23 -->|"нет: ещё раз, до 2 раз"| B5
    B23 -->|"нет и после повторов"| B7
    B23 -->|да| B8["users.traffic_up/down = 0"]
    B8 --> B9["«🔄 Ваш месячный трафик обновлён»"]
    B10 -->|никого| B26["Месяц записан в app_settings"]
    B10 --> B11{"NekoVPN брал профиль за 7 дней?"}
    B11 -->|да| B12["Норма 10 ГБ"]
    B11 -->|нет| B13["Норма 5 ГБ"]
    B12 --> B14{"Есть API панели?"}
    B13 --> B14
    B14 -->|нет| B15["Прямая запись в x-ui.db, reload xray"]
    B14 -->|да| B16["Панель: обнулить счётчики, затем срок до 8-го следующего месяца, квота, включить"]
    B16 --> B17{"Получилось?"}
    B17 -->|нет| B18{"Есть uuid, а клиента нет в панели?"}
    B18 -->|нет| B7
    B18 -->|да| B19["Вернуть клиента с тем же uuid"]
    B19 -->|добавлен| B16
    B19 -->|отказ| B7
    B15 -->|ошибка| B7
    B15 -->|записано| B20["traffic = 0, quota_gb = норма"]
    B17 -->|да| B24["Через 20 с перечитать панель"]
    B24 --> B25{"Включён, квота и срок как записаны, с flow?"}
    B25 -->|"нет: ещё раз, до 2 раз"| B16
    B25 -->|"нет и после повторов"| B7
    B25 -->|да| B20
    B20 --> B21["«🔄 Тестовый трафик N ГБ обновлён»"]
    B21 --> B26
    B26 -.-> B28
    B1 -->|"в конце, чем бы ни кончилось"| B31{"Сверка людей на exit живая?"}
    B31 -->|да| B32["Выпавших из Shadowsocks вернёт она (11, часть 11)"]
    B31 -->|нет| B33["Один перезапуск xray на exit, сообщение админам"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class B5,B15,B16,B19,B22,B24,B33 ext
    class B1,B27 timer
```

## Схема: часть 3 — приложение NekoVPN и заголовки /sub

```mermaid
flowchart TD
    C1["Клиент забирает профиль /sub/токен"] --> C2{"Статус demo, paid или тикет?"}
    C2 -->|нет| C3["410: подписка неактивна"]
    C2 -->|да| C4{"Обновление провайдера, clash-proxies?"}
    C4 -->|да| C5["Только серверы, без заголовков трафика"]
    C4 -->|нет| C6{"User-Agent приложения NekoVPN?"}
    C6 -->|"да, в фоне"| C7["client_apps: версия и время"]
    C7 --> C8{"Демо, квота меньше 10 ГБ?"}
    C8 -->|нет| C9["Квота без изменений"]
    C8 -->|да| C10["Панель: totalGB 10 ГБ, enable"]
    C10 --> C11{"Панель приняла?"}
    C11 -->|нет| C9
    C11 -->|да| C12["users.quota_gb = 10"]
    C6 -->|"ответ, фон не ждёт"| C13{"Clash-профиль?"}
    C13 -->|да| C14["Заголовок nekovpn-plan"]
    C13 -->|нет| C15["Заголовок subscription-userinfo"]
    C14 --> C15
    C15 --> C16["Приложение показывает трафик и квоту"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class C1,C10,C16 ext
```

## Схема: часть 4 — где цифры видит пользователь

```mermaid
flowchart TD
    D1["Главное меню владельца ключа"] --> D2["Чтение панели, ждать до 3 с"]
    D2 --> D3{"Панель ответила?"}
    D3 -->|да| D4["Тариф, дата и «X из Y»"]
    D3 -->|нет| D5["Тариф и дата, без трафика"]
    D6["/stats или старая «📊 Статистика»"] --> D7{"Админ?"}
    D7 -->|да| D8["Сводка по статусам, без трафика"]
    D7 -->|нет| D9{"У пользователя есть ключ?"}
    D9 -->|нет| D10["«❌ Ключа пока нет — нажми /start»"]
    D9 -->|да| D11["Чтение панели, ждать до 3 с"]
    D11 --> D12{"Панель ответила?"}
    D12 -->|да| D13["Экран «📊 Трафик»"]
    D12 -->|нет| D14["«Не удалось получить трафик»"]
```

## Схема: часть 5 — история, дашборд, протоколы

```mermaid
flowchart TD
    E1["Каждые 30 мин: снимок счётчиков"] --> E2{"Есть локальная x-ui.db?"}
    E2 -->|нет| E3["Ничего не пишет: на entry только API"]
    E2 -->|да| E4["Строка на ключ в traffic_history"]
    E5["Раз в сутки: старше 90 дней — удалить"] -->|удаляет| E4
    E6["Админ открывает дашборд"] --> E7["Список, сводка, узлы: панель вживую"]
    E6 --> E8["Карточка: трафик и доля квоты"]
    E8 --> E9["График: дельты снимков за 14 дней"]
    E4 -.-> E9
    E9 --> E10{"Есть снимки?"}
    E10 -->|нет| E11["«пока нет снепшотов трафика»"]
    E10 -->|да| E12["Мегабайты за каждые 30 минут"]
    E13["/user и /onlines: панель вживую"]
    E14["Отчёт exit раз в 5 мин: usage"] --> E15["protocol_usage: подключения за день"]
    E16["Раз в сутки: старше 90 дней — удалить"] -->|удаляет| E15
    E15 -.-> E17["/usage: пользователи по сети и протоколу"]
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class E1,E5,E14,E16 timer
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Панель 3x-ui на exit сама считает байты всех xray-протоколов ключа в одну строку client_traffics по email: up, down, total (0 — без лимита), enable, срок (§26). Бот на entry читает её через HTTP API панели: список инбаундов с clientStats. | `bot/services/xui_api/client.py` · `XUIAPIClient.get_client_traffic`; `bot/services/xui_api/client.py` · `XUIAPIClient.get_all_clients_stats` |
| A2 | Демон hy2-traffic-collector на exit (systemd) раз в INTERVAL_SEC (60 с) забирает у hysteria счётчики с обнулением и прибавляет их прямо в x-ui.db: up += rx, down += tx, last_online. Не записанное (панель заперта) копит в памяти до следующего круга; id без строки в client_traffics — только строка в журнале. | `scripts/hy2_traffic_collector.py` · `fetch_deltas`; `scripts/hy2_traffic_collector.py` · `apply_deltas`; `scripts/hy2_traffic_collector.py` · `main` |
| A3 | Таймер xhr-exit-sync (root на exit, каждые 2 мин) читает и обнуляет счётчики xray контейнера xhr-exit, сначала кладёт байты в файл traffic.pending, затем одной транзакцией прибавляет к client_traffics (метка пользователя → uuid → email). Не принятое ждёт до 31 дня (§51). | `scripts/setup_xhr_exit.sh` · `cmd_deliver` |
| A4 | Не бот: сама панель выключает клиента (enable = 0), когда up + down ≥ total при total > 0 или когда прошёл срок; xray его больше не пускает. Включают обратно месячный сброс (часть 2), подъём до нормы приложения (часть 3), оплата и админ. Бот видит это в поле enable ответа панели. | `bot/services/xui_api/client.py` · `XUIAPIClient.get_client_traffic` |
| A5 | Тот же демон каждую минуту берёт список онлайн у hysteria и рвёт сессии ключей, которые панель выключила, которые сверх квоты, с прошедшим сроком или без строки в панели. | `scripts/hy2_traffic_collector.py` · `fetch_online`; `scripts/hy2_traffic_collector.py` · `find_kickable` |
| A6 | Синк xhr-exit оставляет в конфиге только ключи, которых пускает панель (то же правило: enable, квота, срок; и клиент с этим uuid в панели есть); байты этого запуска доливаются раньше. Выключенный вернётся, когда панель его снова включит. | `scripts/setup_xhr_exit.sh` · `cmd_gate`; `scripts/setup_xhr_exit.sh` · `off_reason` |
| A7 | Колбэк hysteria на новое подключение решает по кэшу ответа панели, панель в этот момент не ждётся: enable = false или up + down ≥ total → отказ. Кэш старше 30 с обновляется в фоне, старше 6 ч забывается; без кэша (первое подключение после рестарта бота) пускает. Тем же правилом строится список ключей для реле на exit. | `bot/core/web_server.py` · `WebAppServer._hy2_quota_denies`; `bot/core/web_server.py` · `WebAppServer._schedule_hy2_quota_refresh`; `bot/core/web_server.py` · `WebAppServer._hy2_keys_payload` |
| A8 | Задача traffic_botdb_sync в планировщике бота, каждые 10 мин. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._sync_traffic_to_botdb_sync` |
| A9 | Одно чтение панели на все ключи: {email: upload, download, total}. На entry локальной x-ui.db нет, поэтому через API; ошибка API даёт пустой ответ. Чтение идёт в своём цикле событий: вход в панель, список инбаундов; сессию к панели оно закрывает до конца цикла, следующий запуск входит заново. Пока закрытия не было (код до 03.12.2026), каждый запуск оставлял в bot.log пару ERROR «Unclosed client session» / «Unclosed connector». | `bot/services/xui_service.py` · `XUIService.get_all_traffic`; `bot/services/xui_service.py` · `XUIService._run_sync`; `bot/services/xui_service.py` · `XUIService._closing_session`; `bot/services/xui_api/client.py` · `XUIAPIClient.get_all_clients_stats` |
| A10 | Пустой ответ — запуск кончается сразу. | `bot/services/notifications.py` · `NotificationService._sync_traffic_to_botdb_sync` |
| A11 | До следующего запуска ничего не происходит. | `bot/services/notifications.py` · `NotificationService._sync_traffic_to_botdb_sync`; `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts` |
| A12 | Для каждого email панели: users.traffic_up / traffic_down в ГБ (3 знака) и last_traffic_update. Ошибка записи — запуск кончается без предупреждений. Колонки ГБ читает только перенос аккаунта при связке почты (§68); дашборд и /stats берут панель вживую, карточка дашборда показывает лишь last_traffic_update. | `bot/services/notifications.py` · `NotificationService._sync_traffic_to_botdb_sync` |
| A13 | Предупреждают только ключ из bot.db со статусом demo, paid или support_topic и с лимитом в панели (total > 0). | `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts` |
| A14 | Израсходовано = up + down панели плюс байты этого месяца через юниты (§81: сервер прямо на exit, панель их не видит), доля от total панели. Юниты не читаются — считаем одну панель. | `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts`; `bot/services/notifications.py` · `NotificationService._month_through_units`; `bot/services/units.py` · `month_traffic` |
| A15 | Счётчик самой панели дошёл до лимита (юниты сюда не входят: ключ выключает только она): «🚫 Месячный трафик исчерпан — доступ приостановлен до 1-го числа» (рус. и англ.). Демо добавляется «/buy — платный тариф» и, если квота ниже нормы приложения, ссылка на NekoVPN. Всем — правило подсчёта (в NekoVPN и FlClash — только трафик вне РФ). | `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts`; `bot/services/demo_tiers.py` · `below_app_allowance`; `bot/services/demo_tiers.py` · `app_hint`; `bot/services/demo_tiers.py` · `vpn_only_note` |
| A16 | От 80 % вместе с юнитами, пока панель сама до лимита не дошла; с юнитами доля бывает и больше 100 %. | `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts` |
| A17 | «⚠️ Использовано N % месячного трафика (X из Y ГБ). Счётчик обнулится 1-го числа.» Демо ниже нормы приложения — ссылка на NekoVPN; правило подсчёта. | `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts`; `bot/services/demo_tiers.py` · `app_hint`; `bot/services/demo_tiers.py` · `vpn_only_note` |
| A18 | Тип уведомления несёт месяц (UTC): quota80:ГГГГ-ММ и quota100:ГГГГ-ММ, поиск за 45 дней — каждый порог раз в календарный месяц, после сброса снова. | `bot/core/database.py` · `Database.was_notified` |
| A19 | Обычному чату — Telegram; ext_*-пользователю — письмо на contact_email, если почта настроена, иначе ничего. | `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| A20 | Строка в notification_log. | `bot/core/database.py` · `Database.mark_notified` |
| A21 | Первые QUOTA_ALERT_HOLD_H (6) часов месяца по UTC предупреждения ждут, пока месячный сброс не запишет этот месяц (B26): до того счётчики могут быть прошлого месяца. 01.12.2026 в 00:02 так трём демо пришло «исчерпан» за декабрь (§73). Пока ждут — ничего не шлют и не отмечают. После 6 ч — как раньше, записан месяц или нет. | `bot/services/notifications.py` · `NotificationService._quota_counters_current`; `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts` |
| B1 | Задача demo_quota_reset: cron 1-го числа в 00:00 UTC (зона задана явно, timezone='UTC'). Опоздавший до часа запуск ещё идёт (RENEWAL_MISFIRE_GRACE_S; по умолчанию APScheduler ждёт 1 с). Под тем же замком, что догоняющий запуск (_renewal_lock): вдвоём они клиентов не пишут. Сначала проход платных, потом демо. Пропущенный (бот лежал в 00:00) догоняет старт бота: B27–B30. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._monthly_renewal_job_sync`; `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync` |
| B2 | status = 'paid' и есть email. Ключ на открытом тикете (support_topic) сюда не попадает. Идёт, даже если демо нет. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync` |
| B3 | subscription_expiry раньше «сейчас»; без даты ключ считается действующим. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync` |
| B4 | Ключ остаётся выключенным до оплаты ([09-payments.md](09-payments.md)); квота и дата не трогаются. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync` |
| B5 | Панель: сначала resetTraffic по email, затем enable = true (запись клиента читается целиком и пишется обратно). Отказ сброса — записи нет. Квоту и срок не меняет: их ставят оплата и админ (/quota, /expire). До 01.12.2026 порядок был обратный: клиента, включённого со счётчиками прошлого месяца, панель успевала выключить (§73). | `bot/services/xui_service.py` · `XUIService.sync_client_settings_sync`; `bot/services/xui_service.py` · `XUIService.reset_client_traffic_sync`; `bot/services/xui_api/client.py` · `XUIAPIClient.reset_client_traffic` |
| B6 | Оба вызова вернули успех. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync` |
| B7 | Строка в журнале и одно сообщение админам на проход: TOPIC_AI в форуме, личка суперадмина — только если форума нет или пост не ушёл. В сообщении chat_id и причина: отказ панели или «не так» после повторов (B23, B25). Пользователю ничего, bot.db не трогается. Повтора в этом месяце нет; догоняющий запуск (B30) — только когда продление месяца не прошло целиком. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync`; `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync`; `bot/services/notifications.py` · `NotificationService._report_renewal_problems`; `bot/services/notifications.py` · `NotificationService._tell_admins` |
| B8 | users.traffic_up / traffic_down = 0 и last_traffic_update — тем, кого панель обновила. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync` |
| B9 | «🔄 Ваш месячный трафик обновлён» — Telegram или письмо ext_*-пользователю, пауза 0,1 с между пользователями. | `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync`; `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| B10 | status = 'demo' и есть email (тикет support_topic не попадает). Никого — проход кончается, месяц записывается (B26). | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync` |
| B11 | client_apps: приложение NekoVPN забирало профиль за NEKO_APP_SEEN_DAYS (7) дней. Таблица не читается — всем норма без приложения, следующий запрос приложения поднимет (часть 3). | `bot/services/demo_tiers.py` · `app_users`; `bot/services/demo_tiers.py` · `NEKO_APP_SEEN_DAYS` |
| B12 | DEMO_TRAFFIC_GB (10). | `bot/services/demo_tiers.py` · `demo_traffic_gb` |
| B13 | DEMO_OTHER_TRAFFIC_GB (5). Квоту, поднятую админом демо-ключу, норма тоже заменяет. | `bot/services/demo_tiers.py` · `demo_traffic_gb` |
| B14 | Задан ли API панели (на entry — всегда). | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync` |
| B15 | Только для установки с локальной x-ui.db: client_traffics up, down, all_time = 0, новый срок, enable = 1; то же в clients и в settings инбаундов; перезагрузка xray. Квоту (total) не пишет. Нет файла или ошибка — проход демо кончается без сообщений. | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_db_fallback`; `bot/services/xui_service.py` · `XUIService.reload_xray_sync` |
| B16 | Через API: клиент читается целиком, resetTraffic, затем запись: срок — 00:00 UTC 8-го числа следующего месяца, в какой бы день месяца ни шёл запуск, enable, totalGB = норма (§74). Отказ сброса — записи нет. До 01.12.2026 запись шла первой, а срок был +30 дней: в 31-дневном месяце он кончался 31-го, за день до продления (§73). | `bot/services/xui_service.py` · `XUIService.renew_client_sync`; `bot/services/xui_service.py` · `XUIService._update_client_fields_async`; `bot/services/xui_api/client.py` · `XUIAPIClient.reset_client_traffic`; `bot/services/monthly_renewal.py` · `demo_key_expiry_ms` |
| B17 | renew вернул успех. | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync` |
| B18 | Заново добавлять можно только клиента, которого нет ни на одном инбаунде: добавление существующего — удаление и добавление, оно обнуляет трафик. Ошибка чтения считается «клиент есть». | `bot/services/xui_service.py` · `XUIService.client_attached_sync` |
| B19 | Давно истёкших панель отвязывает. Клиент добавляется с тем же uuid (flow vision, limitIp демо, totalGB нормы, срок, enable), и renew вызывается второй раз: старая строка client_traffics осталась. | `bot/services/xui_service.py` · `XUIService.add_client_sync`; `bot/services/billing.py` · `demo_limit_ip` |
| B20 | users.traffic_up / traffic_down = 0, quota_gb = норма — тем, кого обновили. | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync` |
| B21 | «🔄 Ваш тестовый трафик N ГБ обновлён на новый месяц»; при норме ниже приложения — ссылка на NekoVPN; правило подсчёта. Telegram или письмо, пауза 0,1 с. | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync`; `bot/services/notifications.py` · `NotificationService._deliver_user_notice`; `bot/services/demo_tiers.py` · `app_hint`; `bot/services/demo_tiers.py` · `vpn_only_note` |
| B22 | Через RENEW_SETTLE_S (20 с; панель выключает клиентов из своей задачи трафика раз в ~10 с) одно чтение панели на всех продлённых платных. Строки трафика берутся из inbounds/list, Reality-инбаунд читается отдельно: в списке его нет. Панель не читается — проверка пропускается, как было до неё. | `bot/services/notifications.py` · `NotificationService._recheck_renewed_sync`; `bot/services/xui_service.py` · `XUIService.renewal_problems_sync`; `bot/services/xui_service.py` · `XUIService.client_rows_sync` |
| B23 | «Не так» — нет строки трафика, выключен, на квоте или выше, на Reality без flow. Такие продлеваются снова (B5) и перечитываются, до RENEW_RECHECKS (2) раз. Кто «не так» и после повторов, уходит в B7: без уведомления, счётчики в bot.db не трогаются. | `bot/services/xui_service.py` · `XUIService._renewal_problem`; `bot/services/notifications.py` · `NotificationService._recheck_renewed_sync`; `bot/services/notifications.py` · `NotificationService.RENEW_RECHECKS` |
| B24 | То же чтение, что B22, для продлённых демо. | `bot/services/notifications.py` · `NotificationService._recheck_renewed_sync`; `bot/services/xui_service.py` · `XUIService.renewal_problems_sync` |
| B25 | То же, что B23, и ещё: квота или срок не те, что записал проход. Повтор — B16. | `bot/services/xui_service.py` · `XUIService._renewal_problem`; `bot/services/notifications.py` · `NotificationService._recheck_renewed_sync` |
| B26 | app_settings.quota_reset_month = ГГГГ-ММ запуска: этого ждут предупреждения о квоте (A21) и старт бота (B28). Не пишется, если демо-проход никого не продлил или оборвался раньше. | `bot/services/notifications.py` · `NotificationService._record_quota_reset`; `bot/core/database.py` · `Database.set_setting` |
| B27 | Старт бота: start_scheduler, сразу после запуска планировщика. Планировщик держит задачи в памяти: бот, лежавший в 00:00 UTC 1-го, сам месяц не продлит. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._plan_monthly_catch_up` |
| B28 | Две настройки app_settings: quota_reset_month (продление месяца прошло, B26) и quota_reset_catch_up (месяц последнего догоняющего). Догнать, когда ни одна не этот месяц (UTC). | `bot/services/monthly_renewal.py` · `catch_up_due`; `bot/services/monthly_renewal.py` · `CATCH_UP_KEY`; `bot/services/notifications.py` · `NotificationService._plan_monthly_catch_up` |
| B29 | Ничего до 1-го. Первый старт с этим кодом записей не находит: записывает свой месяц как догнанный и ничего не запускает — продление этого месяца прошло до записи. | `bot/services/notifications.py` · `NotificationService._plan_monthly_catch_up` |
| B30 | Через CATCH_UP_DELAY_S (2 мин) после старта, под замком cron (_renewal_lock): спросить ещё раз (cron 1-го мог только что пройти), записать quota_reset_catch_up = месяц — не больше одного догоняющего в месяц, каждый запуск снова обнуляет счётчики платных. Админам «⏰ … Запускаю», тот же сброс (B1), в конце «✅ прошло» или «⚠️ не прошло». Повторить вручную — §74. | `bot/services/notifications.py` · `NotificationService._catch_up_monthly_renewal_sync`; `bot/services/notifications.py` · `NotificationService._tell_admins` |
| B31 | После обоих проходов, даже если сброс оборвался: панель при каждой правке клиента теряет его из работающего Shadowsocks (§87), а сброс правит всех. Жива ли сверка на exit, бот знает из новейшего отчёта скрипта проверки, который смог посмотреть на exit (поле user_sync), не старше 35 мин; нет такого отчёта — «нет». Без API панели (B15) шага нет: там xray перезагружает сам сброс. | `bot/services/notifications.py` · `NotificationService._renew_month_sync`; `bot/services/notifications.py` · `NotificationService._after_renewal_sync`; `bot/services/exit_users.py` · `user_sync_alive` |
| B32 | Бот xray не трогает: сверка вернёт людей за минуту-две, ничья связь не рвётся. | `bot/services/notifications.py` · `NotificationService._after_renewal_sync` |
| B33 | Через API панели, до 3 попыток с паузой 20 с. Панель собирает конфиг xray заново из своей базы, и внутри снова все; связь у всех рвётся на пару секунд. Админам — «♻️ … перезапущен» или «⚠️ … не перезапустился» с тем, что сделать руками. | `bot/services/notifications.py` · `NotificationService._after_renewal_sync`; `bot/services/xui_api/client.py` · `XUIAPIClient.restart_xray`; `bot/services/notifications.py` · `NotificationService._tell_admins` |
| C1 | Клиент (NekoVPN, FlClash, Clash Mi, Hiddify) забирает профиль: по заголовку profile-update-interval раз в 6 ч. Неизвестный токен — 404. | `bot/core/web_server.py` · `WebAppServer.handle_subscription`; `bot/services/subscription.py` · `SubscriptionService.find_user_by_token` |
| C2 | Профиль отдаётся только статусам demo, paid, support_topic. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C3 | 410: клиент перестаёт обновлять. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C4 | format=clash-proxies — обновление провайдера Clash (до раза в 10 мин): только чтение, ни записи приложения, ни чтения панели. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C5 | Список серверов, cache-control no-store; заголовков профиля и трафика нет. | `bot/services/subscription.py` · `SubscriptionService.build_clash_proxies` |
| C6 | User-Agent вида NekoVPN/v‹версия›; FlClash и самопроверка NekoVPN-selftest — не приложение. | `bot/services/demo_tiers.py` · `neko_app_version` |
| C7 | В своём потоке, не больше одного задания на uuid; ответ /sub его не ждёт. Строка client_apps (chat_id, nekovpn, версия, last_seen) пишется при любом статусе. | `bot/core/web_server.py` · `WebAppServer._schedule_neko_app`; `bot/services/demo_tiers.py` · `mark_app_seen`; `bot/core/database.py` · `Database._init_client_apps` |
| C8 | Пользователь читается заново. Поднимают только demo с email и с quota_gb меньше нормы приложения; quota_gb = 0 тоже «меньше». | `bot/services/demo_tiers.py` · `grant_app_allowance` |
| C9 | Ничего не меняется; следующий запрос приложения попробует снова. | `bot/services/demo_tiers.py` · `grant_app_allowance` |
| C10 | Панель на месте, без пересоздания: totalGB = 10 ГБ, enable = true — ключ, исчерпавший 5 ГБ, сразу получает остаток. | `bot/services/demo_tiers.py` · `grant_app_allowance`; `bot/services/xui_service.py` · `XUIService.sync_client_settings_sync` |
| C11 | Ответ панели. | `bot/services/demo_tiers.py` · `grant_app_allowance` |
| C12 | users.quota_gb = 10. Новый ключ при выдаче начинает с 5 ГБ. | `bot/services/demo_tiers.py` · `grant_app_allowance` |
| C13 | format=clash (и RU-зона в виде Clash). | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| C14 | nekovpn-plan: «plan=paid» плательщику (paid или тикет плательщика), иначе «plan=demo; app=10; other=5» — для карточки квоты в приложении (§46). | `bot/services/demo_tiers.py` · `plan_header` |
| C15 | subscription-userinfo: upload=0; download = up + down из панели (здесь ответ ждёт панель) плюс байты месяца через юниты (§81); до 100 % доводит только счёт самой панели, она одна и отключает; total = users.quota_gb бота, не total панели; expire = «оплачено до», если есть. Ошибка — заголовка нет. | `bot/core/web_server.py` · `WebAppServer.handle_subscription`; `bot/services/xui_service.py` · `XUIService.get_client_traffic`; `bot/services/units.py` · `counted` |
| C16 | Клиент показывает израсходованное, квоту и срок из subscription-userinfo; NekoVPN — ещё и тариф из nekovpn-plan. | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| D1 | Меню владельца ключа (/start и другие входы, §72). | `bot/services/notifications.py` · `NotificationService.notify_main_menu` |
| D2 | Счётчики ключа из панели в отдельном потоке, ждать не дольше PANEL_WAIT_S (3 с). После таймаута панель 60 с не спрашивается. К ответу панели прибавляются байты этого месяца через юниты (§81). | `bot/services/user_status.py` · `read_traffic`; `bot/services/user_status.py` · `PANEL_WAIT_S`; `bot/services/user_status.py` · `PANEL_SKIP_AFTER_TIMEOUT_S`; `bot/services/units.py` · `counted`; `bot/services/user_status.py` · `bot_xui` |
| D3 | Панель вернула словарь. | `bot/services/user_status.py` · `read_traffic` |
| D4 | Плательщик: «💎 Подписка до ДД.ММ.ГГГГ · использовано X из Y»; истёкший — «⌛ Подписка закончилась …», без трафика. Демо: «🎁 Демо: X из Y в этом месяце, обновится 01.ММ» (дата месячного сброса, B1). Y — total панели, при 0 — users.quota_gb. Ниже — правило подсчёта. | `bot/services/user_status.py` · `menu_status_lines`; `bot/services/user_status.py` · `next_demo_reset`; `bot/services/user_status.py` · `is_payer`; `bot/services/user_status.py` · `lapsed`; `bot/services/user_status.py` · `human_size` |
| D5 | Демо: «🎁 Демо: Y в месяц» по users.quota_gb (или просто «🎁 Демо»); плательщику — тариф и дата. | `bot/services/user_status.py` · `menu_status_lines` |
| D6 | Команда /stats или кнопка stats / stats:‹id› из старых сообщений: в меню её больше нет (§72). Чужой stats:‹id› открывается только админу. | `bot/handlers/commands.py` · `CommandHandler.handle_stats`; `bot/handlers/callbacks/user.py` · `StatsRequestHandler.handle` |
| D7 | Админ по id. /stats админа забирает админский обработчик (он зарегистрирован раньше). | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats`; `bot/handlers/commands.py` · `CommandHandler.handle_stats` |
| D8 | Сводка из bot.db по статусам и платформам, трафика в ней нет. | `bot/handlers/admin/stats.py` · `AdminStatsMixin.show_overall_stats`; `bot/services/notifications.py` · `NotificationService.notify_stats` |
| D9 | Есть users.email. | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats` |
| D10 | «❌ Ключа пока нет — нажми /start.» | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats` |
| D11 | То же чтение, что в D2. | `bot/services/user_status.py` · `read_traffic` |
| D12 | Панель вернула словарь. | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats` |
| D13 | «📊 Трафик. Использовано: X из Y (P %), ⬇️ Получено · ⬆️ Отправлено» на языке пользователя. Y — total панели, при 0 — норма демо без приложения (5 ГБ) при любом тарифе. Ниже — ссылка на NekoVPN демо ниже нормы приложения и правило подсчёта. | `bot/services/user_status.py` · `stats_text`; `bot/services/demo_tiers.py` · `stats_footer` |
| D14 | «Не удалось получить трафик — попробуй через минуту.» | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats` |
| E1 | Задача traffic_snapshot, каждые 30 мин. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._snapshot_traffic_sync` |
| E2 | Берёт сервис панели бота и читает только его локальную x-ui.db (xui.db); API панели здесь не используется. | `bot/services/notifications.py` · `NotificationService._snapshot_traffic_sync` |
| E3 | На entry x-ui.db нет (с панелью бот говорит только по API, §26), поэтому по коду снимки там не пишутся. | `bot/services/notifications.py` · `NotificationService._snapshot_traffic_sync`; `bot/services/xui_service.py` · `XUIService._init_from_settings` |
| E4 | Одна строка на email: время, upload_bytes, download_bytes (байты с последнего сброса); строки без изменений тоже. | `bot/services/notifications.py` · `NotificationService._snapshot_traffic_sync`; `bot/core/database.py` · `Database.init_db` |
| E5 | Задача traffic_history_cleanup раз в сутки: строки старше 90 дней удаляются. | `bot/services/notifications.py` · `NotificationService._cleanup_traffic_history_sync` |
| E6 | Админ в Mini App: запросы /api/admin/* с проверкой админа. | `bot/core/web_server.py` · `WebAppServer._setup_routes` |
| E7 | Панель читается в момент запроса, не bot.db. Список пользователей — израсходовано в ГБ. Сводка — сумма, среднее и число ключей выше 90 % от users.quota_gb (без квоты — 5 ГБ). Узлы — сумма байт всех ключей каждому exit. Сверка клиентов панели с ботом — up/down каждого. | `bot/core/web_server.py` · `WebAppServer.handle_admin_users`; `bot/core/web_server.py` · `WebAppServer.handle_admin_stats`; `bot/core/web_server.py` · `WebAppServer.handle_admin_nodes`; `bot/core/web_server.py` · `WebAppServer.handle_admin_xui_clients` |
| E8 | Карточка пользователя: up и down из панели, доля от users.quota_gb, last_traffic_update — время последнего зеркала (A12). | `bot/core/web_server.py` · `WebAppServer.handle_admin_user_detail` |
| E9 | /api/admin/traffic_history (email или chat_id, days 1–90, дашборд просит 14): точки по снимкам, дельта — разница соседних сумм, при сбросе счётчика 0; итог за окно. | `bot/core/web_server.py` · `WebAppServer.handle_admin_traffic_history` |
| E10 | Есть ли точки за окно. | `bot/core/web_server.py` · `WebAppServer.handle_admin_traffic_history` |
| E11 | Пустой список точек; дашборд пишет «пока нет снепшотов трафика». | `bot/core/web_server.py` · `WebAppServer.handle_admin_traffic_history` |
| E12 | График «MB / 30 мин» по дельтам. | `bot/core/web_server.py` · `WebAppServer.handle_admin_traffic_history` |
| E13 | Админ в Telegram: /user — отдано и получено ключом; /onlines — израсходовано из квоты bot.db у каждого онлайн; кого видел только юнит на exit за последние минуты — тоже онлайн, протокол «Reality (exit-sf)». Панель вживую; её цифры — без юнитов. | `bot/handlers/admin/users.py` · `AdminUsersMixin.show_user`; `bot/handlers/admin/ops.py` · `AdminOpsMixin.show_onlines`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._unit_ages` |
| E14 | Репортёр на exit раз в 5 мин шлёт блок usage из журнала xray: на каких инбаундах и сколько раз принят каждый пользователь (§50). Считаются подключения, не байты. | `scripts/exit_dpi_reporter.py` · `parse_usage`; `bot/core/web_server.py` · `WebAppServer.handle_dpi_exit_report` |
| E15 | protocol_usage (день, chat_id, протокол, подключения) суммируется за день; пишется после строк dpi, чтобы повтор окна после 500 не удвоил. | `bot/core/web_server.py` · `WebAppServer._store_protocol_usage_from`; `bot/core/web_server.py` · `WebAppServer._store_protocol_usage` |
| E16 | В ежедневной чистке dpi_metrics: строки protocol_usage старше 90 дней. | `bot/services/notifications.py` · `NotificationService._cleanup_dpi_metrics_sync` |
| E17 | /usage [дни] (1–30, по умолчанию 7): уникальные пользователи по сети (users.last_asn) и протоколу; xray — протокол, на который пришлось ≥ 20 % подключений пользователя, hy2 — успешная авторизация в hy2_auth_log. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.show_usage`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._usage_report` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/integration/test_xui_api_client.py::TestXUIAPIClientClientOperations::test_get_client_traffic_success`; `tests/integration/test_xui_api_client.py::TestXUIAPIClientClientOperations::test_get_all_clients_stats_success` |
| A2 | — |
| A3 | `tests/unit/test_setup_xhr_exit_sh.py::TestTraffic` |
| A4 | — |
| A5 | — |
| A6 | `tests/unit/test_setup_xhr_exit_sh.py::TestPanelGate` |
| A7 | `tests/unit/test_web_server.py::TestHy2AuthQuotaGate`; `tests/integration/test_hy2_auth_relay.py::TestKeyList::test_the_list_is_what_the_live_callback_lets_in` |
| A8 | — |
| A9 | `tests/unit/test_xui_api_mode.py`; `tests/unit/test_xui_api_client.py::TestXUIAPIClient::test_get_all_clients_stats`; `tests/integration/test_panel_session_closed.py::TestTrafficMirror::test_a_run_leaves_no_session_open`; `tests/integration/test_panel_session_closed.py::TestRunSync` |
| A10 | `tests/integration/test_panel_session_closed.py::TestTrafficMirror::test_an_empty_panel_ends_the_run_with_nothing_written` |
| A11 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_unlimited_and_low_usage_silent`; `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_dedup_within_month` |
| A12 | `tests/integration/test_panel_session_closed.py::TestTrafficMirror::test_a_run_reads_and_writes_what_it_did` |
| A13 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_unlimited_and_low_usage_silent` |
| A14 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_exhausted_demo_gets_buy_hint`; `tests/integration/test_unit_visibility.py::TestTheWarnings` |
| A15 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_exhausted_demo_gets_buy_hint`; `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_exhausted_paid_no_buy_hint`; `tests/integration/test_demo_tiers.py::TestQuotaWarnings`; `tests/integration/test_unit_visibility.py::TestTheWarnings::test_only_the_panels_own_counter_says_paused` |
| A16 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_warns_at_80_percent`; `tests/integration/test_unit_visibility.py::TestTheWarnings::test_both_count_for_the_first_one` |
| A17 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_warns_at_80_percent`; `tests/integration/test_demo_tiers.py::TestQuotaWarnings::test_a_demo_key_under_the_app_allowance_hears_of_the_app` |
| A18 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_dedup_within_month`; `tests/integration/test_migration.py::TestMigrationV3::test_notification_tracking` |
| A19 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_warns_at_80_percent` |
| A20 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_warns_at_80_percent`; `tests/integration/test_migration.py::TestMigrationV3::test_notification_tracking` |
| A21 | `tests/integration/test_monthly_renew_race.py::TestQuotaAlertsWaitForTheRenewal` |
| B1 | `tests/integration/test_demo_tiers.py::TestMonthlyReset`; `tests/integration/test_xui_client_field_preservation.py::TestMonthlyQuotaResetRoundTripsFlow`; `tests/integration/test_demo_expiry.py::TestSchedulerWiring`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_the_cron_run_waits_for_a_catch_up_under_way` |
| B2 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed` |
| B3 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed` |
| B4 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed` |
| B5 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed`; `tests/integration/test_xui_client_field_preservation.py::TestMonthlyQuotaResetRoundTripsFlow::test_demo_and_paid_reset_keep_flow_on_every_client`; `tests/integration/test_xui_api_client.py::TestXUIAPIClientClientOperations::test_reset_client_traffic_posts_to_fork_route`; `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_paid_users_get_the_same_order_and_recheck`; `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_reset_refused_writes_nothing` |
| B6 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_panel_failure_keeps_counters` |
| B7 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_panel_failure_keeps_counters`; `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_readd_failure_leaves_user_unrenewed`; `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_a_failed_renew_keeps_the_quota`; `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_a_client_that_stays_off_is_told_to_the_admins` |
| B8 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed` |
| B9 | `tests/unit/test_notifications_helpers.py::TestResetPaidQuota::test_resets_active_paid_and_skips_lapsed` |
| B10 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance` |
| B11 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance`; `tests/integration/test_demo_tiers.py::TestAppRecord::test_seen_within_the_week` |
| B12 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance`; `tests/integration/test_demo_tiers.py::TestAllowance` |
| B13 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance`; `tests/integration/test_demo_tiers.py::TestAllowance` |
| B14 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance` |
| B15 | `tests/unit/test_notifications_helpers.py::TestDemoResetDbFallback` |
| B16 | `tests/unit/test_xui_api_mode.py`; `tests/integration/test_xui_client_field_preservation.py::TestUpdateFieldsPreservesPerInboundFields::test_renew_client_round_trips_flow`; `tests/integration/test_monthly_renew_race.py::TestRenewOrder::test_a_client_that_spent_last_month_comes_back_on`; `tests/unit/test_xui_api_mode.py::test_renew_client_resets_before_it_writes`; `tests/unit/test_xui_api_mode.py::test_renew_client_writes_nothing_when_reset_fails`; `tests/integration/test_demo_expiry.py::TestTheRenewalsExpiry`; `tests/unit/test_monthly_renewal.py::TestDemoKeyExpiry` |
| B17 | `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_detached_client_readded_and_renewed_again` |
| B18 | `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_attached_client_is_never_readded`; `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_no_uuid_skips_readd`; `tests/integration/test_xui_client_attached.py` |
| B19 | `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_detached_client_readded_and_renewed_again`; `tests/unit/test_notifications_helpers.py::TestDemoResetReprovisionFallback::test_readd_failure_leaves_user_unrenewed` |
| B20 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance` |
| B21 | `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance` |
| B22 | `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_paid_users_get_the_same_order_and_recheck` |
| B23 | `tests/integration/test_monthly_renew_race.py::TestRenewOrder::test_the_recheck_sees_what_the_panel_shows`; `tests/integration/test_monthly_renew_race.py::TestRenewOrder::test_a_panel_that_cannot_be_read_is_not_all_right`; `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_a_client_that_stays_off_is_told_to_the_admins` |
| B24 | `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_every_demo_user_starts_the_month_on` |
| B25 | `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_the_recheck_renews_a_client_the_panel_turned_off_again`; `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_a_client_that_stays_off_is_told_to_the_admins` |
| B26 | `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_every_demo_user_starts_the_month_on`; `tests/integration/test_monthly_renew_race.py::TestMonthlyJob::test_a_run_that_renewed_nobody_records_no_month` |
| B27 | `tests/integration/test_demo_expiry.py::TestSchedulerWiring`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_a_bot_down_at_midnight_renews_the_month_at_start` |
| B28 | `tests/unit/test_monthly_renewal.py::TestCatchUpDue`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_a_bot_down_at_midnight_renews_the_month_at_start` |
| B29 | `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_a_month_that_went_through_is_left_alone`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_the_first_start_records_its_month` |
| B30 | `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_a_bot_down_at_midnight_renews_the_month_at_start`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_a_bot_down_for_a_week_turns_the_keys_back_on`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_one_catch_up_a_month`; `tests/integration/test_demo_expiry.py::TestMissedRenewal::test_the_catch_up_waits_for_a_run_under_way` |
| B31 | `tests/integration/test_renewal_exit_users.py::TestTheSyncIsAlive`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_sync_not_seen_alive_is_not_counted_on`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_renewal_that_broke_off_halfway`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_the_catch_up_does_the_same`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_local_panel_is_not_this_ones_business` |
| B32 | `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_live_sync_is_left_to_bring_them_back` |
| B33 | `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_without_the_sync_xray_is_restarted_after_the_last_edit`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_panel_that_refuses_twice`; `tests/integration/test_renewal_exit_users.py::TestAfterTheRenewal::test_a_restart_that_did_not_happen_is_told` |
| C1 | `tests/integration/test_demo_tiers.py::TestProfileFetch` |
| C2 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_same_gates_as_sub` |
| C3 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_same_gates_as_sub` |
| C4 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_read_only`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_a_provider_refresh_is_not_a_profile_fetch` |
| C5 | `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_only_proxies_and_provider_headers` |
| C6 | `tests/integration/test_demo_tiers.py::TestRecognisingTheApp`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_another_client_changes_nothing` |
| C7 | `tests/integration/test_demo_tiers.py::TestProfileFetch::test_the_apps_fetch_raises_a_demo_key`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_a_paid_key_is_recorded_but_untouched`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_one_call_per_key_in_flight`; `tests/integration/test_demo_tiers.py::TestAppRecord` |
| C8 | `tests/integration/test_demo_tiers.py::TestRaise::test_nothing_to_do`; `tests/integration/test_demo_tiers.py::TestRaise::test_reads_the_user_fresh` |
| C9 | `tests/integration/test_demo_tiers.py::TestRaise::test_nothing_to_do`; `tests/integration/test_demo_tiers.py::TestRaise::test_a_refused_update_keeps_the_quota_for_the_next_try` |
| C10 | `tests/integration/test_demo_tiers.py::TestRaise::test_a_demo_key_gets_the_app_allowance` |
| C11 | `tests/integration/test_demo_tiers.py::TestRaise::test_a_refused_update_keeps_the_quota_for_the_next_try` |
| C12 | `tests/integration/test_demo_tiers.py::TestRaise::test_a_demo_key_gets_the_app_allowance`; `tests/integration/test_demo_tiers.py::TestProfileFetch::test_the_apps_fetch_raises_a_demo_key` |
| C13 | `tests/integration/test_demo_tiers.py::TestPlanHeader::test_the_clash_profile_carries_it` |
| C14 | `tests/integration/test_demo_tiers.py::TestPlanHeader` |
| C15 | `tests/integration/test_unit_visibility.py::TestWhereTheUserReadsIt::test_the_apps_quota_card`; `tests/integration/test_clash_channels.py::TestClashProxiesFormat::test_read_only` |
| C16 | — |
| D1 | `tests/integration/test_bot_flow.py::TestMenu` |
| D2 | `tests/integration/test_bot_flow.py::TestMenu::test_a_hung_panel_costs_the_cap_then_is_skipped`; `tests/integration/test_unit_visibility.py::TestWhereTheUserReadsIt::test_the_menu_and_the_traffic_screen` |
| D3 | `tests/integration/test_bot_flow.py::TestMenu::test_no_panel_answer_shows_the_plan` |
| D4 | `tests/integration/test_bot_flow.py::TestMenu::test_a_demo_with_the_panels_numbers`; `tests/integration/test_bot_flow.py::TestMenu::test_a_payer_renews`; `tests/integration/test_bot_flow.py::TestMenu::test_a_lapsed_payer` |
| D5 | `tests/integration/test_bot_flow.py::TestMenu::test_no_panel_answer_shows_the_plan` |
| D6 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_can_handle_exact_and_pattern`; `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_idor_protection_for_stats`; `tests/unit/test_idor_protection.py::TestExistingStatsProtection`; `tests/integration/test_handlers.py::TestHandlerIntegration::test_callback_stats_routes` |
| D7 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_admin_can_view_any_stats`; `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_sends_admin_stats_notification` |
| D8 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_sends_admin_stats_notification`; `tests/unit/test_admin_handlers_edge_cases.py::TestAdminStatsEdgeCases` |
| D9 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_handles_missing_user_for_stats`; `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_handles_user_without_email` |
| D10 | `tests/unit/test_idor_protection.py::TestStatsCallbackRealTraffic::test_send_stats_user_without_email` |
| D11 | `tests/unit/test_idor_protection.py::TestStatsCallbackRealTraffic::test_send_stats_fetches_real_traffic` |
| D12 | `tests/unit/test_idor_protection.py::TestStatsCallbackRealTraffic::test_send_stats_no_data_available` |
| D13 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_formats_traffic_stats_correctly`; `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_calculates_percentage_correctly`; `tests/integration/test_demo_tiers.py::TestTexts::test_stats_footer` |
| D14 | `tests/unit/test_idor_protection.py::TestStatsCallbackRealTraffic::test_send_stats_no_data_available`; `tests/unit/test_user_callbacks.py::TestStatsRequestHandler::test_handles_missing_traffic_data` |
| E1 | — |
| E2 | — |
| E3 | — |
| E4 | — |
| E5 | — |
| E6 | `tests/unit/test_web_server.py::TestWebAppServer::test_admin_users_endpoint_unauthorized` |
| E7 | `tests/unit/test_web_server.py::TestWebAppServer::test_admin_users_endpoint_success`; `tests/integration/test_email_user_labels.py::TestDashboardData::test_the_panel_comparison_carries_the_address` |
| E8 | `tests/integration/test_email_user_labels.py::TestDashboardData::test_the_detail_card_carries_the_address` |
| E9 | — |
| E10 | — |
| E11 | — |
| E12 | — |
| E13 | `tests/unit/test_admin_users_handlers.py::TestAdminUsersEdgeCases::test_show_user_with_traffic_stats`; `tests/unit/test_admin_ops_comprehensive.py::TestShowOnlines::test_onlines_single_user`; `tests/integration/test_unit_visibility.py::TestWhoIsOnline` |
| E14 | `tests/unit/test_exit_dpi_reporter.py::TestUsageBlock`; `tests/integration/test_adviser.py::TestUsage::test_a_failed_dpi_insert_adds_no_usage` |
| E15 | `tests/integration/test_adviser.py::TestUsage::test_the_usage_block_counts_every_inbound`; `tests/integration/test_adviser.py::TestUsage::test_two_windows_of_presence_sum_per_day` |
| E16 | — |
| E17 | `tests/integration/test_adviser.py::TestUsage::test_usage_table`; `tests/integration/test_adviser.py::TestUsage::test_url_tests_do_not_make_a_user` |

## Пробелы в тестах

- A2, A5 — у hy2-моста нет ни одного теста: ни сложения байт в client_traffics, ни хранения невнесённого, ни разрыва сессий.
- A4, C16 — внешнее поведение (панель выключает клиента, клиент показывает квоту) тестами не воспроизводится; тесты только подставляют поле enable.
- A8 — регистрацию задач в планировщике (A8, E1, E5) не проверяет ничего; B1 и B27 — `TestSchedulerWiring` с настоящим APScheduler (в CI; локально без него тест пропускается).
- A9–A12 — задачу-зеркало тест запускает против фейковой панели по HTTP, настоящую панель не запускает.
- A19 — письмо ext_*-пользователю (почтовая ветка доставки) для предупреждений и сбросов не проверено; проверен только Telegram.
- B2, B10 — ключ со статусом support_topic на 1-е число не продлевает ни один проход; теста на это нет, как и самого продления.
- B30 — повтор вручную после неудачного догоняющего (§74) не проверен.
- B22–B25 — настоящую панель тест не запускает. Её поведение 01.12.2026 повторяет фейковая RacePanel: запись включает строку трафика, сброс включение не трогает, задача трафика выключает клиента на квоте и снимает flow.
- B14 — ветка «API нет» из самой задачи (переход к B15) не проверена; B15 проверен отдельным вызовом.
- B20 — у демо проверяется только quota_gb; обнуление users.traffic_up/down — нет.
- C15 — `expire` в subscription-userinfo не проверяется нигде; `download` и `total` проверены.
- D6 — команда /stats не-админа (CommandHandler.handle_stats) напрямую не вызывается ни одним тестом.
- E1–E5 — снимки traffic_history и их чистка без тестов, в том числе ранний выход без локальной x-ui.db.
- E7 — сводка (handle_admin_stats) и узлы (handle_admin_nodes) без тестов; у списка проверено только consumed_gb, у сверки клиентов — только подписи.
- E8 — цифры трафика и доля квоты в карточке не проверяются (тест смотрит адрес).
- E9–E12 — история для графика (дельты, сброс счётчика, окно) без тестов.
- E16 — удаление старых строк protocol_usage не проверяется (тест чистки смотрит только healthcheck_reports).
