# 09. Оплата

Платный доступ. Юзер покупает его за звёзды Telegram: /buy, «💳 Купить» / «💳 Продлить» в меню, /start buy из NekoVPN. Админ выдаёт его командой /approve_payment или кнопкой «⭐ Paid» в дашборде.
Все три пути считают срок одинаково — от текущего срока, пока он не прошёл, в UTC — и сводятся к grant_paid_access (часть 2): статус paid, срок, квота, limitIp, строка subscriptions, ключ на панели exit; DE-резерв открывается при следующем /sub, пока срок не прошёл. DE-резерв только для плательщиков: демо с открытым тикетом его не получает, как и RU-зону (B17).
Раз в час таймер напоминает об окончании за сутки: по строке subscriptions, а плательщику без строки — по сроку в users (часть 4). После срока панель выключает ключ, профиль теряет сервер DE, а клиента с DE-панели снимает следующий /sub или /kit (D15) или часовая зачистка (D16); новая оплата включает тот же ключ. Один платёж звёздами выдаёт доступ один раз, сколько бы раз Telegram его ни доставил, если у платежа есть charge_id и журнал оплат доступен (A20).
Ежемесячный сброс трафика платных — в [10-traffic-accounting.md](10-traffic-accounting.md).

## Схема: часть 1

Покупка за звёзды Telegram.

```mermaid
flowchart TD
    A1["/buy или /start buy"]
    A2["«💳 Купить» / «💳 Продлить»"]
    A3["Меню тарифов: 1, 3, 6, 12 мес"]
    A4["Тап тарифа: счёт на звёзды"]
    A5{"Счёт отправлен?"}
    A6["«⚠️ Не удалось создать счёт»"]
    A7["Telegram: окно оплаты звёздами"]
    A8{"payload вида sub:…:…?"}
    A9["Отказ «Не распознан тип подписки.»"]
    A10["Звёзды списаны: successful_payment"]
    A11{"Юзер есть в базе?"}
    A12["Только строка в логе"]
    A13["Срок: max(сейчас, срок) + 30×N дней"]
    A14["Выдача платного доступа (часть 2)"]
    A15["Аудит «payment_stars»"]
    A16["Юзеру «🎉 Подписка активирована!»"]
    A17{"Форум и топик оплат?"}
    A18["Топик оплат: «💰 … продлил подписку»"]
    A19["Личка SUPER_ADMIN_ID"]
    A20{"charge_id в журнале оплат?"}
    A21["Журнал: charge_id и срок до выдачи"]
    A22["Повторная доставка: ничего"]
    A23["Срок первой доставки, не раньше своего"]
    A24["Журнал: выдано"]
    A1 --> A3
    A2 --> A3
    A3 --> A4 --> A5
    A5 -->|нет| A6
    A5 -->|да| A7 --> A8
    A8 -->|нет| A9
    A8 -->|да| A10 --> A11
    A11 -->|нет| A12
    A11 -->|да| A13 --> A20
    A20 -->|нет| A21 --> A14
    A20 -->|"есть, выдан"| A22
    A20 -->|"есть, не выдан"| A23 --> A14
    A20 -->|"нет charge_id или ошибка журнала"| A14
    A14 -->|"строка в журнале"| A24 --> A15
    A14 -->|"строки нет"| A15
    A15 --> A16 --> A17
    A17 -->|да| A18
    A17 -->|нет| A19
    A18 -->|не ушло| A19
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class A7,A10 ext
```

## Схема: часть 2

grant_paid_access — общий для оплаты звёздами (A14), /approve_payment (C5) и кнопки дашборда (C14).

```mermaid
flowchart TD
    B1{"Юзер есть в базе?"}
    B2["status_ok = false, выход"]
    B3["bot.db: срок, квота, limitIp не ниже нормы"]
    B4{"Статус уже paid?"}
    B5{"Переход в paid разрешён?"}
    B6["Статус paid"]
    B7["Статус прежний: status_ok = false"]
    B8["subscriptions: срок активным строкам, нет строки — новая"]
    B9{"Ключ уже выдан?"}
    B10["Панель не трогаем: panel_ok = None"]
    B11["Панель exit: срок, enable, квота, limitIp"]
    B12{"Панель приняла?"}
    B13["Вернуть клиента с тем же uuid"]
    B14{"Вернулся и обновлён?"}
    B15["panel_ok = true"]
    B16["panel_ok = false"]
    B17["Следующий /sub: DE-резерв, пока срок не прошёл"]
    B18["Фоном: клиент на DE-панели"]
    B1 -->|нет| B2
    B1 -->|да| B3 --> B4
    B4 -->|да| B8
    B4 -->|нет| B5
    B5 -->|да| B6 --> B8
    B5 -->|нет| B7 --> B8
    B8 --> B9
    B9 -->|нет| B10
    B9 -->|да| B11 --> B12
    B12 -->|да| B15
    B12 -->|нет| B13 --> B14
    B12 -->|ошибка| B16
    B14 -->|да| B15
    B14 -->|нет| B16
    B10 -.-> B17
    B15 -.-> B17
    B16 -.-> B17
    B17 --> B18
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class B11,B13,B18 ext
```

## Схема: часть 3

Выдача админом: команда /approve_payment и кнопка «⭐ Paid» в дашборде.

