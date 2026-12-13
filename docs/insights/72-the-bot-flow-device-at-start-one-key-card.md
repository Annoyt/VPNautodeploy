# §72. The bot's flow: the device at /start, one key card, the plan in the menu (2026-12-01)

- **Why.** The review of 2026-11-25 (`docs/FLOW_REVIEW_2026-11.md`, the ui-board `bot-flow`) found:
  - four taps to a key, and the platform asked twice;
  - up to 10 buttons on the key card, three different messages for one subscription;
  - the traffic screen in English for everyone;
  - «/support» named in texts, with no such command.

  The owner: «по доске как есть». Two sessions built it in parallel; on 2026-12-01 the owner asked to compare them and assemble one («сравни собери»), and this is the result.
- **Measured on 2026-11-25** (read-only, the owner's OK): 88 key holders. 11 fetched the profile in seven days, 7 of them in NekoVPN. Clients other than Clash: 3–5 people (Hiddify, Karing, INCY).

## The flow now

- **/start for a new user.** The welcome's device row is the demo request: `request_demo:<platform>` (`bot/utils/keyboards.py`).
  - The platform is stored with the request.
  - An approval (automatic, the admin's button or `/approve`) moves PENDING_DEMO → PLATFORM_SELECT → DEMO and issues the key (`proceed_after_approval`, `issue_key` in `bot/handlers/callbacks/user.py`).
  - A plain `request_demo` (old messages, «🔄 Повторить заявку») asks for the device after the approval; the tap issues the key (`PlatformSelectHandler`). There is no «🔑 Получить ключ» step.
- **The key card** (`build_key_delivery_message`) is one for «🔑 Мой ключ», `/mykey`, `/sub`, the first issuance and a device switch.
  - One app per device, all on the Clash profile (`connect_steps`): Android — NekoVPN; iPhone — Clash Mi (§69); anything else — FlClash.
  - One button for every device, «📲 Подключить», as on the board (`neko_client.connect_button_row`): `/open/<token>` on Android (§38), where NekoVPN adds the subscription itself; `/app/<token>` elsewhere, the section with that app's own «Добавить подписку» link.
  - Then «✉️ Ключ на почту · 📱 Другое устройство», and «🇷🇺 RU-зона» for a payer, last.
  - A demo card on Android leads with NekoVPN's allowance («Демо: 10 ГБ в месяц в NekoVPN, в других приложениях — 5 ГБ», `demo_terms(android=True)`); elsewhere the other allowance leads, with where the bigger one is.
  - NekoVPN testers no longer get a card of their own: `/start app` opens NekoVPN for any key holder.
- **«📱 Другое устройство»** (`setplat`) asks for the device; `setplat:<platform>` stores it and sends the card again. Old `setplat:<platform>` buttons keep working.
- **«✉️ Ключ на почту» without an address** asks for it: `arm_email_prompt(chat_id, 'key')`, the code (§68), then the letter (`EmailKeyHandler.send_letter`).
- **The menu** (`notify_main_menu`):
  - the text: the plan, its date and the traffic (`bot/services/user_status.py`); a demo's line says when it renews (the 1st, the scheduler's `CronTrigger(day=1)`);
  - the buttons: «🔑 Мой ключ · 💳 Купить» («Продлить» for a payer), and «🇷🇺 RU-зона» for a payer, last;
  - the last line of the text: «💬 Вопрос — просто напиши сюда.»
  - No «📊 Статистика» button. That screen stays behind old buttons and `/stats`, now in the user's language.
- **The panel read** for the menu and the traffic screen runs on a worker thread and is waited for at most `PANEL_WAIT_S` (3 s): updates are handled one at a time. After a timeout the panel is skipped for 60 s.
- **No «🆘 Не работает» in Telegram** (the owner, 2026-12-01, after the board: «кнопка не работает в телеграм не нужна она нужна только в клиенте»). The report belongs to the client: the NekoVPN app's SOS button (§41); everyone else has /sos, which stays in the «/» menu and is the app's last resort (`?start=sos`). The menu and the key card lost the button.
- **The old «🆘 Не работает» buttons** in earlier messages still open the picker (`MyKeyAnswerHandler`):
  - «🚫 Ничего не грузится»: the failure report as before (the heatmap's `nothing_loads`, the operator ping with its facts) and, in a private chat, the /sos text instead of the self-help (`SosService.send_answer`: the emergency profile, what works now; no second report). A repeat inside the 10 minutes gets the links again, nothing logged;
  - «🌐 Не открывается сайт»: the rule-list prompt (the old «📝 Другой сайт»);
  - «🏦 Банк, Госуслуги, VK»: a report, and why these go directly.

  The picker says «Или просто опиши сообщением»; its «💬 Написать в поддержку» is gone. Old category buttons still work.
- **No «💬 Поддержка»: any message is a question** (the owner, 2026-12-01: «Да, убрать» to «Убрать и «💬 Поддержка», чтобы любое сообщение боту шло в поддержку?»). `MessageHandler.handle` in `bot/handlers/messages.py`:
  - in a private chat, a message that answers no prompt (an address, a code, a site) opens a ticket, or joins the open one: the topic in the forum (without a forum, the admin's private chat), «✉️ Передали в поддержку — ответим здесь, в этом чате.»;
  - the status does not change: a payer stays a payer. Until now the button set `support_topic`, and that status stays only on tickets opened before; the old button only says «💬 Просто напиши сюда свой вопрос»;
  - someone who never pressed /start gets a user row (status `new`) and a ticket;
  - not a ticket: a group, an admin's own chat («🤖 Я не понимаю…»), a banned user (the ban notice), a service message (nothing);
  - the first message of a ticket: its words go into the topic's first post, escaped for HTML (a «<» made Telegram refuse the post, and the message was lost); a photo, file or voice is forwarded too (it was lost before);
  - closing a ticket of the old button returns the status, and the save after it no longer writes `support_topic` back (only the hourly repair returned it before);
  - an admin's ban holds from any status (`STATE_TRANSITIONS`): a user who never pressed /start can write now, and the ban under their ticket must hold;
  - the welcome, `/help`, the reminders, the self-help after a report and the close message say «просто напиши сюда» instead of naming the button.
- **Commands in the «/» menu:** start, mykey, buy, sos, help.
  - `/sub`, `/stats`, `/kit`, `/share` and `/setemail` work and are listed in `/help`.
  - `/raw` no longer issues raw keys: a note, then the card.
- **Stale buttons.** A callback no handler knows (`try_alt:*`, `full`) in a private chat gets «⌛ Эта кнопка устарела» and the screen that fits the user now:
  - a key holder: the menu;
  - waiting for approval: that the request waits;
  - approved without a device: the device row;
  - anyone else: the welcome; a banned user: nothing.

  In a group: nothing. A handler that failed is not a stale button.

## The process diagrams

`docs/flows/` draws every process of the bot (01–12): the steps, the code of each step, the tests of each step and the steps no test covers. A flow change starts as a change of its diagram; the owner looks at the diagram, then the code follows in the same PR (`docs/flows/README.md`, «Как менять флоу»). `tests/unit/test_flow_docs.py` keeps the references true.

## Texts

- **The key letter:** the key is the Clash profile, with NekoVPN (the `/app/<token>` page), FlClash and Clash Mi.
- **The `/app` page** offers no Hiddify.
- **The SOS answer** names NekoVPN's «Обновить подписку»; its download row is gone. `SosService.send_answer` is the answer alone; `handle_sos` sends it, then records and reports.

## Removed

- `TryAltProtocolHandler` and the alt-protocol messages, `FullVersionHandler`;
- `bot/services/user_notifications.py`;
- `notify_platform_selected`, `notify_key_generated`, `notify_alt_protocol`;
- `PLATFORM_INSTRUCTIONS` and `VPNService.get_instructions`, `generate_vmess_xhttp_link`;
- the shadowed first `EmailPromptHandler`;
- every `MESSAGES` key but the welcome;
- `client_choice_text`, `client_download_row`, `HIDDIFY_DOWNLOAD_URL`;
- `neko_client.open_button_row` and `clash_mi_button_row` (the labels stay: `/start app`, the release message and the iPhone message use them).

## Kept until the users of other clients move

- `/sub` without `format` still serves sing-box JSON (installed Hiddify and Karing copies).
- `?format=links` and `?format=xray`.
- The SOS's Hiddify emergency link and the kit's `.json`.

The plan for the move is in `docs/FLOW_REVIEW_2026-11.md`.

## Tests

- `tests/integration/test_bot_flow.py` (real sqlite).
- `test_clash_profile.py`, `test_ios_clash_mi.py`.
- `test_email_link.py`: the key letter after the code, also after a spent code and «Отправить ещё раз».
- `TestSupportByMessage` in `test_bot_flow.py`: the ticket from a message, the next message, without /start, a photo first, escaping, without the forum, banned, a group and an admin, a service message, the old button, the ban, the close.
- `tests/unit/test_flow_docs.py`: the process diagrams in `docs/flows` against the code (every code and test reference exists, the tables and the diagram name the same steps).
- Eight mutants killed: a stale button's private-chat gate and its banned case, the panel's skip window, the key after the approval, «Ничего не грузится»'s /sos answer, «Подключить» on Android, the Android demo line, the letter after the code.
- Thirteen more for support: the group and admin gates, the row for someone without /start, the service message, the photo forward, the ban notice, the ticket itself, both escapes, the status after the close, the old button's status, the purpose after a spent code, the ban from `new`.
