# 08. Поддержка

Кнопки «💬 Поддержка» нет (владелец, 01.12): любое сообщение боту в личке — вопрос в поддержку. Первое открывает тему в форуме админов (без форума — личка SUPER_ADMIN), следующие пересылаются туда же. Статус пользователя не меняется: плательщик остаётся плательщиком.
Админ отвечает в теме, бот доставляет ответ в личку. Кончается кнопкой «🔒 Закрыть», командой /close или кнопкой «🚫 Бан». Статус `support_topic` остался только у тех, кто открыл тикет старой кнопкой до 01.12 (часть 3).

## Схема: часть 1

Сообщение боту и тикет.

```mermaid
flowchart TD
    A1["Сообщение боту, не команда"] --> A2{"Служебное сообщение?"}
    A2 -->|да| A3["Ничего: ни ответа, ни записи"]
    A2 -->|нет| A4{"Запись пользователя есть?"}
    A4 -->|"нет: личка, не админ"| A5["Запись создаётся, статус new"]
    A4 -->|"нет: группа или админ"| A12
    A4 -->|да| A6{"Ответ на запрос почты, кода, сайта?"}
    A5 --> A6
    A6 -->|да| A7["Почта и сайт — свои потоки"]
    A6 -->|нет| A8{"Админ отвечает на пересланное?"}
    A8 -->|да| A9["Ответ пользователю: B11"]
    A8 -->|нет| A10{"Статус support_topic?"}
    A10 -->|"да: тикет старой кнопкой"| A15
    A10 -->|нет| A11{"Группа или чат админа?"}
    A11 -->|да| A12["«🤖 Я не понимаю это сообщение»"]
    A11 -->|нет| A13{"Статус banned?"}
    A13 -->|да| A14["«🚫 Аккаунт заблокирован»"]
    A13 -->|нет| A15{"Тема тикета уже есть?"}
    A15 -->|нет| A16{"Форум включён?"}
    A16 -->|да| A17["Тема «🎫 …», пост с кнопками"]
    A17 --> A18{"Тема создалась?"}
    A18 -->|нет| A19["Тишина, следующее сообщение — заново"]
    A18 -->|да| A20["«✉️ Передали в поддержку»"]
    A16 -->|нет| A21["Личка SUPER_ADMIN, карта сообщений"]
    A21 --> A20
    A20 --> A22["Запись в ticket_messages"]
    A15 -->|да| A22
    A22 -->|"следующие сообщения; вложение первого"| A23["Переслать в тему или админу"]
    A23 --> A24{"Пересылка не прошла?"}
    A24 -->|да| A25["Новая тема, пересылка снова"]
    A26["Старая кнопка «💬 Поддержка»"] --> A27{"В кнопке чужой chat_id?"}
    A27 -->|да| A28["«❌ You can only access…»"]
    A27 -->|нет| A29["«💬 Просто напиши сюда свой вопрос»"]
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class A17 ext
```

## Схема: часть 2

Ответы админа, закрытие и бан.

