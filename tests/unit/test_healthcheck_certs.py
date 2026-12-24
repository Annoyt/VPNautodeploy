"""The healthcheck must see what broke hy2 and /sub on 2026-12-04 (§78).

10:47-14:01 UTC acme.sh on exit renewed happycloudfriends.duckdns.org into
the files radar.nekoweather.xyz lived in. hysteria reloaded the file and
refused every new handshake for radar; exit pushed the same file to entry's
:8443, and /sub went dark. The healthcheck said "[hy2] OK" all along: its
probe kept one QUIC session for days, and nothing compared a certificate
with the name clients send.

These tests pin the pure parts: which certificate is wrong and how badly,
which acme.sh installs collide, how the throwaway sing-box of a fresh hy2
session is built and read, and what the report says. Real certificates,
sockets and the remote script are in tests/integration/test_healthcheck_certs.py.
"""

import importlib.util
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from bot.services import exit_direct

_PATH = os.path.abspath(os.path.join(
    os.path.dirname(__file__), '..', '..', 'scripts', 'protocol_healthcheck.py',
))
_spec = importlib.util.spec_from_file_location('protocol_healthcheck_certs', _PATH)
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

NOW = datetime(2026, 12, 4, 12, 0, 0)            # naive UTC, mid-incident
RADAR = 'radar.nekoweather.xyz'
DUCK = 'happycloudfriends.duckdns.org'


def epoch(dt):
    return int(dt.replace(tzinfo=timezone.utc).timestamp())


def facts(names, days_left):
    return {'names': list(names), 'not_after': epoch(NOW + timedelta(days=days_left))}


ENV = {'ok': True, 'hy2_sni': RADAR, 'sub_url': f'https://{RADAR}:8443'}

# What the layer-C collector brought back on 2026-12-04 at 12:00 UTC.
EXIT_TLS_0412 = {
    'hysteria': {'config': '/etc/hysteria/config.yaml', 'cert': '/etc/ssl/hy2/fullchain.pem',
                 **facts([DUCK], 60)},
    'hysteria-turbo': {'config': '/etc/hysteria/config-turbo.yaml',
                       'cert': '/etc/ssl/hy2/fullchain.pem', **facts([DUCK], 60)},
}
ACME_0412 = {'home': '/root/.acme.sh', 'installs': [
    {'domain': 'cdn.nekoweather.xyz', 'alt': [], 'next': '2026-12-04T21:48:38Z',
     'paths': {'fullchain': '/etc/ssl/cdn/fullchain.pem', 'key': '/etc/ssl/cdn/key.pem'}},
    {'domain': DUCK, 'alt': [], 'next': '2027-02-02T10:47:35Z',
     'paths': {'fullchain': '/etc/ssl/hy2/fullchain.pem', 'key': '/etc/ssl/hy2/key.pem'}},
    {'domain': RADAR, 'alt': [], 'next': '2026-12-05T10:47:00Z',
     'paths': {'fullchain': '/etc/ssl/hy2/fullchain.pem', 'key': '/etc/ssl/hy2/key.pem'}},
]}
# And what it reads today, after the fix: one install path per domain.
ACME_NOW = {'home': '/root/.acme.sh', 'installs': [
    {'domain': 'cdn.nekoweather.xyz', 'alt': [], 'next': '2026-12-04T21:48:38Z',
     'paths': {'fullchain': '/etc/ssl/cdn/fullchain.pem', 'key': '/etc/ssl/cdn/key.pem'}},
    {'domain': 'cdn2.nekoweather.xyz', 'alt': [], 'next': '2026-12-09T02:37:44Z',
     'paths': {'fullchain': '/etc/ssl/cdn2/fullchain.pem', 'key': '/etc/ssl/cdn2/key.pem'}},
    {'domain': RADAR, 'alt': [], 'next': '2026-12-04T21:50:47Z',
     'paths': {'fullchain': '/etc/ssl/hy2/fullchain.pem', 'key': '/etc/ssl/hy2/key.pem'}},
    {'domain': 'sub.nekoweather.xyz', 'alt': [], 'next': '2026-12-07T17:21:50Z',
     'paths': {'fullchain': '/etc/ssl/sub/fullchain.pem', 'key': '/etc/ssl/sub/key.pem'}},
]}
SERVICES = {'hysteria': 'active', 'hysteria-turbo': 'active'}
OFF = frozenset({'reality', 'hy2t', 'xhr'})       # prod's cascade since 2026-11-20


def exit_c(tls=None, acme=None, services=None):
    return {'ok': True, 'services': SERVICES if services is None else services,
            'tls': EXIT_TLS_0412 if tls is None else tls,
            'acme': ACME_0412 if acme is None else acme}


def entry_tls(names=(DUCK,), days_left=60, *, verified=False, **over):
    out = {'host': RADAR, 'port': 8443, 'verified': verified, **facts(names, days_left)}
    if not verified:
        out['verify_error'] = f"Hostname mismatch, certificate is not valid for '{RADAR}'."
    out.update(over)
    return out


def keys(found):
    return {f['key']: f for f in found}


# ---------------------------------------------------------------------------
# names and dates
# ---------------------------------------------------------------------------

class TestNameCovers:

    @pytest.mark.parametrize('names, want, ok', [
        ([RADAR], RADAR, True),
        (['Radar.NekoWeather.xyz.'], RADAR, True),
        (['*.nekoweather.xyz'], RADAR, True),
        (['*.nekoweather.xyz'], 'a.radar.nekoweather.xyz', False),   # one label deep only
        (['*.nekoweather.xyz'], 'nekoweather.xyz', False),
        ([DUCK], RADAR, False),
        ([], RADAR, False),
        ([RADAR], '', False),
    ])
    def test_cases(self, names, want, ok):
        assert hc.name_covers(names, want) is ok


