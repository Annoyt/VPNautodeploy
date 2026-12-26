# 07. Не работает и SOS

Что получает пользователь, у которого не работает VPN, и что видит оператор. Входы: команда /sos (и ссылка ?start=sos из приложения), кнопка SOS в приложении NekoVPN, письмо на почту сервиса и старые кнопки «🆘 Не работает» — с 01.12.2026 их нет ни на карточке ключа, ни в меню, отвечают только кнопки прежних сообщений.
Пятый вход — обратный SOS: бот пишет сам, когда DPIMonitor понизил протокол в сети пользователя по его же клиентам.
Кончается ответом пользователю (аварийная подписка, подсказка, правило для сайта) и отчётом в топик «Поддержка», откуда админ может ответить (08, B9).

## Схема: часть 1

/sos, офлайн-комплект (/kit) и «раздать VPN» (/share).

```mermaid
flowchart TD
    A1["/sos или /start sos"] --> A3{"Есть ключ?"}
    A3 -->|нет| A4["«⚠️ Сначала получите ключ»"]
    A3 -->|да| A5{"SOS за 10 минут был?"}
    A5 -->|да| A6["«⏳ SOS уже получен», без отчёта"]
    A5 -->|нет| A7["Пробы серверов и сигнал сети"]
    A2["«🚫 Ничего не грузится» — часть 3"] --> A7
    A7 --> A8["Ответ: аварийная подписка, что работает"]
    A8 -.->|"пользователь добавил ссылку"| A9["Приложение берёт /sub?emergency=1"]
    A8 -->|"только /sos"| A10["Факты и строка sos"]
    A10 --> A11{"Агент настроен и свободен?"}
    A11 -->|да| A12["Агент запущен, ждёт отчёт"]
    A11 -->|нет| A13["Отчёт SOS в «Поддержку»"]
    A12 --> A13
    A13 -->|"агент запущен"| A14["Hermes: диагностика под отчётом"]
    A8 -->|кнопка| A15["«📦 Офлайн-комплект» или /kit"]
    A15 --> A16{"Ключ есть, за 10 мин не слали?"}
    A16 -->|нет| A17["Отказ или «⏳ Комплект уже отправлен»"]
    A16 -->|да| A18["Клиент DE: плательщику до срока, иначе снять"]
    A18 --> A19["Инструкция и два файла"]
    A19 -->|"не ушло"| A20["«⚠️ Не получилось», лимит снят"]
    A8 -->|кнопка| A21["«📶 Раздать VPN соседям» или /share"]
    A21 --> A22["Как раздать VPN по Wi-Fi"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class A9,A14,A18 ext
```

## Схема: часть 2

SOS из приложения NekoVPN и SOS по почте.

```mermaid
flowchart TD
    B1["Кнопка SOS в NekoVPN"] --> B2{"Токен, статус, тело в порядке?"}
    B2 -->|нет| B3["Ответ 404 / 410 / 413 / 400"]
    B2 -->|да| B4["Строки статуса и аварийная ссылка"]
    B4 --> B5{"SOS из приложения за 10 мин?"}
    B5 -->|да| B6["status repeat, без отчёта"]
    B5 -->|нет| B7["Факты, замеры приложения, строка sos_app"]
    B7 --> B8["Агент и отчёт в «Поддержку»"]
    B8 --> B9["JSON-ответ приложению"]
    B6 --> B9
    B10["Каждые 3 мин: ящик сервиса"] --> B11["Новое письмо"]
    B11 --> B12{"Владелец ключа, слово sos / help?"}
    B12 -->|нет| B13["Обычная заявка на ключ"]
    B12 -->|да| B14{"Повтор письма или ответ за час?"}
    B14 -->|да| B15["Без второго ответа"]
    B14 -->|нет| B16["Письмо: аварийная подписка, что работает"]
    B16 --> B17["Строка sos_mail, отчёт без агента"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class B1,B11,B16 ext
    class B10 timer
```

## Схема: часть 3

Старые кнопки «🆘 Не работает» и выбор «Что случилось?».

```mermaid
flowchart TD
    C1["Старая кнопка «🆘 Не работает»"] --> C2{"Есть ключ?"}
    C2 -->|нет| C3["«⚠️ Сначала получите ключ»"]
    C2 -->|да| C4["Выбор «Что случилось?»"]
    C4 -->|"«🚫 Ничего не грузится»"| C5{"Жалоба за 10 мин была?"}
    C4 -->|"«🏦 Банк, Госуслуги, VK»"| C5
    C4 -->|"«🌐 Не открывается сайт»"| C17["Спросить адрес — часть 4"]
    C4 -.->|"описал сообщением"| C18["Вопрос в поддержку — файл 08"]
    C5 -->|да| C6{"«🚫» в личном чате?"}
    C6 -->|да| C7["Снова ответ /sos, без записи"]
    C6 -->|нет| C8["«⏳ Мы уже получили твой сигнал»"]
    C5 -->|нет| C9["Факты: /sub, выход exit, hy2"]
    C9 --> C10["Панель 3x-ui на exit: lastOnline"]
    C10 --> C11["Строка в user_failure_reports"]
    C11 --> C12{"«🚫» в личном чате?"}
    C12 -->|да| C13["Ответ /sos без отчёта — часть 1"]
    C12 -->|нет| C14["Подсказка: не помогло — напиши сюда"]
    C13 --> C15["Сигнал «Failure report» в «Поддержку»"]
    C14 --> C15
    C11 -.-> C16["Дашборд «Сигналы» и DPIMonitor R5"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class C10 ext
```

## Схема: часть 4

«🌐 Не открывается сайт»: жалоба на сайт становится правилом для клиентов Clash.

