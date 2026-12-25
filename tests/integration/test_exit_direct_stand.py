"""Stand: NekoVPN straight to exit (AGENTS.md §81) — the profile's own server
through the real front and a real unit, TCP and UDP.

    mihomo (the profile's exit-sf server) -> a helper that waits for the
    server's line, as the app does -> scripts/server_first_front.py, PROXY v2
    -> xray with the config scripts/unit_agent.py renders -> an echo server

What only this shows: the front, the unit's PROXY v2 and Reality, and the
proxy the bot writes fit together, and UDP (calls) passes, which ShadowTLS
never carried. Needs Docker, the agent's xray image and mihomo's; no internet.
"""

import json
import os
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import uuid as uuidlib
from pathlib import Path

import pytest

from .test_server_first_profile import MARKER, SF, _config, _text, _user
from .test_unit_agent_stand import agent, free_port

pytestmark = pytest.mark.requires_docker

REPO = Path(__file__).resolve().parents[2]
MIHOMO = 'metacubex/mihomo:v1.19.33'
SNI = 'dest.example.com'


def docker(*argv, timeout=60):
    return subprocess.run(['docker', *argv], capture_output=True, text=True, timeout=timeout)


def wait_started(name, seconds=30):
    """Until xray listens. Its port says nothing about that: docker's proxy
    answers there before, then hangs up, and the first request is lost."""
    end = time.time() + seconds
    while time.time() < end:
        out = docker('logs', name)
        if ' started' in out.stdout + out.stderr:
            return
        time.sleep(0.1)
    raise AssertionError(f'{name} did not start: {out.stdout[-400:]}{out.stderr[-400:]}')


