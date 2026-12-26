# 12. Почта

Почта в боте: адрес, подтверждённый кодом из письма, связывает почтовый аккаунт с Telegram (§68); письмо с ключом; пользователи только с почтой (`ext_*`), которые просят ключ письмом в ящик сервиса.
Начинает пользователь кнопкой, командой или письмом, админ кнопкой на карточке или `/addmail`, либо таймер бота.
Заканчивается адресом в профиле, объединением аккаунтов, письмом с ключом или карточкой у админа.

## Схема: часть 1 — код из письма связывает почту с Telegram

```mermaid
flowchart TD
    A1["«📧 Я регистрировался через почту»"]
    A2["«📧 Указать email» в старых сообщениях"]
    A3["«✉️ Ключ на почту», адреса нет"]
    A4["Адрес ответным сообщением"]
    A5{"Похоже на email?"}
    A6{"Меньше трёх писем за час?"}
    A7["«⏳ За час уже три письма»"]
    A8["Письмо с кодом через почтовый релей"]
    A9{"Релей принял письмо?"}
    A10["«📨 Отправили код на t***@…»"]
    A11["«Отменено.»"]
    A12["Шесть цифр ответным сообщением"]
    A13{"Код верный?"}
    A14["«⌛ Код больше не действует»"]
    A15{"Кто ещё держит этот адрес?"}
    A16["Адрес записан этому пользователю"]
    A17["Ключ, оплата и подписка переезжают сюда"]
    A18["Ничего не меняется"]
    A19{"Вход по почте, а ключа нет?"}
    A20["«Подписки на неё нет» и устройства"]
    A21["«✅ Почта подтверждена и сохранена»"]
    A22["«🔑 Мой ключ» юзеру, «🔗 объединены» админу"]
    A23["«⚠️ Свяжите вручную» админу"]
    A24{"Пришли через «✉️ Ключ на почту»?"}
    A25["Письмо с ключом: часть 2"]

    A1 --> A4
    A2 --> A4
    A3 --> A4
    A4 --> A5
    A5 -->|нет, «❌ Это не похоже на email»| A4
    A5 -->|да| A6
    A6 -->|нет| A7
    A6 -->|да| A8
    A8 --> A9
    A9 -->|нет, «❌ Не получилось отправить»| A4
    A9 -->|да| A10
    A10 -->|«✖️ Отмена»| A11
    A10 -->|«🔁 Отправить ещё раз»| A6
    A10 --> A12
    A12 --> A13
    A13 -->|неверный, «Осталось попыток: N»| A12
    A13 -->|истёк или пятая ошибка| A14
    A14 -->|«🔁 Отправить ещё раз»| A6
    A13 -->|верный| A15
    A15 -->|никто или держатель без ключа| A16
    A15 -->|ключ у держателя, у нас нет или демо| A17
    A15 -->|иначе| A18
    A16 --> A19
    A19 -->|да| A20
    A19 -->|нет| A21
    A17 --> A22
    A18 --> A23
    A21 --> A24
    A22 --> A24
    A24 -->|да| A25

    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class A8 ext
```

## Схема: часть 2 — письмо с ключом

```mermaid
flowchart TD
    B1["«✉️ Ключ на почту» на карточке ключа"]
    B2{"Есть ключ?"}
    B3["«⚠️ Сначала получите ключ — /start»"]
    B4{"Почта настроена?"}
    B5["«📧 Отправка на почту пока не подключена»"]
    B6{"Адрес уже сохранён?"}
    B7["Вопрос об адресе: часть 1"]
    B8["Код подтверждён: часть 1"]
    B9["Команда /setemail адрес"]
    B10["«✅ Email сохранён» без кода"]
    B11{"Прошло 10 минут с прошлого письма?"}
    B12["«⏳ Письмо уже отправлено»"]
    B13{"Ссылка подписки собралась?"}
    B14["«⚠️ Не удалось собрать ссылку»"]
    B15{"Устройство iPhone?"}
    B16["Письмо для iPhone: Clash Mi"]
    B17["Общее письмо: NekoVPN, FlClash, Clash Mi"]
    B18["Почтовый релей"]
    B19{"Релей принял письмо?"}
    B20["«✉️ Ключ отправлен на адрес»"]
    B21["«⚠️ Не получилось отправить письмо»"]

    B1 --> B2
    B2 -->|нет| B3
    B2 -->|да| B4
    B4 -->|нет| B5
    B4 -->|да| B6
    B6 -->|нет| B7
    B6 -->|да| B11
    B8 --> B11
    B9 --> B10
    B10 -.->|потом «✉️ Ключ на почту»| B1
    B11 -->|нет| B12
    B11 -->|да| B13
    B13 -->|нет| B14
    B13 -->|да| B15
    B15 -->|да| B16
    B15 -->|нет| B17
    B16 --> B18
    B17 --> B18
    B18 --> B19
    B19 -->|да| B20
    B19 -->|нет| B21

    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class B18 ext
```

## Схема: часть 3 — только почта: заявки и уведомления

