"""The blocks of docs/runbooks/bot_watchdog.md for DE, run the way they are
written on a real ssh and a real sshd (AGENTS.md §83).

One container without network stands for both hosts. DE: the tunnel's key, the
hand-made unit of §70, the repo's two installers. Entry: sshd with the account
``nekovpn-de``, and a stub of the bot's HTTPS listener with the certificate the
bot makes. An operator with a key of their own pastes the blocks one after
another in a read-only copy of the repo. Their ssh and scp are the real ones;
only what names a host is filled in: DE_ADDR, ENTRY_ADDR, STAMP. The one
stand-in is ``systemctl``: a unit's ExecStart as a plain process.

What it pins, in the runbook's order:
  * step 1: sshd says what the runbook expects, the running tunnel stays up;
  * the copy holds every file the installer then overwrites;
  * the install brings the tunnel up with its forward to the bot, and the
    watchdog reads the bot through it;
  * the second session answers beside the running tunnel and leaves no trace;
    each fault reads in the words the runbook gives for it: the login refused,
    step 1 missing, the bot's listener down, another certificate;
  * the old unit put back alone never logs in; the block of «Roll back» brings
    the old tunnel back, every file as it was.

Not seen here: the watchdog's unit and timer under a real systemd, Restart= of
the tunnel's unit, the path through exit (no network: it reads as down), the
dashboard step, a command sent to the wrong one of the two hosts.

Needs docker; the first run also the internet, for Debian's packages (an image
of 200 MB, a new one per Dockerfile). Half a minute afterwards. CI deselects it:
run it by hand after a change to the runbook, an installer or the tunnel's unit.
"""

import hashlib
import os
import re
import secrets
import shutil
import subprocess
import textwrap
import time
from collections import namedtuple
from pathlib import Path

import pytest

from bot.services import hop_tls

pytestmark = [pytest.mark.requires_docker, pytest.mark.requires_network]

REPO = Path(__file__).resolve().parents[2]
RUNBOOK = (REPO / 'docs' / 'runbooks' / 'bot_watchdog.md').read_text(encoding='utf-8')
# DE's release: its ssh client, whose words the runbook quotes, and its python.
DOCKERFILE = '''
FROM debian:12-slim
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\
    openssh-server openssh-client iproute2 procps python3 && rm -rf /var/lib/apt/lists/*
'''
# Another Dockerfile is another tag: the stand never runs on a stale image.
IMAGE = 'nekovpn-bw-runbook-stand:' + hashlib.sha256(DOCKERFILE.encode()).hexdigest()[:12]
HOST = '127.0.0.1'                          # DE's address and entry's
UNIT = 'nekovpn-revssh-de'
FORWARD, LISTENER = '127.0.0.1:18448', '127.0.0.1:8448'     # DE's way to the bot, and its end on entry
# Port of entry's docker bridge: port of DE behind it (§70, §71). Entry's sshd
# allows these four; a new -R in the unit needs PermitListen there, and here.
BRIDGE = {'172.17.0.1:19988': 8888, '172.17.0.1:19526': 2026, '172.17.0.1:19541': 443, '172.17.0.1:19544': 18444}
REMOTE = ' '.join(f'-R {there}:127.0.0.1:{here}' for there, here in BRIDGE.items())
# What step 1 tells to write into that sshd's block for the account.
STEP_1 = ('AllowTcpForwarding yes', f'PermitOpen {LISTENER}')
# What the hand-made tunnel is made of, and the installer rewrites.
TUNNEL_SET = (f'/etc/systemd/system/{UNIT}.service', '/etc/nekovpn-revssh/known_hosts',
              '/usr/local/lib/nekovpn-revssh/sf.py')
