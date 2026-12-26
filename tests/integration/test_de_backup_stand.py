"""The spare entrance of stls on DE with real programs on both ends (AGENTS.md
§71): the panel exit runs (3x-ui 3.4.0), ssh to a real sshd, the xray both
sides run. What the unit tests take on trust from the fakes:

  * an edit in the panel is on DE after the next push, whatever
    ``bin/config.json`` says, and xray on exit is still the same process: a new
    person gets through DE, a key turned off does not;
  * a push without news leaves the spare alone, and whoever is on it;
  * one key that does not fit would have the whole list refused; push leaves
    it out and the rest get in;
  * people on the spare do not get to DE's own services, not by its address and
    not by a name that points at it;
  * the push key opens nothing but the script, only from exit's address, and
    only DE's pinned host key is spoken to.

DE is a Debian container: install_de_backup.sh --role de puts the script and
the unit there, and a ``systemctl`` of a few lines starts what the unit says. A
closed docker network, no internet; the image is built once and then cached.
Docker only; CI deselects it (pytest.ini).
"""

import base64
import json
import re
import shutil
import sqlite3
import subprocess
import time
import uuid
from contextlib import closing
from types import SimpleNamespace

import pytest

from bot.services.subscription import SubscriptionService
from tests.integration.test_user_sync_stand import (
    PANEL, PYTHON, REPO, SS, WEB, Stand, docker, wait)
from tests.unit.test_de_backup_push import push_mod
from tests.unit.test_install_de_backup_sh import FORCED, Box

pytestmark = pytest.mark.requires_docker

RUNBOOK = REPO / 'docs' / 'runbooks' / 'de_backup.md'
SINGBOX = 'ghcr.io/sagernet/sing-box:v1.11.15'          # entry's probe-proxy
IMAGE = 'nekovpn-de-stand:local'
DOCKERFILE = f'''FROM {PYTHON}
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends openssh-server socat \\
 && rm -rf /var/lib/apt/lists/* && ln -sf /usr/local/bin/python3 /usr/bin/python3 && mkdir -p /run/sshd
'''
SYSTEMCTL = r'''#!/bin/sh
[ "$1" = restart ] || exit 0
unit="/etc/systemd/system/$2.service"
[ -f "$unit" ] || exit 5
if [ -f /run/spare.pid ]; then
    kill "$(cat /run/spare.pid)"
    while kill -0 "$(cat /run/spare.pid)" 2>/dev/null; do sleep 0.1; done
fi
nohup $(sed -n 's/^ExecStart=//p' "$unit") >>/var/log/spare 2>&1 </dev/null &
echo $! > /run/spare.pid
'''
# What DE keeps for itself: a service on all its addresses.
OWN_PORT = 8099


