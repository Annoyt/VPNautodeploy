"""Stand for the names the provider reads (§85): the bot's own Clash and
sing-box profiles in mihomo and sing-box, in one network namespace with
nothing but loopback, so no packet can leave the machine.

One process plays everybody else:
  * 77.88.8.8 / 77.88.8.1, port 53: DNS in the clear, what the provider reads;
  * 1.1.1.1 / 8.8.8.8, port 443: DNS over HTTPS. A question that came through
    the tunnel arrives from the exit's address;
  * front.example.net:1080: the exit. It is a SOCKS server that takes the place
    of the profile's servers, and it has a NAME, as entry has on prod: the
    client must find it without the tunnel it leads to. Port 1081 there drops
    every SYN: a server the filter has closed;
  * sub.example.net:2096 and radar.example.net:8443: our own pages, the mirror
    behind Cloudflare and entry's own host. They tell whether a request came
    through the exit or directly.

Needs docker and four images, no internet: ``requires_docker``.
"""

import json
import os
import subprocess
import time
from types import SimpleNamespace

import pytest

from bot.services.subscription import SubscriptionService

pytestmark = pytest.mark.requires_docker

ALPINE = 'alpine:3.21'
PYTHON = 'python:3.11-slim'
MIHOMO = 'metacubex/mihomo:v1.19.33'             # the NekoVPN core's base
SINGBOX = 'ghcr.io/sagernet/sing-box:v1.11.15'
EXIT_NAME, EXIT_IP = 'front.example.net', '203.0.113.20'

FOREIGN = ('rutracker.org', 'meduza.io', 'www.bbc.com', 'www.linkedin.com',
           'signal.org', 'en.wikipedia.org')
LISTED = ('www.youtube.com', 'www.instagram.com', 'chatgpt.com')     # a VPN rule names them
RUSSIAN = ('yandex.ru', 'www.gosuslugi.ru')
RU_HOSTED = 'shop-hosted-in-russia.example'      # no list has it, its address is Russian