```mermaid
flowchart TD
    C1["Каждые 3 минуты: опрос ящика"]
    C2["Ящик сервиса по IMAP"]
    C3{"Первый запуск?"}
    C4["Письмо пропускается"]
    C5{"Письмо от человека?"}
    C6{"SOS от владельца ключа?"}
    C7["Аварийная подписка письмом, отчёт в топик"]
    C8{"Открытая заявка или повтор письма?"}
    C9["Карточка «📨 Заявка на ключ с почты»"]
    C10{"Заявка ещё не решена?"}
    C11["Всплывашка «Уже обработано»"]
    C12["Карточка «❌ Отклонена.», автору ничего"]
    C13["Команда /addmail адрес ГБ дни"]
    C14{"Адрес уже у кого-то?"}
    C15["Тот же юзер и ключ, тариф перезаписан"]
    C16["Новый юзер ext_ и новый ключ"]
    C17["Панель 3x-ui: клиент"]
    C18["Письмо с ключом: часть 2"]
    C19["Итог на карточке или в ответе"]
    C20["Уведомления о трафике и доступе"]
    C21{"chat_id начинается с ext_?"}
    C22["Telegram: сообщение пользователю"]
    C23["Обратный SOS для ext_"]
    C24["Почтовый релей"]
    C25{"Адрес у владельца ключа или платного?"}
    C26{"Платная подписка закончилась?"}
    C27["Свой ключ юзера, тариф не трогается"]
    C28["На карточке — почему, письма нет"]
    C29{"Ящик отвечает?"}
    C30["Запуск окончен: запись в журнал, письма ждут следующего запуска"]
    C31["Заявка записана, карточки у неё ещё нет"]
    C32{"Telegram принял карточку?"}
    C33["Заявка ждёт: карточку шлёт следующий запуск"]

    C1 --> C2
    C2 --> C29
    C29 -->|"нет: шаг дольше 20 с или запуск дольше 90 с"| C30
    C29 -->|да| C3
    C3 -->|да, запомнить место в ящике| C4
    C3 -->|нет, новые письма| C5
    C5 -->|нет| C4
    C5 -->|да| C6
    C6 -->|да| C7
    C6 -->|нет| C8
    C8 -->|да| C4
    C8 -->|нет| C31
    C31 -->|ящик закрыт| C9
    C9 --> C32
    C32 -->|нет| C33
    C33 -->|"через 3 минуты, даже если ящик молчит"| C9
    C32 -->|да, отметка в заявке| C10
    C10 -->|нет| C11
    C10 -->|«❌ Отклонить»| C12
    C10 -->|«✅ Выдать»| C25
    C25 -->|владелец ключа| C26
    C25 -->|платный без ключа| C28
    C25 -->|нет| C14
    C26 -->|нет| C27
    C26 -->|да| C28
    C27 --> C18
    C27 -->|не вышло| C28
    C13 --> C14
    C14 -->|да| C15
    C14 -->|нет| C16
    C15 --> C17
    C16 --> C17
    C17 --> C18
    C18 --> C19
    C7 --> C24
    C20 --> C21
    C21 -->|нет| C22
    C21 -->|да, на contact_email| C24
    C23 --> C24

    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class C2,C17,C22,C24 ext
    class C1 timer
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | «📧 Я регистрировался через почту» (`email_login`) под приветствием: «📧 Напишите почту, на которую вы регистрировались: пришлём на неё код, и подписка перейдёт сюда.» и «✖️ Отмена»; назначение `login`. Ожидание одно на пользователя: новое нажатие снимает прежние ожидания адреса, кода и сайта. | `bot/handlers/callbacks/user.py` · `EmailLoginHandler.handle`; `bot/handlers/callbacks/user.py` · `arm_email_prompt`; `bot/utils/keyboards.py` · `welcome_keyboard` |
| A2 | «📧 Указать email» или «📧 Добавить почту» (`add_email_prompt`) на старых сообщениях: «📧 Укажи свой email … пришлём на него код подтверждения», без кнопки отмены; назначение `add`. | `bot/handlers/callbacks/user.py` · `EmailPromptHandler.handle`; `bot/handlers/callbacks/user.py` · `arm_email_prompt` |
| A3 | «✉️ Ключ на почту» у пользователя без сохранённого адреса (часть 2, B7); назначение `key`. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle`; `bot/handlers/callbacks/user.py` · `arm_email_prompt` |
| A4 | Следующее текстовое сообщение в течение 10 минут — адрес (пробелы по краям убираются). Без строки в `users` сообщение до этой проверки не доходит и получает «🤖 Я не понимаю это сообщение». | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_email`; `bot/handlers/messages.py` · `PENDING_EMAIL_TTL` |
| A5 | Проверка формата. Не адрес — «❌ Это не похоже на email. Попробуй ещё раз (например ivan@gmail.com) или нажми «Отмена».», бот ждёт адрес дальше. | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_email`; `bot/utils/validators.py` · `validate_email` |
| A6 | Не больше трёх писем в час на пользователя; письмо, которое релей не принял, не считается. | `bot/services/email_link.py` · `send_code`; `bot/services/email_link.py` · `MAX_SENDS_PER_HOUR` |
| A7 | «⏳ За час отправили уже три письма. Попробуйте позже.» — ожидание адреса снято, назначение забыто. | `bot/handlers/messages.py` · `MessageHandler.send_email_code` |
| A8 | Письмо «NekoVPN: код подтверждения» с шестью цифрами (по-русски или по-английски) через почтовый релей. В `email_codes` хранится только HMAC кода (ключ — закреплённый секрет подписки), код живёт 15 минут; таблица не попадает в бэкап. | `bot/services/email_link.py` · `send_code`; `bot/services/email_link.py` · `CODE_TTL_S`; `bot/services/email_service.py` · `EmailService.send_notice` |
| A9 | Релей не принял письмо или почта не настроена: «❌ Не получилось отправить письмо на этот адрес. Проверьте его и пришлите ещё раз.», бот снова ждёт адрес. Входы A1 и A2 настроенность почты заранее не проверяют. | `bot/handlers/messages.py` · `MessageHandler.send_email_code`; `bot/services/email_service.py` · `EmailService.is_configured` |
| A10 | «📨 Отправили код на t***@домен. Пришлите сюда шесть цифр из письма: код действует 15 минут.» и кнопки «🔁 Отправить ещё раз» (`email_resend`) · «✖️ Отмена» (`email_cancel`). Бот ждёт код 16 минут. | `bot/handlers/messages.py` · `MessageHandler.send_email_code`; `bot/services/email_link.py` · `masked`; `bot/handlers/messages.py` · `PENDING_CODE_TTL` |
| A11 | «✖️ Отмена» (здесь, под вопросами из A1 и A3 и под ошибкой A5): все ожидания сняты, «Отменено.». | `bot/handlers/callbacks/user.py` · `EmailCodeFlowHandler.handle` |
| A12 | Следующее сообщение — код, пробелы внутри убираются. Не шесть цифр — «Пришлите шесть цифр из письма или нажмите «Отмена».». | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_code` |
| A13 | Код сверяется для этого пользователя и адреса; верный код тратится. Неверный — «❌ Неверный код. Осталось попыток: N», всего пять попыток. | `bot/services/email_link.py` · `check_code`; `bot/services/email_link.py` · `tries_left`; `bot/services/email_link.py` · `MAX_TRIES` |
| A14 | Код истёк, пятая ошибка или кода нет: «⌛ Этот код больше не действует. Нажмите «Отправить ещё раз» за новым.». Кнопка шлёт новый код на тот же адрес (A6); если адреса нет — «Пришлите почту ещё раз.». После пятой ошибки ожидание кода снято, а назначение остаётся: новый код после «Отправить ещё раз» кончается тем же (после «✉️ Ключ на почту» — письмом с ключом). Назначение забывается с отменой, с лимитом писем (A7) и когда следующее сообщение приходит позже 16 минут. | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_code`; `bot/handlers/callbacks/user.py` · `EmailCodeFlowHandler.handle`; `bot/services/email_link.py` · `pending_email` |
| A15 | Одна транзакция: ищутся другие строки `users` с тем же `contact_email` (без учёта регистра и пробелов). | `bot/services/email_link.py` · `link`; `bot/services/email_link.py` · `_link` |
| A16 | Других нет, или у единственного держателя нет ключа (нет uuid или статус не demo, paid, support_topic): адрес становится `contact_email` этого пользователя, у прежнего держателя стирается. Адрес пишется в заметку клиента на панели. | `bot/services/email_link.py` · `_link`; `bot/handlers/base.py` · `BaseHandler._push_panel_comment` |
| A17 | Один держатель с ключом, а у этого пользователя ключа нет или у него демо против чужого платного: uuid, почта панели, статус, срок оплаты, лимит адресов, квота, трафик, гео и адрес переезжают сюда, строка `subscriptions` тоже. Старая строка остаётся пустой (status new, `previous_state` = прежний), аудит `email_link_merge`. Заменённый демо-клиент этого пользователя удаляется с панели. Ссылка подписки — хэш ключа, приложения продолжают работать. | `bot/services/email_link.py` · `_link`; `bot/services/email_link.py` · `MOVE`; `bot/handlers/messages.py` · `MessageHandler._drop_replaced_client` |
| A18 | Иначе (ключи в силе у обоих, держателей несколько): откат транзакции, ничего не меняется. | `bot/services/email_link.py` · `link` |
| A19 | Назначение `login`, а у пользователя нет ключа. | `bot/handlers/messages.py` · `MessageHandler._finish_email_link` |
| A20 | «✅ Почта подтверждена, но подписки на неё у нас нет. Демо бесплатно: на чём будешь пользоваться VPN?» и ряд устройств `request_demo:<p>`: для статуса new это заявка на демо (схема 02). Остальным — «Можно запросить демо.» без кнопок. | `bot/handlers/messages.py` · `MessageHandler._finish_email_link`; `bot/utils/keyboards.py` · `device_row` |
| A21 | «✅ Почта подтверждена и сохранена: t***@домен.». | `bot/handlers/messages.py` · `MessageHandler._finish_email_link` |
| A22 | Пользователю «✅ Почта подтверждена: ваша подписка (оплачена до ДД.ММ.ГГГГ) теперь в этом Telegram…» и «🔑 Мой ключ»; админу «🔗 Почта и Telegram объединены» (кто, почта, «Было: <chat_id>», «Оплачено до») — в топик заявок, без форума в личку. | `bot/handlers/messages.py` · `MessageHandler._finish_email_link`; `bot/services/notifications.py` · `NotificationService.notify_email_link` |
| A23 | Пользователю «✅ Почта подтверждена. На неё оформлена ещё одна подписка — передали администратору, он свяжет их вручную.»; админу «⚠️ Свяжите вручную» с обоими chat_id. | `bot/handlers/messages.py` · `MessageHandler._finish_email_link`; `bot/services/notifications.py` · `NotificationService.notify_email_link` |
| A24 | Назначение `key`, и адрес записан или аккаунты объединены. | `bot/handlers/messages.py` · `MessageHandler._finish_email_link` |
| A25 | Письмо с ключом на подтверждённый адрес (часть 2, с шага B11); у пользователя без ключа — ничего. | `bot/handlers/messages.py` · `MessageHandler._send_key_letter`; `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B1 | «✉️ Ключ на почту» (`email_key`) на карточке ключа. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle`; `bot/handlers/callbacks/user.py` · `build_key_delivery_message` |
| B2 | Ключ есть, если у пользователя есть uuid. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle` |
| B3 | «⚠️ Сначала получите ключ — /start». | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle` |
| B4 | Заданы `SMTP_HOST` и отправитель. | `bot/services/email_service.py` · `EmailService.is_configured`; `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle` |
| B5 | «📧 Отправка на почту пока не подключена — ключ доступен здесь, в чате.». | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle` |
| B6 | `contact_email` уже есть — подтверждённый кодом, заданный `/setemail` или сохранённый раньше; тогда письмо уходит без кода. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle` |
| B7 | «📧 На какую почту прислать ключ? Отправь адрес ответным сообщением: сначала придёт код, потом ключ.» и «✖️ Отмена»; дальше часть 1 с A3. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.handle`; `bot/handlers/callbacks/user.py` · `arm_email_prompt` |
| B8 | Код подтверждён (часть 1, A25). | `bot/handlers/messages.py` · `MessageHandler._send_key_letter` |
| B9 | `/setemail адрес`: без адреса — подсказка; проверяются только «@» и точка в домене; адрес сохраняется как написан, без кода и без приведения к нижнему регистру. | `bot/handlers/commands.py` · `CommandHandler.handle_setemail` |
| B10 | «✅ Email сохранён: адрес …», адрес уходит в заметку клиента на панели. | `bot/handlers/commands.py` · `CommandHandler.handle_setemail`; `bot/handlers/base.py` · `BaseHandler._push_panel_comment` |
| B11 | Одно письмо в 10 минут на пользователя (счётчик в памяти процесса). | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter`; `bot/handlers/callbacks/user.py` · `EmailKeyHandler.RATE_LIMIT_SECONDS` |
| B12 | «⏳ Письмо уже отправлено. Проверь почту (и «Спам»), повторить можно через 10 минут.». | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B13 | Ссылка подписки из `SUB_PUBLIC_URL` или `WEBAPP_URL`. | `bot/services/subscription.py` · `SubscriptionService.build_subscription_url` |
| B14 | «⚠️ Не удалось собрать ссылку — напишите в поддержку.». | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B15 | Письмо уходит из отдельного потока; вариант выбирается по устройству пользователя. | `bot/services/email_service.py` · `EmailService.send_key`; `bot/services/email_service.py` · `_key_email` |
| B16 | Для iPhone: ключ — ссылка с `?format=clash`, Clash Mi из App Store и шаги импорта. | `bot/services/email_service.py` · `_key_email` |
| B17 | Для остальных: тот же ключ с `?format=clash`; Android и Windows — страница `/app/<token>` (NekoVPN добавит ключ сам, §84), macOS и Linux — FlClash, iPhone — Clash Mi. Письма новому демо-юзеру после «✅ Выдать» и после `/addmail` всегда такие и по-русски; свой ключ, пересланный «✅ Выдать» (C27), — на языке юзера и под его устройство. | `bot/services/email_service.py` · `_key_email` |
| B18 | Почтовый релей: порт 465 — TLS, иначе STARTTLS, вход по `SMTP_USER`, таймаут 20 с. | `bot/services/email_service.py` · `EmailService._send` |
| B19 | Релей принял письмо. | `bot/services/email_service.py` · `EmailService._send`; `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B20 | «✉️ Ключ отправлен на адрес. Если письма нет — загляни в «Спам».». | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| B21 | «⚠️ Не получилось отправить письмо, попробуй позже.» — десять минут ожидания снимаются. | `bot/handlers/callbacks/user.py` · `EmailKeyHandler.send_letter` |
| C1 | Задача `mail_intake` каждые 3 минуты. Работает, если `MAIL_INTAKE_ENABLED` не выключен и заданы `SMTP_USER` и `SMTP_PASSWORD`. | `bot/services/notifications.py` · `NotificationService._mail_intake_sync`; `bot/services/mail_intake.py` · `MailIntakeService.poll_once`; `bot/services/mail_intake.py` · `MailIntakeService.is_configured` |
| C2 | INBOX по IMAP (`IMAP_HOST`, по умолчанию imap.gmail.com, порт `IMAP_PORT`, по умолчанию 993) только на чтение; письма не помечаются прочитанными. | `bot/services/mail_intake.py` · `MailIntakeService._connect` |
| C3 | Первый запуск (нет `mail_intake_last_uid`): запоминается UIDNEXT, письма до него не разбираются никогда. Дальше — письма с UID не меньше запомненного. | `bot/services/mail_intake.py` · `MailIntakeService.poll_once`; `bot/services/mail_intake.py` · `MailIntakeService._uidnext` |
| C4 | Письмо пропускается, ничего не создаётся. | `bot/services/mail_intake.py` · `MailIntakeService._process_message` |
| C5 | Адрес отправителя валиден, это не наш ящик и не робот (no-reply, mailer-daemon, postmaster, bounce, notification). | `bot/services/mail_intake.py` · `MailIntakeService._process_message`; `bot/services/mail_intake.py` · `_MACHINE_SENDER` |
| C6 | Отправитель — `contact_email` владельца ключа (demo, paid или support_topic с uuid), и в теме или в тексте без цитат есть sos, help, «не работает», «не подключается». | `bot/services/mail_intake.py` · `MailIntakeService._handle_sos_letter`; `bot/services/mail_intake.py` · `MailIntakeService._sos_user`; `bot/services/sos.py` · `match_sos_keywords` |
| C7 | Ответ с аварийной подпиской в ту же переписку (не чаще раза в час на адрес), строка `email_requests` со статусом `sos`, отчёт в топик, как у /sos. | `bot/services/sos.py` · `SosService.handle_mail_sos`; `bot/services/sos.py` · `mail_sos_letter` |
| C8 | Тот же Message-ID уже был, или у адреса уже есть открытая заявка: второй заявки и второй карточки нет. Если карточка открытой заявки ещё не дошла, она в пути (C33). | `bot/services/mail_intake.py` · `MailIntakeService._process_message` |
| C9 | Карточка «📨 Заявка на ключ с почты» в топик заявок (без форума — в личку). В конце каждого запуска, когда ящик уже закрыт, её получает каждая открытая заявка, у которой карточки ещё нет: старые первыми, не больше 10 за запуск (Telegram берёт от бота 20 сообщений в минуту на группу, туда же идут алерты). На карточке «От», «Тема» и что сделает «Выдать» (по C25 и C26, на момент отправки карточки); заявке больше 10 минут — ещё «🕓 Заявка ждёт с ДД.ММ ЧЧ:ММ UTC.». Адрес ничей — ««Выдать» = демо N ГБ/мес письмом.»; владелец ключа — «⚠️ Уже есть юзер со статусом … — «Выдать» перешлёт его ключ заново, тариф не изменится.»; у него кончилась платная подписка — «⚠️ Уже есть юзер со статусом …: платная подписка закончилась, ключ выключен — «Выдать» ничего не перешлёт. Продлить — /expire.»; платный без ключа — «… ключа нет — демо платному «Выдать» не даст. Ключ — /addmail.»; другой известный — «… ключа нет — «Выдать» = демо N ГБ/мес письмом.». Кнопки «✅ Выдать» (`mailreq:ok:<id>`) · «❌ Отклонить» (`mailreq:no:<id>`). | `bot/services/mail_intake.py` · `MailIntakeService._send_cards`; `bot/services/mail_intake.py` · `MailIntakeService._notify_admin`; `bot/services/mail_intake.py` · `address_owner` |
| C10 | Только админ. Заявка должна быть pending; ей ставится approved или rejected, кто и когда решил. | `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle` |
| C11 | Всплывающее «Уже обработано: статус» (или «Заявка не найдена»). Но на нажатие уже ответил пустым ответом CallbackHandler, а Telegram принимает один ответ на нажатие, так что надпись, вероятно, не видна. | `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle`; `bot/handlers/callbacks/handler.py` · `CallbackHandler.handle` |
| C12 | К карточке дописывается «❌ Отклонена.»; автору письма ничего не уходит. | `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle` |
| C13 | `/addmail адрес [ГБ] [дней]` (то же `/mailkey`): платный доступ, по умолчанию 100 ГБ на 30 дней; сначала проверяется, что почта настроена. Адрес берётся как написан. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.add_mail_user`; `bot/handlers/admin/ops.py` · `AdminOpsMixin.MAIL_DEFAULT_GB` |
| C14 | «✅ Выдать» берёт юзера, которого нашёл C25, если нашёл; `/addmail` ищет строку, у которой `contact_email` точно равен адресу. | `bot/handlers/admin/ops.py` · `AdminOpsMixin._provision_email_user`; `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle` |
| C15 | Тот же пользователь, тариф перезаписывается: «✅ Выдать» (сюда — только адрес без ключа и не платного, C25; это юзер, которого назвала карточка) делает его демо (5 ГБ по умолчанию, без срока оплаты, на панели 30 дней, но не раньше 8-го следующего месяца — даты месячного продления, §74); `/addmail` — платным на N дней. uuid сохраняется, если был. До 01.12 (§76) «✅ Выдать» так переписывал любой известный адрес: платный и владелец ключа становились демо. | `bot/handlers/admin/ops.py` · `AdminOpsMixin._provision_email_user` |
| C16 | Новый пользователь `ext_<crc32 адреса>` с новым ключом: статус demo («✅ Выдать») или paid (`/addmail`), устройство android, лимит адресов 2 или 5. Срок демо — как у нового ключа в Telegram (30 дней, но не раньше 8-го следующего месяца); платного — N дней от сейчас. | `bot/handlers/admin/ops.py` · `AdminOpsMixin._provision_email_user`; `bot/services/billing.py` · `demo_limit_ip`; `bot/services/billing.py` · `paid_limit_ip`; `bot/services/monthly_renewal.py` · `demo_grant_expiry_ms` |
| C17 | Клиент заводится или обновляется на панели. Ошибка — «❌ Ошибка выдачи: …» на карточке или «❌ Не удалось создать ключ: …» в ответ на `/addmail`. | `bot/services/xui_service.py` · `XUIService.sync_user`; `bot/handlers/admin/ops.py` · `AdminOpsMixin._provision_email_user` |
| C18 | Письмо с ключом (часть 2) из отдельного потока: новому демо-юзеру и по `/addmail` — общий вариант (B17) по-русски; свой ключ (C27) — на языке юзера, для iPhone — вариант Clash Mi (B16). | `bot/services/email_service.py` · `EmailService.send_key` |
| C19 | На карточке «✅ Выдана: демо-ключ (N ГБ/мес) отправлен письмом.» или «✅ Переслан: свой ключ юзера (статус) отправлен письмом заново, тариф не менялся.»; не ушло письмо — «⚠️ Ключ есть, но письмо не ушло — проверь SMTP, можно повторить /addmail.» (а `/addmail` по умолчанию выдаст платные 100 ГБ); без настроенной почты — «⚠️ Ключ есть, но SMTP не настроен — письмо не отправлено.»; новому демо-юзеру не собралась ссылка — «❌ Ключ создан, но ссылка не собралась (проверь SUB_PUBLIC_URL / WEBAPP_URL).». На `/addmail` — «✉️ Готово…» или «⚠️ … письмо не отправилось». Аудит `mailreq_approve` (`demo NGB` или `resend <статус>`) или `cmd_addmail`. | `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle`; `bot/handlers/admin/ops.py` · `AdminOpsMixin.add_mail_user` |
| C20 | Уведомления по расписанию и с дашборда: месячное обновление демо- и платного трафика, 80 % и 100 % квоты, «⭐ Вам выдан полный доступ!». | `bot/services/notifications.py` · `NotificationService._reset_demo_quota_sync`; `bot/services/notifications.py` · `NotificationService._reset_paid_quota_sync`; `bot/services/notifications.py` · `NotificationService._send_quota_threshold_alerts`; `bot/core/web_server.py` · `WebAppServer._execute_action_side_effects` |
| C21 | Канал выбирается по chat_id. | `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| C22 | Пользователь Telegram получает сообщение. | `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| C23 | Обратный SOS, когда протокол перестал работать в сети пользователя: получатель `ext_` достижим, только если есть `contact_email` и настроен релей. | `bot/services/reverse_sos.py` · `start`; `bot/services/reverse_sos.py` · `mail_letter` |
| C24 | Письмо на `contact_email` через почтовый релей; без релея или адреса уведомление пропадает молча. | `bot/services/email_service.py` · `EmailService.send_notice`; `bot/services/notifications.py` · `NotificationService._deliver_user_notice` |
| C25 | Чей адрес: `contact_email` без учёта регистра и пробелов; первым — владелец ключа (demo, paid или support_topic с uuid), платный — раньше демо. Карточка (C9) спрашивает то же самое. | `bot/services/mail_intake.py` · `address_owner`; `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle` |
| C26 | Платная подписка закончилась (paid после даты или тикет с прошедшей датой): ключ включит только оплата. | `bot/services/billing.py` · `tier_client_values`; `bot/handlers/callbacks/admin.py` · `MailRequestHandler._own_key_url` |
| C27 | Свой ключ юзера; статус, квота и даты не трогаются. Ключ, который панель держит, остаётся как есть; потерянный возвращается под тем же uuid с тарифом юзера, как по «🔑 Мой ключ» (§44). | `bot/handlers/callbacks/admin.py` · `MailRequestHandler._own_key_url`; `bot/services/billing.py` · `readd_client`; `bot/services/subscription.py` · `SubscriptionService.build_subscription_url` |
| C28 | Ничего не выдаётся, письма нет, на карточке — почему: «⚠️ Не выдана: адрес платного юзера (статус) без ключа, демо платному не выдаю. Ключ — /addmail.» или «⚠️ Не переслан: платная подписка закончилась, ключ выключен. Продлить — /expire.». Не вышло с C27: потерянный ключ не вернулся на панель — «❌ Ключ не вернулся на панель — письмо не отправлено. Проверь панель.»; юзер исчез между проверкой и выдачей — «❌ Юзер не найден — письмо не отправлено.»; не собралась ссылка — «❌ Ключ есть, но ссылка не собралась (проверь SUB_PUBLIC_URL / WEBAPP_URL).». | `bot/handlers/callbacks/admin.py` · `MailRequestHandler.handle`; `bot/handlers/callbacks/admin.py` · `MailRequestHandler._own_key_url` |
| C29 | Ящик должен отвечать на каждом шаге: соединение, TLS, приветствие, вход, поиск новых писем, чтение каждого письма, выход. На один шаг — 20 с; через 90 с от начала запуска соединение закрывается, даже если ящик отвечает по байту. Свои пределы у поиска имени ящика (их задаёт система) и у ответа на SOS-письмо, который в этот момент уже отправляется. Карточки заявок шлются после того, как ящик закрыт (C9). До исправления 26.12.2026 предела не было: запуск, которому ящик перестал отвечать, не возвращался, а планировщик пропускал все следующие, пока бота не перезапустят (на entry так шло с 15.12, §89). | `bot/services/mail_intake.py` · `MailIntakeService.OP_TIMEOUT_S`; `bot/services/mail_intake.py` · `MailIntakeService.RUN_DEADLINE_S`; `bot/services/mail_intake.py` · `_RunLimit`; `bot/services/mail_intake.py` · `_Mailbox`; `bot/services/mail_intake.py` · `MailIntakeService._connect` |
| C30 | Запуск кончается предупреждением в журнале `run cut short`: на чём остановился, почему, сколько писем ждёт и который это запуск подряд. Место в ящике (`mail_intake_last_uid`) сдвигается только за разобранные письма; остальные читает следующий запуск, каждое один раз. По оборванному соединению больше ничего не читается и LOGOUT не шлётся. Так же кончается запуск, которому соединение закрыли посреди разбора: до исправления 26.12.2026 место в ящике сдвигалось за все письма, и непрочитанные пропадали. SOS-письмо, текст которого не прочитался, заявкой на ключ не становится. Когда ящик снова ответил, в журнале `the mailbox answers again after N run(s) cut short`. Письмо, которое не разобралось не из-за ящика (например, ошибка базы), по-прежнему пропускается с предупреждением `uid N failed`. | `bot/services/mail_intake.py` · `MailIntakeService._poll_mailbox`; `bot/services/mail_intake.py` · `MailIntakeService._read_mailbox`; `bot/services/mail_intake.py` · `MailIntakeService._fetch`; `bot/services/mail_intake.py` · `MailIntakeService._letter_body`; `bot/services/mail_intake.py` · `_close` |
| C31 | Письмо даёт строку `email_requests` (pending) без отметки о карточке: `card_at` пуст. Telegram для этого не нужен: пока он недоступен, письма читаются, а заявки ждут. | `bot/services/mail_intake.py` · `MailIntakeService._process_message`; `bot/services/mail_intake.py` · `MailIntakeService._ensure_table` |
| C32 | Telegram ответил на отправку — в заявке ставится `card_at`. Не принял — отметки нет: клиент бота после трёх попыток пишет ошибку в журнал и возвращает None, исключения не бывает. Карточку, которая ушла, но которую не дала отметить база, тот же процесс второй раз не шлёт, а только дописывает отметку. | `bot/services/mail_intake.py` · `MailIntakeService._send_cards`; `bot/services/mail_intake.py` · `MailIntakeService._record_card`; `bot/core/telegram_client.py` · `TelegramClient.send_message` |
| C33 | Заявка остаётся открытой без отметки, и карточку шлёт следующий запуск, и так, пока она не уйдёт: и после перезапуска бота, и когда ящик не отвечает. Первая карточка запуска пробуется всегда, следующие начинаются не позже 20 с после неё: недоступный Telegram держит одну отправку до минуты, а запуск должен кончиться раньше, чем начнётся следующий. Карточка, которую Telegram уже не принимал, идёт после тех, что пробовали меньше, и не держит их. В журнале `request card(s) did not go` с номерами заявок. До исправления 26.12.2026 (§92) карточка слалась один раз, и её потерю никто не замечал: заявка висела открытой, а новые письма с того же адреса глотало правило C8. Вторая карточка у заявки бывает в двух случаях: Telegram принял первую, а его ответ потерялся; заявка открыта ещё до этого исправления, отметки у неё нет, и карточку она получит один раз заново. Кнопки у обеих одни и те же, решает первая нажатая (C10). | `bot/services/mail_intake.py` · `MailIntakeService._send_cards`; `bot/services/mail_intake.py` · `MailIntakeService.CARDS_S`; `bot/services/mail_intake.py` · `MailIntakeService.CARDS_PER_RUN` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/unit/test_pending_email.py::TestPromptArmsPending::test_login_button_asks_for_the_address`; `tests/integration/test_email_link.py::TestFlow::test_tatiana_from_the_welcome_button` |
| A2 | `tests/unit/test_pending_email.py::TestPromptArmsPending::test_prompt_sets_flag` |
| A3 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_prompts_for_email_when_missing`; `tests/integration/test_email_link.py::TestFlow::test_the_key_button_mails_the_key_after_the_code` |
| A4 | `tests/unit/test_pending_email.py::TestPendingEmail::test_valid_email_gets_a_code_not_saved_yet`; `tests/unit/test_pending_email.py::TestPendingEmail::test_expired_pending_passes_through`; `tests/unit/test_pending_email.py::TestPendingEmail::test_no_pending_passes_through` |
| A5 | `tests/unit/test_pending_email.py::TestPendingEmail::test_invalid_email_keeps_pending_for_retry` |
| A6 | `tests/integration/test_email_link.py::TestCodes::test_three_letters_an_hour` |
| A7 | `tests/unit/test_pending_email.py::TestPendingEmail::test_too_many_letters_closes_the_flow` |
| A8 | `tests/integration/test_email_link.py::TestCodes::test_a_letter_with_six_digits_and_only_a_hash_kept`; `tests/unit/test_pending_email.py::TestPendingEmail::test_the_code_goes_to_the_trimmed_address` |
| A9 | `tests/integration/test_email_link.py::TestCodes::test_a_refused_letter_does_not_count`; `tests/unit/test_pending_email.py::TestPendingEmail::test_a_refused_letter_reopens_the_prompt` |
| A10 | `tests/integration/test_email_link.py::TestFlow::test_tatiana_from_the_welcome_button` |
| A11 | `tests/integration/test_email_link.py::TestFlow::test_send_again_and_cancel` |
| A12 | `tests/integration/test_email_link.py::TestFlow::test_not_digits_while_a_code_is_awaited` |
| A13 | `tests/integration/test_email_link.py::TestCodes::test_the_right_code_works_once`; `tests/integration/test_email_link.py::TestCodes::test_a_code_is_bound_to_its_user`; `tests/integration/test_email_link.py::TestCodes::test_five_tries`; `tests/integration/test_email_link.py::TestFlow::test_tatiana_from_the_welcome_button` |
| A14 | `tests/integration/test_email_link.py::TestCodes::test_fifteen_minutes`; `tests/integration/test_email_link.py::TestCodes::test_a_new_letter_gives_new_tries`; `tests/integration/test_email_link.py::TestFlow::test_send_again_and_cancel`; `tests/integration/test_email_link.py::TestFlow::test_the_key_letter_survives_a_spent_code` |
| A15 | `tests/integration/test_email_link.py::TestLink` |
| A16 | `tests/integration/test_email_link.py::TestLink::test_nobody_holds_it_it_becomes_hers`; `tests/integration/test_email_link.py::TestLink::test_a_keyless_holder_gives_the_address_up` |
| A17 | `tests/integration/test_email_link.py::TestLink::test_tatiana_her_paid_key_comes_to_telegram`; `tests/integration/test_email_link.py::TestLink::test_a_demo_key_gives_way_to_the_paid_one`; `tests/integration/test_email_link.py::TestFlow::test_a_replaced_demo_client_leaves_the_panel` |
| A18 | `tests/integration/test_email_link.py::TestLink::test_two_keys_that_both_count_go_to_the_admin`; `tests/integration/test_email_link.py::TestLink::test_a_demo_mail_row_does_not_replace_a_key`; `tests/integration/test_email_link.py::TestLink::test_several_holders_go_to_the_admin` |
| A19 | `tests/integration/test_email_link.py::TestFlow::test_no_subscription_on_it_offers_a_demo`; `tests/integration/test_email_link.py::TestFlow::test_the_add_button_saves_after_the_code` |
| A20 | `tests/integration/test_email_link.py::TestFlow::test_no_subscription_on_it_offers_a_demo` |
| A21 | `tests/integration/test_email_link.py::TestFlow::test_the_add_button_saves_after_the_code` |
| A22 | `tests/integration/test_email_link.py::TestFlow::test_tatiana_from_the_welcome_button` |
| A23 | `tests/integration/test_email_link.py::TestFlow::test_a_conflict_reaches_the_admin_and_changes_nothing` |
| A24 | `tests/integration/test_email_link.py::TestFlow::test_the_key_button_mails_the_key_after_the_code` |
| A25 | `tests/integration/test_email_link.py::TestFlow::test_the_key_button_mails_the_key_after_the_code` |
| B1 | `tests/unit/test_email_service.py::TestEmailKeyCallback`; `tests/integration/test_bot_flow.py::TestDevicePick::test_another_device_sends_its_card` |
| B2 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_no_key_yet` |
| B3 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_no_key_yet` |
| B4 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_graceful_when_smtp_off`; `tests/unit/test_email_service.py::TestEmailServiceConfig` |
| B5 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_graceful_when_smtp_off` |
| B6 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_prompts_for_email_when_missing`; `tests/unit/test_email_service.py::TestEmailKeyCallback::test_sends_and_confirms` |
| B7 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_prompts_for_email_when_missing` |
| B8 | `tests/integration/test_email_link.py::TestFlow::test_the_key_button_mails_the_key_after_the_code` |
| B9 | — |
| B10 | — |
| B11 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_rate_limited_second_send` |
| B12 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_rate_limited_second_send` |
| B13 | — |
| B14 | — |
| B15 | `tests/integration/test_ios_clash_mi.py::TestTheLetter`; `tests/unit/test_email_service.py::TestEmailKeyCallback::test_sends_and_confirms` |
| B16 | `tests/integration/test_ios_clash_mi.py::TestTheLetter::test_the_iphone_letter` |
| B17 | `tests/integration/test_ios_clash_mi.py::TestTheLetter::test_the_general_letter_gives_iphone_its_own_link`; `tests/unit/test_email_service.py::TestEmailServiceSend::test_letter_contains_url_both_langs`; `tests/unit/test_email_service.py::TestEmailServiceSend::test_the_letter_sends_windows_to_the_app_page` |
| B18 | `tests/unit/test_email_service.py::TestEmailServiceSend::test_send_starttls_path`; `tests/unit/test_email_service.py::TestEmailServiceSend::test_send_implicit_tls_on_465`; `tests/integration/test_mail_intake_stall.py::TestTheRelay::test_a_silent_relay_fails_the_send` |
| B19 | `tests/unit/test_email_service.py::TestEmailServiceSend::test_send_failure_returns_false` |
| B20 | `tests/unit/test_email_service.py::TestEmailKeyCallback::test_sends_and_confirms` |
| B21 | — |
| C1 | `tests/unit/test_mail_intake.py::TestMailIntake::test_disabled_by_env` |
| C2 | `tests/unit/test_mail_intake.py::TestMailIntake::test_new_mail_becomes_request_card`; `tests/integration/test_mail_intake_stall.py::TestAnswering::test_the_stand_is_a_mailbox` |
| C3 | `tests/unit/test_mail_intake.py::TestMailIntake::test_first_run_sets_baseline_and_touches_nothing` |
| C4 | `tests/unit/test_mail_intake.py::TestMailIntake::test_machinery_and_own_mail_skipped`; `tests/unit/test_mail_intake.py::TestMailIntake::test_duplicate_message_id_and_open_request_skipped` |
| C5 | `tests/unit/test_mail_intake.py::TestMailIntake::test_machinery_and_own_mail_skipped`; `tests/unit/test_mail_intake.py::test_fully_encoded_from_header_still_parses` |
| C6 | `tests/integration/test_sos_mail.py::TestSosLetter::test_trigger_in_subject_or_body`; `tests/integration/test_sos_mail.py::TestOldPathUnchanged`; `tests/integration/test_sos_mail.py::TestKeywordsAndQuotes` |
| C7 | `tests/integration/test_sos_mail.py::TestSosLetter::test_key_holder_with_trigger_word_gets_the_emergency_links`; `tests/integration/test_sos_mail.py::TestSosLetter::test_once_an_hour_per_address` |
| C8 | `tests/unit/test_mail_intake.py::TestMailIntake::test_duplicate_message_id_and_open_request_skipped`; `tests/integration/test_sos_mail.py::TestSosLetter::test_pending_key_request_does_not_swallow_an_sos` |
| C9 | `tests/unit/test_mail_intake.py::TestMailIntake::test_new_mail_becomes_request_card`; `tests/unit/test_mail_intake.py::TestMailIntake::test_known_user_flagged_on_card`; `tests/unit/test_mail_intake.py::TestMailIntake::test_pm_fallback_without_forum`; `tests/unit/test_mail_intake.py::TestCards::test_no_more_than_ten_in_a_run`; `tests/unit/test_mail_intake.py::TestCards::test_a_late_card_says_since_when`; `tests/unit/test_mail_intake.py::TestCards::test_the_card_says_what_the_button_does_now`; `tests/integration/test_mail_intake_stall.py::TestDrip::test_the_cards_go_once_the_mailbox_is_closed`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_the_card_says_what_the_button_does` |
| C10 | `tests/unit/test_mail_intake.py::TestMailRequestCallback` |
| C11 | `tests/unit/test_mail_intake.py::TestMailRequestCallback::test_already_processed_answered_without_side_effects` |
| C12 | `tests/unit/test_mail_intake.py::TestMailRequestCallback::test_reject_marks_and_does_not_provision` |
| C13 | `tests/unit/test_admin_ops.py::TestAddMailUser` |
| C14 | `tests/integration/test_limit_ip.py::TestAddmail::test_a_reissue_keeps_a_raised_limit`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_known_address_without_a_key_gets_demo_on_that_account` |
| C15 | `tests/integration/test_limit_ip.py::TestAddmail::test_a_reissue_keeps_a_raised_limit`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_known_address_without_a_key_gets_demo_on_that_account`; `tests/integration/test_demo_first_grant.py::TestMailRequestKey::test_a_reissue_too` |
| C16 | `tests/integration/test_limit_ip.py::TestAddmail::test_a_paid_mail_user_gets_five`; `tests/integration/test_limit_ip.py::TestAddmail::test_a_demo_mail_user_gets_two`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_stranger_still_gets_a_demo_key`; `tests/integration/test_demo_first_grant.py::TestMailRequestKey` |
| C17 | `tests/integration/test_limit_ip.py::TestAddmail`; `tests/unit/test_admin_ops.py::TestAddMailUser::test_provision_failure_reported` |
| C18 | `tests/unit/test_mail_intake.py::TestMailRequestCallback::test_approve_provisions_demo_and_mails_key`; `tests/unit/test_admin_ops.py::TestAddMailUser::test_provisions_and_sends` |
| C19 | `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_payer_gets_their_own_key_again`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_stranger_still_gets_a_demo_key`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_letter_that_did_not_go_says_so` |
| C20 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts`; `tests/unit/test_notifications_helpers.py::TestResetPaidQuota`; `tests/integration/test_demo_tiers.py::TestMonthlyReset` |
| C21 | — |
| C22 | `tests/unit/test_notifications_helpers.py::TestQuotaThresholdAlerts::test_warns_at_80_percent`; `tests/integration/test_demo_tiers.py::TestMonthlyReset::test_each_key_gets_its_allowance` |
| C23 | `tests/integration/test_client_dark.py::TestReverseSos::test_ext_users_get_a_letter`; `tests/integration/test_client_dark.py::TestReverseSos::test_without_a_mailer_ext_users_are_unreachable` |
| C24 | `tests/integration/test_client_dark.py::TestReverseSos::test_ext_users_get_a_letter`; `tests/integration/test_sos_mail.py::TestSosLetter::test_key_holder_with_trigger_word_gets_the_emergency_links` |
| C25 | `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_the_card_says_what_the_button_does`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_payer_gets_their_own_key_again` |
| C26 | `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_lapsed_payer_gets_nothing`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_the_card_says_what_the_button_does` |
| C27 | `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_payer_gets_their_own_key_again`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_lost_payer_key_comes_back_with_the_paid_tier` |
| C28 | `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_payer_without_a_key_is_not_made_demo`; `tests/integration/test_admin_request_handlers.py::TestMailRequest::test_a_lapsed_payer_gets_nothing` |
| C29 | `tests/integration/test_mail_intake_stall.py::TestSilence::test_the_run_returns_and_the_next_one_reads_the_rest`; `tests/integration/test_mail_intake_stall.py::TestDrip`; `tests/integration/test_mail_intake_stall.py::TestTheJob`; `tests/unit/test_mail_intake.py::TestRunLimit`; `tests/unit/test_mail_intake.py::TestLostConnection::test_the_port_and_the_limits_reach_the_connection` |
| C30 | `tests/integration/test_mail_intake_stall.py::TestSilence::test_the_run_returns_and_the_next_one_reads_the_rest`; `tests/integration/test_mail_intake_stall.py::TestSilence::test_silence_between_two_letters`; `tests/integration/test_mail_intake_stall.py::TestSilence::test_the_log_counts_the_runs_and_says_when_it_is_over`; `tests/integration/test_mail_intake_stall.py::TestSosLetter::test_silence_on_the_text_leaves_the_letter_for_the_next_run`; `tests/integration/test_mail_intake_stall.py::TestDrop::test_the_letters_after_it_wait`; `tests/integration/test_mail_intake_stall.py::TestAnswering::test_a_letter_that_cannot_be_handled_is_still_skipped`; `tests/unit/test_mail_intake.py::TestLostConnection` |
| C31 | `tests/integration/test_mail_intake_stall.py::TestCardNotTaken::test_it_goes_when_telegram_is_back`; `tests/integration/test_mail_intake_stall.py::TestCardNotTaken::test_open_requests_from_before_get_a_card_once` |
| C32 | `tests/integration/test_mail_intake_stall.py::TestCardNotTaken::test_what_the_bots_own_client_says`; `tests/integration/test_mail_intake_stall.py::TestCardNotTaken::test_a_card_that_cannot_be_recorded_does_not_repeat`; `tests/unit/test_mail_intake.py::TestCards::test_a_send_that_raises_is_a_card_that_did_not_go`; `tests/unit/test_mail_intake.py::TestCards::test_without_a_forum_the_same` |
| C33 | `tests/integration/test_mail_intake_stall.py::TestCardNotTaken`; `tests/unit/test_mail_intake.py::TestCards` |

