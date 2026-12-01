# 01. Статусы пользователя

У каждого пользователя бота один статус (`users.status`). Переходы разрешает
только `StateMachine` по таблице `STATE_TRANSITIONS`: всё остальное она
отклоняет. Ключ есть у трёх статусов: `demo`, `paid`, `support_topic`.
Вопрос в поддержку статус не меняет (с 01.12 — любое сообщение боту, схема 08);
`support_topic` остался только у тикетов старой кнопкой.

## Схема

```mermaid
stateDiagram-v2
    [*] --> new: T1 первый /start
    new --> pending_demo: T2 заявка на демо
    pending_demo --> platform_select: T3 одобрено, авто или админом
    pending_demo --> rejected: T4 отказ
    rejected --> pending_demo: T6 повторная заявка
    platform_select --> demo: T7 устройство известно, ключ выдан
    demo --> paid: T8 оплата
    support_topic --> demo: T10 тикет закрыт
    support_topic --> paid: T10 тикет закрыт
    banned --> new: T12 разбан
    note right of new
        T13 сброс админом: в new из любого статуса
    end note
    note right of banned
        T5 бан админом: из любого статуса
    end note
    note left of support_topic
        T9 только тикеты старой кнопкой до 01.12
    end note
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| T1 | Первый /start создаёт пользователя со статусом `new` | `bot/handlers/commands.py` · `CommandHandler.handle_start` |
| T2 | Нажатие устройства на приветствии или «🔄 Повторить заявку» — заявка; схема 02 | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request` |
| T3 | Аккаунт похож на живой — автоодобрение; иначе одобряет админ (схема 05) | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._process_demo_request`; `bot/handlers/callbacks/admin.py` · `ApproveUserHandler.handle`; `bot/handlers/admin/users.py` · `AdminUsersMixin.approve_user` |
| T4 | Отказ админа; ключ, если был, отзывается | `bot/handlers/callbacks/admin.py` · `RejectUserHandler.handle`; `bot/handlers/admin/users.py` · `AdminUsersMixin.reject_user` |
| T5 | Бан: `/ban`, «🚫 Бан» под тикетом или в дашборде; ключ отзывается. Из любого статуса: с 01.12 написать в поддержку может и тот, кто не нажимал /start (до этого бан из new, rejected, platform_select и support_topic молча не ставился) | `bot/handlers/admin/users.py` · `AdminUsersMixin.ban_user`; `bot/handlers/callbacks/admin.py` · `BanFromTicketHandler.handle`; `bot/config/constants.py` · `STATE_TRANSITIONS` |
| T6 | Отклонённый подаёт снова, пока не кончились попытки (`MAX_REJECT_RETRIES`) | `bot/handlers/callbacks/user.py` · `DemoRequestHandler._can_request_demo` |
| T7 | Устройство пришло с заявкой — сразу; иначе после ответа на вопрос об устройстве | `bot/handlers/callbacks/user.py` · `proceed_after_approval`; `bot/handlers/callbacks/user.py` · `PlatformSelectHandler._process_platform_selection` |
| T8 | Оплата Stars, `/approve_payment` или кнопка в дашборде; схема 09 | `bot/services/billing.py` · `grant_paid_access` |
| T9 | До 01.12 кнопка «💬 Поддержка» ставила `support_topic`; теперь ни старая кнопка, ни сообщение статус не меняют (схема 08), переход в таблице остался | `bot/handlers/callbacks/user.py` · `SupportRequestHandler._open_support_ticket`; `bot/handlers/messages.py` · `MessageHandler.handle` |
| T10 | Тикет закрыт — статус возвращается к прежнему (`previous_state`); без темы — почасовая починка | `bot/handlers/forum.py` · `ForumHandler.handle_close_ticket`; `bot/core/state_machine.py` · `StateMachine.return_from_support`; `bot/services/notifications.py` · `NotificationService._repair_stuck_support_users_sync` |
| T12 | Разбан `/unban`: uuid и email стираются, статус `new` | `bot/handlers/admin/users.py` · `AdminUsersMixin.unban_user` |
| T13 | Сброс `/reset` или кнопкой «Сбросить» в карточке: статус `new` в обход таблицы (`set_state`) | `bot/handlers/admin/users.py` · `AdminUsersMixin.reset_user`; `bot/handlers/callbacks/admin.py` · `ResetApprovalHandler._reset_approval` |
| — | Таблица разрешённых переходов | `bot/config/constants.py` · `STATE_TRANSITIONS`; `bot/core/state_machine.py` · `StateMachine.can_transition` |

## Как проверено

| Шаг | Тесты |
|---|---|
| T1–T10, T12 | `tests/unit/test_state_machine.py::TestStateMachine`; `tests/unit/test_user_journey_fixes.py::TestStateMachinePreviousState` |
| T2, T3, T7 | `tests/integration/test_bot_flow.py::TestDemoRequest`; `tests/integration/test_bot_flow.py::TestApprovalPath`; `tests/integration/test_full_flow.py::TestNewUserToKeyFlow` |
| T6 | `tests/unit/test_user_journey_fixes.py::TestRejectedUserReapply` |
| T9, T10 | `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_old_button_only_says_write_here`; `tests/integration/test_bot_flow.py::TestSupportByMessage::test_closing_an_old_button_ticket_returns_the_status` |
| T5 | `tests/unit/test_admin_users_handlers.py::TestBanUser`; `tests/integration/test_bot_flow.py::TestSupportByMessage::test_the_ban_under_a_ticket_holds_for_anyone`; `tests/unit/test_state_machine.py::TestStateMachine::test_can_transition_invalid` |
| T13 | `tests/unit/test_admin_users_handlers.py::TestResetUser` |

## Пробелы в тестах

- T5 — бан из дашборда без своего теста; `/ban` и «🚫 Бан» под тикетом проверены.
- T12 — `/unban` без своего теста.