WORLD = r'''
import base64, http.server, socket, socketserver, ssl, struct, threading
ADDRESS = {"yandex.ru": "77.88.55.60", "www.gosuslugi.ru": "213.59.254.7",
           "shop-hosted-in-russia.example": "77.88.55.61", "front.example.net": "203.0.113.20",
           "sub.example.net": "104.16.0.20", "radar.example.net": "77.88.55.62",
           "www.gstatic.com": "142.250.74.99"}
EXIT = "203.0.113.20"
DIALED = {"1.1.1.1", "8.8.8.8", "104.16.0.20", "77.88.55.62", "142.250.74.99"}

SAY = threading.Lock()

def say(*words):
    with SAY:
        print(" ".join(words), flush=True)

def answer(query):
    at, labels = 12, []
    while query[at]:
        labels.append(query[at + 1:at + 1 + query[at]].decode())
        at += 1 + query[at]
    name, kind = ".".join(labels).lower(), struct.unpack("!H", query[at + 1:at + 3])[0]
    question = query[12:at + 5]
    body = b""
    if kind == 1:
        body = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) \
            + socket.inet_aton(ADDRESS.get(name, "142.250.74.46"))
    return name, query[:2] + struct.pack("!HHHHH", 0x8180, 1, 1 if body else 0, 0, 0) + question + body

class Clear(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        name, reply = answer(data)
        say("CLEAR", name)
        sock.sendto(reply, self.client_address)

class Doh(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def reply(self, query):
        name, body = answer(query)
        say("TUNNEL" if self.client_address[0] == EXIT else "CLEAR", name)
        self.send_response(200)
        self.send_header("Content-Type", "application/dns-message")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        text = self.path.split("dns=", 1)[1].split("&")[0]
        self.reply(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    def do_POST(self):
        self.reply(self.rfile.read(int(self.headers["Content-Length"])))
    def log_message(self, *a):
        pass

class Page(http.server.BaseHTTPRequestHandler):
    """Our own pages, and gstatic, which the groups check the servers with.
    The body is the way the request came, in a form both cores can load as a
    list with nothing in it."""
    protocol_version = "HTTP/1.1"
    def reply(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        way = "TUNNEL" if self.client_address[0] == EXIT else "DIRECT"
        body = b"" if self.path == "/generate_204" else b"payload: []\nproxies: []\nway: " + way.encode()
        self.send_response(200 if body else 204)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
    do_GET = do_HEAD = do_POST = reply
    def log_message(self, *a):
        pass

class Exit(socketserver.StreamRequestHandler):
    """CONNECT only. The resolvers, gstatic and our own pages are really
    dialed, from the exit's own address; any other site is written down and
    the connection ends."""
    def handle(self):
        s = self.connection
        s.recv(1 + 1 + 255)
        s.sendall(b"\x05\x00")
        head = self.rfile.read(4)
        if len(head) < 4:
            return
        if head[3] == 1:
            host = socket.inet_ntoa(self.rfile.read(4))
        else:
            host = self.rfile.read(self.rfile.read(1)[0]).decode()
        port = struct.unpack("!H", self.rfile.read(2))[0]
        if head[1] != 1:
            s.sendall(b"\x05\x07\x00\x01" + b"\0" * 6)
            return
        s.sendall(b"\x05\x00\x00\x01" + b"\0" * 6)
        if ADDRESS.get(host, host) not in DIALED:
            say("EXIT", host)
            return
        up = socket.create_connection((ADDRESS.get(host, host), port), 5, (EXIT, 0))
        def copy(a, b):
            try:
                while True:
                    chunk = a.recv(65536)
                    if not chunk:
                        break
                    b.sendall(chunk)
            except OSError:
                pass
            for x in (a, b):
                try:
                    x.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        back = threading.Thread(target=copy, args=(up, s), daemon=True)
        back.start()
        copy(s, up)
        back.join(5)

socketserver.ThreadingTCPServer.allow_reuse_address = True
socketserver.ThreadingTCPServer.daemon_threads = True
servers = [socketserver.ThreadingUDPServer((ip, 53), Clear) for ip in ("77.88.8.8", "77.88.8.1")]
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
tls.load_cert_chain("/w/cert.pem", "/w/key.pem")
for ip, port, page in (("1.1.1.1", 443, Doh), ("8.8.8.8", 443, Doh), ("142.250.74.99", 443, Page),
                       ("104.16.0.20", 2096, Page), ("77.88.55.62", 8443, Page)):
    web = socketserver.ThreadingTCPServer((ip, port), page)     # HTTPServer looks its own name up
    web.socket = tls.wrap_socket(web.socket, server_side=True, do_handshake_on_connect=False)
    servers.append(web)
servers.append(socketserver.ThreadingTCPServer(("", 1080), Exit))
silent = socket.create_server(("", 1081), backlog=0)       # one connection fills its queue, and
first = socket.create_connection((EXIT, 1081))             # the kernel drops every SYN after it
for server in servers:
    threading.Thread(target=server.serve_forever, daemon=True).start()
say("READY")
threading.Event().wait()
'''

