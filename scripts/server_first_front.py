#!/usr/bin/env python3
"""The server-first front on ENTRY (IMPROVEMENT_PLAN G4, AGENTS.md §62) and on
EXIT, in front of a unit (§81).

Since 2026-11-19 a filter in front of entry drops every connection from Russia
in which the client sends first: the TCP handshake completes, and the
client's first data (a TLS ClientHello, a QUIC packet, an SSH client's
banner) never arrives. A connection in which the server speaks first passes
both ways: checked from a Russian network with an SSH-like banner, a TLS
handshake after it and a 50-KB download.

This front speaks first. On accept it opens its target, writes one banner
line to the client and then pipes both ways, byte for byte. The NekoVPN app
reads and drops that line, then starts its usual Reality or ShadowTLS
handshake (client repo, core/neko_server_first.go). A route marked
``proxy-v2`` first sends its target a PROXY v2 header with the user's
address: haproxy's ``accept-proxy`` bind takes the address from it, so exit
still sees the user, not 127.0.0.1.

Stdlib only. The config is a file of ``key = value`` lines, read as data:

    banner = SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.20
    route = 0.0.0.0:2443 127.0.0.1:12443 proxy-v2
    route = 0.0.0.0:2444 127.0.0.1:443
    max_conns = 4096
    max_per_ip = 1365

    server_first_front.py --config FILE           run
    server_first_front.py --config FILE --check   validate, print the routes

A clean end of one direction is passed on as a half-close, and the other
direction goes on while it moves data. Once it has been idle for
HALF_CLOSE_IDLE_S, both sides are closed: a client's FIN usually means it
has gone, and neither shadow-tls nor haproxy (no ``timeout client-fin``)
closes its own side soon after one.

The ports are open to the whole internet, and the slots are few on exit (512:
the unit behind it has 96 MB). What keeps a stranger from holding them all:

* one address has at most ``max_per_ip`` of them, a third of ``max_conns``
  by default. A connection over that is let in, and the one of the same
  address that has been silent for longest is closed instead. A phone on a
  bad link opens new ones while its dead ones are still counted here: on
  2026-12-25 one opened 1830 within ten minutes and held about 770. All the
  users together had held 126 at most in the six days before, usually 7;
* a connection the target has not answered within ANSWER_S is closed. The
  app starts its handshake the moment it has the banner; a stranger who says
  nothing held a slot for 70 s (the Reality destination hangs up after 10,
  then the half-close wait below).

Nothing is logged per user: a summary line every five minutes (accepted,
active, refused for want of a slot, capped by address, failed, silent, stale,
bytes per route) goes to the journal.
"""
import argparse
import asyncio
import collections
import ipaddress
import socket
import struct
import sys
import time

DEFAULT_CONFIG = '/etc/nekovpn-sf-front.conf'
# entry's own sshd, the banner checked from Russia on 2026-11-19
DEFAULT_BANNER = 'SSH-2.0-OpenSSH_9.6p1 Ubuntu-3ubuntu13.20'
DEFAULT_MAX_CONNS = 4096
MAX_CONNS_LIMIT = 100000
# The client reads at most 255 bytes up to the line feed (the app's limit).
BANNER_MAX = 253
CONNECT_TIMEOUT_S = 5.0
# Of max_conns, what one address may hold when the config does not say.
PER_IP_SHARE = 3
# How long the target may stay without a word after the banner. Phones give an
# attempt up after about 10 s, and on a bad link the first word can take most
# of that: on entry at least 35 came 5 to 10 s after the SYN in twelve hours of
# 2026-12-25. Under 10 s all the same: www.google.com, the unit's Reality
# destination, hangs up on a silent connection after 10.2 s, and the
# half-close wait would start then.
ANSWER_S = 9.0
# What one connection may hold in this process when its client does not read:
# asyncio's own defaults (64 KB of stream, 256 KB a read) made 210 MB of 512
# such connections, with 128 MB allowed on exit; these make about 90.
CHUNK = 16384
READ_MAX = 32768
# And what it may hold in the kernel, where the socket buffers of all
# connections share one limit (78 MB on exit). A client slower than the target
# used to fill megabytes on both sockets here, and past two thirds of the limit
# the kernel squeezes everybody: on a copy of exit, one user's 8 downloads cut
# another user's from 47 to 4 Mbit/s (§81). These bound the bytes waiting here
# for a slow client; the bytes on their way to it stay up to the kernel, so a
# far client's speed does not depend on them.
WAITING_MAX = 131072
STATS_EVERY_S = 300
# A dead peer of a long-lived tunnel is found in about seven minutes.
KEEPALIVE = (300, 30, 4)
# After one side's FIN, the other direction may stay idle this long (up to
# twice this) before both sides are closed and the route's ``stale`` grows.
# Keepalive cannot tell: both peers are alive and answer its probes.
HALF_CLOSE_IDLE_S = 60