## Пробелы в тестах

- A9 — что вход по почте (A1, A2) при выключенной почте ведёт в бесконечный круг «Не получилось отправить письмо», не проверено.
- A14 — назначение `login` после пятой ошибки (проверено для `key`) и то, что сообщение позже 16 минут назначение забывает.
- B9, B10 — `/setemail` не проверена.
- B13, B14 — нет ссылки подписки: не проверено.
- B21 — неудачная отправка письма с ключом (ответ и снятие десятиминутного ограничения) не проверена.
- C11 — тест вызывает обработчик напрямую и не видит, что на нажатие уже ответил CallbackHandler.
- C29 — ящик, до которого не доходит само соединение, на стенде не воспроизвести: предел на соединение задан тем же числом, что проверено на TLS и на чтении. Поиск имени ящика ограничен только настройками системы.
- C29 — пределы проверены уменьшенными (1 с на шаг, 3 с на запуск).
- C30 — письмо, которое не читается ни в одном запуске, держит за собой все следующие; в журнале растёт счётчик запусков, алерта нет.
- C32 — ответ Telegram, который потерялся после того, как карточка дошла, бот от отказа не отличает: придёт вторая. Проверено, что она не приходит, если по первой уже решили.
- C33 — карточка, которую Telegram не берёт, видна только в журнале, алерта нет.
- C19, C28 — ответ на `/addmail` (тесты смотрят только вызов `send_key`), «ссылка не собралась» и «Юзер не найден» не проверены.
- C21, C24 — письмо `ext_`-пользователю из `_deliver_user_notice` не проверено: тесты уведомлений идут только по Telegram.