class TestCertProblem:

    def test_the_wrong_name_is_critical(self):
        sev, kind, what = hc.cert_problem(facts([DUCK], 60), RADAR, NOW)
        assert (sev, kind) == ('critical', 'name')
        assert DUCK in what and RADAR in what

    def test_expired_is_critical(self):
        sev, kind, what = hc.cert_problem(facts([RADAR], -1), RADAR, NOW)
        assert (sev, kind) == ('critical', 'expired') and '2026-12-03' in what

    @pytest.mark.parametrize('days, severity', [
        (hc.CERT_CRIT_DAYS - 1, 'critical'),
        (hc.CERT_WARN_DAYS - 1, 'warn'),
        (hc.CERT_WARN_DAYS + 1, None),
        (31, None),                                    # radar today: renewed at 30 days left
    ])
    def test_the_end_nears(self, days, severity):
        got = hc.cert_problem(facts([RADAR], days), RADAR, NOW)
        assert (got[0] if got else None) == severity

    def test_an_unknown_end_is_no_verdict_on_the_date(self):
        assert hc.cert_problem({'names': [RADAR]}, RADAR, NOW) is None

    def test_summary(self):
        assert hc.cert_summary(facts([RADAR], 31), NOW) == f'{RADAR} до 2027-01-04 (31 дн.)'


# ---------------------------------------------------------------------------
# entry: the users' address (SUB_PUBLIC_URL)
# ---------------------------------------------------------------------------

class TestEntryTls:

    def test_the_0412_certificate_on_8443_pages(self):
        found, unjudged = hc.entry_tls_verdict({'tls_sub': entry_tls()}, NOW)
        assert unjudged == []
        [f] = found
        assert (f['key'], f['severity'], f['layer']) == ('entry_tls:sub', 'critical', 'b')
        assert DUCK in f['title'] and '/sub' in f['title'] and '127.0.0.1:8443' in f['next']

    def test_today_is_quiet(self):
        assert hc.entry_tls_verdict({'tls_sub': entry_tls([RADAR], 31, verified=True)}, NOW) == ([], [])

    def test_no_tls_answer_pages(self):
        found, _ = hc.entry_tls_verdict({'tls_sub': {'host': RADAR, 'port': 8443,
                                                     'error': '[Errno 111] Connection refused'}}, NOW)
        assert found[0]['severity'] == 'critical' and 'не отвечает по TLS' in found[0]['title']

    def test_a_chain_clients_refuse_pages_though_name_and_dates_are_fine(self):
        tls = entry_tls([RADAR], 60, verify_error='unable to get local issuer certificate')
        found, _ = hc.entry_tls_verdict({'tls_sub': tls}, NOW)
        assert found[0]['severity'] == 'critical' and 'local issuer' in found[0]['title']

    def test_an_end_that_nears_warns(self):
        found, _ = hc.entry_tls_verdict({'tls_sub': entry_tls([RADAR], 15, verified=True)}, NOW)
        assert found[0]['severity'] == 'warn' and 'истекает через 15 дн.' in found[0]['title']

    def test_refused_and_not_decoded_still_pages(self):
        tls = {'host': RADAR, 'port': 8443, 'verified': False, 'verify_error': 'certificate has expired',
               'decode_error': 'no decoder'}
        found, unjudged = hc.entry_tls_verdict({'tls_sub': tls}, NOW)
        assert found[0]['severity'] == 'critical' and unjudged == []

    def test_no_https_address_is_nothing_to_say(self):
        assert hc.entry_tls_verdict({'tls_sub': {'skip': True}}, NOW) == ([], [])

    def test_not_looked_keeps_the_key(self):
        assert hc.entry_tls_verdict({'tls_sub': None}, NOW) == ([], ['entry_tls:sub'])
        assert hc.entry_tls_verdict({}, NOW) == ([], ['entry_tls:sub'])

    def test_the_url_parser(self):
        assert hc.parse_https_url(f'https://{RADAR}:8443') == (RADAR, 8443)
        assert hc.parse_https_url(f'https://{RADAR}/') == (RADAR, 443)
        assert hc.parse_https_url('http://x.example') is None
        assert hc.parse_https_url('') is None and hc.parse_https_url(None) is None
        assert hc.parse_https_url('https://x.example:99999') is None


# ---------------------------------------------------------------------------
# exit: the certificate each hysteria serves
# ---------------------------------------------------------------------------

class TestExitTls:

    def test_the_0412_file_pages_for_hysteria(self):
        found, unjudged = hc.exit_tls_verdict(exit_c(), ENV, OFF, NOW)
        assert unjudged == []
        [f] = found                                     # hy2t is switched off: its unit says nothing
        assert (f['key'], f['severity'], f['layer']) == ('exit_tls:hysteria', 'critical', 'c')
        assert DUCK in f['title'] and RADAR in f['title'] and '04.12' in f['title']
        assert '/etc/ssl/hy2/fullchain.pem' in f['next']

    def test_turbo_is_judged_while_it_is_on(self):
        found, _ = hc.exit_tls_verdict(exit_c(), ENV, frozenset(), NOW)
        assert set(keys(found)) == {'exit_tls:hysteria', 'exit_tls:hysteria-turbo'}

    def test_today_is_quiet(self):
        tls = {u: {**v, **facts([RADAR], 31)} for u, v in EXIT_TLS_0412.items()}
        assert hc.exit_tls_verdict(exit_c(tls=tls), ENV, OFF, NOW) == ([], [])

    def test_a_stopped_hysteria_serves_nobody(self):
        services = {'hysteria': 'failed', 'hysteria-turbo': 'inactive'}
        assert hc.exit_tls_verdict(exit_c(services=services), ENV, frozenset(), NOW) == ([], [])

    def test_an_unread_certificate_keeps_the_key_and_says_so(self):
        tls = {'hysteria': {'config': '/etc/hysteria/config.yaml', 'cert': '/etc/ssl/hy2/fullchain.pem',
                            'error': "[Errno 2] No such file or directory: '/etc/ssl/hy2/fullchain.pem'"}}
        found, unjudged = hc.exit_tls_verdict(exit_c(tls=tls), ENV, OFF, NOW)
        assert unjudged == ['exit_tls:hysteria']
        [f] = found
        assert (f['key'], f['severity']) == ('exit_tls_unread', 'warn') and 'No such file' in f['title']

    def test_without_the_env_the_name_is_unknown(self):
        found, unjudged = hc.exit_tls_verdict(exit_c(), {'ok': False, 'error': 'x'}, OFF, NOW)
        assert unjudged == ['exit_tls:hysteria'] and keys(found).keys() == {'exit_tls_unread'}

    def test_no_hy2_for_users_is_nothing_to_say(self):
        assert hc.exit_tls_verdict(exit_c(), {'ok': True, 'hy2_sni': None}, OFF, NOW) == ([], [])

    def test_hysterias_own_acme_has_nothing_on_disk(self):
        tls = {'hysteria': {'config': '/etc/hysteria/config.yaml', 'acme': True}}
        assert hc.exit_tls_verdict(exit_c(tls=tls), ENV, OFF, NOW) == ([], [])

    def test_a_collector_without_the_facts_judges_nothing(self):
        found, unjudged = hc.exit_tls_verdict({'ok': True, 'services': SERVICES}, ENV, OFF, NOW)
        assert found == [] and set(unjudged) == {
            'exit_tls:hysteria', 'exit_tls:hysteria-turbo', 'exit_tls_unread'}


