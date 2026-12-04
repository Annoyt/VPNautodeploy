"""VPN's manual picks on a real mihomo core (AGENTS.md §78).

The groups come from ``build_clash_config`` as they are; only the servers
are stand-ins: the server that is down is an HTTP proxy on a port nobody
listens on, every other one is mihomo's own ``direct``. What it pins:

  * a server picked by hand («hy2 → Cascade») that is down hands the
    traffic to Cascade, which runs on the first live server;
  * a bare server name, the pick an older profile left in the app, is not
    accepted by VPN: the app stays on what VPN offers;
  * the old shape, a bare server in a select group, holds a dead server
    (the 04.12 outage, three hours on a dead hy2) — the reason for the
    picks.

Docker and the mihomo image (metacubex/mihomo:v1.19.33); no internet.
"""

import http.server
import importlib.util
import json
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.requires_docker

IMAGE = 'metacubex/mihomo:v1.19.33'
REPO = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


channels = _load('clash_channels_for_stand', REPO / 'tests' / 'integration' / 'test_clash_channels.py')


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def _image_present():
    if not shutil.which('docker'):
        return False
    return subprocess.run(['docker', 'image', 'inspect', IMAGE], capture_output=True).returncode == 0


class _Web(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(204 if self.path.startswith('/204') else 200)
        self.send_header('Content-Length', '0')
        self.end_headers()


@pytest.fixture
def stand(tmp_path):
    if not _image_present():
        pytest.skip(f'docker or {IMAGE} is not here')
    web = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Web)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    name = 'clash-pick-' + secrets.token_hex(3)
    ports = {'mixed': _free_port(), 'api': _free_port(), 'closed': _free_port(),
             'web': web.server_port}

    def start(profile, dead):
        """The profile's groups with stand-in servers; ``dead`` are down."""
        test_url = f"http://127.0.0.1:{ports['web']}/204"
        proxies = [({'name': p['name'], 'type': 'http', 'server': '127.0.0.1',
                     'port': ports['closed']} if p['name'] in dead
                    else {'name': p['name'], 'type': 'direct'}) for p in profile['proxies']]
        groups = []
        for g in profile['proxy-groups']:
            g = {k: v for k, v in g.items() if k not in ('use', 'filter', 'exclude-filter')}
            if 'url' in g:
                g['url'] = test_url
            groups.append(g)
        names = [p['name'] for p in proxies]
        # the old shape, for contrast: a bare server in a select group
        groups.append({'name': 'OLD', 'type': 'select', 'proxies': ['Cascade'] + names})
        conf = {'mixed-port': ports['mixed'], 'external-controller': f"127.0.0.1:{ports['api']}",
                'mode': 'rule', 'log-level': 'warning', 'ipv6': False,
                'hosts': {'old.test': '127.0.0.1'},
                'proxies': proxies, 'proxy-groups': groups,
                'rules': ['DOMAIN,old.test,OLD', 'MATCH,VPN']}
        (tmp_path / 'config.yaml').write_text(json.dumps(conf, ensure_ascii=False))
        r = subprocess.run(['docker', 'run', '-d', '--rm', '--name', name, '--network', 'host',
                            '-v', f'{tmp_path}:/conf', IMAGE, '-d', '/conf', '-f',
                            '/conf/config.yaml'], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        # The API answers a moment before the groups are in: ready = VPN is.
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if api('GET', '/proxies/VPN')[0] == 200:
                    return test_url
            except OSError:
                pass
            time.sleep(0.2)
        logs = subprocess.run(['docker', 'logs', name], capture_output=True, text=True)
        pytest.fail(f'mihomo did not start: {logs.stdout[-800:]} {logs.stderr[-800:]}')

    def api(method, path, body=None):
        req = urllib.request.Request(f"http://127.0.0.1:{ports['api']}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            return e.code, None

    def fetch(host):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(
            {'http': f"http://127.0.0.1:{ports['mixed']}"}))
        try:
            with opener.open(f"http://{host}:{ports['web']}/page", timeout=10) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except OSError:
            return None

    yield start, api, fetch
    subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    web.shutdown()


def _q(name):
    return urllib.parse.quote(name, safe='')


def test_a_dead_server_picked_by_hand_hands_over_to_cascade(stand):
    start, api, fetch = stand
    # nia's profile of 04.12: Cascade = stls first, then hy2; hy2 picked by hand
    profile = channels._build(('stls', 'hy2', 'ws'), user=channels._user('paid'),
                              config=channels._config(**channels.FALLBACK))
    hy2 = channels.NAME['hy2']
    pick = 'hy2 → Cascade'
    test_url = start(profile, dead={hy2})

    status, _ = api('PUT', '/proxies/VPN', {'name': pick})
    assert status == 204
    # what the app does on arrival in a network: test the automatic groups
    for group in ('Cascade', pick):
        api('GET', f'/group/{_q(group)}/delay?url={_q(test_url)}&timeout=2000')

    assert fetch('127.0.0.1') == 200
    _, state = api('GET', f'/proxies/{_q(pick)}')
    assert state['now'] == 'Cascade'
    _, cascade = api('GET', '/proxies/Cascade')
    assert cascade['now'] == channels.NAME['stls']

    # the pick an older profile left in the app: not a member of VPN any more
    status, _ = api('PUT', '/proxies/VPN', {'name': hy2})
    assert status == 400
    _, vpn = api('GET', '/proxies/VPN')
    assert vpn['now'] == pick

    # the old shape: a bare dead server in a select group never falls over
    assert api('PUT', '/proxies/OLD', {'name': hy2})[0] == 204
    api('GET', f'/group/Cascade/delay?url={_q(test_url)}&timeout=2000')
    assert fetch('old.test') != 200


def test_a_live_server_picked_by_hand_is_used(stand):
    start, api, fetch = stand
    profile = channels._build(('stls', 'hy2', 'ws'), user=channels._user('paid'),
                              config=channels._config(**channels.FALLBACK))
    pick = 'hy2 → Cascade'
    test_url = start(profile, dead={channels.NAME['stls']})
    assert api('PUT', '/proxies/VPN', {'name': pick})[0] == 204
    api('GET', f'/group/{_q(pick)}/delay?url={_q(test_url)}&timeout=2000')
    assert fetch('127.0.0.1') == 200
    _, state = api('GET', f'/proxies/{_q(pick)}')
    assert state['now'] == channels.NAME['hy2']