# What an app does. In a fake-ip profile the core knows the name: a name and a
# port, TCP 443 and QUIC. In one that answers with real addresses ("ask"): ask
# for the name first, then connect to the address.
VISIT = r'''
import socket, ssl, struct, sys, threading, time
how, names, quic, pages = sys.argv[1], *(a.split(",") for a in sys.argv[2:5])

def connect(host):
    with socket.create_connection(("127.0.0.1", 7890), 5) as s:
        s.settimeout(8)
        s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\nHost: {host}:443\r\n\r\n".encode())
        try:
            s.recv(200)
            s.sendall(b"x")
            s.recv(10)
        except OSError:
            pass

def udp443(host):
    with socket.create_connection(("127.0.0.1", 7890), 5) as c:
        c.settimeout(3)
        c.sendall(b"\x05\x01\x00")
        c.recv(2)
        c.sendall(b"\x05\x03\x00\x01" + b"\0" * 6)
        port = struct.unpack("!H", c.recv(64)[8:10])[0]
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.sendto(b"\0\0\0\x03" + bytes([len(host)]) + host.encode() + struct.pack("!H", 443)
                 + b"\xc0" + b"\0" * 1199, ("127.0.0.1", port))
        time.sleep(1)

def ask(name):
    query = struct.pack("!HHHHHH", 7, 0x100, 1, 0, 0, 0) \
        + b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0\0\1\0\1"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:
        u.settimeout(8)
        u.sendto(query, ("127.0.0.1", 5353))
        try:
            reply = u.recv(1500)
        except OSError:
            return None
    return socket.inet_ntoa(reply[-4:]) if reply[6:8] != b"\0\0" else None

def visit(name):
    address = ask(name) if how == "ask" else name
    if address:
        connect(address)

def ours(host, port):
    """A refresh, then an SOS: the app gives each address 20 s."""
    trust = ssl.create_default_context(cafile="/w/cert.pem")
    for request in ("GET /sub/t?format=clash", "POST /api/neko/sos/t"):
        began, way = time.time(), "NOWHERE"
        try:
            to = ask(host) if how == "ask" else host
            with socket.create_connection(("127.0.0.1", 7890), 5) as s:
                s.settimeout(20)
                s.sendall(f"CONNECT {to}:{port} HTTP/1.1\r\nHost: {to}:{port}\r\n\r\n".encode())
                s.recv(200)
                with trust.wrap_socket(s, server_hostname=host) as c:
                    c.sendall(f"{request} HTTP/1.1\r\nHost: {host}\r\nContent-Length: 0\r\n"
                              "Connection: close\r\n\r\n".encode())
                    way = b"".join(iter(lambda: c.recv(65536), b"")).decode().rsplit("way: ")[-1]
        except OSError:
            pass
        print(host, request.split()[0], way, "%.1f" % (time.time() - began), flush=True)

jobs = [threading.Thread(target=visit, args=(n,)) for n in names if n]
jobs += [threading.Thread(target=udp443, args=(n,)) for n in quic if n]
jobs += [threading.Thread(target=ours, args=p.split(":")) for p in pages if p]
for job in jobs:
    job.start()
for job in jobs:
    job.join()
'''


def _docker(*args, check=True, errors=False):
    """What the command printed; ``errors``: and its stderr after that."""
    r = subprocess.run(['docker', *args], capture_output=True, text=True)
    if check and r.returncode:
        raise AssertionError(f'docker {args[:3]}: {r.stderr.strip()}')
    return (r.stdout + r.stderr if errors else r.stdout).strip()


def _service(**ours):
    return SubscriptionService(SimpleNamespace(**{**dict(
        BOT_TOKEN='t', WEBAPP_URL='', ENTRY_NODE_IP=EXIT_NAME, ENTRY_NODE_PORT=443,
        REALITY_PUBLIC_KEY='pbk', SNI_VALUE='www.bing.com', SID_VALUE='0123456789abcdef',
        HY2_HOST='', WS_HOST='', STLS_HOST='', SUB_MIRROR_URLS=''), **ours}))


# As prod has them: the mirror is the public address (§81), entry's host is one
# of the mirrors and the address of the servers.
MIRROR, ENTRY = 'sub.example.net:2096', 'radar.example.net:8443'
OURS = dict(SUB_PUBLIC_URL=f'https://{MIRROR}', SUB_MIRROR_URLS=f'https://{ENTRY},https://{MIRROR}',
            ENTRY_PUBLIC_HOST=ENTRY.split(':')[0])


USER = SimpleNamespace(uuid='8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70', email='u1@x', status='demo',
                       lang='ru', chat_id='1')


