# §86. The server speaks first to ordinary clients: what the filter looks at, and the waiting front on entry (2026-12-24)

Since 2026-12-15 (§80) the filter had dropped the first data of every client that speaks first. Only NekoVPN got through: it waits for a banner (§62). Clash Mi on the iPhone, FlClash and Karing cannot wait, so about 80 demo users and every iPhone had nothing. This section has a way in for most of them with no change on their side, and the front that uses it.

## What the filter looks at

Two rounds of temporary ports on exit and entry on 2026-12-24, 09:38–12:54 UTC, taken down afterwards. The clients were Globalping's probes in Russian home networks (tag `eyeball-network`; 29 were online), and both ends were captured.

1. **Who sends data first**, on entry (157.22.231.40) and exit (217.216.140.182).
   - The client first: TCP opens, then the flow is dead. Of a TLS ClientHello the first segment (1440–1448 bytes) arrives. The packet that completes it is dropped, with everything after it. Plain HTTP and unknown data are dropped from the first packet.
   - The server first: the flow passes, whatever the client says next.
2. **A second filter, on exit's address in some networks.** Tomsk (AS31357), MTS (AS8359), MGTS (AS25513) and Vimpelcom in Novosibirsk (AS3216) put the client's ClientHello together from any pieces and drop the packet that completes it, although the server spoke first. An SSH-like banner before it changes nothing there. On entry the same four networks pass.
3. **The name.** `www.google.com` and `www.microsoft.com` are filtered by name even at a clean address. Our own names, `ya.ru` and `www.bing.com` are not. Do not take the first two as decoys on a new node.

**What follows for §81.** NekoVPN's direct path to exit (`:10022`, a banner, then Reality) most likely does not work in those four networks; entry's `:2444` does. Exit is a second road, not a replacement for entry.

## The trick

```
client                         entry
  SYN            ->
                 <-  SYN-ACK, window 0        the client has data and may not send it
  ACK            ->
                 <-  15 03 01 00 02 01 70     seven bytes, and the window opens
  ClientHello    ->                           the usual TLS from here on
```

- **Window 0** in the SYN-ACK is one nft rule. It is plain TCP: the client's kernel waits by itself, no app takes part.
- **The seven bytes** are a TLS alert, `warning: unrecognized_name`. A TLS client reads it before the ServerHello and goes on. Checked to go on: mihomo 1.19.33 with the fingerprints chrome, firefox, safari, ios and random, sing-box 1.11.15, curl, Node and Globalping's own client. RFC 6066 warns that clients may treat this alert differently, so a new kind of client is checked first.
- **One does not go on: Concord, the Rust core of FlClash since 0.9.6 (2026-12-15).** Its handshake for ShadowTLS and Reality is its own and ends at any alert: `shadow-tls: server sent tls alert 112` (concord 0.1.1+3 on the stand; without the front it connects). No single TLS record suits all: Concord skips an early ChangeCipherSpec, mihomo and sing-box refuse one. Those users have nothing today either. NekoVPN stays on mihomo and waits for its banner.
- **The next thing to try** is a first segment no program sees: one byte with an old sequence number, which the client's TCP drops as a duplicate, then an ACK that opens the window. Whether the filter takes it for the server's first data is not measured.
- **The price** is one round trip per connection.

**Entry, 20 home networks in the same minutes:**

| Port | Passed |
|---|---|
| the trick, the real shadow-tls behind it | 17 |
| the trick, the real haproxy → nginx behind it | 17 |
| the trick, a TLS server of our own with a 70 KB chain | 16 |
| the same server without the trick | 0 |
| the live `:443` and `:8443` | 0 |

Six more networks passed 6 of 6: 23 of 26 together, among them Rostelecom, MTS, MGTS, Vimpelcom, Ufanet and Tomsk. The three that did not: ER-Telecom in St Petersburg (AS51570, the second filter), AS215438 (does not acknowledge even the seven bytes) and Datacheap (AS16262, a hoster: no TCP at all with window 0).

**Exit, 11 networks:** 6 passed, 7 with the ClientHello's first four bytes apart, 1 without the trick.

**Not checked:** mobile networks, a real iPhone, a long download from a home network. In the trial a finished handshake carried 70 KB down.

## The front on entry

```
:443  ─┐ nft: redirect  ┌─ :2453 ─ haproxy "wait_stls"  ─ 127.0.0.1:443    shadow-tls
:8443 ─┘ (first packet) └─ :2454 ─ haproxy "wait_https" ─ 127.0.0.1:12443  the main haproxy, PROXY v2
```

