"""The bot, when the probe's DNS failed and not hy2 (§78, 2026-12-26).

What reaches the bot is made by the healthcheck itself from what sing-box
printed (``collect_hy2_fresh`` → ``entry_fresh_verdict``), so the keys and the
bot's reading of them are checked together:

* a run whose DNS failed posts nothing to Telegram, adds a dashboard row, and
  neither opens nor closes ``entry_fresh:hy2``;
* a good run closes both.

Level 2: real sqlite, the real check and AlertManager; Telegram is a mock.
"""

import json

import pytest

from bot.core.database import Database
from bot.services.alert_manager import RECOVERY_TICKS

from .test_adviser import _manager, _report, _texts, hc

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning"
)

HY2, HY2_DNS = 'healthcheck:entry_fresh:hy2', 'healthcheck:entry_fresh_dns:hy2'
SERVER = 'radar.test'
PROBE = {'outbounds': [{'type': 'hysteria2', 'tag': 'out', 'server': SERVER, 'server_port': 8400}],
         'route': {'rules': [{'inbound': ['probe-in-hy2'], 'outbound': 'out'}]}}
DNS, DEAD, OK = f'lookup {SERVER}: i/o timeout', 'timeout: no recent network activity', None


@pytest.fixture
def db(tmp_path):
    return Database(str(tmp_path / 'bot.db'))


def run(db, mgr, *attempts, ticks=1):
    """One run of the healthcheck whose attempts ended with these words of
    sing-box, then ``ticks`` checks of the bot."""
    said = iter(attempts)

    def docker(cmd, timeout, stdin=None):
        if cmd[-1] == hc.PROBE_SIDECAR_CONFIG:
            return 0, json.dumps(PROBE), ''
        why = next(said)
        if why is None:
            return 0, 'FRESH=ran\nUP=1\nRC=0\n--- wget\n  HTTP/1.1 204 No Content\n\n--- singbox\n', ''
        return 0, ('FRESH=ran\nUP=1\nRC=1\n--- wget\n  HTTP/1.1 502 Bad Gateway\n\n--- singbox\n'
                   '\x1b[31mERROR\x1b[0m[0010] [\x1b[38;5;38m1611988246\x1b[0m 10.0s] '
                   f'connection: open outbound connection: {why}\n'), ''

    fresh = hc.collect_hy2_fresh(run=docker, sleep=lambda s: None)
    findings, unjudged = hc.entry_fresh_verdict({'hy2_fresh': fresh}, frozenset())
    _report(db, findings=findings, unjudged=unjudged, exit_code=int(fresh['ok'] is False))
    for _ in range(ticks):
        mgr.run_once()


def is_open(mgr, key):
    return key in mgr._state and mgr._state[key].open


def test_the_probes_dns_is_a_dashboard_row_and_no_message(db):
    mgr = _manager(db)
    run(db, mgr, DNS, DNS)
    assert is_open(mgr, HY2_DNS) and not is_open(mgr, HY2)
    with db._connect() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT severity, title FROM alert_history")]
    assert len(rows) == 1 and rows[0][0] == 'warn' and 'DNS в контейнере probe-proxy' in rows[0][1]
    assert _texts(mgr) == []


@pytest.mark.parametrize('attempts', [(DEAD, DEAD), (DEAD, DNS), (DNS, DEAD)])
def test_a_dead_hy2_still_pages(db, attempts):
    mgr = _manager(db)
    run(db, mgr, *attempts)
    assert is_open(mgr, HY2) and not is_open(mgr, HY2_DNS)
    assert any('hy2: новая сессия не устанавливается' in t and DEAD in t for t in _texts(mgr))


def test_an_open_alert_outlives_runs_that_could_not_ask_hy2(db):
    mgr = _manager(db)
    run(db, mgr, DEAD, DEAD)
    said = len(_texts(mgr))
    run(db, mgr, DNS, DNS, ticks=RECOVERY_TICKS + 1)
    assert is_open(mgr, HY2) and is_open(mgr, HY2_DNS)
    assert len(_texts(mgr)) == said                       # not healed, not paged again
    run(db, mgr, OK, ticks=RECOVERY_TICKS)
    assert not is_open(mgr, HY2) and not is_open(mgr, HY2_DNS)
    healed = _texts(mgr)[said:]
    assert len(healed) == 1 and 'Восстановилось' in healed[0] and 'hy2: новая сессия' in healed[0]
