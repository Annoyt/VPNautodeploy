"""Certificates the healthcheck reads for real (§78).

* entry: a TLS server on loopback with a certificate made here — the right
  one, the 2026-12-04 one (another name), an expired one, one from a CA
  clients do not know, one about to end — read by ``collect_entry_tls`` and
  judged by ``entry_tls_verdict``;
* exit: the helpers layer C runs (``acme_installs``, ``hy_tls_facts``,
  ``cert_file_facts``) on files laid out as on exit that day, and the whole
  remote script under fake systemctl/docker: what comes back pages, and no
  password, token or reload command comes back with it; the users' address
  exit's Caddy serves (§81), over a real handshake;
* the bot: a finding of entry's (``entry_tls:sub``, ``entry_fresh:hy2``)
  is kept while entry could not look, and heals once it looks again.

Level 2: real certificates (cryptography), real sockets, a real subprocess
and sqlite; no network.
"""

import importlib.util
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from bot.core.database import Database
from bot.services.alert_manager import RECOVERY_TICKS, AlertManager, build_default_checks

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

_spec = importlib.util.spec_from_file_location(
    'protocol_healthcheck_certs_i', os.path.join(os.path.dirname(__file__), '..', '..',
                                                 'scripts', 'protocol_healthcheck.py'))
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)
G: dict = {}
exec(hc.GUARD_HELPERS, G)          # what layer C runs on exit

RADAR = 'radar.test'
DUCK = 'happycloudfriends.test'
PEM = serialization.Encoding.PEM


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------ certificates --

def _key():
    return ec.generate_private_key(ec.SECP256R1())


def make_ca(name='NekoVPN test CA'):
    key = _key()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                         key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, key_cert_sign=True, crl_sign=True,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    return cert, key


def make_leaf(ca, names, *, days_left=60, issued_days_ago=30):
    ca_cert, ca_key = ca
    key = _key()
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=issued_days_ago))
            .not_valid_after(now + timedelta(days=days_left))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    return cert, key


def write_pair(directory, leaf, ca_cert):
    """``fullchain.pem`` and ``key.pem`` as acme.sh installs them."""
    os.makedirs(directory, exist_ok=True)
    cert, key = leaf
    chain = os.path.join(directory, 'fullchain.pem')
    with open(chain, 'wb') as fh:
        fh.write(cert.public_bytes(PEM) + ca_cert.public_bytes(PEM))
    key_path = os.path.join(directory, 'key.pem')
    with open(key_path, 'wb') as fh:
        fh.write(key.private_bytes(PEM, serialization.PrivateFormat.PKCS8,
                                   serialization.NoEncryption()))
    return chain, key_path


@pytest.fixture(scope='module')
def ca():
    return make_ca()


@pytest.fixture
def ca_file(ca, tmp_path):
    path = tmp_path / 'ca.pem'
    path.write_bytes(ca[0].public_bytes(PEM))
    return str(path)


class TlsServer:
    """A TLS server on 127.0.0.1:0 with one certificate, for as many
    handshakes as the client makes."""

    def __init__(self, chain, key):
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(chain, key)
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            conn.settimeout(3)
            try:
                with self.ctx.wrap_socket(conn, server_side=True) as tls:
                    tls.recv(1)
            except (OSError, ssl.SSLError):
                pass

    def close(self):
        self.stop.set()
        self.sock.close()
        self.thread.join(3)


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(leaf, ca_cert):
        chain, key = write_pair(str(tmp_path / f'srv{len(servers)}'), leaf, ca_cert)
        server = TlsServer(chain, key)
        servers.append(server)
        return server.port

    yield start
    for server in servers:
        server.close()


def entry(port, ca_file):
    tls = hc.collect_entry_tls(f'https://{RADAR}:{port}', cafile=ca_file, timeout=3)
    return tls, hc.entry_tls_verdict({'tls_sub': tls}, utcnow())


# ------------------------------------------------------------------ entry ---

