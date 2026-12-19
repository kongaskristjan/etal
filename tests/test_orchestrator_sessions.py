"""Tests for following a harness run: usage increments in the usage log, the limits."""

import asyncio

import pytest
from test_agent_api import make_agent
from test_harness_session import ScriptHarness

from etal.orchestrator.sessions import harness_failure, run_session
from etal.storage import Storage

pytestmark = pytest.mark.anyio


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "data") as storage:
        yield storage


async def run(storage, sandbox, script, tmp_path, **limits):
    agent = make_agent(storage)
    harness = ScriptHarness()
    limits.setdefault("deadline", asyncio.get_running_loop().time() + 5)
    command = harness.start_command(script, "model")
    log = tmp_path / "session.log"
    end = await run_session(
        storage, agent.id, sandbox, harness, command, log, model="claude-opus-5", **limits
    )
    rows = storage.db.execute("SELECT input_tokens, output_tokens, cost_usd FROM usage_log")
    return end, [tuple(row) for row in rows]


async def test_running_totals_are_logged_as_increments(storage, sandbox, tmp_path):
    seen = []
    script = (
        "echo session s1; echo usage 1000 0; echo usage 1000 0; echo usage 3000 200; echo result"
    )
    end, rows = await run(storage, sandbox, script, tmp_path, on_session_id=seen.append)

    assert seen == ["s1"] and not end.over_limit and harness_failure(end.outcome) is None
    assert rows == [(1000, 0, pytest.approx(0.005)), (2000, 200, pytest.approx(0.015))]


async def test_run_is_interrupted_at_its_cost_limit(storage, sandbox, tmp_path):
    script = "echo session s1; echo usage 1000 0; echo usage 2000 0; sleep 30"
    end, rows = await run(storage, sandbox, script, tmp_path, cost_limit=0.008)

    assert end.over_limit and end.outcome.exit_code < 0 and end.outcome.session_id == "s1"
    assert [row[0] for row in rows] == [1000, 1000]


async def test_run_is_interrupted_at_its_deadline(storage, sandbox, tmp_path):
    deadline = asyncio.get_running_loop().time() + 0.05
    end, rows = await run(
        storage, sandbox, "echo usage 10 0; sleep 30", tmp_path, deadline=deadline
    )

    assert end.over_limit and end.outcome.result is None
    assert [row[0] for row in rows] == [10]
    assert harness_failure(end.outcome) == f"crashed with exit status {end.outcome.exit_code}"
