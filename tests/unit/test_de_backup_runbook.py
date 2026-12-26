"""docs/runbooks/de_backup.md stays true to the repo (AGENTS.md §71).

What is pinned: every file it names exists; the installer is called with flags
it knows; its shell blocks parse; the block for a moved exit changes the push
key's line and nobody else's; every error it explains is one the scripts can
give, and every command by hand is one the script has. The look through DE
runs in tests/integration/test_de_backup_stand.py.
"""

import re
import subprocess
from pathlib import Path

from tests.unit.test_de_backup_push import push_mod
from tests.unit.test_install_de_backup_sh import AUTHORIZED, FORCED

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = (REPO / 'docs' / 'runbooks' / 'de_backup.md').read_text(encoding='utf-8')
INSTALLER = (REPO / 'scripts' / 'install_de_backup.sh').read_text(encoding='utf-8')
SOURCES = ''.join((REPO / 'scripts' / name).read_text(encoding='utf-8') for name in (
    'de_backup_push.py', 'de_backup_apply.py', 'protocol_healthcheck.py'))
BLOCKS = re.findall(r'^```bash\n(.*?)^```', RUNBOOK, re.S | re.M)


def test_every_file_it_names_exists():
    named = set(re.findall(r'\b((?:scripts|systemd|docs/runbooks|docs/flows)/[A-Za-z0-9_.-]+\.(?:py|sh|service|timer|md))\b',
                           RUNBOOK))
    assert {'scripts/de_backup_push.py', 'scripts/de_backup_apply.py', 'scripts/install_de_backup.sh',
            'systemd/nekovpn-de-backup.service', 'systemd/nekovpn-de-backup-push.service',
            'systemd/nekovpn-de-backup-push.timer', 'docs/runbooks/entry_new_address.md'} <= named
    assert [n for n in named if not (REPO / n).exists()] == []


def test_the_installer_is_called_with_flags_it_knows():
    known = set(re.findall(r'^\s+(--[a-z-]+)\)', INSTALLER, re.M))
    calls = [c for body in BLOCKS for c in re.findall(r'install_de_backup\.sh (--role [^"\n#]+)', body)]
    used = {a for call in calls for a in call.split() if a.startswith('--')}
    assert used == known - {'--key'}
    assert len(calls) == 5 and all(c.startswith(('--role exit', '--role de')) for c in calls)


def test_the_shell_blocks_parse():
    assert len(BLOCKS) >= 12
    for body in BLOCKS:
        r = subprocess.run(['bash', '-n'], input=body, capture_output=True, text=True)
        assert r.returncode == 0, (body[:80], r.stderr)


def test_exit_moved(tmp_path):
    [block] = [b for b in BLOCKS if 'authorized_keys' in b]
    keys = tmp_path / '.ssh' / 'authorized_keys'
    keys.parent.mkdir()
    keys.write_text(AUTHORIZED.format(options='from="203.0.113.9",', forced=FORCED)
                    + 'from="198.51.100.4" ssh-ed25519 AAAAone-more their-key\n')
    before = keys.read_text()
    r = subprocess.run(['bash', '-c', block.replace('$DE', 'bash -c').replace('/root/', f'{tmp_path}/')
                        .replace('EXIT_ADDR', '203.0.113.77')], capture_output=True, text=True, timeout=30)
    assert (r.returncode, r.stdout, r.stderr) == (0, '1\n', '')
    assert keys.read_text() == before.replace('203.0.113.9', '203.0.113.77')
    [copy] = tmp_path.glob('authorized_keys.bak-*')
    assert copy.read_text() == before


def test_a_new_push_keys_line_is_the_one_the_block_looks_for():
    [line] = [l.strip() for l in RUNBOOK.splitlines() if l.strip().startswith('restrict,')]
    assert line.startswith(f'restrict,from="EXIT_ADDR",{FORCED} ssh-ed25519 ')


def test_every_error_it_explains_is_one_the_scripts_give():
    table = RUNBOOK.split('| It says | What it is |')[1].split('\n\n')[0]
    says = [w for row in table.splitlines()[2:] for w in re.findall(r'`([^`]+)`', row.split('|')[1])]
    assert len(says) >= 10
    of_ssh = {'No route to host', 'Connection timed out', 'Permission denied', 'Host key verification failed'}
    for words in set(says) - of_ssh:
        words = words.replace(str(push_mod.STLS_PORT), '{STLS_PORT}').replace('backup down', "backup {'active' if up else 'down'}")
        # A line broken in the source reads whole here.
        assert words in re.sub(r'"\s*\n\s*f?"', '', SOURCES), words
    assert "this host's own addresses do not read" in table and "this host's own addresses do not read" in SOURCES


def test_the_commands_by_hand_are_the_scripts():
    used = set(re.findall(r'nekovpn-de-backup-push ([a-z]+(?: --names)?)\b', RUNBOOK))
    assert used == {'push', 'status', 'status --names'}


def test_the_way_through_de_is_the_tunnels():
    unit = (REPO / 'systemd' / 'nekovpn-revssh-de.service').read_text(encoding='utf-8')
    host, port = re.search(r'-R ([\d.]+):(\d+):127\.0\.0\.1:18444 ', unit).groups()
    assert f'ss.update(server="{host}", server_port={port})' in RUNBOOK
    assert f'"sport = :{port}"' in RUNBOOK and f'`{host}:{port}`' in RUNBOOK
