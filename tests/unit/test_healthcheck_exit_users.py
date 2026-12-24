"""The healthcheck counts the users the panel has on and the running xray on
exit does not let in (AGENTS.md §87).

2–4 December 2026: 79 users out of stls for 44 hours and not one alert. The
healthcheck compared the running xray with bin/config.json, which the panel
writes when the xray process starts. It now compares with the panel's own
records, and says whether the user sync on exit is alive.

The panel's records are real sqlite with 3x-ui 3.4.0's tables (``PanelDb``);
the exit script runs whole, with every command it calls faked.
"""

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.test_xray_user_sync import AES128, AES256, SS, PanelDb, key, sync_mod

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'protocol_healthcheck.py'
_spec = importlib.util.spec_from_file_location('protocol_healthcheck_users', SCRIPT)
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

G = {}
exec(hc.GUARD_HELPERS, G)          # what layer C runs on exit
LONG_AGO, FAR = 1_000, 4_102_444_800_000        # ms: 1970, 2100
REALITY = 'inbound-443'


@pytest.fixture
def panel(tmp_path):
    (tmp_path / 'x-ui').mkdir()
    return PanelDb(str(tmp_path / 'x-ui' / 'x-ui.db'))


class Xray:
    """Whom each inbound lets in, one answer per look; the last one stays."""

    def __init__(self, **answers):
        self.answers = {t.replace('_', '-'): list(a) for t, a in answers.items()}
        self.asked = []

    def __call__(self, tag):
        self.asked.append(tag)
        left = self.answers[tag]
        got = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(got, Exception):
            raise got
        return set(got)


def lost(panel, xray):
    slept = []
    got = G['users_lost'](panel.path, xray, sleep=slept.append)
    return got, slept


