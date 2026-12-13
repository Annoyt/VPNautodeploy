# 05. Заявки: сторона админа

Что видит админ, когда пользователь просит демо, и что делает каждая его кнопка и команда.
Начинает пользователь своей заявкой (его путь от /start — в схеме [02-new-user-and-demo.md](02-new-user-and-demo.md)) или таймер бота.
Заканчивается ключом или вопросом об устройстве у пользователя, отказом, сбросом или напоминанием.

## Схема: часть 1 — заявка и одобрение

```mermaid
flowchart TD
    A1["Заявка на демо: схема 02"]
    A2{"Аккаунт похож на живой?"}
    A3["Автоодобрение, админу только аудит"]
    A4["pending_demo, юзеру «⏳ Заявка отправлена»"]
    A5["Карточка «🆕 New Demo Request»"]
    A6{"Форум включён?"}
    A7["Telegram: топик заявок"]
    A8["Telegram: личка админа"]
    A9["Каждый час: сводка незакрытых заявок"]
    A10["/pending: список без кнопок"]
    A11["Кнопка одобрения нажата"]
    A12{"Ещё pending_demo?"}
    A13["Отметка «уже обработан»"]
    A14["Команда /approve"]
    A15{"Какой статус?"}
    A16["pending_demo → platform_select"]
    A17["Ничего не двигается, админу статус"]
    A18{"Устройство названо с заявкой?"}
    A19["demo и карточка ключа сразу"]
    A20["«✅ Ваша заявка одобрена!» и устройства"]
    A21["Админу «APPROVED» и «User Approved»"]
    A22["Дашборд: кнопка approve"]
    A23["Отказ: часть 2"]

    A1 --> A2
    A2 -->|да| A3
    A2 -->|нет| A4
    A3 --> A18
    A4 --> A5
    A5 --> A6
    A9 --> A6
    A6 -->|да| A7
    A6 -->|нет| A8
    A7 -->|«✅ Approve» или «✅ @user»| A11
    A8 -->|«✅ Approve» или «✅ @user»| A11
    A7 -->|«❌ Reject» или «❌»| A23
    A8 -->|«❌ Reject» или «❌»| A23
    A10 -.->|потом команда| A14
    A11 --> A12
    A12 -->|нет| A13
    A12 -->|да| A16
    A14 --> A15
    A15 -->|pending_demo| A16
    A15 -->|platform_select: в demo| A18
    A15 -->|другой| A17
    A16 --> A18
    A16 -->|после кнопки| A21
    A18 -->|да| A19
    A18 -->|нет| A20
    A20 -->|«📱 Android» и другие| A19
    A22 -->|из pending_demo| A18

    classDef ext fill:#eef3ff,stroke:#7a8cc0
    classDef timer fill:#fff5e0,stroke:#c9a14a
    class A7,A8 ext
    class A9 timer
```

## Схема: часть 2 — отказ и другие кнопки

```mermaid
flowchart TD
    B1["«❌ Reject» или «❌» в сводке"]
    B2{"Ещё pending_demo?"}
    B3["Отметка «уже обработан»"]
    B4["Ключ снят с панели"]
    B5["Статус rejected, отказов +1"]
    B6["Юзеру «❌ Заявка отклонена» и причина"]
    B7["Админу «REJECTED», карточка в «Отклонённые»"]
    B8["Команда /reject"]
    B9["Ключ снят, rejected, отказов +1"]
    B10["Дашборд: кнопка reject"]
    B11["Позже /start: «Осталось попыток: N»"]
    B12{"Попытки остались?"}
    B13["«🔄 Повторить заявку»: схема 02"]
    B14["Без кнопки, заявку не подать"]
    B15["Сброс одобрения"]
    B16{"rejected или banned?"}
    B17["«❌ Cannot reset…» админу"]
    B18["Клиент удалён, ключ и устройство стёрты"]
    B19["Статус new, юзеру «сброшено»"]
    B20["«🚫 Revoke» на старых сообщениях"]
    B21["Ключ снят, banned, юзеру «отклонена»"]
    B22["«👁 Profile» на старых сообщениях"]
    B23["Профиль в личку админа"]
    B24{"Статус pending_demo?"}
    B25["Ничего не меняется, админу статус"]

    B1 --> B2
    B2 -->|нет| B3
    B2 -->|да| B4
    B4 --> B5
    B5 --> B6
    B5 --> B7
    B8 --> B24
    B24 -->|да| B9
    B24 -->|нет| B25
    B9 --> B6
    B10 -->|rejected, отказов +1| B6
    B6 -.->|потом /start| B11
    B11 --> B12
    B12 -->|да| B13
    B12 -->|нет| B14
    B7 -->|«🔄 Reset Approval»| B15
    B15 --> B16
    B16 -->|нет| B17
    B16 -->|да| B18
    B18 --> B19
    B20 --> B21
    B22 --> B23
```

