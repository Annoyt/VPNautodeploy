"""scripts/cf_dns.py — the service's A records in Cloudflare (AGENTS.md §80).

The script runs for real, as on exit (fed on stdin to ``python3 -I -``),
against a fake Cloudflare API on loopback. What is pinned: ``set`` changes the
address and nothing else; ``show`` changes nothing; a name with no A record or
with several is skipped and the run says so; the token never reaches the
output; nothing but an IPv4 address and plain names gets that far.
"""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'cf_dns.py'
TOKEN = 'test-token-marker-0000'


class FakeCloudflare:
    def __init__(self, records):
        self.records = records          # id -> record
        self.calls = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _auth(self):
                if self.headers.get('Authorization') != f'Bearer {TOKEN}':
                    self._send(403, {'success': False, 'errors': [{'code': 9109, 'message': 'bad token'}]})
                    return False
                return True

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                outer.calls.append(('GET', u.path, q))
                if not self._auth():
                    return
                if u.path == '/zones':
                    zones = [{'id': 'zone1', 'name': 'nekoweather.xyz'}] if q.get('name') == 'nekoweather.xyz' else []
                    return self._send(200, {'success': True, 'result': zones})
                if u.path == '/zones/zone1/dns_records':
                    found = [r for r in outer.records.values()
                             if r['type'] == q.get('type') and r['name'] == q.get('name')]
                    return self._send(200, {'success': True, 'result': found})
                self._send(404, {'success': False, 'errors': [{'code': 7003, 'message': 'no route'}]})

            def do_PATCH(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.calls.append(('PATCH', self.path, body))
                if not self._auth():
                    return
                rid = self.path.rsplit('/', 1)[-1]
                outer.records[rid] = {**outer.records[rid], **body}
                self._send(200, {'success': True, 'result': outer.records[rid]})

        self.httpd = HTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.httpd.server_port}'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def rec(rid, name, ip, proxied, ttl=1, rtype='A'):
    return rid, {'id': rid, 'type': rtype, 'name': f'{name}.nekoweather.xyz', 'content': ip,
                 'proxied': proxied, 'ttl': ttl, 'comment': f'kept {rid}'}


@pytest.fixture
def cf(tmp_path):
    records = dict([rec('r1', 'radar', '157.22.231.40', False), rec('r2', 'cdn', '157.22.231.40', True),
                    rec('r3', 'mqtt', '157.22.231.40', False), rec('r4', 'sub', '84.75.76.109', True),
                    rec('r5', 'twice', '192.0.2.1', False), rec('r6', 'twice', '192.0.2.2', False),
                    rec('r7', 'radar', '2001:db8::1', False, rtype='AAAA')])
    fake = FakeCloudflare(records)
    conf = tmp_path / 'account.conf'
    conf.write_text(f"SAVED_CF_Account_ID='acct'\nSAVED_CF_Token='{TOKEN}'\nLOG_LEVEL=1\n")
    fake.conf = conf
    yield fake
    fake.close()


def run(cf, *args):
    """As on exit: the script on stdin, its arguments after '-'."""
    env = {'PATH': '/usr/bin:/bin', 'CF_API_BASE': cf.base, 'CF_ACCOUNT_CONF': str(cf.conf)}
    p = subprocess.run([sys.executable, '-I', '-', *args], input=SCRIPT.read_text(),
                       capture_output=True, text=True, timeout=30, env=env)
    assert TOKEN not in p.stdout and TOKEN not in p.stderr
    return p


def patches(cf):
    return [c for c in cf.calls if c[0] == 'PATCH']


def test_set_moves_entrys_names_and_keeps_everything_else(cf):
    p = run(cf, 'set', '203.0.113.7', 'radar', 'cdn', 'mqtt')
    assert p.returncode == 0, p.stderr
    assert [c[2] for c in patches(cf)] == [{'content': '203.0.113.7'}] * 3
    for rid, proxied in (('r1', False), ('r2', True), ('r3', False)):
        r = cf.records[rid]
        assert r['content'] == '203.0.113.7' and r['proxied'] is proxied
        assert r['ttl'] == 1 and r['comment'] == f'kept {rid}'
    assert cf.records['r4']['content'] == '84.75.76.109'       # exit's name untouched
    assert cf.records['r7']['content'] == '2001:db8::1'        # only A records
    assert 'radar.nekoweather.xyz: 157.22.231.40 proxied=False ttl=1' in p.stdout
    assert '  -> 203.0.113.7 proxied=True ttl=1' in p.stdout


def test_set_to_the_same_address_writes_nothing(cf):
    p = run(cf, 'set', '157.22.231.40', 'radar')
    assert p.returncode == 0 and patches(cf) == []


def test_show_changes_nothing(cf):
    p = run(cf, 'show', 'radar', 'sub')
    assert p.returncode == 0, p.stderr
    assert patches(cf) == []
    assert p.stdout.splitlines() == ['radar.nekoweather.xyz: 157.22.231.40 proxied=False ttl=1',
                                     'sub.nekoweather.xyz: 84.75.76.109 proxied=True ttl=1']


@pytest.mark.parametrize('name, said', [('twice', '2 A records'), ('nope', '0 A records')])
def test_a_name_without_exactly_one_record_is_skipped_and_said(cf, name, said):
    p = run(cf, 'set', '203.0.113.7', name, 'radar')
    assert p.returncode == 1
    assert f'{name}.nekoweather.xyz: {said}, skipped' in p.stdout
    assert [c[1] for c in patches(cf)] == ['/zones/zone1/dns_records/r1']    # the rest still goes


@pytest.mark.parametrize('args', [
    ['set', '203.0.113', 'radar'], ['set', '2001:db8::1', 'radar'], ['set', 'radar'],
    ['set', '203.0.113.7'], ['show'], ['delete', 'radar'], [],
    ['set', '203.0.113.7', 'radar.nekoweather.xyz'], ['show', '../zones'], ['show', 'a b'],
])
def test_only_an_ipv4_and_plain_names_get_anywhere(cf, args):
    p = run(cf, *args)
    assert p.returncode == 2
    assert cf.calls == []


def test_a_wrong_token_is_an_error_that_does_not_print_it(cf):
    cf.conf.write_text("SAVED_CF_Token='another-token-1111'\n")
    p = run(cf, 'show', 'radar')
    assert p.returncode == 1
    assert 'error:' in p.stderr and '9109' in p.stderr
    assert 'another-token-1111' not in p.stdout + p.stderr


def test_no_token_in_the_file_is_an_error(cf):
    cf.conf.write_text("LOG_LEVEL=1\n")
    p = run(cf, 'show', 'radar')
    assert p.returncode == 1 and 'no SAVED_CF_Token' in p.stderr
    assert cf.calls == []


def test_the_token_file_is_data_not_a_script(cf, tmp_path):
    marker = tmp_path / 'ran'
    cf.conf.write_text(f"SAVED_CF_Token='{TOKEN}'\ntouch {marker}\n$(touch {marker})\n")
    p = run(cf, 'show', 'radar')
    assert p.returncode == 0, p.stderr
    assert not marker.exists()