class TestWhoIsLost:
    def test_everybody_is_in(self, panel):
        a, b = panel.client(1), panel.client(2)
        xray = Xray(inbound_443=[{a, b}], inbound_8444=[{a, b}])
        assert lost(panel, xray) == (
            {REALITY: {'on': 2, 'lost': 0}, SS: {'on': 2, 'lost': 0}}, [])
        assert sorted(xray.asked) == [REALITY, SS]          # one look was enough

    def test_missing_twice_is_lost(self, panel):
        a, b = panel.client(1), panel.client(2)
        got, slept = lost(panel, Xray(inbound_443=[{a, b}], inbound_8444=[{a}]))
        assert got == {REALITY: {'on': 2, 'lost': 0}, SS: {'on': 2, 'lost': 1}}
        assert slept == [5]

    def test_out_for_a_moment_is_not_lost(self, panel):
        """The panel takes a user out and puts them back on every edit."""
        a, b = panel.client(1), panel.client(2)
        got, _ = lost(panel, Xray(inbound_443=[{a, b}], inbound_8444=[{a}, {a, b}]))
        assert got[SS] == {'on': 2, 'lost': 0}

    def test_two_edits_in_a_row_are_not_one_lost_user(self, panel):
        a, b = panel.client(1), panel.client(2)
        got, _ = lost(panel, Xray(inbound_443=[{a, b}], inbound_8444=[{a}, {b}]))
        assert got[SS] == {'on': 2, 'lost': 0}

    def test_turned_off_between_the_looks(self, panel):
        """A key that ran out leaves xray first and the database second."""
        a, b = panel.client(1), panel.client(2)
        got = G['users_lost'](
            panel.path, Xray(inbound_443=[{a}], inbound_8444=[{a}]),
            sleep=lambda s: panel.run('UPDATE clients SET enable = 0 WHERE id = 2'))
        assert got == {REALITY: {'on': 1, 'lost': 0}, SS: {'on': 1, 'lost': 0}}

    def test_an_inbound_that_does_not_answer_hides_no_other(self, panel):
        a, b = panel.client(1), panel.client(2)
        got, _ = lost(panel, Xray(inbound_443=[RuntimeError('handler not found')],
                                  inbound_8444=[{a}]))
        assert got == {REALITY: {'on': 2, 'error': 'handler not found'},
                       SS: {'on': 2, 'lost': 1}}

    @pytest.mark.parametrize('answers', [
        [set(), RuntimeError('timeout')], [RuntimeError('timeout'), set()]])
    def test_one_look_of_two_is_not_a_verdict(self, panel, answers):
        a = panel.client(1)
        # reality lacks the user too, so there is a second look in both cases
        got, _ = lost(panel, Xray(inbound_443=[set()], inbound_8444=answers))
        assert got[SS] == {'on': 1, 'error': 'timeout'}
        assert got[REALITY] == {'on': 1, 'lost': 1}

    def test_the_rule_is_the_user_syncs(self, panel):
        """PANEL_USERS_SQL here and WANTED_SQL in scripts/xray_user_sync.py:
        the healthcheck must not call lost whom the sync leaves out."""
        panel.client(1)
        panel.client(2, enable=0)
        panel.client(3, on=0)
        panel.client(4, up=600, down=400, total=1000)
        panel.client(5, up=600, down=399, total=1000)
        panel.client(6, expiry=LONG_AGO)
        panel.client(7, expiry=FAR)
        panel.client(8, traffic=False)
        panel.client(9, inbounds=(1,))
        panel.inbound(6, 'off', 'shadowsocks', {'method': '2022-blake3-aes-128-gcm'}, enable=0)
        panel.inbound(7, 'node', 'shadowsocks', {'method': '2022-blake3-aes-128-gcm'}, node_id=2)
        panel.client(10, inbounds=(5, 6, 7))

        here = G['panel_users'](panel.path)
        there = sync_mod.wanted(panel.path, time.time())

        assert here[SS] == set(there[SS]['users'])
        assert here[SS] == {f'user_{n}@panel.test' for n in (1, 5, 7, 8, 10)}
        assert here[REALITY] == {f'user_{n}@panel.test' for n in (1, 5, 7, 8, 9)}
        assert set(here) == {REALITY, SS}

    def test_an_inbound_xray_never_has(self, panel):
        """MTProto runs beside xray: asked for it, xray never answers, and an
        alert that once fired would never close."""
        panel.inbound(6, 'inbound-900', 'mtproto', {'clients': []})
        a = panel.client(1, inbounds=(5, 6))
        got, _ = lost(panel, Xray(inbound_8444=[{a}]))
        assert got == {SS: {'on': 1, 'lost': 0}}

    def test_the_keys_xray_would_not_start_with(self, panel):
        """One of them, and a restart takes every inbound down. The rule is the
        user sync's key_fits; only what goes into xray's config counts."""
        panel.inbound(6, 'inbound-256', 'shadowsocks', {'method': AES256})
        panel.inbound(7, 'inbound-old', 'shadowsocks', {'method': 'aes-256-gcm'})
        samples = [key(1), key(1, 15), key(1, 32), key(1, 31), '', 'not base64!']
        for n, k in enumerate(samples):
            for at, inbound in enumerate((1, 5, 6, 7)):
                panel.client(10 * n + at + 1, inbounds=(inbound,), password=k)
        panel.client(100, inbounds=(5,), password='', enable=0)
        panel.client(101, inbounds=(5,), password=None)
        panel.run('UPDATE clients SET password = NULL WHERE id = 101')

        fits = [sync_mod.key_fits(m, k) for m in (AES128, AES256) for k in samples]
        assert G['unfit_keys'](panel.path) == fits.count(False) + 1
        assert fits.count(False) == 3 + 5

    def test_the_database_is_only_read(self, panel):
        panel.client(1)
        before = Path(panel.path).read_bytes()
        G['panel_users'](panel.path)
        assert Path(panel.path).read_bytes() == before
        with pytest.raises(Exception, match='unable to open'):
            G['panel_users'](panel.path + '.moved')
        assert not os.path.exists(panel.path + '.moved')