# ---------------------------------------------------------------------------
# exit: where acme.sh installs what it renews
# ---------------------------------------------------------------------------

class TestAcmePaths:

    def test_the_0412_collision_pages(self):
        found, unjudged = hc.acme_verdict(exit_c(), ENV)
        assert unjudged == []
        [f] = found
        assert (f['key'], f['severity'], f['layer']) == ('acme_paths', 'critical', 'c')
        assert DUCK in f['title'] and RADAR in f['title']
        assert '/etc/ssl/hy2/fullchain.pem' in f['title'] and '/etc/ssl/hy2/key.pem' in f['title']
        assert f'{DUCK} 2027-02-02' in f['title'] and f'{RADAR} 2026-12-05' in f['title']
        assert 'cdn.nekoweather.xyz' not in f['title']
        assert 'acme.sh --remove' in f['next']

    def test_today_is_quiet(self):
        tls = {u: {**v, **facts([RADAR], 31)} for u, v in EXIT_TLS_0412.items()}
        assert hc.acme_verdict(exit_c(tls=tls, acme=ACME_NOW), ENV) == ([], [])

    def test_a_lone_wrong_domain_in_hysterias_file_pages(self):
        # radar moved elsewhere, duckdns still renewed into the file hysteria serves
        acme = {'home': '/root/.acme.sh', 'installs': [
            {'domain': DUCK, 'alt': [], 'next': None,
             'paths': {'fullchain': '/etc/ssl/hy2/fullchain.pem', 'key': '/etc/ssl/hy2/key.pem'}},
            {'domain': RADAR, 'alt': [], 'next': None,
             'paths': {'fullchain': '/etc/ssl/radar/fullchain.pem', 'key': '/etc/ssl/radar/key.pem'}},
        ]}
        [f] = hc.acme_verdict(exit_c(acme=acme), ENV)[0]
        assert f'{DUCK} в /etc/ssl/hy2/fullchain.pem' in f['title'] and RADAR in f['title']

    def test_an_alt_name_covers(self):
        acme = {'home': '/root/.acme.sh', 'installs': [
            {'domain': 'nekoweather.xyz', 'alt': ['*.nekoweather.xyz'], 'next': None,
             'paths': {'fullchain': '/etc/ssl/hy2/fullchain.pem'}}]}
        assert hc.acme_verdict(exit_c(acme=acme), ENV) == ([], [])

    def test_no_acme_on_exit_is_nothing_to_say(self):
        assert hc.acme_verdict(exit_c(acme={'home': None, 'installs': []}), ENV) == ([], [])

    def test_not_read_keeps_the_key(self):
        assert hc.acme_verdict(exit_c(acme={'error': 'denied'}), ENV) == ([], ['acme_paths'])
        assert hc.acme_verdict({'ok': True}, ENV) == ([], ['acme_paths'])


# ---------------------------------------------------------------------------
# a fresh hy2 session: the throwaway sing-box
# ---------------------------------------------------------------------------

# The probe sidecar's config as gen_probe_config.py writes it on prod (read
# 2026-12-04, shape only), secrets swapped for harmless markers.
PROBE_CFG = {
    'log': {'level': 'warn'},
    'inbounds': [
        {'type': 'http', 'tag': 'probe-in-reality', 'listen': '0.0.0.0', 'listen_port': 18081},
        {'type': 'http', 'tag': 'probe-in-hy2', 'listen': '0.0.0.0', 'listen_port': 18082},
        {'type': 'http', 'tag': 'probe-in-stls', 'listen': '0.0.0.0', 'listen_port': 18084},
    ],
    'outbounds': [
        {'type': 'vless', 'tag': 'probe_monitor-reality', 'server': RADAR, 'server_port': 443,
         'uuid': 'REALITY-UUID-MARKER', 'flow': 'xtls-rprx-vision', 'packet_encoding': 'xudp',
         'tls': {'enabled': True, 'server_name': 'www.bing.com'}},
        {'type': 'hysteria2', 'tag': 'probe_monitor-hy2', 'server': RADAR, 'server_port': 8400,
         'server_ports': ['443:443', '20000:40000'], 'hop_interval': '30s',
         'password': 'HY2-PASSWORD-MARKER', 'obfs': {'type': 'salamander', 'password': 'OBFS-MARKER-0001'},
         'tls': {'enabled': True, 'server_name': RADAR, 'alpn': ['h3']}},
        {'type': 'shadowsocks', 'tag': 'probe_monitor-stls', 'detour': 'probe_monitor-stls-frontend',
         'method': '2022-blake3-aes-128-gcm', 'password': 'SS-PASSWORD-MARKER', 'network': 'tcp',
         'server': '127.0.0.1', 'server_port': 8444},
        {'type': 'shadowtls', 'tag': 'probe_monitor-stls-frontend', 'version': 3,
         'password': 'STLS-PASSWORD-MARKER', 'server': RADAR, 'server_port': 443,
         'tls': {'enabled': True, 'server_name': 'ya.ru'}},
        {'type': 'direct', 'tag': 'direct'},
    ],
    'route': {'rules': [
        {'inbound': ['probe-in-reality'], 'outbound': 'probe_monitor-reality'},
        {'inbound': ['probe-in-hy2'], 'outbound': 'probe_monitor-hy2'},
        {'inbound': ['probe-in-stls'], 'outbound': 'probe_monitor-stls'},
    ], 'final': 'direct'},
}