```mermaid
flowchart TD
    B1["Сообщение в теме форума"] --> B2{"Это /close?"}
    B2 -->|да| B26{"Пишет админ?"}
    B26 -->|да| B14
    B26 -->|нет| B27["«❌ Закрыть тикет могут только админы чата.»"]
    B2 -->|нет| B3["Запись в ticket_messages как admin"]
    B3 --> B4{"Пишет админ?"}
    B4 -->|нет| B5["Никуда не пересылается"]
    B4 -->|да| B6{"Тема — тикет пользователя?"}
    B6 -->|да| B7["«💬 Support Reply» в личку"]
    B7 -->|"не дошло"| B8["«⚠️ Не доставлено» в теме"]
    B6 -->|"нет: общая «Поддержка»"| B9{"«@id текст» или ответ на отчёт?"}
    B9 -->|нет| B5
    B9 -->|да| B10["Доставка, в теме «✅» или «⚠️»"]
    B11["Без форума: ответ на пересланное"] --> B12["«💬 Support Reply», «✅ Reply sent»"]
    B13["«🔒 Закрыть» под первым постом"] -->|"админ форума"| B14{"Тема — текущий тикет пользователя?"}
    B13 -->|"не админ форума"| B25["«❌ No permission.» в личку"]
    B14 -->|нет| B15["Закрыть только эту тему"]
    B14 -->|да| B16["Лог и вложения в «Решённые»"]
    B16 --> B17["«✅ Вопрос закрыт»"]
    B17 --> B18{"Статус support_topic?"}
    B18 -->|"да: старая кнопка"| B20["Прежний статус, запись перечитана"]
    B18 -->|нет| B19["Тема «✅ …» закрыта, отвязана"]
    B20 --> B19
    B21["«🚫 Бан» под первым постом"] -->|SUPER_ADMIN_ID| B22["Ключ снят с панели"]
    B21 -->|"другой, админ чата тоже"| B25
    B22 --> B23["Статус banned — из любого статуса"]
    B23 --> B24["«🚫 Аккаунт заблокирован», аудит"]
    B24 --> B14
    classDef ext fill:#eef3ff,stroke:#7a8cc0
    class B22 ext
```

## Схема: часть 3

Статус `support_topic` (тикеты старой кнопкой до 01.12): выходы из него и уборка.

