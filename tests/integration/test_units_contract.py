"""The agent on exit and the bot, end to end (AGENTS.md §77): the agent's own
``sync`` (scripts/unit_agent.py, with the fake docker of
tests/unit/test_unit_agent.py) against the bot's real routes over HTTP and a
real sqlite. Each side has its own tests; this one keeps the two from
drifting apart:

  * the users the bot lists are the users xray gets, under the bot's labels;
  * a removed tester leaves the unit through the API;
  * the agent's traffic lands on the right chat_id, once, even when a batch
    goes twice;
  * online addresses, the unit's status and its public params reach the
    dashboard's summary, and nothing secret travels.
"""

import asyncio
import importlib.util
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestServer

from bot.core.database import Database
from bot.core.web_server import WebAppServer
from bot.services import units

pytestmark = pytest.mark.filterwarnings(
    "ignore:Database\\..*is deprecated:DeprecationWarning",
)

REPO = Path(__file__).resolve().parents[2]


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The agent and its fake docker, as the agent's unit tests have them.
lab_mod = _load('unit_agent_lab_for_contract', REPO / 'tests' / 'unit' / 'test_unit_agent.py')
agent = lab_mod.agent

TOKEN = 'contract-token'
U1, U2, U3 = lab_mod.U1, lab_mod.U2, lab_mod.U3
L1, L2 = agent.label_for(U1), agent.label_for(U2)


@pytest.fixture
def db(tmp_path):
    d = Database(str(tmp_path / 'bot.db'))
    with d._connect() as conn:
        conn.executemany(
            "INSERT INTO users (chat_id, username, status, uuid) VALUES (?, ?, ?, ?)",
            [('101', 'a', 'paid', U1), ('102', 'b', 'demo', U2), ('201', 'c', 'paid', U3)])
        conn.commit()
    d.set_setting(units.TESTERS_KEY, '101 102')
    return d


@pytest_asyncio.fixture
async def bot_url(db):
    srv = WebAppServer(SimpleNamespace(BOT_TOKEN='x', WEBAPP_URL='https://d.example.com',
                                       DPI_REPORT_TOKEN=TOKEN, is_admin=lambda uid: False),
                       db, xui_service=Mock())
    server = TestServer(srv.app, host='127.0.0.1')
    await server.start_server()
    try:
        yield f'http://127.0.0.1:{server.port}'
    finally:
        await server.close()


@pytest.fixture
def unit_agent(tmp_path, bot_url):
    docker = lab_mod.FakeDocker()
    env = {'UNIT_SPEC': str(tmp_path / 'units.json'), 'UNIT_STATE_DIR': str(tmp_path / 'state'),
           'UNIT_LOCK': str(tmp_path / 'lock'), 'UNIT_SETTLE_S': '0',
           'BOT_URL': bot_url, 'DPI_REPORT_TOKEN': TOKEN, 'BOT_CA_FILE': ''}
    agent.save_specs(env['UNIT_SPEC'], [agent.check_spec(lab_mod.spec())])
    return agent.Agent(env, docker=docker), docker, env


def rows(db, sql, *args):
    with db._connect() as conn:
        return [tuple(r) for r in conn.execute(sql, args).fetchall()]


@pytest.mark.asyncio
async def test_the_agent_and_the_bot_agree(db, unit_agent):
    a, docker, env = unit_agent
    sync = lambda: asyncio.to_thread(a.sync)   # the agent's HTTP is blocking

    # the testers with a key, under the bot's labels; the non-tester is not
    assert await sync() == 0
    c = docker.containers['unit-rt1']
    assert c['users'] == {L1: U1, L2: U2}

    # traffic and an online address go back, on the right chat_id
    now = int(time.time())
    c['counters'] = {L1: [100, 2000], L2: [5, 0]}
    c['online'] = {L1: [{'ip': '203.0.113.9', 'lastSeen': now}]}
    assert await sync() == 0
    assert sorted(rows(db, "SELECT chat_id, label, up, down FROM unit_traffic")) == [
        ('101', L1, 100, 2000), ('102', L2, 5, 0)]
    (presence,) = rows(db, "SELECT chat_id, ips_json FROM unit_presence")
    assert presence[0] == '101' and json.loads(presence[1])[0]['ip'] == '203.0.113.9'
    spool = json.loads(Path(env['UNIT_STATE_DIR'], 'spool.json').read_text())
    assert spool['batches'] == []

    # the unit's status and public params, as the dashboard reads them
    summary = units.admin_summary(db)
    (u,) = summary['units']
    assert (u['node'], u['unit'], u['state'], u['users'], u['online_now']) == (
        'exit', 'rt1', 'running', 2, 1)
    assert u['public']['pbk'] == lab_mod.PUB and u['today'] == {'up': 105, 'down': 2000}
    blob = json.dumps(rows(db, "SELECT * FROM unit_status"))
    assert lab_mod.PRIV not in blob and U1 not in blob

    # a batch that goes twice (its ack lost) counts once
    c['counters'] = {L1: [1, 1]}
    a._bot = agent.Bot(env['BOT_URL'], '', TOKEN)
    real_report = a.bot.report
    lost = {'n': 0}

    def lose_first_ack(payload):
        acked = real_report(payload)
        if lost['n'] == 0 and payload['traffic']:
            lost['n'] += 1
            return set()                   # the bot stored it; the agent never heard
        return acked
    a._bot.report = lose_first_ack
    await sync()
    await sync()
    assert rows(db, "SELECT up, down FROM unit_traffic WHERE chat_id = '101'") == [(101, 2001)]

    # a tester taken off the list leaves the unit through the API, no restart
    started = c['started']
    db.set_setting(units.TESTERS_KEY, '101')
    assert await sync() == 0
    assert c['users'] == {L1: U1} and c['started'] == started
