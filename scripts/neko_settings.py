#!/usr/bin/env python3
"""Signed remote settings for the NekoVPN app (client plan E14).

    python3 scripts/neko_settings.py keygen   once: the private key, offline
    python3 scripts/neko_settings.py sign     bot/neko/settings.source.json
                                               -> bot/neko/settings.json
    python3 scripts/neko_settings.py verify   the signed file, with PUBLIC_KEY
    python3 scripts/neko_settings.py show     what the app gets
    python3 scripts/neko_settings.py check    which addresses serve it now

Runs on the dev machine, never on the server: the private key lives in
~/.config/nekovpn-signing (next to the APK signing key) and nowhere else, so
neither a mirror, a CDN cache nor the server itself can forge settings. The
bot only serves the signed file as is (GET /neko/settings); the app checks
the signature with the public key it was built with.

The signed file: {"kid", "doc": base64(doc bytes), "sig": base64(Ed25519
over exactly those bytes)}, so no JSON canonicalisation is involved. doc =
the source settings plus "version" (one more than the signed file had; the
app takes only a bigger one) and "signed_at". Publishing = sign, commit,
deploy (scripts/deploy_to_entry.sh). Source fields: client lib/neko/
remote_settings.dart and AGENTS.md section 40.
"""

import argparse
import base64
import ipaddress
import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'bot' / 'neko' / 'settings.source.json'
SIGNED = ROOT / 'bot' / 'neko' / 'settings.json'
KEY_PATH = Path.home() / '.config' / 'nekovpn-signing' / 'neko-settings-ed25519.pem'
KID = 'neko-settings-1'
# The raw Ed25519 public key the app is built with (client
# lib/neko/remote_settings.dart, nekoSettingsPublicKey). Rotating it means
# a client release first: apps only trust the key they carry.
PUBLIC_KEY = 'ID6b87cc4SRPMv/CW3y0cvHh3TRvyK7ytx6/6Db6R7I='

_VERSION = re.compile(r'^\d+\.\d+\.\d+-neko\.\d+$')
FIELDS = {'schema', 'endpoints', 'min_version', 'message', 'flags',
          'bypass_apps', 'mail', 'hosts', 'copies', 'sub_origins'}
# bypass_apps (docs/NEKO6_PLAN.md D1): Android packages the app sends past
# the VPN, the services on Russia's white lists. Older apps skip the field.
_PACKAGE = re.compile(r'[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+')
MAX_BYPASS_APPS = 300
# mail (D1): the service mailbox the app's «Запросить письмом» and «Нет
# связи? Напишите письмом» open as mailto:<mail>?subject=…, so nothing in
# it may end the address early or add a header: no ?, &, #, %, spaces.
_MAIL = re.compile(r'[A-Za-z0-9_+-]+(\.[A-Za-z0-9_+-]+)*'
                   r'@([A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}')
MAX_MAIL = 254
# The address book: where the app turns when our own addresses are out of
# reach. Older apps skip all three fields.
#
# hosts: spare addresses of a name of ours. The app asks DNS first, as
# always, and dials these only when that got it nowhere: entry's address
# lives for weeks (§80), and an app that preferred a remembered one would
# stay on the dead address after a move that is one DNS record today.
# Entry's name only: the others' addresses are Cloudflare's, not ours.
HOST_NAMES = {'radar.nekoweather.xyz'}
MAX_HOST_IPS = 4
MAX_HOST_DAYS = 90
_DAY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
# copies: this signed file outside our servers, whole addresses.
# sub_origins: where /sub/<token> is served, for a profile whose own address
# and mirrors do not answer.
_HTTPS = r'https://([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}(:[0-9]{1,5})?'
_ORIGIN = re.compile(_HTTPS)
_FILE_URL = re.compile(_HTTPS + r'(/[A-Za-z0-9._~@-]+)+')
MAX_COPIES = 5
MAX_SUB_ORIGINS = 5
CHECK_TIMEOUT_S = 10


def _check_urls(name, urls, shape, limit, what):
    if not isinstance(urls, list) or not 1 <= len(urls) <= limit:
        raise ValueError(f'{name}: 1-{limit} {what}')
    for url in urls:
        if not (isinstance(url, str) and shape.fullmatch(url)):
            raise ValueError(f'{name}: {url!r:.120} is not one of the {what}')
    if len(set(urls)) != len(urls):
        raise ValueError(f'{name}: an address is listed twice')


def _public_ipv4(value):
    try:
        return isinstance(value, str) and ipaddress.IPv4Address(value).is_global
    except ValueError:
        return False


def _day(value):
    """The date of a YYYY-MM-DD string, None for anything else."""
    try:
        return (date.fromisoformat(value)
                if isinstance(value, str) and _DAY.fullmatch(value) else None)
    except ValueError:
        return None


