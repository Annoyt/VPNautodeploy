# §89. A mailbox that stops answering no longer stops the mail job (2026-12-26)

Found in passing on 2026-12-24, in the bot's log on entry (read only, by the session that installed the watchdog on DE). The cause was established from the code and on a local stand. Prod was not read for this change.

## What the log showed

- From 2026-12-15, about 10:45 UTC, APScheduler wrote `Execution of job "NotificationService._mail_intake_sync (trigger: interval[0:03:00] …)" skipped: maximum number of running instances reached (1)` twenty times an hour, without a break. The file logs go back to 12-12 and hold no such line before.
- After every start of the bot the job ran a few times. On 12-24 the bot started at 13:16:51 UTC; the runs of 13:19:51 and 13:22:51 ended (4.7 s and 1.1 s); a run about 13:34 never did, and by 23:23 the scheduler had skipped 195.
- 12-15 is the day entry's address began to be filtered (§80). The dates agree; that the filter is what stalls the connection was not checked.

## The cause

`MailIntakeService._connect` opened the mailbox with `imaplib.IMAP4_SSL(host, 993)`: no time limit. A read from a connection the far side has stopped answering on, and that nobody resets, waits for ever. APScheduler runs one instance of a job at a time, so the run that waits holds the job, and every later run is skipped. It also holds one of the scheduler's ten worker threads.

On the stand (a mailbox on loopback, over TLS, that goes silent at a named step) the old code never returned, whatever the step: the TLS handshake, the greeting, LOGIN, EXAMINE, the search, a letter's headers, LOGOUT. On a real `BackgroundScheduler` two runs ended, the third began and did not end, and from then on each run was skipped with the line above.

**What that cost.** By the code, a run that hangs does not move its place in the mailbox (`mail_intake_last_uid`), so the letters that come meanwhile are read by the first run after the next start of the bot: from 12-15 key requests and SOS letters (§33) waited for a restart. Not checked on prod, and which step the run on entry hung at is not known.

## Two more defects on the same path

A time limit alone would have made both worse: with it, a stall ends as a failed read.

- **A connection closed under the run lost the letters after it.** Every letter after it failed at once (`uid N failed`), and the place in the mailbox still moved past them all. They were never read. The stand shows it with a close and with a TCP reset. Whether it happened on entry is not known: the log would hold `mail_intake: uid N failed` lines with a socket error.
- **An SOS letter whose text could not be read became a key request.** `_letter_body` turned every error into an empty text, an empty text holds no trigger word, and the letter went down the request path.

## Now

- **A limit on every step and on the run.**
  - `OP_TIMEOUT_S`, 20 s: one connect, TLS handshake, read or write. The relay's SMTP has had the same since it was written (`SMTP_TIMEOUT_S`).
  - `RUN_DEADLINE_S`, 90 s from the start of the run; the job runs every 180 s. `_RunLimit` shuts the mailbox's connection from a timer, and the read the run waits in fails. The socket's own limit is per read: a far side that sends a byte at a time passes it for ever (the stand: a greeting and a letter that never end). The connection is handed to the limit in `_Mailbox.open`, so the greeting and the login are read under it too.
  - The TLS handshake has one limit for the whole of it inside Python's `ssl` (the stand: a handshake that arrives a byte at a time ends at the step's limit).
- **Outside these limits:**
  - the lookup of the mailbox's name, which ends by the resolver's own settings;
  - a card or a reply that is on its way when the 90 s pass: Telegram's three tries, 10 s each to connect and to read; the relay's 20 s a step. The letter it belongs to is done; the next read fails at once.
- **A lost connection is not the letter's fault.** Every read of a letter goes through `MailIntakeService._fetch`. A timeout, a reset, a TLS error or imaplib's `abort` there raises `_MailboxLost`:
  - nothing more is read on that connection, and no LOGOUT is sent to it: it is closed;
  - the place in the mailbox moves past the letters handled, and no further;
  - the letter being read and the ones after it are read by the next run, once each. A letter's reads all come before its first effect (the row, the reply, the card), so a letter that waits has left nothing behind.
