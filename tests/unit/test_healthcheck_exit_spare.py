"""The healthcheck says when exit has not got the list of people to DE for
hours (AGENTS.md §71; docs/flows/11-monitoring-dpi.md, part 12).

21 December 2026: DE moved, and every push failed for five days. The unit was
red on exit and nobody was told; exit going down would have left stls with
whoever was on the last list. Nobody is cut off by a late list, so it is said
once per incident, and said in Telegram (the bot's side of that:
tests/integration/test_adviser.py::TestHealthcheckAlerts).
"""

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.unit.test_de_backup_push import exit_  # noqa: F401  (a fixture)
from tests.unit.test_healthcheck_exit_users import FAKE_FAIL, FAKE_TRIPWIRE

SCRIPT = Path(__file__).resolve().parents[2] / 'scripts' / 'protocol_healthcheck.py'
_spec = importlib.util.spec_from_file_location('protocol_healthcheck_spare', SCRIPT)
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

G = {}
exec(hc.GUARD_HELPERS, G)          # what layer C runs on exit
KEY = 'exit_spare:push'
HOUR = 3600
WEEKS = 30 * 24 * HOUR


class TestTheFacts:
    def test_what_the_real_script_writes(self, exit_):  # noqa: F811
        """The contract with scripts/de_backup_push.py: its own state file,
        read here."""
        path = str(exit_.path / 'state' / 'state.json')
        exit_.db.client(1)
        exit_.set(rc='255', says='', complains='ssh: connect to host 203.0.113.5 port 22: No route\n')
        exit_.run()
        got = G['spare_push_facts'](path)
        assert got['sent_s'] is None and 0 <= got['ran_s'] <= got['first_s'] <= 5
        assert got['error'] == 'DE: ssh: connect to host 203.0.113.5 port 22: No route'
        exit_.set(rc='0', says='installed 1 clients, backup active\n')
        exit_.run()
        got = G['spare_push_facts'](path)
        assert 0 <= got['sent_s'] <= 5 and got['error'] == ''

    def test_ages(self, tmp_path):
        now = time.time()
        (tmp_path / 's').write_text(json.dumps(
            {'at': now - 100, 'first_at': now - 9000, 'sent_at': now - 5000, 'error': 'x' * 500}))
        got = G['spare_push_facts'](str(tmp_path / 's'))
        assert [got[k] // 10 for k in ('ran_s', 'first_s', 'sent_s')] == [10, 900, 500]
        assert got['error'] == 'x' * 200

    def test_never_installed(self, tmp_path):
        assert G['spare_push_facts'](str(tmp_path / 'state.json')) is None


def layer_c(push='same', uptime=WEEKS, ok=True, **facts):
    if push == 'same':
        push = dict({'ran_s': 100, 'first_s': WEEKS, 'sent_s': 100, 'error': ''}, **facts)
    return {'ok': ok, 'spare': {'push': push}, 'exit_servers': {'uptime': f'{uptime}.5 12.0'}}


def found(c):
    findings, unjudged = hc.exit_spare_verdict(c)
    return [f['key'] for f in findings], unjudged


class TestTheVerdict:
    def test_a_list_every_five_minutes(self):
        assert found(layer_c()) == ([], [])

    def test_three_hours(self):
        """Shorter is a passing fault: a reboot of DE, a hosting's evening."""
        at = hc.SPARE_MAX_AGE_S
        assert at == 3 * HOUR
        assert found(layer_c(sent_s=at, error='DE: No route to host')) == ([], [])
        assert found(layer_c(sent_s=at + 1, error='DE: No route to host')) == ([KEY], [])

    def test_a_list_de_never_took(self):
        assert found(layer_c(sent_s=None, first_s=3 * HOUR)) == ([], [])
        assert found(layer_c(sent_s=None, first_s=3 * HOUR + 1)) == ([KEY], [])

    @pytest.mark.parametrize('facts', [{'sent_s': 15 * HOUR}, {'sent_s': None, 'first_s': 15 * HOUR}])
    def test_exits_own_outage_does_not_count(self, facts):
        """18–19 December 2026: off for 15 hours. Its first list goes three
        minutes after it is back."""
        assert found(layer_c(uptime=60, **facts)) == ([], [])
        assert found(layer_c(uptime=3 * HOUR + 1, **facts)) == ([KEY], [])

    def test_an_uptime_that_did_not_come(self):
        c = layer_c(sent_s=4 * HOUR)
        c['exit_servers'] = {'uptime': None}
        assert found(c) == ([KEY], [])
        c.pop('exit_servers')
        assert found(c) == ([KEY], [])

    def test_never_installed_is_not_a_fault(self):
        assert found(layer_c(push=None)) == ([], [])

    def test_a_state_file_that_does_not_read(self):
        """Not "all is well": the next run writes it anew, if there is one."""
        broken = {'error': 'state file: Expecting value'}
        assert found(layer_c(push=broken)) == ([KEY], [])
        assert 'ни разу: state file' in hc.exit_spare_verdict(layer_c(push=broken))[0][0]['title']

    def test_an_older_script_on_exit_judges_nothing(self):
        assert found({'ok': True, 'spare': {}}) == found({'ok': True}) == ([], [KEY])

    def test_what_the_admin_reads(self):
        """alert_manager.check_healthcheck cuts a title at 200 characters and
        the command at 400."""
        why = 'DE: ssh: connect to host 203.0.113.215 port 22: No route to host'
        [f] = hc.exit_spare_verdict(layer_c(sent_s=5 * 24 * HOUR + 100, error=why))[0]
        assert f['title'] == ('запасной вход на DE не получает список людей (§71), '
                              f'последний раз 5д 0ч назад: {why}')
        assert (f['severity'], f['layer'], f['repeat']) == ('critical', 'c', False)
        assert 'nekovpn-de-backup-push status' in f['next'] and 'docs/runbooks/de_backup.md' in f['next']
        assert len(f['next']) <= 400
        [f] = hc.exit_spare_verdict(layer_c(sent_s=None, first_s=WEEKS, error='x' * 200))[0]
        assert len(f['title']) == 200 and ', ни разу: xxx' in f['title']

    def test_a_timer_that_does_not_run(self):
        """The last error is old news then."""
        [f] = hc.exit_spare_verdict(layer_c(ran_s=26 * HOUR, sent_s=27 * HOUR, error='old news'))[0]
        assert f['title'].endswith(': отправка не запускалась 1д 2ч') and 'old news' not in f['title']


class TestTheReport:
    def report(self, **c_over):
        from tests.unit import test_protocol_healthcheck as t
        return t.hc.assess(t.layers(c=dict(t.layer_c(), **c_over)), now=t.NOW)

    def test_the_finding_is_in_it(self):
        c = layer_c(sent_s=5 * 24 * HOUR)
        report = self.report(spare=c['spare'], exit_servers=c['exit_servers'])
        [f] = [f for f in report['findings'] if f['key'] == KEY]
        assert f['repeat'] is False and KEY not in report['unjudged']

    def test_not_looked_is_unjudged(self):
        assert KEY in self.report()['unjudged']

    def test_what_comes_from_exit_is_parsed(self):
        blob = json.dumps({'spare': {'push': None}})
        assert hc.parse_exit_json(blob)['spare'] == {'push': None}
        assert hc.parse_exit_json('{"spare": "x"}')['spare'] == {}


class TestTheExitScript:
    """The layer-C script whole, every command it calls a fake that fails."""

    def run(self, tmp_path):
        fakebin = tmp_path / 'fakebin'
        fakebin.mkdir()
        for name in ('docker', 'systemctl', 'iptables', 'journalctl', 'openssl', 'free', 'ss'):
            (fakebin / name).write_text(FAKE_FAIL)
        for name in ('reboot', 'shutdown', 'poweroff', 'halt', 'init', 'telinit'):
            (fakebin / name).write_text(FAKE_TRIPWIRE)
        for f in fakebin.iterdir():
            f.chmod(0o755)
        p = subprocess.run(
            [sys.executable, '-c', hc.GUARD_HELPERS + '\n' + hc.REMOTE_C % {'sni': 'www.bing.com'}],
            capture_output=True, text=True, timeout=60,
            env={'PATH': f'{fakebin}:/usr/bin:/bin', 'FAKE_STATE': str(tmp_path),
                 'NEKO_SPARE_PUSH_STATE': str(tmp_path / 'state.json'),
                 'NEKO_USER_SYNC_STATE': str(tmp_path / 'none.json')})
        assert not (tmp_path / 'tripwire.log').exists()
        c = hc.parse_exit_json(p.stdout)
        assert c['ok'], (p.stdout[-300:], p.stderr[-300:])
        return c

    def test_a_push_that_fails(self, tmp_path):
        long_ago = time.time() - WEEKS
        (tmp_path / 'state.json').write_text(json.dumps(
            {'at': time.time(), 'first_at': long_ago, 'sent_at': long_ago, 'error': 'DE: no'}))
        c = self.run(tmp_path)
        c['exit_servers']['uptime'] = f'{WEEKS} 1'
        [f] = hc.exit_spare_verdict(c)[0]
        assert 'последний раз 30д 0ч назад: DE: no' in f['title']

    def test_a_quiet_exit(self, tmp_path):
        c = self.run(tmp_path)
        assert c['spare'] == {'push': None} and found(c) == ([], [])

    def test_a_broken_state_file(self, tmp_path):
        (tmp_path / 'state.json').write_text('{"at": ')
        push = self.run(tmp_path)['spare']['push']
        assert push['error'].startswith('state file: ') and list(push) == ['error']