PROXY_V2_SIG = b'\r\n\r\n\x00\r\nQUIT\n'


class ConfigError(ValueError):
    pass


class Route:
    def __init__(self, listen, target, proxy_v2=False):
        self.listen = listen
        self.target = target
        self.proxy_v2 = proxy_v2
        self.accepted = 0
        self.active = 0
        self.refused = 0
        self.capped = 0  # closed for a newer one: the address had its share
        self.failed = 0
        self.silent = 0  # closed by the front: the target never answered
        self.stale = 0   # closed by the front: half-closed, then idle
        self.up = 0
        self.down = 0

    def label(self) -> str:
        return f'{hostport(self.listen)}->{hostport(self.target)}' + (' proxy-v2' if self.proxy_v2 else '')


class Config:
    def __init__(self, banner: bytes, routes, max_conns: int, max_per_ip=None):
        self.banner = banner
        self.routes = routes
        self.max_conns = max_conns
        self.max_per_ip = max_per_ip or max(1, max_conns // PER_IP_SHARE)


def hostport(addr) -> str:
    host, port = addr
    return f'[{host}]:{port}' if ':' in host else f'{host}:{port}'


def parse_hostport(text: str):
    """``IPv4:port`` or ``[IPv6]:port``. A name is refused: the front must not
    depend on a resolver, and its targets are local."""
    text = text.strip()
    if text.startswith('['):
        host, sep, port = text[1:].partition(']:')
    else:
        host, sep, port = text.rpartition(':')
        if ':' in host:
            sep = ''
    if not sep:
        raise ConfigError(f'{text!r}: expected IPv4:port or [IPv6]:port')
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        raise ConfigError(f'{text!r}: the host must be an IP address') from None
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ConfigError(f'{text!r}: the port must be 1-65535')
    return host, int(port)


def check_banner(value: str) -> str:
    if not 1 <= len(value) <= BANNER_MAX:
        raise ConfigError(f'the banner must be 1-{BANNER_MAX} characters')
    if any(not 0x20 <= ord(ch) <= 0x7e for ch in value):
        raise ConfigError('the banner must be printable ASCII on one line')
    return value


def parse_config(text: str) -> Config:
    banner = DEFAULT_BANNER
    max_conns = DEFAULT_MAX_CONNS
    max_per_ip = None
    routes = []
    listens = set()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep:
            raise ConfigError(f'line {n}: expected key = value')
        key, value = key.strip().lower(), value.strip()
        if key == 'banner':
            banner = check_banner(value)
        elif key in ('max_conns', 'max_per_ip'):
            if not value.isdigit() or not 1 <= int(value) <= MAX_CONNS_LIMIT:
                raise ConfigError(f'line {n}: {key} must be 1-{MAX_CONNS_LIMIT}')
            if key == 'max_conns':
                max_conns = int(value)
            else:
                max_per_ip = int(value)
        elif key == 'route':
            parts = value.split()
            if len(parts) not in (2, 3) or (len(parts) == 3 and parts[2] != 'proxy-v2'):
                raise ConfigError(f'line {n}: route = LISTEN TARGET [proxy-v2]')
            listen, target = parse_hostport(parts[0]), parse_hostport(parts[1])
            if listen in listens:
                raise ConfigError(f'line {n}: {hostport(listen)} is listed twice')
            listens.add(listen)
            routes.append(Route(listen, target, proxy_v2=len(parts) == 3))
        else:
            raise ConfigError(f'line {n}: unknown key {key!r}')
    if not routes:
        raise ConfigError('no route')
    return Config(banner.encode('ascii') + b'\r\n', routes, max_conns, max_per_ip)


def _plain(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 6 and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def proxy_v2_header(src, dst) -> bytes:
    """The PROXY v2 header for a TCP connection from ``src`` to ``dst``
    (``(ip, port)`` each). Two address families that do not match (which a
    dual-stack listener could give) make a LOCAL header without addresses:
    haproxy then logs the front's own address, never a wrong one."""
    s, d = _plain(src[0]), _plain(dst[0])
    if s.version != d.version:
        return PROXY_V2_SIG + b'\x20\x00\x00\x00'
    family = b'\x11' if s.version == 4 else b'\x21'
    body = s.packed + d.packed + struct.pack('!HH', src[1], dst[1])
    return PROXY_V2_SIG + b'\x21' + family + struct.pack('!H', len(body)) + body


def _tune(writer, target=False) -> None:
    """``target``: the socket towards the route's target, not the client's.
    A download waits in its receive buffer and in the client's send queue, an
    upload in its send queue."""
    sock = writer.get_extra_info('socket')
    if sock is None:
        return
    try:
        if target:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, WAITING_MAX)
        if hasattr(socket, 'TCP_NOTSENT_LOWAT'):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NOTSENT_LOWAT, WAITING_MAX)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, 'TCP_KEEPIDLE'):
            idle, interval, count = KEEPALIVE
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, idle)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, interval)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, count)
    except OSError:
        pass