```mermaid
flowchart TD
    C1["Админ: /approve_payment @x"]
    C2{"Юзер найден?"}
    C3["«❌ Пользователь не найден.»"]
    C4["Срок max(сейчас, срок) + 30 дней, UTC; строка subscriptions"]
    C5["Выдача платного доступа (часть 2)"]
    C6{"Панель не приняла?"}
    C7["Админу «⚠️ x-ui sync failed…»"]
    C8["Юзеру «✅ Оплата подтверждена!»"]
    C9["Админу «✅ Оплата … подтверждена»"]
    C10["Дашборд: «⭐ Paid» (grant_paid)"]
    C11{"Переход в paid разрешён?"}
    C12["Ответ 400, ничего не выдано"]
    C13["Срок max(сейчас, срок) + 30 дней, UTC; строка subscriptions"]
    C14["Выдача платного доступа (часть 2)"]
    C15["Юзеру «⭐ Вам выдан полный доступ!»"]
    C16["Дашборд: статус обновлён"]
    C1 --> C2
    C2 -->|нет| C3
    C2 -->|да| C4 --> C5 --> C6
    C6 -->|да| C7 --> C8
    C6 -->|нет| C8
    C8 --> C9
    C10 --> C11
    C11 -->|нет| C12
    C11 -->|да| C13 --> C14 --> C15 --> C16
```

## Схема: часть 4

Напоминание, конец срока и продление тем же ключом.

