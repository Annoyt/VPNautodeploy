"""scripts/server_first_front.py — the server-first front on entry
(IMPROVEMENT_PLAN G4, AGENTS.md §62).

What is pinned: the front writes its banner line before the client has sent
anything, and only once its target is open; after that it pipes both ways
byte for byte, a clean end passed on as a half-close; a ``proxy-v2`` route
first sends its target a PROXY v2 header with the client's address; a dead
target or a full front gives the client no banner at all; the config is
data, and anything it does not know is refused.

And since 2026-11-23: a half-closed connection outlives a garbage collection
(the collector used to destroy it with the target's answer on its way), and
it ends once the direction still open has been idle for HALF_CLOSE_IDLE_S.

And since 2026-12-24, when 520 idle connections from one address shut exit's
front for its users: an address holds a third of the slots at most, a
connection the target has not answered within ANSWER_S is closed, and a
client that does not read makes little wait, here and in the kernel.

And since 2026-12-25, when a phone on a bad link held about 770 connections,
nearly all of them dead: an address over its share loses the connection that
has been silent for longest, and the new one is let in.
"""

import asyncio
import gc
import importlib.util
import ipaddress
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'server_first_front.py'
_spec = importlib.util.spec_from_file_location('server_first_front', SCRIPT)
sff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sff)

BANNER = b'SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.20\r\n'
HELLO = b'\x16\x03\x01hello'          # how a TLS client starts


# --------------------------------------------------------------- config --

def test_a_full_config():
    config = sff.parse_config(
        '# comment\n'
        '\n'
        'banner = SSH-2.0-Test_1\n'
        'route = 0.0.0.0:2443 127.0.0.1:18443 proxy-v2\n'
        'route = [::]:2444 [::1]:443\n'
        'max_conns = 10\n'
        'max_per_ip = 4\n')
    assert config.banner == b'SSH-2.0-Test_1\r\n'
    assert (config.max_conns, config.max_per_ip) == (10, 4)
    assert [(r.listen, r.target, r.proxy_v2) for r in config.routes] == [
        (('0.0.0.0', 2443), ('127.0.0.1', 18443), True),
        (('::', 2444), ('::1', 443), False),
    ]


def test_the_defaults():
    config = sff.parse_config('route = 0.0.0.0:2444 127.0.0.1:443\n')
    assert config.banner == BANNER
    assert (config.max_conns, config.max_per_ip) == (4096, 1365)


@pytest.mark.parametrize('max_conns, share', [(512, 170), (4096, 1365), (2, 1), (1, 1)])
def test_an_address_gets_a_third_when_the_config_does_not_say(max_conns, share):
    config = sff.parse_config(f'route = 0.0.0.0:2444 127.0.0.1:443\nmax_conns = {max_conns}\n')
    assert config.max_per_ip == share


@pytest.mark.parametrize('text, why', [
    ('', 'no route'),
    ('# only a comment\n', 'no route'),
    ('route = 0.0.0.0:2443\n', 'LISTEN TARGET'),
    ('route = 0.0.0.0:2443 127.0.0.1:18443 proxy-v1\n', 'LISTEN TARGET'),
    ('route = 0.0.0.0:2443 127.0.0.1:18443 proxy-v2 extra\n', 'LISTEN TARGET'),
    ('route = localhost:2443 127.0.0.1:18443\n', 'IP address'),
    ('route = 0.0.0.0:2443 entry.example:443\n', 'IP address'),
    ('route = 0.0.0.0:0 127.0.0.1:443\n', '1-65535'),
    ('route = 0.0.0.0:65536 127.0.0.1:443\n', '1-65535'),
    ('route = 0.0.0.0:x 127.0.0.1:443\n', '1-65535'),
    ('route = ::1:2443 127.0.0.1:443\n', 'IPv4:port'),
    ('route = 0.0.0.0:2443 127.0.0.1:1\nroute = 0.0.0.0:2443 127.0.0.1:2\n', 'twice'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nmax_conns = 0\n', 'max_conns'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nmax_conns = 100001\n', 'max_conns'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nmax_conns = -1\n', 'max_conns'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nmax_per_ip = 0\n', 'max_per_ip'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nbanner =\n', 'banner'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nbanner = ' + 'x' * 254 + '\n', 'banner'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nbanner = SSH-2.0-Тест\n', 'ASCII'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nbanner = a\tb\n', 'ASCII'),
    ('route = 0.0.0.0:2443 127.0.0.1:443\nlisten = 1\n', 'unknown key'),
    ('route 0.0.0.0:2443 127.0.0.1:443\n', 'key = value'),
])
def test_a_config_it_does_not_know_is_refused(text, why):
    with pytest.raises(sff.ConfigError, match=why):
        sff.parse_config(text)