def _abort(writer) -> None:
    if writer is None:
        return
    try:
        writer.transport.abort()
    except Exception:
        pass


class Conn:
    """One open connection: what ends it, and when it last carried anything."""
    __slots__ = ('route', 'address', 'task', 'writer', 'upstream', 'last', 'counted')

    def __init__(self, route: Route, address, task, writer):
        self.route = route
        self.address = address
        self.task = task
        self.writer = writer
        self.upstream = None
        self.last = time.monotonic()
        self.counted = True

    def drop(self) -> None:
        for end in (self.writer, self.upstream):
            if end is not None:
                _abort(end)
        self.task.cancel()


class Front:
    def __init__(self, config: Config):
        self.config = config
        self.active = 0
        # Every open connection's task, held until it ends. asyncio's server
        # holds that task only through the client socket's protocol, and the
        # loop holds the protocol only while it polls the socket. Once the
        # client had half-closed, nothing else held the task, its pipes or
        # the target's reader. The garbage collector then destroyed them
        # while the target's answer was still on its way: "Task was destroyed
        # but it is pending!", about 5000 a day on entry (2026-11-23, §62).
        self._tasks = set()
        self._held = collections.defaultdict(set)   # connections open per address

    def _leave(self, conn: Conn) -> None:
        """Off the books, once: when it ends, or when it is told to."""
        if not conn.counted:
            return
        conn.counted = False
        self.active -= 1
        conn.route.active -= 1
        held = self._held[conn.address]
        held.discard(conn)
        if not held:
            del self._held[conn.address]

    async def handle(self, route: Route, reader, writer) -> None:
        peer = writer.get_extra_info('peername')
        # A client that hung up before this ran has no name left.
        address = peer[0] if peer else None
        held = self._held.get(address, ())
        if len(held) >= self.config.max_per_ip:
            # Refusing the new one would leave a phone with nothing until its
            # dead ones are found, up to seven minutes later (KEEPALIVE).
            oldest = min(held, key=lambda conn: conn.last)
            oldest.route.capped += 1
            self._leave(oldest)
            oldest.drop()
        if self.active >= self.config.max_conns:
            route.refused += 1
            _abort(writer)
            return
        task = asyncio.current_task()
        conn = Conn(route, address, task, writer)
        self._tasks.add(task)
        self.active += 1
        self._held[address].add(conn)
        route.accepted += 1
        route.active += 1
        upstream = None
        try:
            if peer is None:
                route.failed += 1
                return
            local = writer.get_extra_info('sockname')
            _tune(writer)
            try:
                up_reader, upstream = await asyncio.wait_for(
                    asyncio.open_connection(*route.target, limit=CHUNK), CONNECT_TIMEOUT_S)
            except (OSError, asyncio.TimeoutError):
                # No banner for a dead target: the app moves on to its next
                # server at once instead of starting a handshake into nothing.
                route.failed += 1
                return
            conn.upstream = upstream
            _tune(upstream, target=True)
            for transport in (upstream.transport, writer.transport):
                # asyncio's selector transport reads this much at once; it is
                # no part of its public interface, and without it a stuck
                # connection only costs more memory.
                if hasattr(transport, 'max_size'):
                    transport.max_size = READ_MAX
            if route.proxy_v2:
                upstream.write(proxy_v2_header(peer[:2], local[:2]))
            writer.write(self.config.banner)
            await self._relay(conn, reader, up_reader)
        finally:
            self._leave(conn)
            self._tasks.discard(task)
            for w in (writer, upstream):
                if w is not None:
                    try:
                        w.close()
                    except Exception:
                        pass

    async def _relay(self, conn: Conn, reader, up_reader) -> None:
        """Both directions. Until the target has said something, ANSWER_S at
        a time, whoever hung up meanwhile. Then, while both are open, there
        is no limit (keepalive finds a dead peer). Once one has ended, the
        other goes on while it moves data; when it has been idle for
        HALF_CLOSE_IDLE_S, both sides are aborted, so a buffer stuck on a
        peer that does not read is dropped too."""
        route, writer, upstream = conn.route, conn.writer, conn.upstream
        moved = {'up': 0, 'down': 0}   # bytes of this connection
        pipes = (
            asyncio.create_task(self._pipe(conn, reader, upstream, 'up', writer, moved)),
            asyncio.create_task(self._pipe(conn, up_reader, writer, 'down', upstream, moved)),
        )
        try:
            rest = set(pipes)
            while rest:
                seen = sum(moved.values())
                timeout = (ANSWER_S if not moved['down'] else
                           None if len(rest) == len(pipes) else HALF_CLOSE_IDLE_S)
                done, rest = await asyncio.wait(rest, timeout=timeout,
                                                return_when=asyncio.FIRST_COMPLETED)
                for pipe in done:
                    pipe.result()   # an error no pipe expects is not lost
                if done:
                    continue
                if not moved['down']:
                    route.silent += 1
                elif sum(moved.values()) == seen:
                    route.stale += 1
                else:
                    continue        # it still moves
                _abort(writer)
                _abort(upstream)
                return
        finally:
            for pipe in pipes:
                pipe.cancel()

    @staticmethod
    async def _pipe(conn: Conn, src, dst, way: str, other, moved) -> None:
        """One direction. A clean end is passed on as a half-close, so the
        other direction finishes its answer; a broken one aborts both."""
        try:
            while True:
                data = await src.read(CHUNK)
                if not data:
                    break
                conn.last = time.monotonic()
                setattr(conn.route, way, getattr(conn.route, way) + len(data))
                moved[way] += len(data)
                dst.write(data)
                await dst.drain()
            if dst.can_write_eof():
                dst.write_eof()
            else:
                _abort(dst)
        except (OSError, ConnectionError, asyncio.IncompleteReadError, RuntimeError):
            _abort(dst)
            _abort(other)


