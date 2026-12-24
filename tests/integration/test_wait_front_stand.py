"""Stand for the waiting front on entry (AGENTS.md §86): the real installer,
unit, haproxy config and nft rules in a node of its own with entry's versions
(Ubuntu 24.04: haproxy 2.8, nftables 1.0.9, systemd 255) and stand-ins for the
two services behind it.

What it pins:
  * after the install a client that says nothing hears the first line on 443
    and on 8443, and an ordinary TLS client gets its 3 MB through both; the
    user's address reaches the place of nginx behind 8443;
  * on the wire the SYN-ACK leaves with window 0 and the server's first line
    goes before the client's first byte: that order is what passes the filter;
  * a client whose hello comes in crumbs hears the first line once; one that
    sends nothing is let go, the service never hears of it, and the healthcheck
    counts it in haproxy's log;
  * the node's own programs still reach the services directly, and the front's
    own ports are not a second way in;
  * the healthcheck and --check go through to the services, and say so when
    nothing answers there;
  * nobody is dropped: a connection open before the install and a download
    across a second install both end well;
  * a front that is killed takes its redirect with it and comes back; --remove
    leaves the ports as they were.

Needs docker and the internet (the image is built from Ubuntu's packages);
deselected in CI. A few minutes the first time, under one afterwards.
"""

import importlib.util
import json
import re
import shutil
import socket
import ssl
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = [pytest.mark.requires_docker, pytest.mark.requires_network]

REPO = Path(__file__).resolve().parents[2]
IMAGE = 'nekovpn-wait-front-stand:local'
NAME = 'nekovpn-wait-front-stand'
HELLO = bytes.fromhex('15030100020170')
DOCKERFILE = '''
FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
    systemd systemd-sysv dbus nftables iproute2 python3 openssl haproxy rsyslog \\
    && rm -rf /var/lib/apt/lists/* && systemctl disable haproxy
CMD ["/sbin/init"]
'''
# TLS on 0.0.0.0:443 in shadow-tls's place; the same behind a PROXY v2 header
# on 127.0.0.1:18443 in nginx's. GET /N answers N bytes. Every connection and
# every address from a header is a line of the journal.
SERVICES = r'''
import asyncio, os, socket, ssl
C = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); C.load_cert_chain('/root/cert.pem', '/root/key.pem')
async def web(r, w):
    try:
        n = int((await r.readuntil(b'\r\n\r\n')).split()[1][1:] or 0)
        w.write(b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % n)
        while n > 0: w.write(bytes(min(n, 65536))); n -= 65536; await w.drain()
    except Exception: pass
    finally: w.close()
async def raw(r, w):
    print('connection', flush=True)
    await tie(r, w)
async def behind_header(r, w):
    try: h = await r.readexactly(28)
    except asyncio.IncompleteReadError: return w.close()
    print('user', socket.inet_ntoa(h[16:20]), flush=True)
    await tie(r, w)
async def tie(r, w):
    ur, uw = await asyncio.open_connection('127.0.0.1', 9443)
    async def go(a, b):
        try:
            while d := await a.read(65536): b.write(d); await b.drain()
        except Exception: pass
        b.close()
    await asyncio.gather(go(r, uw), go(ur, w))
async def main():
    for f, port, host, tls in ((web, 9443, '127.0.0.1', C), (raw, 443, '0.0.0.0', None), (behind_header, 18443, '127.0.0.1', None)):
        s = await asyncio.start_server(f, host, port, ssl=tls); asyncio.ensure_future(s.serve_forever())
    print('up', flush=True); await asyncio.Event().wait()
asyncio.run(main())
'''
MAIN_HAPROXY = '''
global
    log /dev/log local0
defaults
    mode tcp
    log global
    option tcplog
    timeout connect 5s
    timeout client 1h
    timeout server 1h
frontend xray_in
    bind *:8443
    bind 127.0.0.1:12443 accept-proxy
    default_backend nginx_decoy
backend nginx_decoy
    server local 127.0.0.1:18443 send-proxy-v2
'''
# (flags, window, bytes of data) of every packet of the front's port, in order
SNIFF = r'''
import socket, struct, sys, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, socket.htons(3)); s.settimeout(0.3)
print('ready', flush=True); end = time.time() + float(sys.argv[2]); port = int(sys.argv[1])
while time.time() < end:
    try: d, a = s.recvfrom(65535)
    except TimeoutError: continue
    if a[0] == 'lo' or d[0] >> 4 != 4 or d[9] != 6: continue
    t = d[(d[0] & 15) * 4:]; sp, dp = struct.unpack('!HH', t[:4])
    if port not in (sp, dp): continue
    n = struct.unpack('!H', d[2:4])[0] - (d[0] & 15) * 4 - (t[12] >> 4) * 4
    print('server' if sp == port else 'client', t[13], struct.unpack('!H', t[14:16])[0], n, flush=True)
'''


