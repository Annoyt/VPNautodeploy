"""The NekoVPN app's signed remote settings (client plan E14).

scripts/neko_settings.py signs bot/neko/settings.source.json OFFLINE (the
key lives on the dev machine only); the bot serves the signed file as is at
GET /neko/settings and the app checks the signature with the public key it
carries. These tests pin the committed file to the source and to the key,
the validation the app relies on, and the endpoint.
"""

import base64
import importlib.util
import io
import json
import os
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
pytest.importorskip('cryptography')
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402


def _load_script():
    spec = importlib.util.spec_from_file_location(
        'neko_settings', os.path.join(ROOT, 'scripts', 'neko_settings.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ns = _load_script()


def _settings(**over):
    settings = {
        'schema': 1,
        'endpoints': ['https://a.example', 'https://b.example:2096'],
        'min_version': None,
        'message': None,
        'flags': {},
    }
    settings.update(over)
    return settings


def _public(key):
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode()


class TestCommittedFile:

    def test_signed_with_the_key_the_app_carries(self):
        signed = json.loads((ns.SIGNED).read_text(encoding='utf-8'))
        doc = ns.verify(signed)
        assert signed['kid'] == ns.KID
        assert isinstance(doc['version'], int) and doc['version'] >= 1

    def test_is_the_source_signed(self):
        # Edit settings.source.json, then `scripts/neko_settings.py sign`:
        # a source that differs from what is signed never reaches the app.
        source = json.loads(ns.SOURCE.read_text(encoding='utf-8'))
        doc, _, _ = ns.decode(json.loads(ns.SIGNED.read_text(encoding='utf-8')))
        assert {k: v for k, v in doc.items() if k not in ('version', 'signed_at')} == source
        ns.validate(source)

    def test_public_key_is_a_raw_ed25519_key(self):
        assert len(base64.b64decode(ns.PUBLIC_KEY, validate=True)) == 32

    def test_the_users_address_is_named_but_not_first(self):
        # The app sends SOS reports and asks for settings at every endpoint
        # in order, and since 2026-11-18 users' subscriptions come from
        # entry (§60), which needs neither exit nor the tunnel. Network
        # diagnostics probe and upload to the first endpoint only, through
        # the VPN (§67), and the profile sends entry's address DIRECT
        # (GEOIP,RU): the probe would pass with the tunnel down, and
        # entry's nginx would log the phone's own address.
        users, mirror = 'https://radar.nekoweather.xyz:8443', 'https://sub.nekoweather.xyz:2096'
        doc, _, _ = ns.decode(json.loads(ns.SIGNED.read_text(encoding='utf-8')))
        endpoints = doc['endpoints']
        assert users in endpoints and mirror in endpoints
        assert endpoints[0] != users
        assert endpoints.index(users) < endpoints.index(mirror)

    def test_the_copies_are_this_file_on_main(self):
        # GitHub serves main of this public repo, so a merge publishes the
        # copy. Moving the file or the repo would leave the app dead links.
        path = ns.SIGNED.relative_to(ns.ROOT).as_posix()
        doc, _, _ = ns.decode(json.loads(ns.SIGNED.read_text(encoding='utf-8')))
        assert doc['copies'] == [
            f'https://raw.githubusercontent.com/Annoyt/VPNautodeploy/main/{path}',
            f'https://cdn.jsdelivr.net/gh/Annoyt/VPNautodeploy@main/{path}',
        ]

    def test_subscriptions_are_looked_for_on_entry_and_on_the_mirror(self):
        doc, _, _ = ns.decode(json.loads(ns.SIGNED.read_text(encoding='utf-8')))
        assert set(doc['sub_origins']) == {'https://sub.nekoweather.xyz:2096',
                                           'https://radar.nekoweather.xyz:8443'}

    def test_every_preinstall_app_stays_out_of_the_vpn(self):
        # The owner, 2026-11-25: every app of Russia's smartphone preinstall
        # lists (a government decree each year) never goes through the
        # tunnel. docs/data/preinstall_ru_apps.json keeps the lists by year,
        # so a new decree is added there first and this test names the
        # packages bypass_apps still lacks.
        path = os.path.join(ROOT, 'docs', 'data', 'preinstall_ru_apps.json')
        with open(path, encoding='utf-8') as f:
            preinstall = json.load(f)
        wanted = {p['package'] for app in preinstall['smartphone_apps'] for p in app['packages']}
        doc, _, _ = ns.decode(json.loads(ns.SIGNED.read_text(encoding='utf-8')))
        missing = sorted(wanted - set(doc['bypass_apps']))
        assert len(wanted) >= 31
        assert not missing, missing


class TestSigning:

    def test_round_trip(self):
        key = Ed25519PrivateKey.generate()
        now = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
        signed = ns.sign_doc(ns.build_doc(_settings(), 7, now=now), key)
        doc = ns.verify(signed, public_key=_public(key))
        assert doc['version'] == 7 and doc['signed_at'] == '2026-10-25T12:00:00Z'
        assert doc['endpoints'] == ['https://a.example', 'https://b.example:2096']

    def test_a_changed_doc_or_another_key_fails(self):
        key = Ed25519PrivateKey.generate()
        signed = ns.sign_doc(ns.build_doc(_settings(), 1), key)
        doc, _, _ = ns.decode(signed)
        forged = json.dumps({**doc, 'endpoints': ['https://evil.example']}).encode()
        tampered = {**signed, 'doc': base64.b64encode(forged).decode()}
        with pytest.raises(Exception):
            ns.verify(tampered, public_key=_public(key))
        with pytest.raises(Exception):
            ns.verify(signed, public_key=_public(Ed25519PrivateKey.generate()))

    def test_version_follows_the_signed_file(self, tmp_path):
        path = tmp_path / 'settings.json'
        assert ns.current_version(path) == 0
        key = Ed25519PrivateKey.generate()
        path.write_text(json.dumps(ns.sign_doc(ns.build_doc(_settings(), 41), key)))
        assert ns.current_version(path) == 41
        path.write_text('not json')
        assert ns.current_version(path) == 0

    def test_doc_bytes_are_compact_and_sorted(self):
        signed = ns.sign_doc(ns.build_doc(_settings(), 1), Ed25519PrivateKey.generate())
        _, doc_bytes, _ = ns.decode(signed)
        assert doc_bytes.startswith(b'{"endpoints":[') and b', ' not in doc_bytes


class TestValidate:

    @pytest.mark.parametrize('over', [
        {'schema': 2},
        {'endpoints': []},
        {'endpoints': ['http://a.example']},
        {'endpoints': ['https://a.example/sub']},
        {'endpoints': ['https://a.example'] * 11},
        {'min_version': '0.9.2'},
        {'min_version': 'latest'},
        {'message': {'ru': 'без id'}},
        {'message': {'id': ' ', 'ru': 'x'}},
        {'message': {'id': 'a'}},
        {'message': {'id': 'a', 'ru': 'x', 'url': 'http://a.example'}},
        {'message': {'id': 'a', 'ru': 'x', 'extra': 1}},
        {'flags': {'a': [1]}},
        {'flags': []},
        {'surprise': 1},
    ])
    def test_rejects(self, over):
        with pytest.raises(ValueError):
            ns.validate(_settings(**over))

    def test_accepts_a_full_document(self):
        ns.validate(_settings(
            min_version='0.9.2-neko.1',
            message={'id': '2026-10-25-a', 'ru': 'Текст', 'en': 'Text',
                     'url': 'https://t.me/neko_vpnbot'},
            flags={'multipath': False, 'sos_channels': 3, 'note': 'x', 'ratio': 0.5},
        ))


class TestNeko6Fields:
    """docs/NEKO6_PLAN.md D1: ``bypass_apps`` (the Android packages the app
    sends past the VPN), ``mail`` (the mailbox its mailto: links open) and
    ``flags.netstat`` (false: the app sends no network diagnostics)."""

    @pytest.mark.parametrize('over', [
        {'bypass_apps': 'ru.sberbankmobile'},
        {'bypass_apps': None},
        {'bypass_apps': {'ru.sberbankmobile': True}},
        {'bypass_apps': ['sberbankmobile']},                  # one segment
        {'bypass_apps': ['ru.1sber']},                        # a segment from a digit
        {'bypass_apps': ['ru._sber']},
        {'bypass_apps': ['1ru.sber']},
        {'bypass_apps': ['ru..sber']},
        {'bypass_apps': ['ru.sber.']},
        {'bypass_apps': ['.ru.sber']},
        {'bypass_apps': ['ru.sber-bank']},
        {'bypass_apps': ['ru.sber bank']},
        {'bypass_apps': ['ru.sber\n']},
        {'bypass_apps': ['ru.сбер']},                         # not ASCII
        {'bypass_apps': ['']},
        {'bypass_apps': [42]},
        {'bypass_apps': [['ru.sber']]},
        {'bypass_apps': ['ru.sber', 'ru.vtb', 'ru.sber']},    # twice
        {'bypass_apps': [f'ru.app{i}' for i in range(301)]},
        {'mail': ''},
        {'mail': 'support'},
        {'mail': 'support@'},
        {'mail': '@example.com'},
        {'mail': 'support@example'},
        {'mail': 'support@-example.com'},
        {'mail': 'support@example.c'},
        {'mail': '.support@example.com'},
        {'mail': 'sup..port@example.com'},
        {'mail': 'support@example.com?subject=x'},              # mailto: headers
        {'mail': 'support@example.com&cc=x@example.org'},
        {'mail': 'support@example.com#x'},
        {'mail': 'sup%40port@example.com'},
        {'mail': 'sup port@example.com'},
        {'mail': 'support@example.com\n'},
        {'mail': 'mailto:support@example.com'},
        {'mail': ['support@example.com']},
        {'mail': 'a' * 243 + '@example.com'},                  # 255 characters
        {'flags': {'netstat': 'false'}},
        {'flags': {'netstat': 0}},
        {'flags': {'netstat': None}},
    ])
    def test_rejects(self, over):
        with pytest.raises(ValueError):
            ns.validate(_settings(**over))

    def test_accepts(self):
        ns.validate(_settings(
            bypass_apps=['ru.sberbankmobile', 'ru.vtb24.mobilebanking.android',
                         'com.vkontakte.android', 'ru.gosuslugi.pos', 'Com.Example_App.X1'],
            mail='support.neko+vpn@mail.nekoweather.xyz',
            flags={'netstat': False},
        ))
        ns.validate(_settings(bypass_apps=[], mail=None, flags={'netstat': True}))
        ns.validate(_settings(bypass_apps=[f'ru.app{i}' for i in range(300)],
                              mail='a' * 242 + '@example.com'))         # 254 characters
        # the fields are optional: older settings stay valid
        ns.validate(_settings())

    def test_the_error_says_what_is_wrong(self):
        with pytest.raises(ValueError, match=r"bypass_apps: 'ru\.1sber' is not an Android "):
            ns.validate(_settings(bypass_apps=['ru.sber', 'ru.1sber']))
        with pytest.raises(ValueError, match='bypass_apps: listed more than once: ru.a, ru.b$'):
            ns.validate(_settings(bypass_apps=['ru.b', 'ru.a', 'ru.b', 'ru.a', 'ru.c']))
        with pytest.raises(ValueError, match='bypass_apps: a list of at most 300 '):
            ns.validate(_settings(bypass_apps=[f'ru.app{i}' for i in range(301)]))
        with pytest.raises(ValueError, match=r"^mail: .*not 'support@example\.com\?subject=x'$"):
            ns.validate(_settings(mail='support@example.com?subject=x'))
        with pytest.raises(ValueError, match='^flags.netstat: true or false'):
            ns.validate(_settings(flags={'netstat': 'false'}))

    def test_build_doc_refuses_them_too(self):
        # what `sign` runs before it signs: a bad list never gets a signature
        with pytest.raises(ValueError, match='bypass_apps'):
            ns.build_doc(_settings(bypass_apps=['ru.sber', 'ru.sber']), 2)
        doc = ns.build_doc(_settings(bypass_apps=['ru.sber'], mail=None), 2)
        assert doc['bypass_apps'] == ['ru.sber'] and doc['mail'] is None


RADAR = 'radar.nekoweather.xyz'


def _hosts(name=RADAR, **over):
    return {'hosts': {name: {'ips': ['157.22.231.40'], 'until': '2027-01-20', **over}}}


class TestAddressBook:
    """Where the app turns when our own addresses are out of reach: ``hosts``
    (spare addresses for when DNS got it nowhere), ``copies`` (this file
    outside our servers) and ``sub_origins`` (where /sub is served)."""

    @pytest.mark.parametrize('over', [
        {'hosts': [RADAR]},
        {'hosts': None},
        {'hosts': {RADAR: ['157.22.231.40']}},
        _hosts('ya.ru'),                                     # not ours
        _hosts('sub.nekoweather.xyz'),                       # Cloudflare's addresses
        _hosts('RADAR.nekoweather.xyz'),
        _hosts(ips=[]),
        _hosts(ips='157.22.231.40'),
        _hosts(ips=['157.22.231.40', '157.22.231.40']),
        _hosts(ips=['157.22.231.300']),
        _hosts(ips=['157.22.231.40 ']),
        _hosts(ips=['127.0.0.1']),
        _hosts(ips=['192.168.1.1']),
        _hosts(ips=['2a00:1450:4010::65']),
        _hosts(ips=[2635523880]),
        _hosts(ips=['1.1.1.1', '1.1.1.2', '1.1.1.3', '1.0.0.1', '8.8.8.8']),
        _hosts(until=None),
        _hosts(until='20270120'),
        _hosts(until='2027-02-30'),
        _hosts(until='2027-01-20T00:00:00'),
        _hosts(until=20270120),
        _hosts(note='x'),
        {'hosts': {RADAR: {'ips': ['157.22.231.40']}}},      # no end
        {'copies': []},
        {'copies': 'https://a.example/settings.json'},
        {'copies': ['http://a.example/settings.json']},
        {'copies': ['https://a.example']},                   # an origin, not a file
        {'copies': ['https://a.example/']},
        {'copies': ['https://user:pw@a.example/settings.json']},
        {'copies': ['https://a.example/settings.json?v=1']},
        {'copies': ['https://a.example/settings.json#x']},
        {'copies': ['https://a.example/settings.json\n']},
        {'copies': ['https://a.example/s.json', 'https://a.example/s.json']},
        {'copies': [f'https://a{i}.example/s.json' for i in range(6)]},
        {'copies': [None]},
        {'sub_origins': []},
        {'sub_origins': ['https://a.example/sub']},
        {'sub_origins': ['https://a.example/']},
        {'sub_origins': ['http://a.example']},
        {'sub_origins': ['https://user:pw@a.example']},
        {'sub_origins': ['https://a.example\n']},
        {'sub_origins': ['https://a.example', 'https://a.example']},
        {'sub_origins': [f'https://a{i}.example' for i in range(6)]},
    ])
    def test_rejects(self, over):
        with pytest.raises(ValueError, match=f'^{next(iter(over))}: '):
            ns.validate(_settings(**over))

    def test_accepts(self):
        ns.validate(_settings(
            **_hosts(ips=['157.22.231.40', '1.1.1.1', '8.8.8.8', '9.9.9.9']),
            copies=['https://raw.example.com/Own_er/repo/main/a-b/settings.json',
                    'https://cdn.example.net:8443/gh/Owner/repo@main/s.json'],
            sub_origins=['https://a.example', 'https://b.example:2096']))
        ns.validate(_settings(hosts={}))
        ns.validate(_settings(copies=[f'https://a{i}.example/s.json' for i in range(5)],
                              sub_origins=[f'https://a{i}.example' for i in range(5)]))

    @pytest.mark.parametrize('until, ok', [
        ('2026-12-22', False),
        ('2026-12-23', False),                               # over the same day
        ('2026-12-24', True),
        ('2027-03-23', True),                                # 90 days
        ('2027-03-24', False),
    ])
    def test_a_spare_address_ends_within_90_days_of_signing(self, until, ok):
        now = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)
        settings = _settings(**_hosts(until=until))
        ns.validate(settings)                                # a signed file may grow old
        if ok:
            assert ns.build_doc(settings, 2, now=now)['hosts'] == settings['hosts']
        else:
            with pytest.raises(ValueError, match=f'^hosts: {RADAR}: until {until}: '):
                ns.build_doc(settings, 2, now=now)


class TestCheck:

    DOC = {'endpoints': ['https://a.example', 'https://b.example:2096'],
           'copies': ['https://c.example/s.json', 'https://d.example/s.json']}

    def _signed(self, key, version):
        return json.dumps(ns.sign_doc(ns.build_doc(_settings(), version), key)).encode()

    def test_every_address_in_the_apps_order(self):
        assert ns.addresses(self.DOC) == [
            'https://a.example/neko/settings', 'https://b.example:2096/neko/settings',
            'https://c.example/s.json', 'https://d.example/s.json']
        assert ns.addresses({'endpoints': ['https://a.example']}) == [
            'https://a.example/neko/settings']

    def test_says_what_each_address_serves(self):
        key = Ed25519PrivateKey.generate()

        def fetch(url):
            if 'a.example' in url:
                raise TimeoutError('timed out')
            return self._signed(key, {'b': 5, 'c': 4, 'd': 6}[url[len('https://')]])

        rows = ns.check({**self.DOC, 'version': 5}, fetch=fetch, public_key=_public(key))
        assert [(v, w) for _, v, w in rows] == [
            (None, 'TimeoutError: timed out'), (5, None),
            (4, 'this file is version 5'), (6, 'this file is version 5')]

    def test_another_key_is_no_answer(self):
        served = self._signed(Ed25519PrivateKey.generate(), 5)
        rows = ns.check({**self.DOC, 'version': 5}, fetch=lambda url: served,
                        public_key=_public(Ed25519PrivateKey.generate()))
        assert [v for _, v, _ in rows] == [None] * 4
        assert all(w.startswith('InvalidSignature') for _, _, w in rows)

    @pytest.mark.parametrize('dead, code', [(None, 0), ('raw.githubusercontent.com', 1)])
    def test_the_command_fails_when_an_address_does(self, monkeypatch, dead, code):
        served = ns.SIGNED.read_bytes()

        def fetch(url):
            if dead and dead in url:
                raise OSError('no route')
            return served

        monkeypatch.setattr(ns.check, '__defaults__', (fetch, None))
        out = io.StringIO()
        assert ns.main(['check'], out=out) == code
        lines = out.getvalue().splitlines()
        assert len(lines) == 5
        assert [line for line in lines if line.startswith('FAIL')] == (
            [] if dead is None else [f'FAIL https://{dead}/Annoyt/VPNautodeploy/main/bot/neko/'
                                     'settings.json: no answer (OSError: no route)'])


class TestEndpoint:

    @pytest.fixture
    def server(self, tmp_path):
        from bot.core.database import Database
        from bot.core.web_server import WebAppServer
        cfg = Mock()
        cfg.BOT_TOKEN = 'test_token'
        cfg.WEBAPP_URL = 'https://dash.example.com'
        return WebAppServer(cfg, Database(str(tmp_path / 'bot.db')), xui_service=Mock())

    @pytest.mark.asyncio
    async def test_serves_the_signed_file_as_is(self, server):
        from bot.core import web_server
        resp = await server.handle_neko_settings(Mock())
        assert resp.status == 200 and resp.content_type == 'application/json'
        assert resp.body == web_server.NEKO_SETTINGS_PATH.read_bytes()
        assert resp.headers['Cache-Control'] == 'public, max-age=300'

    @pytest.mark.asyncio
    async def test_missing_file_is_404(self, server, monkeypatch, tmp_path):
        from bot.core import web_server
        monkeypatch.setattr(web_server, 'NEKO_SETTINGS_PATH', tmp_path / 'none.json')
        assert (await server.handle_neko_settings(Mock())).status == 404

    def test_route(self, server):
        paths = {r.resource.canonical for r in server.app.router.routes()
                 if getattr(r, 'method', '') == 'GET'}
        assert '/neko/settings' in paths