- **No profile changes.** The ports are the ones the profiles have always named, so the old links and profiles work again by themselves. Quotas, address limits and exit's panel see these users as before.
- **An haproxy of its own** (`scripts/wait_front/haproxy.cfg`, unit `nekovpn-wait-front`). The main one carries the tunnels and is not touched. `speak_first.lua` is three lines; the bytes then go through haproxy's splice. 12 MB at rest, 24 MB with 1000 connections held.
- **The rules** (`redirect.nft`, one table of its own, `inet nekovpn_wait_front`):
  - `to_front` turns users' new connections to the front; the node's own programs reach the services directly;
  - only a first packet is turned. Without the flags in the rule an open connection was caught in its middle and reset on a node that tracked no connections before; the stand found it;
  - `own_ports`: the front's own ports are not a second way in;
  - `hold`: window 0 in the front's SYN-ACK, and in no other.
- **The table lives as long as the front.** It is loaded once haproxy listens and deleted when it stops, a crash included. The ports are then as they were without it, and systemd starts the front again in 2 s.
- **A client whose data a filter ate** is let go after 20 s. The service never hears of it, and the front writes one line to `/var/log/haproxy.log`. Nobody else is logged.
- **One address may hold 1000 connections.** Phones of one operator may share an address, so the limit is far above what a phone holds.
- **Not covered:** hy2 (UDP), Reality on `:8443` beyond what the main haproxy routes, and the SSH relay on `:22022`. An SSH client speaks at once, but sshd does too: there the `hold` rule alone may be enough. Not measured.

## Install, update, take away

```bash
sudo /opt/vpn-bot/scripts/install_wait_front.sh            # and again after the files change
sudo /opt/vpn-bot/scripts/install_wait_front.sh --check
sudo /opt/vpn-bot/scripts/install_wait_front.sh --remove   # the ports as they were
sudo /opt/vpn-bot/scripts/install_protocol_healthcheck.sh  # the watch below
```

- The installer looks before it touches anything: haproxy with Lua, both services listening, `bind 127.0.0.1:12443 accept-proxy` in the main config, 2453 and 2454 free, the files valid.
- Then it goes through the front as an ordinary client: the first line, and a TLS handshake answered by the service behind it, on both ports. A front that fails this four times in a row is switched off again, and the installer says why.
- Open connections stay, at the first install and at an update alike. An update is a reload: the old worker keeps its connections for up to 30 minutes.
- NekoVPN's ports 2443 and 2444 are not touched.

**After the install, from Russia** (Globalping, tag `eyeball-network`): HTTPS HEAD on entry's address, port 443 with the host `ya.ru`, and on `radar.nekoweather.xyz:8443`. Then the alerts `entry_front:silent` and `entry_ru:*` close by themselves.

## What watches it

- **`entry_front:wait`**, critical: the unit is enabled and an ordinary client would not get through. It names what is wrong: the service, a port that does not speak first, a front with nothing answering TLS behind it, a port nothing sends to the front, clients that are not held. This matters more than before: with the front on, users' whole way in on 443 and 8443 goes through it, so the main haproxy without its `127.0.0.1:12443` would cut 8443 off for everybody.
- **`entry_front:silent`** (§80) counts the front's silent clients together with the main haproxy's empty connections. If the filter learns the trick, this pages.
- **`entry_ru:*`** (§80), the look from Russia.

## If the filter learns this

- Another first line: `speak_first.lua` and `WAIT_FRONT_HELLO` in `scripts/protocol_healthcheck.py` (a test keeps them equal), then the installer.
- An address that is not filtered at all is still the better cure (`docs/runbooks/entry_new_address.md`); the front does no harm there.

**Tests:**
- `tests/unit/test_wait_front.py`: the files agree with each other and with the healthcheck; the installer with fakes: what it refuses, what it leaves behind.
- `tests/integration/test_wait_front_stand.py` (`requires_docker`, `requires_network`): the real installer, unit, haproxy and nft in a node with entry's versions. The first line, the order on the wire, a ClientHello in crumbs, silent clients and the log, the look through to the services, open connections across the install and an update, a killed front, the removal.
- `tests/integration/test_wait_front_watch.py`: `entry_front:wait`, to Telegram.
- `tests/integration/test_entry_front_silent.py`: the front's lines in `entry_front:silent`.