def test_the_longest_banner_fits_the_apps_limit():
    config = sff.parse_config('route = 0.0.0.0:2443 127.0.0.1:443\nbanner = ' + 'x' * 253 + '\n')
    assert len(config.banner) == 255
    assert config.banner.endswith(b'\r\n')


# ------------------------------------------------------------ PROXY v2 --

def test_the_proxy_v2_header_for_ipv4():
    header = sff.proxy_v2_header(('203.0.113.7', 50491), ('130.49.146.10', 2443))
    assert header == (b'\r\n\r\n\x00\r\nQUIT\n' + b'\x21\x11' + struct.pack('!H', 12)
                      + ipaddress.ip_address('203.0.113.7').packed
                      + ipaddress.ip_address('130.49.146.10').packed
                      + struct.pack('!HH', 50491, 2443))


def test_the_proxy_v2_header_for_ipv6():
    header = sff.proxy_v2_header(('2001:db8::7', 1), ('2001:db8::1', 2443))
    assert header[12:14] == b'\x21\x21'
    assert struct.unpack('!H', header[14:16]) == (36,)
    assert header[16:32] == ipaddress.ip_address('2001:db8::7').packed
    assert header[48:52] == struct.pack('!HH', 1, 2443)


def test_an_ipv4_mapped_address_is_sent_as_ipv4():
    header = sff.proxy_v2_header(('::ffff:203.0.113.7', 5), ('::ffff:130.49.146.10', 2443))
    assert header[13:14] == b'\x11'
    assert header[16:20] == ipaddress.ip_address('203.0.113.7').packed


def test_mixed_families_make_a_local_header_without_addresses():
    assert sff.proxy_v2_header(('203.0.113.7', 5), ('2001:db8::1', 2443)) == (
        b'\r\n\r\n\x00\r\nQUIT\n' + b'\x20\x00\x00\x00')


# ---------------------------------------------------------- the front --

class Upstream:
    """A target that records what it got and answers ``echo:<data>`` per
    chunk; with ``after_eof`` it answers only once the client half-closed."""

    def __init__(self, after_eof=False):
        self.after_eof = after_eof
        self.received = b''
        self.connections = 0

    async def handle(self, reader, writer):
        self.connections += 1
        try:
            if self.after_eof:
                self.received += await reader.read()
                writer.write(b'answer:' + self.received)
            else:
                while True:
                    data = await reader.read(65536)
                    if not data:
                        break
                    self.received += data
                    writer.write(b'echo:' + data)
                    await writer.drain()
            await writer.drain()
        finally:
            writer.close()


async def _start(route_kwargs=None, upstream=None, max_conns=100, banner=BANNER, target=None):
    upstream = upstream or Upstream()
    up_server = await asyncio.start_server(upstream.handle, '127.0.0.1', 0)
    up_port = up_server.sockets[0].getsockname()[1]
    route = sff.Route(('127.0.0.1', 0), target or ('127.0.0.1', up_port), **(route_kwargs or {}))
    front, servers = await sff.start(sff.Config(banner, [route], max_conns))
    port = servers[0].sockets[0].getsockname()[1]
    return front, route, port, upstream, [up_server] + servers


async def _stop(servers):
    for server in servers:
        server.close()
        # wait_closed() waits for every connection: one the front never
        # closes would hang the test instead of failing it.
        await asyncio.wait_for(server.wait_closed(), 5)


async def _read_line(reader):
    return await asyncio.wait_for(reader.readline(), 3)