# The unit as §70 made it: everything on the command line, entry's host key
# looked up by its address.
HANDMADE = f'''[Service]
ExecStart=/usr/bin/ssh -N -i /root/.ssh/nekovpn_de_revssh -o IdentitiesOnly=yes -o BatchMode=yes \
-o UserKnownHostsFile=/etc/nekovpn-revssh/known_hosts -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
-o ProxyCommand='/usr/bin/python3 -I /usr/local/lib/nekovpn-revssh/sf.py %%h %%p' {REMOTE} nekovpn-de@{HOST}
Restart=always
'''
# No Restart=: a tunnel that dies stays dead. A verb it does not know is an
# error, never a silent success.
SYSTEMCTL = r'''#!/bin/bash
run=/run/stand
pid_of() {          # the unit's process, 0 when it is gone; a zombie is gone
    local p; p=$(cat "$run/${1%.service}.pid" 2>/dev/null)
    if grep -qs '^State:[[:space:]]*[^[:space:]ZX]' "/proc/${p:-none}/status"; then echo "$p"; else echo 0; fi
}
soon() { for _ in $(seq 100); do "$@" && return; sleep 0.1; done; return 1; }
gone() { [ "$(pid_of "$1")" = 0 ] && ! pgrep -u nekovpn-de >/dev/null; }
listens_again() { [ "$(grep -c 'listening on 0.0.0.0' $run/sshd.log)" -gt "$1" ]; }
case "$*" in
    --version) echo 'systemd 252 (the stand)' ;;
    daemon-reload | 'enable '*) ;;
    'restart '*)    # entry must have let go of the old session's ports: nothing here would try again
        u=${2%.service}; p=$(pid_of "$u"); [ "$p" = 0 ] || kill "$p"; soon gone "$u" || exit 1
        cmd=$(sed -n 's/^ExecStart=//p' "/etc/systemd/system/$u.service" | sed 's/%%/%/g')
        bash -c "exec ${cmd:?no ExecStart in $u}" </dev/null >"$run/$u.log" 2>&1 &
        echo $! >"$run/$u.pid" ;;
    'reload ssh')   # the next line of a block connects at once here, with no network in between
        n=$(grep -c 'listening on 0.0.0.0' $run/sshd.log); kill -HUP "$(cat /run/sshd.pid)"; soon listens_again "$n" ;;
    'is-active '*) if [ "$(pid_of "$2")" = 0 ]; then echo inactive; exit 3; else echo active; fi ;;
    'show -p MainPID --value '*) pid_of "$5" ;;
    *) echo "the stand's systemctl does not know: $*" >&2; exit 64 ;;
esac
'''
# The operator's shell. A block is read whole before it runs, as a paste is;
# its variables are there for the next one; a line that fails is marked.
PASTE = r'''
cd /repo; [ -f ~/vars ] && . ~/vars
nl=$'\n'
trap 's=$?; [ "${BASH_SOURCE[0]}" = "$1" ] && echo "[line $LINENO ended with $s: ${BASH_COMMAND%%$nl*}]"' ERR
. "$1" </dev/null
trap - ERR
declare -p DE B D KEY >~/vars 2>/dev/null
'''
SETUP = r'''
set -eu
chmod 755 /usr/bin/systemctl
new_key() { install -d -m 700 "${1%/*}"; ssh-keygen -q -t ed25519 -N '' -f "$1"; }
useradd -m -s /bin/bash -u "$1" op                          # the checkout is theirs
useradd -m -s /usr/sbin/nologin nekovpn-de; usermod -p '*' nekovpn-de
ip addr add 172.17.0.1/32 dev lo
entry="127.0.0.1 $(cut -d' ' -f1,2 /etc/ssh/ssh_host_ed25519_key.pub)"

new_key /home/op/.ssh/vkbot_deploy
echo "$entry" >/home/op/.ssh/known_hosts
printf '%s\n' 'Host entry' 'HostName 127.0.0.1' 'User root' 'IdentityFile ~/.ssh/vkbot_deploy' >/home/op/.ssh/config
chown -R op: /home/op/.ssh
new_key /root/.ssh/nekovpn_de_revssh
cp /home/op/.ssh/vkbot_deploy.pub /root/.ssh/authorized_keys
install -d -m 700 /home/nekovpn-de/.ssh
echo "restrict,port-forwarding,command=\"/bin/false\" $(cat /root/.ssh/nekovpn_de_revssh.pub)" \
    >/home/nekovpn-de/.ssh/authorized_keys
chown -R nekovpn-de: /home/nekovpn-de/.ssh

mkdir -p /run/sshd /run/stand /etc/nekovpn-revssh /usr/local/lib/nekovpn-revssh
echo "$entry" >/etc/nekovpn-revssh/known_hosts
# with a line of its own, so that the installer's copy is another file
{ cat /repo/scripts/sf_proxycommand.py; echo '# copied by hand'; } >/usr/local/lib/nekovpn-revssh/sf.py
/usr/sbin/sshd -E /run/stand/sshd.log
'''
BOT = '''
import http.server, json, ssl, sys
class Bot(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"status": "healthy", "version": "stand1 2026-12-26T00:00:00Z"}).encode()
        self.send_response(200 if self.path == "/health" else 404)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); tls.load_cert_chain(sys.argv[1])
server = http.server.ThreadingHTTPServer(("127.0.0.1", 8448), Bot)
server.socket = tls.wrap_socket(server.socket, server_side=True)
server.serve_forever()
'''


