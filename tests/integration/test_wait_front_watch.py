"""The healthcheck's look at the waiting front (AGENTS.md §86, 2026-12-24).

On entry's 443 and 8443 the server has to speak first, or ordinary clients in
Russia (Clash Mi on an iPhone, FlClash, Karing) do not connect. The front that
does it is an haproxy and an nft table of its own, and users' whole way in on
these ports goes through it. Layer B asks the front itself
(``collect_wait_front``): does it speak first, does the service behind it
answer, do the rules lead to it. It pages ``entry_front:wait``
(``wait_front_verdict``).

Level 2: the healthcheck script loaded by its path; the front's ports are real
sockets, the answers of systemctl and nft are the ones entry gives (systemd
255, nftables 1.0.9); the real pager over real sqlite for the bot's side.
"""

import importlib.util
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from bot.core.database import Database

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

REPO = Path(__file__).resolve().parents[2]
HELLO = bytes.fromhex('15030100020170')
# `nft list table inet nekovpn_wait_front` on entry's nftables 1.0.9
RULES = '''table inet nekovpn_wait_front {
	chain to_front {
		type nat hook prerouting priority dstnat - 10; policy accept;
		tcp flags != syn / fin,syn,rst,ack accept
		meta nfproto ipv4 iifname != "lo" fib daddr type local tcp dport 443 counter packets 51 bytes 3060 redirect to :2453
		meta nfproto ipv4 iifname != "lo" fib daddr type local tcp dport 8443 counter packets 0 bytes 0 redirect to :2454
	}

	chain own_ports {
		type filter hook input priority filter; policy accept;
		iifname != "lo" tcp dport { 2453, 2454 } ct original proto-dst != { 443, 8443 } reject with tcp reset
	}

	chain hold {
		type filter hook output priority 300; policy accept;
		tcp sport { 2453, 2454 } tcp flags syn,ack / syn,ack tcp window set 0 counter packets 53 bytes 3180
	}
}
'''
NO_TABLE = 'Error: No such file or directory\nlist table inet nekovpn_wait_front\n'