class TestFreshConfig:

    def test_the_hy2_outbound_unchanged_behind_a_loopback_inbound(self):
        config, secrets, sni = hc.fresh_config(PROBE_CFG, 18950)
        assert config['outbounds'] == [PROBE_CFG['outbounds'][1]]
        assert config['inbounds'] == [{'type': 'http', 'tag': 'hc-fresh-in',
                                       'listen': '127.0.0.1', 'listen_port': 18950}]
        assert config['route'] == {'final': 'probe_monitor-hy2'}     # nothing goes direct
        assert sni == RADAR
        assert set(secrets) == {'HY2-PASSWORD-MARKER', 'OBFS-MARKER-0001'}

    def test_a_copy_not_the_probes_own(self):
        config, _s, _n = hc.fresh_config(PROBE_CFG, 18950)
        config['outbounds'][0]['server'] = 'changed'
        assert PROBE_CFG['outbounds'][1]['server'] == RADAR

    def test_detours_come_along(self):
        config, secrets, _ = hc.fresh_config(PROBE_CFG, 18950, inbound='probe-in-stls')
        assert [o['tag'] for o in config['outbounds']] == [
            'probe_monitor-stls', 'probe_monitor-stls-frontend']
        assert set(secrets) == {'SS-PASSWORD-MARKER', 'STLS-PASSWORD-MARKER'}

    @pytest.mark.parametrize('cfg', [
        {}, None, 'x', {'route': {'rules': []}, 'outbounds': []},
        {'route': {'rules': [{'inbound': ['probe-in-hy2'], 'outbound': 'gone'}]}, 'outbounds': []},
    ])
    def test_no_route_is_none(self, cfg):
        assert hc.fresh_config(cfg, 18950) is None

    def test_a_detour_loop_ends(self):
        cfg = json.loads(json.dumps(PROBE_CFG))
        cfg['outbounds'][1]['detour'] = 'probe_monitor-hy2'
        config, _s, _n = hc.fresh_config(cfg, 18950)
        assert [o['tag'] for o in config['outbounds']] == ['probe_monitor-hy2']

    def test_the_container_script_awaits_its_own_port(self):
        script = hc.FRESH_SH % {'run_s': 20, 'hex': '%04X' % 18950, 'port': 18950,
                                'wget_s': 12, 'target': hc.FRESH_TARGETS[0]}
        assert '0100007F:4A06 00000000:0000 0A' in script
        assert 'http_proxy=http://127.0.0.1:18950' in script and "trap 'rm -f" in script
        assert 'timeout 20 sing-box run' in script


# What FRESH_SH printed on prod on 2026-12-04 14:21 UTC (the session worked).
OUT_OK = '''FRESH=ran
UP=1
RC=0
--- wget
  HTTP/1.1 204 No Content
  Connection: close
  Date: Fri, 04 Dec 2026 14:21:21 GMT

--- singbox
ERROR[0000] [3669150842 809ms] inbound/http[hc-fresh-in]: process connection from 127.0.0.1:59664: read http request: read tcp 127.0.0.1:18990->127.0.0.1:59664: use of closed network connection
'''
# The 2026-12-04 failure as the throwaway sing-box shows it: hysteria's
# sniGuard refuses the name, the HTTP inbound answers 502 itself.
OUT_0412 = '''FRESH=ran
UP=1
RC=1
--- wget
  HTTP/1.1 502 Bad Gateway
wget: server returned error: HTTP/1.1 502 Bad Gateway

--- singbox
ERROR[0001] [1734125507 1.21s] inbound/http[hc-fresh-in]: process connection from 127.0.0.1:41234: CRYPTO_ERROR 0x150 (remote): tls: internal error
'''


class TestParseFreshOutput:

    def test_the_prod_session(self):
        assert hc.parse_fresh_output(OUT_OK, '', 0) == {'status': 204, 'state': 'ok'}

    def test_the_0412_failure(self):
        got = hc.parse_fresh_output(OUT_0412, '', 0)
        assert got == {'status': 502, 'state': 'fail',
                       'error': 'CRYPTO_ERROR 0x150 (remote): tls: internal error'}

    def test_a_timeout_without_a_singbox_line(self):
        out = 'FRESH=ran\nUP=1\nRC=1\n--- wget\nwget: download timed out\n\n--- singbox\n'
        assert hc.parse_fresh_output(out, '', 0) == {
            'status': None, 'state': 'fail', 'error': 'wget: download timed out'}

    def test_a_singbox_that_did_not_start_is_no_verdict(self):
        out = ('FRESH=ran\nUP=0\n--- wget\n\n--- singbox\n'
               'FATAL[0000] start service: initialize outbound[0]: unknown field "x"\n')
        got = hc.parse_fresh_output(out, '', 0)
        assert got['state'] == 'error' and 'не открыл порт' in got['error']
        assert 'unknown field' in got['error']

    def test_no_container_is_no_verdict(self):
        got = hc.parse_fresh_output('', 'Error response from daemon: No such container: probe-proxy', 1)
        assert got == {'state': 'error',
                       'error': 'Error response from daemon: No such container: probe-proxy'}

    def test_no_wget_is_no_verdict(self):
        out = 'FRESH=ran\nUP=1\nRC=127\n--- wget\nsh: wget: not found\n\n--- singbox\n'
        assert hc.parse_fresh_output(out, '', 0)['state'] == 'error'

    def test_secrets_never_come_back(self):
        out = OUT_0412.replace('CRYPTO_ERROR', 'auth HY2-PASSWORD-MARKER obfs OBFS-MARKER-0001 '
                                               'path /sub/0123456789abcdef0123456789abcdef '
                                               'id 6f1c2a3b-1d2e-4f50-8a9b-0c1d2e3f4a5b CRYPTO_ERROR')
        got = hc.parse_fresh_output(out, '', 0, ['HY2-PASSWORD-MARKER', 'OBFS-MARKER-0001'])
        text = json.dumps(got, ensure_ascii=False)
        for secret in ('HY2-PASSWORD-MARKER', 'OBFS-MARKER-0001', '0123456789abcdef0123456789abcdef',
                       '6f1c2a3b-1d2e-4f50-8a9b-0c1d2e3f4a5b'):
            assert secret not in text
        assert '‹скрыто›' in text and '‹hex›' in text and '‹uuid›' in text

    def test_scrub_hides_long_tokens(self):
        assert hc.scrub('t=' + 'Zq' * 20 + ' ok') == 't=‹…› ok'
        assert hc.scrub('t=' + 'a' * 40 + ' ok') == 't=‹hex› ok'