class TestTheSyncsState:
    def facts(self, tmp_path, doc):
        path = tmp_path / 'state.json'
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        return G['user_sync_facts'](str(path))

    def test_what_the_real_script_writes(self, tmp_path):
        """The contract with Sync.sync(): its own state file, read here."""
        now = int(time.time())
        sync_mod.save_state(str(tmp_path / 'state.json'), {
            'v': 1, 'ok': True, 'error': '', 'looked_at': now - 40, 'at': now - 40,
            'lost': {'n0123456789ab': now - 500, 'nba9876543210': now - 100}})
        got = G['user_sync_facts'](str(tmp_path / 'state.json'))
        assert 40 <= got['looked_s'] <= 45 and 500 <= got['lost_s'] <= 505
        assert got['error'] == ''

    def test_nobody_lost(self, tmp_path):
        got = self.facts(tmp_path, {'looked_at': int(time.time()), 'lost': {}, 'error': ''})
        assert got['lost_s'] is None

    def test_a_run_that_never_looked(self, tmp_path):
        got = self.facts(tmp_path, {'looked_at': None, 'lost': {}, 'error': 'docker inspect: gone'})
        assert got == {'looked_s': None, 'error': 'docker inspect: gone', 'lost_s': None}

    def test_not_installed(self, tmp_path):
        assert G['user_sync_facts'](str(tmp_path / 'state.json')) is None


def c_users(ss=(90, 0), reality=(90, 0), sync='alive', ok=True, inbounds=None, unfit=0):
    """Layer C with only its ``users`` facts."""
    syncs = {'alive': {'looked_s': 30, 'error': '', 'lost_s': None},
             'silent': {'looked_s': 4000, 'error': '', 'lost_s': None},
             'never': {'looked_s': None, 'error': 'state file: Expecting value', 'lost_s': None},
             'absent': None}
    counts = {REALITY: {'on': reality[0], 'lost': reality[1]}, SS: {'on': ss[0], 'lost': ss[1]}}
    return {'ok': ok, 'users': {'inbounds': counts if inbounds is None else inbounds,
                                'unfit_keys': unfit,
                                'sync': syncs[sync] if isinstance(sync, str) else sync}}


def keys(c):
    findings, unjudged = hc.exit_users_verdict(c)
    return {f['key']: f['severity'] for f in findings}, unjudged


