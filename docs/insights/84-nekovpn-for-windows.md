# §84. NekoVPN for Windows: what the bot does for it (2026-12-23)

Until now a computer got FlClash. From 0.9.5-neko.3 the client repo also builds NekoVPN for Windows: the same app, core and layout as on the phone, in the same release and under the same tag. One file joins the APKs: `NekoVPN-<version>-windows-x64-setup.exe`. There is no portable zip: unpacked, the app would run its helper as a service of the whole computer from a folder any program can write to.

## What the app is to the bot

- It calls itself `NekoVPN/v<version> clash-verge Platform/windows`, so everything keyed on the app works with no change here: the 10 GB demo (§43), the `-sf` servers (§62), the straight way to exit (§81), the SOS button (§41), the signed settings (§40).
- `client_apps` keeps one row per user and app. Someone with the app on a phone and on a computer shows the version of whichever fetched the profile last.
- The computer counts as one more address in the limit (§42).

## What changed here

- **`GET /neko/windows`** — a stable 302 to the newest installer, as `/apk` is for the phone; the release page without one. It sits under `/neko/` on purpose: entry's nginx hands the bot a fixed list of paths (§60), `/neko/` is among them, and a new top-level path would answer with the weather decoy on `radar`. The mirror on exit passes everything.
- **`pick_release`** finds the installer apart from the APKs. A release may carry the phone's files only; the computer's section then keeps the older installer and shows its own version.
- **`/app`, «Компьютер»**: NekoVPN first, FlClash for macOS and Linux. While no release has an installer, the section is what it was, FlClash alone.
- **`/open/<token>` on a computer** has a button of its own, the plain `nekovpn://install-config` link. Desktop browsers do nothing with an Android intent, and this page is where the app's own «Нужна подписка» leads (`t.me/<bot>?start=app`, §67). The app registers the scheme when it first starts, so the texts say «Установите и запустите» before «Добавить подписку».
- **The key card, the letter, the release message** name NekoVPN for Windows. The device row has one «💻 Компьютер» for every system, so FlClash is named beside it. The few old rows that say `macos` or `linux` keep FlClash's steps.
- **The demo terms** on a computer's card lead with the app's allowance.

## Beside FlClash

NekoVPN listens on port 17890, FlClash on 7890, and only `nekovpn://` opens NekoVPN, so both can be installed. The Windows proxy setting is one for the computer: whichever connected last holds it, and the other's disconnect clears it. The page and the release message say to turn the other VPN off.

`/share` names both ports, and for NekoVPN on a phone its own gateway: the phone's port has asked for a password since 0.9.2-neko.6, and a Wi-Fi proxy form has no place for one.

## The file is not signed

Windows shows «Система Windows защитила ваш компьютер». Every text that offers the file says what to press: «Подробнее» → «Выполнить в любом случае». A code-signing certificate is a purchase and the owner's decision.

## Order of release

The client's release first, the bot after it: before the release the page simply has no Windows file, but the key card and the letter would promise one.

**Roll back:** deploy the previous bot. Deleting the installer from the release also works for the page (FlClash alone), not for the card.

**Tests:** `tests/integration/test_neko_download.py` (the installer among other files, a phone-only and a Windows-only release, a draft, the section with and without the token, the redirect, the path entry's nginx passes), `tests/integration/test_neko_client.py::TestOpenPage::test_on_a_computer_the_button_is_the_plain_link`, `tests/integration/test_clash_profile.py::TestClientChoice`, `tests/integration/test_demo_tiers.py::TestTexts`, `tests/unit/test_email_service.py`, `tests/integration/test_client_release_notify.py`.
