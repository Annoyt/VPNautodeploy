"""scripts/unit_agent.py against real docker and the pinned xray image (AGENTS.md
§77): what the unit tests take on trust from the fake.

  * ``new-unit`` gets real keys from the image;
  * the first sync starts a container that xray accepts, as the image's user,
    with its API on the container's own loopback;
  * a user added or removed goes live through the API: the container is not
    restarted, xray holds exactly the bot's list;
  * a changed spec recreates it; a spec whose port is taken rolls back to the
    previous config on the previous port;
  * ``remove-unit`` leaves nothing behind.

No traffic goes through the unit: Reality would need its dest on the
internet. Docker only; CI deselects it (pytest.ini).
"""

import importlib.util
import json
import secrets
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

pytestmark = pytest.mark.requires_docker

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'unit_agent.py'
U1 = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'
U2 = '1f2e3d4c-5b6a-4978-8a6b-5c4d3e2f1a00'


def _load():
    spec = importlib.util.spec_from_file_location('unit_agent_stand', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agent = _load()


def _image_present():
    if not shutil.which('docker'):
        return False
    r = subprocess.run(['docker', 'image', 'inspect', agent.DEFAULT_IMAGE],
                       capture_output=True)
    return r.returncode == 0


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class FakeBot:
    def __init__(self):
        self.lists, self.reports = {}, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok(self, doc):
                b = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                names = parse_qs(urlparse(self.path).query).get('unit', [])
                self._ok({'ok': True, 'units': {n: {'users': [{'uuid': u} for u in outer.lists[n]]}
                                                for n in names if n in outer.lists}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.reports.append(body)
                self._ok({'ok': True, 'acked': [b['id'] for b in body['traffic']]})

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.srv.server_port}'


@pytest.fixture
def stand(tmp_path):
    if not _image_present():
        pytest.skip(f'docker or {agent.DEFAULT_IMAGE} is not here')
    bot = FakeBot()
    name = 'tst' + secrets.token_hex(3)
    env = {'UNIT_SPEC': str(tmp_path / 'units.json'), 'UNIT_STATE_DIR': str(tmp_path / 'state'),
           'UNIT_LOCK': str(tmp_path / 'lock'), 'UNIT_SETTLE_S': '2', 'BOT_URL': bot.url,
           'DPI_REPORT_TOKEN': 't'}
    yield bot, name, env
    subprocess.run(['docker', 'rm', '-f', agent.container_name(name)], capture_output=True)
    bot.srv.shutdown()


def inspect(name):
    out = subprocess.run(['docker', 'inspect', agent.container_name(name)],
                         capture_output=True, text=True).stdout
    c = json.loads(out)[0]
    assert c['HostConfig']['Sysctls'] == dict(v.split('=') for v in agent.SYSCTLS)
    return c['State']['StartedAt'], c['HostConfig']['PortBindings'], c['Config']['User']


def live_users(name):
    out = subprocess.run(['docker', 'exec', agent.container_name(name), 'xray', 'api',
                          'inbounduser', '-s', f'127.0.0.1:{agent.API_PORT}',
                          f'-tag={agent.INBOUND_TAG}'], capture_output=True, text=True).stdout
    return agent.parse_inbound_users(out)


def test_a_unit_from_new_unit_to_remove_unit(stand):
    bot, name, env = stand
    port = free_port()

    def run(*argv):
        return agent.main(list(argv), env=env)

    assert run('new-unit', '--name', name, '--port', str(port), '--dest', 'www.google.com:443',
               '--sni', 'www.google.com', '--no-proxy-protocol') == 0
    (spec,) = agent.load_specs(env['UNIT_SPEC'])
    assert agent.KEY_RE.match(spec['private_key']) and agent.KEY_RE.match(spec['public_key'])

    # the first sync: xray accepts the rendered config, as the image's user
    bot.lists = {name: [U1]}
    assert run('sync') == 0
    started, ports, user = inspect(name)
    assert user == '65532:65532'
    assert ports == {f'{port}/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]}
    assert live_users(name) == {agent.label_for(U1): U1}
    assert bot.reports[-1]['units'][0]['state'] == 'running'

    # users go live through the API: no restart
    bot.lists = {name: [U2]}
    assert run('sync') == 0
    assert inspect(name)[0] == started
    assert live_users(name) == {agent.label_for(U2): U2}

    # a changed spec recreates the container
    doc = json.loads(Path(env['UNIT_SPEC']).read_text())
    doc['units'][0]['short_ids'].append('abcd')
    Path(env['UNIT_SPEC']).write_text(json.dumps(doc))
    assert run('sync') == 0
    started2 = inspect(name)[0]
    assert started2 != started
    assert live_users(name) == {agent.label_for(U2): U2}

    # a port that is taken: back on the previous config and port
    taken = free_port()
    with socket.socket() as blocker:
        blocker.bind(('127.0.0.1', taken))
        blocker.listen()
        doc['units'][0]['port'] = taken
        Path(env['UNIT_SPEC']).write_text(json.dumps(doc))
        assert run('sync') == 1
        _, ports, _ = inspect(name)
        assert ports == {f'{port}/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]}
        assert live_users(name) == {agent.label_for(U2): U2}
        assert run('sync') == 0       # waits: the previous config runs
        assert bot.reports[-1]['units'][0]['state'] == 'spec-failed'

    assert run('remove-unit', '--name', name) == 0
    gone = subprocess.run(['docker', 'inspect', agent.container_name(name)], capture_output=True)
    assert gone.returncode != 0
    assert agent.load_specs(env['UNIT_SPEC']) == []