class TestTheVerdict:
    LOST, SYNC = 'exit_users:lost', 'exit_users:sync'

    @pytest.mark.parametrize('sync', ['alive', 'absent'])
    def test_everybody_is_in(self, sync):
        """Never installed is not a fault: nobody promised it would look."""
        assert keys(c_users(sync=sync)) == ({}, [])

    @pytest.mark.parametrize('sync', ['silent', 'never'])
    def test_a_sync_that_stopped_is_a_warning_of_its_own(self, sync):
        assert keys(c_users(sync=sync)) == ({self.SYNC: 'warn'}, [])
        assert keys(c_users(sync=sync, ss=(90, 7))) == (
            {self.LOST: 'critical', self.SYNC: 'warn'}, [])

    def test_the_sync_has_its_minutes(self):
        """Just lost: a live sync is bringing them back. Three minutes later
        it is not managing to."""
        def sync(lost_s):
            return {'looked_s': 30, 'error': '', 'lost_s': lost_s}
        for lost_s in (None, 0, hc.USERS_LOST_MIN_S - 1):
            assert keys(c_users(ss=(90, 7), sync=sync(lost_s))) == ({}, [])
        assert keys(c_users(ss=(90, 7), sync=sync(hc.USERS_LOST_MIN_S))) == (
            {self.LOST: 'critical'}, [])

    def test_without_the_sync_nobody_waits(self):
        assert keys(c_users(ss=(90, 7), sync='absent')) == ({self.LOST: 'critical'}, [])

    def test_the_sync_mends_only_shadowsocks(self):
        assert keys(c_users(reality=(90, 1))) == ({self.LOST: 'critical'}, [])
        [f] = hc.exit_users_verdict(c_users(reality=(90, 1), ss=(90, 7)))[0]
        assert 'inbound-443 (reality) 1 из 90' in f['title'] and SS not in f['title']

    def test_a_look_that_failed_is_not_a_clean_one(self):
        c = c_users()
        c['users'].pop('inbounds')
        assert keys(c) == ({}, [self.LOST])
        assert keys(c_users(inbounds={SS: {'on': 90, 'error': 'timeout'},
                                      REALITY: {'on': 90, 'lost': 0}})) == ({}, [self.LOST])
        # …and hides nobody who was seen lost on another inbound
        assert keys(c_users(inbounds={SS: {'on': 90, 'error': 'timeout'},
                                      REALITY: {'on': 90, 'lost': 2}})) == (
            {self.LOST: 'critical'}, [self.LOST])

    def test_an_older_script_on_exit_judges_neither(self):
        assert keys({'ok': True, 'users': {}}) == ({}, [self.LOST, self.SYNC])

    def test_what_the_admin_reads_fits_the_alert(self):
        """alert_manager.check_healthcheck cuts a title at 200 characters and
        the command at 400."""
        everyone = {t: {'on': 100, 'lost': 100}
                    for t in (REALITY, 'inbound-2053', 'inbound-2054', SS)}
        findings, _ = hc.exit_users_verdict(c_users(inbounds=everyone, sync='silent'))
        lost_, sync = findings
        assert len(lost_['title']) <= 200 and len(lost_['next']) <= 400
        assert 'inbound-8444 (stls) 100 из 100' in lost_['title']
        assert 'restart_xray()' in lost_['next'] and 'status --names' in lost_['next']
        assert 'перезапуск xray вернёт всех' in lost_['next']
        assert '1ч 06мин назад' in sync['title'] and len(sync['title']) <= 200
        assert 'nekovpn-user-sync' in sync['next']
        never = hc.exit_users_verdict(c_users(sync='never'))[0][0]['title']
        assert 'ни разу' in never and 'Expecting value' in never

    def test_no_restart_where_xray_would_not_come_back(self):
        """An empty key in the panel's database: xray refuses its whole config,
        and the restart that was to bring one user back cuts off everybody."""
        [f] = hc.exit_users_verdict(c_users(ss=(90, 1), sync='absent', unfit=1))[0]
        assert f['next'].startswith('НЕ перезапускать xray') and len(f['next']) <= 400
        assert 'restart_xray' not in f['next'] and 'status --names' in f['next']

    @pytest.mark.parametrize('sync, said', [
        ('alive', 'alive'), ('silent', 'silent'), ('never', 'silent'), ('absent', 'absent')])
    def test_what_the_bot_reads(self, sync, said):
        assert hc.user_sync_state(c_users(sync=sync)) == said

    def test_the_bot_reads_nothing_from_a_look_that_failed(self):
        assert hc.user_sync_state({'ok': True, 'users': {}}) is None
        assert hc.user_sync_state(c_users(ok=False)) is None

    def test_alive_ends_after_five_missed_minutes(self):
        def at(looked_s):
            return hc.user_sync_state(
                c_users(sync={'looked_s': looked_s, 'error': '', 'lost_s': None}))
        assert (at(300), at(301)) == ('alive', 'silent')


