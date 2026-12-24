# 03. Выдача ключа и карточка ключа

Ключ — это клиент на панели 3x-ui на exit (uuid и email) и ссылка подписки
`/sub/<token>` от него. Выдачу запускают одобрение (схема 02), ответ про
устройство и «🔑 Мой ключ». Итог — одна карточка ключа: её же показывают
`/mykey`, `/sub` и «📱 Другое устройство». Кнопки «🆘 Не работает» на карточке
нет (владелец, 01.12): сигнал о сбое — из приложения или `/sos` (схема 07).

## Схема: часть 1 — выдача ключа

```mermaid
flowchart TD
    A1["Одобрение, устройство или «🔑 Мой ключ»"] --> A2{"Запрос уже идёт?"}
    A2 -->|да| A3["«Запрос уже обрабатывается»"]
    A2 -->|нет| A4{"Статус с ключом?"}
    A4 -->|нет| A5["«Нужно пройти одобрение» /start"]
    A4 -->|да| A6{"Ключ уже есть?"}
    A6 -->|нет| A7["Новый клиент: демо-квота, лимит адресов, срок до продления"]
    A7 --> A8["Панель: добавить клиента, 3 попытки"]
    A8 --> A9{"Панель приняла?"}
    A9 -->|нет| A10["«Не удалось создать VPN-ключ»"]
    A9 -->|да| A11["Сохранить uuid и email"]
    A6 -->|да| A12{"Клиент на панели?"}
    A12 -->|да| A16["Карточка ключа, часть 2"]
    A12 -->|нет| A13{"Тариф ещё действует?"}
    A13 -->|нет| A14["«Подписка закончилась» и «💳 Продлить»"]
    A13 -->|да| A15["Вернуть клиента с его тарифом"]
    A15 --> A16
    A11 --> A16
    class A8,A12 ext
    classDef ext fill:#eef3ff,stroke:#7a8cc0
```

## Схема: часть 2 — карточка ключа