def _check_hosts(hosts):
    if not isinstance(hosts, dict):
        raise ValueError('hosts: {name: {"ips": [...], "until": "YYYY-MM-DD"}}')
    for name, spare in hosts.items():
        if name not in HOST_NAMES:
            raise ValueError(f'hosts: {name!r:.80} is not one of {sorted(HOST_NAMES)}')
        if not isinstance(spare, dict) or set(spare) != {'ips', 'until'}:
            raise ValueError(f'hosts: {name}: {{"ips": [...], "until": "YYYY-MM-DD"}}')
        ips = spare['ips']
        if (not isinstance(ips, list) or not 1 <= len(ips) <= MAX_HOST_IPS
                or not all(_public_ipv4(ip) for ip in ips) or len(set(ips)) != len(ips)):
            raise ValueError(f'hosts: {name}: ips: 1-{MAX_HOST_IPS} different public '
                             'IPv4 addresses')
        if _day(spare['until']) is None:
            raise ValueError(f'hosts: {name}: until: a day, YYYY-MM-DD')


def validate(settings):
    """Raise ValueError when the app could not use these settings."""
    if not isinstance(settings, dict):
        raise ValueError('settings: an object')
    unknown = set(settings) - FIELDS
    if unknown:
        raise ValueError(f'unknown fields: {sorted(unknown)}')
    if settings.get('schema') != 1:
        raise ValueError('schema: 1')
    endpoints = settings.get('endpoints')
    if (not isinstance(endpoints, list) or not endpoints or len(endpoints) > 10
            or not all(isinstance(e, str) and re.match(r'^https://[^/\s]+$', e)
                       for e in endpoints)):
        raise ValueError('endpoints: 1-10 https origins, no path')
    min_version = settings.get('min_version')
    if min_version is not None and not (
            isinstance(min_version, str) and _VERSION.match(min_version)):
        raise ValueError('min_version: null or "x.y.z-neko.n"')
    message = settings.get('message')
    if message is not None:
        if not isinstance(message, dict) or set(message) - {'id', 'ru', 'en', 'url'}:
            raise ValueError('message: {id, ru, en?, url?}')
        if not (isinstance(message.get('id'), str) and message['id'].strip()):
            raise ValueError('message.id: a non-empty string, new for every message')
        if not (isinstance(message.get('ru'), str) and message['ru'].strip()):
            raise ValueError('message.ru: the text')
        if 'en' in message and not isinstance(message['en'], str):
            raise ValueError('message.en: a string')
        if 'url' in message and not (
                isinstance(message['url'], str) and message['url'].startswith('https://')):
            raise ValueError('message.url: an https link')
    flags = settings.get('flags')
    if not isinstance(flags, dict) or not all(
            isinstance(k, str) and isinstance(v, (bool, int, float, str))
            for k, v in flags.items()):
        raise ValueError('flags: an object of bool / number / string values')
    if 'netstat' in flags and not isinstance(flags['netstat'], bool):
        raise ValueError('flags.netstat: true or false (false: the app sends '
                         'no network diagnostics; no key: it does)')
    if 'bypass_apps' in settings:
        apps = settings['bypass_apps']
        if not isinstance(apps, list) or len(apps) > MAX_BYPASS_APPS:
            raise ValueError(f'bypass_apps: a list of at most {MAX_BYPASS_APPS} '
                             'Android package names')
        for name in apps:
            if not (isinstance(name, str) and _PACKAGE.fullmatch(name)):
                raise ValueError(f'bypass_apps: {name!r:.80} is not an Android '
                                 'package name like ru.example.app')
        repeated = sorted({name for name in apps if apps.count(name) > 1})
        if repeated:
            raise ValueError(f'bypass_apps: listed more than once: {", ".join(repeated)}')
    mail = settings.get('mail')
    if mail is not None and not (
            isinstance(mail, str) and len(mail) <= MAX_MAIL and _MAIL.fullmatch(mail)):
        raise ValueError(f'mail: null or the service mailbox, name@example.com '
                         f'(it goes into a mailto: link), not {mail!r:.80}')
    if 'hosts' in settings:
        _check_hosts(settings['hosts'])
    if 'copies' in settings:
        _check_urls('copies', settings['copies'], _FILE_URL, MAX_COPIES,
                    'https addresses of a file, no login, no query')
    if 'sub_origins' in settings:
        _check_urls('sub_origins', settings['sub_origins'], _ORIGIN, MAX_SUB_ORIGINS,
                    'https origins, no path')


