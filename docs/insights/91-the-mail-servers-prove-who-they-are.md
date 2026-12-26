# §91. The mail servers prove who they are before the bot gives its password (2026-12-26)

Found by reading the code while the mail job's hang was mended (§89). Prod was neither read nor touched for this change.

## What was wrong

The bot's mail lives on one mailbox: IMAP brings key requests and SOS letters (`bot/services/mail_intake.py`), the SMTP relay carries letters with keys, codes and notices (`bot/services/email_service.py`). Both connections were encrypted, and neither looked at the server's certificate.

`imaplib` and `smtplib` left without a context take `ssl._create_stdlib_context()`: `verify_mode = CERT_NONE`, `check_hostname = False`. `urllib` and `http.client` check by default, so nothing hints at it.

Whoever could answer in a mail server's place got the mailbox's app password and the letters. On the stand a server with a certificate from an unknown authority, and one with a certificate for another name, were given the login, the password and the letter on 993, 465 and 587. No sign that anybody did this is known, and the bot's log could not have shown one: it never said whom the bot was talking to.

## Now

- **Both are given `ssl.create_default_context()`**, in `_Mailbox.__init__` for the mailbox and in `EmailService._send` for the relay (`SMTP_SSL` on 465, `starttls` on any other port). The certificate has to come from an authority the system trusts and has to be for the name that was dialled: `IMAP_HOST`, `SMTP_HOST`.
- **The check comes before the login.** A server that fails it hears the handshake and nothing else (on 587 also EHLO and STARTTLS).
- **`SMTP_HOST` is the name on the relay's certificate.** An address, or an alias of one's own for the relay, stops working.
- **What a refused certificate looks like.** It stops all mail that way, and nothing pages anybody:
  - the mailbox: `mail_intake: run cut short opening the mailbox: SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, certificate is not valid for 'imap.gmail.com'. …; 0 s, run 1 in a row`. The letters wait in the mailbox, as with any run cut short (§89);
  - the relay: `email: send failed: [SSL: CERTIFICATE_VERIFY_FAILED] …`, and the send fails like any the relay refuses.
- **The filter sees no difference.** The first packet of the handshake was compared with the one before the change: the same length and the same fields, but for its random parts.
- A relay that does not offer STARTTLS failed the send before this change too: the password never went in the clear. A test keeps it.

## The root certificates

`python:3.11-slim` installs `ca-certificates` in a build step of its own; our `Dockerfile` only adds curl. In the image as it is on the dev machine (Python 3.11.18, Debian 13) there are 148 root certificates, and with them the real `imap.gmail.com:993`, `smtp.gmail.com:587` and `smtp.gmail.com:465` pass, also as uid 1000. No compose file sets `SSL_CERT_FILE` or `SSL_CERT_DIR`, which OpenSSL would read instead of the system's.

What the container on entry has, and which relay it dials, was not looked at. This asks it, before a rollout, from the dev machine. It makes the bot's own connections with the bot's own Python, logs in nowhere and sends nothing:

```bash
ssh entry docker exec -i vpn-bot python - <<'EOF'
import imaplib, os, smtplib, ssl
tls = ssl.create_default_context()
print('root certificates:', tls.cert_store_stats()['x509_ca'])
imaplib.IMAP4_SSL('imap.gmail.com', 993, ssl_context=tls, timeout=20).shutdown()
print('imap.gmail.com: the certificate passes')
host, port = os.environ['SMTP_HOST'], int(os.environ['SMTP_PORT'])
if port == 465:
    smtplib.SMTP_SSL(host, port, timeout=20, context=tls).close()
else:
    smtplib.SMTP(host, port, timeout=20).starttls(context=tls)
print(f'{host}: the certificate passes')
EOF
```

- Two lines `the certificate passes`: the mail goes on after the rollout.
- `SSLCertVerificationError` in the last line: do not deploy. `root certificates: 0` means the image has none; otherwise the error says what does not fit.
- `TimeoutError`, `ConnectionResetError`: the link and not the certificate. Run it again.

## Tests

`tests/integration/test_mail_tls.py`: the mailbox of §89's stand and a relay that speaks the SMTP the bot does, both over real TLS. The bot dials `imap.gmail.com:993`, `smtp.gmail.com:465` and `:587`, and only the dialling is led to loopback. The stand has a certificate authority of its own, which the client is told of through `SSL_CERT_FILE`, OpenSSL's own setting: the code has no switch for tests.

- the certificate for the name dialled, from an authority the system trusts: the letters are read, the letter is sent;
- one from an unknown authority, and one for another name: the run ends at the handshake and says why, the send fails and says why; neither the password nor the letter is given; the next run reads the letters that waited;
- a relay that hides STARTTLS gets nothing.

`tests/unit/test_email_service.py` looks at the context `smtplib` is handed. `tests/integration/test_mail_intake_stall.py` runs on certificates of the same authority.

With the context taken out again, in each of the three places, the tests fail. So they do with seven other breakages, one at a time: any name accepted (the mailbox, the relay), any authority accepted, the system's authorities not loaded (the mailbox, the relay), STARTTLS used only when offered, a refused certificate leaving `_send` as an error.