def log(*parts) -> None:
    print(time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime()), *parts, flush=True)


async def start(config: Config):
    """Listen on every route; returns the front and the servers (a test
    reads the bound ports from them)."""
    front = Front(config)
    servers = []
    for route in config.routes:
        server = await asyncio.start_server(
            lambda r, w, route=route: front.handle(route, r, w),
            route.listen[0], route.listen[1], reuse_address=True, backlog=1024,
            limit=CHUNK)
        servers.append(server)
    return front, servers


async def run(config: Config) -> None:
    front, servers = await start(config)
    for route in config.routes:
        log('listening', route.label())
    while True:
        await asyncio.sleep(STATS_EVERY_S)
        log('active', front.active, '|', ' | '.join(
            f'{r.label()}: accepted={r.accepted} active={r.active} refused={r.refused}'
            f' capped={r.capped} failed={r.failed} silent={r.silent} stale={r.stale}'
            f' up={r.up}B down={r.down}B' for r in config.routes))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='server-first front (AGENTS.md §62)')
    parser.add_argument('--config', default=DEFAULT_CONFIG)
    parser.add_argument('--check', action='store_true', help='validate the config and exit')
    args = parser.parse_args(argv)
    try:
        with open(args.config, encoding='utf-8') as f:
            config = parse_config(f.read())
    except (OSError, UnicodeDecodeError, ConfigError) as e:
        print(f'{args.config}: {e}', file=sys.stderr)
        return 2
    if args.check:
        for route in config.routes:
            print(route.label())
        return 0
    try:
        asyncio.run(run(config))
    except OSError as e:
        print(f'cannot listen: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