class TestTheUsersAddress:

    def test_the_right_certificate_is_quiet(self, ca, ca_file, serve):
        tls, (found, unjudged) = entry(serve(make_leaf(ca, [RADAR]), ca[0]), ca_file)
        assert tls['verified'] is True and tls['names'] == [RADAR]
        assert 58 <= (tls['not_after'] - datetime.now(timezone.utc).timestamp()) / 86400 <= 61
        assert (found, unjudged) == ([], [])

    def test_the_0412_certificate_pages(self, ca, ca_file, serve):
        tls, (found, _u) = entry(serve(make_leaf(ca, [DUCK]), ca[0]), ca_file)
        assert tls['verified'] is False and 'Hostname mismatch' in tls['verify_error']
        assert tls['names'] == [DUCK]                     # what it serves instead
        [f] = found
        assert f['severity'] == 'critical' and DUCK in f['title'] and RADAR in f['title']

    def test_an_expired_certificate_pages(self, ca, ca_file, serve):
        tls, (found, _u) = entry(serve(make_leaf(ca, [RADAR], days_left=-2, issued_days_ago=90),
                                       ca[0]), ca_file)
        assert tls['verified'] is False and 'expired' in tls['verify_error']
        assert found[0]['severity'] == 'critical' and 'истёк' in found[0]['title']

    def test_a_ca_clients_do_not_know_pages(self, ca_file, serve):
        stranger = make_ca('Some other CA')
        tls, (found, _u) = entry(serve(make_leaf(stranger, [RADAR]), stranger[0]), ca_file)
        assert tls['verified'] is False and tls['names'] == [RADAR]
        assert found[0]['severity'] == 'critical'
        assert 'клиент не принимает сертификат' in found[0]['title']

    @pytest.mark.parametrize('days_left, severity', [(10, 'warn'), (3, 'critical')])
    def test_the_end_nears(self, ca, ca_file, serve, days_left, severity):
        tls, (found, _u) = entry(serve(make_leaf(ca, [RADAR], days_left=days_left), ca[0]), ca_file)
        assert tls['verified'] is True
        assert found[0]['severity'] == severity and 'истекает через' in found[0]['title']

    def test_nothing_listening_pages(self, ca_file):
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        tls, (found, _u) = entry(port, ca_file)
        assert 'error' in tls
        assert found[0]['severity'] == 'critical' and 'не отвечает по TLS' in found[0]['title']

    def test_no_https_address_is_not_looked_at(self):
        assert hc.collect_entry_tls('http://radar.test:8080') == {'skip': True}
        assert hc.collect_entry_tls(None) == {'skip': True}


# ------------------------------------------------------------------- exit ---

def lay_out_exit(root, ca, *, served=DUCK, acme_domains=(DUCK, RADAR)):
    """exit's files on 2026-12-04: one certificate in /etc/ssl/hy2 (``served``'s),
    hysteria's two configs pointing at it, and acme.sh installing each of
    ``acme_domains`` into it. Markers stand in for every secret the real
    files hold next to what the check reads."""
    hy2 = os.path.join(root, 'etc-ssl-hy2')
    chain, key = write_pair(hy2, make_leaf(ca, [served]), ca[0])
    for unit, conf in (('hysteria', 'config.yaml'), ('hysteria-turbo', 'config-turbo.yaml')):
        with open(os.path.join(root, conf), 'w') as fh:
            fh.write('listen: :8400\n'
                     'tls:\n'
                     f'  cert: {chain}\n'
                     f'  key:  {key}\n'
                     'auth:\n  type: http\n  http:\n'
                     '    url: http://127.0.0.1:9979/api/hy2/auth\n'
                     'obfs:\n  type: salamander\n  salamander:\n'
                     '    password: OBFS-PASSWORD-MARKER\n'
                     'trafficStats:\n  listen: 127.0.0.1:9977\n  secret: STATS-SECRET-MARKER\n')
    home = os.path.join(root, 'acme.sh')
    os.makedirs(os.path.join(home, 'ca', 'acme-v02.api.letsencrypt.org', 'directory'))
    with open(os.path.join(home, 'account.conf'), 'w') as fh:
        fh.write("SAVED_CF_Token='CF-TOKEN-MARKER'\nSAVED_CF_Account_ID='CF-ACCOUNT-MARKER'\n")
    renew = {DUCK: '2027-02-02T10:47:35Z', RADAR: '2026-12-05T10:47:00Z'}
    for domain in acme_domains:
        d = os.path.join(home, f'{domain}_ecc')
        os.makedirs(d)
        with open(os.path.join(d, f'{domain}.conf'), 'w') as fh:
            fh.write(f"Le_Domain='{domain}'\nLe_Alt='no'\nLe_Webroot='dns_cf'\n"
                     "Le_Keylength='ec-256'\nLe_RealCertPath=''\nLe_RealCACertPath=''\n"
                     f"Le_RealKeyPath='{key}'\nLe_RealFullChainPath='{chain}'\n"
                     "Le_ReloadCmd='__ACME_BASE64__START_UkVMT0FELU1BUktFUg==__ACME_BASE64__END_'\n"
                     f"Le_NextRenewTimeStr='{renew.get(domain, '2027-01-01T00:00:00Z')}'\n")
        with open(os.path.join(d, f'{domain}.csr.conf'), 'w') as fh:
            fh.write('[ req_distinguished_name ]\n')
    removed = os.path.join(home, 'old.example.test_ecc')
    os.makedirs(removed)
    with open(os.path.join(removed, 'old.example.test.conf.removed'), 'w') as fh:
        fh.write(f"Le_Domain='old.example.test'\nLe_RealFullChainPath='{chain}'\n")
    return {'home': home, 'chain': chain, 'key': key}