class TestTheReport:
    """assess(): the same facts beside the protocols' verdicts."""

    def report(self, stls_down=False, reality_down=False, **c_over):
        from tests.unit import test_protocol_healthcheck as t
        now = t.NOW
        a = t.reality_dark() if reality_down else t.layer_a()
        if stls_down:
            a['probes']['stls'] = {'rows': t.dark_rows(now=now), 'last_alive': None}
        c = dict(t.layer_c(**c_over.pop('layer', {})), **c_over)
        return t.hc.assess(t.layers(a=a, c=c), now=now)

    def test_the_findings_and_the_field(self):
        users = c_users(ss=(90, 7), sync='absent')['users']
        report = self.report(users=users)
        [f] = [f for f in report['findings'] if f['key'].startswith('exit_users:')]
        assert (f['key'], f['severity'], f['layer']) == ('exit_users:lost', 'critical', 'c')
        assert report['user_sync'] == 'absent'
        assert not [k for k in report['unjudged'] if k.startswith('exit_users:')]

    def test_an_older_exit_look_is_unjudged(self):
        report = self.report()
        assert {'exit_users:lost', 'exit_users:sync'} <= set(report['unjudged'])
        assert report['user_sync'] is None

    def test_the_drift_is_named_by_the_panels_records(self):
        """2–4 December: config.json was as short as the running xray."""
        users = c_users(ss=(90, 79))['users']
        report = self.report(stls_down=True, users=users, layer={'rt8444': 11, 'cf8444': 11})
        [drift] = [s for s in report['suspects'] if 'hot-apply drift' in s['title']]
        assert drift['protocol'] == 'stls' and 'рантайм без 79 из 90' in drift['title']
        assert 'restart_xray()' in drift['next']
        evidence = '\n'.join(report['protocols']['stls']['evidence'])
        assert 'в панели включено 90, из них xray не пускает 79' in evidence

    def test_a_drift_beside_a_key_xray_would_not_start_with(self):
        users = c_users(ss=(90, 79), unfit=1)['users']
        report = self.report(stls_down=True, users=users)
        [drift] = [s for s in report['suspects'] if 'hot-apply drift' in s['title']]
        assert drift['next'].startswith('НЕ перезапускать xray')

    def test_a_longer_config_json_is_no_drift(self):
        """Keys turned off since xray started are still in the file."""
        users = c_users(ss=(80, 0))['users']
        report = self.report(stls_down=True, users=users, layer={'rt8444': 80, 'cf8444': 90})
        assert not [s for s in report['suspects'] if 'drift' in s['title']]

    @pytest.mark.parametrize('users', [
        {}, {'inbounds': {SS: {'on': 90, 'error': 'timeout'}}, 'sync': None}])
    def test_config_json_where_the_records_were_not_read(self, users):
        report = self.report(stls_down=True, users=users, layer={'rt8444': 80, 'cf8444': 90})
        [drift] = [s for s in report['suspects'] if 'drift' in s['title']]
        assert '80 против 90 в config.json' in drift['title']

    def test_reality_out_of_the_records_is_a_drift_too(self):
        users = c_users(reality=(81, 3))['users']
        report = self.report(reality_down=True, users=users)
        [drift] = [s for s in report['suspects'] if 'drift' in s['title']]
        assert drift['protocol'] == 'reality' and 'рантайм без 3 из 81' in drift['title']


# The exit script whole. Every command it calls is a fake first in PATH that
# prints canned text; the power commands are tripwires.
FAKE_DOCKER = r'''#!/bin/sh
case "$1 $2" in
  "inspect -f")
    case "$3" in
      *Mounts*) [ "$4" = 3x-ui ] && cat "$FAKE_STATE/mount" && exit 0 ;;
    esac ;;
  "exec 3x-ui")
    case "$5" in
      *"api inbounduser -s 127.0.0.1:62789 -tag "*)
        tag="${5##* }"
        echo "$tag" >> "$FAKE_STATE/asked"
        cat "$FAKE_STATE/$tag.json" && exit 0 ;;
    esac ;;
esac
exit 1
'''
FAKE_FAIL = '#!/bin/sh\nexit 1\n'
FAKE_TRIPWIRE = '#!/bin/sh\necho "$(basename "$0") $*" >> "$FAKE_STATE/tripwire.log"\nexit 1\n'


