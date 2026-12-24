"""scripts/unit_agent.py — units on exit, each protocol in its own container
(IMPROVEMENT_PLAN G1, AGENTS.md §77).

What is pinned here, without docker or the bot (a fake docker CLI that keeps
containers, users and counters the way xray's API does, and a fake bot):
  * the spec: what a unit may be (name, port, dest, keys, short ids, image
    pinned by digest), and that the files the container reads are rendered
    the same way every time;
  * users go live through the API: no recreate, no other user touched, the
    file on disk follows; a spec change recreates the container, its
    counters read first;
  * a new spec that does not come up rolls back to the previous config AND
    the previous run parameters, then is left alone for 30 minutes (the file
    on disk keeps the config that runs);
  * the bot's word: no answer, or no list for a unit, changes nobody; an empty
    list never empties a unit unless UNIT_ALLOW_EMPTY=1;
  * traffic waits in a spool until the bot acknowledges its batch;
  * nothing secret leaves: no private key, no uuid in the report;
  * the label is the bot's (bot/services/ssh_exit.py), byte for byte.
"""

import importlib.util
import json
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

from bot.services import ssh_exit

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'scripts' / 'unit_agent.py'


def _load():
    spec = importlib.util.spec_from_file_location('unit_agent_under_test', SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agent = _load()

PRIV = 'cK' + 'A' * 41
PUB = 'pB' + 'z' * 41
U1 = '8c2f6a3e-1d4b-4c5e-9f7a-2b3c4d5e6f70'
U2 = '1f2e3d4c-5b6a-4978-8a6b-5c4d3e2f1a00'
U3 = '0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d'
L1, L2, L3 = (agent.label_for(u) for u in (U1, U2, U3))


def spec(**kw):
    s = {'name': 'rt1', 'kind': 'vless-reality', 'port': 19461, 'dest': 'www.google.com:443',
         'server_names': ['www.google.com'], 'private_key': PRIV, 'public_key': PUB,
         'short_ids': ['0123456789abcdef'], 'image': agent.DEFAULT_IMAGE}
    s.update(kw)
    return s


# ------------------------------------------------------------- the fakes ---

class FakeDocker(agent.Docker):
    """The docker CLI as the agent uses it, over containers kept in memory.
    A container's users come from the config.json in its mount when it
    starts, and change only through ``adu``/``rmu`` after that, as xray's."""

    def __init__(self):
        super().__init__('docker')
        self.containers = {}
        self.calls = []
        self.taken_ports = set()
        self.fail_test = False
        self.mute = False                  # the daemon does not answer
        self.clock = 0

    def started(self, name):
        return self.containers[name]['started']

    def run(self, args, timeout=None):
        args = list(args)
        self.calls.append(args)
        cmd = args[0]
        if self.mute:
            return 1, '', 'Cannot connect to the Docker daemon at unix:///var/run/docker.sock.'
        if cmd == 'inspect':
            c = self.containers.get(args[-1])
            if c is None:
                return 1, '', f'Error: No such container: {args[-1]}'
            return 0, json.dumps([{'Id': c['id'], 'State': {
                                       'Running': c['running'], 'StartedAt': c['started'],
                                       'Restarting': c.get('restarting', False)},
                                   'RestartCount': c['restarts'],
                                   'Config': {'Labels': c['labels'], 'Image': c['image']}}]), ''
        if cmd == 'rm':
            self.containers.pop(args[-1], None)
            return 0, '', ''
        if cmd == 'logs':
            return 0, '', 'xray said something\n'
        if cmd == 'ps':
            return 0, ''.join(c['labels']['nekovpn.unit'] + '\n'
                              for c in self.containers.values()), ''
        if cmd == 'exec':
            return self._api(args[1], args[4], args[7:])
        if cmd == 'run' and 'x25519' in args:
            return 0, f'PrivateKey: {PRIV}\nPassword (PublicKey): {PUB}\nHash32: x\n', ''
        if cmd == 'run' and '-test' in args:
            mount = args[args.index('-v') + 1].split(':')[0]
            fname = args[args.index('-c') + 1].rsplit('/', 1)[1]
            try:
                json.load(open(os.path.join(mount, fname)))
            except (OSError, ValueError) as e:
                return 23, f'Failed to start: {e}\n', ''
            return (23, 'Failed to start: main: invalid\n', '') if self.fail_test else (0, '', '')
        if cmd == 'run' and '-d' in args:
            name = args[args.index('--name') + 1]
            port = int(args[args.index('-p') + 1].split(':')[1])
            if port in self.taken_ports:
                return 125, '', ('docker: Error response from daemon: driver failed programming '
                                 'external connectivity: address already in use.\n'
                                 "Run 'docker run --help' for more information\n")
            labels = dict(l.split('=', 1) for i, l in enumerate(args)
                          if i and args[i - 1] == '--label')
            mount = args[args.index('-v') + 1].split(':')[0]
            cfg = json.load(open(os.path.join(mount, 'config.json')))
            self.clock += 1
            self.containers[name] = {
                'id': f'{self.clock:064x}', 'running': True, 'restarts': 0,
                'started': f't{self.clock}', 'labels': labels, 'image': args[-4],
                'mount': mount, 'port': port, 'memory': args[args.index('--memory') + 1],
                'users': {c['email']: c['id'] for c in cfg['inbounds'][0]['settings']['clients']},
                'counters': {}, 'online': {}}
            return 0, 'cid\n', ''
        raise AssertionError(f'unexpected docker call {args}')

    def _api(self, name, cmd, rest):
        c = self.containers.get(name)
        if not c or not c['running']:
            return 1, '', f'Error response from daemon: container {name} is not running'
        if c.get('restarting'):
            return 1, '', (f'Error response from daemon: Container {c["id"]} is restarting, '
                           'wait until the container is running')
        if cmd == 'statsquery':
            stats = [{'name': f'user>>>{l}>>>traffic>>>{d}', 'value': str(v[i]) if i else v[i]}
                     for l, v in sorted(c['counters'].items())
                     for i, d in enumerate(('uplink', 'downlink')) if v[i]]
            if '-reset' in rest:
                c['counters'] = {}
            return 0, json.dumps({'stat': stats}) if stats else '{}', ''
        if cmd == 'inbounduser':
            users = [{'email': l, 'account': {'id': u, 'flow': agent.VISION}}
                     for l, u in c['users'].items()]
            return 0, json.dumps({'users': users}) if users else '{}', ''
        if cmd == 'adu':
            doc = json.load(open(os.path.join(c['mount'], rest[0].rsplit('/', 1)[1])))
            for cl in doc['inbounds'][0]['settings']['clients']:
                c['users'][cl['email']] = cl['id']
            return 0, 'Added 1 user(s) in total.\n', ''
        if cmd == 'rmu':
            for l in rest[1:]:
                c['users'].pop(l, None)
            return 0, 'Removed\n', ''
        if cmd == 'statsonlineiplist':
            users = [{'email': l, 'ips': ips} for l, ips in c['online'].items()]
            return 0, json.dumps({'users': users}) if users else '{}', ''
        raise AssertionError(f'unexpected api call {cmd}')


class FakeBot:
    def __init__(self):
        self.lists = {}
        self.down = False
        self.ack = True
        self.reports = []

    def users(self, names):
        if self.down:
            raise agent.BotError('down')
        return {n: {agent.label_for(u): u for u in self.lists[n]}
                for n in names if n in self.lists}

    def report(self, payload):
        if self.down:
            raise agent.BotError('down')
        self.reports.append(json.loads(json.dumps(payload)))
        return {b['id'] for b in payload['traffic']} if self.ack else set()


@pytest.fixture
def lab(tmp_path):
    class Lab:
        pass
    lab = Lab()
    lab.docker, lab.bot = FakeDocker(), FakeBot()
    lab.env = {'UNIT_SPEC': str(tmp_path / 'units.json'),
               'UNIT_STATE_DIR': str(tmp_path / 'state'),
               'UNIT_LOCK': str(tmp_path / 'lock'), 'UNIT_SETTLE_S': '0',
               'DPI_REPORT_TOKEN': 't'}
    lab.now = [1_800_000_000.0]

    def make(**env):
        return agent.Agent(dict(lab.env, **env), docker=lab.docker, bot=lab.bot,
                           clock=lambda: lab.now[0])

    def specs(*s):
        agent.save_specs(lab.env['UNIT_SPEC'], [agent.check_spec(x) for x in s])

    lab.agent, lab.specs = make, specs
    lab.cfg = lambda unit='rt1': json.load(open(tmp_path / 'state' / unit / 'config.json'))
    lab.spool = lambda: json.load(open(tmp_path / 'state' / 'spool.json'))
    lab.c = lambda unit='rt1': lab.docker.containers['unit-' + unit]
    return lab


def sysctls(run):
    """What a ``docker run`` sets in the container's own network namespace."""
    return [run[i + 1] for i, a in enumerate(run) if a == '--sysctl']


def disk_users(cfg):
    return {c['email']: c['id'] for c in cfg['inbounds'][0]['settings']['clients']}


# ------------------------------------------------------------ the spec ---

class TestSpec:

    @pytest.mark.parametrize('field, value', [
        ('name', 'RT1'), ('name', '1rt'), ('name', 'a' * 33), ('kind', 'vmess'),
        ('port', 443), ('port', 8444), ('port', 80), ('port', 70000), ('port', '19461'),
        ('port', agent.API_PORT), ('dest', 'www.google.com'), ('dest', 'x:443'),
        ('server_names', []), ('server_names', ['bad host']), ('private_key', 'short'),
        ('public_key', 'a b'), ('short_ids', []), ('short_ids', ['xyz']),
        ('short_ids', ['0' * 18]), ('short_ids', ['abc']),
        ('image', 'ghcr.io/xtls/xray-core:26.6.22'), ('memory', '1g'), ('memory', '96'),
        ('publish', 'localhost'), ('proxy_protocol', 'yes'),
    ])
    def test_a_bad_field_is_refused_and_named(self, field, value):
        with pytest.raises(agent.SpecError) as e:
            agent.check_spec(spec(**{field: value}))
        assert PRIV not in str(e.value)

    def test_defaults_and_an_address_as_dest(self):
        s = agent.check_spec(spec(dest='203.0.113.7:443'))
        assert (s['publish'], s['memory'], s['proxy_protocol']) == ('127.0.0.1', '96m', True)

    def test_a_name_or_a_port_twice_is_refused(self, lab):
        lab.specs(spec(), spec(name='rt2', port=19462))
        with open(lab.env['UNIT_SPEC']) as f:
            doc = json.load(f)
        doc['units'][1]['port'] = 19461
        with open(lab.env['UNIT_SPEC'], 'w') as f:
            json.dump(doc, f)
        with pytest.raises(agent.SpecError, match='port 19461 twice'):
            agent.load_specs(lab.env['UNIT_SPEC'])

    def test_the_spec_file_is_root_only(self, lab):
        lab.specs(spec())
        assert stat.S_IMODE(os.stat(lab.env['UNIT_SPEC']).st_mode) == 0o600

    def test_no_spec_file_is_no_units(self, lab):
        assert agent.load_specs(lab.env['UNIT_SPEC']) == []


class TestRender:

    def test_the_same_spec_and_users_render_the_same_bytes(self):
        s = agent.check_spec(spec())
        a = agent.dumps(agent.render(s, {L2: U2, L1: U1}))
        b = agent.dumps(agent.render(s, {L1: U1, L2: U2}))
        assert a == b

    def test_users_carry_the_vision_flow_and_their_label(self):
        cfg = agent.render(agent.check_spec(spec()), {L1: U1})
        assert cfg['inbounds'][0]['settings']['clients'] == [
            {'id': U1, 'email': L1, 'flow': 'xtls-rprx-vision'}]

    def test_the_api_and_private_addresses_are_closed_to_users(self):
        cfg = agent.render(agent.check_spec(spec()), {})
        rules = cfg['routing']['rules']
        assert {'type': 'field', 'outboundTag': 'block', 'port': str(agent.API_PORT)} in rules
        assert '127.0.0.0/8' in rules[0]['ip'] and '10.0.0.0/8' in rules[0]['ip']
        assert cfg['api']['listen'] == f'127.0.0.1:{agent.API_PORT}'
        assert cfg['policy']['levels']['0']['statsUserOnline'] is True

    def test_users_do_not_change_the_static_hash_the_spec_does(self):
        s = agent.check_spec(spec())
        h = agent.static_hash(s)
        assert h == agent.static_hash(agent.check_spec(spec()))
        for change in ({'port': 19470}, {'short_ids': ['abcd']}, {'memory': '128m'},
                       {'image': agent.DEFAULT_IMAGE.replace('7ec1', '8ec1')},
                       {'server_names': ['www.bing.com']}, {'proxy_protocol': False}):
            assert agent.static_hash(agent.check_spec(spec(**change))) != h, change

    def test_new_sysctls_recreate_the_container_too(self, monkeypatch):
        """Their first change (the buffers, 2026-12-24) has to reach a unit
        that already runs."""
        s = agent.check_spec(spec())
        h = agent.static_hash(s)
        monkeypatch.setattr(agent, 'SYSCTLS', (agent.IPV6_OFF,))
        assert agent.static_hash(s) != h

    def test_a_users_connection_holds_half_a_megabyte_at_most(self):
        """Left to the kernel it is 4-6 MB, and one payer's downloads fill
        exit's TCP memory for everybody."""
        limits = dict(v.split('=') for v in agent.SYSCTLS)
        for name in ('net.ipv4.tcp_rmem', 'net.ipv4.tcp_wmem'):
            low, start, most = map(int, limits[name].split())
            assert low <= start <= most == 512 * 1024
        assert limits['net.ipv6.conf.all.disable_ipv6'] == '1'

    def test_the_label_is_the_bots(self):
        assert agent.label_for(U1) == ssh_exit.username_for(U1)

    def test_public_params_carry_no_private_key(self):
        assert PRIV not in json.dumps(agent.public_params(agent.check_spec(spec())))


class TestParsers:

    def test_traffic_counts_labels_takes_int64_strings_and_skips_zeros(self):
        raw = json.dumps({'stat': [
            {'name': f'user>>>{L1}>>>traffic>>>uplink', 'value': '120'},
            {'name': f'user>>>{L1}>>>traffic>>>downlink', 'value': 3000},
            {'name': f'user>>>{L2}>>>traffic>>>uplink'},
            {'name': 'user>>>probe@x>>>traffic>>>downlink', 'value': 5},
            {'name': 'inbound>>>unit-in>>>traffic>>>uplink', 'value': 9}]})
        got, other = agent.parse_traffic(raw)
        assert got == {L1: [120, 3000]} and other == {'probe@x'}
        assert agent.parse_traffic('{}') == ({}, set())

    def test_a_negative_counter_is_an_error(self):
        with pytest.raises(agent.UnitError):
            agent.parse_traffic(json.dumps({'stat': [
                {'name': f'user>>>{L1}>>>traffic>>>uplink', 'value': -1}]}))

    def test_online_keeps_good_addresses_of_labelled_users(self):
        raw = json.dumps({'users': [
            {'email': L1, 'ips': [{'ip': '203.0.113.9', 'lastSeen': '1796249424'},
                                  {'ip': 'not-an-ip', 'lastSeen': 1}]},
            {'email': 'other@x', 'ips': [{'ip': '198.51.100.1', 'lastSeen': 1}]},
            {'email': L2, 'ips': []}]})
        assert agent.parse_online(raw) == [
            {'label': L1, 'ips': [{'ip': '203.0.113.9', 'last_seen': 1796249424}]}]

    def test_inbound_users(self):
        raw = json.dumps({'users': [{'email': L1, 'account': {'id': U1}}]})
        assert agent.parse_inbound_users(raw) == {L1: U1}
        assert agent.parse_inbound_users('') == {}
        with pytest.raises(agent.UnitError):
            agent.parse_inbound_users('not json')

    def test_docker_error_is_the_line_that_says_it(self):
        err = ('docker: Error response from daemon: address already in use.\n'
               "Run 'docker run --help' for more information\n")
        assert agent.docker_error(err).startswith('docker: Error response')


# ------------------------------------------------------------ the sync ---

class TestSync:

    def test_the_first_sync_starts_the_unit_with_the_bots_users(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1, U2]}
        assert lab.agent().sync() == 0
        c = lab.c()
        assert c['users'] == {L1: U1, L2: U2}
        assert c['labels'] == {'nekovpn.unit': 'rt1',
                               'nekovpn.static': agent.static_hash(agent.check_spec(spec()))}
        assert (c['port'], c['image'], c['memory']) == (19461, agent.DEFAULT_IMAGE, '96m')
        run = next(a for a in lab.docker.calls if a[:2] == ['run', '-d'])
        assert '127.0.0.1:19461:19461/tcp' in run and '--read-only' in run
        assert run[run.index('--user') + 1] == '65532:65532'
        assert sysctls(run) == list(agent.SYSCTLS)
        assert disk_users(lab.cfg()) == {L1: U1, L2: U2}
        status = lab.bot.reports[-1]['units'][0]
        assert (status['name'], status['state'], status['users']) == ('rt1', 'running', 2)
        assert status['public']['pbk'] == PUB

    def test_users_go_live_without_a_restart(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1, U2]}
        a = lab.agent()
        a.sync()
        started = lab.c()['started']
        lab.bot.lists = {'rt1': [U1, U3]}
        assert a.sync() == 0
        assert lab.c()['started'] == started
        assert lab.c()['users'] == {L1: U1, L3: U3}
        assert disk_users(lab.cfg()) == {L1: U1, L3: U3}
        api = [x[4] for x in lab.docker.calls if x[0] == 'exec']
        assert 'adu' in api and 'rmu' in api
        state_dir = Path(lab.env['UNIT_STATE_DIR'])
        assert not (state_dir / 'rt1' / 'adu.json').exists()

    def test_nothing_changes_when_nothing_changed(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        n = len(lab.docker.calls)
        a.sync()
        calls = lab.docker.calls[n:]
        assert not [c for c in calls if c[0] in ('run', 'rm')]
        assert not [c for c in calls if c[0] == 'exec' and c[4] in ('adu', 'rmu')]

    def test_a_changed_spec_recreates_after_reading_the_counters(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['counters'] = {L1: [10, 500]}
        lab.specs(spec(short_ids=['abcd', '0123456789abcdef']))
        n = len(lab.docker.calls)
        assert a.sync() == 0
        calls = lab.docker.calls[n:]
        reset = next(i for i, c in enumerate(calls) if c[0] == 'exec' and c[4] == 'statsquery')
        recreate = next(i for i, c in enumerate(calls) if c[:2] == ['rm', '-f'])
        assert reset < recreate
        assert lab.c()['users'] == {L1: U1}
        rows = [r for r in lab.bot.reports[-1]['traffic'][0]['rows']]
        assert rows == [{'unit': 'rt1', 'label': L1, 'up': 10, 'down': 500}]
        sids = lab.cfg()['inbounds'][0]['streamSettings']['realitySettings']['shortIds']
        assert sids == ['abcd', '0123456789abcdef']

    def test_a_config_xray_refuses_leaves_the_live_one(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        started = lab.c()['started']
        lab.docker.fail_test = True
        lab.specs(spec(port=19470))
        assert a.sync() == 1
        assert lab.c()['started'] == started and lab.c()['port'] == 19461
        assert lab.cfg()['inbounds'][0]['port'] == 19461
        assert lab.bot.reports[-1]['units'][0]['state'] == 'error'

    def test_a_spec_that_does_not_come_up_rolls_back_and_waits(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.docker.taken_ports.add(19470)
        lab.specs(spec(port=19470))
        assert a.sync() == 1
        # back on the previous config AND the previous port
        assert lab.c()['port'] == 19461 and lab.c()['labels']['nekovpn.static'] == 'rolled-back'
        assert lab.cfg()['inbounds'][0]['port'] == 19461
        assert lab.spool()['failed']['rt1']['static'] == agent.static_hash(
            agent.check_spec(spec(port=19470)))
        # within 30 minutes: not tried again, users still go live, the file
        # on disk keeps the config that runs
        started = lab.c()['started']
        lab.now[0] += 60
        lab.bot.lists = {'rt1': [U1, U2]}
        assert a.sync() == 0
        assert lab.c()['started'] == started and lab.c()['users'] == {L1: U1, L2: U2}
        assert lab.cfg()['inbounds'][0]['port'] == 19461
        assert lab.bot.reports[-1]['units'][0]['state'] == 'spec-failed'
        # after 30 minutes it is tried again; a free port lets it through
        lab.docker.taken_ports.clear()
        lab.now[0] += agent.RETRY_FAILED_S
        assert a.sync() == 0
        assert lab.c()['port'] == 19470 and lab.c()['users'] == {L1: U1, L2: U2}
        assert 'rt1' not in lab.spool()['failed']

    @pytest.mark.parametrize('before, back_with', [
        ({'sysctls': ['net.ipv6.conf.all.disable_ipv6=0']}, ['net.ipv6.conf.all.disable_ipv6=0']),
        ({}, [agent.IPV6_OFF]),              # started before 2026-12-24: nothing written down
    ])
    def test_a_rollback_starts_it_with_what_it_had(self, lab, before, back_with):
        """A docker that refuses the new sysctls must not refuse the old
        container as well: it comes back with its own."""
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        path = Path(lab.env['UNIT_STATE_DIR']) / 'rt1.run.json'
        params = json.loads(path.read_text())
        assert params.pop('sysctls') == list(agent.SYSCTLS)
        path.write_text(json.dumps({**params, **before}))
        lab.docker.taken_ports.add(19470)
        lab.specs(spec(port=19470))
        assert a.sync() == 1
        new, back = [c for c in lab.docker.calls if c[:2] == ['run', '-d']][-2:]
        assert sysctls(new) == list(agent.SYSCTLS) and sysctls(back) == back_with
        assert lab.c()['port'] == 19461

    def test_a_fixed_spec_goes_in_at_once(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.docker.taken_ports.add(19470)
        lab.specs(spec(port=19470))
        a.sync()
        lab.specs(spec(port=19471))
        lab.now[0] += 60
        assert a.sync() == 0
        assert lab.c()['port'] == 19471

    def test_a_stopped_unit_is_started_again(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['running'] = False
        assert a.sync() == 0
        assert lab.c()['running'] and lab.c()['users'] == {L1: U1}

    def test_a_unit_in_a_crash_loop_is_started_again(self, lab):
        """docker says Running of a container that waits for its next
        restart. The agent took it for a running one and failed at its API on
        every sync, before the recreate, a corrected spec included."""
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c().update(restarting=True, restarts=9)
        lab.specs(spec(port=19471))
        assert a.sync() == 0
        assert lab.c()['port'] == 19471 and not lab.c().get('restarting')
        assert lab.bot.reports[-1]['units'][0]['state'] == 'running'


class TestTheStateItReports:
    """``error`` keeps the server in the users' profiles, ``stopped`` takes it
    out and pages (AGENTS.md §81)."""

    def _said(self, lab):
        return lab.bot.reports[-1]['units'][0]['state']

    def test_nothing_that_could_be_started_is_stopped(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.docker.taken_ports.update((19461, 19470))
        lab.specs(spec(port=19470))
        assert a.sync() == 1 and not lab.docker.containers
        assert self._said(lab) == 'stopped'
        lab.now[0] += 60
        assert a.sync() == 1
        assert self._said(lab) == 'stopped'

    def test_one_failed_round_of_a_unit_that_serves_is_an_error(self, lab, monkeypatch):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        api = lab.docker._api
        monkeypatch.setattr(lab.docker, '_api', lambda name, cmd, rest:
                            (1, '', 'rpc error: deadline') if cmd == 'statsquery'
                            else api(name, cmd, rest))
        assert a.sync() == 1
        assert self._said(lab) == 'error' and lab.c()['running']

    def test_a_docker_that_does_not_answer_is_an_error(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.docker.mute = True
        assert a.sync() == 1
        assert self._said(lab) == 'error'


class TestTheBotsWord:

    def test_no_answer_changes_nobody(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1, U2]}
        a = lab.agent()
        a.sync()
        lab.bot.down = True
        assert a.sync() == 1          # the report did not go
        assert lab.c()['users'] == {L1: U1, L2: U2}

    def test_a_unit_the_bot_does_not_name_keeps_its_users(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.bot.lists = {}
        assert a.sync() == 0
        assert lab.c()['users'] == {L1: U1}

    def test_an_empty_list_never_empties_a_unit_unless_allowed(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        lab.agent().sync()
        lab.bot.lists = {'rt1': []}
        assert lab.agent().sync() == 0
        assert lab.c()['users'] == {L1: U1}
        assert lab.agent(UNIT_ALLOW_EMPTY='1').sync() == 0
        assert lab.c()['users'] == {}

    def test_an_orphan_container_is_reported_and_left(self, lab):
        lab.specs(spec(), spec(name='rt2', port=19462))
        lab.bot.lists = {'rt1': [U1], 'rt2': [U1]}
        lab.agent().sync()
        lab.specs(spec())
        assert lab.agent().sync() == 0
        assert 'unit-rt2' in lab.docker.containers
        assert {'name': 'rt2', 'kind': '', 'state': 'orphan'} in lab.bot.reports[-1]['units']


class TestTraffic:

    def test_batches_wait_until_the_bot_acks_them(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['counters'] = {L1: [1, 2]}
        lab.bot.down = True
        a.sync()
        assert len(lab.spool()['batches']) == 1
        lab.c()['counters'] = {L1: [3, 4]}
        a.sync()
        assert len(lab.spool()['batches']) == 2
        lab.bot.down = False
        assert a.sync() == 0
        assert lab.spool()['batches'] == []
        sent = lab.bot.reports[-1]['traffic']
        assert sorted((r['up'], r['down']) for b in sent for r in b['rows']) == [(1, 2), (3, 4)]
        assert len({b['id'] for b in sent}) == 2

    def test_an_unacked_batch_goes_again_with_the_same_id(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['counters'] = {L1: [1, 2]}
        lab.bot.ack = False
        a.sync()
        first = lab.bot.reports[-1]['traffic'][0]['id']
        lab.bot.ack = True
        a.sync()
        assert lab.bot.reports[-1]['traffic'][0]['id'] == first
        assert lab.spool()['batches'] == []

    def test_a_report_holds_what_fits(self, lab, monkeypatch):
        monkeypatch.setattr(agent, 'REPORT_MAX_BYTES', 300)
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.bot.down = True
        for i in range(5):
            lab.c()['counters'] = {L1: [i + 1, 1]}
            a.sync()
        lab.bot.down = False
        a.sync()
        assert 1 <= len(lab.bot.reports[-1]['traffic']) < 6
        while lab.spool()['batches']:
            a.sync()
        assert sum(r['up'] for rep in lab.bot.reports for b in rep['traffic']
                   for r in b['rows']) == 15

    def test_past_the_cap_the_oldest_batches_merge(self, monkeypatch):
        monkeypatch.setattr(agent, 'MAX_SPOOL_BATCHES', 3)
        spool = {'batches': [], 'failed': {}}
        for i in range(5):
            agent.add_batch(spool, [{'unit': 'rt1', 'label': L1, 'up': 1, 'down': 10}], 100 + i)
        assert len(spool['batches']) == 3
        assert sum(r['up'] for b in spool['batches'] for r in b['rows']) == 5

    def test_online_addresses_reach_the_bot(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['online'] = {L1: [{'ip': '203.0.113.9', 'lastSeen': 1796249424}]}
        a.sync()
        assert lab.bot.reports[-1]['online'] == [
            {'unit': 'rt1', 'label': L1, 'ips': [{'ip': '203.0.113.9', 'last_seen': 1796249424}]}]

    def test_no_secret_leaves_in_a_report(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1, U2]}
        a = lab.agent()
        a.sync()
        lab.c()['counters'] = {L1: [1, 2]}
        a.sync()
        blob = json.dumps(lab.bot.reports)
        for secret in (PRIV, U1, U2):
            assert secret not in blob


class TestByHand:

    def test_new_unit_writes_fresh_keys_and_short_ids(self, lab):
        class Args:
            name, port, dest, sni = 'rt1', 19461, 'www.google.com:443', 'www.google.com'
            short_ids, image, memory, no_proxy_protocol = 2, None, '96m', False
            publish = '127.0.0.1'
        assert lab.agent().new_unit(Args) == 0
        (s,) = agent.load_specs(lab.env['UNIT_SPEC'])
        assert (s['private_key'], s['public_key']) == (PRIV, PUB)
        assert len(s['short_ids']) == 2 and len(set(s['short_ids'])) == 2
        with pytest.raises(agent.SpecError, match='exists'):
            lab.agent().new_unit(Args)

    def test_new_unit_on_dockers_bridge(self, lab, monkeypatch, capsys):
        """The front on exit reaches a unit on 172.17.0.1 (§81): the spec
        takes the address from the command line, loopback without it."""
        monkeypatch.setattr(agent, 'Docker', lambda _path: lab.docker)
        new = ['new-unit', '--port', '19461', '--dest', 'www.google.com:443', '--sni', 'www.google.com']
        assert agent.main([*new, '--name', 'rt1', '--publish', '172.17.0.1'], env=lab.env) == 0
        new[2] = '19462'
        assert agent.main([*new, '--name', 'rt2'], env=lab.env) == 0
        new[2] = '19463'
        assert agent.main([*new, '--name', 'rt3', '--publish', 'docker0'], env=lab.env) == 2
        assert [(s['name'], s['publish']) for s in agent.load_specs(lab.env['UNIT_SPEC'])] == [
            ('rt1', '172.17.0.1'), ('rt2', '127.0.0.1')]
        assert PRIV not in capsys.readouterr().out
        lab.bot.lists = {'rt1': [U1], 'rt2': [U1]}
        assert lab.agent().sync() == 0
        published = [a[a.index('-p') + 1] for a in lab.docker.calls if a[:2] == ['run', '-d']]
        assert published == ['172.17.0.1:19461:19461/tcp', '127.0.0.1:19462:19462/tcp']

    def test_remove_unit_reads_the_counters_and_cleans_up(self, lab):
        lab.specs(spec())
        lab.bot.lists = {'rt1': [U1]}
        a = lab.agent()
        a.sync()
        lab.c()['counters'] = {L1: [7, 8]}
        assert a.remove_unit('rt1') == 0
        assert 'unit-rt1' not in lab.docker.containers
        assert agent.load_specs(lab.env['UNIT_SPEC']) == []
        rep = lab.bot.reports[-1]
        assert rep['units'] == [{'name': 'rt1', 'kind': 'vless-reality', 'state': 'removed'}]
        assert rep['traffic'][0]['rows'] == [{'unit': 'rt1', 'label': L1, 'up': 7, 'down': 8}]
        assert not (Path(lab.env['UNIT_STATE_DIR']) / 'rt1').exists()


class TestBotClient:

    def test_plain_http_only_to_loopback_and_a_token_is_needed(self):
        with pytest.raises(agent.SpecError, match='plain http'):
            agent.Bot('http://203.0.113.1:8080', '', 't')
        with pytest.raises(agent.SpecError, match='DPI_REPORT_TOKEN'):
            agent.Bot('http://127.0.0.1:8080', '', '')
        agent.Bot('http://127.0.0.1:8080', '', 't')

    def answer(self, monkeypatch, doc):
        bot = agent.Bot('http://127.0.0.1:1', '', 't')
        monkeypatch.setattr(bot, '_request', lambda *a, **k: doc)
        return bot

    def test_a_users_answer_is_taken_whole_or_not_at_all(self, monkeypatch):
        good = {'ok': True, 'units': {'rt1': {'users': [{'uuid': U1, 'label': L1}]}}}
        assert self.answer(monkeypatch, good).users(['rt1', 'rt2']) == {'rt1': {L1: U1}}
        for bad in ({'ok': True}, {'ok': True, 'units': {'rt1': {}}},
                    {'ok': True, 'units': {'rt1': {'users': [{'uuid': 'nope'}]}}},
                    {'ok': True, 'units': {'rt1': {'users': [{'uuid': U1, 'label': L2}]}}}):
            with pytest.raises(agent.BotError):
                self.answer(monkeypatch, bad).users(['rt1'])

    def test_a_real_http_exchange(self):
        import http.server
        import threading

        seen = {}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _ok(self, doc):
                b = json.dumps(doc).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                seen['token'] = self.headers.get('X-DPI-Token')
                seen['path'] = self.path
                self._ok({'ok': True, 'units': {'rt1': {'users': [{'uuid': U1}]}}})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                self._ok({'ok': True, 'acked': [b['id'] for b in body['traffic']]})

        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            bot = agent.Bot(f'http://127.0.0.1:{srv.server_port}', '', 'tok')
            assert bot.users(['rt1', 'rt-2']) == {'rt1': {L1: U1}}
            assert seen == {'token': 'tok', 'path': '/api/units/users?unit=rt1&unit=rt-2'}
            assert bot.report({'node': 'exit', 'units': [], 'online': [],
                               'traffic': [{'id': 'ab' * 8, 'ts': 1, 'rows': []}]}) == {'ab' * 8}
        finally:
            srv.shutdown()


def test_the_lock_lets_one_run_at_a_time(lab, tmp_path):
    import fcntl
    lab.specs(spec())
    env = dict(lab.env, UNIT_DOCKER='/bin/false', BOT_URL='http://127.0.0.1:9')
    with open(env['UNIT_LOCK'], 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert agent.main(['sync'], env=env) == 0     # stops at once
    assert not (tmp_path / 'state').exists()



def test_the_lock_is_free_after_a_run_even_if_its_frame_is_kept(lab, monkeypatch):
    """Something that keeps main()'s frame alive (a log handler keeping an
    error and its traceback, as pytest's does) must not keep the lock: the
    next run would stop at it and do nothing."""
    import fcntl
    import sys
    lab.specs(spec())
    kept = []

    def sync(self):
        kept.append(sys._getframe(1))      # main()'s frame, held past the run
        return 0

    monkeypatch.setattr(agent.Agent, 'sync', sync)
    assert agent.main(['sync'], env=dict(lab.env)) == 0
    assert kept
    with open(lab.env['UNIT_LOCK'], 'w') as again:
        fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)


class TestTheRunbooksMove:
    """docs/runbooks/unit_agent.md, «A unit from before 2026-12-24»: its blocks
    run as written, on files of the test's own."""

    def blocks(self):
        text = (REPO / 'docs' / 'runbooks' / 'unit_agent.md').read_text(encoding='utf-8')
        part = text.split('## A unit from before 2026-12-24', 1)[1].split('\n## ', 1)[0]
        return re.findall(r'^```bash\n(.*?)^```', part, re.S | re.M)

    def run(self, block, tmp_path):
        fakebin = tmp_path / 'bin'
        fakebin.mkdir(exist_ok=True)
        for name in ('systemctl', 'ss', 'docker', 'reboot'):
            (fakebin / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {tmp_path}/calls\n')
            (fakebin / name).chmod(0o755)
        for real, mine in (('/etc/nekovpn-units/', 'units/'), ('/root/', 'home/'),
                           ('/etc/nekovpn-sf-front.conf', 'front.conf')):
            block = block.replace(real, f'{tmp_path}/{mine}')
        assert '/etc/' not in block and '/root/' not in block
        r = subprocess.run(['bash', '-euo', 'pipefail', '-c', block], capture_output=True, text=True,
                           timeout=30, env={'PATH': f'{fakebin}:/usr/bin:/bin'})
        assert r.returncode == 0, r.stderr
        return r

    def test_the_unit_and_the_front_move_to_the_bridge(self, tmp_path):
        units, home, conf = tmp_path / 'units', tmp_path / 'home', tmp_path / 'front.conf'
        units.mkdir()
        home.mkdir()
        route = ('banner = SSH-2.0-x\nroute = 0.0.0.0:10022 {}:19461 proxy-v2\n'
                 'route = 0.0.0.0:10023 127.0.0.1:19462 proxy-v2\n')
        conf.write_text(route.format('127.0.0.1'))
        path = units / 'units.json'
        before = [agent.check_spec(spec()),
                  agent.check_spec(spec(name='rt2', port=19462, publish='127.0.0.2'))]
        agent.save_specs(str(path), before)
        [block] = self.blocks()
        self.run(block, tmp_path)
        assert [(s['name'], s['publish']) for s in agent.load_specs(str(path))] == [
            ('rt1', '172.17.0.1'), ('rt2', '127.0.0.2')]
        assert agent.load_specs(str(path))[0] == dict(before[0], publish='172.17.0.1')
        assert path.stat().st_mode & 0o777 == 0o600                 # the keys are in it
        assert [f.name for f in units.iterdir()] == ['units.json']
        assert conf.read_text() == route.format('172.17.0.1')
        # the way back: both files as they were
        front_copy, units_copy = sorted(home.iterdir())
        assert agent.load_specs(str(units_copy)) == before
        assert front_copy.read_text() == route.format('127.0.0.1')
        # the unit is in its new place before the front looks for it there
        calls = (tmp_path / 'calls').read_text().splitlines()
        assert calls[:2] == ['systemctl start nekovpn-unit-agent.service',
                             'systemctl restart server-first-front.service']