def decode(signed):
    """(doc dict, doc bytes, signature bytes) of a signed file's object."""
    doc_bytes = base64.b64decode(signed['doc'], validate=True)
    sig = base64.b64decode(signed['sig'], validate=True)
    return json.loads(doc_bytes), doc_bytes, sig


def verify(signed, public_key=None):
    """The doc when the signature holds, else raises."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    doc, doc_bytes, sig = decode(signed)
    key = base64.b64decode(public_key or PUBLIC_KEY, validate=True)
    Ed25519PublicKey.from_public_bytes(key).verify(sig, doc_bytes)
    return doc


def current_version(path=SIGNED):
    try:
        doc, _, _ = decode(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError, KeyError):
        return 0
    version = doc.get('version')
    return version if isinstance(version, int) else 0


def build_doc(settings, version, now=None):
    validate(settings)
    now = now or datetime.now(timezone.utc)
    # Only here, not in validate(): a committed file stays valid as it ages.
    for name, spare in (settings.get('hosts') or {}).items():
        if not now.date() < _day(spare['until']) <= now.date() + timedelta(days=MAX_HOST_DAYS):
            raise ValueError(f'hosts: {name}: until {spare["until"]}: a day after today, '
                             f'at most {MAX_HOST_DAYS} days ahead')
    return {**settings, 'version': version, 'signed_at': now.strftime('%Y-%m-%dT%H:%M:%SZ')}


def addresses(doc):
    """Every address the app can take the signed file from, in its order."""
    return [f'{e}/neko/settings' for e in doc['endpoints']] + list(doc.get('copies') or [])


def _fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'neko-settings-check'})
    with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT_S) as r:
        return r.read(1 << 20)


def check(doc, fetch=_fetch, public_key=None):
    """``[(url, version or None, what is wrong or None)]`` for every address of
    ``doc``: the version it serves with a good signature. All at once: a
    filtered address answers only with its timeout."""
    def one(url):
        try:
            served = verify(json.loads(fetch(url)), public_key=public_key)['version']
        except Exception as e:                # noqa: BLE001 - one dead address of several
            return url, None, f'{type(e).__name__}: {e}'.rstrip(': ')[:120]
        wrong = None if served == doc['version'] else f'this file is version {doc["version"]}'
        return url, served, wrong
    urls = addresses(doc)
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        return list(pool.map(one, urls))


def sign_doc(doc, private_key):
    """The signed file's object for this doc."""
    doc_bytes = json.dumps(doc, ensure_ascii=False, sort_keys=True,
                           separators=(',', ':')).encode('utf-8')
    return {
        'kid': KID,
        'doc': base64.b64encode(doc_bytes).decode('ascii'),
        'sig': base64.b64encode(private_key.sign(doc_bytes)).decode('ascii'),
    }


def _load_private_key(path=KEY_PATH):
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    return load_pem_private_key(path.read_bytes(), password=None)


def _public_b64(private_key):
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    raw = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode('ascii')


def main(argv=None, out=sys.stdout):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('command', choices=['keygen', 'sign', 'verify', 'show', 'check'])
    args = ap.parse_args(argv)

    if args.command == 'keygen':
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding, NoEncryption, PrivateFormat,
        )
        if KEY_PATH.exists():
            print(f'ERROR: {KEY_PATH} exists; a new key strands every app', file=out)
            return 1
        key = Ed25519PrivateKey.generate()
        KEY_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        print(f'public key: {_public_b64(key)}', file=out)
        return 0

    if args.command == 'sign':
        key = _load_private_key()
        if _public_b64(key) != PUBLIC_KEY:
            print('ERROR: the private key does not match PUBLIC_KEY', file=out)
            return 1
        settings = json.loads(SOURCE.read_text(encoding='utf-8'))
        try:
            doc = build_doc(settings, current_version() + 1)
        except ValueError as e:
            print(f'ERROR: {e}', file=out)
            return 1
        SIGNED.write_text(json.dumps(sign_doc(doc, key), indent=1) + '\n', encoding='utf-8')
        print(f'signed version {doc["version"]} -> {SIGNED.relative_to(ROOT)}', file=out)
        return 0

    signed = json.loads(SIGNED.read_text(encoding='utf-8'))
    if args.command == 'check':
        rows = check(verify(signed))
        for url, version, wrong in rows:
            got = 'no answer' if version is None else f'version {version}'
            print(f'{"OK  " if wrong is None else "FAIL"} {url}: {got}'
                  + (f' ({wrong})' if wrong else ''), file=out)
        return 0 if all(wrong is None for _, _, wrong in rows) else 1

    doc = verify(signed) if args.command == 'verify' else decode(signed)[0]
    print(json.dumps(doc, ensure_ascii=False, indent=1, sort_keys=True), file=out)
    if args.command == 'verify':
        print('signature OK', file=out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