def test_the_banner_comes_first_then_the_data_both_ways():
    async def go():
        front, route, port, upstream, servers = await _start()
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            # Nothing sent yet: the server speaks first.
            assert await _read_line(reader) == BANNER
            answer = b'echo:' + HELLO
            writer.write(HELLO)
            await writer.drain()
            assert await asyncio.wait_for(reader.readexactly(len(answer)), 3) == answer
            writer.write(b'then anything')
            answer = b'echo:then anything'
            assert await asyncio.wait_for(reader.readexactly(len(answer)), 3) == answer
            writer.close()
            await writer.wait_closed()
            await asyncio.sleep(0.05)
            assert upstream.received == HELLO + b'then anything'
            assert (route.accepted, route.failed, route.refused) == (1, 0, 0)
            assert (route.capped, route.silent, route.stale) == (0, 0, 0)
            assert route.up == len(HELLO) + 13 and route.down == route.up + 10
            assert front.active == 0 and route.active == 0
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_the_configured_banner_is_the_one_sent():
    async def go():
        _, _, port, _, servers = await _start(banner=b'SSH-2.0-Other\r\n')
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == b'SSH-2.0-Other\r\n'
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_proxy_v2_route_tells_the_target_who_the_client_is():
    async def go():
        _, _, port, upstream, servers = await _start({'proxy_v2': True})
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            client_port = writer.get_extra_info('sockname')[1]
            assert await _read_line(reader) == BANNER
            writer.write(HELLO)
            await writer.drain()
            await asyncio.wait_for(reader.readexactly(len(b'echo:') + 28 + len(HELLO)), 3)
            writer.close()
            await asyncio.sleep(0.05)
            header = sff.proxy_v2_header(('127.0.0.1', client_port), ('127.0.0.1', port))
            assert upstream.received == header + HELLO
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_plain_route_sends_no_header():
    async def go():
        _, _, port, upstream, servers = await _start()
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            await _read_line(reader)
            writer.write(HELLO)
            await writer.drain()
            await asyncio.wait_for(reader.readexactly(5 + len(HELLO)), 3)
            writer.close()
            await asyncio.sleep(0.05)
            assert upstream.received == HELLO
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_half_close_reaches_the_target_and_its_answer_comes_back():
    async def go():
        _, _, port, upstream, servers = await _start(upstream=Upstream(after_eof=True))
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write(HELLO)
            writer.write_eof()
            assert await asyncio.wait_for(reader.read(), 3) == b'answer:' + HELLO
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def _free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_a_dead_target_gives_no_banner():
    async def go():
        _, route, port, _, servers = await _start(target=('127.0.0.1', _free_port()))
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await asyncio.wait_for(reader.read(), 3) == b''
            writer.close()
            await asyncio.sleep(0.05)
            assert route.failed == 1
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_full_front_refuses_without_a_banner():
    async def go():
        front, route, port, _, servers = await _start(max_conns=1)
        try:
            r1, w1 = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(r1) == BANNER
            r2, w2 = await asyncio.open_connection('127.0.0.1', port,
                                                   local_addr=('127.0.0.2', 0))
            assert await asyncio.wait_for(r2.read(), 3) == b''
            await asyncio.sleep(0.05)
            assert route.refused == 1 and front.active == 1
            w1.close()
            w2.close()
            await asyncio.sleep(0.05)
            # The slot is free again.
            r3, w3 = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(r3) == BANNER
            w3.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_client_that_resets_frees_its_slot():
    async def go():
        front, route, port, _, servers = await _start()
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            assert front.active == 1
            writer.get_extra_info('socket').setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
            writer.transport.abort()   # an RST, not a FIN
            for _ in range(50):
                if front.active == 0:
                    break
                await asyncio.sleep(0.02)
            assert front.active == 0 and route.active == 0
        finally:
            await _stop(servers)
    asyncio.run(go())


# ---------------------------------------------------- half-closed ends --

class HeldUpstream:
    """A target that reads until the client's end has reached it, says so in
    ``got_eof`` and answers only once ``release`` is set. With ``probe`` it
    goes on writing instead, to learn whether the front has closed its side
    (``closed``: a write failed). With ``greets`` it says «hi» at once."""

    def __init__(self, probe=False, greets=False):
        self.probe = probe
        self.greets = greets
        self.got_eof = asyncio.Event()
        self.release = asyncio.Event()
        self.received = b''
        self.closed = False

    async def handle(self, reader, writer):
        try:
            if self.greets:
                writer.write(b'hi')
            self.received = await reader.read()
            self.got_eof.set()
            await self.release.wait()
            for _ in range(50 if self.probe else 1):
                writer.write(b'answer:' + self.received)
                await writer.drain()
                if self.probe:
                    await asyncio.sleep(0.01)
        except (ConnectionError, OSError):
            self.closed = True
        finally:
            writer.close()