def wait_port(port, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        try:
            socket.create_connection(('127.0.0.1', port), timeout=0.3).close()
            return
        except OSError:
            time.sleep(0.1)
    raise AssertionError(f'nothing listens on {port}')


def pipe(a, b):
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for s in (a, b):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class Helper(threading.Thread):
    """The app's side (client repo, core/neko_server_first.go): connect, wait
    for the server's line, drop it, hand the connection over."""

    def __init__(self, front):
        super().__init__(daemon=True)
        self.front, self.banners = front, []
        self.sock = socket.create_server(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]

    def run(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.one, args=(client,), daemon=True).start()

    def one(self, client):
        up = socket.create_connection(('127.0.0.1', self.front), timeout=5)
        line = b''
        while not line.endswith(b'\n'):
            line += up.recv(1)
        up.settimeout(None)
        self.banners.append(line)
        threading.Thread(target=pipe, args=(client, up), daemon=True).start()
        pipe(up, client)


def tls_dest(host, tmp_path):
    """Reality's dest: any TLS 1.3 server with h2; the client never sees its name."""
    key, crt = tmp_path / 'd.key', tmp_path / 'd.crt'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt',
                    'ec_paramgen_curve:prime256v1', '-nodes', '-days', '2', '-subj', f'/CN={SNI}',
                    '-addext', f'subjectAltName=DNS:{SNI}', '-keyout', str(key), '-out', str(crt)],
                   check=True, capture_output=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.set_alpn_protocols(['h2', 'http/1.1'])
    ctx.load_cert_chain(str(crt), str(key))
    srv = socket.create_server((host, 0))

    def one(raw):
        try:
            with ctx.wrap_socket(raw, server_side=True) as s:
                s.settimeout(5)
                s.recv(4096)
        except OSError:
            pass

    def loop():
        while True:
            try:
                raw, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(raw,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return srv


def echo(host):
    """One port, TCP and UDP: what comes goes back with 'echo:' before it."""
    tcp = socket.create_server((host, 0))
    port = tcp.getsockname()[1]
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind((host, port))

    def on_tcp():
        while True:
            try:
                c, _ = tcp.accept()
            except OSError:
                return
            c.sendall(b'echo:' + c.recv(4096))
            c.close()

    def on_udp():
        while True:
            try:
                data, peer = udp.recvfrom(4096)
            except OSError:
                return
            udp.sendto(b'echo:' + data, peer)
    for f in (on_tcp, on_udp):
        threading.Thread(target=f, daemon=True).start()
    return port, (tcp, udp)


@pytest.fixture
def chain(tmp_path):
    if not shutil.which('docker') or not shutil.which('openssl'):
        pytest.skip('no docker or openssl here')
    for image in (agent.DEFAULT_IMAGE, MIHOMO):
        if docker('image', 'inspect', image).returncode:
            pytest.skip(f'{image} is not here')
    gateway = docker('network', 'inspect', 'bridge', '--format',
                     '{{(index .IPAM.Config 0).Gateway}}').stdout.strip()
    tag, uid = secrets.token_hex(3), str(uuidlib.uuid4())
    names, closers = [f'tst-direct-unit-{tag}', f'tst-direct-app-{tag}'], []
    front = None
    try:
        dest = tls_dest(gateway, tmp_path)
        closers.append(dest)
        out = docker('run', '--rm', '--network', 'none', agent.DEFAULT_IMAGE, 'x25519').stdout
        keys = {k.strip().lower(): v.strip() for k, _, v in (x.partition(':') for x in out.splitlines())}
        spec = agent.check_spec({
            'name': 'rt1', 'kind': 'vless-reality', 'port': free_port(),
            'dest': f'{gateway}:{dest.getsockname()[1]}', 'server_names': [SNI],
            'private_key': keys['privatekey'],
            'public_key': keys.get('password (publickey)') or keys['publickey'],
            'short_ids': [secrets.token_hex(8), secrets.token_hex(8)]})
        cfg = agent.render(spec, {agent.label_for(uid): uid})
        # The echo server is on this machine: let the stand's unit reach a
        # private address. Nothing else of the config is touched.
        cfg['outbounds'][0]['settings']['finalRules'] = [{'action': 'allow'}]
        cfg['routing']['rules'] = [r for r in cfg['routing']['rules'] if 'ip' not in r]
        unit_dir = tmp_path / 'unit'
        unit_dir.mkdir()
        os.chmod(tmp_path, 0o755)
        (unit_dir / 'config.json').write_text(json.dumps(cfg))
        os.chmod(unit_dir / 'config.json', 0o644)
        # on docker's bridge and with the buffers of a real unit, as on exit
        r = docker('run', '-d', '--name', names[0], '-p', f"{gateway}:{spec['port']}:{spec['port']}/tcp",
                   *(a for v in agent.SYSCTLS for a in ('--sysctl', v)),
                   '-v', f'{unit_dir}:/etc/xray:ro', agent.DEFAULT_IMAGE, 'run', '-c', '/etc/xray/config.json')
        assert r.returncode == 0, r.stderr
        wait_started(names[0])

        front_port = free_port()
        conf = tmp_path / 'front.conf'
        example = (REPO / 'systemd' / 'nekovpn-sf-front-exit.conf.example').read_text()
        assert 'route = 0.0.0.0:10022 172.17.0.1:19461 proxy-v2\n' in example
        conf.write_text(example.replace('0.0.0.0:10022', f'127.0.0.1:{front_port}')
                        .replace('172.17.0.1:19461', f"{gateway}:{spec['port']}"))
        front = subprocess.Popen([sys.executable, '-I', str(REPO / 'scripts' / 'server_first_front.py'),
                                  '--config', str(conf)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        wait_port(front_port)
        helper = Helper(front_port)
        helper.start()
        closers.append(helper.sock)

        user = _user()
        user.uuid = uid
        public = agent.public_params(spec)
        profile = json.loads(_text(('stls', 'hy2'), _config(**SF), user=user, server_first=True,
                                   exit_server={'host': '203.0.113.40', 'port': 10022,
                                                'sni': public['sni'][0], 'public_key': public['pbk'],
                                                'short_id': public['sids'][1], 'flow': public['flow']}))
        proxy = next(p for p in profile['proxies'] if p['name'] == 'u1-exit-sf')
        # What the app's core does with a marked server: dial it through the helper.
        assert proxy.pop(MARKER) is True
        proxy.update(server='127.0.0.1', port=helper.port)
        mixed = free_port()
        app = tmp_path / 'app'
        app.mkdir()
        (app / 'config.yaml').write_text(json.dumps({
            'mixed-port': mixed, 'bind-address': '127.0.0.1', 'allow-lan': False, 'mode': 'rule',
            'log-level': 'warning', 'ipv6': False, 'proxies': [proxy],
            'rules': [f"MATCH,{proxy['name']}"]}))
        r = docker('run', '-d', '--name', names[1], '--network', 'host',
                   '-v', f'{app}:/root/.config/mihomo', MIHOMO)
        assert r.returncode == 0, r.stderr
        wait_port(mixed)
        port, socks = echo(gateway)
        closers.extend(socks)
        yield {'mixed': mixed, 'gateway': gateway, 'echo': port, 'helper': helper, 'names': names}
    finally:
        if front:
            front.kill()
        docker('rm', '-f', *names)
        for c in closers:
            c.close()


def socks5(mixed, command, host, port):
    s = socket.create_connection(('127.0.0.1', mixed), timeout=8)
    s.settimeout(8)
    s.sendall(b'\x05\x01\x00')
    assert s.recv(2) == b'\x05\x00'
    s.sendall(b'\x05' + command + b'\x00\x01' + socket.inet_aton(host) + struct.pack('>H', port))
    return s, s.recv(64)


def test_tcp_and_udp_pass_from_the_profile_to_the_unit(chain):
    s, reply = socks5(chain['mixed'], b'\x01', chain['gateway'], chain['echo'])
    assert reply[1] == 0
    s.sendall(b'over tcp')
    assert s.recv(100) == b'echo:over tcp', docker('logs', chain['names'][1]).stdout[-600:]
    s.close()

    control, reply = socks5(chain['mixed'], b'\x03', '0.0.0.0', 0)
    relay = struct.unpack('>H', reply[8:10])[0]
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.settimeout(3)
    came = 0
    for i in range(10):
        body = f'call packet {i} '.encode() + b'x' * 900
        udp.sendto(b'\0\0\0\x01' + socket.inet_aton(chain['gateway'])
                   + struct.pack('>H', chain['echo']) + body, ('127.0.0.1', relay))
        try:
            came += udp.recvfrom(4096)[0].endswith(b'echo:' + body)
        except socket.timeout:
            pass
    control.close()
    assert came >= 9, f'{came} of 10 packets came back'
    # every connection waited for the front's line, exit's sshd by its look
    assert chain['helper'].banners and set(chain['helper'].banners) == {
        b'SSH-2.0-OpenSSH_10.0p2 Debian-7+deb13u2\r\n'}