```mermaid
flowchart TD
    D1["«🌐 Не открывается сайт»"] --> D2{"Есть ключ?"}
    D2 -->|нет| D3["«⚠️ Сначала получите ключ»"]
    D2 -->|да| D4["«📝 Какой сайт не открывается?»"]
    D4 --> D5["Следующее сообщение в течение 10 мин"]
    D5 --> D6{"Есть адрес сайта?"}
    D6 -->|нет| D7["«🤔 Не нашёл адрес», ждём дальше"]
    D7 --> D5
    D6 -->|"да, до трёх"| D8{"Новая жалоба?"}
    D8 -->|"нет: дубль, лимит, ошибка"| D12
    D8 -->|да| D9{"≥2 разных за 24 ч, нет запрета?"}
    D9 -->|да| D10["Сам в blocked-recent, весть в «Поддержку»"]
    D9 -->|нет| D11["Карточка «➕ в blocked-recent» / «✖ игнор»"]
    D10 --> D12["Ответ по каждому сайту"]
    D11 --> D12
    D11 -.->|"админ жмёт кнопку"| D13{"Нажал админ?"}
    D13 -->|нет| D14["«❌ No permission.» в личку"]
    D13 -->|да| D15{"Жалоба ещё в очереди?"}
    D15 -->|нет| D16["«⚠️ жалоба не найдена» в карточке"]
    D15 -->|"«➕»"| D17["В blocked-recent, жалобы закрыты"]
    D15 -->|"«✖»"| D18["Игнор: авто не трогает 30 дней"]
    D17 --> D19["Карточка дописана, кнопки убраны"]
    D18 --> D19
    D10 --> D20["Клиент Clash забирает список за час"]
    D17 --> D20
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class D20 ext
```

## Схема: часть 5

Обратный SOS: бот пишет первым.