class Answers:
    """A target that sends its chunks ``every`` seconds apart, then closes;
    what the client sends is never read."""

    def __init__(self, chunks, every=0.0):
        self.chunks = chunks
        self.every = every

    async def handle(self, reader, writer):
        try:
            for chunk in self.chunks:
                writer.write(chunk)
                await writer.drain()
                await asyncio.sleep(self.every)
        finally:
            writer.close()


class Deaf:
    """A target that answers once and reads nothing after that."""

    def __init__(self):
        self.over = asyncio.Event()

    async def handle(self, reader, writer):
        try:
            writer.write(b'ok')
            await self.over.wait()
        finally:
            writer.close()


async def _until(condition, timeout=3.0):
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        await asyncio.sleep(0.02)


def test_a_garbage_collection_does_not_cut_the_answer_to_a_half_close():
    """Entry, 2026-11-23: "Task was destroyed but it is pending!", about 5000
    a day. Once the client had half-closed, the loop no longer polled its
    socket, and nothing held the connection's task: the collector destroyed
    it, and the target's answer never reached the client."""
    async def go():
        errors = []
        asyncio.get_running_loop().set_exception_handler(
            lambda loop, context: errors.append(context['message']))
        upstream = HeldUpstream()
        front, route, port, _, servers = await _start(upstream=upstream)
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write(HELLO)
            writer.write_eof()
            await asyncio.wait_for(upstream.got_eof.wait(), 3)
            await asyncio.sleep(0.05)
            gc.collect()
            upstream.release.set()
            assert await asyncio.wait_for(reader.read(), 3) == b'answer:' + HELLO
            writer.close()
            await _until(lambda: front.active == 0)
            assert errors == []
            assert (front.active, route.active, route.stale) == (0, 0, 0)
            assert not front._tasks
        finally:
            await _stop(servers)
    asyncio.run(go())


@pytest.mark.parametrize('greets, counter', [(True, 'stale'), (False, 'silent')])
def test_a_half_closed_connection_that_goes_idle_is_closed_both_ways(monkeypatch, greets,
                                                                     counter):
    """A client's FIN usually means it has gone, and on entry shadow-tls
    keeps its own side open after one: once nothing has moved for
    HALF_CLOSE_IDLE_S, the front closes the client and the target. A target
    that never said a word has ANSWER_S, a FIN or not."""
    monkeypatch.setattr(sff, 'HALF_CLOSE_IDLE_S' if greets else 'ANSWER_S', 0.2)

    async def go():
        upstream = HeldUpstream(probe=True, greets=greets)
        front, route, port, _, servers = await _start(upstream=upstream)
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write(HELLO)
            writer.write_eof()
            await asyncio.wait_for(upstream.got_eof.wait(), 3)
            # The target says no more: the client sees the end.
            assert await asyncio.wait_for(reader.read(), 3) == (b'hi' if greets else b'')
            await _until(lambda: front.active == 0)
            assert (getattr(route, counter), route.active, front.active) == (1, 0, 0)
            assert route.stale + route.silent == 1
            # The target's side is closed as well: a late answer finds no one.
            upstream.release.set()
            await _until(lambda: upstream.closed)
            assert upstream.closed
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_target_that_ends_does_not_keep_a_silent_client_forever(monkeypatch):
    monkeypatch.setattr(sff, 'HALF_CLOSE_IDLE_S', 0.2)

    async def go():
        front, route, port, _, servers = await _start(upstream=Answers([b'bye']))
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            # The target's end is passed on; the client stays and says nothing.
            assert await asyncio.wait_for(reader.read(), 3) == b'bye'
            await _until(lambda: front.active == 0)
            assert (route.stale, route.active, front.active) == (1, 0, 0)
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_data_still_moving_after_a_half_close_is_not_cut(monkeypatch):
    """The limit is on idling, not on the time after a FIN: an answer that
    takes longer than HALF_CLOSE_IDLE_S arrives whole."""
    monkeypatch.setattr(sff, 'HALF_CLOSE_IDLE_S', 0.4)
    chunks = [b'%02d' % i for i in range(20)]

    async def go():
        front, route, port, _, servers = await _start(upstream=Answers(chunks, every=0.05))
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write_eof()
            assert await asyncio.wait_for(reader.read(), 5) == b''.join(chunks)
            writer.close()
            await _until(lambda: front.active == 0)
            assert (route.stale, route.active, front.active) == (0, 0, 0)
        finally:
            await _stop(servers)
    asyncio.run(go())