def _docker(*args, stdin=None, check=True, timeout=600):
    r = subprocess.run(['docker', *args], input=stdin, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise AssertionError(f'docker {args[:4]}: {(r.stderr or r.stdout).strip()[-800:]}')
    return r


class Node:
    def __init__(self):
        _docker('rm', '-f', NAME, check=False)
        _docker('run', '-d', '--name', NAME, '--privileged', '--cgroupns=private', '--tmpfs', '/run',
                '--tmpfs', '/run/lock', '--memory', '700m', '-v', f'{REPO}:/repo:ro', IMAGE)
        self.wait(lambda: self.sh('systemctl is-system-running', check=False).stdout.strip()
                  in ('running', 'degraded'), 'systemd')
        self.sh('openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=stand '
                '-keyout /root/key.pem -out /root/cert.pem')
        self.sh('cat > /root/services.py', SERVICES)
        self.sh('cat > /etc/haproxy/haproxy.cfg', MAIN_HAPROXY)
        self.sh('systemd-run -q --unit=services python3 -I /root/services.py && systemctl start haproxy')
        self.wait(lambda: 'up' in self.journal(), 'the services')
        self.ip = _docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}',
                          NAME).stdout.strip()

    @staticmethod
    def wait(fn, what, timeout=30):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if fn():
                return
            time.sleep(0.2)
        raise AssertionError(f'{what}: not within {timeout} s')

    def sh(self, command, stdin=None, check=True):
        return _docker('exec', '-i', NAME, 'sh', '-c', command, stdin=stdin or '', check=check, timeout=90)

    def installer(self, *args, check=True):
        return self.sh(' '.join(('bash /repo/scripts/install_wait_front.sh', *args)), check=check)

    def journal(self):
        return self.sh('journalctl -u services -o cat --no-pager').stdout.split('\n')

    def heard(self, port, wait=1.0):
        """What a client that says nothing hears."""
        with socket.create_connection((self.ip, port), 5) as s:
            s.settimeout(wait)
            try:
                return s.recv(64)
            except TimeoutError:
                return b''

    def fetch(self, port, n=3_000_000):
        with _tls(socket.create_connection((self.ip, port), 5)) as s:
            return _get(s, n)


def _tls(sock):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    sock.settimeout(30)
    return ctx.wrap_socket(sock, server_hostname='stand.test')


def _get(s, n, rate=None):
    s.sendall(b'GET /%d HTTP/1.1\r\n\r\n' % n)
    got = b''
    while b'\r\n\r\n' not in got:
        more = s.recv(65536)
        assert more, 'closed before an answer'
        got += more
    size = len(got.split(b'\r\n\r\n', 1)[1])
    while more := s.recv(65536):
        size += len(more)
        if rate:
            time.sleep(len(more) / rate)
    return size


@pytest.fixture(scope='module')
def node():
    if shutil.which('docker') is None or _docker('version', check=False).returncode:
        pytest.skip('docker is not available')
    if _docker('image', 'inspect', IMAGE, check=False).returncode:
        _docker('build', '-q', '-t', IMAGE, '-', stdin=DOCKERFILE)
    n = Node()
    try:
        yield n
    finally:
        _docker('rm', '-f', NAME, check=False)


@pytest.fixture(scope='module')
def front(node):
    """The node with the front on; ``node.before`` is what it was without it."""
    node.before = {port: (node.heard(port, 0.5), node.fetch(port)) for port in (443, 8443)}
    old = _tls(socket.create_connection((node.ip, 443), 5))
    out = node.installer().stdout
    node.across = _get(old, 1000)
    old.close()
    assert 'installed: the front speaks first on 443 and 8443' in out
    return node


def test_the_ports_without_the_front_are_ordinary(front):
    assert front.before == {443: (b'', 3_000_000), 8443: (b'', 3_000_000)}


def test_a_connection_from_before_the_install_goes_on(front):
    assert front.across == 1000


@pytest.mark.parametrize('port', [443, 8443])
def test_the_server_speaks_first_and_an_ordinary_client_gets_through(front, port):
    assert front.heard(port) == HELLO
    assert front.fetch(port) == 3_000_000


def test_the_users_address_reaches_the_subscription_side(front):
    before = len(front.journal())
    front.fetch(8443, 10)
    gateway = front.ip.rsplit('.', 1)[0] + '.1'           # this machine, as the node sees it
    assert f'user {gateway}' in front.journal()[before - 1:]


