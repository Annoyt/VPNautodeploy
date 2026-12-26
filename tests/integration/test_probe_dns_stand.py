"""Stand for the fresh hy2 session (§78): the healthcheck's own FRESH_SH in the
real sing-box image of the probe sidecar, with a DNS server and a hysteria of
the stand's own. The unit tests judge sing-box's words as recorded; this one
hears them from sing-box itself, so run it when docker-compose.yml takes
another version of the sidecar.

What it pins:
  * a DNS that is silent, broken, refuses, or does not know the name: ``dns``
    both times, hy2 gets no verdict;
  * a hysteria that is not there, or whose packets go nowhere: hy2's failure;
  * a session that is there while EXIT cannot look the site up: hy2's failure
    too, though sing-box says "lookup … no such host" there as well;
  * the resolv.conf this machine's Docker writes for a container reads as the
    machine's own list, on the default bridge and on a network of its own.

Every name asked is answered by the stand's DNS, so nothing leaves the
machine. Needs docker and three images; deselected in CI. About half a minute.
"""

import importlib.util
import json
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

pytestmark = pytest.mark.requires_docker

REPO = Path(__file__).resolve().parents[2]
SINGBOX = re.search(r'image: (ghcr\.io/sagernet/sing-box:\S+)',
                    (REPO / 'docker-compose.yml').read_text(encoding='utf-8')).group(1)
HYSTERIA, PYTHON = 'tobyxdd/hysteria:v2.9.2', 'python:3.11-slim'
NET = 'hc-probe-dns-stand'
WORLD, EXIT, PROBE = (f'{NET}-{part}' for part in ('world', 'exit', 'probe'))
PASSWORD = 'STAND-PASSWORD-MARKER'

_spec = importlib.util.spec_from_file_location(
    'protocol_healthcheck_dns_stand', REPO / 'scripts' / 'protocol_healthcheck.py')
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

# DNS on 53, answering the way the name asks for; the site behind the exit
# (a 204) on 80; a UDP port 8400 that takes packets and never answers.
WORLD_PY = r'''
import http.server, socket, struct, threading
ME = socket.gethostbyname(socket.gethostname())

def dns():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 53))
    print("READY", flush=True)
    while True:
        query, who = s.recvfrom(512)
        at, labels = 12, []
        while query[at]:
            labels.append(query[at + 1:at + 1 + query[at]].decode().lower())
            at += query[at] + 1
        name, kind = ".".join(labels), struct.unpack("!H", query[at + 1:at + 3])[0]
        if labels[0] == "silent":
            continue
        code = {"servfail": 2, "unknown": 3, "refused": 5, "www": 3}.get(labels[0], 0)
        ip = {"cp.cloudflare.com": ME, "dropped.stand.test": ME}.get(name)
        if name in ("exit.stand.test", "closed.stand.test"):
            ip = open("/w/exit-ip").read().strip()
        body = b""
        if kind == 1 and ip and not code:
            body = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(ip)
        s.sendto(query[:2] + struct.pack("!HHHHH", 0x8180 | code, 1, 1 if body else 0, 0, 0)
                 + query[12:at + 5] + body, who)

class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(204)
        self.end_headers()
    def log_message(self, *a):
        pass

hole = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
hole.bind(("0.0.0.0", 8400))
threading.Thread(target=http.server.HTTPServer(("0.0.0.0", 80), Site).serve_forever, daemon=True).start()
dns()
'''
HYSTERIA_YAML = f'''
listen: :8400
tls: {{cert: /w/cert.pem, key: /w/key.pem}}
auth: {{type: password, password: {PASSWORD}}}
'''


def docker(*args, check=True):
    r = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=60)
    if check and r.returncode:
        raise AssertionError(f'docker {args[:3]}: {r.stderr.strip()}')
    return (r.stdout + r.stderr).strip()


def probe_config(server, port=8400):
    """The sidecar's config, as far as the check reads it."""
    return {'log': {'level': 'warn'},
            'inbounds': [{'type': 'http', 'tag': 'probe-in-hy2', 'listen': '127.0.0.1', 'listen_port': 18082}],
            'outbounds': [{'type': 'hysteria2', 'tag': 'out', 'server': server, 'server_port': port,
                           'password': PASSWORD,
                           'tls': {'enabled': True, 'server_name': 'exit.stand.test',
                                   'insecure': True, 'alpn': ['h3']}}],
            'route': {'rules': [{'inbound': ['probe-in-hy2'], 'outbound': 'out'}]}}


CASES = {'silent': 8400, 'servfail': 8400, 'unknown': 8400, 'refused': 8400,
         'closed': 8499, 'dropped': 8400, 'exit': 8400}