```mermaid
flowchart TD
    B1["Карточка: шаги под устройство"] --> B2{"Устройство?"}
    B2 -->|Android| B3["NekoVPN"]
    B2 -->|iPhone| B4["Clash Mi"]
    B2 -->|"компьютер"| B5["NekoVPN для Windows; macOS и Linux — FlClash"]
    B3 --> B6["Кнопка «📲 Подключить»"]
    B4 --> B6
    B5 --> B6
    B6 --> B7{"Android?"}
    B7 -->|да| B8["/open/token: NekoVPN добавляет подписку"]
    B7 -->|нет| B9["/app/token: скачать и «Добавить подписку»"]
    B1 --> B10["«✉️ Ключ на почту»"]
    B10 --> B11["Письмо с ключом, схема 12"]
    B1 --> B12["«📱 Другое устройство»"]
    B12 --> B13["«Android · iPhone · Компьютер»"]
    B13 --> B1
    B1 --> B14["«🇷🇺 RU-зона», только платным"]
    B16["/mykey, /sub"] --> B1
    B17["/raw"] --> B18["«Сырые ключи больше не выдаём»"]
    B18 --> B1
    class B8,B9 ext
    classDef ext fill:#eef3ff,stroke:#7a8cc0
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Запуск выдачи: после одобрения, ответа про устройство или «🔑 Мой ключ» (`my_key`) | `bot/handlers/callbacks/user.py` · `issue_key`; `bot/handlers/callbacks/user.py` · `GetKeyHandler.handle` |
| A2, A3 | Двойное нажатие не создаёт второго клиента | `bot/handlers/callbacks/user.py` · `GetKeyHandler._claim_inflight` |
| A4, A5 | Ключ только у `demo`, `paid`, `support_topic` | `bot/handlers/callbacks/user.py` · `GetKeyHandler._process_key_request` |
| A6 | Ключа нет — создать; есть — проверить, на месте ли клиент на панели | `bot/handlers/callbacks/user.py` · `GetKeyHandler._process_key_request` |
| A7 | Демо-квота «других приложений» (NekoVPN потом поднимает её, схема 10), лимит адресов. Срок — DEMO_DAYS (30) дней, но не раньше 00:00 UTC 8-го следующего месяца, даты месячного продления: ключ, выданный 1-го в 31-дневном месяце после продления, раньше гас 31-го, за часы до следующего (§74). DEMO_DAYS = 0 — без срока. | `bot/handlers/callbacks/user.py` · `GetKeyHandler._create_new_key`; `bot/services/vpn.py` · `VPNService.create_client_config`; `bot/services/monthly_renewal.py` · `demo_grant_expiry_ms`; `bot/services/billing.py` · `demo_limit_ip` |
| A8–A10 | Панель на exit, до трёх попыток с паузой | `bot/handlers/callbacks/user.py` · `GetKeyHandler._sync_to_xui` |
| A11 | uuid и email пишутся только после ответа панели | `bot/handlers/callbacks/user.py` · `GetKeyHandler._create_new_key` |
| A12–A15 | Панель потеряла клиента: вернуть с квотой и сроком тарифа (демо-ключу — срок нового ключа, A7); у истёкшей оплаты — нет | `bot/handlers/callbacks/user.py` · `GetKeyHandler._resync_existing_key`; `bot/services/billing.py` · `tier_client_values`; `bot/services/billing.py` · `readd_client` |
| A14 | Сообщение о конце оплаты с кнопкой «💳 Продлить подписку» | `bot/handlers/callbacks/user.py` · `GetKeyHandler._send_lapsed_notice` |
| A16 | Отправка карточки | `bot/handlers/callbacks/user.py` · `GetKeyHandler._send_key_to_user` |
| B1 | Одна карточка: шаги, ссылка для ручной вставки, условия демо | `bot/handlers/callbacks/user.py` · `build_key_delivery_message` |
| B2–B5 | Шаги по устройству; у всех Clash-профиль `?format=clash`. «💻 Компьютер» — одна кнопка на все системы, поэтому карточка ведёт с NekoVPN для Windows (§84) и называет FlClash для macOS и Linux; старые записи macos и linux получают шаги FlClash | `bot/handlers/callbacks/user.py` · `connect_steps`; `bot/handlers/callbacks/user.py` · `clash_mi_text` |
| B6–B9 | Одна кнопка «📲 Подключить» | `bot/services/neko_client.py` · `connect_button_row`; `bot/services/neko_client.py` · `connect_url` |
| B8 | Страница, открывающая NekoVPN; без приложения — скачивание | `bot/services/neko_client.py` · `open_page_url`; `bot/services/neko_client.py` · `render_open_page` |
| B9 | Страница выбора приложения с кнопкой «Добавить подписку» | `bot/services/neko_client.py` · `render_download_page` |
| B10, B11 | Письмо; без адреса — сначала адрес и код | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle`; `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B12, B13 | Вопрос об устройстве и карточка заново | `bot/handlers/callbacks/user.py` · `SetPlatformHandler.handle` |
| B14 | Кнопка RU-зоны для платных | `bot/services/ru_exit.py` · `ru_zone_button_row` |
| B16 | `/mykey` и `/sub` шлют ту же карточку (без проверки панели) | `bot/handlers/commands.py` · `CommandHandler.handle_mykey`; `bot/handlers/commands.py` · `CommandHandler.handle_sub` |
| B17, B18 | `/raw`: короткая заметка, потом карточка | `bot/handlers/commands.py` · `CommandHandler.handle_raw` |
| — | Условия демо на карточке: на Android впереди объём в NekoVPN | `bot/services/demo_tiers.py` · `demo_terms` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1–A5 | `tests/unit/test_user_callbacks.py::TestGetKeyHandler`; `tests/unit/test_get_key_handler_phase1.py::TestDoubleClickProtection`; `tests/unit/test_get_key_handler_phase1.py::TestStatusGuard` |
| A7–A11 | `tests/unit/test_get_key_handler_phase1.py::TestSyncRetry`; `tests/unit/test_get_key_handler_phase1.py::TestSendKeyValidation`; `tests/integration/test_demo_first_grant.py::TestNewTelegramKey`; `tests/unit/test_monthly_renewal.py::TestDemoGrantExpiry` |
| A12–A15 | `tests/integration/test_mykey_lost_key.py::TestPayer`; `tests/integration/test_mykey_lost_key.py::TestLapsedPayer`; `tests/integration/test_mykey_lost_key.py::TestDemo`; `tests/integration/test_demo_first_grant.py::TestLostKeyPutBack`; `tests/integration/test_mykey_lost_key.py::TestFailures`; `tests/unit/test_get_key_handler_phase1.py::TestLostKeyReaddIsOneAttempt` |
| B1–B5 | `tests/integration/test_clash_profile.py::TestClientChoice`; `tests/integration/test_ios_clash_mi.py::TestTheCard`; `tests/integration/test_demo_tiers.py::TestTexts` |
| B6–B9 | `tests/integration/test_neko_client.py::TestButton`; `tests/integration/test_neko_client.py::TestPlacement`; `tests/integration/test_ios_clash_mi.py::TestTheLinks`; `tests/integration/test_neko_download.py::TestPages` |
| B10, B11 | `tests/unit/test_email_service.py::TestEmailKeyCallback`; `tests/integration/test_email_link.py::TestFlow::test_the_key_button_mails_the_key_after_the_code` |
| B12, B13 | `tests/integration/test_bot_flow.py::TestDevicePick` |
| B14 | `tests/integration/test_ru_exit.py::TestButtonPlacement` |
| B16–B18 | `tests/integration/test_bot_flow.py::TestCommands`; `tests/integration/test_clash_profile.py::TestClientChoice::test_sub_command_sends_the_key_card`; `tests/unit/test_get_key_handler_phase1.py::TestMykeyCommandValidation` |

## Пробелы в тестах

- Нет.