class DeStand(Stand):
    def up(self):
        super().up()
        self.web = self.ip(self.run('web', PYTHON, 'python3', '-c', WEB))
        bin_dir = self.tmp / 'xray-bin'
        bin_dir.mkdir()
        for name in ('xray-linux-amd64', 'geoip.dat'):
            docker('cp', f'{self.panel}:/app/bin/{name}', str(bin_dir / name))
        self.de = self.run('de', IMAGE, 'sh', '-c', 'ssh-keygen -A >/dev/null; exec /usr/sbin/sshd -D -e',
                           options=('-v', f'{REPO}:/repo:ro', '-v', f'{bin_dir}:/usr/local/x-ui/bin:ro'))
        self.put('/usr/bin/systemctl', SYSTEMCTL, '755')
        self.on_de('bash', '/repo/scripts/install_de_backup.sh', '--role', 'de')
        self.address_de = self.ip(self.de)
        self.on_de('sh', '-c', f'echo "{self.address_de} self.test" >> /etc/hosts')
        self.beside('own', PYTHON, 'python3', '-c', WEB.replace('80)', f'{OWN_PORT})'))
        # The tunnel's end on entry, where haproxy sends people while exit is down.
        docker('exec', '-d', self.de, 'socat', 'TCP-LISTEN:8444,fork,reuseaddr', 'TCP:127.0.0.1:18444')
        self.apps = {}

        subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(self.tmp / 'key')], check=True)
        self.here = docker('network', 'inspect', '-f', '{{(index .IPAM.Config 0).Gateway}}', self.id).strip()
        self.let_push_in(self.here)
        self.exit = Box(self.tmp / 'exit')
        for tripwire in ('ssh', 'docker'):
            (self.exit.path / 'bin' / tripwire).unlink()
        self.conf = self.exit.path / 'conf'
        self.pin(self.host_key())

    def on_de(self, *args, stdin=None):
        r = subprocess.run(['docker', 'exec', *(['-i'] if stdin is not None else []), self.de, *args],
                           input=stdin, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, (args[:3], r.stderr[-300:], r.stdout[-300:])
        return r.stdout

    def put(self, path, text, mode):
        self.on_de('sh', '-c', f'mkdir -p "$(dirname {path})" && cat > {path} && chmod {mode} {path}', stdin=text)

    def let_push_in(self, address):
        self.put('/root/.ssh/authorized_keys', f'restrict,from="{address}",{FORCED} '
                                               + (self.tmp / 'key.pub').read_text(), '600')

    def host_key(self):
        return ' '.join(self.on_de('cat', '/etc/ssh/ssh_host_ed25519_key.pub').split()[:2])

    def pin(self, host_key):
        r = self.exit.exit('--de', self.address_de, '--host-key', host_key, '--key', str(self.tmp / 'key'))
        assert r.returncode == 0, r.stderr

    def beside(self, name, image, *args):
        """A container on DE's own network: what DE sees on its loopback."""
        full = f'{self.id}-{name}'
        self.names.append(full)
        docker('run', '-d', '--name', full, '--network', f'container:{self.de}', '--memory', '300m',
               image, *args)

    def push(self, panel=None):
        """One run of the job on exit: 'sent', or what stopped it."""
        rc = push_mod.main(['push'], {
            'DE_PUSH_CONTAINER': panel or self.panel, 'DE_PUSH_CONF_DIR': str(self.conf),
            'DE_PUSH_STATE_DIR': str(self.exit.path / 'state')})
        assert (rc == 0) is self.state()['ok']
        return self.state()['error'] or 'sent'

    def state(self):
        return json.loads((self.exit.path / 'state' / 'state.json').read_text())

    def panel_with(self, db_dir):
        """A container that has the database in ``db_dir``; it never runs."""
        full = f'{self.id}-copy'
        self.names.append(full)
        docker('create', '--name', full, '-v', f'{db_dir}:/etc/x-ui', PANEL)
        return full

    def in_the_panels_file(self):
        config = json.loads(docker('exec', self.panel, 'cat', '/app/bin/config.json'))
        return {c['email'].split('@')[0] for i in config['inbounds'] if i['tag'] == SS
                for c in i['settings']['clients']}

    def on_the_spare(self):
        config = json.loads(self.on_de('cat', '/etc/nekovpn-de-backup/config.json'))
        there = {c['email'] for c in config['inbounds'][0]['settings']['clients']}
        return {n for n in self.users if push_mod.label_for(self.email(n)) in there}

    def spare_pid(self):
        return self.on_de('cat', '/run/spare.pid')

    def through_de(self, name):
        """The person's app, led to DE."""
        if name not in self.apps:
            self.apps[name] = self.app(name, at=self.de)
        return self.apps[name]

    @staticmethod
    def ask(app, url, *more):
        """The app gets the name, not an address: DE looks it up."""
        return subprocess.Popen(['curl', '-s', '-m', '4', '-o', '/dev/null', '-w', '%{size_download}',
                                 '--socks5-hostname', f'{app}:1080', *more, url],
                                stdout=subprocess.PIPE, text=True)


@pytest.fixture(scope='module')
def stand(tmp_path_factory):
    if not all(shutil.which(p) for p in ('docker', 'curl', 'ssh', 'ssh-keygen')):
        pytest.skip('needs docker, curl and ssh')
    for image in (PANEL, PYTHON):
        if subprocess.run(['docker', 'image', 'inspect', image], capture_output=True).returncode:
            pytest.skip(f'needs the image {image}')
    build = subprocess.run(['docker', 'build', '-q', '-t', IMAGE, '-'], input=DOCKERFILE,
                           capture_output=True, text=True, timeout=600)
    if build.returncode:
        pytest.skip(f'could not build the image of DE: {build.stderr[-200:]}')
    tmp = tmp_path_factory.mktemp('despare')
    (tmp / 'exit').mkdir()
    s = DeStand(tmp)
    try:
        s.up()
        yield s
    finally:
        s.down()


def test_an_edit_in_the_panel_gets_to_de_without_a_restart(stand):
    assert stand.push() == 'sent' and stand.on_the_spare() == {'ann', 'bob', 'eve'}
    eve, bob = stand.through_de('eve'), stand.through_de('bob')
    wait(lambda: stand.gets_through(eve) and stand.gets_through(bob), 'eve and bob get through DE')
    xray, spare = stand.xray_pid(), stand.spare_pid()

    whole = stand.download(bob, 40)                     # 4 s, across the next push
    time.sleep(1)
    assert stand.push() == 'sent'
    assert whole.communicate()[0] == str(40 * 20000), 'a push without news cut a connection'
    assert stand.spare_pid() == spare

    stand.users['dan'] = str(uuid.uuid4())
    assert stand.xui.add_client_sync({
        'id': stand.users['dan'], 'email': stand.email('dan'), 'enable': True, 'flow': 'xtls-rprx-vision',
        'limitIp': 0, 'totalGB': 5 * 2 ** 30, 'expiryTime': int(time.time() * 1000) + 30 * 86_400_000,
        'subId': 'dan'})
    assert stand.xui.sync_client_settings_sync(stand.email('eve'), {'enable': False})
    assert stand.push() == 'sent'
    assert stand.on_the_spare() == {'ann', 'bob', 'dan'}
    dan = stand.through_de('dan')
    wait(lambda: stand.gets_through(dan), 'dan gets through DE')
    assert not stand.gets_through(eve)
    # What the job read until December 2026 still has the old list.
    assert stand.in_the_panels_file() == {'ann', 'bob', 'eve'} and stand.xray_pid() == xray


def test_one_key_that_does_not_fit_holds_nobody_up(stand, tmp_path):
    """In a copy of the panel's database: the panel's own xray would not
    start with such a key."""
    shutil.copyfile(stand.db_dir / 'x-ui.db', tmp_path / 'x-ui.db')
    short = base64.b64encode(bytes(8)).decode()
    with closing(sqlite3.connect(tmp_path / 'x-ui.db')) as con, con:
        con.execute('UPDATE clients SET password = ? WHERE email = ?', (short, stand.email('ann')))
    assert stand.push() == 'sent'
    before = stand.on_the_spare()
    assert stand.push(stand.panel_with(tmp_path)) == 'sent'
    assert stand.state()['left_out'] == 1 and stand.on_the_spare() == before - {'ann'}
    bob = stand.through_de('bob')
    wait(lambda: stand.gets_through(bob), 'bob gets through DE')

    # Why it is left out.
    everybody, _ = push_mod.people(str(stand.db_dir / 'x-ui.db'), time.time())
    everybody['clients'][0]['password'] = short
    with pytest.raises(push_mod.Trouble, match='refused: client key'):
        push_mod.send(everybody, str(stand.conf))
    assert stand.on_the_spare() == before - {'ann'}


def test_people_on_the_spare_do_not_get_to_des_own_services(stand):
    """DE's firewall does not see a connection from the host to itself, and a
    rule by what the client asked for does not see where a name points."""
    assert stand.push() == 'sent'
    bob = stand.through_de('bob')
    wait(lambda: stand.gets_through(bob), 'bob gets through DE')
    own = f'http://{stand.address_de}:{OWN_PORT}/1'
    straight = subprocess.run(['curl', '-s', '-m', '4', '-o', '/dev/null', '-w', '%{size_download}', own],
                              capture_output=True, text=True)
    assert straight.stdout == '20000', 'the service itself does not answer'
    tries = [stand.ask(bob, *what) for what in (
        [own], [own, '-H', 'Host: self.test'], [f'http://self.test:{OWN_PORT}/1'],
        [f'http://127.0.0.1:{OWN_PORT}/1'], [f'http://localhost:{OWN_PORT}/1'])]
    assert [t.communicate()[0] for t in tries] == ['0'] * 5
    assert stand.ask(bob, f'http://{stand.web}/1').communicate()[0] == '20000'


def test_the_push_key_opens_one_door(stand):
    """And what keeps a list from DE is said, while DE goes on with the last."""
    assert stand.push() == 'sent'
    before = stand.on_the_spare()
    r = subprocess.run(['ssh', '-F', str(stand.conf / 'ssh_config'), '-T', push_mod.DE,
                        'cat /etc/nekovpn-de-backup/config.json'], stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    assert (r.returncode, r.stdout) == (1, 'refused: not json\n')

    stand.let_push_in('203.0.113.9')                    # exit has moved (19 December 2026)
    assert 'Permission denied' in stand.push()
    stand.let_push_in(stand.here)
    real = stand.host_key()
    stand.pin((stand.tmp / 'key.pub').read_text().rsplit(' ', 1)[0].strip())   # somebody else's
    assert 'Host key verification failed' in stand.push()
    assert stand.on_the_spare() == before
    stand.pin(real)
    assert stand.push() == 'sent'


def test_the_look_by_hand(stand, tmp_path):
    """The runbook's «Does it let people in», as it stands there: with the
    probe's config from the real builder, through the tunnel's end."""
    if subprocess.run(['docker', 'image', 'inspect', SINGBOX], capture_output=True).returncode:
        pytest.skip(f'needs the image {SINGBOX}')
    [look] = re.findall(r"```bash\nssh entry sh <<'EOF'\n(.*?)EOF\n```", RUNBOOK.read_text(encoding='utf-8'), re.S)
    config = SimpleNamespace(STLS_HOST='203.0.113.1', STLS_PASSWORD='x', SS_USER_SALT='stand-salt',
                             SS_SERVER_PASSWORD=stand.server_key)
    (tmp_path / 'config.json').write_text(json.dumps({'outbounds': SubscriptionService(config)._build_outbound(
        'stls', SimpleNamespace(uuid=stand.users['bob'], email=stand.email('bob')))}))
    full = f'{stand.id}-probe-proxy'
    stand.names.append(full)
    docker('create', '--name', full, SINGBOX)
    for theirs, here in (('/opt/vpn-bot/probe-proxy/config.json', str(tmp_path / 'config.json')),
                         ('"172.17.0.1"', f'"{stand.address_de}"'), ('19544', '8444'),
                         (' probe-proxy)', f' {full})'), ('api.ipify.org', f'{stand.web}/1')):
        assert look.count(theirs) == 1, theirs
        look = look.replace(theirs, here)
    assert stand.push() == 'sent'
    r = subprocess.run(['sh'], input=look, capture_output=True, text=True, timeout=60)
    assert r.stdout == 'x' * 20000 + '\n', (r.stdout[:200], r.stderr[-400:])
