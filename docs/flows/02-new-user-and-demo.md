# 02. Новый пользователь: от /start до ключа

Новый человек пишет боту /start. Нажатие на устройство на приветствии — это и
есть заявка на демо: устройство сохраняется сразу, и одобрение (автоматическое
или админа) сразу выдаёт ключ. Путь до ключа — два нажатия: устройство, потом
«📲 Подключить» на карточке (схема 03).

## Схема

```mermaid
flowchart TD
    S1["/start"] --> S2{"Статус?"}
    S2 -->|new| S3["Приветствие: «📱 Android · 🍎 iPhone · 💻 Компьютер»"]
    S2 -->|"есть ключ"| S4["Меню, схема 04"]
    S2 -->|"ждёт, отказ, бан"| S5["Статус заявки"]
    S3 --> S6["Нажатие устройства = заявка"]
    S3 -.->|"«📧 Я регистрировался через почту»"| S7["Почта, схема 12"]
    S6 --> S8{"Повтор за 60 с?"}
    S8 -->|да| S9["«Заявка уже принята»"]
    S8 -->|нет| S10{"Может подать заявку?"}
    S10 -->|нет| S11["Экран по статусу"]
    S10 -->|да| S12["Сохранить устройство<br/>new → pending_demo"]
    S12 --> S13{"Аккаунт похож на живой?"}
    S13 -->|нет| S14["«Заявка отправлена администратору»"]
    S14 --> S15["Заявка админам, схема 05"]
    S15 --> S16["Админ одобрил"]
    S13 -->|да| S17["pending_demo → platform_select"]
    S16 --> S17
    S17 --> S18{"Устройство известно?"}
    S18 -->|да| S19["platform_select → demo"]
    S18 -->|нет| S20["«На чём будешь пользоваться VPN?»"]
    S20 --> S21["Нажатие устройства"]
    S21 --> S19
    S19 --> S22["Выдача ключа и карточка, схема 03"]
    class S15,S16 ext
    classDef ext fill:#eef3ff,stroke:#7a8cc0
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| S1 | /start; deep-link `?start=sos`, `?start=buy`, `?start=app` уходят в свои ветки | `bot/handlers/commands.py` · `CommandHandler.handle_start` |
| S2 | Выбор экрана по статусу | `bot/handlers/commands.py` · `CommandHandler.handle_start` |
| S3 | Приветствие с рядом устройств и почтой; кнопки поддержки нет — в тексте «💬 Вопрос — просто напиши сюда» (любое сообщение — в поддержку, схема 08) | `bot/services/notifications.py` · `NotificationService.notify_welcome`; `bot/utils/keyboards.py` · `welcome_keyboard` |
| S4 | Держатель ключа видит меню | `bot/services/notifications.py` · `NotificationService.notify_main_menu` |
| S5 | Ждущему — что заявка ждёт, отказанному — сколько попыток, забаненному — бан | `bot/services/notifications.py` · `NotificationService.notify_pending`; `bot/services/notifications.py` · `NotificationService.notify_rejected_can_retry`; `bot/services/notifications.py` · `NotificationService.notify_banned` |
| S6 | `request_demo:<устройство>`; неизвестное устройство не сохраняется | `bot/handlers/callbacks/user.py` · `DemoRequestHandler.handle` |
| S7 | Вход по почте: код на адрес, подписка переходит сюда | `bot/handlers/callbacks/user.py` · `EmailLoginHandler.handle` |
| S8, S9 | Не чаще раза в 60 с с одного чата | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._check_rate_limit` |
| S10 | Подать можно из `new` и из `rejected`, пока есть попытки | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._can_request_demo` |
| S11 | Держателю ключа — меню, одобренному — вопрос об устройстве, забаненному и отказанному — их статус | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._notify_already_requested` |
| S12 | Устройство в `users.platform`, переход в `pending_demo` | `bot/handlers/callbacks/user.py` · `DemoRequestHandler.handle`; `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request` |
| S13 | Есть @username, фото или описание — автоодобрение | `bot/services/account_verification.py` · `AccountVerificationService.verify_account` |
| S14 | Сообщение пользователю | `bot/services/notifications.py` · `NotificationService.notify_pending` |
| S15, S16 | Карточка заявки в топике или дайджест; одобрение кнопкой или `/approve` | `bot/services/notifications.py` · `NotificationService.notify_new_request`; `bot/handlers/callbacks/admin.py` · `ApproveUserHandler.handle` |
| S17 | Переход в `platform_select` | `bot/core/state_machine.py` · `StateMachine.transition` |
| S18, S19 | Устройство известно — `demo` и выдача ключа | `bot/handlers/callbacks/user.py` · `proceed_after_approval`; `bot/handlers/callbacks/user.py` · `issue_key` |
| S20 | Иначе вопрос с рядом `platform:<устройство>` | `bot/services/notifications.py` · `NotificationService.notify_approved`; `bot/utils/keyboards.py` · `platform_keyboard` |
| S21 | Ответ сохраняет устройство, переводит в `demo` и выдаёт ключ | `bot/handlers/callbacks/user.py` · `PlatformSelectHandler._process_platform_selection` |
| S22 | Выдача ключа | `bot/handlers/callbacks/user.py` · `GetKeyHandler._process_key_request` |

## Как проверено

| Шаг | Тесты |
|---|---|
| S1, S2 | `tests/integration/test_start_app.py`; `tests/unit/test_user_journey_fixes.py::TestCommandsStartRejected` |
| S3 | `tests/integration/test_bot_flow.py::TestWelcome`; `tests/unit/test_notifications.py` |
| S6, S10–S12 | `tests/integration/test_bot_flow.py::TestDemoRequest` |
| S7 | `tests/integration/test_email_link.py::TestFlow` |
| S8, S9 | `tests/unit/test_security_fixes.py::TestDemoRateLimiting`; `tests/unit/test_rate_limit_cleanup.py` |
| S11 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_who_cannot_request_hears_where_they_stand`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_a_key_holder_on_an_old_demo_button_gets_the_menu` |
| S15, S16 | `tests/unit/test_admin_users_handlers.py::TestApproveUser`; `tests/integration/test_bot_flow.py::TestDemoRequest::test_manual_approval_sends_the_key_without_asking` |
| S17–S19 | `tests/integration/test_bot_flow.py::TestApprovalPath`; `tests/integration/test_full_flow.py::TestNewUserToKeyFlow` |
| S20, S21 | `tests/integration/test_bot_flow.py::TestDemoRequest::test_without_a_device_the_approval_asks_for_it`; `tests/integration/test_bot_flow.py::TestDevicePick` |

## Пробелы в тестах

- S13 — проверка аккаунта (`AccountVerificationService`) своих тестов не имеет: в тестах флоу её ответ подменён.