```mermaid
flowchart TD
    C1["Статус support_topic: тикет старой кнопкой"] -->|"оплата во время тикета"| C3["Статус paid, тема та же"]
    C1 -->|"сообщение, темы нет"| C4["Новая тема — часть 1"]
    C1 -->|"темы нет: нажал и не писал"| C5["Каждый час: починка статусов"]
    C6["/repair_stuck в форуме"] --> C7
    C5 --> C7{"Прежний статус demo или paid?"}
    C7 -->|да| C8["Вернуть прежний статус"]
    C7 -->|нет| C9{"Есть ключ (email панели)?"}
    C9 -->|да| C10["Статус demo — даже у плательщика"]
    C9 -->|нет| C11["Статус new"]
    C12["Раз в сутки: старые ticket_messages"] --> C13["Удалить старше 30 дней"]
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class C5,C12 timer
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Текст или вложение, не команда; сообщения тем форума сюда не попадают (их берёт B1). | `bot/handlers/messages.py` · `MessageHandler.can_handle`; `bot/handlers/messages.py` · `MessageHandler.handle` |
| A2, A3 | Служебное сообщение (разрешение писать, закреп, вход в группу): ни текста, ни вложения — ни ответа, ни записи пользователя, ни тикета. В группе на такое раньше приходило «🤖 Я не понимаю». | `bot/handlers/messages.py` · `MessageHandler.CONTENT_KEYS`; `bot/handlers/messages.py` · `MessageHandler.handle` |
| A4, A5 | Записи нет: в личке не у админа она создаётся (статус `new`) — спросить можно и без /start. В группе и у админа без записи — A12. | `bot/handlers/messages.py` · `MessageHandler.handle`; `bot/handlers/base.py` · `BaseHandler._get_or_create_user` |
| A6 | Бот недавно спросил почту (10 мин), код из письма (16 мин) или адрес сайта (10 мин) — сообщение уходит туда при любом статусе. | `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_email`; `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_code`; `bot/handlers/messages.py` · `MessageHandler._maybe_handle_pending_site` |
| A7 | Привязка почты кодом (§68) и «🌐 Не открывается сайт» (файл 07, часть 3). | `bot/handlers/messages.py` · `MessageHandler.send_email_code`; `bot/handlers/callbacks/rule_lists.py` · `SiteReportFlow.consume_pending` |
| A8, A9 | Админ ответил (reply) на пересланное ему сообщение — ответ пользователю (B11). | `bot/handlers/messages.py` · `MessageHandler.handle_admin_reply` |
| A10 | Статус `support_topic` — тикет открыт старой кнопкой до 01.12 (часть 3): сообщение идёт в поддержку, как раньше. | `bot/handlers/messages.py` · `MessageHandler.handle` |
| A11, A12 | Группа (не личка) или админ в своём чате — не тикет: «🤖 Я не понимаю это сообщение. Команды — /help.» | `bot/handlers/messages.py` · `MessageHandler.handle`; `bot/handlers/messages.py` · `MessageHandler.handle_regular_message` |
| A13, A14 | Забаненному — «🚫 Аккаунт заблокирован. Обратитесь к администратору.», тикета нет. | `bot/services/notifications.py` · `NotificationService.notify_banned` |
| A15 | Тема есть, если `users.support_topic_id` не пуст (без форума там `-1`). Статус не меняется. | `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| A16 | FORUM_ENABLED. | `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| A17 | В FORUM_GROUP_ID создаётся тема «🎫 <кто> · <первая строка, до 60 знаков>»; первый пост «🆘 Support Request» со словами сообщения (экранированы для HTML: «<» больше не роняет пост) и кнопками «🔒 Закрыть» (`close_ticket:<тема>`), «📞 PM» (ссылка на пользователя), «🚫 Бан» (`ban_from_ticket:<chat_id>:<тема>`). | `bot/services/notifications.py` · `NotificationService.notify_new_support_ticket` |
| A18, A19 | Тема не создалась: пользователю ничего не приходит, сообщение не записано; следующее сообщение снова попробует создать тему. | `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| A20 | Номер темы пишется в `support_topic_id`; пользователю «✉️ Передали в поддержку — ответим здесь, в этом чате.» (en — «✉️ Sent to support…»). | `bot/handlers/messages.py` · `MessageHandler._ticket_opened_text`; `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| A21 | Без форума: `support_topic_id = -1`, обращение уходит личным сообщением SUPER_ADMIN; пара «сообщение у админа → пользователь» пишется в карту сообщений для ответа (B11). | `bot/handlers/messages.py` · `MessageHandler.handle_support_message`; `bot/services/notifications.py` · `NotificationService.notify_new_support_ticket` |
| A22 | Текст, признак и id вложения, id сообщения — в `ticket_messages` по номеру темы; из них собирается лог при закрытии (B16). | `bot/handlers/base.py` · `BaseHandler._log_ticket_message`; `bot/core/repositories/ticket.py` · `TicketRepository.log_ticket_message` |
| A23 | forwardMessage в тему (без форума — SUPER_ADMIN с записью в карту сообщений). Слова первого сообщения уже в посте темы; само оно пересылается, только если это не текст (фото, файл, голос) — иначе вложение терялось. | `bot/services/notifications.py` · `NotificationService.forward_to_support`; `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| A24 | Пересылка вернула ошибку или пустой ответ (тему удалили, у бота нет прав). | `bot/services/notifications.py` · `NotificationService.forward_to_support` |
| A25 | `support_topic_id` очищается, создаётся новая тема (текст сообщения — в первом посте), её номер сохраняется, пересылка повторяется один раз. | `bot/services/notifications.py` · `NotificationService.forward_to_support`; `bot/services/notifications.py` · `NotificationService.notify_new_support_ticket` |
| A26 | Кнопка `support` осталась только на сообщениях до 01.12 (меню, приветствие, «🆘 Не работает»); её старая форма — `support:<chat_id>`. | `bot/handlers/callbacks/user.py` · `SupportRequestHandler.handle` |
| A27, A28 | Для `support:<id>` id должен совпасть с нажавшим (пустой id — свой чат); иначе «❌ You can only access your own support chat.» и «IDOR attempt» в журнале. | `bot/handlers/callbacks/user.py` · `SupportRequestHandler.handle` |
| A29 | «💬 Просто напиши сюда свой вопрос — ответим в этом чате.»; статус не меняется (до 01.12 кнопка ставила `support_topic`). | `bot/handlers/callbacks/user.py` · `SupportRequestHandler._open_support_ticket` |
| B1 | Сообщение в теме группы FORUM_GROUP_ID; обработчик есть только при FORUM_ENABLED. | `bot/handlers/forum.py` · `ForumHandler.can_handle`; `bot/handlers/forum.py` · `ForumHandler.handle` |
| B2 | Первое слово /close — закрытие, если пишет админ форума (B26). До 01.12 (§76) кто пишет, не проверялось: закрыть тикет мог любой участник группы. | `bot/handlers/forum.py` · `ForumHandler.handle` |
| B3 | Любое сообщение темы пишется в `ticket_messages` с `sender_type` admin. | `bot/handlers/base.py` · `BaseHandler._log_ticket_message` |
| B4 | Админ: SUPER_ADMIN_ID, анонимный админ группы (`sender_chat` — сама группа) или админ чата по getChatMember. | `bot/handlers/forum.py` · `ForumHandler._is_forum_admin` |
| B5 | Ничего не отправляется. | `bot/handlers/forum.py` · `ForumHandler.handle` |
| B6 | Пользователь, у которого `support_topic_id` — эта тема. | `bot/handlers/forum.py` · `ForumHandler._get_user_by_topic` |
| B7 | Текст — «💬 Support Reply:» и текст; фото, документ, голос, видео — заголовок и copyMessage с подписью. Стикер и прочее молча не пересылаются. | `bot/handlers/forum.py` · `ForumHandler._deliver_reply`; `bot/handlers/forum.py` · `ForumHandler._forward_reply_to_user`; `bot/handlers/forum.py` · `ForumHandler._copy_media_to_user` |
| B8 | «⚠️ Не доставлено пользователю <id> — возможно, бот заблокирован.» | `bot/handlers/forum.py` · `ForumHandler._notify_topic` |
| B9 | Тема без пользователя — общая «Поддержка», куда приходят жалобы и SOS (файл 07). Адрес: «@chat_id текст», «@username текст» или ответ свайпом на сообщение, где есть «(chat_id)» или голый «@<5+ цифр>» (не обязательно ботово). Остальное — разговор, не пересылается. | `bot/handlers/forum.py` · `ForumHandler._resolve_directed_reply` |
| B10 | Пользователю — «💬 Support Reply» без адреса; в теме — «✅ Доставлено пользователю <id> через бота», «⚠️ Не нашёл пользователя @… в базе бота» или «⚠️ Не доставлено…». | `bot/handlers/forum.py` · `ForumHandler._deliver_reply`; `bot/handlers/forum.py` · `ForumHandler._notify_topic` |
| B11 | Без форума: админ в личке отвечает (reply) на пересланное ему сообщение; пользователь находится по карте сообщений. Срабатывает, только если у админа есть запись в users и сообщение не служебное (A2). | `bot/handlers/messages.py` · `MessageHandler.handle_admin_reply` |
| B12 | Пользователю «💬 Support Reply:» и текст, админу «✅ Reply sent to user.»; не нашёлся — «❌ Could not find the original user…». Только текст: на фото пользователю уходит пустое «💬 Support Reply:», а админу — «✅ Reply sent to user.» | `bot/handlers/messages.py` · `MessageHandler.handle_admin_reply` |
| B13 | Кнопка `close_ticket:<тема>`: нажать может админ форума — SUPER_ADMIN_ID или администратор группы FORUM_GROUP_ID по getChatMember, как у ответов (B4). Спрашивается всегда группа форума, где бы ни нажали кнопку: копия поста в чужом чате ничего не закроет. До 01.12 (§76) — только SUPER_ADMIN_ID (решение владельца 01.12: «Закрыть» — всем админам, «Бан» — только главному). | `bot/handlers/callbacks/admin.py` · `CloseTicketHandler.handle`; `bot/handlers/base.py` · `BaseHandler._is_admin` |
| B14 | Пользователь ищется по `support_topic_id` = этой теме. Поэтому старую тему того, у кого уже новый тикет, не находит никто (B15), и ветка «у него сейчас другая тема» на базе репозитория не наступает. | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B15 | Нет пользователя — «❌ Не нашёл пользователя для этого топика…», тема закрывается. Ветка «⚠️ У <id> сейчас активный тикет в топике N» в коде есть, но поиск B14 до неё не доводит (её тест подменяет поиск). | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B16 | «🔒 Закрываю тикет…»; лог «📄 Ticket Log: #T<тема>» из `ticket_messages` (слова экранированы для HTML) — в TOPIC_SOLVED (нет его — в TOPIC_SUPPORT), вложения копируются туда же с подписью `#ticket_<тема>`. | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B17 | «✅ Вопрос закрыт. Если появится новый — просто напиши сюда.» (ru или en). | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B18 | Статус `support_topic` бывает только у тикетов старой кнопкой. | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B19 | Тема переименована в «✅ <кто>» и закрыта; `support_topic_id` очищен. | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket` |
| B20 | Прежний статус, если он demo или paid; иначе demo при ключе (email панели) и new без него; отклонённый переход ставится без проверки. Запись перечитывается, и очистка B19 его не откатывает (до 01.12 откатывала: `save()` пишет и `status`, AGENTS.md §5, — и статус возвращала только почасовая починка C5). | `bot/core/state_machine.py` · `StateMachine.return_from_support`; `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket`; `bot/core/repositories/user.py` · `SAVE_COLUMNS` |
| B21 | Кнопка `ban_from_ticket:<chat_id>:<тема>`: только SUPER_ADMIN_ID; пользователь не найден — «❌ User … not found.» в теме. | `bot/handlers/callbacks/admin.py` · `BanFromTicketHandler.handle` |
| B22 | Клиент удаляется из панели 3x-ui на exit и с резервной ноды DE, uuid и email в базе очищаются. | `bot/services/user_lifecycle.py` · `revoke_user_key` |
| B23 | Переход в banned разрешён из любого статуса (с 01.12: написать в поддержку может и тот, кто не нажимал /start). | `bot/core/state_machine.py` · `StateMachine.transition`; `bot/config/constants.py` · `STATE_TRANSITIONS` |
| B24 | Пользователю «🚫 Аккаунт заблокирован. Обратитесь к администратору.», в admin_actions — `webapp_ban_from_ticket`, в теме «🚫 <кто> забанен. Закрываю тикет.», дальше — закрытие (B14). | `bot/services/notifications.py` · `NotificationService.notify_banned`; `bot/handlers/callbacks/admin.py` · `BanFromTicketHandler.handle` |
| B25 | «🔒 Закрыть» нажал не админ форума или «🚫 Бан» — не SUPER_ADMIN_ID (админ чата тоже): «❌ No permission.» ему в личку. | `bot/handlers/callbacks/admin.py` · `CloseTicketHandler.handle`; `bot/handlers/callbacks/admin.py` · `BanFromTicketHandler.handle` |
| B26 | Та же проверка, что у ответа (B4): SUPER_ADMIN_ID, анонимный админ группы (`sender_chat` — сама группа) или админ чата по getChatMember. | `bot/handlers/forum.py` · `ForumHandler._is_forum_admin` |
| B27 | Тикет не закрывается, в той же теме «❌ Закрыть тикет могут только админы чата.»; сама команда в `ticket_messages` не пишется. | `bot/handlers/forum.py` · `ForumHandler.handle`; `bot/handlers/forum.py` · `ForumHandler._notify_topic` |
| C1 | Статус `support_topic` остался у тех, кто открыл тикет старой кнопкой до 01.12; новых не бывает. Выйти по таблице переходов можно в demo, paid или banned. Пока он стоит, каскад протоколов в /sub платный для любого `support_topic` (и демо-пользователя), а плательщиком в меню и RU-зоне считается только тот, у кого есть дата оплаты или прежний статус paid. | `bot/config/constants.py` · `UserState`; `bot/config/constants.py` · `STATE_TRANSITIONS`; `bot/handlers/callbacks/user.py` · `MyKeyAnswerHandler.get_cascade_order`; `bot/services/user_status.py` · `is_payer` |
| C3 | Оплата во время тикета: `support_topic` → paid. Тема остаётся, сообщения идут в неё же (A15). | `bot/services/billing.py` · `grant_paid_access` |
| C4 | Сообщение при `support_topic` без темы открывает новый тикет: A10 → A15 → A16. | `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| C5 | Раз в час (первый проход — через час после старта): все `support_topic` с пустым `support_topic_id` — нажавшие старую кнопку и не написавшие. | `bot/services/notifications.py` · `NotificationService._repair_stuck_support_users_sync`; `bot/services/notifications.py` · `NotificationService.start_scheduler` |
| C6 | /repair_stuck в форуме: тот же проход сразу, ответ «🩹 Восстановлено: N юзеров» с числами до и после. | `bot/handlers/admin/ops.py` · `AdminOpsMixin.repair_stuck_support` |
| C7 | `previous_state` — demo или paid? | `bot/services/notifications.py` · `NotificationService._repair_stuck_support_users_sync` |
| C8 | Прежний статус ставится без проверки переходов. | `bot/core/state_machine.py` · `StateMachine.set_state` |
| C9 | Есть ли `users.email` (идентификатор клиента в панели: ключ выдан)? | `bot/services/notifications.py` · `NotificationService._repair_stuck_support_users_sync` |
| C10 | Статус demo — даже у плательщика с датой оплаты. | `bot/core/state_machine.py` · `StateMachine.set_state` |
| C11 | Статус new. | `bot/core/state_machine.py` · `StateMachine.set_state` |
| C12 | Раз в 24 часа от старта бота (комментарий обещает 04:00 — такого расписания нет). | `bot/services/notifications.py` · `NotificationService._cleanup_old_tickets_sync`; `bot/services/notifications.py` · `NotificationService.start_scheduler` |
| C13 | Строки `ticket_messages` старше 30 дней удаляются; логи закрытых тикетов остаются в «Решённых». | `bot/core/repositories/ticket.py` · `TicketRepository.cleanup_old_messages` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/integration/test_handlers.py::TestHandlerIntegration::test_message_handler_can_handle` |
| A2, A3 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_a_service_message_opens_nothing` |
| A4, A5 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_someone_who_never_pressed_start` |
| A6 | `tests/unit/test_pending_email.py::TestPendingEmail::test_valid_email_gets_a_code_not_saved_yet`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_message_is_queued_and_carded`; `tests/integration/test_rule_lists_bot.py::TestSiteReport::test_expired_prompt_passes_through` |
| A7 | `tests/unit/test_pending_email.py::TestPendingEmail`; `tests/integration/test_rule_lists_bot.py::TestSiteReport` |
| A8, A9 | `tests/integration/test_full_flow.py::TestSupportTicketFlow::test_admin_reply_forwarded_to_user`; `tests/integration/test_handlers.py::TestHandlerIntegration::test_admin_pm_reply_forwarding` |
| A10 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_closing_an_old_button_ticket_returns_the_status` |
| A11, A12 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_an_admins_chat_and_a_group_open_nothing` |
| A13, A14 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_a_banned_user_gets_the_ban_notice` |
| A15–A17, A20 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_a_message_opens_a_ticket_and_the_status_stays`; `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_words_are_escaped_in_the_post`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_support_ticket_forum_mode` |
| A21 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_without_the_forum_the_admin_gets_it`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_support_ticket_pm_mode`; `tests/unit/test_wave_e_services_edge_cases.py::TestNotificationServiceEdgeCases::test_notify_new_support_ticket_no_forum` |
| A22 | `tests/unit/test_repositories_ticket.py::TestTicketRepository::test_log_ticket_message` |
| A23 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_next_message_joins_the_same_ticket`; `tests/integration/test_bot_flow.py::TestSupportByMessage::test_a_photo_first_is_forwarded_too`; `tests/unit/test_notifications.py::TestNotificationService::test_forward_to_support_with_topic`; `tests/unit/test_notifications.py::TestNotificationService::test_forward_to_support_no_topic` |
| A26–A28 | `tests/unit/test_idor_protection.py::TestIDORProtection::test_support_blocks_other_user`; `tests/unit/test_idor_protection.py::TestIDORProtection::test_support_allows_own_support`; `tests/unit/test_idor_protection.py::TestIDORLogging::test_support_logs_idor_attempt`; `tests/unit/test_callbacks_commands_utils_wave_d.py::TestUserCallbackHandlersEdgeCases::test_support_request_handler_empty_target_fallback`; `tests/integration/test_handlers.py::TestHandlerIntegration::test_callback_support_routes` |
| A29 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_old_button_only_says_write_here`; `tests/integration/test_full_flow.py::TestSupportTicketFlow::test_user_opens_support_ticket` |
| B1 | `tests/unit/test_forum_reply_forwarding.py::TestCanHandle` |
| B2 | `tests/unit/test_forum_reply_forwarding.py::TestTicketLogging::test_close_command_routes_to_close_ticket`; `tests/unit/test_forum_reply_forwarding.py::TestTicketLogging::test_close_command_is_case_insensitive_and_not_logged`; `tests/unit/test_forum_empty_text_fix.py::TestForumEmptyTextFix::test_handle_forum_message_close_command`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_close_command_from_an_admin` |
| B3 | `tests/unit/test_forum_reply_forwarding.py::TestTicketLogging::test_topic_message_is_logged` |
| B4 | `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_super_admin_text_reply_reaches_client`; `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_anonymous_admin_reply_reaches_client`; `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_chat_admin_reply_reaches_client`; `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_sender_chat_of_foreign_channel_is_not_admin` |
| B5 | `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_plain_member_reply_is_not_forwarded`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_plain_chatter_stays_silent` |
| B6 | `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_no_user_for_topic_sends_nothing` |
| B7 | `tests/unit/test_forum_reply_forwarding.py::TestReplyForwarding::test_sticker_like_message_sends_nothing`; `tests/unit/test_forum_reply_forwarding.py::TestMediaForwarding`; `tests/unit/test_forum_reply_forwarding.py::TestSendFailures` |
| B8 | `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_ticket_topic_failed_delivery_gets_warning_ack` |
| B9 | `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_at_chat_id_reaches_client_with_ack`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_at_username_reaches_client`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_swipe_reply_to_failure_report_reaches_client`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_swipe_reply_bare_at_id_without_parens_resolves` |
| B10 | `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_unknown_address_gets_warning_ack`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_failed_delivery_gets_warning_ack`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_empty_directed_body_gets_warning`; `tests/unit/test_forum_reply_forwarding.py::TestDirectedRepliesInSharedTopic::test_directed_photo_caption_is_copied_without_prefix` |
| B11 | `tests/integration/test_full_flow.py::TestSupportTicketFlow::test_admin_reply_forwarded_to_user`; `tests/integration/test_handlers.py::TestHandlerIntegration::test_admin_pm_reply_forwarding` |
| B12 | `tests/integration/test_full_flow.py::TestSupportTicketFlow::test_admin_reply_forwarded_to_user`; `tests/integration/test_handlers.py::TestHandlerIntegration::test_admin_pm_reply_forwarding` |
| B13 | `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_a_chat_admin_closes_with_the_button`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_the_super_admin_closes_as_before`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_an_admin_of_another_chat_cannot` |
| B14 | `tests/unit/test_forum_close_ticket.py::TestGuards` |
| B15 | `tests/unit/test_forum_close_ticket.py::TestGuards::test_unknown_topic_says_so_and_closes_topic`; `tests/unit/test_forum_close_ticket.py::TestGuards::test_stale_topic_closes_only_this_one` |
| B16 | `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_ack_then_log_to_solved_topic`; `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_history_text_is_escaped`; `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_media_copied_into_solved_archive`; `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_solved_topic_falls_back_to_support`; `tests/unit/test_forum_close_ticket.py::TestResilience` |
| B17 | `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_user_notified_in_russian`; `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_user_notified_in_english` |
| B18 | `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_support_state_returns_via_state_machine`; `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_other_state_skips_state_machine` |
| B19 | `tests/unit/test_forum_close_ticket.py::TestHappyPath::test_topic_renamed_closed_and_binding_cleared`; `tests/unit/test_forum_close_ticket.py::TestResilience::test_rename_failure_still_closes_and_saves`; `tests/unit/test_forum_close_ticket.py::TestResilience::test_close_failure_still_clears_binding` |
| B20 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_closing_an_old_button_ticket_returns_the_status`; `tests/unit/test_user_journey_fixes.py::TestStateMachinePreviousState::test_return_from_support_to_demo`; `tests/unit/test_user_journey_fixes.py::TestStateMachinePreviousState::test_return_from_support_to_paid`; `tests/unit/test_user_journey_fixes.py::TestStateMachinePreviousState::test_return_from_support_not_in_support` |
| B21, B23, B24 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_ban_under_a_ticket_holds_for_anyone`; `tests/unit/test_state_machine.py::TestStateMachine::test_can_transition_invalid`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_the_ban_stays_with_the_super_admin` |
| B22 | `tests/unit/test_fallback_node.py::TestRevokeIntegration::test_revoke_user_key_removes_fallback_client` |
| B25 | `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_a_member_of_the_group_cannot`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_the_ban_stays_with_the_super_admin` |
| B26 | `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_close_command_from_an_admin`; `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_close_command_from_a_member_closes_nothing` |
| B27 | `tests/integration/test_admin_request_handlers.py::TestTicketClose::test_close_command_from_a_member_closes_nothing` |
| C1 | `tests/unit/test_state_machine.py::TestStateMachine::test_can_transition_valid`; `tests/unit/test_web_server.py::TestHy2AuthPaidTier::test_support_topic_allowed`; `tests/integration/test_ru_exit.py::TestEligibility::test_rule`; `tests/integration/test_demo_tiers.py::TestPlanHeader::test_the_plan` |
| C6 | `tests/unit/test_admin_ops.py::TestRepairStuckSupport`; `tests/unit/test_admin_ops_comprehensive.py::TestRepairStuckSupport` |
| C8 | `tests/unit/test_state_machine.py::TestStateMachine::test_set_state` |

## Пробелы в тестах

- A18–A19 — тема не создалась: тишина и новая попытка на следующем сообщении.
- A24–A25 — восстановление пропавшей темы в `forward_to_support`.
- B14, B15 — поиск пользователя по старой теме на настоящей базе: тест ветки «другая тема» подменяет поиск.
- B21 — «❌ User … not found.» в теме.
- B22 под тикетом — снятие ключа проверено отдельно (`revoke_user_key`), в тесте бана ключа нет.
- B24 — тексты бана в теме и строка аудита `webapp_ban_from_ticket`: тест бана проверяет статус, отвязку темы и ответ на следующее сообщение.
- C1 — платный каскад /sub для `support_topic`: тест hy2 проверяет вход, а не каскад.
- C3–C5, C7, C9–C13 — оплата во время тикета, новая тема у нажавшего старую кнопку и не писавшего, сама почасовая починка на базе (тесты /repair_stuck подменяют её моком), суточная чистка `ticket_messages`.