class FakeDocker:
    """``_run`` for collect_hy2_fresh: the probe config for ``cat``, then one
    canned FRESH_SH output per attempt; it keeps what each call was given."""

    def __init__(self, *outputs, cat_rc=0, cat_out=None):
        self.outputs = list(outputs)
        self.calls = []
        self.cat_rc, self.cat_out = cat_rc, cat_out

    def __call__(self, cmd, timeout, stdin=None):
        self.calls.append((cmd, timeout, stdin))
        if cmd[-1] == hc.PROBE_SIDECAR_CONFIG:
            out = json.dumps(PROBE_CFG) if self.cat_out is None else self.cat_out
            return self.cat_rc, out if self.cat_rc == 0 else '', 'Error: No such container: probe-proxy'
        return self.outputs.pop(0)


def fresh(docker):
    return hc.collect_hy2_fresh(run=docker, sleep=lambda s: None, pick_port=lambda: 18950)


class TestCollectHy2Fresh:

    def test_one_good_attempt_is_enough(self):
        docker = FakeDocker((0, OUT_OK, ''))
        got = fresh(docker)
        assert got['ok'] is True and got['sni'] == RADAR and len(got['tries']) == 1
        cmd, timeout, stdin = docker.calls[1]
        assert cmd[:5] == ['docker', 'exec', '-i', 'probe-proxy', 'sh']
        assert json.loads(stdin)['outbounds'][0]['tag'] == 'probe_monitor-hy2'
        assert 'HY2-PASSWORD-MARKER' not in ' '.join(cmd)           # the config goes on stdin
        assert timeout == hc.FRESH_RUN_S + 10

    def test_a_failure_is_tried_again_on_the_other_target(self):
        docker = FakeDocker((0, OUT_0412, ''), (0, OUT_OK, ''))
        got = fresh(docker)
        assert got['ok'] is True
        assert [t['target'] for t in got['tries']] == list(hc.FRESH_TARGETS)
        assert hc.FRESH_TARGETS[1] in docker.calls[2][0][-1]

    def test_two_failures_are_a_verdict(self):
        got = fresh(FakeDocker((0, OUT_0412, ''), (0, OUT_0412, '')))
        assert got['ok'] is False and len(got['tries']) == 2
        assert 'CRYPTO_ERROR 0x150' in hc.fresh_failure(got)

    def test_a_check_that_could_not_run_is_no_verdict(self):
        got = fresh(FakeDocker((1, '', 'Error: No such container: probe-proxy')))
        assert got['ok'] is None and 'No such container' in got['error']
        got = fresh(FakeDocker((0, OUT_0412, ''), (-1, '', 'timeout after 30s: docker exec -i')))
        assert got['ok'] is None and 'timeout' in got['error']

    def test_an_unreadable_probe_config_is_no_verdict(self):
        assert fresh(FakeDocker(cat_rc=1))['ok'] is None
        assert fresh(FakeDocker(cat_out='{not json'))['ok'] is None

    def test_a_probe_without_hy2_has_nothing_to_check(self):
        cfg = json.loads(json.dumps(PROBE_CFG))
        cfg['route']['rules'] = cfg['route']['rules'][:1]
        got = fresh(FakeDocker(cat_out=json.dumps(cfg)))
        assert got['ok'] is None and got['absent'] is True

    def test_nothing_secret_in_the_result(self):
        out = OUT_0412.replace('CRYPTO_ERROR', 'HY2-PASSWORD-MARKER CRYPTO_ERROR')
        got = fresh(FakeDocker((0, out, ''), (0, out, '')))
        assert 'MARKER' not in json.dumps(got)


# ---------------------------------------------------------------------------
# the report
# ---------------------------------------------------------------------------

def probe_rows(now=NOW, n_ok=10):
    out = []
    for run in range(3):
        ts = (now - timedelta(minutes=5 + 15 * run)).isoformat()
        out += [[ts, 'ok', 120 + i] for i in range(n_ok)]
    return out


# hy2's and hy2t's UDP carried on to exit (the DNAT form; §64's relay form is
# tests/integration/test_entry_udp_relay.py).
ENTRY_NAT = [
    '-A PREROUTING -p udp -m udp --dport 8400 -j DNAT --to-destination 198.51.100.1:8400',
    '-A PREROUTING -p udp -m udp --dport 443 -j DNAT --to-destination 198.51.100.1:8400',
    '-A PREROUTING -p udp -m udp --dport 20000:40000 -j DNAT --to-destination 198.51.100.1:8400',
    '-A PREROUTING -p udp -m udp --dport 8402 -j DNAT --to-destination 198.51.100.1:8402',
    '-A PREROUTING -p udp -m udp --dport 40001:50000 -j DNAT --to-destination 198.51.100.1:8402',
]
ORDER_PROD = json.dumps([{'name': 'hy2t', 'enabled': False}, {'name': 'stls', 'enabled': True},
                         {'name': 'ws', 'enabled': True}, {'name': 'hy2', 'enabled': True},
                         {'name': 'reality', 'enabled': False}, {'name': 'xhr', 'enabled': False}])