## Схема: часть 3 — напоминания и автоотказ

```mermaid
flowchart TD
    C1["Каждые 6 ч: напоминания"]
    C2["Дашборд: напомнить вручную"]
    C3{"Застрял, есть @username, старше 24 ч?"}
    C4["Пропустить"]
    C5{"Меньше 2 напоминаний, 72 ч тишины?"}
    C6{"Какой статус?"}
    C7["Текст и ряд устройств: это заявка"]
    C8["Текст и ряд устройств: ключ сразу"]
    C9["Запись в notification_log"]
    C10["Раз в сутки: автоотказ"]
    C11{"Автоотказ включён?"}
    C12["Ничего не происходит"]
    C13["Застрявшие дольше N дней: rejected"]

    C1 --> C3
    C3 -->|нет| C4
    C3 -->|да| C5
    C5 -->|нет| C4
    C5 -->|да| C6
    C2 -->|force, без лимитов| C6
    C6 -->|new| C7
    C6 -->|platform_select| C8
    C7 --> C9
    C8 --> C9
    C10 --> C11
    C11 -->|нет, по умолчанию| C12
    C11 -->|да| C13

    classDef timer fill:#fff5e0,stroke:#c9a14a
    class C1,C10 timer
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| A1 | Пользователь нажал устройство в приветствии (`request_demo:<платформа>`) или «🔄 Повторить заявку» (`request_demo`); его путь — в схеме 02. Из new или rejected он переходит в pending_demo, и запускается проверка аккаунта. | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request` |
| A2 | Проверка аккаунта: Telegram Premium (из `from` нажатия), @username и описание профиля (`getChat`), фото профиля. Хватает одного признака. Если `getChat` не ответил или упал — «не живой», даже с Premium. | `bot/services/account_verification.py` · `AccountVerificationService.verify_account` |
| A3 | Автоодобрение: pending_demo → platform_select и сразу шаг A18. Админу не приходит ничего, только строка `auto_approve_demo` в `admin_actions` (метод `notify_auto_approved` есть, но его никто не вызывает). | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request`; `bot/core/database.py` · `Database.log_admin_action` |
| A4 | Признаков нет: статус остаётся pending_demo, пользователю «⏳ Заявка отправлена администратору. Ожидайте подтверждения.» | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request`; `bot/services/notifications.py` · `NotificationService.notify_pending` |
| A5 | Админу карточка «🆕 New Demo Request»: имя и ID, кнопки «✅ Approve» (`approve:<chat_id>`) и «❌ Reject» (`reject:<chat_id>`). Отправляется один раз; потерянную карточку заменяет сводка A9. | `bot/services/notifications.py` · `NotificationService.notify_new_request` |
| A6 | Куда: при `FORUM_ENABLED` — в форум-группу, в топик `TOPIC_REQUESTS`; иначе в личку `SUPER_ADMIN_ID`. Сводка A9 выбирает так же (ей нужен ещё `FORUM_GROUP_ID`). | `bot/services/notifications.py` · `NotificationService.notify_new_request`; `bot/services/notifications.py` · `NotificationService._pending_digest_sync` |
| A7 | Telegram: топик заявок форум-группы. | `bot/services/notifications.py` · `NotificationService.notify_new_request` |
| A8 | Telegram: личка админа. Карточка уходит без `parse_mode`, поэтому теги `<b>` и `<code>` видны как текст. | `bot/services/notifications.py` · `NotificationService.notify_new_request` |
| A9 | Каждый час (задача `pending_digest`): все pending_demo одной карточкой «⏳ Незакрытые заявки на демо: N», до 20 строк, у каждой «✅ @user» (`approve:<id>:digest`) и «❌» (`reject:<id>:digest`). Повторяется, только если набор заявок изменился или прошли сутки (подпись в `pending_digest_sig`); пустой набор подпись сбрасывает. | `bot/services/notifications.py` · `NotificationService._pending_digest_sync`; `bot/services/notifications.py` · `build_pending_digest`; `bot/services/notifications.py` · `NotificationService.start_scheduler` |
| A10 | `/pending`: список pending_demo с ID, без кнопок, внизу подсказка `/approve @username` или `/reject @username`. | `bot/handlers/admin/users.py` · `AdminUsersMixin.show_pending` |
| A11 | Админ нажал «✅ Approve» на карточке или «✅ @user» в сводке. Нажатие не от `SUPER_ADMIN_ID` получает «❌ No permission.». | `bot/handlers/callbacks/admin.py` · `ApproveUserHandler.handle` |
| A12 | Действует только на pending_demo: повторное нажатие ничего не меняет у пользователя. | `bot/handlers/callbacks/admin.py` · `ApproveUserHandler._approve_user` |
| A13 | Карточка правится в «✅ APPROVED (already)», в сводке появляется строка «✅ @user — уже обработан (статус)». | `bot/handlers/callbacks/base.py` · `ForumMessageService.update_request_message`; `bot/handlers/callbacks/base.py` · `BaseCallbackHandler._refresh_digest` |
| A14 | `/approve @username` или `/approve <chat_id>` (только админ; при форуме — только в форум-группе). «✅ @x одобрен и активирован.» — только когда статус сдвинулся; иначе A17. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_user`; `bot/handlers/admin/base.py` · `AdminHandlerBase._resolve_target` |
| A15 | /approve смотрит на статус: pending_demo — обычное одобрение (A16); platform_select (одобрен, устройство не выбрано) — переход в demo и сразу A18; любой другой — A17. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_user` |
| A16 | pending_demo → platform_select. | `bot/core/state_machine.py` · `StateMachine.transition`; `bot/handlers/callbacks/admin.py` · `ApproveUserHandler._approve_user` |
| A17 | Ничего не двигается, пользователю ничего. Админу при demo, paid и support_topic — «ℹ️ @x уже одобрен (статус …).», при new, rejected и banned — «❌ @x не одобрен: статус …, заявки на рассмотрении нет.»; не удался сам переход — «❌ @x не одобрен: статус не сменился (…).». До 01.12 (§76) и админ, и пользователь слышали «одобрен», хотя переход отклонялся, а платный с тикетом (support_topic) уходил в demo. | `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_user`; `bot/handlers/admin/users.py` · `_not_approved_text` |
| A18 | Устройство уже сохранено (пришло с заявкой `request_demo:<p>`) — ключ сразу; иначе вопрос об устройстве. | `bot/handlers/callbacks/user.py` · `proceed_after_approval` |
| A19 | platform_select → demo, затем ключ: создаётся на панели 3x-ui (или возвращается старый) и приходит карточка ключа. | `bot/handlers/callbacks/user.py` · `issue_key`; `bot/handlers/callbacks/user.py` · `GetKeyHandler._process_key_request`; `bot/handlers/callbacks/user.py` · `PlatformSelectHandler._process_platform_selection` |
| A20 | «✅ Ваша заявка одобрена! На чём будешь пользоваться VPN? Ключ придёт сразу.» и ряд «📱 Android · 🍎 iPhone · 💻 Компьютер» (`platform:<p>`). Нажатие сохраняет устройство и ведёт в A19. | `bot/services/notifications.py` · `NotificationService.notify_approved`; `bot/utils/keyboards.py` · `platform_keyboard`; `bot/handlers/callbacks/user.py` · `PlatformSelectHandler._process_platform_selection` |
| A21 | После кнопки: карточка правится в «✅ APPROVED» без кнопок (в форуме — только в топике заявок), сводка перерисовывается с оставшимися и строкой «✅ @user — одобрен»; при форуме — «✅ User Approved» в `TOPIC_USERS`; подтверждение «✅ User <id> approved for DEMO.» — в тот же топик, а из топика заявок — в `TOPIC_USERS`. | `bot/handlers/callbacks/admin.py` · `ApproveUserHandler._update_forum`; `bot/handlers/callbacks/base.py` · `ForumMessageService.refresh_pending_digest`; `bot/services/notifications.py` · `NotificationService.notify_approved_admin_migration`; `bot/handlers/callbacks/admin.py` · `ApproveUserHandler._notify_admin` |
| A22 | Дашборд, действие approve: только pending_demo → platform_select (иначе ответ 400), затем как у кнопки: устройство пришло с заявкой — ключ сразу, нет — вопрос об устройстве (`proceed_after_approval` в рабочем потоке). Сервер без бота (голый тестовый) шлёт только вопрос. | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/core/web_server.py` · `WebAppServer._execute_action_side_effects` |
| A23 | «❌ Reject» на карточке и «❌» в сводке — часть 2, шаг B1. | `bot/handlers/callbacks/admin.py` · `RejectUserHandler.handle` |
| B1 | Админ нажал «❌ Reject» или «❌» в сводке; не админ получает «❌ No permission.». | `bot/handlers/callbacks/admin.py` · `RejectUserHandler.handle` |
| B2 | Действует только на pending_demo. | `bot/handlers/callbacks/admin.py` · `RejectUserHandler._reject_user` |
| B3 | Карточка правится в «❌ REJECTED (already)», в сводке — строка «❌ @user — уже обработан (статус)». | `bot/handlers/callbacks/base.py` · `ForumMessageService.update_request_message`; `bot/handlers/callbacks/base.py` · `BaseCallbackHandler._refresh_digest` |
| B4 | Ключ отзывается (клиент панели и резервной DE-ноды, uuid и почта панели стёрты). | `bot/services/user_lifecycle.py` · `revoke_user_key`; `bot/handlers/callbacks/admin.py` · `RejectUserHandler._reject_user` |
| B5 | pending_demo → rejected, затем `reject_count` + 1 на строке, перечитанной после перехода. До 01.12 (§76) сохранялся объект, прочитанный до перехода: статус откатывался в pending_demo, и заявка оставалась в `/pending` и в сводке, хотя пользователю сказано «отклонена». | `bot/handlers/callbacks/admin.py` · `RejectUserHandler._reject_user`; `bot/core/repositories/user.py` · `UserRepository.save` |
| B6 | Пользователю «❌ Заявка отклонена. Причина: …» на его языке. Причина одна у кнопки, `/reject` и дашборда: «Отсутствует username в Telegram» (нет @username) или «Заявка отклонена», по-английски «No Telegram username» или «Request declined». До 01.12 (§76) `/reject` ставил на место причины код языка («Причина: ru», всегда по-русски). | `bot/services/notifications.py` · `NotificationService.notify_rejected`; `bot/services/admin_notifications.py` · `reject_reason` |
| B7 | Карточка правится в «❌ REJECTED» (сводка — строка «❌ @user — отклонён»); при форуме — карточка «❌ Request Rejected» в `TOPIC_REJECTED` с кнопкой «🔄 Reset Approval»; подтверждение «❌ User <id> rejected.» (из топика заявок — в `TOPIC_REJECTED`). | `bot/handlers/callbacks/admin.py` · `RejectUserHandler._update_forum`; `bot/handlers/callbacks/admin.py` · `RejectUserHandler._send_rejected_topic_card`; `bot/services/admin_notifications.py` · `build_rejected_user_keyboard`; `bot/handlers/callbacks/admin.py` · `RejectUserHandler._notify_admin` |
| B8 | `/reject @username` или `/reject <chat_id>`. | `bot/handlers/admin/users.py` · `AdminUsersMixin.reject_user` |
| B9 | Как у кнопки: pending_demo → rejected, затем на перечитанной строке ключ отзывается и `reject_count` + 1, причина — B6. Админу «❌ @x отклонён.». Не удался сам переход — ничего не меняется, админу «❌ @x не отклонён: статус не сменился.». | `bot/handlers/admin/users.py` · `AdminUsersMixin.reject_user`; `bot/services/user_lifecycle.py` · `revoke_user_key` |
| B10 | Дашборд, действие reject: из pending_demo → rejected, затем строка перечитывается, `reject_count` + 1, ключ отзывается, причина та же, что у кнопки (B6). Статус не откатывается. Другие статусы — ответ 400, кроме уже rejected: переход в тот же статус таблица пропускает, и повтор снова считает отказ и снова пишет пользователю (у отклонённых кнопки нет — только двойное нажатие или старая строка). | `bot/core/web_server.py` · `WebAppServer.handle_user_action`; `bot/core/web_server.py` · `WebAppServer._execute_action_side_effects`; `bot/services/admin_notifications.py` · `reject_reason` |
| B11 | /start отклонённого: «❌ Заявка отклонена. Осталось попыток: N», N = `MAX_REJECT_RETRIES` (10) − `reject_count`. | `bot/handlers/commands.py` · `CommandHandler.handle_start`; `bot/services/notifications.py` · `NotificationService.notify_rejected_can_retry` |
| B12 | Кнопка повтора есть, пока N > 0. | `bot/services/notifications.py` · `NotificationService.notify_rejected_can_retry` |
| B13 | «🔄 Повторить заявку» (`request_demo`) — новая заявка без устройства (схема 02, после одобрения — A20). Ряд устройств из приветствия тоже подаёт заявку, пока попытки есть. | `bot/services/notifications.py` · `NotificationService.notify_rejected_can_retry`; `bot/handlers/callbacks/user.py` · `DemoRequestHandler._can_request_demo` |
| B14 | Попыток нет: сообщение без кнопки, а кнопки заявки отвечают им же. | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._notify_already_requested`; `bot/services/notifications.py` · `NotificationService.notify_rejected_can_retry` |
| B15 | «🔄 Reset Approval» (`reset_approval:<id>`) на карточке в «Отклонённых» — единственное место, где эта кнопка рисуется. | `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler.handle` |
| B16 | Сбрасываются только rejected и banned, в обход таблицы переходов (`set_state`), как `/reset` и сброс в дашборде. До 01.12 (§76) кнопка шла через `transition`, а таблица пускает в new только из banned: у отклонённых, где кнопка рисуется, сброс не работал. | `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._reset_approval`; `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler.RESETTABLE_STATUSES`; `bot/core/state_machine.py` · `StateMachine.set_state` |
| B17 | Другой статус (второе нажатие — уже new; карточка старая, а пользователь снова подал заявку, одобрен или платит): «❌ Cannot reset user <id>: invalid state transition from <статус>» в тот же чат и топик, ничего не меняется. Тот же ответ, если не удалась сама смена статуса: тоже ничего не меняется. | `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._send_transition_error` |
| B18 | Клиент удаляется с панели; uuid, почта панели и устройство стираются, `reject_count` = 0 — после смены статуса, на перечитанной строке: строка записывается целиком. | `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._remove_from_xui`; `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._clear_user_data` |
| B19 | Статус new. Пользователю «⚠️ Ваше одобрение было сброшено. Вы можете подать новую заявку через /start», админу «🔄 Approval reset for user …». До 01.12 (§76) данные стирались после перехода на строке, прочитанной до него, и статус снова становился banned. | `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._notify_user_reset`; `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._notify_admin`; `bot/core/state_machine.py` · `StateMachine.set_state` |
| B20 | «🚫 Revoke» (`revoke:<id>`) есть только на старых сообщениях: собирающая её клавиатура нигде не вызывается. | `bot/handlers/callbacks/admin.py` · `RevokeUserHandler.handle`; `bot/services/admin_notifications.py` · `build_approved_user_keyboard` |
| B21 | Ключ отзывается, переход в banned (из любого статуса с 01.12; до этого из platform_select и support_topic отказ был молча). Пользователю «❌ Заявка отклонена. Причина: Access revoked by administrator», админу «🚫 User <id> access revoked.». | `bot/handlers/callbacks/admin.py` · `RevokeUserHandler._revoke_user`; `bot/services/user_lifecycle.py` · `revoke_user_key` |
| B22 | «👁 Profile» (`profile:<id>`) тоже только на старых сообщениях. | `bot/handlers/callbacks/admin.py` · `AdminProfileHandler.handle`; `bot/services/admin_notifications.py` · `build_admin_request_keyboard` |
| B23 | «👤 Профиль пользователя»: имя, ID, статус, платформа, язык, дата — в личку админа, даже если кнопка нажата в форуме. | `bot/handlers/callbacks/admin.py` · `AdminProfileHandler._show_profile` |
| B24 | /reject отклоняет только заявку: статус pending_demo. | `bot/handlers/admin/users.py` · `AdminUsersMixin.reject_user` |
| B25 | Другой статус: ключ не трогается, статус и `reject_count` не меняются, пользователю ничего. Админу «❌ @x не отклонён: статус …, заявки на рассмотрении нет.», одобренному (platform_select, demo, paid, support_topic) — ещё «Закрыть доступ — /ban.». До 01.12 (§76) ключ отзывался у любого статуса, даже у платного, а статус молча оставался. | `bot/handlers/admin/users.py` · `AdminUsersMixin.reject_user` |
| C1 | Задача `remind_stuck` раз в `reminder_interval_hours` (6; читается при старте бота). | `bot/services/notifications.py` · `NotificationService._remind_stuck_sync`; `bot/services/notifications.py` · `NotificationService.start_scheduler` |
| C2 | Дашборд, `POST /api/admin/reminders/send`: всей когорте new или platform_select (с @username) или одному пользователю; `force` по умолчанию включён и снимает лимиты C5. | `bot/core/web_server.py` · `WebAppServer.handle_admin_reminders_send`; `bot/services/notifications.py` · `NotificationService.send_reminders_to_cohort`; `bot/services/notifications.py` · `NotificationService.send_reminder_to_chat` |
| C3 | Статус new или platform_select, @username не пустой, аккаунт старше `reminder_min_age_hours` (24). Без @username напоминаний нет. | `bot/services/notifications.py` · `NotificationService._remind_stuck_sync` |
| C4 | Пользователь пропускается. | `bot/services/notifications.py` · `NotificationService._send_one_reminder` |
| C5 | По `notification_log` своего вида: отправлено меньше `reminder_max_per_user` (2) и ни одного за `reminder_repeat_after_hours` (72). Числа и тексты правятся с дашборда (`app_settings`). | `bot/services/notifications.py` · `NotificationService._send_one_reminder`; `bot/services/notifications.py` · `NotificationService.REMINDER_DEFAULTS` |
| C6 | Вид напоминания по статусу. | `bot/services/notifications.py` · `NotificationService._send_one_reminder` |
| C7 | Текст `reminder_text_new_*` и клавиатура приветствия: ряд устройств — это заявка, ниже «📧 Я регистрировался через почту». Текст по умолчанию: «Выбери ниже, на чём будешь пользоваться VPN, — это и есть заявка… Если что-то непонятно — просто напиши сюда, поможем.» Текст, сохранённый в настройках дашборда, остаётся прежним. | `bot/services/notifications.py` · `NotificationService._send_reminder_new`; `bot/utils/keyboards.py` · `welcome_keyboard` |
| C8 | Текст `reminder_text_platform_*` и ряд устройств `platform:<p>`: нажатие сразу даёт ключ (A19). | `bot/services/notifications.py` · `NotificationService._send_reminder_platform`; `bot/utils/keyboards.py` · `platform_keyboard` |
| C9 | Отправленное напоминание записывается (`reminder_new` или `reminder_platform_select`). | `bot/core/database.py` · `Database.mark_notified` |
| C10 | Задача `cleanup_abandoned` раз в сутки. | `bot/services/notifications.py` · `NotificationService._cleanup_abandoned_sync` |
| C11 | Включено, если `reminder_delete_after_days` > 0; по умолчанию 0. | `bot/services/notifications.py` · `NotificationService._cleanup_abandoned_sync` |
| C12 | Выключено: никого не трогает. | `bot/services/notifications.py` · `NotificationService._cleanup_abandoned_sync` |
| C13 | new и platform_select с @username старше N дней: `previous_state` = статус, статус rejected, `reject_count` + 1, аудит `cleanup_abandoned` от `auto`. Пользователю ничего не пишут; его /start покажет B11. | `bot/services/notifications.py` · `NotificationService._cleanup_abandoned_sync`; `bot/core/database.py` · `Database.log_admin_action` |

