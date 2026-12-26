"""The app's way to our own addresses while the VPN is on (AGENTS.md §85).

A refresh and an SOS go through the core, by the profile's rules. With every
server dead they still have to reach us: the mirror behind Cloudflare
(SUB_PUBLIC_URL since 2026-12-23) and entry's own host (SUB_MIRROR_URLS).

The same in real cores: ``tests/integration/test_dns_names_stand.py``.
"""

import json
from types import SimpleNamespace

import pytest

from bot.services.subscription import SubscriptionService

MIRROR, ENTRY = 'sub.example.net', 'radar.example.net'
ALL = ('stls', 'reality', 'hy2', 'ws')
UUID = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'


def _service(**over):
    return SubscriptionService(SimpleNamespace(**{**dict(
        BOT_TOKEN='test_token', WEBAPP_URL='https://dash.example.com',
        SUB_PUBLIC_URL=f'https://{MIRROR}:2096',
        SUB_MIRROR_URLS=f'https://{ENTRY}:8443,https://{MIRROR}:2096',
        ENTRY_NODE_IP='203.0.113.20', ENTRY_PUBLIC_HOST=ENTRY, ENTRY_NODE_PORT=8443,
        REALITY_PUBLIC_KEY='reality-pbk', SNI_VALUE='www.bing.com', SID_VALUE='0123456789abcdef',
        HY2_HOST='203.0.113.20', HY2_PORT=8400, HY2_SNI='hy2.example.com',
        HY2_OBFS_PASSWORD='obfs-pw', HY2_HOP_PORTS='', HY2T_PORT='',
        WS_HOST='cdn.example.com', WS_PORT=2053, WS_PATH='/x', WS_SNI='cdn.example.com',
        STLS_HOST='203.0.113.20', STLS_PORT=443, STLS_SNI='www.microsoft.com',
        STLS_VERSION=3, STLS_PASSWORD='stls-pw', SS_METHOD='2022-blake3-aes-128-gcm',
        SS_SERVER_PASSWORD='srv-pw', SS_USER_SALT='salt'), **over}))


def _user(status='demo'):
    return SimpleNamespace(uuid=UUID, email='u1@x', status=status, lang='ru', chat_id='1')


def _clash(protocols=ALL, config=None, **kw):
    return json.loads(_service(**(config or {})).build_clash_config(_user(), protocols, **kw))


def _singbox(protocols=ALL, config=None, **kw):
    return _service(**(config or {})).build_singbox_config(_user(), protocols, **kw)


def _group(cfg, name):
    return next(g for g in cfg['proxy-groups'] if g['name'] == name)


def _outbound(cfg, tag):
    return next(o for o in cfg['outbounds'] if o['tag'] == tag)


def _tcp(host, to):
    return f'AND,((NETWORK,TCP),(DOMAIN,{host})),{to}'


class TestOurHosts:

    def test_the_public_address_then_the_mirrors_each_once(self):
        assert _service().own_hosts() == [MIRROR, ENTRY]

    def test_a_name_as_the_core_compares_it(self):
        assert _service(SUB_PUBLIC_URL='https://Sub.Example.NET.:2096/',
                        SUB_MIRROR_URLS='').own_hosts() == [MIRROR]

    def test_no_public_address(self):
        assert _service(SUB_PUBLIC_URL='', WEBAPP_URL='', SUB_MIRROR_URLS='').own_hosts() == []

    def test_a_broken_line_is_left_out(self):
        """One bad line in .env must not cost the others, nor the profile."""
        assert _service(SUB_MIRROR_URLS=f'https://[broken,https://,https://{ENTRY}:8443'
                        ).own_hosts() == [MIRROR, ENTRY]


class TestClashRules:

    @pytest.mark.parametrize('lockdown', [False, True])
    def test_they_are_the_first_of_all_rules(self, lockdown):
        """A rule above them that needs an address (GEOIP, also inside AND)
        makes the core ask for our name through the tunnel first."""
        assert _clash(lockdown=lockdown)['rules'][:3] == [
            _tcp(MIRROR, 'Own'), _tcp(MIRROR, 'DIRECT'), _tcp(ENTRY, 'DIRECT')]

    def test_the_rest_of_the_rules_is_as_it_was(self):
        """UDP among them: our hosts' rules are for TCP."""
        cfg = _clash()
        assert cfg['rules'][3:] == _service()._clash_rules('Calls', lists=True)

    def test_entry_never_goes_through_a_server(self):
        """Exit does not always reach entry (§59, §64): through a live tunnel
        entry's address would fail where the direct way works."""
        assert not [r for r in _clash()['rules'] if ENTRY in r and not r.endswith(',DIRECT')]
        upper = _clash(config={'ENTRY_PUBLIC_HOST': ENTRY.upper()})
        assert upper['rules'][2] == _tcp(ENTRY, 'DIRECT')

    def test_without_our_addresses_nothing_is_added(self):
        cfg = _clash(config={'SUB_PUBLIC_URL': '', 'WEBAPP_URL': '', 'SUB_MIRROR_URLS': ''})
        assert cfg['rules'] == _service()._clash_rules('Calls')
        assert 'Own' not in {g['name'] for g in cfg['proxy-groups']}