SECRET_MARKERS = ('OBFS-PASSWORD-MARKER', 'STATS-SECRET-MARKER', 'CF-TOKEN-MARKER',
                  'CF-ACCOUNT-MARKER', 'UkVMT0FELU1BUktFUg', 'ACME_BASE64')


def unit_text(conf):
    return ('# /etc/systemd/system/hysteria.service\n[Service]\n'
            f'ExecStart=/usr/local/bin/hysteria server -c {conf}\n')


class TestExitHelpers:

    def test_acme_installs_reads_paths_and_nothing_else(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca)
        got = G['acme_installs'](files['home'])
        assert got['home'] == files['home']
        assert {i['domain']: i['paths'] for i in got['installs']} == {
            DUCK: {'fullchain': files['chain'], 'key': files['key']},
            RADAR: {'fullchain': files['chain'], 'key': files['key']}}
        assert {i['domain']: i['next'] for i in got['installs']}[RADAR] == '2026-12-05T10:47:00Z'
        text = json.dumps(got)
        assert 'old.example.test' not in text                   # removed: not renewed any more
        for marker in SECRET_MARKERS:
            assert marker not in text

    def test_no_acme_home(self, tmp_path):
        assert G['acme_installs'](str(tmp_path / 'none')) == {'home': None, 'installs': []}

    def test_hysterias_certificate(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca)
        conf = str(tmp_path / 'config.yaml')
        got = G['hy_tls_facts'](unit_text(conf), G['guard_read'])
        assert got['config'] == conf and got['cert'] == files['chain'] and got['names'] == [DUCK]
        assert isinstance(got['not_after'], int)
        for marker in SECRET_MARKERS:
            assert marker not in json.dumps(got)

    def test_a_json_config(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca, served=RADAR)
        conf = tmp_path / 'config.json'
        conf.write_text(json.dumps({'tls': {'cert': files['chain'], 'key': files['key']},
                                    'obfs': {'salamander': {'password': 'OBFS-PASSWORD-MARKER'}}}))
        got = G['hy_tls_facts'](unit_text(conf), G['guard_read'])
        assert got['names'] == [RADAR] and 'OBFS' not in json.dumps(got)

    def test_hysterias_own_acme(self, tmp_path):
        conf = tmp_path / 'config.yaml'
        conf.write_text('listen: :8400\nacme:\n  domains:\n    - radar.test\n  email: x@example.org\n')
        assert G['hy_tls_facts'](unit_text(conf), G['guard_read']) == {'config': str(conf), 'acme': True}

    def test_what_cannot_be_read_says_why(self, tmp_path):
        assert G['hy_tls_facts']('[Service]\nExecStart=/bin/true\n', G['guard_read']) == {
            'error': 'no -c/--config in ExecStart'}
        assert 'error' in G['hy_tls_facts'](unit_text(tmp_path / 'nope.yaml'), G['guard_read'])
        conf = tmp_path / 'config.yaml'
        conf.write_text('listen: :8400\ntls:\n  cert: /nonexistent/fullchain.pem\n')
        got = G['hy_tls_facts'](unit_text(conf), G['guard_read'])
        assert got['cert'] == '/nonexistent/fullchain.pem' and 'error' in got
        conf.write_text('listen: :8400\n')
        assert G['hy_tls_facts'](unit_text(conf), G['guard_read'])['error'] == 'no tls.cert in the config'

    @pytest.mark.skipif(not shutil.which('openssl'), reason='no openssl here')
    def test_openssls_text_where_python_has_no_decoder(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca, served=RADAR)
        ns: dict = {}
        exec(hc.GUARD_HELPERS, ns)
        ns['_gssl'] = SimpleNamespace(_ssl=SimpleNamespace(),
                                      cert_time_to_seconds=ssl.cert_time_to_seconds)
        got = ns['cert_file_facts'](files['chain'])
        assert got == G['cert_file_facts'](files['chain'])
        assert got['names'] == [RADAR]