def layers_0412(*, fresh_ok=False, tls_sub=None, c_tls=None, acme=None, order=ORDER_PROD):
    """The layers as the new collectors would have read them at 12:00 UTC on
    2026-12-04: the probe's long session green 30/30 on every protocol."""
    probes = {t: {'rows': probe_rows(), 'last_alive': (NOW - timedelta(minutes=5)).isoformat()}
              for t in ('reality', 'hy2', 'ws', 'stls')}
    if fresh_ok is True:
        hy2_fresh = {'ok': True, 'sni': RADAR,
                     'tries': [{'state': 'ok', 'status': 204, 'target': hc.FRESH_TARGETS[0], 'secs': 1.1}]}
    elif fresh_ok is False:
        bad = {'state': 'fail', 'status': 502, 'error': 'CRYPTO_ERROR 0x150 (remote): tls: internal error'}
        hy2_fresh = {'ok': False, 'sni': RADAR, 'tries': [dict(bad, target=t) for t in hc.FRESH_TARGETS]}
    else:
        hy2_fresh = fresh_ok
    return {
        'env': ENV,
        'a': {'ok': True, 'probes': probes, 'newest_ts': probes['hy2']['rows'][0][0],
              'audit': {'rc': 0, 'lines': ['OK: 324 client records']}, 'cascade_order': order},
        'b': {'ok': True, 'services': {'shadow-tls': 'active', 'haproxy': 'active'},
              'containers': {'probe-proxy': 'running'}, 'nat_prerouting': ENTRY_NAT,
              'udp_relays': {}, 'tls_sub': entry_tls() if tls_sub is None else tls_sub,
              'hy2_fresh': hy2_fresh},
        'c': {'ok': True, 'services': SERVICES, 'tls': EXIT_TLS_0412 if c_tls is None else c_tls,
              'acme': ACME_0412 if acme is None else acme, 'hy2_connections_1h': {'hysteria': 0}},
    }


def layers_today():
    tls = {u: {**v, **facts([RADAR], 31)} for u, v in EXIT_TLS_0412.items()}
    return layers_0412(fresh_ok=True, tls_sub=entry_tls([RADAR], 31, verified=True),
                       c_tls=tls, acme=ACME_NOW)


class TestTheReport:

    def test_0412_hy2_is_down_whatever_the_probe_rows_say(self):
        report = hc.assess(layers_0412(), now=NOW)
        hy2 = report['protocols']['hy2']
        assert hy2['state'] == 'DOWN' and report['exit_code'] == 1
        assert hy2['ok_rate'] == '30/30'
        assert any('НЕ устанавливается' in ev and 'CRYPTO_ERROR' in ev for ev in hy2['evidence'])
        assert any(DUCK in ev for ev in hy2['evidence'])
        assert report['verdict'].startswith('ИТОГ: hy2 DOWN')

    def test_0412_four_findings_page(self):
        found = keys(hc.assess(layers_0412(), now=NOW)['findings'])
        assert {k: f['severity'] for k, f in found.items()
                if k in ('entry_tls:sub', 'exit_tls:hysteria', 'acme_paths', 'entry_fresh:hy2')} == {
            'entry_tls:sub': 'critical', 'exit_tls:hysteria': 'critical',
            'acme_paths': 'critical', 'entry_fresh:hy2': 'critical'}
        assert 'exit_tls:hysteria-turbo' not in found         # hy2t is switched off

    def test_0412_the_certificate_is_the_first_hy2_suspect(self):
        report = hc.assess(layers_0412(), now=NOW)
        hy2 = [s for s in report['suspects'] if s['protocol'] == 'hy2']
        assert DUCK in hy2[0]['title'] and 'hysteria на exit' in hy2[0]['title']
        assert any('acme.sh' in s['title'] for s in hy2)

    def test_a_failed_fresh_session_alone_names_the_session(self):
        tls = {u: {**v, **facts([RADAR], 31)} for u, v in EXIT_TLS_0412.items()}
        report = hc.assess(layers_0412(c_tls=tls, acme=ACME_NOW,
                                       tls_sub=entry_tls([RADAR], 31, verified=True)), now=NOW)
        hy2 = [s for s in report['suspects'] if s['protocol'] == 'hy2']
        assert 'новые сессии hy2 не устанавливаются' in hy2[0]['title']
        assert set(keys(report['findings'])) == {'entry_fresh:hy2'}

    def test_today_is_green(self):
        report = hc.assess(layers_today(), now=NOW)
        assert report['protocols']['hy2']['state'] == 'OK' and report['exit_code'] == 0
        assert report['findings'] == []
        # (keys of facts these fixtures leave out — the guard, the tunnels —
        # are unjudged; none of §78's)
        assert not [k for k in report['unjudged']
                    if k.startswith(('entry_tls', 'entry_fresh', 'exit_tls', 'acme'))]
        text = hc.render_human(report)
        assert f'Сертификаты: адрес подписок {RADAR}:8443: {RADAR} до 2027-01-04 (31 дн.)' in text
        assert 'новое рукопожатие проходит' in text

    def test_a_fresh_check_that_could_not_run_changes_no_state(self):
        lay = layers_today()
        lay['b']['hy2_fresh'] = {'ok': None, 'error': 'конфиг пробы не прочитан: denied'}
        report = hc.assess(lay, now=NOW)
        assert report['protocols']['hy2']['state'] == 'OK'
        assert keys(report['findings'])['entry_fresh_unread:hy2']['severity'] == 'warn'
        assert 'entry_fresh:hy2' in report['unjudged']

    def test_hy2_switched_off_says_nothing_of_its_session(self):
        order = json.dumps([{'name': 'hy2', 'enabled': False}, {'name': 'stls', 'enabled': True}])
        report = hc.assess(layers_0412(order=order), now=NOW)
        assert report['protocols']['hy2']['state'] == 'OFF'
        assert 'entry_fresh:hy2' not in keys(report['findings'])
        assert 'exit_tls:hysteria' not in keys(report['findings'])

    def test_the_probe_sending_another_name_is_said(self):
        lay = layers_today()
        lay['b']['hy2_fresh']['sni'] = 'old.example.org'
        ev = hc.assess(lay, now=NOW)['protocols']['hy2']['evidence']
        assert any('перегенерируй конфиг пробы' in e for e in ev)

    def test_parse_exit_json_keeps_the_new_facts(self):
        blob = json.dumps({'tls': EXIT_TLS_0412, 'acme': ACME_0412})
        got = hc.parse_exit_json(blob)
        assert got['tls'] == EXIT_TLS_0412 and got['acme'] == ACME_0412
        assert hc.parse_exit_json(json.dumps({'tls': 'x', 'acme': []}))['tls'] == {}