def _clash(lockdown=False, dns=None, mode='fake-ip', port=1080, **ours):
    """The profile as served, its servers replaced by the stand's exit."""
    p = json.loads(_service(**ours).build_clash_config(USER, ('reality',), lockdown=lockdown))
    p['proxies'] = [{'name': q['name'], 'type': 'socks5', 'server': q['server'], 'port': port,
                     'udp': True} for q in p['proxies']]
    p.update({'mixed-port': 7890, 'log-level': 'info', 'geo-auto-update': False})
    if dns:
        p['dns'] = {k: v for k, v in p['dns'].items() if 'nameserver' not in k} | dns
    p['dns'].update({'enhanced-mode': mode, 'listen': '127.0.0.1:5353'})
    return p


# What the stand needs of the .srs files the profile downloads.
SETS = {'geosite-category-ru': {'domain_suffix': ['ru', 'su', 'xn--p1ai', 'vk.com']},
        'geoip-ru': {'ip_cidr': ['77.88.0.0/18', '213.59.192.0/18']},
        'geosite-youtube': {'domain_suffix': ['youtube.com']},
        'geosite-meta': {'domain_suffix': ['instagram.com']},
        'geosite-openai': {'domain_suffix': ['chatgpt.com']}}


def _singbox(lockdown=False, dns=None, port=1080, **ours):
    p = _service(**ours).build_singbox_config(USER, ('reality',), lockdown=lockdown)
    p['outbounds'] = [
        {'type': 'socks', 'tag': o['tag'], 'server': o['server'], 'server_port': port}
        if o['type'] == 'vless' else o for o in p['outbounds']]
    p['route']['rule_set'] = [
        {'type': 'inline', 'tag': s['tag'],
         'rules': [SETS.get(s['tag'], {'domain_suffix': ['unused.invalid']})]}
        for s in p['route']['rule_set']]
    p['route']['auto_detect_interface'] = False
    p['log'] = {'level': 'info', 'timestamp': False}
    p['inbounds'] = [
        # a client reads the name in the TLS hello: the routes by domain need it
        {'type': 'mixed', 'listen': '127.0.0.1', 'listen_port': 7890, 'sniff': bool(ours)},
        {'type': 'direct', 'listen': '127.0.0.1', 'listen_port': 5353, 'network': 'udp',
         'override_address': '192.0.2.53', 'override_port': 53, 'sniff': True}]
    if dns:
        p['dns'].update(dns)
    return p