class TestClashGroup:

    def test_pass_is_the_answer_only_when_no_server_is(self):
        """A fallback group takes its first live member. PASS never passes
        the check, so it is taken only when all the others failed it; the
        core then skips the rule, and the next one says DIRECT."""
        own = _group(_clash(), 'Own')
        assert own['type'] == 'fallback'
        assert own['proxies'][0] == 'PASS'
        assert 'DIRECT' not in own['proxies'], 'it would be the way out of a tunnel that lives'

    @pytest.mark.parametrize('lockdown', [False, True])
    def test_it_knows_what_cascade_knows(self, lockdown):
        """The same servers, channels, exclusions and check address: the core
        keeps one state per server and address, so a server Cascade found
        dead is dead here too. A group of groups (VPN) would find out by its
        own check alone, minutes later."""
        cfg = _clash(lockdown=lockdown, demoted={'reality'})
        cascade, own = _group(cfg, 'Cascade'), _group(cfg, 'Own')
        assert own['proxies'][1:] == cascade['proxies'] and 'u1-reality' not in own['proxies']
        assert own['use'] == cascade['use'] and own['use']
        assert {k: own[k] for k in ('url', 'interval', 'exclude-filter')} \
            == {k: cascade[k] for k in ('url', 'interval', 'exclude-filter')}

    def test_the_testers_check_too(self):
        cfg = _clash(big_check=True)
        assert _group(cfg, 'Own')['url'] == _group(cfg, 'Cascade')['url']

    def test_the_app_does_not_show_it(self):
        cfg = _clash()
        assert _group(cfg, 'Own')['hidden'] is True
        assert [g['name'] for g in cfg['proxy-groups'] if g.get('hidden')] == ['Own']
        assert not [g['name'] for g in cfg['proxy-groups'] if 'Own' in g['proxies']]
        assert cfg['proxy-groups'][-1]['name'] == 'Own'


class TestNoServers:

    def test_clash(self):
        cfg = _clash(())
        assert cfg['rules'][:2] == [_tcp(MIRROR, 'DIRECT'), _tcp(ENTRY, 'DIRECT')]
        assert [g['name'] for g in cfg['proxy-groups']] == ['VPN']

    def test_singbox(self):
        cfg = _singbox(())
        assert 'own' not in {o['tag'] for o in cfg['outbounds']}
        assert {'domain': [MIRROR, ENTRY], 'network': 'tcp', 'outbound': 'direct'} \
            in cfg['route']['rules']


class TestNames:
    """Who tells the core where our address is, once it goes there directly."""

    def test_clash_normal(self):
        """``direct-nameserver`` answers for whatever goes DIRECT."""
        assert not any('#' in ns for ns in _clash()['dns']['direct-nameserver'])

    def test_clash_lockdown_does_not_wait_for_the_tunnel(self):
        dns = _clash(lockdown=True)['dns']
        assert dns['nameserver'] == ['https://1.1.1.1/dns-query#VPN']
        assert dns['nameserver-policy'] == {
            host: dns['proxy-server-nameserver'] for host in (MIRROR, ENTRY)}

    def test_clash_lockdown_without_our_addresses(self):
        dns = _clash(lockdown=True, config={'SUB_PUBLIC_URL': '', 'WEBAPP_URL': '',
                                            'SUB_MIRROR_URLS': ''})['dns']
        assert 'nameserver-policy' not in dns

    @pytest.mark.parametrize('lockdown', [False, True])
    def test_singbox(self, lockdown):
        """Right after our own servers: every later rule may send the name to
        ``remote``, which is the tunnel."""
        rules = _singbox(lockdown=lockdown)['dns']['rules']
        assert rules[0] == {'outbound': 'any', 'server': 'local'}
        assert rules[1] == {'domain': [MIRROR, ENTRY], 'server': 'local'}


class TestSingbox:

    @pytest.mark.parametrize('lockdown', [False, True])
    def test_the_route_comes_before_any_other_site_rule(self, lockdown):
        rules = _singbox(lockdown=lockdown)['route']['rules']
        assert rules[:4] == [
            {'protocol': 'dns', 'outbound': 'dns-out'},
            {'clash_mode': 'Direct', 'outbound': 'direct'},
            {'domain': [ENTRY], 'network': 'tcp', 'outbound': 'direct'},
            {'domain': [MIRROR], 'network': 'tcp', 'outbound': 'own'}]

    def test_the_mirror_takes_a_live_server_and_direct_last(self):
        """sing-box has no fallback group; a tolerance above any delay keeps
        the first live member, as in ``calls``."""
        cfg = _singbox(demoted={'reality'})
        own, calls = _outbound(cfg, 'own'), _outbound(cfg, 'calls')
        assert own['type'] == 'urltest'
        assert own['outbounds'] == ['u1-stls', 'u1-hy2', 'u1-cdn-ws', 'direct']
        assert own['tolerance'] == calls['tolerance']

    def test_it_checks_when_asked(self):
        """sing-box re-checks a group only every ``interval``, and a server
        that died a second ago would hold the mirror for 3 minutes."""
        own = _outbound(_singbox(), 'own')
        assert own['interval'] == own['idle_timeout'] == '30s'

    def test_hiddifys_marks(self):
        """A group that names a server by its old tag does not start."""
        cfg = _singbox(hiddify=True, demoted={'reality'})
        assert set(_outbound(cfg, 'own')['outbounds']) <= {o['tag'] for o in cfg['outbounds']}

    def test_without_our_addresses_nothing_is_added(self):
        cfg = _singbox(config={'SUB_PUBLIC_URL': '', 'WEBAPP_URL': '', 'SUB_MIRROR_URLS': ''})
        assert 'own' not in {o['tag'] for o in cfg['outbounds']}
        assert not [r for r in cfg['dns']['rules'] + cfg['route']['rules'] if 'domain' in r]