class TestTheExitScript:
    def run(self, tmp_path, inbounds, sync_state=None):
        fakebin = tmp_path / 'bin'
        fakebin.mkdir()
        fakes = {'docker': FAKE_DOCKER}
        for name in ('systemctl', 'iptables', 'journalctl', 'openssl', 'free', 'ss'):
            fakes[name] = FAKE_FAIL
        for name in ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'telinit'):
            fakes[name] = FAKE_TRIPWIRE
        for name, body in fakes.items():
            (fakebin / name).write_text(body)
            (fakebin / name).chmod(0o755)
        (tmp_path / 'mount').write_text(str(tmp_path / 'x-ui') + '\n')
        for tag, emails in inbounds.items():
            (tmp_path / f'{tag}.json').write_text(json.dumps(
                {'users': [{'email': e, 'account': {'key': 'KEY-MARKER'}} for e in emails]}))
        if sync_state is not None:
            (tmp_path / 'state.json').write_text(sync_state)
        src = (hc.GUARD_HELPERS + '\n_gtime.sleep = lambda s: None\n'
               + hc.REMOTE_C % {'sni': 'www.bing.com'})
        p = subprocess.run([sys.executable, '-c', src], capture_output=True, text=True, timeout=60,
                           env={'PATH': f'{fakebin}:/usr/bin:/bin', 'FAKE_STATE': str(tmp_path),
                                'NEKO_USER_SYNC_STATE': str(tmp_path / 'state.json')})
        assert not (tmp_path / 'tripwire.log').exists()
        c = hc.parse_exit_json(p.stdout)
        assert c['ok'], (p.stdout[-300:], p.stderr[-300:])
        # Names and keys stay on exit: the report goes into the bot's database.
        assert 'panel.test' not in p.stdout and 'KEY-MARKER' not in p.stdout
        return c

    def test_the_lost_are_counted_and_not_named(self, tmp_path, panel):
        a, b = panel.client(1), panel.client(2)
        c = self.run(tmp_path, {REALITY: [a, b], SS: [a]},
                     json.dumps({'looked_at': int(time.time()), 'lost': {}, 'error': ''}))
        assert c['users']['inbounds'] == {REALITY: {'on': 2, 'lost': 0}, SS: {'on': 2, 'lost': 1}}
        assert hc.user_sync_state(c) == 'alive'
        # The first look is the runtime count's own answer; only the second asks again.
        asked = (tmp_path / 'asked').read_text().split()
        assert asked.count(SS) == asked.count(REALITY) == 2
        assert c['runtime'][SS]['count'] == 1 and c['users']['unfit_keys'] == 0

    def test_a_silent_xray_is_asked_once(self, tmp_path, panel):
        """3 s a question while it hangs: asked twice over, the whole exit look
        ran out of its 45 s (stand, 2026-12-24), in the very outage."""
        panel.client(1, password='')
        c = self.run(tmp_path, {})
        assert sorted((tmp_path / 'asked').read_text().split()) == [
            'inbound-2053', 'inbound-2054', REALITY, SS]
        assert all('error' in n for n in c['users']['inbounds'].values())
        assert hc.exit_users_verdict(c) == ([], ['exit_users:lost'])
        assert c['users']['unfit_keys'] == 1

    def test_an_empty_inbound_is_an_answer(self, tmp_path, panel):
        """Everybody lost, as after the monthly renewal: two looks, not three."""
        a = panel.client(1)
        c = self.run(tmp_path, {REALITY: [a], SS: []})
        assert c['users']['inbounds'][SS] == {'on': 1, 'lost': 1}
        assert (tmp_path / 'asked').read_text().split().count(SS) == 2

    def test_a_quiet_exit(self, tmp_path, panel):
        a = panel.client(1)
        c = self.run(tmp_path, {REALITY: [a], SS: [a]})
        assert hc.exit_users_verdict(c) == ([], [])
        assert hc.user_sync_state(c) == 'absent'
        assert (tmp_path / 'asked').read_text().split().count(SS) == 1

    def test_a_panel_whose_database_is_not_where_it_says(self, tmp_path, panel):
        os.unlink(panel.path)
        c = self.run(tmp_path, {REALITY: [], SS: []}, '{"looked_at": ')
        assert 'inbounds' not in c['users'] and 'unable to open' in c['users']['error']
        assert hc.exit_users_verdict(c)[1] == ['exit_users:lost']
        [f] = hc.exit_users_verdict(c)[0]
        assert f['key'] == 'exit_users:sync' and 'state file' in f['title']