def test_the_order_on_the_wire(front):
    p = subprocess.Popen(['docker', 'exec', '-i', NAME, 'python3', '-I', '-c', SNIFF, '443', '4'],
                         stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == 'ready'
    front.fetch(443, 10)
    seen = [line.split() for line in p.communicate(timeout=20)[0].splitlines()]
    synack = next(x for x in seen if x[0] == 'server' and int(x[1]) & 0x12 == 0x12)
    assert synack[2] == '0'
    talk = [(x[0], int(x[3])) for x in seen if int(x[3]) > 0]
    assert talk[0] == ('server', len(HELLO)) and talk[1][0] == 'client', talk[:4]


def test_a_hello_in_crumbs_hears_the_first_line_once(front):
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    tls = ctx.wrap_bio(incoming, outgoing, server_hostname='stand.test')

    def step():
        try:
            tls.do_handshake()
            return True
        except ssl.SSLWantReadError:
            return False
    step()
    hello = outgoing.read()
    with socket.create_connection((front.ip, 443), 5) as s:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(10)
        for i in range(40):
            s.sendall(hello[i:i + 1])
            time.sleep(0.01)
        s.sendall(hello[40:])
        heard, done = b'', False
        while not done:
            data = s.recv(65536)
            assert data, 'closed in the middle of the handshake'
            heard += data
            incoming.write(data)
            done = step()
            if out := outgoing.read():
                s.sendall(out)
    assert heard.startswith(HELLO + b'\x16') and heard.count(HELLO) == 1


def test_a_client_that_says_nothing_is_let_go(front):
    before = front.journal().count('connection')
    t = time.monotonic()
    with socket.create_connection((front.ip, 443), 5) as s:
        s.settimeout(40)
        heard = b''
        while data := s.recv(64):
            heard += data
    assert heard == HELLO and 15 < time.monotonic() - t < 30
    assert front.journal().count('connection') == before     # the service never heard of it


def test_the_healthcheck_counts_the_silent_and_nobody_else(front, monkeypatch):
    """haproxy's lines come through journald and rsyslog to the file the
    healthcheck reads; this machine's private address stands for a user."""
    spec = importlib.util.spec_from_file_location('hc_stand', REPO / 'scripts' / 'protocol_healthcheck.py')
    hc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hc)
    monkeypatch.setattr(hc, '_outside', lambda host: host != '127.0.0.1')

    def counted():
        log = front.sh('cat /var/log/haproxy.log').stdout.splitlines()
        return hc.parse_front_log(log, datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1))[:2]
    data, zero = counted()
    front.fetch(8443, 10)
    front.heard(8443)
    front.wait(lambda: counted() == (data + 1, zero + 1), 'one of each in the log', 10)


def test_only_users_connections_go_through_it(front):
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection((front.ip, 2453), 5)
    look = ("import socket; s = socket.create_connection(('127.0.0.1', 443), 3); s.settimeout(1)\n"
            "try: print(s.recv(9))\nexcept TimeoutError: print('silence')")
    assert front.sh('python3 -I -', look).stdout.strip() == 'silence'


LOOK = '''
import importlib.util, json
spec = importlib.util.spec_from_file_location('hc', '/repo/scripts/protocol_healthcheck.py')
hc = importlib.util.module_from_spec(spec); spec.loader.exec_module(hc)
print(json.dumps(hc.collect_wait_front()))
'''


def test_the_look_on_the_node_goes_through_to_the_services(front):
    whole = {'installed': True, 'state': 'active', 'silent': [], 'dead': [], 'unrouted': [], 'held': True}
    assert json.loads(front.sh('python3 -I -', LOOK).stdout) == whole
    front.sh('systemctl stop haproxy')                       # the main one, behind 8443
    try:
        assert json.loads(front.sh('python3 -I -', LOOK).stdout) == {**whole, 'dead': [8443]}
        r = front.installer('--check', check=False)
        assert r.returncode == 1
        assert r.stderr.strip() == 'port 2454 speaks first, but nothing answers TLS behind it'
    finally:
        front.sh('systemctl start haproxy')
    front.wait(lambda: front.installer('--check', check=False).returncode == 0, 'the front whole again', 15)


def test_an_update_drops_nobody(front):
    got = []

    def download():
        with _tls(socket.create_connection((front.ip, 443), 5)) as s:
            got.append(_get(s, 6_000_000, rate=1_500_000))
    t = threading.Thread(target=download)
    t.start()
    time.sleep(1)
    front.installer()
    assert t.is_alive(), 'the download must still be running when the update ends'
    assert front.heard(443) == HELLO
    t.join(60)
    assert got == [6_000_000]


def test_a_killed_front_takes_its_redirect_along_and_returns(front):
    rules = 'nft list table inet nekovpn_wait_front'
    front.sh('systemctl kill -s KILL nekovpn-wait-front')
    front.wait(lambda: front.sh(rules, check=False).returncode != 0, 'the table to go', 5)
    assert front.fetch(443, 1000) == 1000                    # straight to the service
    front.wait(lambda: front.sh(rules, check=False).returncode == 0, 'the front to return', 15)
    assert front.heard(443) == HELLO and front.installer('--check').returncode == 0


def test_z_removed_nothing_is_left(front):
    front.installer('--remove')
    assert front.heard(443, 0.5) == b'' and front.fetch(443) == 3_000_000 == front.fetch(8443)
    left = front.sh('nft list tables; ls /etc/nekovpn-wait-front /etc/systemd/system/nekovpn-wait-front.service; '
                    'ss -Hltn', check=False)
    assert 'nekovpn_wait_front' not in left.stdout and left.stderr.count('No such file') == 2
    assert not re.search(r':245[34] ', left.stdout)
    assert front.installer('--check', check=False).returncode == 1