class TestEnv:

    def test_only_the_names_are_read(self, tmp_path, monkeypatch):
        env = tmp_path / '.env'
        env.write_text('BOT_TOKEN=123:SECRET-MARKER\nHY2_HOST=radar.example.org\n'
                       'SUB_PUBLIC_URL="https://radar.example.org:8443"\nHY2_SNI=\n')
        monkeypatch.setattr(hc, 'BOT_ENV', str(env))
        got = hc.collect_env()
        assert got == {'ok': True, 'hy2_sni': 'radar.example.org',
                       'sub_url': 'https://radar.example.org:8443', 'exit_front': None,
                       'exit_mirror': None, 'ru_reach': []}
        assert 'SECRET' not in json.dumps(got)

    RADAR_URL, MIRROR = 'https://radar.example.org:8443', 'https://sub.example.org:2096'

    @pytest.mark.parametrize('public, mirrors, own, looked_at', [
        # before 2026-12-23: the public address is entry's own
        (RADAR_URL, f'{RADAR_URL},{MIRROR}', 'radar.example.org', RADAR_URL),
        # since: the public one is the mirror (Cloudflare → exit), entry's is second
        (MIRROR, f'{RADAR_URL},{MIRROR}', 'radar.example.org', RADAR_URL),
        (MIRROR, f' {MIRROR} , {RADAR_URL} ', 'RADAR.example.org', RADAR_URL),
        # entry serves none of them: nothing on its loopback to look at
        (MIRROR, MIRROR, 'radar.example.org', None),
        (MIRROR, '', 'radar.example.org', None),
        # nothing to tell by: as before
        (MIRROR, RADAR_URL, '', MIRROR),
        (None, None, 'radar.example.org', None),
    ])
    def test_the_address_entry_itself_serves(self, public, mirrors, own, looked_at):
        """§81: with SUB_PUBLIC_URL on the mirror the look went to entry's
        loopback :2096, where nothing answers, and would have paged."""
        assert hc.entry_sub_url({'SUB_PUBLIC_URL': public, 'SUB_MIRROR_URLS': mirrors,
                                 'ENTRY_PUBLIC_HOST': own}) == looked_at

    @pytest.mark.parametrize('public, mirrors, own, looked_at', [
        # since 2026-12-23 every link leads to the mirror; before, it was the spare
        (MIRROR, f'{RADAR_URL},{MIRROR}', 'radar.example.org', ('sub.example.org', 2096)),
        (RADAR_URL, f'{RADAR_URL}, {MIRROR} ', 'RADAR.example.org', ('sub.example.org', 2096)),
        ('https://sub.example.org/', '', 'radar.example.org', ('sub.example.org', 443)),
        # only entry's own, not https, or nothing to tell entry's by
        (RADAR_URL, RADAR_URL, 'radar.example.org', None),
        (RADAR_URL, 'http://sub.example.org:2096', 'radar.example.org', None),
        (MIRROR, RADAR_URL, '', None),
        (None, None, 'radar.example.org', None),
    ])
    def test_the_address_cloudflare_brings_to_exit(self, public, mirrors, own, looked_at):
        got = hc.exit_mirror_from({'SUB_PUBLIC_URL': public, 'SUB_MIRROR_URLS': mirrors,
                                   'ENTRY_PUBLIC_HOST': own})
        assert (got and (got['host'], got['port'])) == looked_at

    def test_no_address_of_entrys_is_nothing_to_say(self):
        tls = hc.collect_entry_tls(None)
        assert hc.entry_tls_verdict({'tls_sub': tls}, NOW) == ([], [])

    def test_hy2_sni_wins_over_the_host(self, tmp_path, monkeypatch):
        env = tmp_path / '.env'
        env.write_text('HY2_HOST=1.2.3.4\nHY2_SNI=radar.example.org\n')
        monkeypatch.setattr(hc, 'BOT_ENV', str(env))
        assert hc.collect_env()['hy2_sni'] == 'radar.example.org'

    def test_an_unreadable_env_judges_nothing_and_never_raises(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hc, 'BOT_ENV', str(tmp_path / 'missing'))
        assert hc.collect_env()['ok'] is False
        bad = tmp_path / '.env'
        bad.write_bytes(b'HY2_HOST=\xff\xfe\n')
        monkeypatch.setattr(hc, 'BOT_ENV', str(bad))
        got = hc.collect_env()
        assert got['ok'] is False and 'UnicodeDecodeError' in got['error']