FAKE_SYSTEMCTL = r'''#!/bin/sh
case "$1" in
  is-active) echo active ;;
  cat)
    case "$2" in
      hysteria) conf="$FAKE_STATE/config.yaml" ;;
      hysteria-turbo) conf="$FAKE_STATE/config-turbo.yaml" ;;
      *) echo "No files found for $2." >&2; exit 1 ;;
    esac
    printf '# /etc/systemd/system/%s.service\n[Service]\nExecStart=/usr/local/bin/hysteria server -c %s\n' "$2" "$conf" ;;
  *) exit 1 ;;
esac
'''
FAKE_FAIL = '#!/bin/sh\nexit 1\n'
FAKE_TRIPWIRE = '#!/bin/sh\necho "$(basename "$0") $*" >> "$FAKE_STATE/tripwire.log"\nexit 1\n'


def run_layer_c(tmp_path, files, mirror=None, ca_file=None):
    fakebin = tmp_path / 'bin'
    fakebin.mkdir()
    fakes = {'systemctl': FAKE_SYSTEMCTL}
    for name in ('docker', 'iptables', 'journalctl', 'openssl', 'free', 'ss'):
        fakes[name] = FAKE_FAIL
    for name in ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'telinit'):
        fakes[name] = FAKE_TRIPWIRE
    for name, body in fakes.items():
        path = fakebin / name
        path.write_text(body)
        path.chmod(0o755)
    env = {'PATH': f'{fakebin}:/usr/bin:/bin', 'FAKE_STATE': str(tmp_path),
           'NEKO_ACME_HOME': files['home']}
    if ca_file:
        env['SSL_CERT_FILE'] = ca_file          # what "the system's CAs" are there
    p = subprocess.run([sys.executable, '-'], input=hc.layer_c_script('www.bing.com', None, mirror),
                       capture_output=True, text=True, timeout=120, env=env)
    assert not (tmp_path / 'tripwire.log').exists()
    return p