class Stand:
    def __init__(self, work, prefix):
        self.work, self.names = work, [f'{prefix}-{n}' for n in ('pod', 'world', 'client')]
        self.pod, self.world, self.client = self.names

    def up(self):
        self.down()
        addresses = '; '.join(f'ip addr add {a}/32 dev lo' for a in
                              ('77.88.8.8', '77.88.8.1', '1.1.1.1', '8.8.8.8', EXIT_IP,
                               '104.16.0.20', '77.88.55.62', '142.250.74.99'))
        _docker('run', '-d', '--name', self.pod, '--network', 'none', '--cap-add', 'NET_ADMIN',
                '--dns', '77.88.8.8', ALPINE, 'sh', '-c',
                f'ip link set lo up; {addresses}; exec sleep 600')
        time.sleep(0.5)
        _docker('run', '-d', '--name', self.world, '--network', f'container:{self.pod}',
                '-v', f'{self.work}:/w:ro', PYTHON, 'python', '-u', '/w/world.py')
        self._until(self.world, 'READY')
        # A connection that breaks leaves a traceback here. Counted together
        # with the names, as it was until 2026-12-25, it hid the first names of
        # the next run: false failures, now and then. Now from the start.
        _docker('exec', self.world, 'sh', '-c', 'seq 40 > /proc/1/fd/2')

    def down(self):
        self._remove(*self.names)

    def _remove(self, *names):
        # -v: mihomo's image keeps its geo files in a volume, 28 MB a run
        _docker('rm', '-f', '-v', *names, check=False)

    def _until(self, container, text, limit=30):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if text in _docker('logs', container, check=False, errors=True):
                return
            time.sleep(0.2)
        pytest.fail(f'{container}: no {text!r} in {limit} s:\n'
                    + _docker('logs', container, check=False, errors=True)[-2000:])

    def start(self, core, profile):
        self._remove(self.client)
        (self.work / 'profile.json').write_text(json.dumps(profile))
        where = {'mihomo': ('/root/.config/mihomo/config.yaml', MIHOMO, ()),
                 'sing-box': ('/w/config.json', SINGBOX, ('run', '-c', '/w/config.json'))}[core]
        _docker('run', '-d', '--name', self.client, '--network', f'container:{self.pod}',
                '-e', 'SSL_CERT_FILE=/ca.pem', '-v', f'{self.work}/cert.pem:/ca.pem:ro',
                '-v', f'{self.work}/profile.json:{where[0]}:ro', where[1], *where[2])
        self._until(self.client, 'Mixed(http+socks) proxy listening' if core == 'mihomo'
                    else 'sing-box started')

    def visit(self, how, names=(), quic=(), pages=()):
        return _docker('run', '--rm', '--network', f'container:{self.pod}',
                       '-v', f'{self.work}:/w:ro', PYTHON, 'python', '/w/visit.py', how,
                       ','.join(names), ','.join(quic), ','.join(pages))

    def ours(self, core, profile, wait):
        """The app's refresh and SOS at each of our addresses: the way they came,
        ``NOWHERE`` when they did not, and the slowest of them in seconds."""
        self.start(core, profile)
        time.sleep(wait)
        rows = [line.split() for line in self.visit('name' if core == 'mihomo' else 'ask',
                                                    pages=(MIRROR, ENTRY)).splitlines()]
        assert len(rows) == 4, rows
        return ({f'{method} {host}': way for host, method, way, _ in rows},
                max(float(seconds) for *_, seconds in rows))

    def run(self, core, profile, how='name'):
        """Open the sites with this profile. The names as the world saw them:
        ``clear`` (the provider), ``tunnel`` (the resolver behind the exit),
        ``exit`` (a connection the exit was asked for)."""
        before = len(_docker('logs', self.world).splitlines())
        self.start(core, profile)
        self.visit(how, names=FOREIGN + LISTED + RUSSIAN + (RU_HOSTED,),
                   quic=LISTED[:2] + RUSSIAN[:1] if how == 'name' else ())
        seen = {'CLEAR': set(), 'TUNNEL': set(), 'EXIT': set()}
        for line in _docker('logs', self.world).splitlines()[before:]:
            kind, _, name = line.partition(' ')
            if kind in seen:
                seen[kind].add(name)
        return SimpleNamespace(**{k.lower(): v for k, v in seen.items()})


@pytest.fixture(scope='module')
def stand(tmp_path_factory):
    try:
        _docker('version')
    except (AssertionError, FileNotFoundError):
        pytest.skip('docker is not available')
    for image in (ALPINE, PYTHON, MIHOMO, SINGBOX):
        if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
            pytest.skip(f'{image} not pulled')
    work = tmp_path_factory.mktemp('dns-stand')
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt',
                    'ec_paramgen_curve:prime256v1', '-nodes', '-days', '2', '-subj', '/CN=stand',
                    '-addext', 'subjectAltName=IP:1.1.1.1,IP:8.8.8.8,DNS:www.gstatic.com,'
                               'DNS:*.example.net',
                    '-keyout', str(work / 'key.pem'), '-out', str(work / 'cert.pem')],
                   check=True, capture_output=True)
    (work / 'key.pem').chmod(0o644)
    (work / 'world.py').write_text(WORLD)
    (work / 'visit.py').write_text(VISIT)
    s = Stand(work, f'dns-stand-{os.getpid()}')
    try:
        s.up()
        yield s
    finally:
        s.down()


# The profile as it was until 2026-12-24.
BEFORE = {'mihomo': {'nameserver': ['77.88.8.8', '77.88.8.1']}, 'sing-box': {'final': 'local'}}