## Как проверено

| Шаг | Тесты |
|---|---|
| A1 | `tests/integration/test_bot_flow.py::TestDemoRequest` |
| A2 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_auto_approved_with_a_device_gets_the_key`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking` |
| A3 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_auto_approved_with_a_device_gets_the_key`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_without_a_device_the_approval_asks_for_it` |
| A4 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_pending` |
| A5 | `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_request_callback_format` |
| A6 | `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_request_forum_mode`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_request_pm_mode` |
| A7 | `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_request_forum_mode`; `tests/unit/test_notifications_helpers.py::TestPendingDigest::test_digest_sent_with_buttons` |
| A8 | `tests/unit/test_notifications.py::TestNotificationService::test_notify_new_request_pm_mode` |
| A9 | `tests/unit/test_notifications_helpers.py::TestPendingDigest`; `tests/unit/test_pending_digest_refresh.py::TestBuildPendingDigest` |
| A10 | `tests/unit/test_admin_users_handlers.py::TestAdminUsersEdgeCases::test_show_pending_with_users`; `tests/unit/test_admin_users_handlers.py::TestAdminUsersEdgeCases::test_show_pending_empty_list` |
| A11 | `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_non_admin_click_is_denied`; `tests/unit/test_security.py::TestAuthorization::test_callback_approve_requires_admin`; `tests/unit/test_callbacks_commands_utils_wave_d.py::TestAdminCallbackHandlersEdgeCases::test_approve_user_missing_target_id` |
| A12 | `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_already_processed_leaves_trace_without_transition` |
| A13 | `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_already_processed_leaves_trace_without_transition` |
| A14 | `tests/unit/test_admin_users_handlers.py::TestApproveUser`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking`; `tests/integration/test_admin_request_handlers.py::TestApproveCommand` |
| A15 | `tests/unit/test_admin_users_handlers.py::TestApproveUser::test_approve_from_pending_demo_success`; `tests/unit/test_admin_users_handlers.py::TestApproveUser::test_approve_from_platform_select_goes_to_demo`; `tests/unit/test_admin_users_handlers.py::TestApproveUser::test_approve_from_other_state_moves_nothing` |
| A16 | `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_digest_is_rerendered_not_wiped`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking` |
| A17 | `tests/integration/test_admin_request_handlers.py::TestApproveCommand::test_no_request_no_message_to_the_user`; `tests/integration/test_admin_request_handlers.py::TestApproveCommand::test_a_payer_with_a_ticket_stays_a_payer`; `tests/unit/test_admin_users_handlers.py::TestApproveUser::test_approve_from_other_state_moves_nothing`; `tests/unit/test_admin_users_handlers.py::TestApproveUser::test_a_move_that_fails_is_said` |
| A18 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_without_a_device_the_approval_asks_for_it` |
| A19 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_auto_approved_with_a_device_gets_the_key`; `tests/integration/test_bot_flow.py::TestDevicePick::test_after_the_approval_the_tap_issues_the_key`; `tests/unit/test_get_key_handler_phase1.py::TestSendKeyValidation::test_sends_subscription_url` |
| A20 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_without_a_device_the_approval_asks_for_it`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_approved` |
| A21 | `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_plain_approve_still_stamps_single_card`; `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_history_lines_accumulate_across_clicks`; `tests/unit/test_pending_digest_refresh.py::TestApproveFromDigest::test_last_pending_click_shows_all_clear` |
| A22 | `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_approve_pending_demo`; `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_approve_with_the_device_issues_the_key` |
| A23 | `tests/unit/test_pending_digest_refresh.py::TestRejectFromDigest` |
| B1 | `tests/unit/test_pending_digest_refresh.py::TestRejectFromDigest`; `tests/unit/test_security.py::TestAuthorization::test_callback_reject_requires_admin`; `tests/unit/test_callbacks_commands_utils_wave_d.py::TestAdminCallbackHandlersEdgeCases::test_reject_user_not_found` |
| B2 | — |
| B3 | — |
| B4 | `tests/unit/test_pending_digest_refresh.py::TestRejectFromDigest::test_digest_is_rerendered_with_reject_trace`; `tests/integration/test_admin_request_handlers.py::TestRejectButton::test_the_request_stays_rejected` |
| B5 | `tests/integration/test_admin_request_handlers.py::TestRejectButton::test_the_request_stays_rejected` |
| B6 | `tests/unit/test_notifications.py::TestNotificationService::test_notify_rejected`; `tests/unit/test_notifications.py::TestNotificationService::test_notify_rejected_no_reason`; `tests/integration/test_admin_request_handlers.py::TestRejectButton::test_the_reason_is_in_the_users_language`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand::test_the_reason_not_the_language_code`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand::test_an_english_user_reads_english` |
| B7 | `tests/unit/test_pending_digest_refresh.py::TestRejectFromDigest`; `tests/unit/test_notifications_helpers.py::TestAdminNotificationKeyboards::test_build_rejected_user_keyboard` |
| B8 | `tests/unit/test_admin_users_handlers.py::TestRejectUser`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand` |
| B9 | `tests/unit/test_admin_users_handlers.py::TestRejectUser::test_reject_revokes_key_and_transitions_state`; `tests/unit/test_admin_users_handlers.py::TestRejectUser::test_reject_sends_admin_confirmation`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand::test_the_rejection_counts`; `tests/unit/test_admin_users_handlers.py::TestRejectUser::test_a_move_that_fails_changes_nothing` |
| B10 | `tests/integration/test_web_actions_integration.py::TestUserActionsRealDb::test_reject_persists_status_and_count`; `tests/integration/test_admin_request_handlers.py::TestDashboard::test_the_reject_reason_is_the_buttons`; `tests/integration/test_admin_request_handlers.py::TestDashboard::test_the_reject_takes_the_key` |
| B11 | `tests/unit/test_user_journey_fixes.py::TestCommandsStartRejected::test_start_rejected_user` |
| B12 | `tests/unit/test_user_journey_fixes.py::TestNotificationsNewMethods::test_notify_rejected_can_retry_shows_remaining`; `tests/unit/test_user_journey_fixes.py::TestNotificationsNewMethods::test_notify_rejected_can_retry_no_retries_left` |
| B13 | `tests/unit/test_user_journey_fixes.py::TestRejectedUserReapply::test_rejected_user_can_request_demo` |
| B14 | `tests/unit/test_user_journey_fixes.py::TestRejectedUserReapply::test_rejected_user_rate_limited`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_who_cannot_request_hears_where_they_stand` |
| B15 | `tests/integration/test_admin_request_handlers.py::TestResetApproval` |
| B16 | `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_rejected_user_is_reset`; `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_banned_user_is_reset_for_real` |
| B17 | `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_an_old_card_never_wipes_a_working_user`; `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_reset_whose_move_fails_changes_nothing` |
| B18 | `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_rejected_user_is_reset` |
| B19 | `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_rejected_user_is_reset`; `tests/integration/test_admin_request_handlers.py::TestResetApproval::test_a_banned_user_is_reset_for_real` |
| B20 | `tests/unit/test_security.py::TestAuthorization::test_callback_revoke_requires_admin`; `tests/unit/test_callbacks_commands_utils_wave_d.py::TestAdminCallbackHandlersEdgeCases::test_revoke_user_missing_target_id` |
| B21 | — |
| B22 | — |
| B23 | — |
| B24 | `tests/unit/test_admin_users_handlers.py::TestRejectUser::test_reject_without_a_request_touches_nothing`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand::test_a_payer_keeps_the_key` |
| B25 | `tests/unit/test_admin_users_handlers.py::TestRejectUser::test_reject_without_a_request_touches_nothing`; `tests/integration/test_admin_request_handlers.py::TestRejectCommand::test_a_payer_keeps_the_key` |
| C1 | — |
| C2 | — |
| C3 | — |
| C4 | — |
| C5 | — |
| C6 | — |
| C7 | `tests/integration/test_bot_flow.py::TestWelcome::test_the_reminders_use_the_same_rows` |
| C8 | `tests/integration/test_bot_flow.py::TestWelcome::test_the_reminders_use_the_same_rows` |
| C9 | — |
| C10 | — |
| C11 | — |
| C12 | — |
| C13 | — |

## Пробелы в тестах

- A2 — сами признаки (Premium, @username, описание, фото, сбой `getChat`) не проверены: в тестах проверка аккаунта подменена готовым ответом.
- A8 — сводка в личку без форума не проверена, и ни один тест не замечает, что карточка в личке уходит без `parse_mode`.
- A13 — отметка «APPROVED (already)» на одиночной карточке не проверена, только строка в сводке.
- B2, B3 — повторное «❌» по уже обработанной заявке не проверено.
- B21 — сам отзыв по «🚫 Revoke» не проверен, только отказ не-админу и пустой id (B20).
- B22, B23 — «👁 Profile» не проверена.
- C1–C6, C9 — отбор, лимиты и запись напоминаний, ручная отправка с дашборда не проверены; проверены только клавиатуры (C7, C8).
- C10–C13 — автоотказ не проверен.
