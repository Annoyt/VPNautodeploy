"""The healthcheck goes the NekoVPN app's way to exit (AGENTS.md §81).

Until 2026-12-24 ``exit_front`` asked systemd whether the front's service is
active, and nothing else: a front with no free slot, one listening on entry's
ports, or a dead unit behind it all read as fine. ``front_look`` runs on exit
in layer C: the front's line, then a TLS handshake on the same connection.

Level 2: the real front (scripts/server_first_front.py) and a TLS server
behind it that reads the PROXY v2 header, as a unit does; real sockets on
loopback, the whole remote script in a real subprocess. No network.
"""

import asyncio
import importlib.util
import json
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from .test_healthcheck_certs import FAKE_FAIL, FAKE_TRIPWIRE, make_ca, make_leaf, write_pair

REPO = Path(__file__).resolve().parents[2]


def _load(name):
    spec = importlib.util.spec_from_file_location(f'{name}_look', str(REPO / 'scripts' / f'{name}.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


hc = _load('protocol_healthcheck')
sff = _load('server_first_front')
G: dict = {}
exec(hc.GUARD_HELPERS, G)          # what layer C runs on exit
NAME = 'www.google.test'
KEY = 'PRIVATE-KEY-MARKER'


class Unit(threading.Thread):
    """What stands behind the front: reads the PROXY v2 header, then answers
    a TLS handshake (``tls``), says nothing (``silent``) or hangs up
    (``closes``), as a Reality unit does when its destination is dead."""

    def __init__(self, pair, kind='tls', port=0):
        super().__init__(daemon=True)
        self.kind = kind
        self.sock = socket.create_server(('127.0.0.1', port))
        self.port = self.sock.getsockname()[1]
        self.headers, self.names, self.held = [], [], []
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(*pair)
        self.ctx.sni_callback = lambda _s, name, _c: self.names.append(name)
        self.start()

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    def serve(self, conn):
        try:
            conn.settimeout(10)
            self.headers.append(conn.recv(28, socket.MSG_WAITALL))
            if self.kind == 'closes':
                conn.close()
            elif self.kind == 'silent':
                self.held.append(conn)
            else:
                with self.ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)
        except OSError:
            pass

    def stop(self):
        # close() alone leaves the port open while accept() waits on it
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()
        self.join(5)
        for conn in self.held:
            conn.close()


class Front:
    """The real front on a loop of its own."""

    def __init__(self, target, **limits):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        text = f'route = 127.0.0.1:0 127.0.0.1:{target} proxy-v2\n' + ''.join(
            f'{k} = {v}\n' for k, v in limits.items())
        config = sff.parse_config(text.replace(':0 ', f':{free_port()} '))
        self.port = config.routes[0].listen[1]
        self.front, self.servers = self.call(sff.start(config))

    def call(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def stop(self):
        async def down():
            for server in self.servers:
                server.close()
            for task in list(self.front._tasks):
                task.cancel()
            await asyncio.sleep(0.05)
        self.call(down())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@pytest.fixture(scope='module')
def pair(tmp_path_factory):
    ca = make_ca()
    return write_pair(str(tmp_path_factory.mktemp('unit')), make_leaf(ca, [NAME]), ca[0])


@pytest.fixture
def spec(tmp_path):
    path = tmp_path / 'units.json'
    path.write_text(json.dumps({'units': [
        {'name': 'other', 'server_names': ['other.test'], 'private_key': KEY},
        {'name': 'rt1', 'server_names': [NAME, 'second.test'], 'private_key': KEY}]}))
    return str(path)


@pytest.fixture
def stand(pair):
    made = []

    def make(kind='tls', **limits):
        unit = Unit(pair, kind)
        front = Front(unit.port, **limits)
        made.extend([front, unit])
        return front, unit
    yield make
    for thing in made:
        thing.stop()


def look(front, spec, unit='rt1', **kw):
    kw = {'within': 0, 'limit': 1.5, 'gap': 0.05, **kw}
    return G['front_look'](front if isinstance(front, int) else front.port, unit, spec, **kw)


class TestLook:

    def test_a_living_way(self, stand, spec):
        front, unit = stand()
        assert look(front, spec) == {'state': 'ok'}
        # as the app comes: through the front (its PROXY header), to the unit's name
        assert len(unit.headers) == 1 and unit.headers[0].startswith(sff.PROXY_V2_SIG)
        assert unit.names == [NAME]

    def test_nothing_listens_on_the_apps_port(self, spec):
        got = look(free_port(), spec)
        assert (got['state'], got['at']) == ('fail', 'connect') and 'Refused' in got['error']

    def test_no_free_slot(self, stand, spec):
        front, _ = stand(max_conns=1)
        # From another address: one's own older connection would make room.
        with socket.create_connection(('127.0.0.1', front.port), timeout=5,
                                      source_address=('127.0.0.2', 0)) as held:
            assert held.recv(3) == b'SSH'
            got = look(front, spec)
        assert (got['state'], got['at']) == ('fail', 'banner')
        assert got['error']

    def test_a_dead_unit(self, stand, spec):
        front, unit = stand()
        unit.stop()
        got = look(front, spec)
        assert (got['state'], got['at'], got['error']) == ('fail', 'banner', 'closed without the line')

    @pytest.mark.parametrize('kind', ['silent', 'closes'])
    def test_a_unit_whose_destination_is_dead(self, stand, spec, kind):
        front, unit = stand(kind)
        began = time.monotonic()
        got = look(front, spec, limit=0.4, within=1)
        assert (got['state'], got['at']) == ('fail', 'tls') and got['error']
        assert len(unit.headers) >= 2                  # it pages: one try is not enough
        assert time.monotonic() - began < 2.5          # and layer C waits for it no longer

    def test_a_unit_that_is_being_recreated_pages_nobody(self, stand, spec, pair):
        """The agent takes the container away for seconds (a changed spec)."""
        front, unit = stand()
        unit.stop()
        back = []
        threading.Timer(0.8, lambda: back.append(Unit(pair, port=unit.port))).start()
        try:
            assert look(front, spec)['state'] == 'fail'        # away at the first try
            assert look(front, spec, within=8) == {'state': 'ok'}
        finally:
            for one in back:
                one.stop()

    def test_a_front_that_never_ends_its_line_is_no_front(self, spec):
        with socket.create_server(('127.0.0.1', 0)) as srv:
            def chatter():
                conn, _ = srv.accept()
                with conn:
                    try:
                        conn.sendall(b'x' * 1000)
                        time.sleep(0.3)
                    except OSError:
                        pass
            threading.Thread(target=chatter, daemon=True).start()
            got = look(srv.getsockname()[1], spec)
        assert (got['state'], got['at']) == ('fail', 'tls')

    def test_a_unit_exit_does_not_have(self, stand, spec):
        front, unit = stand()
        got = look(front, spec, unit='rt9')
        assert (got['state'], got['at']) == ('fail', 'unit') and unit.headers == []

    def test_the_agents_file_not_read_is_not_looked(self, tmp_path):
        assert look(1, str(tmp_path / 'missing')) == {'state': 'error', 'error': 'units: FileNotFoundError'}
        bad = tmp_path / 'units.json'
        bad.write_text('{"units": [{"name": "rt1", "private_key": "' + KEY)
        got = look(1, str(bad))
        assert got['state'] == 'error' and KEY not in json.dumps(got)


def run_layer_c(tmp_path, spec, front):
    """The whole remote script as exit's python3 gets it, under fake tools."""
    fakebin = tmp_path / 'bin'
    fakebin.mkdir()
    fakes = {name: FAKE_FAIL for name in ('docker', 'iptables', 'journalctl', 'openssl', 'free', 'ss')}
    fakes['systemctl'] = '#!/bin/sh\n[ "$1 $2" = "is-active server-first-front" ] && echo active\n'
    for name in ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'telinit'):
        fakes[name] = FAKE_TRIPWIRE
    for name, body in fakes.items():
        path = fakebin / name
        path.write_text(body)
        path.chmod(0o755)
    p = subprocess.run([sys.executable, '-'], input=hc.layer_c_script('www.bing.com', front),
                       capture_output=True, text=True, timeout=120,
                       env={'PATH': f'{fakebin}:/usr/bin:/bin', 'FAKE_STATE': str(tmp_path),
                            'NEKO_ACME_HOME': str(tmp_path / 'no-acme'), 'NEKO_UNITS_SPEC': spec,
                            'NEKO_FRONT_LOOK_S': '1'})
    assert not (tmp_path / 'tripwire.log').exists()
    assert KEY not in p.stdout and KEY not in p.stderr
    c = hc.parse_exit_json(p.stdout)
    assert c['ok'], (p.stdout[-300:], p.stderr[-300:])
    return c


class TestLayerC:

    def test_the_way_is_open(self, stand, spec, tmp_path):
        front, _ = stand()
        where = {'port': front.port, 'unit': 'rt1'}
        c = run_layer_c(tmp_path, spec, where)
        assert c['services'][hc.FRONT_UNIT] == 'active' and c['front_look'] == {'state': 'ok'}
        assert hc.exit_front_verdict(c, {'exit_front': where}) == ([], [])

    def test_a_running_front_on_another_port_is_a_finding(self, spec, tmp_path, stand):
        """What a first run of the installer on exit without --exit leaves."""
        stand()
        where = {'port': free_port(), 'unit': 'rt1'}
        c = run_layer_c(tmp_path, spec, where)
        [f], unjudged = hc.exit_front_verdict(c, {'exit_front': where})
        assert unjudged == [] and f"порт {where['port']} не открывается" in f['title']

    def test_without_the_settings_nobody_goes_there(self, spec, tmp_path):
        c = run_layer_c(tmp_path, spec, None)
        assert c['front_look'] == {}

    def test_the_settings_reach_the_script(self, monkeypatch):
        sent = []
        monkeypatch.setattr(hc, '_run', lambda argv, timeout, stdin=None: (
            sent.append(stdin) or (1, '', 'no ssh here')))
        where = {'port': 10022, 'unit': 'rt1'}
        mirror = {'host': 'sub.test', 'port': 2096}
        monkeypatch.setattr(hc, 'collect_env', lambda: {'ok': True, 'exit_front': where,
                                                        'exit_mirror': mirror})
        for name in ('collect_layer_a', 'collect_hy2_fresh'):
            monkeypatch.setattr(hc, name, lambda: {})
        monkeypatch.setattr(hc, 'collect_layer_b', lambda env: {})
        hc.collect_all('www.bing.com')
        assert sent == [hc.layer_c_script('www.bing.com', where, mirror)]
        assert "FRONT_LOOK = {'port': 10022, 'unit': 'rt1'}" in sent[0]
        assert "MIRROR_LOOK = {'host': 'sub.test', 'port': 2096}" in sent[0]
