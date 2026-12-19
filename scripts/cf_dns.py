#!/usr/bin/env python3
"""A records of the service's names in Cloudflare (AGENTS.md §80;
docs/runbooks/entry_new_address.md). Runs on EXIT, where acme.sh's dns_cf
token is (/root/.acme.sh/account.conf, SAVED_CF_Token):

    ssh vpn-exit 'python3 -I - show radar cdn mqtt' < scripts/cf_dns.py
    ssh vpn-exit 'python3 -I - set NEW_IP radar cdn mqtt' < scripts/cf_dns.py

``set`` changes the address only: proxied, TTL and the record's other fields
stay as they are. A name with no A record or with several is skipped and said
so. The token is read as data, never sourced and never printed; the output is
names, addresses, proxied and TTL.

The names entry answers for: radar (DNS only: the users' subscription, every
server of entry in the profiles), cdn (proxied: Cloudflare's origin for ws),
mqtt (DNS only: the owner's cavitator boards). sub is exit's (proxied).
"""
import ipaddress
import json
import os
import re
import sys
import urllib.parse
import urllib.request

ZONE = 'nekoweather.xyz'
API = os.environ.get('CF_API_BASE', 'https://api.cloudflare.com/client/v4')
ACCOUNT_CONF = os.environ.get('CF_ACCOUNT_CONF', '/root/.acme.sh/account.conf')
NAME = re.compile(r'^[a-z0-9]([a-z0-9-]*[a-z0-9])?$')


class CloudflareError(Exception):
    pass


def read_token(path: str) -> str:
    """SAVED_CF_Token from acme.sh's account.conf, read as data."""
    with open(path) as f:
        text = f.read()
    m = re.search(r"^SAVED_CF_Token=(['\"]?)([^'\"\s]+)\1\s*$", text, re.M)
    if not m:
        raise CloudflareError(f'no SAVED_CF_Token in {path}')
    return m.group(2)


def api(token: str, method: str, path: str, body=None):
    req = urllib.request.Request(
        API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            out = json.load(e)
        except ValueError:
            raise CloudflareError(f'{method} {path.split("?")[0]}: HTTP {e.code}') from None
    if not out.get('success'):
        codes = [(x.get('code'), x.get('message')) for x in out.get('errors') or []]
        raise CloudflareError(f'{method} {path.split("?")[0]}: {codes}')
    return out['result']


def main(argv) -> int:
    if len(argv) < 2 or argv[0] not in ('show', 'set'):
        print(__doc__.split('\n\n')[1], file=sys.stderr)
        return 2
    mode, args = argv[0], argv[1:]
    new_ip = None
    if mode == 'set':
        try:
            new_ip = str(ipaddress.IPv4Address(args[0]))
        except (ValueError, IndexError):
            print(f'not an IPv4 address: {args[0] if args else ""}', file=sys.stderr)
            return 2
        args = args[1:]
    if not args:
        print('no names', file=sys.stderr)
        return 2
    bad = [n for n in args if not NAME.match(n)]
    if bad:
        print(f'not a name in {ZONE}: {bad}', file=sys.stderr)
        return 2
    try:
        token = read_token(ACCOUNT_CONF)
        zones = api(token, 'GET', '/zones?' + urllib.parse.urlencode({'name': ZONE}))
        if len(zones) != 1:
            raise CloudflareError(f'zone {ZONE}: {len(zones)} found')
        zone_id = zones[0]['id']
        rc = 0
        for name in args:
            fqdn = f'{name}.{ZONE}'
            recs = api(token, 'GET', f'/zones/{zone_id}/dns_records?'
                       + urllib.parse.urlencode({'type': 'A', 'name': fqdn}))
            if len(recs) != 1:
                print(f'{fqdn}: {len(recs)} A records, skipped')
                rc = 1
                continue
            r = recs[0]
            print(f'{fqdn}: {r["content"]} proxied={r["proxied"]} ttl={r["ttl"]}')
            if mode == 'set' and r['content'] != new_ip:
                r2 = api(token, 'PATCH', f'/zones/{zone_id}/dns_records/{r["id"]}',
                         {'content': new_ip})
                print(f'  -> {r2["content"]} proxied={r2["proxied"]} ttl={r2["ttl"]}')
        return rc
    except (CloudflareError, OSError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