@pytest.fixture(scope='module')
def looks(tmp_path_factory):
    """What ``collect_hy2_fresh`` makes of every case, all asked at once."""
    try:
        docker('version')
    except (AssertionError, OSError, subprocess.TimeoutExpired):
        pytest.skip('docker is not available')
    for image in (SINGBOX, HYSTERIA, PYTHON):
        if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
            pytest.skip(f'{image} not pulled')
    work = tmp_path_factory.mktemp('probe-dns-stand')
    work.chmod(0o755)
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                    '-nodes', '-days', '2', '-subj', '/CN=exit.stand.test',
                    '-addext', 'subjectAltName=DNS:exit.stand.test',
                    '-keyout', str(work / 'key.pem'), '-out', str(work / 'cert.pem')],
                   check=True, capture_output=True)
    (work / 'world.py').write_text(WORLD_PY)
    (work / 'hysteria.yaml').write_text(HYSTERIA_YAML)
    for name, port in CASES.items():
        (work / f'{name}.json').write_text(json.dumps(probe_config(f'{name}.stand.test', port)))
    for path in work.iterdir():
        path.chmod(0o644)

    def down():
        docker('rm', '-f', WORLD, EXIT, PROBE, check=False)
        docker('network', 'rm', NET, check=False)

    def up(name, image, *args, dns=None):
        docker('run', '-d', '--name', name, '--network', NET, '--memory', '256m',
               *(('--dns', dns) if dns else ()), '-v', f'{work}:/w:ro', image, *args)
        return docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', name)

    def look(case):
        said = {hc.PROBE_SIDECAR: PROBE, hc.PROBE_SIDECAR_CONFIG: f'/w/{case}.json'}
        port = 18900 + list(CASES).index(case)
        return hc.collect_hy2_fresh(
            run=lambda cmd, timeout, stdin=None: hc._run([said.get(w, w) for w in cmd], timeout, stdin),
            sleep=lambda s: None, pick_port=lambda: port)

    down()
    try:
        docker('network', 'create', NET)
        world = up(WORLD, PYTHON, 'python', '-I', '-u', '/w/world.py')
        (work / 'exit-ip').write_text(up(EXIT, HYSTERIA, 'server', '-c', '/w/hysteria.yaml', dns=world))
        up(PROBE, SINGBOX, 'run', '-c', '/w/exit.json', dns=world)
        deadline = time.monotonic() + 20
        while not ('READY' in docker('logs', WORLD) and 'server up' in docker('logs', EXIT)
                   and docker('inspect', '-f', '{{.State.Running}}', PROBE) == 'true'):
            assert time.monotonic() < deadline, docker('logs', EXIT) + docker('logs', PROBE)
            time.sleep(0.2)
        with ThreadPoolExecutor(max_workers=len(CASES)) as pool:
            yield dict(zip(CASES, pool.map(look, CASES)))
    finally:
        down()


@pytest.mark.parametrize('case', ['silent', 'servfail', 'refused', 'unknown'])
def test_a_dns_that_gives_no_address_is_not_hy2s_failure(looks, case):
    got = looks[case]
    assert [t['state'] for t in got['tries']] == ['dns', 'dns'], got
    assert got['ok'] is None and got['dns'] == f'{case}.stand.test'
    findings, unjudged = hc.entry_fresh_verdict({'hy2_fresh': got}, frozenset())
    assert [(f['key'], f['severity']) for f in findings] == [('entry_fresh_dns:hy2', 'warn')]
    assert unjudged == ['entry_fresh:hy2']


@pytest.mark.parametrize('case,why', [('closed', 'connection refused'),
                                      ('dropped', 'no recent network activity')])
def test_a_hysteria_that_does_not_answer_is(looks, case, why):
    got = looks[case]
    assert [t['state'] for t in got['tries']] == ['fail', 'fail'] and got['ok'] is False, got
    findings, _ = hc.entry_fresh_verdict({'hy2_fresh': got}, frozenset())
    assert [(f['key'], f['severity']) for f in findings] == [('entry_fresh:hy2', 'critical')]
    assert why in findings[0]['title']


def test_exits_own_lookup_is_hy2s_and_a_session_that_works_is_ok(looks):
    """The first site has no address in exit's DNS, the second one has."""
    first, second = looks['exit']['tries']
    assert first['state'] == 'fail' and 'lookup www.gstatic.com' in first['error'], looks['exit']
    assert second['state'] == 'ok' and second['status'] == 204
    assert looks['exit']['ok'] is True


def test_what_comes_back_is_plain_text_without_the_password(looks):
    text = json.dumps(looks)
    assert '\\u001b' not in text and PASSWORD not in text


@pytest.mark.parametrize('options,own', [((), False), (('--network', NET), False),
                                         (('--network', NET, '--dns', '192.0.2.7'), True)])
def test_the_list_docker_writes_today(looks, tmp_path, options, own):
    """Read inside the container: Docker's copy on the node is root's."""
    text = docker('run', '--rm', *options, PYTHON, 'cat', '/etc/resolv.conf')
    path = tmp_path / 'resolv.conf'
    path.write_text(text + '\n')
    lists = hc._container_dns(str(path))
    assert (lists == {}) if own else lists['has'], text
    assert hc.entry_dns_verdict({'dns': {'probe-proxy': lists}}) == ([], [])
