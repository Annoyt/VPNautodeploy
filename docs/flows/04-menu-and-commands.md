# 04. Меню, трафик, старые кнопки, команды

Держатель ключа на /start видит меню: тариф, срок и трафик прямо в тексте,
две кнопки и RU-зону для платных. Кнопок «🆘 Не работает» и «💬 Поддержка» в боте
нет (владелец, 01.12): сигнал о сбое — кнопка SOS в NekoVPN, на остальных
устройствах `/sos`; вопрос — любое сообщение боту, об этом последняя строка меню. Трафик бот спрашивает у панели на exit не
дольше 3 секунд: обновления разбираются по одному, и медленная панель не должна
держать всех. Кнопка экрана, которого больше нет, отвечает «устарела» и
показывает экран по статусу.

## Схема

```mermaid
flowchart TD
    S1["/start, есть ключ"] --> S2["Чтение трафика с панели"]
    S2 --> S3{"Ответ за 3 с?"}
    S3 -->|да| S4["Тариф, срок, трафик"]
    S3 -->|нет| S5["Тариф и срок без трафика<br/>панель 60 с не спрашиваем"]
    S4 --> S6["Меню"]
    S5 --> S6
    S6 --> S7["«🔑 Мой ключ»: карточка, схема 03"]
    S6 --> S8["«💳 Купить» или «Продлить»: схема 09"]
    S6 --> S10["Сообщение боту — вопрос: схема 08"]
    S6 --> S11["«🇷🇺 RU-зона», только платным"]
    S12["/stats или старая «📊 Статистика»"] --> S13["Экран трафика на языке пользователя"]
    S14["Нажатие кнопки"] --> S15{"Есть обработчик?"}
    S15 -->|да| S16["Обработчик кнопки"]
    S15 -->|нет| S17{"Личный чат?"}
    S17 -->|нет| S18["Ничего"]
    S17 -->|да| S19["«⌛ Эта кнопка устарела»<br/>и экран по статусу"]
    S20["Меню команд: start, mykey, buy, sos, help"] --> S21["/help: все команды"]
    S20 --> S22["/sos: схема 07"]
    class S2 ext
    classDef ext fill:#eef3ff,stroke:#7a8cc0
```

## Шаги и код

| Шаг | Что происходит | Код |
|---|---|---|
| S1 | /start держателя ключа | `bot/handlers/commands.py` · `CommandHandler.handle_start` |
| S2, S3 | Панель в отдельном потоке, ждём не дольше `PANEL_WAIT_S` | `bot/services/user_status.py` · `read_traffic`; `bot/services/user_status.py` · `bot_xui` |
| S4 | Строка тарифа: демо с датой обновления (1-е число), платная подписка до даты, закончившаяся; у ключа без лимита в панели (total 0) — «без ограничения» | `bot/services/user_status.py` · `menu_status_lines`; `bot/services/user_status.py` · `next_demo_reset`; `bot/services/user_status.py` · `is_payer` |
| S5 | После таймаута панель пропускается `PANEL_SKIP_AFTER_TIMEOUT_S` | `bot/services/user_status.py` · `read_traffic` |
| S6 | Меню: «🔑 Мой ключ · 💳 Купить» («Продлить» у платных); последняя строка текста — «💬 Вопрос — просто напиши сюда.» | `bot/services/notifications.py` · `NotificationService.notify_main_menu` |
| S7 | «🔑 Мой ключ» | `bot/handlers/callbacks/user.py` · `GetKeyHandler.handle` |
| S8 | Тарифы в Stars | `bot/handlers/payments.py` · `PaymentHandler._show_plan_menu` |
| S10 | Любое сообщение боту в личке — вопрос в поддержку, статус не меняется | `bot/handlers/messages.py` · `MessageHandler.handle`; `bot/handlers/messages.py` · `MessageHandler.handle_support_message` |
| S11 | RU-зона | `bot/services/ru_exit.py` · `ru_zone_button_row`; `bot/handlers/callbacks/user.py` · `RuZoneHandler.handle` |
| S12, S13 | Экран трафика: использовано, получено, отправлено, правило учёта | `bot/handlers/callbacks/user.py` · `StatsRequestHandler._send_stats`; `bot/services/user_status.py` · `stats_text`; `bot/handlers/commands.py` · `CommandHandler.handle_stats` |
| S14–S16 | Разбор нажатий: первый подходящий обработчик | `bot/handlers/callbacks/handler.py` · `CallbackHandler.handle`; `bot/handlers/callbacks/dispatcher.py` · `CallbackDispatcher.dispatch` |
| S17–S19 | Старая кнопка в личке: меню, статус заявки, вопрос об устройстве или приветствие; забаненному ничего | `bot/handlers/callbacks/handler.py` · `CallbackHandler._stale_button` |
| S20 | Меню «/» в Telegram | `bot/core/bot.py` · `USER_COMMANDS`; `bot/core/bot.py` · `Bot.start` |
| S21 | /help | `bot/handlers/commands.py` · `CommandHandler.handle_help` |
| S22 | /sos: аварийная подписка, что работает сейчас, отчёт | `bot/handlers/commands.py` · `CommandHandler.handle_sos` |

## Как проверено

| Шаг | Тесты |
|---|---|
| S2–S6 | `tests/integration/test_bot_flow.py::TestMenu`; `tests/unit/test_wave_e_services_edge_cases.py` |
| S10 | `tests/integration/test_bot_flow.py::TestSupportByMessage` |
| S11 | `tests/integration/test_ru_exit.py::TestButtonPlacement`; `tests/integration/test_ru_exit.py::TestRuZoneHandler` |
| S12, S13 | `tests/unit/test_user_callbacks.py::TestStatsRequestHandler`; `tests/unit/test_idor_protection.py::TestStatsCallbackRealTraffic` |
| S14–S19 | `tests/integration/test_bot_flow.py::TestStaleButtons`; `tests/unit/test_dispatcher.py` |
| S22 | `tests/integration/test_sos_channels.py::TestSos` |
| S20, S21 | `tests/integration/test_bot_flow.py::TestCommands`; `tests/integration/test_sos_channels.py::TestShareAndRouting::test_help_and_menu_list_them`; `tests/integration/test_handlers.py::TestHandlerIntegration` |

## Пробелы в тестах

- Нет.