class TestLayerCOnExit:

    def test_the_0412_files_page_and_no_secret_leaves(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca)
        p = run_layer_c(tmp_path, files)
        for marker in SECRET_MARKERS:
            assert marker not in p.stdout
        c = hc.parse_exit_json(p.stdout)
        assert c['ok'], (p.stdout[-300:], p.stderr[-300:])
        assert c['tls']['hysteria']['names'] == [DUCK]
        assert c['tls']['hysteria']['cert'] == files['chain']
        env = {'ok': True, 'hy2_sni': RADAR}
        found, unjudged = hc.exit_tls_verdict(c, env, frozenset({'hy2t'}), utcnow())
        assert [(f['key'], f['severity']) for f in found] == [('exit_tls:hysteria', 'critical')]
        assert unjudged == []
        [acme] = hc.acme_verdict(c, env)[0]
        assert acme['severity'] == 'critical' and DUCK in acme['title'] and RADAR in acme['title']

    def test_today_is_quiet(self, ca, tmp_path):
        files = lay_out_exit(str(tmp_path), ca, served=RADAR, acme_domains=(RADAR,))
        c = hc.parse_exit_json(run_layer_c(tmp_path, files).stdout)
        env = {'ok': True, 'hy2_sni': RADAR}
        assert hc.exit_tls_verdict(c, env, frozenset({'hy2t'}), utcnow()) == ([], [])
        assert hc.acme_verdict(c, env) == ([], [])
        assert c['tls_mirror'] == {}                  # no mirror in the .env: not looked at

    @pytest.mark.parametrize('names, days_left, severity, says', [
        (['sub.test'], 60, None, None),
        (['sub.test'], 3, 'critical', 'истекает через'),      # acme.sh did not renew
        ([RADAR], 60, 'critical', RADAR),                       # another site's certificate
    ])
    def test_the_mirrors_certificate(self, ca, ca_file, serve, tmp_path, names, days_left,
                                     severity, says):
        files = lay_out_exit(str(tmp_path), ca, served=RADAR, acme_domains=(RADAR,))
        mirror = {'host': 'sub.test', 'port': serve(make_leaf(ca, names, days_left=days_left), ca[0])}
        c = hc.parse_exit_json(run_layer_c(tmp_path, files, mirror, ca_file).stdout)
        assert c['tls_mirror']['names'] == names
        assert c['tls_mirror']['verified'] is (names == ['sub.test'])
        found, unjudged = hc.mirror_tls_verdict(c, {'ok': True, 'exit_mirror': mirror}, utcnow())
        assert unjudged == [] and [f['severity'] for f in found] == ([severity] if severity else [])
        if severity:
            assert found[0]['key'] == 'exit_tls:sub' and says in found[0]['title']


# -------------------------------------------------------------------- bot ---

@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


OK3 = {'a': 'ok', 'b': 'ok', 'c': 'ok'}
NO_ENTRY = {'a': 'ok', 'b': 'FAILED: iptables: timeout after 10s', 'c': 'ok'}


def report(db, *, findings=(), layers=OK3):
    with db._connect() as conn:
        conn.execute("INSERT INTO healthcheck_reports (ts, exit_code, verdict, report_json) "
                     "VALUES (?, 1, 'v', ?)",
                     (utcnow().isoformat(), json.dumps({'findings': list(findings), 'layers': layers})))
        conn.commit()


def manager(db):
    cfg = Mock()
    cfg.DB_PATH = db.db_path
    cfg.TOPIC_AI, cfg.FORUM_GROUP_ID, cfg.SUPER_ADMIN_ID = 55, -100, '1'
    cfg.ALERT_TG_MIN_SEVERITY = 'critical'
    cfg.HERMES_URL = ''
    mgr = AlertManager(Mock(), cfg, db=db)
    mgr.register(next(c for c in build_default_checks(cfg, Mock())
                      if c.__name__ == 'check_healthcheck'))
    return mgr


def texts(mgr):
    return [c.kwargs['text'] for c in mgr.bot.send_message.call_args_list]


class TestEntryFindingsInTheBot:

    @pytest.mark.parametrize('key', ['entry_tls:sub', 'entry_fresh:hy2'])
    def test_kept_while_entry_could_not_look_healed_once_it_did(self, db, key):
        finding = {'key': key, 'severity': 'critical', 'layer': 'b', 'title': f'{key} broke',
                   'next': 'look'}
        mgr = manager(db)
        report(db, findings=[finding])
        mgr.run_once()
        assert mgr._state[f'healthcheck:{key}'].open
        assert any(f'{key} broke' in t for t in texts(mgr))
        # entry's layer failed (its iptables timed out): no verdict, no recovery
        report(db, layers=NO_ENTRY)
        for _ in range(RECOVERY_TICKS + 1):
            mgr.run_once()
        assert mgr._state[f'healthcheck:{key}'].open
        assert not any('Восстановилось' in t for t in texts(mgr))
        # entry looked and found nothing: it heals
        report(db)
        for _ in range(RECOVERY_TICKS):
            mgr.run_once()
        assert not mgr._state[f'healthcheck:{key}'].open
        assert any('Восстановилось' in t and f'{key} broke' in t for t in texts(mgr))
