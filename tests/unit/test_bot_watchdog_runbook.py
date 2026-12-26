"""docs/runbooks/bot_watchdog.md stays true to the repo (AGENTS.md §83).

What is pinned: every script and unit it names exists; both installers are
called with flags they know; the ports it names are the tunnel unit's
forward; its shell blocks parse; the settings it shows by hand are settings
the script takes; every reason it explains is one the script can give, and
every command it runs by hand is one the wrapper allows.

What the install of 2026-12-24 added: the tunnel's backup and its roll back
cover everything the installer writes (the unit put back alone never logged
in); the second session before the unit is replaced is the installed tunnel
on a spare port; the unit is started once by hand before its timer.
"""

import importlib.util
import json
import re
import shlex
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = (REPO / 'docs' / 'runbooks' / 'bot_watchdog.md').read_text(encoding='utf-8')
WATCHDOG = REPO / 'scripts' / 'bot_watchdog.py'
INSTALLER = (REPO / 'scripts' / 'install_bot_watchdog.sh').read_text(encoding='utf-8')
REVSSH = (REPO / 'scripts' / 'install_revssh.sh').read_text(encoding='utf-8')
DE_UNIT = (REPO / 'systemd' / 'nekovpn-revssh-de.service').read_text(encoding='utf-8')

_spec = importlib.util.spec_from_file_location('bot_watchdog_for_runbook', WATCHDOG)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)


def blocks(lang):
    return re.findall(rf'```{lang}\n(.*?)```', RUNBOOK, re.S)


def flags_of(installer):
    return set(re.findall(r'^\s+(--[a-z-]+)\)', installer, re.M))


def default_dir(installer, name):
    """NAME="${SOME_ENV:-/the/default}" in an installer: the default."""
    return re.search(rf'^{name}="\$\{{[A-Z_]+:-([^}}]+)\}}"$', installer, re.M).group(1)


def the_block_with(marker, text=RUNBOOK):
    (found,) = [b for b in re.findall(r'```bash\n(.*?)```', text, re.S) if marker in b]
    return found


def test_every_script_unit_and_document_it_names_exists():
    named = set(re.findall(
        r'\b((?:scripts|systemd|docs/runbooks|docs/flows)/[A-Za-z0-9_.-]+\.(?:py|sh|service|timer|md))\b',
        RUNBOOK))
    assert {'scripts/bot_watchdog.py', 'scripts/install_bot_watchdog.sh',
            'scripts/install_revssh.sh', 'scripts/sf_proxycommand.py',
            'systemd/nekovpn-bot-watchdog.service', 'systemd/nekovpn-bot-watchdog.timer',
            'systemd/nekovpn-revssh-de.service', 'docs/runbooks/entry_new_address.md',
            'docs/flows/11-monitoring-dpi.md'} <= named
    assert [n for n in named if not (REPO / n).exists()] == []


def test_both_installers_are_called_with_flags_they_know():
    calls = re.findall(r'install_bot_watchdog\.sh((?: --[a-z-]+(?: [^\s"&`]+)?)*)', RUNBOOK)
    used = {a for call in calls for a in call.split() if a.startswith('--')}
    assert used == {'--exit-url', '--pin', '--enable', '--disable'}
    assert used | {'--fingerprint', '--tunnel-port'} == flags_of(INSTALLER)
    assert '`--fingerprint`' in RUNBOOK
    revssh = re.findall(r'install_revssh\.sh (--role [^"\n`]+)', RUNBOOK)
    assert revssh
    for call in revssh:
        flags = {a for a in shlex.split(call.replace("'$KEY'", 'KEY')) if a.startswith('--')}
        assert flags <= flags_of(REVSSH) and '--role' in flags
    assert all(call.startswith('--role de') for call in revssh)


def test_the_ports_are_the_tunnels_forward():
    local, remote = re.search(r'-L 127\.0\.0\.1:(\d+):127\.0\.0\.1:(\d+)', DE_UNIT).groups()
    assert f'-L 127.0.0.1:{local}:127.0.0.1:{remote}' in RUNBOOK
    # what entry's sshd must allow is where the forward ends
    assert f'PermitOpen 127.0.0.1:{remote}' in RUNBOOK
    assert f'permitopen 127.0.0.1:{remote}' in RUNBOOK
    assert f'"sport = :{local}"' in RUNBOOK and f'`127.0.0.1:{local}`' in RUNBOOK
    # and the installer's default port is the same one
    assert re.search(rf'\bport={local}\b', INSTALLER)