def _open(stand, core, **kw):
    if core == 'mihomo':
        return stand.run(core, _clash(**kw))
    return stand.run(core, _singbox(**kw), how='ask')


@pytest.mark.parametrize('core', ['mihomo', 'sing-box'])
class TestNames:

    def test_only_russian_names_are_read_by_the_provider(self, stand, core):
        seen = _open(stand, core)
        # .ru, VK, Yandex; a site on a Russian address (it goes DIRECT, and the
        # name is in the connection anyway); our own server
        assert seen.clear == {*RUSSIAN, EXIT_NAME} | (
            {RU_HOSTED} if core == 'mihomo' else set())
        assert seen.tunnel >= {*FOREIGN, RU_HOSTED}
        assert not seen.tunnel & set(RUSSIAN)
        if core == 'mihomo':          # it passes the name on; sing-box, the address
            assert seen.exit >= {*FOREIGN, *LISTED}
            assert not seen.exit & {*RUSSIAN, RU_HOSTED}

    def test_the_stand_sees_a_leak(self, stand, core):
        """With the old DNS section the same visits are in the clear: a green
        run above means something."""
        assert _open(stand, core, dns=BEFORE[core]).clear >= set(FOREIGN)

    def test_lockdown_asks_everything_through_the_tunnel(self, stand, core):
        """And finds its own server, which has a name, without the tunnel: the
        sing-box profile did not until 2026-12-24 («DNS query loopback»)."""
        seen = _open(stand, core, lockdown=True)
        assert seen.clear == {EXIT_NAME}
        assert seen.tunnel >= {*FOREIGN, *RUSSIAN, RU_HOSTED}


def test_a_client_that_wants_real_addresses(stand):
    """redir-host, a switch in the app: the core asks for every name itself,
    before any rule. That is what the policy for Russian names is for."""
    seen = stand.run('mihomo', _clash(mode='redir-host'), how='ask')
    assert seen.clear == {*RUSSIAN, RU_HOSTED, EXIT_NAME}
    assert seen.tunnel == {*FOREIGN, *LISTED, RU_HOSTED}


def test_a_run_leaves_no_volume_behind(stand):
    stand.start('mihomo', _clash())
    volume = _docker('inspect', '-f', '{{range .Mounts}}{{.Name}}{{end}}', stand.client)
    assert _docker('volume', 'inspect', volume)
    stand._remove(stand.client)
    assert _docker('volume', 'inspect', volume, check=False) == '[]'


# ---------- The app's way to our own addresses (§85) ----------

def _ways(mirror, entry):
    return {f'{method} {host.split(":")[0]}': way for host, way in ((MIRROR, mirror), (ENTRY, entry))
            for method in ('GET', 'POST')}


@pytest.mark.parametrize('lockdown', [False, True], ids=['normal', 'lockdown'])
@pytest.mark.parametrize('core', ['mihomo', 'sing-box'])
def test_our_own_addresses_open_with_a_dead_tunnel(stand, core, lockdown):
    """The VPN is on and no server answers: a refresh and an SOS go directly.
    Until 2026-12-25 the core asked for our names through that very tunnel, and
    sent the mirror into it."""
    build = _clash if core == 'mihomo' else _singbox
    # the cores give a silent server 5 s before they call it dead
    ways, slowest = stand.ours(core, build(lockdown=lockdown, port=1081, **OURS), wait=6)
    assert ways == _ways('DIRECT', 'DIRECT')
    assert slowest < 20, 'what the app gives one address'


@pytest.mark.parametrize('core', ['mihomo', 'sing-box'])
def test_our_mirror_goes_through_a_live_tunnel(stand, core):
    """So the provider does not see a refresh, and a mirror it has closed still
    answers. entry's own host is a Russian address: directly, as before."""
    build = _clash if core == 'mihomo' else _singbox
    ways, _ = stand.ours(core, build(**OURS), wait=1)
    assert ways == _ways('TUNNEL', 'DIRECT')