```mermaid
flowchart TD
    D1["Каждый час: проверка окончания подписок"]
    D2{"Подписка кончается за 24 ч?"}
    D3["Без напоминания"]
    D4{"Напоминали за 24 ч?"}
    D5["«⏳ Напоминание»: истекает через 24 часа"]
    D6["Срок прошёл: панель выключает ключ"]
    D7["«🔑 Мой ключ»"]
    D8{"Клиент ещё на панели?"}
    D9["Карточка ключа"]
    D10{"Подписка кончилась?"}
    D11["«⌛ Платная подписка закончилась…»"]
    D12["Вернуть ключ с тарифными значениями"]
    D13["Оплата звёздами (часть 1)"]
    D14["Тот же uuid снова работает"]
    D15["/sub или /kit: клиент снят с DE-панели"]
    D16["Каждый час: зачистка DE-панели"]
    D1 --> D2
    D2 -->|нет| D3
    D2 -->|да| D4
    D4 -->|да| D3
    D4 -->|нет| D5
    D3 -.->|срок прошёл| D6
    D5 -.->|срок прошёл| D6
    D6 --> D7 --> D8
    D6 -.->|профиль запрошен или /kit| D15
    D6 -.->|приложение молчит| D16
    D8 -->|да| D9
    D8 -->|нет| D10
    D10 -->|да| D11
    D10 -->|нет| D12 --> D9
    D11 -->|«💳 Продлить подписку»| D13
    D9 -.->|«💳 Продлить» или /buy| D13
    D13 --> D14
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class D6,D12,D14,D15 ext
    class D1,D16 timer
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Любой текст, начинающийся с /buy, забирает PaymentHandler: он зарегистрирован первым, раньше админских команд, общих команд и кнопок. Ни статус, ни наличие юзера в базе не проверяются; /buy есть в меню «/» у всех. Ссылка t.me/бот?start=buy — карточка квоты в NekoVPN (§46): /start buy заводит юзера, если его нет, и открывает то же меню. Словом «/buy» на покупку отправляют и тексты: «подписка закончилась» (D11), демо исчерпало месячный трафик, отказ RU-зоны. | `bot/handlers/payments.py` · `PaymentHandler.can_handle`; `bot/handlers/payments.py` · `PaymentHandler.handle`; `bot/main.py` · `register_handlers`; `bot/handlers/commands.py` · `CommandHandler.handle_start`; `bot/core/bot.py` · `Bot.USER_COMMANDS` |
| A2 | Кнопка главного меню, callback buy_menu: «💳 Продлить», если юзер плательщик (status paid или обращение плательщика), иначе «💳 Купить». Тот же callback у «💳 Продлить подписку» в ответе «подписка закончилась» (D11). PaymentHandler перехватывает его раньше общего обработчика кнопок; кнопка из старого сообщения работает так же. Меню уходит в личку нажавшему, нажатие подтверждается. | `bot/services/notifications.py` · `NotificationService.notify_main_menu`; `bot/services/user_status.py` · `is_payer`; `bot/handlers/payments.py` · `PaymentHandler.handle` |
| A3 | «💳 Подписка NekoVPN… Выбери срок:» и по кнопке на тариф: «1 месяц — ⭐ 100 (~150₽)» (рубли = звёзды × 1,5). Цены читаются при каждом показе: настройка plan_Nm_stars из дашборда, затем env PLAN_NM_STARS, затем заводская (100 / 270 / 500 / 900); нечисловое значение пропускается. На /buy меню уходит в чат, где набрана команда. | `bot/handlers/payments.py` · `PaymentHandler._show_plan_menu`; `bot/handlers/payments.py` · `get_active_plans`; `bot/handlers/payments.py` · `PLAN_DEFINITIONS`; `bot/core/web_server.py` · `WebAppServer.handle_admin_plans_set` |
| A4 | Кнопка buy_plan:N. Тариф ищется заново по текущим ценам. Счёт уходит в личку нажавшему: «NekoVPN — срок», «Продление подписки на N мес.», валюта XTR (звёзды), без платёжного провайдера, payload sub:chat_id:N. Устаревшая или испорченная кнопка (нет такого срока, кривые данные, нет отправителя) — ничего не происходит, даже нажатие не подтверждается. | `bot/handlers/payments.py` · `PaymentHandler._on_plan_selected`; `bot/core/telegram_client.py` · `TelegramClient.send_invoice` |
| A5 | sendInvoice вернул результат — да. Нажатие подтверждается в обоих случаях. | `bot/handlers/payments.py` · `PaymentHandler._on_plan_selected`; `bot/core/telegram_client.py` · `TelegramClient.send_invoice` |
| A6 | «⚠️ Не удалось создать счёт. Попробуйте позже.» — ошибка Telegram или сети. | `bot/handlers/payments.py` · `PaymentHandler._on_plan_selected` |
| A7 | Юзер подтверждает оплату, Telegram присылает pre_checkout_query. Опрос перечисляет Telegram нужные типы обновлений, и этот в списке есть: без него оплата зависает на «Оплатить». Ответить надо за 10 с, иначе Telegram отменит оплату; обновления бот обрабатывает по одному, так что медленное обновление перед ним задерживает ответ. | `bot/core/polling.py` · `PollingService.start`; `bot/core/bot.py` · `Bot._handle_update` |
| A8 | Проверяется только вид payload: начинается с sub: и в нём не меньше двух двоеточий. Юзер, его статус, цена и срок не сверяются: оплатить может и забаненный, и юзер без строки в базе, а старый счёт оплачивается по своей старой цене. | `bot/handlers/payments.py` · `PaymentHandler._on_pre_checkout`; `bot/core/telegram_client.py` · `TelegramClient.answer_pre_checkout_query` |
| A9 | ok = false с текстом «Не распознан тип подписки.»: Telegram показывает его, звёзды не списываются. На деле не случается — payload формирует сам бот. | `bot/handlers/payments.py` · `PaymentHandler._on_pre_checkout` |
| A10 | Telegram списал звёзды и прислал сообщение с successful_payment (сумма, charge_id). Payload не разобран или срок не число — только запись в лог (на деле недостижимо). Чат из payload не совпал с чатом события — берётся чат события. charge_id — ключ журнала оплат (A20). | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A11 | Юзер ищется по чату события. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A12 | Звёзды списаны, но доступ не выдан: юзеру ничего не сказано, нет ни аудита, ни сообщения админу. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A13 | max(сейчас, текущий срок) + 30 × N дней, UTC без пояса: купленное сверху прибавляется к остатку. Нечитаемая дата — счёт от сейчас, дата с поясом переводится в UTC. То же правило у /approve_payment и дашборда (C4, C13). | `bot/services/billing.py` · `extended_paid_until`; `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A14 | grant_paid_access с новым сроком (часть 2), строка subscriptions без своей — с планом stars. Его status_ok не смотрится; panel_ok = false — только предупреждение в логе. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment`; `bot/services/billing.py` · `grant_paid_access` |
| A15 | Строка admin_actions: self-serve, payment_stars, chat_id, «+N мес, X ⭐, tx=charge_id». В /recent видно действие без подробностей. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment`; `bot/core/database.py` · `Database.log_admin_action` |
| A16 | «🎉 Подписка активирована! / Теперь у тебя N мес. доступа / Действует до ДД.ММ.ГГГГ / 💡 Продолжай пользоваться тем же ключом — ничего менять не нужно / X ⭐ списано». Только по-русски. Уходит всегда, когда дошло до A14: и если панель не приняла, и если статус не сменился — юзер в new, pending_demo, platform_select, rejected или banned остаётся в своём статусе, и «🔑 Мой ключ» ключа ему не даст. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A17 | FORUM_ENABLED и TOPIC_PAYMENTS заданы. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A18 | «💰 юзер продлил подписку на N мес за X ⭐ (до ГГГГ-ММ-ДД)» в топик оплат форум-группы. Отправка упала — тот же текст идёт в личку (A19). | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment`; `bot/utils/user_label.py` · `user_label` |
| A19 | Тот же текст в личку SUPER_ADMIN_ID, если он задан; иначе никому. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A20 | Журнал оплат stars_payments, ключ — charge_id. Telegram доставляет платёж ещё раз, если бот остановился, не успев запросить следующую пачку обновлений (деплой, падение): пачку подтверждает только следующий getUpdates. Нет charge_id или журнал недоступен — выдача без проверки, как раньше: оплата не теряется. | `bot/services/stars_payments.py` · `begin`; `bot/core/polling.py` · `PollingService.start` |
| A21 | Строка пишется до выдачи: charge_id, chat_id, месяцы, звёзды, срок из A13, время. Таблицу создаёт первая оплата; она входит в ежедневный бэкап (её нет в BOT_DB_LEFT_OUT): это учёт оплат, а возврат звёзд делается по charge_id. | `bot/services/stars_payments.py` · `begin`; `bot/services/stars_payments.py` · `CREATE_SQL`; `scripts/service_backup.py` · `BOT_DB_LEFT_OUT` |
| A22 | charge_id уже выдан: ни выдачи, ни сообщений юзеру и админу, ни аудита — только строка в логе. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment` |
| A23 | Первая доставка прервалась между записью и концом выдачи (выдано не отмечено): выдача повторяется со сроком из журнала, но не раньше текущего срока юзера. grant_paid_access пишет абсолютные значения, так что повтор с той же датой даёт одну выдачу. | `bot/handlers/payments.py` · `PaymentHandler._on_successful_payment`; `bot/services/stars_payments.py` · `begin` |
| A24 | В журнале отмечается время выдачи (granted_at). Без charge_id или при сбое журнала отмечать нечего: выдача прошла без проверки (A20). | `bot/services/stars_payments.py` · `finish` |
| B1 | Юзер по chat_id. | `bot/services/billing.py` · `grant_paid_access` |
| B2 | Ничего не записано, status_ok = false. Вызывающие сюда не попадают: оплата останавливается раньше (A11), /approve_payment и дашборд ищут юзера сами. | `bot/services/billing.py` · `grant_paid_access` |
| B3 | subscription_expiry = новый срок. Квота = max(своя, PAID_TRAFFIC_GB, по умолчанию 100 ГБ); 0, безлимит от админа, остаётся 0. limitIp = max(свой, PAID_LIMIT_IP, по умолчанию 5); 0, без лимита, остаётся 0; PAID_LIMIT_IP ≤ 0 означает «без лимита». Пишется до смены статуса. Израсходованный трафик оплата не сбрасывает и квоты сверх нормы не добавляет: плательщик, выбравший месячную квоту, после продления ждёт сброса 1-го числа. | `bot/services/billing.py` · `grant_paid_access`; `bot/services/billing.py` · `paid_quota_gb`; `bot/services/billing.py` · `paid_limit_ip` |
| B4 | Статус paid — переход пропускается. | `bot/services/billing.py` · `grant_paid_access` |
| B5 | Машина состояний: в paid можно только из demo и support_topic. Из support_topic оплата переводит в paid: тема обращения в форуме остаётся, но сообщения юзера в неё больше не идут — они маршрутизируются туда только при статусе support_topic. | `bot/core/state_machine.py` · `StateMachine.transition`; `bot/config/constants.py` · `STATE_TRANSITIONS`; `bot/handlers/messages.py` · `MessageHandler.handle` |
| B6 | Статус paid, previous_state = прежний; бот забывает запомненную строку hy2, чтобы hy2 спросил новый статус. По статусу paid юзера узнают платные протоколы каскада в /sub, RU-зона (пока срок не прошёл) и DE-резерв (B17). | `bot/core/state_machine.py` · `StateMachine.transition`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order`; `bot/services/ru_exit.py` · `is_eligible` |
| B7 | status_ok = false и предупреждение в логе. Срок, квота и limitIp из B3 уже записаны, панель ниже обновляется. Никто из вызывающих status_ok не проверяет. | `bot/services/billing.py` · `grant_paid_access` |
| B8 | Всем активным строкам subscriptions юзера — новый срок. Нет активной строки — создаётся одна с этим сроком: план stars у оплаты звёздами, monthly у выдачи админом (их строки обычно уже есть, C4, C13). Её читает напоминание за сутки (D2). Ошибка — только в лог. | `bot/services/billing.py` · `grant_paid_access` |
| B9 | Есть email ключа и сервис панели. | `bot/services/billing.py` · `grant_paid_access` |
| B10 | panel_ok = None. Первый ключ, взятый потом через «🔑 Мой ключ», создаётся с демо-квотой и сроком нового демо-ключа (DEMO_DAYS, но не раньше 8-го следующего месяца, §74), и квота в bot.db тоже становится демо; limitIp остаётся платным (§44, «не сделано»). | `bot/services/billing.py` · `grant_paid_access`; `bot/handlers/callbacks/user.py` · `GetKeyHandler._create_new_key` |
| B11 | Клиенту по email на панели exit: expiryTime = срок в мс, enable = true, totalGB и limitIp из B3. Обновление на месте: использованные байты не трогаются. | `bot/services/billing.py` · `_paid_client_values`; `bot/services/xui_service.py` · `XUIService.sync_client_settings_sync` |
| B12 | false — клиента на панели нет (давно истёкших панель отцепляет) или ошибка. Исключение — сразу panel_ok = false, без возврата клиента. | `bot/services/billing.py` · `grant_paid_access` |
| B13 | Только если есть uuid: клиент добавляется с тем же uuid и email (flow xtls-rprx-vision, те же значения), затем ещё одно обновление на месте — иначе старая строка учёта (enable = 0, старый срок) продолжает его выключать. Ключи в приложениях юзера начинают работать без переустановки. | `bot/services/billing.py` · `readd_client`; `bot/services/xui_service.py` · `XUIService.add_client_sync`; `bot/services/xui_service.py` · `XUIService.sync_client_settings_sync` |
| B14 | Прошли и добавление, и обновление. | `bot/services/billing.py` · `readd_client` |
| B15 | Ключ на панели — с новым сроком, включён. | `bot/services/billing.py` · `grant_paid_access` |
| B16 | Ключ на панели остаётся как был, возможно выключенным, а юзеру всё равно сообщают об успехе (A16, C8, C15). Сам бот не повторяет: отцеплённого клиента вернёт «🔑 Мой ключ» с платными значениями (D12), привязанного, но не обновлённого чинят только руками, например аудитом платных ключей с --apply (§44). | `bot/services/billing.py` · `grant_paid_access`; `scripts/paid_keys_audit.py` · `apply` |
| B17 | Плательщику, пока срок не прошёл (без даты — без ограничения, как в меню), профиль получает сервер DE-резерва «имя-de», в том числе в группу звонков (sing-box, Clash); xray, ссылки и файлы /kit тоже несут сервер. Плательщик — статус paid или открытый тикет плательщика: support_topic со сроком или с paid до тикета, то же правило, что у RU-зоны, xhr и SSH-выхода. Демо с открытым тикетом сервера не получает (решение владельца 02.12); клиента, заведённого раньше, снимает следующий /sub или /kit (D15) или часовая зачистка (D16). DE не настроен — ничего. Срабатывает, когда приложение юзера само обновит подписку. | `bot/services/fallback_node.py` · `reserve_allowed`; `bot/services/user_status.py` · `is_payer`; `bot/services/user_status.py` · `lapsed`; `bot/services/subscription.py` · `SubscriptionService._collect_outbounds`; `bot/services/fallback_node.py` · `FallbackNodeService.build_outbound` |
| B18 | Запрос профиля (не обновление списка серверов) ставит фоновую задачу и её не ждёт: пока срок не прошёл, на резервной панели DE заводится клиент с тем же uuid, без срока, квоты и лимита адресов; после срока клиент снимается (D15). Ответ «есть» помнится 10 мин, не ответившая панель пропускается минуту. Ещё клиент удаляется при отзыве ключа. | `bot/core/web_server.py` · `WebAppServer.handle_subscription`; `bot/core/web_server.py` · `WebAppServer._schedule_fallback_provisioning`; `bot/services/fallback_node.py` · `FallbackNodeService.sync_client`; `bot/services/fallback_node.py` · `FallbackNodeService.ensure_client` |
| C1 | Только от админа; при включённом форуме — только в форум-группе (в личке тогда ответ «❌ Unknown command…»). Аргумент — @username или chat_id, остальные слова игнорируются. Без аргумента — «❌ Укажите пользователя: /approve_payment @username». | `bot/handlers/admin/base.py` · `AdminHandlerBase.can_handle`; `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment` |
| C2 | Поиск по @username или chat_id. | `bot/handlers/admin/base.py` · `AdminHandlerBase._resolve_target` |
| C3 | Ответ в тот же топик. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment` |
| C4 | Срок = max(сейчас, текущий срок) + 30 дней в UTC, как у оплаты звёздами (A13): оставшиеся дни плательщика сохраняются. Новая активная строка subscriptions (monthly) с этим сроком; прежние активные строки не закрываются, B8 даёт им тот же срок. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment`; `bot/services/billing.py` · `extended_paid_until`; `bot/core/database.py` · `Database.create_subscription` |
| C5 | grant_paid_access со сроком из C4 (часть 2); status_ok не смотрится. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment`; `bot/services/billing.py` · `grant_paid_access` |
| C6 | panel_ok = false. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment` |
| C7 | «⚠️ x-ui sync failed for chat_id — проверь клиента в панели.» | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment` |
| C8 | «✅ Оплата подтверждена! Ваша подписка активирована.» (ru/en по языку юзера) — только в Telegram: юзер ext_*, у которого есть лишь почта, его не получит. Уходит и тогда, когда статус не сменился. | `bot/services/notifications.py` · `NotificationService.notify_payment_approved` |
| C9 | «✅ Оплата @x подтверждена. Подписка до ГГГГ-ММ-ДД.» C7 и C9 уходят без номера топика: в форуме — в общий топик, а не туда, где набрана команда. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_payment` |
| C10 | Кнопка «⭐ Paid» на карточке юзера или в его окне, затем подтверждение; действие grant_paid уходит с админским заголовком. Нет юзера — 404. | `bot/core/web_server.py` · `WebAppServer.handle_user_action` |
| C11 | Сначала сама смена статуса через машину состояний: из demo, support_topic и paid (тот же статус) — можно. | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/core/state_machine.py` · `StateMachine.transition` |
| C12 | «Invalid transition: статус → paid», ничего не записано. | `bot/core/web_server.py` · `WebAppServer.handle_user_action` |
| C13 | Срок = max(сейчас, текущий срок) + 30 дней в UTC, то же правило (A13); новая активная строка subscriptions (monthly) с этим сроком. | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/services/billing.py` · `extended_paid_until`; `bot/core/database.py` · `Database.create_subscription` |
| C14 | grant_paid_access (часть 2); статус уже paid. panel_ok = false — только запись в лог, дашборд показывает успех. | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/services/billing.py` · `grant_paid_access` |
| C15 | «⭐ Вам выдан полный доступ! / Теперь доступны все протоколы и резервный сервер в Германии. Обновите подписку в приложении, чтобы изменения подтянулись.» (ru/en); юзеру ext_* — письмом. Без сервиса уведомлений не уходит ничего, хотя доступ уже выдан. Turbo текст не называет: он выключен с 21.09 (до 01.12 обещал «включая Hysteria2 Turbo», §76). | `bot/core/web_server.py` · `WebAppServer._execute_action_side_effects`; `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| C16 | Аудит webapp_grant_paid, событие user_update по WebSocket, ответ JSON с новым статусом. | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/core/web_server.py` · `WebAppServer._broadcast_ws` |
| D1 | Планировщик бота раз в час запускает проверку в своём потоке. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._check_expiring_subscriptions_sync`; `bot/services/notifications.py` · `NotificationService.check_expiring_subscriptions` |
| D2 | Активные строки subscriptions, чей срок в ближайшие 24 ч, и плательщики (paid, support_topic) без активной строки — по сроку в users: у тех, кто платил только звёздами до выкатки этого изменения (§75), строки нет до следующей оплаты (B8). У кого строка есть, решает строка. | `bot/core/database.py` · `Database.get_expiring_subscriptions` |
| D3 | Ничего не отправляется. | `bot/services/notifications.py` · `NotificationService.check_expiring_subscriptions` |
| D4 | Журнал notification_log, тип expiry_24h: не чаще раза в 24 ч на юзера. Отметка ставится после отправки. | `bot/core/database.py` · `Database.was_notified`; `bot/core/database.py` · `Database.mark_notified` |
| D5 | «⏳ Напоминание / Ваша VPN подписка истекает через 24 часа. / Продлите подписку, чтобы избежать отключения.» Только по-русски, без кнопки и без /buy, только в Telegram: юзеру ext_* не дойдёт, но отметка всё равно ставится. | `bot/services/notifications.py` · `NotificationService.notify_expiry_24h` |
| D6 | Клиента выключает сама панель exit по expiryTime из B11; бот ничего не делает, статус остаётся paid. Меню показывает «⌛ Подписка закончилась ДД.ММ.ГГГГ.» и кнопку «💳 Продлить», кнопки RU-зоны нет, ежемесячный сброс трафика такого юзера пропускает. DE-резерв закрыт: профиль /sub больше не несёт сервер DE, а клиента с DE-панели снимает следующий /sub или /kit (D15). | `bot/services/billing.py` · `tier_client_values`; `bot/services/user_status.py` · `lapsed`; `bot/services/user_status.py` · `menu_status_lines`; `bot/services/fallback_node.py` · `reserve_allowed` |
| D7 | Кнопка меню my_key. Пускает статусы demo, paid, support_topic, иначе «⚠️ Для получения ключа нужно пройти одобрение…». /mykey и /sub панель не спрашивают и сразу шлют карточку. | `bot/handlers/callbacks/user.py` · `GetKeyHandler._process_key_request`; `bot/handlers/commands.py` · `CommandHandler.handle_sub` |
| D8 | Привязан ли клиент к инбаунду панели; ошибка чтения считается «привязан». Нет сервиса панели — сразу D10. | `bot/handlers/callbacks/user.py` · `GetKeyHandler._resync_existing_key`; `bot/services/xui_service.py` · `XUIService.client_attached_sync` |
| D9 | Обычная карточка ключа. У истёкшего плательщика с привязанным клиентом ключ выключен, и карточка об этом не говорит. | `bot/handlers/callbacks/user.py` · `GetKeyHandler._send_key_to_user`; `bot/handlers/callbacks/user.py` · `build_key_delivery_message` |
| D10 | tier_client_values = None: статус paid с прошедшей датой или обращение (support_topic) с прошедшей датой. Иначе — значения тарифа: плательщику как при оплате, остальным демо-ключ. | `bot/services/billing.py` · `tier_client_values`; `bot/services/ru_exit.py` · `is_eligible` |
| D11 | «⌛ Платная подписка закончилась ДД.ММ.ГГГГ, ключ выключен. Продлить — /buy: после оплаты заработает этот же ключ…» и кнопка «💳 Продлить подписку» (buy_menu → A2). Ru/en. На панель ничего не пишется, панель для ответа не нужна. | `bot/handlers/callbacks/user.py` · `GetKeyHandler._send_lapsed_notice` |
| D12 | Одна попытка вернуть клиента с тем же uuid и значениями тарифа; не вышло — «⚠️ Не удалось восстановить VPN-ключ. Попробуйте через минуту.» | `bot/handlers/callbacks/user.py` · `GetKeyHandler._resync_existing_key`; `bot/services/billing.py` · `readd_client` |
| D13 | Меню тарифов, счёт и оплата из части 1; срок считается от сейчас, потому что старый прошёл. | `bot/handlers/payments.py` · `PaymentHandler.handle` |
| D14 | grant_paid_access включает привязанного клиента с новым сроком (B11), отцеплённого возвращает с тем же uuid (B13): ключи в приложениях менять не нужно. DE-резерв возвращается со следующим /sub (B17, B18). | `bot/services/billing.py` · `grant_paid_access`; `bot/services/billing.py` · `readd_client` |
| D15 | Фоновая задача /sub и поток /kit у истёкшего плательщика и у демо с открытым тикетом: клиент с его uuid удаляется с DE-панели (delClient), если он там есть; ответ «клиента нет» помнится 10 мин, сбой не запоминается. /sub демо без тикета панель не спрашивает. Клиента того, чьё приложение профиль больше не запрашивает, снимает часовая зачистка (D16). | `bot/services/fallback_node.py` · `FallbackNodeService.sync_client`; `bot/services/fallback_node.py` · `reserve_closed`; `bot/services/fallback_node.py` · `FallbackNodeService.drop_client`; `bot/core/web_server.py` · `WebAppServer._schedule_fallback_provisioning`; `bot/services/sos.py` · `SosService.send_kit` |
| D16 | Планировщик бота раз в час: на DE-панели остаются только клиенты тех, кому резерв положен. Клиент снимается (delClient), если его uuid есть у юзера бота и ни один юзер с этим uuid не проходит B17: истёкший плательщик, демо с открытым тикетом или без него, любой статус без резерва. Клиенты чужих uuid (на панели DE есть и не наши) не трогаются; не прочиталась таблица users — не снимается никто. Один вход в панель, одно чтение инбаунда; молчащая панель обрывает проход и пропускается минуту, отказ панели — снова через час. На каждого снятого — строка аудита auto / de_sweep с причиной. Каждый проход пишет в bot.log одну строку о том, чем он кончился: «sweep done, …: removed N, failed M», в том числе когда снимать нечего, или «sweep skipped, …» с причиной. Отказ панели во входе пишется её кодом ответа, без её слов и без наших учётных данных. | `bot/services/notifications.py` · `NotificationService.start_scheduler`; `bot/services/notifications.py` · `NotificationService._sweep_fallback_node_sync`; `bot/services/fallback_node.py` · `FallbackNodeService.sweep`; `bot/services/fallback_node.py` · `FallbackNodeService._login` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/unit/test_payments.py::TestCanHandle`; `tests/unit/test_payments.py::TestHandleRouting::test_routes_buy_command`; `tests/integration/test_demo_tiers.py::TestStartBuy`; `tests/integration/test_bot_flow.py::TestCommands::test_five_commands_in_the_menu` |
| A2 | `tests/integration/test_bot_flow.py::TestMenu::test_a_demo_with_the_panels_numbers`; `tests/integration/test_bot_flow.py::TestMenu::test_a_payer_renews`; `tests/unit/test_payments.py::TestHandleRouting::test_routes_buy_menu_callback`; `tests/unit/test_payments.py::TestHandleRouting::test_answers_callback_on_buy_menu` |
| A3 | `tests/unit/test_payments.py::TestShowPlanMenu`; `tests/unit/test_payments.py::TestHelperFunctions`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_show_plan_menu_sends_keyboard`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_get_active_plans_db_override`; `tests/e2e/test_dashboard_playwright.py::TestPlansSave` |
| A4 | `tests/unit/test_payments.py::TestOnPlanSelected`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_plan_selected_sends_invoice`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_plan_selected_invalid_plan`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_plan_selected_malformed_callback` |
| A5 | `tests/unit/test_payments.py::TestOnPlanSelected::test_answers_callback_query`; `tests/unit/test_payments.py::TestOnPlanSelected::test_sends_error_message_on_invoice_failure` |
| A6 | `tests/unit/test_payments.py::TestOnPlanSelected::test_invoice_failure_sends_error_message`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_plan_selected_invoice_failure_sends_error` |
| A7 | `tests/unit/test_polling.py::TestPollingServiceLoop::test_polling_loop_uses_correct_parameters`; `tests/unit/test_payments.py::TestHandleRouting::test_routes_pre_checkout_query` |
| A8 | `tests/unit/test_payments.py::TestOnPreCheckout`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_pre_checkout_valid_payload` |
| A9 | `tests/unit/test_payments.py::TestOnPreCheckout::test_rejects_invalid_payload_format`; `tests/unit/test_payments.py::TestOnPreCheckout::test_rejects_payload_missing_prefix`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_pre_checkout_malformed_payload` |
| A10 | `tests/integration/test_stars_charge_once.py::TestOneGrantPerCharge`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_invalid_payload_format`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_invalid_months_value`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_chat_id_mismatch`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_payload_mismatch` |
| A11 | `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_unknown_user` |
| A12 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_missing_user`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_unknown_user` |
| A13 | `tests/unit/test_billing.py::TestExtendedPaidUntil`; `tests/integration/test_paid_until_extension.py::TestOneRule`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_extends_subscription_expiry`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_stacks_from_current_expiry`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_invalid_expiry_date`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_stacks_subscription` |
| A14 | `tests/integration/test_stars_charge_once.py::TestOneGrantPerCharge::test_the_second_delivery_does_nothing`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_extends_subscription_expiry`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_full_payment_flow_from_buy_to_activation` |
| A15 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_logs_admin_action`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_logs_admin_action` |
| A16 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_sends_success_message`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_success_message_contains_expiry_date`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_success_message_shows_stars_charged`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_activates_subscription` |
| A17 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_notifies_admin_via_payments_topic`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_notifies_admin_pm_fallback` |
| A18 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_notifies_admin_via_payments_topic` |
| A19 | `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_notifies_admin_pm_fallback`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_no_admin_notification_when_no_admin_id`; `tests/integration/test_payments.py::TestPaymentFlowIntegration::test_on_successful_payment_notifies_admin` |
| A20 | `tests/integration/test_stars_charge_once.py::TestOneGrantPerCharge::test_a_payment_redelivered_after_a_restart_is_granted_once`; `tests/integration/test_stars_charge_once.py::TestThePaymentIsNeverLost` |
| A21 | `tests/integration/test_stars_charge_once.py::TestOneGrantPerCharge::test_the_second_delivery_does_nothing`; `tests/integration/test_stars_charge_once.py::TestBackups` |
| A22 | `tests/integration/test_stars_charge_once.py::TestOneGrantPerCharge` |
| A23 | `tests/integration/test_stars_charge_once.py::TestAGrantCutShort` |
| A24 | `tests/integration/test_stars_charge_once.py::TestAGrantCutShort::test_stopped_after_the_grant_is_not_granted_again` |
| B1 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_missing_user_is_safe` |
| B2 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_missing_user_is_safe` |
| B3 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_promotes_demo_to_paid_everywhere`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_never_lowers_hand_raised_quota`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_an_admins_unlimited_quota_stays_unlimited`; `tests/unit/test_billing.py::TestPaidQuotaGb`; `tests/unit/test_billing.py::TestPaidLimitIp`; `tests/integration/test_limit_ip.py::TestPayment` |
| B4 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_already_paid_skips_transition` |
| B5 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_promotes_demo_to_paid_everywhere`; `tests/unit/test_state_machine.py::TestStateMachine::test_can_transition_invalid` |
| B6 | `tests/integration/test_full_flow.py::TestUpgradeToFullFlow::test_admin_approves_payment`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_full_grant` |
| B7 | — |
| B8 | `tests/unit/test_billing.py::TestSubscriptionsRow`; `tests/integration/test_expiry_reminder.py::TestTheRow`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_updates_subscription_table`; `tests/unit/test_payments.py::TestOnSuccessfulPayment::test_handles_subscription_update_failure` |
| B9 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_no_key_yet_skips_panel` |
| B10 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_no_key_yet_skips_panel` |
| B11 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_promotes_demo_to_paid_everywhere`; `tests/integration/test_mykey_lost_key.py::TestPayer::test_the_values_are_what_a_payment_writes`; `tests/unit/test_xui_sync_client_settings.py::TestXUISyncClientSettings` |
| B12 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovisions_purged_client_with_same_uuid`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_panel_failure_reported_not_raised` |
| B13 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovisions_purged_client_with_same_uuid`; `tests/unit/test_billing.py::TestPaidLimitIp::test_reprovision_carries_the_limit`; `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_a_payment_brings_the_same_key_back` |
| B14 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovision_with_stale_accounting_reports_failure` |
| B15 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_promotes_demo_to_paid_everywhere`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovisions_purged_client_with_same_uuid` |
| B16 | `tests/unit/test_billing.py::TestGrantPaidAccess::test_panel_failure_reported_not_raised`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovision_with_stale_accounting_reports_failure` |
| B17 | `tests/unit/test_fallback_node.py::TestSubscriptionGating`; `tests/unit/test_fallback_node.py::TestReserveGate`; `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_no_format_carries_the_reserve`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_no_format_carries_the_reserve`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_a_payers_ticket_keeps_it`; `tests/unit/test_fallback_node.py::TestReserveGate::test_the_rule_is_the_ru_zones` |
| B18 | `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_a_payment_brings_it_back`; `tests/integration/test_sub_fallback_provisioning.py::TestProvisioningCache`; `tests/integration/test_sub_fallback_provisioning.py::TestSubNeverWaitsForThePanel`; `tests/unit/test_fallback_node.py::TestEnsureClient` |
| C1 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_no_args`; `tests/integration/test_full_flow.py::TestUpgradeToFullFlow::test_admin_approves_payment` |
| C2 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_user_not_found` |
| C3 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_user_not_found` |
| C4 | `tests/integration/test_paid_until_extension.py::TestOneRule`; `tests/integration/test_paid_until_extension.py::TestApprovePayment`; `tests/integration/test_paid_until_extension.py::TestUtc`; `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_creates_monthly_subscription`; `tests/unit/test_admin_handlers_edge_cases.py::TestAdminUsersEdgeCases::test_approve_payment_creates_subscription` |
| C5 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_transitions_to_paid`; `tests/integration/test_full_flow.py::TestUpgradeToFullFlow::test_admin_approves_payment` |
| C6 | — |
| C7 | — |
| C8 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_sends_notification`; `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_with_english_language`; `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_default_language` |
| C9 | `tests/unit/test_admin_users_handlers.py::TestApprovePayment::test_approve_payment_sends_admin_confirmation` |
| C10 | `tests/e2e/test_dashboard_playwright.py::TestDashboardSmoke::test_confirm_flow_grant_paid`; `tests/e2e/test_dashboard_playwright.py::TestDashboardSmoke::test_detail_modal_grant_paid_button` |
| C11 | `tests/unit/test_web_server.py::TestWebAppServer::test_user_action_grant_paid_invalid_transition_400`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_invalid_from_banned`; `tests/unit/test_state_machine.py::TestStateMachine::test_can_transition_same_state` |
| C12 | `tests/unit/test_web_server.py::TestWebAppServer::test_user_action_grant_paid_invalid_transition_400`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_invalid_from_banned` |
| C13 | `tests/integration/test_paid_until_extension.py::TestOneRule`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_full_grant`; `tests/unit/test_web_server.py::TestWebAppServer::test_user_action_grant_paid_runs_billing_grant` |
| C14 | `tests/unit/test_web_server.py::TestWebAppServer::test_user_action_grant_paid_runs_billing_grant`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_full_grant`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_grant_paid_never_lowers_hand_raised_quota` |
| C15 | `tests/integration/test_admin_request_handlers.py::TestDashboard::test_the_grant_promises_no_turbo` |
| C16 | `tests/e2e/test_dashboard_playwright.py::TestDashboardSmoke::test_confirm_flow_grant_paid` |
| D1 | `tests/integration/test_expiry_reminder.py::TestTheReminder`; `tests/unit/test_async_db_calls.py::TestNotificationsAsyncDB::test_check_expiring_subscriptions_uses_to_thread` |
| D2 | `tests/integration/test_expiry_reminder.py::TestTheReminder` |
| D3 | `tests/unit/test_async_db_calls.py::TestNotificationsAsyncDB::test_check_expiring_subscriptions_non_blocking` |
| D4 | `tests/integration/test_expiry_reminder.py::TestTheReminder::test_a_stars_payer_is_reminded_a_day_before`; `tests/integration/test_migration.py::TestMigrationV3::test_notification_tracking`; `tests/unit/test_async_db_calls.py::TestNotificationsAsyncDB::test_check_expiring_subscriptions_uses_to_thread` |
| D5 | `tests/integration/test_expiry_reminder.py::TestTheReminder::test_a_stars_payer_is_reminded_a_day_before` |
| D6 | `tests/integration/test_bot_flow.py::TestMenu::test_a_lapsed_payer`; `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_no_format_carries_the_reserve` |
| D7 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer`; `tests/integration/test_bot_flow.py::TestCommands::test_mykey_is_the_key_card` |
| D8 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_an_attached_lapsed_key_is_left_alone`; `tests/integration/test_xui_client_attached.py` |
| D9 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_an_attached_lapsed_key_is_left_alone` |
| D10 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_a_lapsed_payers_lost_key_stays_off`; `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_a_lapsed_payer_with_a_ticket_gets_the_hint`; `tests/integration/test_mykey_lost_key.py::TestPayer::test_a_payer_gets_the_paid_tier_back` |
| D11 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_a_lapsed_payers_lost_key_stays_off`; `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_the_hint_speaks_english`; `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_the_hint_needs_no_panel`; `tests/unit/test_user_callbacks.py::TestGetKeyHandler::test_a_lapsed_payers_lost_key_is_not_readded` |
| D12 | `tests/integration/test_mykey_lost_key.py::TestPayer`; `tests/integration/test_mykey_lost_key.py::TestDemo`; `tests/integration/test_mykey_lost_key.py::TestFailures` |
| D13 | `tests/unit/test_payments.py::TestHandleRouting::test_routes_buy_menu_callback` |
| D14 | `tests/integration/test_mykey_lost_key.py::TestLapsedPayer::test_a_payment_brings_the_same_key_back`; `tests/unit/test_billing.py::TestGrantPaidAccess::test_reprovisions_purged_client_with_same_uuid` |
| D15 | `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_their_client_comes_off_the_panel`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_the_kit_takes_it_off_too`; `tests/unit/test_fallback_node.py::TestReserveGate::test_sync_client_follows_the_date`; `tests/unit/test_fallback_node.py::TestReserveGate::test_sync_client_follows_the_ticket` |
| D16 | `tests/integration/test_sub_fallback_provisioning.py::TestSweep`; `tests/integration/test_sub_fallback_provisioning.py::TestSweepJob`; `tests/integration/test_sub_fallback_provisioning.py::TestWhatTheLogShows` |

## Пробелы в тестах

- A1 — порядок регистрации обработчиков (PaymentHandler раньше админских команд, общих команд и кнопок) тестом не закреплён.
- A7 — ответ на pre_checkout за 10 с, когда перед ним в очереди медленное обновление, не проверен.
- A20 — повторная доставка проверена на поддельном getUpdates (обновление ждёт, пока его не подтвердит следующий запрос), не на самом Telegram.
- A14 — оплата звёздами на настоящей базе (demo → paid, квота, срок) проверена без панели, а в юнит-тестах этого пути панель — Mock, всегда «принято»: отказ панели (B12–B16) проверен лишь в тестах grant_paid_access.
- A16 — не проверено, что «Подписка активирована» уходит и при panel_ok = false, и когда переход в paid запрещён (new, pending_demo, platform_select, banned).
- A18 — переход в личку, когда отправка в топик оплат упала, не проверен (проверено только «форум выключен»).
- B5 — оплата во время обращения (support_topic → paid, сообщения юзера больше не идут в тему) не проверена.
- B7 — отказ машины состояний (status_ok = false) не проверен ни одним тестом grant_paid_access.
- B10 — первый ключ после оплаты создаётся с демо-значениями: не проверено и не исправлено (§44).
- C6, C7 — предупреждение админу «⚠️ x-ui sync failed» не проверено.
- C9 — ответы /approve_payment без номера топика (в форуме — в общий топик) не проверены.
- C15 — письмо для ext_* и пропуск без сервиса уведомлений не проверены; проверен только текст (без Turbo).
- D5 — отметка «напомнили» без доставки для ext_* не проверена.
- D6 — выключение ключа делает панель exit; со стороны бота проверена только строка меню «⌛ Подписка закончилась».