def _hc():
    path = REPO / 'scripts' / 'protocol_healthcheck.py'
    spec = importlib.util.spec_from_file_location('protocol_healthcheck_wait', str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _host(hc, monkeypatch, enabled='enabled\n', active='active\n', nft=(0, RULES, '')):
    """The answers of the host's tools; anything else asked fails the test."""
    def run(cmd, timeout, stdin=None):
        if cmd == ['systemctl', 'is-enabled', 'nekovpn-wait-front']:
            return (0 if enabled == 'enabled\n' else 4), enabled, ''
        if cmd == ['systemctl', 'is-active', 'nekovpn-wait-front']:
            return (0 if active == 'active\n' else 3), active, ''
        if cmd == ['nft', 'list', 'table', 'inet', 'nekovpn_wait_front']:
            return nft
        raise AssertionError(cmd)
    monkeypatch.setattr(hc, '_run', run)


class _Port:
    """One listener on loopback that says ``pieces`` and then waits."""

    def __init__(self, *pieces):
        self.sock = socket.create_server(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.pieces = pieces
        self.heard = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            for piece in self.pieces:
                conn.sendall(piece)
            conn.settimeout(5)
            try:
                self.heard.append(conn.recv(100))
            except OSError:
                pass


class TestTheFirstLine:

    def test_heard_without_a_word_from_us(self):
        hc = _hc()
        assert hc.WAIT_FRONT_HELLO == HELLO
        whole, cut = _Port(HELLO), _Port(HELLO[:3], HELLO[3:])
        assert hc._speaks_first(whole.port, 3) and hc._speaks_first(cut.port, 3)

    def test_anything_else_is_not_the_front(self):
        hc = _hc()
        assert not hc._speaks_first(_Port().port, 0.3)                 # an ordinary server waits
        assert not hc._speaks_first(_Port(b'SSH-2.0-x\r\n').port, 0.3)
        assert not hc._speaks_first(_Port(HELLO[:4]).port, 0.3)
        with socket.create_server(('127.0.0.1', 0)) as s:
            free = s.getsockname()[1]
        assert not hc._speaks_first(free, 0.3)                         # nobody there


class _Front:
    """The front in one thread: its first line to everybody, then whatever
    ``behind`` does with the connection."""

    def __init__(self, behind):
        self.sock = socket.create_server(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, args=(behind,), daemon=True).start()

    def _serve(self, behind):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    conn.sendall(HELLO)
                    behind(conn)
                except OSError:
                    pass


def _installers_look(port):
    """``ask`` in scripts/install_wait_front.sh: the same look before the
    front is left on, run as the installer runs it."""
    script = (REPO / 'scripts' / 'install_wait_front.sh').read_text()
    code = script.split("<<'PY'", 1)[1].split('\n', 1)[1].split('\nPY\n', 1)[0]
    return subprocess.run([sys.executable, '-I', '-', str(port)], input=code, text=True,
                          capture_output=True, timeout=30, check=True).stdout.strip()


@pytest.mark.parametrize('look', [
    pytest.param(lambda port: _hc()._ask_front(port, 3), id='healthcheck'),
    pytest.param(_installers_look, id='installer')])
class TestAnOrdinaryClient:

    def test_through(self, tmp_path, look):
        """OpenSSL's client reads the front's first line as a warning and goes on."""
        cert, key = str(tmp_path / 'c.pem'), str(tmp_path / 'k.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                        '-nodes', '-days', '2', '-subj', '/CN=decoy.test', '-keyout', key, '-out', cert],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        names = []
        ctx.sni_callback = lambda _s, name, _c: names.append(name)
        front = _Front(lambda conn: ctx.wrap_socket(conn, server_side=True).recv(1))
        assert look(front.port) == 'ok'
        assert names == ['ya.ru']                       # a name shadow-tls serves (STLS_SNI)

    def test_nobody_behind_the_front(self, look):
        assert look(_Front(lambda conn: None).port) == 'dead'             # closed at once
        assert look(_Front(lambda conn: conn.recv(9999)).port) == 'dead'  # heard and gone

    def test_no_first_line(self, look):
        with socket.create_server(('127.0.0.1', 0)) as s:
            free = s.getsockname()[1]
        assert look(free) == 'silent'


class TestCollector:

    def test_a_working_front(self, monkeypatch):
        hc = _hc()
        _host(hc, monkeypatch)
        asked = []
        got = hc.collect_wait_front(ask=lambda port: asked.append(port) or 'ok', sleep=None)
        assert asked == [2453, 2454]
        assert got == {'installed': True, 'state': 'active', 'silent': [], 'dead': [],
                       'unrouted': [], 'held': True}

    @pytest.mark.parametrize('word', ['not-found\n', 'disabled\n', 'masked\n'])
    def test_not_installed(self, monkeypatch, word):
        hc = _hc()
        _host(hc, monkeypatch, enabled=word)
        assert hc.collect_wait_front(ask=None) == {'installed': False}

    def test_the_faults(self, monkeypatch):
        hc = _hc()
        # stopped: systemd took the table away with it
        _host(hc, monkeypatch, active='failed\n', nft=(1, '', NO_TABLE))
        assert hc.collect_wait_front(ask=lambda port: 'silent', sleep=lambda s: None) == {
            'installed': True, 'state': 'failed', 'silent': [443, 8443], 'dead': [],
            'unrouted': [443, 8443], 'held': False}
        # one port hangs, one rule was lost, the window rule too
        lost = '\n'.join(row for row in RULES.splitlines()
                         if 'dport 8443' not in row and 'window' not in row)
        _host(hc, monkeypatch, nft=(0, lost, ''))
        got = hc.collect_wait_front(ask={2453: 'silent', 2454: 'dead'}.get, sleep=lambda s: None)
        assert (got['silent'], got['dead'], got['unrouted'], got['held']) == ([443], [8443], [8443], False)
        # a rule that leads elsewhere is no rule
        _host(hc, monkeypatch, nft=(0, RULES.replace('to :2453', 'to :24530'), ''))
        assert hc.collect_wait_front(ask=lambda port: 'ok')['unrouted'] == [443]

    def test_a_service_that_restarts_is_asked_once_more(self, monkeypatch):
        hc = _hc()
        _host(hc, monkeypatch)
        words, slept = iter(['ok', 'dead', 'ok', 'ok']), []
        got = hc.collect_wait_front(ask=lambda port: next(words), sleep=slept.append)
        assert (got['silent'], got['dead'], slept) == ([], [], [hc.WAIT_FRONT_RETRY_S])
        words = iter(['ok', 'dead', 'ok', 'dead'])
        assert hc.collect_wait_front(ask=lambda port: next(words), sleep=slept.append)['dead'] == [8443]
        assert next(words, None) is None

    def test_not_looked(self, monkeypatch):
        hc = _hc()
        _host(hc, monkeypatch, enabled='')                              # systemctl said nothing
        assert hc.collect_wait_front(ask=None) is None
        _host(hc, monkeypatch, nft=(-1, '', 'timeout after 10s: nft list table'))
        assert hc.collect_wait_front(ask=None) is None
        _host(hc, monkeypatch, nft=(1, '', 'Error: Operation not permitted'))
        assert hc.collect_wait_front(ask=None) is None

    def test_layer_b_carries_it(self, monkeypatch):
        hc = _hc()
        monkeypatch.setattr(hc, '_run', lambda cmd, timeout, stdin=None: (0, '', ''))
        for name in ('collect_ssh_relay', 'collect_entry_tunnels', 'collect_entry_front'):
            monkeypatch.setattr(hc, name, lambda: None)
        seen = {'installed': False}
        monkeypatch.setattr(hc, 'collect_wait_front', lambda: seen)
        assert hc.collect_layer_b()['wait_front'] is seen

        def broken():
            raise RuntimeError('no python socket today')
        monkeypatch.setattr(hc, 'collect_wait_front', broken)
        b = hc.collect_layer_b()
        assert b['ok'] is True and b['wait_front'] is None


def seen(**over):
    return {'wait_front': {'installed': True, 'state': 'active', 'silent': [], 'dead': [],
                           'unrouted': [], 'held': True, **over}}


class TestVerdict:

    def test_a_working_front_and_none_at_all_say_nothing(self):
        hc = _hc()
        assert hc.WAIT_FRONT_KEY == 'entry_front:wait'
        assert hc.wait_front_verdict(seen()) == ([], [])
        assert hc.wait_front_verdict({'wait_front': {'installed': False}}) == ([], [])

    def test_not_looked_keeps_the_key(self):
        hc = _hc()
        for b in ({}, {'wait_front': None}, {'wait_front': 'x'}, {'wait_front': {}},
                  {'wait_front': {'installed': 'yes'}}, seen(silent=None), seen(unrouted='443'),
                  seen(dead=None)):
            assert hc.wait_front_verdict(b) == ([], ['entry_front:wait']), b

    @pytest.mark.parametrize('fault,words', [
        ({'state': 'failed'}, 'служба failed'),
        ({'silent': [443]}, 'сервер не говорит первым на :443'),
        ({'dead': [8443]}, 'за приёмом не отвечает служба :8443'),
        ({'unrouted': [443, 8443]}, 'мимо приёма идут :443, :8443'),
        ({'held': False}, 'клиент не ждёт сервера'),
    ])
    def test_every_fault_pages_by_itself(self, fault, words):
        hc = _hc()
        found, unjudged = hc.wait_front_verdict(seen(**fault))
        assert unjudged == [] and len(found) == 1
        f = found[0]
        assert (f['key'], f['layer'], f['severity']) == ('entry_front:wait', 'b', 'critical')
        assert words in f['title'] and '§86' in f['title']
        assert 'install_wait_front.sh --check' in f['next']

    def test_the_report_and_the_unjudged_keys(self):
        hc = _hc()

        def layers(front, b_ok=True):
            b = {'ok': b_ok, 'services': {'shadow-tls': 'active', 'haproxy': 'active'},
                 'containers': {}, 'nat_prerouting': [], 'tunnels': [],
                 'ssh_relay': {'port': None, 'state': None}, **front}
            return {'a': {'ok': False}, 'b': b, 'c': {'ok': False}}
        down = seen(state='failed', silent=[443, 8443], unrouted=[443, 8443], held=False)
        assert 'entry_front:wait' in [f['key'] for f in hc.findings_for(layers(down))]
        assert 'entry_front:wait' not in hc.unjudged_for(layers(down))
        assert 'entry_front:wait' in hc.unjudged_for(layers({'wait_front': None}))
        assert 'entry_front:wait' not in [f['key'] for f in hc.findings_for(layers(down, b_ok=False))]
        assert 'entry_front:wait: entry: приём обычных клиентов' in hc.render_human(hc.assess(layers(down)))


def test_the_bot_pages_it(tmp_path):
    from .test_adviser import _manager, _report, _texts
    hc = _hc()
    db = Database(str(tmp_path / 'bot.db'))
    mgr = _manager(db)
    _report(db, findings=hc.wait_front_verdict(seen(state='failed'))[0])
    mgr.run_once()
    assert mgr._state['healthcheck:entry_front:wait'].open
    assert any('приём обычных клиентов на :443 и :8443 не работает' in t for t in _texts(mgr))