# ------------------------------------------------------------ the runbook --

def block(marker, **names):
    """The one shell block with ``marker`` in it, as it is written: only what
    names a host, and what ``names`` gives, is filled in."""
    found = [body for _, body in re.findall(r'^( *)```bash\n(.*?)^\1```$', RUNBOOK, re.S | re.M) if marker in body]
    assert len(found) == 1, f'{len(found)} blocks of the runbook hold {marker!r}'
    text = textwrap.dedent(found[0])
    for name, value in {'DE_ADDR': HOST, 'ENTRY_ADDR': HOST, **names}.items():
        text = text.replace(name, value)
    return text


def promised(words, text=RUNBOOK):
    """Words the stand waits for are the runbook's own: they must be in it."""
    assert f'`{words}' in text, f'the runbook does not say `{words}` there'
    return words


def answers():
    """What the runbook says of the second session's answers, under its block."""
    return RUNBOOK.split('вторая сессия', 1)[1].split('**Install:**', 1)[0]


# -------------------------------------------------------------- the hosts --

def _docker(*args, stdin='', check=True, timeout=90):
    r = subprocess.run(['docker', *args], input=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=timeout)
    if check and r.returncode:
        raise AssertionError(f'docker {" ".join(args[:4])}: {r.stdout.strip()[-1500:]}')
    return r


Look = namedtuple('Look', 'tunnel clients ports')