def test_the_shell_blocks_parse():
    found = blocks('bash')
    assert len(found) >= 5
    for body in found:
        r = subprocess.run(['bash', '-n'], input=body, capture_output=True, text=True)
        assert r.returncode == 0, (body[:80], r.stderr)


def test_the_settings_by_hand_are_settings_the_script_takes():
    (example,) = blocks('json')
    settings = wd.clean_settings(json.loads(example))
    assert wd.usable(settings) and settings['thread_id'] == 77
    # the file's name is the one the unit hands over as a credential
    assert '/etc/nekovpn-bot-watchdog/manual-settings.json' in RUNBOOK
    assert ('LoadCredential=manual-settings:/etc/nekovpn-bot-watchdog/manual-settings.json'
            in (REPO / 'systemd' / 'nekovpn-bot-watchdog.service').read_text())


def test_every_reason_it_explains_is_one_the_script_gives():
    table = RUNBOOK.split('## What a reason means')[1].split('## After a change')[0]
    reasons = re.findall(r'^\| `([^`]+)` \|', table, re.M)
    assert len(reasons) >= 7
    source = WATCHDOG.read_text(encoding='utf-8')
    for reason in reasons:
        # "HTTP 52x: <hint>" stands for a status and its hint
        hint = re.sub(r'^HTTP \d+x?: ', '', reason)
        # the bot's own word and code are filled in by the script
        hint = re.sub(r'«[^»]+» \(HTTP \d+\)', '«{word}» (HTTP {status})', hint)
        assert hint in source, reason
    # and the tunnel's reasons are all there: those are the ones that say where it broke
    for exc in (ConnectionRefusedError(111, 'x'), ConnectionResetError(104, 'x'), TimeoutError()):
        assert wd.why(exc, 'tunnel') in reasons


def test_the_commands_by_hand_are_ones_the_wrapper_allows():
    allowed = re.search(r'^\s+([a-z|-]+)\) ;;$', INSTALLER, re.M).group(1).split('|')
    used = set(re.findall(r'nekovpn-bot-watchdog ([a-z][a-z-]*)', RUNBOOK))
    assert used and used <= set(allowed), used - set(allowed)


def test_the_tunnels_backup_and_roll_back_cover_what_the_installer_writes():
    # The installer rewrites the unit, entry's address and host key next to it
    # and the helper. The hand-made unit of §70 looked the host key up by
    # entry's address: put back alone on 2026-12-24's files it would never
    # have logged in ("Host key verification failed").
    conf, lib = default_dir(REVSSH, 'CONF_DIR'), default_dir(REVSSH, 'LIB_DIR')
    units = default_dir(REVSSH, 'UNIT_DIR')
    for written in ('"$CONF_DIR/known_hosts"', '"$CONF_DIR/ssh_config"', '"$LIB_DIR/sf.py"',
                    '"$UNIT_DIR/$u"'):
        assert written in REVSSH, written
    keep = the_block_with('B=/root/nekovpn-backups/revssh-de-$(date')
    for path in (f'{units}/nekovpn-revssh-de.service', conf, lib):
        assert f'cp -a {path} $B/' in keep, path
    restore = the_block_with('cp -a $B/', RUNBOOK.split('## Roll back')[1])
    assert f'cp -a $B/nekovpn-revssh-de.service {units}/ ' in restore
    # a directory kept under a name is put back from that name, into the
    # directory the installer writes
    for name, where in (('etc-nekovpn-revssh', conf), ('lib-nekovpn-revssh', lib)):
        assert f'cp -a {where} $B/{name} ' in keep
        assert f'cp -a $B/{name}/. {where}/ ' in restore
    assert restore.rstrip().endswith('systemctl daemon-reload && systemctl restart nekovpn-revssh-de"')


