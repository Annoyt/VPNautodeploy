"""scripts/xray_user_sync.py against the real panel exit runs, 3x-ui 3.4.0
(AGENTS.md §87): what the unit tests take on trust from the fakes.

  * the fault itself: the bot edits a client's quota through the panel's API,
    and the running xray no longer lets it into Shadowsocks, while Reality does;
  * one run of the script brings it back: xray is the same process, the
    returned user opens a new connection and the panel counts its traffic, a
    download another user started before is whole;
  * a key that does not fit keeps nobody else out, and it is one the real xray
    does not start with: the healthcheck then must not advise a restart;
  * a key the panel turned off is not brought back;
  * the healthcheck's own look (``users_lost`` in scripts/protocol_healthcheck.py)
    reads the panel's real tables and counts the lost.

A closed docker network (``--internal``), the panel's own database file on a
bind mount, no internet. Its addresses are from 11.77.0.0/16: the panel's
default routing blocks private ones. Docker only; CI deselects it (pytest.ini).
"""

import importlib.util
import json
import secrets
import shutil
import sqlite3
import subprocess
import time
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot.services.xui_service import XUIService

pytestmark = pytest.mark.requires_docker

REPO = Path(__file__).resolve().parents[2]
PANEL = 'ghcr.io/mhsanaei/3x-ui:v3.4.0'          # what exit runs
PYTHON = 'python:3.11-slim'
XRAY = '/app/bin/xray-linux-amd64'
SS, REALITY = 'inbound-8444', 'inbound-443'

WEB = r'''
import http.server, time
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        n = int(self.path[1:] or 0)
        self.send_response(200)
        self.send_header("Content-Length", str(n * 20000)); self.end_headers()
        for _ in range(n):
            self.wfile.write(b"x" * 20000); self.wfile.flush(); time.sleep(0.1)
http.server.ThreadingHTTPServer(("0.0.0.0", 80), H).serve_forever()
'''