class Stand:
    def __init__(self, name, tmp):
        self.name = name
        # --init reaps: a dead tunnel left a zombie would pass for a live one.
        # The sleep ends a stand whose pytest was killed.
        _docker('run', '-d', '--rm', '--init', '--name', name, '--network', 'none', '--cap-add', 'NET_ADMIN',
                '--memory', '256m', '--memory-swap', '256m', '-v', f'{REPO}:/repo:ro', IMAGE, 'sleep', '900')
        self.put('/usr/bin/systemctl', SYSTEMCTL)
        self.entry_allows('AllowTcpForwarding remote')                       # as §70 left it
        self.root(SETUP, str(os.getuid() or 1000))
        self.put('/home/op/paste.sh', PASTE, user='op')
        self.put('/root/bot.py', BOT)
        for cert in ('hop', 'other'):
            pem = Path(hop_tls.generate(str(tmp / cert), HOST))
            self.put(f'/root/{cert}.pem', pem.read_text() + pem.with_name(hop_tls.KEY_FILE).read_text())
        # what «Before» of the runbook leaves with the operator
        self.put('/tmp/entry-hop.pem', (tmp / 'hop' / hop_tls.CERT_FILE).read_text(), user='op')
        self.bot('hop')
        self.put(TUNNEL_SET[0], HANDMADE)
        self.root(f'systemctl restart {UNIT}')
        self.wait(lambda: set(BRIDGE) <= self.look().ports, 'the hand-made tunnel up')

    def root(self, command, *args):
        return _docker('exec', self.name, 'bash', '-c', command, 'bash', *args).stdout

    def put(self, path, text, user='root'):
        _docker('exec', '-i', '-u', user, self.name, 'sh', '-c', f'cat > {path}', stdin=text)

    def paste(self, text, fails=None, timeout=120):
        """A block in the operator's shell; what the terminal shows. No line
        of it may fail, or exactly the one that holds ``fails``."""
        self.put('/home/op/block.sh', text, user='op')
        try:
            out = _docker('exec', '-u', 'op', self.name, 'bash', '/home/op/paste.sh', '/home/op/block.sh',
                          check=False, timeout=timeout).stdout
        except subprocess.TimeoutExpired as e:
            shown = e.stdout or b''
            shown = shown.decode(errors='replace') if isinstance(shown, bytes) else shown
            raise AssertionError(f'the block did not end in {timeout} s:\n{shown}\n--- the block:\n{text}') from None
        failed = re.findall(r'^\[line \d+ ended with .*', out, re.M)
        assert len(failed) == bool(fails) and all(fails in line for line in failed), \
            f"{out}\n--- the tunnel's ssh:\n{self.said()}\n--- the block:\n{text}"
        return out

    def wait(self, true, what, timeout=30):
        end = time.monotonic() + timeout
        while not true():
            assert time.monotonic() < end, \
                f"{what}: not within {timeout} s\n{self.look()}\n--- the tunnel's ssh:\n{self.said()}"
            time.sleep(0.1)

    def look(self):
        """The tunnel's process (0: none), every ssh client, every open port."""
        tunnel, clients, *ports = self.root(
            f'systemctl show -p MainPID --value {UNIT}; echo $(pgrep -x ssh); ss -Hltn').splitlines()
        return Look(tunnel, clients.split(), {line.split()[3] for line in ports})

    def said(self):
        """ssh's own words since the unit was last started."""
        return self.root(f'cat /run/stand/{UNIT}.log 2>/dev/null || true')

    def files(self, where='/etc /usr/local /root'):
        """{path: sha256}; the copies of step 2 only when one is asked for."""
        out = self.root(f'find {where} -path /root/nekovpn-backups -prune -o -type f -exec sha256sum {{}} +')
        return {path: sha for sha, path in (line.split('  ', 1) for line in out.splitlines())}

    def entry_allows(self, *lines):
        """sshd's hand-made block for the account (§70), with these lines."""
        self.put('/etc/ssh/sshd_config.d/61-nekovpn-de.conf', '\n'.join(
            ['Match User nekovpn-de', *lines, 'GatewayPorts clientspecified', f'PermitListen {" ".join(BRIDGE)}', '']))

    def bot(self, cert=None):
        """The bot's HTTPS listener with that certificate, or none."""
        _docker('exec', self.name, 'pkill', '-f', '/root/bot.py', check=False)
        self.wait(lambda: LISTENER not in self.look().ports, "the bot's listener down")
        if cert:
            _docker('exec', '-d', self.name, 'python3', '-I', '/root/bot.py', f'/root/{cert}.pem')
            self.wait(lambda: LISTENER in self.look().ports, "the bot's listener up")

    def watchdog_reads(self):
        """The watchdog's line about the installed tunnel."""
        out = self.root('nekovpn-bot-watchdog check || true')
        line = re.search(r'^de \(.*?\): (.*)$', out, re.M)
        assert line, out
        return line.group(1)

    def second_session(self):
        """Its block, beside the running tunnel: the host ends as it was.
        Returns the watchdog's lines and ssh's: two streams, in any order."""
        before = self.look()
        out = self.paste(block('вторая сессия'), timeout=60)          # left alone, the session lives for 90
        self.wait(lambda: self.look() == before, f'the host as before the second session, {before}\n{out}\n')
        # told to go, ssh may find its ProxyCommand gone first: that line the runbook explains, and no other
        goodbye = promised('client_loop: send disconnect: Broken pipe', answers())
        lines = [line for line in out.splitlines() if line != goodbye]
        answer = [line for line in lines if line.startswith(('try (', 'вердикт: '))]
        return answer, '\n'.join(line for line in lines if line not in answer)