def test_the_second_session_is_the_installed_tunnel_on_a_spare_port():
    trial = the_block_with('вторая сессия')
    conf = default_dir(REVSSH, 'CONF_DIR')
    alias = re.search(r'^ALIAS=(\S+)$', REVSSH, re.M).group(1)
    local, remote = re.search(r'-L 127\.0\.0\.1:(\d+):127\.0\.0\.1:(\d+)', DE_UNIT).groups()
    spare, to = re.search(
        rf'ssh -F {conf}/ssh_config -N -L 127\.0\.0\.1:(\d+):127\.0\.0\.1:(\d+) {alias} &$',
        trial, re.M).groups()
    # the same destination by another local port: the running tunnel keeps its
    # own, and only this session can make the trial answer
    assert to == remote and spare != local
    # the config it looks with: that port alone, the hop's name, the installed pin
    doc = json.loads(re.search(r"printf '(\{.*\})\\n' >", trial).group(1))
    (path,) = wd.parse_config(doc)['paths']
    assert (path['port'], path['kind'], path['tls_name']) == (int(spare), 'tunnel', 'entry-hop.invalid')
    assert path['ca_file'] == default_dir(INSTALLER, 'CONF_DIR') + '/entry-hop.pem'
    assert not path['settings']                      # a trial never asks for the token
    assert (f'python3 -I {default_dir(INSTALLER, "LIB_DIR")}/bot_watchdog.py check --config "$T/try.json"'
            in trial)
    # it asks for the port first, ends by itself and is told to go
    assert trial.index(f'"sport = :{spare}"') < trial.index('ssh -F')
    assert re.search(r'^timeout \d+ ssh -F ', trial, re.M) and 'kill $!' in trial
    # what the runbook reads off it are reasons of the table, in the script's words
    told = RUNBOOK.split('Expect `try (вторая сессия)')[1].split('The trial reads')[0]
    table = RUNBOOK.split('## What a reason means')[1].split('## After a change')[0]
    reasons = re.findall(r'^- `([^`]+)` — ', told, re.M)
    assert len(reasons) == 3 and all(f'| `{reason}` |' in table for reason in reasons)
    assert f"`{path['name']} ({path['label']}): отвечает" in RUNBOOK


def test_the_unit_is_started_by_hand_before_its_timer():
    # `check` runs as root from a shell; only a start of the unit shows that
    # this host's systemd gives it its user, its credentials and its state.
    unit = (REPO / 'systemd' / 'nekovpn-bot-watchdog.service').read_text(encoding='utf-8')
    assert 'DynamicUser=yes' in unit and 'LoadCredential=' in unit
    state = re.search(r'^StateDirectory=(\S+)$', unit, re.M).group(1)
    by_hand = the_block_with('systemctl start nekovpn-bot-watchdog.service')
    assert 'systemctl show nekovpn-bot-watchdog.service -p Result' in by_hand
    assert f'ls -l /var/lib/private/{state}/' in by_hand
    assert RUNBOOK.index(by_hand) < RUNBOOK.index('install_bot_watchdog.sh --enable')
    assert RUNBOOK.index('nekovpn-bot-watchdog check') < RUNBOOK.index(by_hand)
    assert '`Result=success`' in RUNBOOK
    # the file the token ends up in is named, so that nobody prints it
    assert 'settings.json' in WATCHDOG.read_text(encoding='utf-8') and '`settings.json`' in RUNBOOK


def test_the_dashboard_step_names_what_the_page_and_the_bot_have():
    page = (REPO / 'bot' / 'webapp' / 'index.html').read_text(encoding='utf-8')
    script = (REPO / 'bot' / 'webapp' / 'app.js').read_text(encoding='utf-8')
    # the block's title and its button, as the page spells them
    for words in ('Сторож бота', 'Подключить сторожа'):
        assert words in RUNBOOK and words in page
    # what the block says when the watchdog has the token, and when it last asked
    for words in ('Сторож забрал токен', 'на связи'):
        assert words in RUNBOOK and words in script
    # the journal lines it quotes are the watchdog's own
    source = WATCHDOG.read_text(encoding='utf-8')
    assert 'taken from the bot' in source and "refused the watchdog's key" in source
    for quoted in ('settings version N taken from the bot', "the bot refused the watchdog's key"):
        assert quoted in RUNBOOK
    # and the hello it promises is the one the watchdog sends
    assert wd.hello(wd.fresh_state(), [], 0).splitlines()[0].startswith('🛡 Сторож бота подключён')
    assert '🛡 Сторож бота подключён' in RUNBOOK
    # the bot's token lifetime, in minutes, as the runbook states it
    from bot.services import watchdog_link
    assert f'for {watchdog_link.PENDING_TTL_S // 60} minutes at most' in RUNBOOK