```mermaid
flowchart TD
    E1["Каждые 10 мин: DPIMonitor"] --> E2{"R6 client_dark понизил протокол в сети?"}
    E2 -->|"нет: другие правила"| E3["Каскад меняется молча"]
    E2 -->|да| E4{"Лимит отправок прочитан?"}
    E4 -->|нет| E5["Событие пропущено"]
    E4 -->|да| E6["Кому: сеть, ключ, p-протокол за сутки"]
    E6 --> E7{"Писали ему за сутки?"}
    E7 -->|да| E8["Пропустить"]
    E7 -->|нет| E9["Лимит записан до отправки"]
    E9 --> E10["Telegram: «В вашей сети перестал работать…»"]
    E9 --> E11["ext_*: письмо на contact_email"]
    E10 --> E12["Аудит и строка в топик ИИ"]
    E11 --> E12
    E8 --> E12
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class E1 timer
    class E11 ext
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | /sos в личке (одна из пяти команд меню «/»); `/start sos` — ссылка t.me/<бот>?start=sos, которую открывает приложение NekoVPN, когда не достучалось до сервиса. | `bot/handlers/commands.py` · `CommandHandler.handle_sos`; `bot/handlers/commands.py` · `CommandHandler.handle_start` |
| A2 | Из части 3 (C7, C13): только ответ A7–A8; лимит /sos, строка `sos`, агент и отчёт SOS здесь не запускаются: жалоба уже записана (C11) или в окне C5 уже была жалоба — любой категории (C7). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._answer_with_sos` |
| A3 | Ключ: статус demo, paid или support_topic и uuid. | `bot/services/sos.py` · `has_active_key`; `bot/services/sos.py` · `SosService.handle_sos` |
| A4 | «⚠️ Сначала получите ключ — /start»; ни строки, ни отчёта. | `bot/services/sos.py` · `no_key_text` |
| A5 | Лимит — сама строка `sos` в `user_failure_reports` за 10 минут: переживает перезапуск; жалобы кнопкой не считаются. | `bot/services/sos.py` · `SosService._last_report_at`; `bot/services/sos.py` · `SOS_RATE_LIMIT_S` |
| A6 | «⏳ SOS уже получен N мин назад — мы смотрим…», без строки и поста. | `bot/services/sos.py` · `sos_repeat_text` |
| A7 | Аварийный порядок протоколов уровня пользователя: по умолчанию lockdown, Cloudflare первым; порядок оператора (`cascade_lockdown`), отсутствие замера, что фронт CDN проходит в этой сети (`front_evidence_enabled`), и понижения DPIMonitor сдвигают ws ниже — тексты /sos, комплекта и письма всё равно говорят «Cloudflare первым»; вердикты проб как в /protocols (устарели — «свежих проверок нет»); у других в той же сети (ASN): какие протоколы работали за час, жалобы за 6 ч, понижения DPIMonitor, имя оператора. | `bot/services/sos.py` · `SosService._status`; `bot/services/sos.py` · `emergency_cascade`; `bot/services/sos.py` · `probe_summary`; `bot/services/sos.py` · `network_signal` |
| A8 | «🆘 Аварийный режим»: 1 — аварийная подписка (FlClash `?format=clash&emergency=1`, Hiddify `?emergency=1`; iPhone — только Clash Mi), 2 — как обновить основную (NekoVPN «Обновить подписку», FlClash, Hiddify), 3 — что работает сейчас; кнопки «📦 Офлайн-комплект», «📶 Раздать VPN соседям». Без публичного адреса — «аварийная подписка сейчас недоступна». | `bot/services/sos.py` · `SosService.send_answer`; `bot/services/sos.py` · `emergency_urls`; `bot/services/sos.py` · `status_lines`; `bot/services/sos.py` · `sos_text`; `bot/services/sos.py` · `sos_keyboard` |
| A9 | Аварийный профиль: порядок lockdown, DNS через туннель, понижения DPIMonitor учтены; имя профиля «NekoVPN SOS». | `bot/core/web_server.py` · `WebAppServer.handle_subscription` |
| A10 | Те же факты, что у жалобы (C9–C10); строка `user_failure_reports` с `target_domain` = `sos`. | `bot/services/sos.py` · `SosService._facts`; `bot/services/sos.py` · `SosService._record` |
| A11 | Агент настроен (адрес выбранного `AGENT_BACKEND`: `HERMES_URL` для hermes, иначе `OPENCODE_URL`) и свободен: один SOS-разбор за раз, лишние пропускаются, в очередь не встают. | `bot/services/sos.py` · `SosService._kick_agent` |
| A12 | Поток агента ждёт, пока отчёт опубликован (до 30 с); затем просит: первым — protocol_healthcheck.py, дальше только чтение, ничего не менять. | `bot/services/sos.py` · `SosService._kick_agent`; `bot/services/sos.py` · `agent_prompt`; `bot/services/sos.py` · `_make_sos_agent_class` |
| A13 | «🆘 SOS #N · /sos» в TOPIC_SUPPORT: кто и статус, факты, аварийный каскад, понижения DPIMonitor, lockdown, сеть у других, строка про агента («запущена», «занят», «не настроен»). Никогда не в личку админа; без форума не публикуется. | `bot/services/sos.py` · `SosService._report_lines`; `bot/services/sos.py` · `SosService._post_report`; `bot/services/sos.py` · `SosService._agent_line` |
| A14 | Ответ агента (ИТОГ, ПОДОЗРЕВАЕМЫЙ, ЧТО ОТВЕТИТЬ, СЛЕДУЮЩАЯ КОМАНДА) — в тот же топик под отчётом. | `bot/services/sos.py` · `_make_sos_agent_class` |
| A15 | `sos:kit` под ответом или /kit; файлы уходят в личку нажавшего, даже из группы. | `bot/handlers/callbacks/sos.py` · `SosCallbackHandler.handle`; `bot/handlers/commands.py` · `CommandHandler.handle_kit` |
| A16 | Нужен ключ; один комплект в 10 минут (счётчик в памяти). | `bot/services/sos.py` · `SosService.send_kit`; `bot/services/sos.py` · `KIT_RATE_LIMIT_S` |
| A17 | «⚠️ Сначала получите ключ» или «⏳ Комплект уже отправлен N мин назад — файлы выше в чате». | `bot/services/sos.py` · `no_key_text`; `bot/services/sos.py` · `kit_repeat_text` |
| A18 | В фоновом потоке статусам paid и support_topic сначала то же, что у /sub ([06](06-subscription-serving.md), C4): плательщику, пока срок не прошёл, на резервной ноде DE заводится клиент; истёкшему плательщику и демо с открытым тикетом — снимается; сбой — только в журнал. Файлы комплекта несут сервер DE только плательщику до срока. | `bot/services/sos.py` · `SosService.send_kit`; `bot/services/fallback_node.py` · `FallbackNodeService.sync_client` |
| A19 | Текст «📦 Офлайн-комплект», затем NekoVPN-emergency.yaml (аварийный каскад целиком, как `/sub?format=clash&emergency=1`, но без близнецов `-sf` и проверки big для NekoVPN и с `xhr`, если он включён) и NekoVPN-emergency.json (sing-box для Hiddify). | `bot/services/sos.py` · `build_kit`; `bot/services/sos.py` · `kit_intro_text`; `bot/services/sos.py` · `kit_captions` |
| A20 | Файл не принят: «⚠️ Не получилось отправить комплект…», лимит снимается, можно повторить. | `bot/services/sos.py` · `kit_error_text`; `bot/services/sos.py` · `SosService.send_kit` |
| A21 | `sos:share` под ответом или /share; ключ не нужен. | `bot/handlers/callbacks/sos.py` · `SosCallbackHandler.handle`; `bot/handlers/commands.py` · `CommandHandler.handle_share` |
| A22 | «📶 Раздать VPN соседям»: во FlClash «Разрешить LAN», порт 7890, IP устройства, прокси на втором устройстве. NekoVPN: на компьютере то же в расширенном режиме с портом 17890 (§84), на телефоне — «Шлюз для соседа». | `bot/services/sos.py` · `SosService.send_share`; `bot/services/sos.py` · `share_text` |
| B1 | POST /api/neko/sos/<token> с замерами приложения (JSON до 16 КБ). | `bot/core/web_server.py` · `WebAppServer.handle_neko_sos` |
| B2 | Токен /sub должен найти пользователя (404), статус demo, paid или support_topic (410), тело ≤16 КБ (413) и JSON (400). Повторная проверка ключа в `handle_app_sos` (`no_key`) через этот вход не срабатывает. | `bot/core/web_server.py` · `WebAppServer.handle_neko_sos`; `bot/services/subscription.py` · `SubscriptionService.find_user_by_token` |
| B3 | Ответ с кодом ошибки, без строки и отчёта. | `bot/core/web_server.py` · `WebAppServer.handle_neko_sos` |
| B4 | Строки «что работает» без HTML и без «шаг 2»; аварийная ссылка в формате FlClash. | `bot/services/sos.py` · `SosService.handle_app_sos`; `bot/services/sos.py` · `status_lines`; `bot/services/sos.py` · `emergency_urls` |
| B5 | Лимит — строка `sos_app` за 10 минут (отдельно от /sos). | `bot/services/sos.py` · `SosService.handle_app_sos`; `bot/services/sos.py` · `SosService._last_report_at` |
| B6 | `status: repeat` — строки и ссылка есть, отчёта нет. | `bot/services/sos.py` · `SosService.handle_app_sos` |
| B7 | Факты C9–C10 плюс замеры приложения (версия, платформа, сеть, VPN включён, возраст профиля, до 30 задержек); строка `sos_app`. | `bot/services/sos.py` · `SosService._facts`; `bot/services/sos.py` · `app_report_lines`; `bot/services/sos.py` · `SosService._record` |
| B8 | Как A11–A14: агент и «🆘 SOS #N · приложение NekoVPN» в TOPIC_SUPPORT. | `bot/services/sos.py` · `SosService._kick_agent`; `bot/services/sos.py` · `SosService._report_lines`; `bot/services/sos.py` · `SosService._post_report` |
| B9 | JSON: `status` (reported или repeat), `lines`, `emergency`, `report_id`; без кэша. | `bot/core/web_server.py` · `WebAppServer.handle_neko_sos` |
| B10 | Задание раз в 3 минуты читает INBOX по IMAP (те же учётные данные, что SMTP); первый запуск только запоминает, с какого письма начинать. Ящик, который перестал отвечать, запуск не держит, а непрочитанное письмо ждёт следующего запуска (схема 12, C29–C30). | `bot/services/notifications.py` · `NotificationService._mail_intake_sync`; `bot/services/mail_intake.py` · `MailIntakeService.poll_once` |
| B11 | Письмо от человека: не от себя и не от no-reply. Приложение NekoVPN предлагает тему «SOS NekoVPN». | `bot/services/mail_intake.py` · `MailIntakeService._process_message` |
| B12 | Адрес — `contact_email` пользователя с ключом (demo, paid, support_topic и uuid); в теме или в тексте без цитат — sos, help, «не работает», «не подключается». | `bot/services/mail_intake.py` · `MailIntakeService._handle_sos_letter`; `bot/services/mail_intake.py` · `MailIntakeService._sos_user`; `bot/services/sos.py` · `match_sos_keywords`; `bot/services/sos.py` · `letter_text` |
| B13 | Карточка «📨 Заявка на ключ с почты» с «✅ Выдать» / «❌ Отклонить» в теме заявок — другой поток. | `bot/services/mail_intake.py` · `MailIntakeService._notify_admin` |
| B14 | То же письмо (Message-ID) уже было, или этому адресу уже отвечали за час (строка `email_requests` со статусом `sos`). | `bot/services/mail_intake.py` · `MailIntakeService._handle_sos_letter`; `bot/services/sos.py` · `SosService.last_mail_sos_at`; `bot/services/sos.py` · `SosService.handle_mail_sos` |
| B15 | Письмо считается обработанным, ответа нет. | `bot/services/sos.py` · `SosService.handle_mail_sos` |
| B16 | Сначала строка `email_requests` (`sos`) — это лимит; затем письмо «NekoVPN: аварийная подписка» на «вы»: аварийные ссылки, как обновить основную, что работает. Тема и текст без слов-триггеров. | `bot/services/sos.py` · `SosService.handle_mail_sos`; `bot/services/sos.py` · `mail_sos_letter` |
| B17 | Строка `sos_mail` и «🆘 SOS #N · почта» с адресом, темой и «✉️ Ответ… отправлен / ⚠️ не ушёл (SMTP)». Агент для писем не запускается. | `bot/services/sos.py` · `SosService._record`; `bot/services/sos.py` · `SosService._report_lines`; `bot/services/sos.py` · `SosService._post_report` |
| C1 | Кнопка `report_failure` (и ещё более старые `mykey_trigger`, `mykey_no`) осталась только в сообщениях до 01.12.2026: на карточке ключа и в меню её больше нет. `mykey_yes` отвечает «👍 Отлично, рад что работает.» | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.can_handle`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.handle` |
| C2 | Пользователь ищется по нажавшему (в группе chat_id — сама группа). Ключ — непустой uuid, статус не проверяется. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.handle` |
| C3 | «⚠️ Сначала получите ключ — /start». | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.handle` |
| C4 | «🆘 Что случилось? Выбери — подскажу, что делать, и передам нам. Или просто опиши сообщением.» Три кнопки по одной в строке: `report_target:nothing_loads`, `report_site`, `report_target:ru_services` (`support` убрана 01.12). Ответ уходит в ту же тему форума, где нажата кнопка. Другого входа в этот выбор нет. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._show_category_picker`; `bot/handlers/callbacks/rule_lists.py` · `site_button` |
| C5 | Кнопки категорий ключ не проверяют: старый выбор, нажатый без ключа, тоже пишет строку и сигнал (без записи о пользователе — подсказка, с uuid без активного статуса — строка и «⚠️ Сначала получите ключ»). Одна жалоба на нажавшего в 10 минут, окно одно на все категории; счётчик в памяти процесса, перезапуск его сбрасывает. Сюда же приходят ещё более старые кнопки категорий (`banks`, `games_streaming`, `other`); неизвестная категория отбрасывается без ответа. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C6 | «🚫 Ничего не грузится», нажатая в личном чате (нет темы, нажавший = чат)? | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C7 | Повтор в окне: снова ответ /sos (A8), без строки и без сигнала — даже если в окне была жалоба другой категории и строки `nothing_loads` нет. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._answer_with_sos` |
| C8 | «⏳ Мы уже получили твой сигнал. Подожди N мин перед следующей жалобой…» — без строки и без сигнала. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C9 | Факты о пользователе: последний /sub (давность сети), последняя запись выхода на exit (`user_presence`, любой давности; соединения в ней — за её 5 минут), последняя попытка hy2 любой давности (вход или «ОТКАЗ») и число входов hy2 за час (`hy2_auth_log`). Не `last_traffic_update`: это часы зеркала трафика. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._report_facts` |
| C10 | lastOnline клиента в панели exit — не дольше 3 с; после таймаута панель пропускается 60 с. Итог: время, «ни разу», «⚠️ клиента нет в панели» или «нет данных». | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._panel_last_online`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._fetch_panel_last_online_ms` |
| C11 | Строка `user_failure_reports`: chat_id нажавшего, страна, ASN, город, координаты, последний /sub, последний трафик, `target_domain` = категория (`nothing_loads`, `ru_services`). | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C12 | Тот же вопрос, что C6: какой дать ответ. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C13 | Ответ /sos (`SosService.send_answer`, A7–A8) без второго отчёта: лимит /sos, строка `sos` и агент не запускаются. Без ключа — «⚠️ Сначала получите ключ»; ответ не собрался — подсказка «🆘 Сигнал получили». | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._answer_with_sos`; `bot/services/sos.py` · `SosService.send_answer` |
| C14 | Подсказка без кнопок, последний шаг — «Не помогло — напиши сюда, что не так.» «🏦 Банк…»: «🏦 Сигнал получили. В NekoVPN и FlClash российские сайты и приложения идут напрямую, мимо VPN…» — обновить подписку, проверить профиль NekoVPN. Старая категория `banks` — тот же текст «🏦». «🚫» в группе и старые `games_streaming`, `other`: «🆘 Сигнал получили» — обновить подписку, сменить Wi-Fi на мобильный или наоборот. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._self_help`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection` |
| C15 | «🆘 Failure report #N» в FORUM_GROUP_ID, тема TOPIC_SUPPORT: кто, «Problem» (подпись категории: для «🏦» — «VK / Яндекс / RuTube»), Network, Last traffic, Protocols. Без форума сигнал не отправляется. | `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._handle_target_selection`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler._format_report_facts` |
| C16 | Строку читают дашборд (вкладка «Сигналы», отметка «ack») и DPIMonitor: правило R5 `user_reports_asn` — ≥2 разных пользователя одной сети за 6 ч понижают голову каскада этой сети. R5 считает строки любой категории, в том числе `ru_services` и SOS (A10, B7, B17). | `bot/core/web_server.py` · `WebAppServer.handle_admin_failure_reports`; `bot/services/dpi_monitor.py` · `DPIMonitor._collect_reports` |
| C17 | Кнопка `report_site` — запрос адреса, часть 4 (D1). | `bot/handlers/callbacks/rule_lists.py` · `ReportSiteHandler.handle` |
| C18 | Кнопки поддержки нет (01.12): что не так, пользователь описывает сообщением — любое сообщение боту уходит в поддержку (файл 08, A1). | `bot/handlers/messages.py` · `MessageHandler.handle`; `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| D1 | Кнопка `report_site` в выборе «🆘 Не работает» (C17) — единственный вход; значит, только из старых сообщений. | `bot/handlers/callbacks/rule_lists.py` · `site_button`; `bot/handlers/callbacks/rule_lists.py` · `ReportSiteHandler.handle` |
| D2 | Ключ — uuid нажавшего: чужие не наполнят очередь. | `bot/handlers/callbacks/rule_lists.py` · `ReportSiteHandler.handle` |
| D3 | «⚠️ Сначала получите ключ — /start». | `bot/handlers/callbacks/rule_lists.py` · `ReportSiteHandler.handle` |
| D4 | Ожидание адреса включается по нажавшему на 10 минут; ожидание почты и кода снимается — отвечает последнее нажатие. | `bot/handlers/callbacks/rule_lists.py` · `ReportSiteHandler.handle` |
| D5 | Следующее текстовое сообщение в личке — ответ (проверяется раньше поддержки); позже 10 минут — вопрос в поддержку (файл 08). | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_site`; `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow.consume_pending` |
| D6 | Имена сайтов из текста или ссылок, не больше трёх. | `bot/services/rule_lists.py` · `extract_domains` |
| D7 | «🤔 Не нашёл адрес сайта. Пришли его целиком…» — ожидание остаётся. | `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow.consume_pending` |
| D8 | Очередь `rule_list_queue` в app_settings: своя открытая жалоба на тот же сайт — дубль; больше 5 жалоб за сутки — лимит; не прочиталось — ошибка. В `user_failure_reports` жалобы на сайты не пишутся: R5 их не видит. | `bot/services/rule_lists.py` · `record_complaint` |
| D9 | Порог `rule_list_auto_threshold` (по умолчанию 2, 0 — выключено) разных пользователей за 24 ч. Запрет: уже в VPN-списке, в ru-direct, админ отклонил за 30 дней, зона .ru, .su, .рф. | `bot/services/rule_lists.py` · `run_auto`; `bot/services/rule_lists.py` · `decide_auto_adds`; `bot/services/rule_lists.py` · `auto_guard` |
| D10 | Домен в `blocked-recent` (аудит `rule_lists` / `auto_add`), его жалобы закрыты; в топик «Поддержка» — «🤖 blocked-recent: + домен (авто)» с командой отката `/list rm`. | `bot/services/rule_lists.py` · `add_entry`; `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow._notify_auto` |
| D11 | «📝 Сайт не открывается · жалоба N»: сайт, кто, сеть, сколько разных за 24 ч, почему авто не добавит; кнопки `rlq:add:<id>`, `rlq:ign:<id>`. Без форума — в личку SUPER_ADMIN. | `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow._post_card`; `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow._send_admin` |
| D12 | Строка на каждый сайт: «✅ передали», «✅ пускаем через VPN», «ℹ️ ты уже сообщал», «⏳ на сегодня хватит», «⚠️ не получилось сохранить»; если хоть один сайт передан или добавлен сам (`queued`, `auto`) — что FlClash применяет такие правила сам за час, а Hiddify — нет. | `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow.consume_pending` |
| D13 | Кнопки карточки — только для админа; неверные данные кнопки — молча. | `bot/handlers/callbacks/rule_lists.py` · `RuleListQueueHandler.handle` |
| D14 | «❌ No permission.» нажавшему в личку. | `bot/handlers/callbacks/rule_lists.py` · `RuleListQueueHandler.handle` |
| D15 | Жалоба ещё в очереди (очередь хранит 7 дней)? | `bot/services/rule_lists.py` · `find_item` |
| D16 | В карточку дописывается «⚠️ жалоба N не найдена… — вручную: /list add blocked-recent <домен>». | `bot/handlers/callbacks/rule_lists.py` · `RuleListQueueHandler._stamp` |
| D17 | Решение на домен: все его открытые жалобы закрыты как `added`; если домен правда добавлен, прежний игнор снят. Уже есть или покрыт — «ℹ️ уже в blocked-recent», жалобы закрыты, игнор остаётся. Не добавился (список полон, не читается) — «❌ не добавлен: …». | `bot/services/rule_lists.py` · `add_entry`; `bot/services/rule_lists.py` · `settle_domain` |
| D18 | Открытые жалобы закрыты как `ignored`; авто-правило не добавит домен 30 дней. | `bot/services/rule_lists.py` · `ignore_domain` |
| D19 | Текст карточки плюс строка решения; кнопки убраны — карточка и есть запись. | `bot/handlers/callbacks/rule_lists.py` · `RuleListQueueHandler._stamp` |
| D20 | Профиль Clash ссылается на /lists/clash/<имя>.yaml с интервалом 3600 с: FlClash и NekoVPN сами забирают список. Hiddify правила профиля не применяет. | `bot/core/web_server.py` · `WebAppServer.handle_rule_list`; `bot/services/rule_lists.py` · `serve_provider`; `bot/services/rule_lists.py` · `clash_rule_providers` |
| E1 | Задание раз в 10 минут: прогон DPIMonitor. | `bot/services/notifications.py` · `NotificationService._dpi_monitor_sync`; `bot/services/dpi_monitor.py` · `DPIMonitor.run_once` |
| E2 | Пишем только после применённого понижения по правилу R6 `client_dark` для сети (ASN): собственные клиенты пользователей перестали проходить протокол. | `bot/services/dpi_monitor.py` · `DPIMonitor._reverse_sos`; `bot/services/reverse_sos.py` · `triggering` |
| E3 | Пробы, R3–R5 и остальные правила двигают каскад без писем пользователям. | `bot/services/reverse_sos.py` · `triggering` |
| E4 | Лимит — `app_settings.reverse_sos_sent`; не прочитался — событие пропускается, чтобы не написать дважды. Без бота (ручной прогон) — никому. | `bot/services/reverse_sos.py` · `load_sent`; `bot/services/reverse_sos.py` · `start` |
| E5 | Никому не пишем, в журнал — предупреждение. | `bot/services/reverse_sos.py` · `start` |
| E6 | `users.last_asn` — эта сеть, ключ (demo, paid, support_topic и uuid), строка `client_probe` `p-<протокол>` за 24 ч. Несколько протоколов за прогон — одно сообщение. | `bot/services/reverse_sos.py` · `select_users`; `bot/services/reverse_sos.py` · `plan` |
| E7 | Одно сообщение на chat_id в сутки по всем каналам. | `bot/services/reverse_sos.py` · `on_cooldown` |
| E8 | Считается как «суточный лимит»; ext_* без почты — «без канала». Аудит и строка в топик (E12) пишутся и тогда, когда не написали никому. | `bot/services/reverse_sos.py` · `plan` |
| E9 | Получатели пишутся в лимит до отправки: сбой отправки стоит одного сообщения, а не дубля; не записалось — не уходит ничего. | `bot/services/reverse_sos.py` · `claim` |
| E10 | «⚠️ В вашей сети перестал работать <протокол>. Подписка уже перестроена — обновите профиль…», затем аварийная FlClash-ссылка или /sos. В фоне, 50 мс между сообщениями. | `bot/services/reverse_sos.py` · `telegram_text`; `bot/services/reverse_sos.py` · `start` |
| E11 | Пользователям ext_* (только почта) — письмо на `contact_email` через SMTP, без слов-триггеров SOS по почте. | `bot/services/reverse_sos.py` · `mail_letter` |
| E12 | Строка admin_actions `dpi_monitor` / `reverse_sos` / `asn:<ASN>:<протокол>` на каждое понижение (и при нуле получателей); «📣 Обратный SOS: …» в TOPIC_AI. | `bot/services/reverse_sos.py` · `audit_details`; `bot/services/reverse_sos.py` · `topic_line`; `bot/services/dpi_monitor.py` · `DPIMonitor._send_topic` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/integration/test_sos_channels.py::TestShareAndRouting::test_commands_are_routed`; `tests/integration/test_sos_channels.py::TestShareAndRouting::test_help_and_menu_list_them`; `tests/integration/test_neko_app_sos.py::TestStartSos::test_start_sos_runs_sos`; `tests/integration/test_neko_app_sos.py::TestStartSos::test_plain_start_does_not` |
| A2 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text` |
| A3 | `tests/integration/test_sos_channels.py::TestSos::test_without_an_active_key_it_refuses`; `tests/integration/test_sos_channels.py::TestSos::test_unknown_user_refuses_in_russian` |
| A4 | `tests/integration/test_sos_channels.py::TestSos::test_without_an_active_key_it_refuses`; `tests/integration/test_sos_channels.py::TestSos::test_unknown_user_refuses_in_russian` |
| A5 | `tests/integration/test_sos_channels.py::TestSos::test_second_sos_within_10_min_is_short_and_silent`; `tests/integration/test_sos_channels.py::TestSos::test_limit_is_ten_minutes`; `tests/integration/test_sos_channels.py::TestSos::test_a_failure_report_does_not_count_against_sos` |
| A6 | `tests/integration/test_sos_channels.py::TestSos::test_second_sos_within_10_min_is_short_and_silent` |
| A7 | `tests/integration/test_sos_channels.py::TestWhatWorks`; `tests/integration/test_sos_channels.py::TestForceLockdown` |
| A8 | `tests/integration/test_sos_channels.py::TestSos::test_answer_report_row_and_topic_post`; `tests/integration/test_sos_channels.py::TestSos::test_english`; `tests/integration/test_sos_channels.py::TestSos::test_iphone_gets_clash_mi_only`; `tests/integration/test_sos_channels.py::TestSos::test_no_public_url_still_answers_and_reports`; `tests/integration/test_sos_channels.py::TestSos::test_demo_user_sees_only_their_tier` |
| A9 | `tests/integration/test_sos_channels.py::TestEmergencySub` |
| A10 | `tests/integration/test_sos_channels.py::TestSos::test_answer_report_row_and_topic_post` |
| A11 | `tests/integration/test_sos_channels.py::TestSosAgent::test_busy_agent_is_skipped_not_queued`; `tests/integration/test_sos_channels.py::TestSos::test_answer_report_row_and_topic_post` |
| A12 | `tests/integration/test_sos_channels.py::TestSosAgent::test_diagnosis_is_kicked_and_posted_to_the_support_topic`; `tests/integration/test_sos_channels.py::TestSosAgent::test_prompt_routes_to_vpn_ops` |
| A13 | `tests/integration/test_sos_channels.py::TestSos::test_answer_report_row_and_topic_post`; `tests/integration/test_sos_channels.py::TestSosAgent::test_busy_agent_is_skipped_not_queued` |
| A14 | `tests/integration/test_sos_channels.py::TestSosAgent::test_diagnosis_is_kicked_and_posted_to_the_support_topic` |
| A15 | `tests/integration/test_sos_channels.py::TestShareAndRouting::test_buttons_under_the_sos_answer`; `tests/integration/test_sos_channels.py::TestShareAndRouting::test_kit_button_pressed_in_a_group_goes_to_the_presser` |
| A16 | `tests/integration/test_sos_channels.py::TestKit::test_once_per_ten_minutes`; `tests/integration/test_sos_channels.py::TestKit::test_without_a_key_it_refuses` |
| A17 | `tests/integration/test_sos_channels.py::TestKit::test_once_per_ten_minutes`; `tests/integration/test_sos_channels.py::TestKit::test_without_a_key_it_refuses` |
| A18 | `tests/integration/test_sub_fallback_provisioning.py::TestKit::test_the_kit_provisions_a_paid_user`; `tests/integration/test_sub_fallback_provisioning.py::TestLapsedPayer::test_the_kit_takes_it_off_too`; `tests/integration/test_sub_fallback_provisioning.py::TestDemoTicket::test_the_kit_takes_it_off_too`; `tests/integration/test_sub_fallback_provisioning.py::TestKit::test_inside_the_window_the_kit_does_not_wait` |
| A19 | `tests/integration/test_sos_channels.py::TestKit::test_two_documents_with_the_emergency_profile`; `tests/integration/test_sos_channels.py::TestKit::test_instruction_first_then_files`; `tests/integration/test_sos_channels.py::TestKit::test_english`; `tests/integration/test_sos_channels.py::TestEmergencySub::test_kit_yaml_is_what_the_emergency_link_serves`; `tests/integration/test_sos_channels.py::TestKitValidators` |
| A20 | `tests/integration/test_sos_channels.py::TestKit::test_failed_upload_does_not_block_a_retry` |
| A21 | `tests/integration/test_sos_channels.py::TestShareAndRouting::test_buttons_under_the_sos_answer`; `tests/integration/test_sos_channels.py::TestShareAndRouting::test_share_text_en_and_for_strangers` |
| A22 | `tests/integration/test_sos_channels.py::TestShareAndRouting::test_share_text_ru`; `tests/integration/test_sos_channels.py::TestShareAndRouting::test_share_text_en_and_for_strangers` |
| B1 | `tests/integration/test_neko_app_sos.py::TestEndpoint::test_route`; `tests/integration/test_neko_app_sos.py::TestEndpoint::test_answers_with_the_status` |
| B2 | `tests/integration/test_neko_app_sos.py::TestEndpoint::test_gates`; `tests/integration/test_neko_app_sos.py::TestEndpoint::test_a_body_that_arrives_in_pieces`; `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_no_key_no_report` |
| B3 | `tests/integration/test_neko_app_sos.py::TestEndpoint::test_gates` |
| B4 | `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_reports_like_sos_and_answers_the_app`; `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_unknown_network_line_without_the_sos_step`; `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_english_lines_for_an_english_user` |
| B5 | `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_a_repeat_gets_the_status_but_no_second_report`; `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_the_window_is_ten_minutes` |
| B6 | `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_a_repeat_gets_the_status_but_no_second_report` |
| B7 | `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_reports_like_sos_and_answers_the_app`; `tests/integration/test_neko_app_sos.py::TestAppReportLines` |
| B8 | `tests/integration/test_neko_app_sos.py::TestHandleAppSos::test_reports_like_sos_and_answers_the_app` |
| B9 | `tests/integration/test_neko_app_sos.py::TestEndpoint::test_answers_with_the_status` |
| B10 | `tests/unit/test_mail_intake.py::TestMailIntake::test_first_run_sets_baseline_and_touches_nothing`; `tests/unit/test_mail_intake.py::TestMailIntake::test_disabled_by_env` |
| B11 | `tests/unit/test_mail_intake.py::TestMailIntake::test_machinery_and_own_mail_skipped`; `tests/unit/test_mail_intake.py::TestMailIntake::test_new_mail_becomes_request_card` |
| B12 | `tests/integration/test_sos_mail.py::TestSosLetter::test_trigger_in_subject_or_body`; `tests/integration/test_sos_mail.py::TestSosLetter::test_html_only_letter`; `tests/integration/test_sos_mail.py::TestSosLetter::test_address_matches_case_insensitively`; `tests/integration/test_sos_mail.py::TestKeywordsAndQuotes`; `tests/integration/test_sos_mail.py::TestOldPathUnchanged::test_a_quote_of_our_key_letter_is_not_an_sos`; `tests/integration/test_sos_mail.py::TestOldPathUnchanged::test_body_is_fetched_only_for_key_holders` |
| B13 | `tests/integration/test_sos_mail.py::TestOldPathUnchanged::test_unknown_sender_with_trigger_gets_a_request_card`; `tests/integration/test_sos_mail.py::TestOldPathUnchanged::test_key_holder_without_trigger_gets_the_old_card`; `tests/integration/test_sos_mail.py::TestOldPathUnchanged::test_no_active_key_means_the_old_path`; `tests/unit/test_mail_intake.py::TestMailIntake::test_new_mail_becomes_request_card` |
| B14 | `tests/integration/test_sos_mail.py::TestSosLetter::test_once_an_hour_per_address`; `tests/integration/test_sos_mail.py::TestSosLetter::test_same_message_id_is_not_answered_twice`; `tests/integration/test_sos_mail.py::TestSosLetter::test_pending_key_request_does_not_swallow_an_sos` |
| B15 | `tests/integration/test_sos_mail.py::TestSosLetter::test_once_an_hour_per_address`; `tests/integration/test_sos_mail.py::TestSosLetter::test_same_message_id_is_not_answered_twice` |
| B16 | `tests/integration/test_sos_mail.py::TestSosLetter::test_key_holder_with_trigger_word_gets_the_emergency_links`; `tests/integration/test_sos_mail.py::TestSosLetter::test_english_user_gets_the_english_letter`; `tests/integration/test_sos_mail.py::TestKeywordsAndQuotes::test_our_sos_letter_never_triggers_itself` |
| B17 | `tests/integration/test_sos_mail.py::TestSosLetter::test_key_holder_with_trigger_word_gets_the_emergency_links`; `tests/integration/test_sos_mail.py::TestSosLetter::test_smtp_failure_is_reported_to_the_topic` |
| C1 | `tests/integration/test_bot_flow.py::TestMenu::test_a_demo_with_the_panels_numbers`; `tests/integration/test_bot_flow.py::TestDevicePick::test_another_device_sends_its_card`; `tests/integration/test_clash_profile.py::TestClientChoice::test_android_card_is_nekovpn`; `tests/integration/test_ios_clash_mi.py::TestTheCard::test_the_card_names_clash_mi_with_the_clash_link`; `tests/integration/test_ru_exit.py::TestButtonPlacement::test_key_card` |
| C2 | — |
| C3 | — |
| C4 | `tests/integration/test_bot_flow.py::TestNotWorking::test_the_picker`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_picker_offers_the_site_button` |
| C5 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text` |
| C6 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text` |
| C7 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text` |
| C8 | — |
| C9 | `tests/integration/test_failure_report_facts.py::TestNetworkAge`; `tests/integration/test_failure_report_facts.py::TestProtocols`; `tests/integration/test_failure_report_facts.py::TestRobustness` |
| C10 | `tests/integration/test_failure_report_facts.py::TestLastTraffic`; `tests/integration/test_failure_report_facts.py::TestDeadPanel`; `tests/integration/test_failure_report_facts.py::TestPanelRead` |
| C11 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text`; `tests/integration/test_bot_flow.py::TestNotWorking::test_russian_services_report_and_explain`; `tests/integration/test_failure_report_facts.py::TestLastTraffic::test_panel_error_is_not_fatal` |
| C12 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text`; `tests/integration/test_bot_flow.py::TestNotWorking::test_russian_services_report_and_explain` |
| C13 | `tests/integration/test_bot_flow.py::TestNotWorking::test_nothing_loads_reports_and_answers_with_the_sos_text`; `tests/integration/test_failure_report_facts.py::TestLastTraffic::test_panel_error_is_not_fatal` |
| C14 | `tests/integration/test_bot_flow.py::TestNotWorking::test_russian_services_report_and_explain` |
| C15 | `tests/integration/test_failure_report_facts.py::TestLastTraffic`; `tests/integration/test_failure_report_facts.py::TestNetworkAge`; `tests/integration/test_failure_report_facts.py::TestProtocols` |
| C16 | `tests/e2e/test_dashboard_playwright.py::TestSignalsFailureReports`; `tests/integration/test_email_user_labels.py::TestDashboardData::test_failure_reports_and_the_map_carry_the_address`; `tests/integration/test_dpi_monitor.py::TestUserReports` |
| C17 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_tap_arms_the_prompt` |
| C18 | `tests/integration/test_bot_flow.py::TestNotWorking::test_the_picker`; `tests/integration/test_bot_flow.py::TestSupportByMessage::test_a_message_opens_a_ticket_and_the_status_stays` |
| D1 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_picker_offers_the_site_button`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_tap_arms_the_prompt` |
| D2 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_no_key_no_prompt` |
| D3 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_no_key_no_prompt` |
| D4 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_tap_arms_the_prompt`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_email_prompt_disarms_the_site_prompt` |
| D5 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_message_is_queued_and_carded`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_expired_prompt_passes_through` |
| D6 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_up_to_three_sites_per_message`; `tests/integration/test_rule_lists.py::TestValidation::test_extract_from_free_text` |
| D7 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_no_address_keeps_the_prompt` |
| D8 | `tests/integration/test_rule_lists.py::TestQueue::test_item_shape`; `tests/integration/test_rule_lists.py::TestQueue::test_duplicate_from_the_same_user`; `tests/integration/test_rule_lists.py::TestQueue::test_daily_limit_per_user`; `tests/integration/test_rule_lists.py::TestQueue::test_retention_and_cap`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_duplicate_is_acknowledged_once` |
| D9 | `tests/integration/test_rule_lists.py::TestAutoDecision`; `tests/integration/test_rule_lists.py::TestAutoOnSqlite`; `tests/integration/test_rule_lists_bot.py::TestAutoEndToEnd::test_one_user_cannot_do_it_alone`; `tests/integration/test_rule_lists_bot.py::TestAutoEndToEnd::test_threshold_three` |
| D10 | `tests/integration/test_rule_lists_bot.py::TestAutoEndToEnd::test_second_user_adds_it_and_the_topic_gets_the_undo`; `tests/integration/test_rule_lists.py::TestAutoOnSqlite::test_two_users_add_audit_and_settle` |
| D11 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_message_is_queued_and_carded`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_ru_zone_card_says_auto_will_not_touch_it`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_pm_fallback_without_a_forum` |
| D12 | `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_message_is_queued_and_carded`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_duplicate_is_acknowledged_once` |
| D13 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_non_admin_is_refused`; `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_malformed_data_does_nothing`; `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_dispatcher_routes` |
| D14 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_non_admin_is_refused` |
| D15 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_stale_card` |
| D16 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_stale_card` |
| D17 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_add`; `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_add_twice_is_harmless`; `tests/integration/test_rule_lists.py::TestQueue::test_manual_add_lifts_the_ignore_and_settles` |
| D18 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_ignore_holds_auto_off`; `tests/integration/test_rule_lists.py::TestQueue::test_ignore_settles_and_audits` |
| D19 | `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_add`; `tests/integration/test_rule_lists_bot.py::TestQueueButtons::test_ignore_holds_auto_off` |
| D20 | `tests/integration/test_rule_lists.py::TestProviderEndpoint`; `tests/integration/test_rule_lists.py::TestClashProfile::test_providers_point_at_the_bot` |
| E1 | `tests/integration/test_dpi_monitor.py::TestSettingsAndScheduling`; `tests/integration/test_client_dark.py::TestR6Monitor::test_demoted_for_that_network_on_the_second_evaluation` |
| E2 | `tests/integration/test_client_dark.py::TestReverseSos::test_only_client_dark_writes_to_users`; `tests/integration/test_client_dark.py::TestReverseSos::test_triggering_filter` |
| E3 | `tests/integration/test_client_dark.py::TestReverseSos::test_only_client_dark_writes_to_users` |
| E4 | `tests/integration/test_client_dark.py::TestReverseSos::test_an_unreadable_limit_skips_the_event`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_bot_nobody_is_messaged` |
| E5 | `tests/integration/test_client_dark.py::TestReverseSos::test_an_unreadable_limit_skips_the_event` |
| E6 | `tests/integration/test_client_dark.py::TestReverseSos::test_writes_to_the_networks_users_who_used_the_protocol`; `tests/integration/test_client_dark.py::TestReverseSos::test_the_recipient_window_is_a_day`; `tests/integration/test_client_dark.py::TestReverseSos::test_two_protocols_in_one_run_make_one_message` |
| E7 | `tests/integration/test_client_dark.py::TestReverseSos::test_once_a_day_per_user`; `tests/integration/test_client_dark.py::TestReverseSos::test_limit_survives_a_restart_and_prunes_old_entries` |
| E8 | `tests/integration/test_client_dark.py::TestReverseSos::test_once_a_day_per_user`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_mailer_ext_users_are_unreachable` |
| E9 | `tests/integration/test_client_dark.py::TestReverseSos::test_a_failed_claim_sends_nothing`; `tests/integration/test_client_dark.py::TestReverseSos::test_a_failed_send_still_counts_against_the_day` |
| E10 | `tests/integration/test_client_dark.py::TestReverseSos::test_writes_to_the_networks_users_who_used_the_protocol`; `tests/integration/test_client_dark.py::TestReverseSos::test_texts` |
| E11 | `tests/integration/test_client_dark.py::TestReverseSos::test_ext_users_get_a_letter`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_mailer_ext_users_are_unreachable` |
| E12 | `tests/integration/test_client_dark.py::TestReverseSos::test_one_line_in_the_ai_topic`; `tests/integration/test_client_dark.py::TestReverseSos::test_writes_to_the_networks_users_who_used_the_protocol` |

## Пробелы в тестах

- B8 — запуск агента для SOS из приложения (агент проверен только для /sos, A11–A14).
- B10 — регистрация задания почты раз в 3 минуты (`_mail_intake_sync`); проверен сам опрос `poll_once`.
- C1–C3 — нажатие старой кнопки `report_failure`: ни один тест не вызывает `MyKeyAnswerHandler.handle` с ней (ни выбор, ни отказ без ключа), ответ на `mykey_yes` тоже. Тесты C1 проверяют только, что на новых карточке и меню кнопки нет.
- C5 — кнопка категории без ключа (строка и сигнал без проверки ключа), неизвестная категория, старые `banks`, `games_streaming`, `other`.
- A13, B8, B17 — отчёт шлётся один раз: если Telegram его не принял, остаётся только строка `user_failure_reports` на вкладке «Сигналы», второй раз он не уходит. Проверено запуском 26.12.2026, не исправлено (§92).
- A13, C15 — без форума отчёт не публикуется: все тесты SOS и жалоб задают FORUM_GROUP_ID и TOPIC_SUPPORT.
- B16 — строка `email_requests` до письма держит лимит и после сбоя SMTP: тест сбоя не шлёт второго письма.
- C6 (ветка «нет»), C8 — «⏳ Мы уже получили твой сигнал» (лимит для «🏦» и для нажатий в группе) не проверен; «🚫» в группе с подсказкой вместо ответа /sos тоже.
- C13 — отказ без ключа внутри `_answer_with_sos` и запасная подсказка, если ответ /sos не собрался: `test_panel_error_is_not_fatal` ищет «Сигнал получили», а эти слова есть и в самом ответе /sos.