def _load(script):
    spec = importlib.util.spec_from_file_location(
        script + '_stand', REPO / 'scripts' / f'{script}.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync_mod = _load('xray_user_sync')
LAYER_C = {}
exec(_load('protocol_healthcheck').GUARD_HELPERS, LAYER_C)


def docker(*args, check=True, timeout=90):
    r = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise AssertionError(f'docker {args[:3]}: {r.stderr[-400:]}')
    return r.stdout


def wait(fn, what, timeout=40):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            got = fn()
            if got:
                return got
        except Exception:
            pass
        time.sleep(0.3)
    pytest.fail(f'{what}: not in {timeout} s')


class Stand:
    def __init__(self, tmp):
        self.id = 'usersync-' + secrets.token_hex(3)
        self.tmp, self.names = tmp, []
        self.db_dir = tmp / 'x-ui'
        self.db_dir.mkdir()
        self.state_dir = tmp / 'state'
        self.state_dir.mkdir()
        self.users = {}

    def run(self, name, image, *args, options=()):
        full = f'{self.id}-{name}'
        self.names.append(full)
        docker('run', '-d', '--name', full, '--network', self.id, '--memory', '600m',
               *options, image, *args)
        return full

    def ip(self, name):
        return docker('inspect', '-f', '{{(index .NetworkSettings.Networks "%s").IPAddress}}'
                      % self.id, name).strip()

    def up(self):
        docker('network', 'create', '--internal', '--subnet',
               f'11.77.{secrets.randbelow(250) + 1}.0/24', self.id)
        self.panel = self.run('panel', PANEL, options=(
            '-v', f'{self.db_dir}:/etc/x-ui', '-e', 'XUI_ENABLE_FAIL2BAN=false', '-e', 'TZ=UTC'))
        wait(lambda: (self.db_dir / 'x-ui.db').stat().st_size, 'the panel made its database')
        time.sleep(1)
        password = 'stand-' + secrets.token_hex(4)
        docker('exec', self.panel, '/app/x-ui', 'setting', '-username', 'stand', '-password',
               password, '-port', '2026', '-webBasePath', '/stand/')
        docker('restart', '-t', '3', self.panel)
        self.address = self.ip(self.panel)
        url = f'http://{self.address}:2026'
        wait(lambda: urllib.request.urlopen(url + '/stand/', timeout=2).status == 200,
             'the panel answers')
        self.xui = XUIService(SimpleNamespace(
            XUI_API_URL=url, XUI_USERNAME='stand', XUI_PASSWORD=password, XUI_BASE_PATH='/stand',
            XUI_API_PATH='/stand/panel/api/inbounds', XUI_DB_PATH='', INBOUND_ID=1,
            SS_INBOUND_ID=2, WS_INBOUND_ID=None, WS2_INBOUND_ID=None, SS_USER_SALT='stand-salt',
            API_RELOAD=False))
        self.server_key = sync_mod.base64.b64encode(secrets.token_bytes(16)).decode()
        pair = dict(l.split(':', 1) for l in docker(
            'exec', self.panel, XRAY, 'x25519').splitlines() if ':' in l)
        private = next(v.strip() for k, v in pair.items() if 'rivate' in k)
        self.inbound(443, 'vless', {'clients': [], 'decryption': 'none', 'fallbacks': []}, {
            'network': 'tcp', 'security': 'reality', 'realitySettings': {
                'show': False, 'xver': 0, 'target': '127.0.0.1:9', 'dest': '127.0.0.1:9',
                'serverNames': ['stand.test'], 'privateKey': private, 'shortIds': ['abcd'],
                'settings': {'publicKey': '', 'fingerprint': 'chrome'}},
            'tcpSettings': {'header': {'type': 'none'}}})
        self.inbound(8444, 'shadowsocks', {
            'method': '2022-blake3-aes-128-gcm', 'password': self.server_key,
            'network': 'tcp,udp', 'clients': []},
            {'network': 'tcp', 'security': 'none', 'tcpSettings': {'header': {'type': 'none'}}})
        for name in ('ann', 'bob', 'eve'):
            self.users[name] = str(uuid.uuid4())
            assert self.xui.add_client_sync({
                'id': self.users[name], 'email': self.email(name), 'enable': True,
                'flow': 'xtls-rprx-vision', 'limitIp': 0, 'totalGB': 5 * 2 ** 30,
                'expiryTime': int(time.time() * 1000) + 30 * 86_400_000, 'subId': name})
        assert self.xui._run_sync(self.xui.api.restart_xray())
        wait(lambda: self.let_in(SS) == {'ann', 'bob', 'eve'}, 'everybody is in')

    def inbound(self, port, protocol, settings, stream):
        async def add():
            r = await self.xui.api._authenticated_request(
                'POST', f'http://{self.address}:2026/stand/panel/api/inbounds/add', json={
                    'enable': True, 'remark': protocol, 'listen': '', 'port': port,
                    'protocol': protocol, 'expiryTime': 0, 'total': 0, 'tag': f'inbound-{port}',
                    'settings': json.dumps(settings), 'streamSettings': json.dumps(stream),
                    'sniffing': json.dumps({'enabled': False})})
            return r.status, await r.json()
        status, body = self.xui._run_sync(add())
        assert status == 200 and body.get('success'), body

    @staticmethod
    def email(name):
        return f'{name}@stand.test'

    def let_in(self, tag, box=None):
        out = docker('exec', box or self.panel, XRAY, 'api', 'inbounduser',
                     '--server=127.0.0.1:62789', f'-tag={tag}')
        return {u['email'].split('@')[0] for u in json.loads(out).get('users') or []}

    def xray_pid(self):
        return docker('exec', self.panel, 'pgrep', '-f', 'xray-linux').split()

    def sync(self):
        return sync_mod.Sync({'USER_SYNC_CONTAINER': self.panel,
                              'USER_SYNC_STATE_DIR': str(self.state_dir)}).sync()

    def lost(self):
        """What the healthcheck counts: {tag: (on, lost)}."""
        seen = LAYER_C['users_lost'](
            str(self.db_dir / 'x-ui.db'),
            lambda tag: {self.email(n) for n in self.let_in(tag)}, sleep=lambda s: None)
        return {tag: (n['on'], n['lost']) for tag, n in seen.items()}

    def alone(self):
        """The panel's xray without the panel: its config in a container of
        its own. The panel restarts xray when it sees fit (an edit leaves that
        pending for up to 30 s), and xray would not start with a key that does
        not fit."""
        config = json.loads(docker('exec', self.panel, 'cat', '/app/bin/config.json'))
        config['log'] = {'loglevel': 'warning'}
        path = self.tmp / 'alone.json'
        path.write_text(json.dumps(config))
        path.chmod(0o644)
        box = self.run('alone', PANEL, 'run', '-c', '/c.json',
                       options=('-v', f'{path}:/c.json:ro', '--entrypoint', XRAY))
        wait(lambda: self.let_in(SS, box) == {'ann', 'bob', 'eve'}, 'xray alone is up')
        return box, config

    def counted(self, name):
        """The user's bytes by the panel's own count: the quota goes by it."""
        with closing(sqlite3.connect(f'file:{self.db_dir}/x-ui.db?mode=ro', uri=True)) as db:
            return db.execute('SELECT up + down FROM client_traffics WHERE email = ?',
                              (self.email(name),)).fetchone()[0]

    def state(self):
        return json.loads((self.state_dir / 'state.json').read_text())

    def app(self, name, at=None):
        """The user's app: a SOCKS port that leads into the inbound, the
        panel's or of the container ``at``."""
        name_ = f'{name}-alone' if at else name
        path = self.tmp / f'{name_}.json'
        path.write_text(json.dumps({
            'log': {'loglevel': 'warning'},
            'inbounds': [{'listen': '0.0.0.0', 'port': 1080, 'protocol': 'socks'}],
            'outbounds': [{'protocol': 'shadowsocks', 'settings': {'servers': [{
                'address': self.ip(at) if at else self.address, 'port': 8444,
                'method': '2022-blake3-aes-128-gcm',
                'password': f'{self.server_key}:'
                            f'{self.xui._derive_ss_password(self.users[name])}'}]}}]}))
        path.chmod(0o644)
        return self.ip(self.run(name_, PANEL, 'run', '-c', '/c.json',
                                options=('-v', f'{path}:/c.json:ro', '--entrypoint', XRAY)))

    def download(self, via, n, timeout=60):
        return subprocess.Popen(
            ['curl', '-s', '-m', str(timeout), '-o', '/dev/null', '-w', '%{size_download}',
             '--socks5', f'{via}:1080', f'http://{self.web}/{n}'],
            stdout=subprocess.PIPE, text=True)

    def gets_through(self, via):
        return self.download(via, 1, timeout=5).communicate()[0] == '20000'

    def down(self):
        if self.names:
            # The panel's files on the bind mount are root's.
            docker('exec', f'{self.id}-panel', 'sh', '-c', 'rm -rf /etc/x-ui/*', check=False)
            docker('rm', '-fv', *self.names, check=False)
        docker('network', 'rm', self.id, check=False)


@pytest.fixture(scope='module')
def stand(tmp_path_factory):
    if not (shutil.which('docker') and shutil.which('curl')):
        pytest.skip('needs docker and curl')
    for image in (PANEL, PYTHON):
        if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
            pytest.skip(f'needs the image {image}')
    s = Stand(tmp_path_factory.mktemp('usersync'))
    try:
        s.up()
        s.web = s.ip(s.run('web', PYTHON, 'python3', '-c', WEB))
        yield s
    finally:
        s.down()


def test_the_edit_loses_the_user_and_one_run_brings_it_back(stand):
    ann, bob = stand.app('ann'), stand.app('bob')
    wait(lambda: stand.gets_through(ann) and stand.gets_through(bob), 'both users get through')
    pid = stand.xray_pid()
    whole = stand.download(bob, 200)                     # 20 s, across all of it

    assert stand.xui.sync_client_settings_sync(stand.email('ann'), {'totalGB': 7 * 2 ** 30})
    assert stand.let_in(SS) == {'bob', 'eve'}, 'the fault is gone: does the panel need this script?'
    assert stand.let_in(REALITY) == {'ann', 'bob', 'eve'}
    assert not stand.gets_through(ann)
    assert stand.lost() == {REALITY: (3, 0), SS: (3, 1)}

    assert stand.sync() == 0
    assert stand.let_in(SS) == {'ann', 'bob', 'eve'}
    assert stand.gets_through(ann)
    s = stand.state()
    assert (s['ok'], s['back'], s['lost'], s['wanted']) == (True, 1, {}, 3)
    assert stand.lost() == {REALITY: (3, 0), SS: (3, 0)}
    before = stand.counted('ann')
    assert stand.download(ann, 50).communicate()[0] == '1000000'
    wait(lambda: stand.counted('ann') - before >= 1_000_000, "the returned user's traffic counts")
    assert whole.communicate()[0] == str(200 * 20000)
    assert stand.xray_pid() == pid, 'xray was restarted'


def test_a_key_that_does_not_fit_keeps_nobody_else_out(stand, tmp_path):
    """xray takes such a key, lists its user, and from then on lets nobody new
    in: by its names all would be well. Nor does it start with one."""
    box, config = stand.alone()
    ann = stand.app('ann', at=box)
    wait(lambda: stand.gets_through(ann), 'ann gets through')
    db = tmp_path / 'x-ui.db'
    shutil.copyfile(stand.db_dir / 'x-ui.db', db)

    def run(eves_key):
        with closing(sqlite3.connect(db)) as con, con:
            con.execute('UPDATE clients SET password = ? WHERE email = ?',
                        (eves_key, stand.email('eve')))
        return (sync_mod.Sync({'USER_SYNC_CONTAINER': box, 'USER_SYNC_DB': str(db),
                               'USER_SYNC_STATE_DIR': str(tmp_path)}).sync(),
                LAYER_C['unfit_keys'](str(db)))

    for name in ('ann', 'eve'):
        assert sync_mod.Xray(box).remove(SS, stand.email(name)) is True
    assert sync_mod.Xray(box).remove(SS, stand.email('ann')) is False
    short = sync_mod.base64.b64encode(bytes(8)).decode()
    assert run(short) == (1, 1)
    assert stand.let_in(SS, box) == {'ann', 'bob'} and stand.gets_through(ann)
    assert run(stand.xui._derive_ss_password(stand.users['eve'])) == (0, 0)
    assert stand.let_in(SS, box) == {'ann', 'bob', 'eve'}

    eve = next(c for i in config['inbounds'] if i['tag'] == SS for c in i['settings']['clients']
               if c['email'] == stand.email('eve'))
    long = sync_mod.base64.b64encode(bytes(32)).decode()
    for eve['password'], starts in (('', False), (short, False), ('not base64!', False), (long, True)):
        r = subprocess.run(['docker', 'exec', '-i', box, 'sh', '-c',
                            f'cat > /tmp/c.json; {XRAY} run -test -c /tmp/c.json'],
                           input=json.dumps(config), capture_output=True, text=True, timeout=30)
        assert (r.returncode == 0) is starts, r.stdout[-300:]


def test_a_key_that_is_off_stays_out(stand):
    assert stand.xui.sync_client_settings_sync(stand.email('eve'), {'enable': False})
    assert 'eve' not in stand.let_in(SS)
    stand.sync()
    assert stand.let_in(SS) == {'ann', 'bob'}
    assert stand.state()['wanted'] == 2
    assert stand.lost() == {REALITY: (2, 0), SS: (2, 0)}