- **A letter that fails for another reason is skipped, as before** (`uid N failed`): a letter that cannot be handled would otherwise hold every letter after it.
- **The log.**
  - `mail_intake: run cut short at uid 801: TimeoutError: The read operation timed out; 2 letter(s) wait for the next run; 21 s, run 3 in a row`. The place is `opening the mailbox`, `looking for new letters` or `at uid N`; the reason is the error, or `out of time (90 s)`.
  - `mail_intake: the mailbox answers again after 3 run(s) cut short` on the first run that ends.
  - A LOGOUT nobody answers is not logged: every letter was handled.
- **One letter that never reads holds the ones after it.** The log then repeats `at uid N` with a growing count. Nothing pages anybody: see below.

## What was looked at and left

- **No other network call in `bot/` was found without a limit.** A pass over the syntax tree for `requests`, `urlopen`, `socket.create_connection`, `smtplib` and `subprocess`, and a read of the session calls: the `requests` sessions pass `timeout`, the aiohttp ones set `ClientTimeout`, the raw sockets and `http.client` take one. `imaplib` was the one without. Two local `openssl` runs in `bot/services/hop_tls.py` have none. `scripts/` was not looked at.
- **No alert.** A mail job that reads nothing is seen only in the log. An alert for it is the owner's call.
- **A card Telegram did not take is not sent again.** `TelegramClient.send_message` logs the failure and returns None, `_notify_admin` does not look, and the request stays `pending` with no card; later letters from that address then fall under the one-open-request rule. Not changed here.
- `IMAP_HOST` and the new `IMAP_PORT` are read from the config object only: `bot/config/settings.py` and the compose file do not carry them, so prod runs on the defaults (imap.gmail.com, 993).

## Tests

`tests/integration/test_mail_intake_stall.py`: the mailbox on loopback (TLS, the IMAP the poller speaks; silent, a byte at a time, closed or reset at a named step), the real `MailIntakeService` and `Database`, the job on a real `BackgroundScheduler`. Telegram and the relay are mocks. The stand's limits are 1 s a step and 3 s a run.

- silence at each step: the run returns, says so once, closes its connection, and the next run reads the rest, each letter once;
- a first run whose STATUS is never answered sets no place;
- an SOS letter whose text is never answered stays an SOS for the next run;
- a greeting, a letter and a handshake that arrive a byte at a time; a card that takes longer than the run's limit;
- a connection closed or reset between two letters;
- the count of runs in a row and the line when the mailbox answers again;
- the job runs again after a run the mailbox said nothing to;
- a silent relay fails the send.

`tests/unit/test_mail_intake.py`, without a network: `TestLostConnection` (a timeout, a reset and imaplib's `abort` leave the letter and the ones after it for the next run; a command the server refuses is the letter's own fault; a mailbox that does not open; what `_connect` dials) and `TestRunLimit` (the limit on a socket pair).

With `_connect` as it was, the stand's tests wait out their 30 s and fail. 27 more breakages of the new code, each on a throwaway copy with no bytecode cache, fail one test or more:

- no limit on a step, none on the run, the step's limit not handed to the connection, the run's limit shown the connection only after the login or not shown one opened late, a run that ended in time shut all the same;
- the place in the mailbox moved past every letter, past the letter the connection was lost on, or not at all; not moved after a run that handled everything;
- a lost connection taken for a bad letter, a timeout or a closed connection not taken for a lost one, a refused command taken for one, silence on the search left to the caller;
- the text of an SOS given up on quietly;
- a LOGOUT to a connection that is gone, none to one that answers, a connection that is gone left open, a failed login left open;
- the log: not a warning, never `out of time`, one letter fewer said to wait, the count never started again, no line when the mailbox answers;
- the port fixed at 993; the relay without its limit.
