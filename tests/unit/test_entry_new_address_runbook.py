"""docs/runbooks/entry_new_address.md stays true to the repo (AGENTS.md §80).

What is pinned: every script and unit it names exists; the installer is called
with flags it knows and with the units of its role; the ports it tells you to
look for on entry are exactly the units' forwards.
"""

import re
import shlex
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = (REPO / 'docs' / 'runbooks' / 'entry_new_address.md').read_text()
INSTALLER = (REPO / 'scripts' / 'install_revssh.sh').read_text()


def test_every_script_and_unit_it_names_exists():
    named = set(re.findall(r'\b((?:scripts|systemd)/[A-Za-z0-9_.-]+\.(?:py|sh|service))\b', RUNBOOK))
    assert {'scripts/install_revssh.sh', 'scripts/sf_proxycommand.py', 'scripts/cf_dns.py',
            'scripts/deploy_entry_bot.sh'} <= named
    missing = [n for n in named if not (REPO / n).exists()]
    assert missing == []


def test_the_installer_is_called_with_flags_it_knows():
    known = set(re.findall(r'^\s+(--[a-z-]+)\)', INSTALLER, re.M))
    assert known == {'--role', '--entry', '--host-key', '--key'}
    calls = re.findall(r'install_revssh\.sh (--role [^"&\n]+)', RUNBOOK)
    assert len(calls) == 2
    for call in calls:
        flags = {a for a in shlex.split(call.replace("'$KEY'", 'KEY')) if a.startswith('--')}
        assert flags <= known and {'--role', '--entry', '--host-key'} <= flags


def test_each_role_is_given_its_own_units():
    exit_block = RUNBOOK.split('**Exit:**')[1].split('**DE:**')[0]
    de_block = RUNBOOK.split('**DE:**')[1].split('## 4.')[0]
    assert '--role exit' in exit_block and '--role de' in de_block
    assert set(re.findall(r'systemd/(nekovpn-revssh[a-z-]*\.service)', exit_block)) == \
        {'nekovpn-revssh.service', 'nekovpn-revssh-ctl.service'}
    assert set(re.findall(r'systemd/(nekovpn-revssh[a-z-]*\.service)', de_block)) == \
        {'nekovpn-revssh-de.service'}


def test_the_ports_to_look_for_are_the_units_forwards():
    listen = set()
    for unit in ('nekovpn-revssh.service', 'nekovpn-revssh-ctl.service', 'nekovpn-revssh-de.service'):
        text = (REPO / 'systemd' / unit).read_text()
        listen |= set(re.findall(r'-R (?:127\.0\.0\.1|172\.17\.0\.1):(\d+):', text))
    told = RUNBOOK.split('Expect:')[1].split("exit's own")[0]
    assert set(re.findall(r'\b(19\d{3})\b', told)) == listen


def test_the_containers_to_restart_after_a_new_dns_list_are_the_healthchecks():
    """A container keeps the list it started with (§78): the runbook restarts
    the ones the healthcheck compares."""
    script = (REPO / 'scripts' / 'protocol_healthcheck.py').read_text()
    names = dict(re.findall(r"^(PROBE_SIDECAR|MIHOMO_SIDECAR) = '([\w-]+)'", script, re.M))
    listed = re.search(r'^DNS_CONTAINERS = \((.+)\)$', script, re.M).group(1).split(', ')
    step = RUNBOOK.split('> /etc/resolv.conf')[1].split('## 5.')[0]
    told = re.search(r"docker restart ([\w -]+)'", step).group(1).split()
    assert told == [names.get(n, n.strip("'")) for n in listed] and len(told) == 3