# ------------------------------------------- strangers and the slots --

async def _open(port, address='127.0.0.1'):
    """A client that has its banner."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port, local_addr=(address, 0))
    assert await _read_line(reader) == BANNER
    return reader, writer


async def _talk(client, data=HELLO):
    """One word there and back, through the echoing target."""
    reader, writer = client
    writer.write(data)
    answer = b'echo:' + data
    assert await asyncio.wait_for(reader.readexactly(len(answer)), 3) == answer


async def _ended(client) -> bool:
    """Whether the front has closed this one (an RST or a FIN), soon."""
    try:
        return await asyncio.wait_for(client[0].read(), 3) == b''
    except ConnectionError:
        return True
    except asyncio.TimeoutError:
        return False


def test_one_address_cannot_take_every_slot():
    """2026-12-24, on a machine sized like exit: 520 idle connections from
    one address, and every user of the front was refused for a minute."""
    async def go():
        front, route, port, _, servers = await _start(max_conns=6)    # two an address
        try:
            mine = [await _open(port) for _ in range(20)]
            assert (route.capped, route.refused, front.active, route.active) == (18, 0, 2, 2)
            assert all([await _ended(client) for client in mine[:18]])
            others = [await _open(port, f'127.0.0.{n}') for n in (2, 2, 3, 3)]
            assert (route.capped, route.refused, front.active) == (18, 0, 6)
            for client in mine[18:] + others:
                await _talk(client)
            for _, writer in mine + others:
                writer.close()
            await _until(lambda: front.active == 0 and not front._tasks)
            assert (front.active, route.active) == (0, 0)
            assert not front._held and not front._tasks       # nothing kept per address
        finally:
            await _stop(servers)
    asyncio.run(go())


@pytest.mark.parametrize('alive', ['asked', 'answered'])
def test_over_its_share_an_address_loses_the_connection_silent_for_longest(alive):
    """Not the oldest: a download that still moves is the one in use. A word
    in either direction counts."""
    class Target:
        """Echoes, but takes «...» without a word."""
        def __init__(self):
            self.writers = []

        async def handle(self, reader, writer):
            self.writers.append(writer)
            try:
                while data := await reader.read(65536):
                    if data != b'...':
                        writer.write(b'echo:' + data)
            except ConnectionError:
                pass
            finally:
                writer.close()

    async def go():
        target = Target()
        front, route, port, _, servers = await _start(upstream=target, max_conns=9)    # three
        try:
            first, second, third = [await _open(port) for _ in range(3)]
            for client in (first, second, third):
                await _talk(client)
            if alive == 'asked':
                first[1].write(b'...')
                up = route.up
                await _until(lambda: route.up == up + 3)
            else:
                target.writers[0].write(b'news')
                assert await asyncio.wait_for(first[0].readexactly(4), 3) == b'news'
            fourth = await _open(port)
            assert await _ended(second)
            await _until(lambda: target.writers[1].transport.is_closing())
            assert target.writers[1].transport.is_closing()       # its target's side too
            assert (route.capped, route.accepted, front.active) == (1, 4, 3)
            for client in (first, third, fourth):
                await _talk(client)
            for _, writer in (first, second, third, fourth):
                writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_phone_whose_connections_all_died_gets_through_at_once():
    """2026-12-25, a phone on a bad link: it opened 1830 within ten minutes
    and held about 770. It had given nearly all of them up, but its FINs never
    came, and only keepalive ends such ones, seven minutes later. A front that
    refuses at the limit would have left it without the VPN all that time."""
    async def go():
        front, route, port, _, servers = await _start(max_conns=30)    # ten an address
        try:
            dead = [await _open(port) for _ in range(77)]      # never closed, never read
            back = [await _open(port) for _ in range(5)]
            for client in back:
                await _talk(client)
            assert (route.refused, route.capped, front.active) == (0, 72, 10)
            for _, writer in dead + back:
                writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_full_front_still_takes_an_address_that_gives_a_place_up():
    async def go():
        front, route, port, _, servers = await _start(max_conns=2)
        front.config.max_per_ip = 2
        try:
            first, second = await _open(port), await _open(port)
            third = await _open(port)
            assert await _ended(first)
            stranger, w = await asyncio.open_connection('127.0.0.1', port,
                                                        local_addr=('127.0.0.2', 0))
            assert await asyncio.wait_for(stranger.read(), 3) == b''
            assert (route.capped, route.refused, front.active) == (1, 1, 2)
            await _talk(second)
            await _talk(third)
            for writer in (first[1], second[1], third[1], w):
                writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_connection_still_waiting_for_its_target_yields_too(monkeypatch):
    """Its task stops waiting: nothing opens the target for nobody."""
    real, waiting = asyncio.open_connection, []

    async def never(*args, **kwargs):
        waiting.append('in')
        try:
            await asyncio.sleep(60)
        finally:
            waiting.append('out')

    async def go():
        front, route, port, _, servers = await _start(max_conns=3)    # one an address
        try:
            monkeypatch.setattr(sff.asyncio, 'open_connection', never)
            first = await real('127.0.0.1', port)
            await _until(lambda: waiting == ['in'])
            monkeypatch.setattr(sff.asyncio, 'open_connection', real)
            second = await _open(port)
            assert await _ended(first)
            await _until(lambda: waiting == ['in', 'out'])
            assert waiting == ['in', 'out']
            assert (route.capped, route.failed, front.active, len(front._tasks)) == (1, 0, 1, 1)
            await _talk(second)
            for _, writer in (first, second):
                writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_what_waited_for_a_slow_target_goes_with_the_connection(monkeypatch):
    """An upload the target does not take would keep the socket and its
    megabytes until TCP gives up, a quarter of an hour."""
    async def go():
        conns = []
        real = sff.Front._relay

        async def spy(self, conn, reader, up_reader):
            conns.append(conn)
            return await real(self, conn, reader, up_reader)
        monkeypatch.setattr(sff.Front, '_relay', spy)
        target = Deaf()
        front, route, port, _, servers = await _start(upstream=target, max_conns=3)    # one an address
        try:
            reader, writer = await _open(port)
            writer.write(b'x' * (4 * 1024 * 1024))
            before = -1
            while route.up != before:                # until nothing moves
                before = route.up
                await asyncio.sleep(0.2)
            stuck = conns[0].upstream.transport
            assert stuck.get_write_buffer_size() > 0
            second = await _open(port)
            assert stuck.is_closing() and stuck.get_write_buffer_size() == 0
            for w in (writer, second[1]):
                w.transport.abort()
        finally:
            target.over.set()
            await _stop(servers)
    asyncio.run(go())


def test_the_first_word_has_as_long_as_a_phone_waits_for_it():
    """Phones give an attempt up after about 10 s; the unit's Reality
    destination hangs up on a silent connection after 10.2 s."""
    assert 8 <= sff.ANSWER_S < 10


@pytest.mark.parametrize('says', [b'', b'\x16'])
def test_a_client_the_target_never_answers_is_let_go(monkeypatch, says):
    monkeypatch.setattr(sff, 'ANSWER_S', 0.2)

    async def go():
        front, route, port, upstream, servers = await _start(upstream=HeldUpstream())
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write(says)
            assert await asyncio.wait_for(reader.read(), 3) == b''
            await _until(lambda: front.active == 0)
            assert (route.silent, route.stale, front.active) == (1, 0, 0)
            await asyncio.wait_for(upstream.got_eof.wait(), 3)       # the target's side too
            upstream.release.set()
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_target_that_hangs_up_without_a_word_does_not_hold_the_slot(monkeypatch):
    """www.google.com, the unit's Reality destination, does after 10 s."""
    monkeypatch.setattr(sff, 'ANSWER_S', 0.2)

    async def go():
        front, route, port, _, servers = await _start(upstream=Answers([]))
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await asyncio.wait_for(reader.read(), 3) == BANNER
            await _until(lambda: front.active == 0, timeout=1.5)
            assert (route.silent, front.active) == (1, 0)
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_an_answered_connection_may_be_idle_for_as_long_as_it_likes(monkeypatch):
    """A push channel says nothing for minutes."""
    monkeypatch.setattr(sff, 'ANSWER_S', 0.1)
    monkeypatch.setattr(sff, 'HALF_CLOSE_IDLE_S', 0.1)

    async def go():
        front, route, port, _, servers = await _start()
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            for _ in range(2):
                writer.write(HELLO)
                assert await asyncio.wait_for(reader.readexactly(5 + len(HELLO)), 3) == b'echo:' + HELLO
                await asyncio.sleep(0.4)
            assert (route.silent, route.stale, front.active) == (0, 0, 1)
            writer.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_a_client_that_does_not_read_holds_little(monkeypatch):
    """512 of them held 210 MB of the front with asyncio's own sizes; exit
    allows it 128. The kernel's buffers count too: they are taken from the
    memory every connection of the host shares, and 2.6 MB waited in them for
    one such client before WAITING_MAX."""
    async def go():
        stuck = {}
        real = sff.Front._relay

        async def spy(self, conn, reader, up_reader):
            stuck.update(up_reader=up_reader,
                         sides=(conn.writer.transport, conn.upstream.transport))
            return await real(self, conn, reader, up_reader)
        monkeypatch.setattr(sff.Front, '_relay', spy)
        # more than the kernel's own buffers on loopback take
        _, route, port, _, servers = await _start(upstream=Answers([b'x' * 65536] * 400))
        try:
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
            sock.setblocking(False)
            loop = asyncio.get_running_loop()
            await loop.sock_connect(sock, ('127.0.0.1', port))
            await loop.sock_sendall(sock, HELLO)
            before = -1
            while route.down != before:              # until nothing moves
                before = route.down
                await asyncio.sleep(0.3)
            held = (len(stuck['up_reader']._buffer)
                    + sum(t.get_write_buffer_size() for t in stuck['sides']))
            assert 0 < held <= 200 * 1024
            assert 0 < route.down <= 1024 * 1024     # passed on, so waiting in the kernel
            # A size said out loud stays: without it the kernel grows the
            # target's side with the speed, up to megabytes. Linux doubles it.
            assert stuck['sides'][1].get_extra_info('socket').getsockopt(
                socket.SOL_SOCKET, socket.SO_RCVBUF) == 2 * sff.WAITING_MAX
            sock.close()
        finally:
            await _stop(servers)
    asyncio.run(go())