# -------------------------------------------- the steps, in their order --

def step_1_opens_the_listener_to_the_account(s):
    before = s.look()
    s.entry_allows(*map(promised, STEP_1))              # by hand, before its block
    out = s.paste(block('sshd -T -C'))
    assert set(out.splitlines()) == {promised('allowtcpforwarding yes'), promised('permitopen 127.0.0.1:8448'),
                                     f'permitlisten {" ".join(BRIDGE)}'}, out
    assert s.look() == before


def the_copy_holds_the_whole_set(s):
    out = s.paste(block('B=/root/nekovpn-backups/revssh-de-$(date'))
    s.copy, s.before = s.root('. /home/op/vars; echo "$B"').strip(), s.files()
    kept = s.files(s.copy)
    assert sorted(out.split()) == sorted(kept)                          # the block lists what it kept
    assert [p for p in TUNNEL_SET if s.before[p] not in kept.values()] == [], f'not in the copy; it holds:\n{out}'


def the_install_replaces_the_tunnel(s):
    old = s.look().tunnel
    out = s.paste(block('install_revssh.sh --role de'))
    assert f'installed: entry-node = {HOST}, running: {UNIT}.service' in out, out
    assert promised(FORWARD) in out.splitlines()[-1], out
    now = s.look()
    assert now.tunnel not in ('0', old) and {FORWARD, *BRIDGE} <= now.ports, f"{now}\n--- the tunnel's ssh:\n{s.said()}"
    # whatever it wrote over, the copy has
    files, kept = s.files(), s.files(s.copy).values()
    changed = {p for p, was in s.before.items() if files.get(p) != was}
    assert changed >= set(TUNNEL_SET)
    assert [p for p in changed if s.before[p] not in kept] == [], 'written over and not in the copy'


def the_watchdog_reads_the_bot_through_it(s):
    out = s.paste(block('install_bot_watchdog.sh --exit-url'), fails='nekovpn-bot-watchdog check')
    # that line fails for the path through exit alone: there is no network here
    assert re.search(r'^exit \(.*\): не отвечает — имя не находится$', out, re.M), out
    assert re.search(r'^de \(.*\): отвечает, версия stand1$', out, re.M), out


def the_second_session_answers_beside_it(s):
    answer, ssh = s.second_session()
    assert answer == [promised('try (вторая сессия): отвечает, версия') + ' stand1', promised('вердикт: ok')], ssh
    # a session that could not take its port says so, and the running tunnel would have answered for it
    assert ssh == ''


def _reads(session, reason, ssh_says=''):
    """The answer is the runbook's, and ssh said why."""
    answer, ssh = session
    assert answer == [f'try (вторая сессия): не отвечает — {promised(reason, answers())}', 'вердикт: down'], ssh
    assert ssh_says in ssh


def a_refused_login_reads_as_no_tunnel(s):
    keys = '/home/nekovpn-de/.ssh/authorized_keys'
    s.root(f'mv {keys} {keys}.off')
    _reads(s.second_session(), 'порт закрыт: туннель не поднят', 'Permission denied')
    assert s.watchdog_reads() == 'отвечает, версия stand1'      # the running tunnel does: it was not the one asked
    s.root(f'mv {keys}.off {keys}')


def a_missing_step_1_reads_as_entrys_refusal(s):
    s.entry_allows('AllowTcpForwarding remote')
    s.root('systemctl reload ssh')
    _reads(s.second_session(), 'соединение оборвано: порт туннеля открыт, порт бота за ним закрыт',
           promised('administratively prohibited', answers()))
    assert s.watchdog_reads() == 'отвечает, версия stand1'      # the running session keeps the rules it came with
    s.entry_allows(*STEP_1)
    s.root('systemctl reload ssh')