class TestExitFront:
    """The server-first front on exit (§81), watched once the bot sends the app
    there: the service, and what the app meets behind it
    (tests/integration/test_exit_front_look.py goes that way for real)."""

    ON = {'ok': True, 'exit_front': {'port': 10022, 'unit': 'rt1'}}

    @staticmethod
    def c(state, look=None):
        out = {'services': {hc.FRONT_UNIT: state}}
        if look is not None:
            out['front_look'] = look
        return out

    def test_only_where_the_bot_sends_the_app(self):
        for state in ('inactive', 'failed', None, 'active'):
            assert hc.exit_front_verdict(self.c(state), {'ok': True, 'exit_front': None}) == ([], [])

    @pytest.mark.parametrize('host, port, unit, want', [
        ('exit.example.org', '10022', 'rt1', {'port': 10022, 'unit': 'rt1'}),
        (' 192.0.2.1 ', ' 10022 ', ' rt1 ', {'port': 10022, 'unit': 'rt1'}),
        # any of the three missing or unusable: the bot offers no direct server
        ('', '10022', 'rt1', None), ('h', '', 'rt1', None), ('h', '10022', '', None),
        ('h', '0', 'rt1', None), ('h', '65536', 'rt1', None), ('h', 'x', 'rt1', None),
        ('h', '10022', 'rt1"; reboot #', None), ('h', '10022', 'RT1', None),
        (None, None, None, None),
    ])
    def test_the_settings_are_read_as_the_bot_reads_them(self, host, port, unit, want):
        vals = {'SF_EXIT_HOST': host, 'SF_EXIT_PORT': port, 'SF_EXIT_UNIT': unit}
        assert hc.exit_front_from(vals) == want
        config = type('C', (), {k: v or '' for k, v in vals.items()})
        assert (exit_direct.configured(config) is not None) == (want is not None)

    def test_the_way_is_open(self):
        assert hc.exit_front_verdict(self.c('active', {'state': 'ok'}), self.ON) == ([], [])

    @pytest.mark.parametrize('at, says', [
        ('connect', 'порт 10022 не открывается'), ('banner', 'не здоровается'),
        ('tls', 'TLS через контейнер rt1 не завершается'), ('unit', 'контейнера rt1 на exit нет'),
        ('else', 'не пропускает'),
    ])
    def test_a_running_front_that_lets_nobody_through(self, at, says):
        """Until 2026-12-24 "active" was all it asked: a front out of slots, or
        with a dead unit behind it, read as fine."""
        look = {'state': 'fail', 'at': at, 'error': 'timeout: timed out'}
        [f], unjudged = hc.exit_front_verdict(self.c('active', look), self.ON)
        assert unjudged == []
        assert (f['key'], f['severity'], f['layer']) == ('exit_front', 'critical', 'c')
        assert says in f['title'] and '(timeout: timed out)' in f['title'] and '§81' in f['title']
        assert 'nekovpn-unit-agent status' in f['next']

    @pytest.mark.parametrize('state', ['inactive', 'failed', 'activating', 'unknown'])
    def test_down_pages(self, state):
        """A warn never leaves the dashboard, and the payers' calls go with it.
        Whatever the look says of a service that does not run."""
        for look in (None, {'state': 'ok'}, {'state': 'fail', 'at': 'connect', 'error': ''}):
            found, unjudged = hc.exit_front_verdict(self.c(state, look), self.ON)
            assert unjudged == [] and len(found) == 1
            f = found[0]
            assert (f['key'], f['severity'], f['layer']) == ('exit_front', 'critical', 'c')
            assert state in f['title'] and '§81' in f['title']

    def test_not_read_keeps_the_key(self):
        for c in ({}, {'services': {}}, self.c('Connection refused'),
                  # running, and nobody went the app's way
                  self.c('active'), self.c('active', {}), self.c('active', {'state': 'error'}),
                  self.c('active', 'junk')):
            assert hc.exit_front_verdict(c, self.ON) == ([], ['exit_front']), c

    def test_the_report_carries_it(self):
        layers = {'env': self.ON, 'a': {'ok': False}, 'b': {'ok': False},
                  'c': {'ok': True, 'services': {hc.FRONT_UNIT: 'failed'}}}
        assert 'exit_front' in [f['key'] for f in hc.findings_for(layers)]
        layers['c']['services'] = {}
        assert 'exit_front' in hc.unjudged_for(layers)
        assert hc.FRONT_UNIT in hc.REMOTE_C


class TestTheMirrorOnExit:
    """The users' address Cloudflare brings to exit's Caddy. Every link of the
    bot leads there since 2026-12-23 (§81), and its certificate, renewed by
    acme.sh every 60 days, was looked at by nothing."""

    HOST = 'sub.example.org'
    ON = {'ok': True, 'exit_mirror': {'host': HOST, 'port': 2096}}

    def c(self, state='active', **tls):
        return {'services': {hc.MIRROR_UNIT: state},
                'tls_mirror': {'host': self.HOST, 'port': 2096, **tls}}

    def served(self, names, days, **more):
        return self.c(**{'verified': True, **facts(names, days), **more})

    def one(self, c):
        [f], unjudged = hc.mirror_tls_verdict(c, self.ON, NOW)
        assert unjudged == [] and (f['key'], f['layer']) == ('exit_tls:sub', 'c')
        assert f"{self.HOST}:2096 на exit" in f['title']
        return f

    def test_a_good_one_is_quiet(self):
        assert hc.mirror_tls_verdict(self.served([self.HOST], 60), self.ON, NOW) == ([], [])
        assert hc.mirror_tls_verdict(self.served(['*.example.org'], 60), self.ON, NOW) == ([], [])

    @pytest.mark.parametrize('days, severity', [(hc.CERT_WARN_DAYS - 1, 'warn'),
                                                (hc.CERT_CRIT_DAYS - 1, 'critical')])
    def test_a_renewal_that_does_not_come(self, days, severity):
        f = self.one(self.served([self.HOST], days))
        assert f['severity'] == severity and f'истекает через {days} дн.' in f['title']

    def test_expired_or_for_another_name(self):
        for served, says in ((self.served([self.HOST], -1, verified=False), 'истёк'),
                             (self.served([DUCK], 60, verified=False), DUCK)):
            f = self.one(served)
            assert f['severity'] == 'critical' and says in f['title']
            assert 'через Cloudflare не открываются' in f['title']

    def test_a_stopped_caddy_is_named(self):
        f = self.one(self.c('failed', error='[Errno 111] Connection refused'))
        assert f['severity'] == 'critical' and '(caddy: failed)' in f['title']
        assert 'не отвечает по TLS' in f['title'] and 'systemctl status caddy' in f['next']

    def test_only_where_a_mirror_is_set(self):
        for env in ({}, None, {'ok': True, 'exit_mirror': None}):
            assert hc.mirror_tls_verdict(self.c(error='refused'), env, NOW) == ([], [])

    def test_refused_and_not_decoded_still_pages(self):
        f = self.one(self.c(verified=False, verify_error='bad chain', decode_error='no decoder'))
        assert f['severity'] == 'critical' and 'bad chain' in f['title']

    def test_not_looked_keeps_the_key(self):
        for c in ({}, {'tls_mirror': {}}, {'tls_mirror': 'junk'}, self.c()):
            assert hc.mirror_tls_verdict(c, self.ON, NOW) == ([], ['exit_tls:sub']), c

    def test_the_report_carries_it(self):
        layers = {'env': self.ON, 'a': {'ok': False}, 'b': {'ok': False},
                  'c': {'ok': True, **self.c('inactive', error='refused')}}
        assert 'exit_tls:sub' in [f['key'] for f in hc.findings_for(layers, now=NOW)]
        assert f'зеркало на exit {self.HOST}:2096: TLS не отвечает (refused)' in hc.cert_lines(layers, NOW)
        layers['c'] = {'ok': True, **self.served([self.HOST], 60)}
        assert 'exit_tls:sub' not in [f['key'] for f in hc.findings_for(layers, now=NOW)]
        assert any(line.startswith(f'зеркало на exit {self.HOST}:2096: {self.HOST} до 2027-02-02')
                   for line in hc.cert_lines(layers, NOW))
        layers['c'] = {'ok': True}
        assert 'exit_tls:sub' in hc.unjudged_for(layers)
        assert '"caddy"' in hc.REMOTE_C