def test_an_upload_the_target_does_not_take_holds_little():
    """The other direction. Without the limit on the target's socket the front
    took 2.7 MB of one upload nobody read, and one payer's twelve uploads to
    slow sites cut another's download from 47 to 24 Mbit/s (a copy of exit)."""
    async def go():
        target = Deaf()
        _, route, port, _, servers = await _start(upstream=target)
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            assert await _read_line(reader) == BANNER
            writer.write(HELLO + b'x' * (16 * 1024 * 1024))
            assert await asyncio.wait_for(reader.readexactly(2), 3) == b'ok'
            before = -1
            while route.up != before:                # until nothing moves
                before = route.up
                await asyncio.sleep(0.3)
            assert 0 < route.up <= 1024 * 1024
            writer.transport.abort()
        finally:
            target.over.set()
            await _stop(servers)
    asyncio.run(go())


# ----------------------------------------------------------------- CLI --

def _cli(tmp_path, text, *args):
    conf = tmp_path / 'front.conf'
    conf.write_text(text)
    return subprocess.run([sys.executable, '-I', str(SCRIPT), '--config', str(conf), *args],
                          capture_output=True, text=True, timeout=30)


def test_check_prints_the_routes(tmp_path):
    out = _cli(tmp_path, 'route = 0.0.0.0:2443 127.0.0.1:18443 proxy-v2\n'
                         'route = 0.0.0.0:2444 127.0.0.1:443\n', '--check')
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == ['0.0.0.0:2443->127.0.0.1:18443 proxy-v2',
                                       '0.0.0.0:2444->127.0.0.1:443']


def test_a_bad_config_exits_2(tmp_path):
    out = _cli(tmp_path, 'route = localhost:2443 127.0.0.1:443\n', '--check')
    assert out.returncode == 2
    assert 'IP address' in out.stderr


def test_a_missing_config_exits_2(tmp_path):
    out = subprocess.run([sys.executable, '-I', str(SCRIPT), '--config', str(tmp_path / 'none'),
                          '--check'], capture_output=True, text=True, timeout=30)
    assert out.returncode == 2