def a_listener_that_is_down_reads_as_a_failed_connect(s):
    s.bot()
    _reads(s.second_session(), 'соединение оборвано: порт туннеля открыт, порт бота за ним закрыт',
           promised('connect failed', answers()))


def another_certificate_is_told(s):
    s.bot('other')
    _reads(s.second_session(), 'сертификат не тот')
    s.bot('hop')


def the_old_unit_alone_never_logs_in(s):
    unit = TUNNEL_SET[0]
    s.root(f'cp -a {unit} /run/stand/installed && cp -a {s.copy}/{UNIT}.service {unit} && systemctl restart {UNIT}')
    s.wait(lambda: s.look().tunnel == '0', 'the old unit gives up')
    assert promised('Host key verification failed') in s.said() and not s.look().ports & set(BRIDGE), s.said()
    s.root(f'cp -a /run/stand/installed {unit} && systemctl restart {UNIT}')
    s.wait(lambda: {FORWARD, *BRIDGE} <= s.look().ports, 'the installed tunnel up again')


def the_roll_back_brings_the_old_tunnel_back(s):
    out = s.paste(block('revssh-de-STAMP', STAMP=s.copy.split('revssh-de-')[1]))
    s.wait(lambda: set(BRIDGE) <= s.look().ports, f'the old tunnel up\n{out}')
    assert FORWARD not in s.look().ports
    files = s.files()
    assert [p for p, was in s.before.items() if files.get(p) != was] == [], 'not as it was'
    assert s.watchdog_reads().startswith('не отвечает — ' + promised('порт закрыт'))


STEPS = [step_1_opens_the_listener_to_the_account, the_copy_holds_the_whole_set, the_install_replaces_the_tunnel,
         the_watchdog_reads_the_bot_through_it, the_second_session_answers_beside_it,
         a_refused_login_reads_as_no_tunnel, a_missing_step_1_reads_as_entrys_refusal,
         a_listener_that_is_down_reads_as_a_failed_connect, another_certificate_is_told,
         the_old_unit_alone_never_logs_in, the_roll_back_brings_the_old_tunnel_back]


class Story:
    """Each step runs once, in order. One asked for alone (-k) brings the ones
    before it. After a failure nothing later runs: those tests only name it."""

    def __init__(self, stand):
        self.stand, self.done, self.broken = stand, 0, None

    def reach(self, step):
        while self.done <= STEPS.index(step):
            if self.broken:
                pytest.fail(f'not reached: «{self.broken}» failed', pytrace=False)
            self.broken = STEPS[self.done].__name__             # until it has passed
            STEPS[self.done](self.stand)
            self.done, self.broken = self.done + 1, None


@pytest.fixture(scope='module')
def story(tmp_path_factory):
    try:
        if not shutil.which('docker') or not shutil.which('openssl') or _docker('version', check=False).returncode:
            pytest.skip('docker or openssl is not available')
        if _docker('image', 'inspect', IMAGE, check=False).returncode:
            built = _docker('build', '-q', '-t', IMAGE, '-', stdin=DOCKERFILE, check=False, timeout=900)
            if built.returncode:
                pytest.skip(f'could not build the image: {built.stdout.strip()[-300:]}')
    except subprocess.TimeoutExpired as e:
        pytest.skip(f'docker does not answer: {e}')
    name = f'nekovpn-bw-runbook-stand-{os.getpid()}-{secrets.token_hex(3)}'      # another session may run its own
    try:
        yield Story(Stand(name, tmp_path_factory.mktemp('hop')))
    finally:
        _docker('rm', '-f', name, check=False)


@pytest.mark.parametrize('step', STEPS, ids=lambda step: step.__name__)
def test_the_runbook(story, step):
    story.reach(step)
