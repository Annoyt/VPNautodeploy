# §92. A mail request's card goes until Telegram takes it (2026-12-26)

Found by reading the code next to §89 and reproduced on the stand. Prod was not read: whether a request lost its card there, and how many are open, is not known.

## What was lost

- A letter that asks for a key becomes a row in `email_requests` (`pending`) and a card with «✅ Выдать» / «❌ Отклонить» in the requests topic. The poller wrote the row and then sent the card, once.
- `TelegramClient.send_message` raises nothing when Telegram does not take a message: after three tries it logs `Failed to send message` and returns None. `_notify_admin` did not look.
- Entry cannot reach Telegram itself: the bot goes through a proxy on exit or on DE (§24), and has been without both, for ten hours on 2026-11-19 (§64) and for 37 minutes on 11-25 (§70). A letter read at such a time left an open request nobody saw. The place in the mailbox was past the letter, and every later letter from the address fell under the one-open-request rule.
- Nothing else shows such a request. The hourly digest was made after seven demo requests had sat unseen the same way in May–June 2026, and it lists `pending_demo` users only. The dashboard does not read `email_requests`.

On the stand: three letters from one person, Telegram back before the third. One open request, the place past all three letters, no card.

## Now

- **The row remembers its card.** `email_requests.card_at` is when Telegram took it, NULL until then. `_ensure_table` adds the column to an old table.
- **Every run of the job ends with the cards** of the open requests that have none (`_send_cards`), its own and those of the runs before it. The mailbox is closed by then, and what it did does not matter: a mailbox that does not answer holds no card back. What is left to send is in the database, so a restart loses nothing.
- **A run still ends before the next is due:**
  - ten cards a run (`CARDS_PER_RUN`): Telegram takes 20 messages a minute from a bot into one group, and the alerts go to the same one;
  - no card is begun 20 s after the first (`CARDS_S`). One that Telegram does not answer for takes up to a minute: three tries, 10 s to connect and 10 s to read each. So with Telegram silent a run tries one card and no more.
- **A card Telegram never takes holds nobody up:** the ones tried fewer times go first.
- **The card is written when it is sent.** What «Выдать» does is said as of that moment (§76). A request older than ten minutes says since when: «🕓 Заявка ждёт с 03.12 04:05 UTC.»
- **The log:** `mail_intake: 2 request card(s) did not go (14, 15); the next run sends them again` and `mail_intake: card of request 14 went, waiting since 03.12 04:05 UTC`.

## When a request still gets two cards

- **It was open before this change.** Such a row has no mark, and whether its card went is not known. Each gets a card after the deploy, ten a run, with its date. `SELECT COUNT(*) FROM email_requests WHERE status = 'pending'` says how many there will be.
- **Telegram took the card and its answer was lost**, or the bot was stopped between the answer and the mark. To the bot that card did not go.

Both cards carry the buttons of one request: the first press decides, the next one gets «Уже обработано». A request decided meanwhile gets no card. A database that takes no writes does not repeat a card either: the process remembers the ones that went (`_carded`).

## The same hole elsewhere, not mended here

- **SOS reports** (`SosService._post_report`): `/sos`, the app's button, SOS by mail (§33, §41). An SOS letter run on 2026-12-26 with the bot's own client and no way to Telegram: the report is gone for good.
  - `/sos` comes through Telegram, so it rarely meets an outage. The app's SOS and a letter come past it, and an outage of ours is just when people send them.
  - The person does get the letter with the emergency subscription: it goes by mail.
  - What is left for the admins is the row in `user_failure_reports`. The dashboard's Signals tab shows who, when and their network, but not that it was a letter, its subject, or whether the reply went.
  - When the mail relay refuses the reply too, the person gets nothing, and a second letter within the hour is dropped by the once-an-hour rule. The admins would have read it in the report («⚠️ не ушёл (SMTP)»); without it, it is in the bot's log only.
- **The hourly digest of `pending_demo` requests** (`_pending_digest_sync`) is marked as sent whatever `send_message` returned. One that Telegram did not take is not repeated for a day, unless the list changes.

## Tests

- `TestCardNotTaken` in `tests/integration/test_mail_intake_stall.py` (the mailbox on loopback, the real `Database`): the card goes when Telegram is back, once, though the person wrote again; after a restart and with the mailbox shut; with the bot's own `TelegramClient` on a dead transport; an outage costs a run one card; the table as it was before gets the column and its open request one card; a card the database will not record is not sent twice.
- `TestDrip::test_the_cards_go_once_the_mailbox_is_closed` and `TestTheJob::test_a_run_ends_before_the_next_is_due` (against the job's own period) in the same file.
- `TestCards` in `tests/unit/test_mail_intake.py`: the limits, the order, the late line, the private chat, a send that raises, a database that does not answer.
