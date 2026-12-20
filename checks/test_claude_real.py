"""Opt-in checks of the Claude Code adapter against the real `claude` CLI (`make check-claude`).

They run a handful of short real sessions through the subprocess sandbox and cost a few cents.
Each run also checks that the cost streamed just before its result line is close to the result.
`ETAL_CHECK_MODEL` picks the model (default: the cheapest), `ETAL_CHECK_DIR` keeps the workspace
and the session logs (default: a pytest temporary directory). Run with `-s` to see the numbers.
"""

import json
import os
from pathlib import Path

import pytest

from etal.harness.base import Result, SessionStarted, Usage
from etal.harness.claude import ClaudeHarness
from etal.harness.session import Session, SessionOutcome
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import ModelRef

pytestmark = pytest.mark.anyio

MODEL = ModelRef("claude", os.environ.get("ETAL_CHECK_MODEL", "claude-haiku-5-5"))
HARNESS = ClaudeHarness()


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def check_dir(request, tmp_path) -> Path:
    root = os.environ.get("ETAL_CHECK_DIR")
    path = Path(root) / request.node.name if root else tmp_path
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
async def sandbox(check_dir):
    sandbox = SubprocessSandbox()
    await sandbox.start(check_dir / "workspace", {}, time_limit=600)
    yield sandbox
    await sandbox.stop()


def stream(log: Path) -> list[dict]:
    lines = []
    for line in log.read_text().splitlines():
        try:
            lines.append(json.loads(line))
        except ValueError:
            continue
    return lines


def result_text(log: Path) -> str:
    return [line for line in stream(log) if line.get("type") == "result"][-1]["result"]


def show(name: str, outcome: SessionOutcome) -> None:
    print(f"\n{name}: {outcome}")


async def run(sandbox, command, log: Path, tolerance: float = 0.03) -> SessionOutcome:
    """Run to the end; the running total streamed just before the first result line must be
    within `tolerance` of the result's cost."""
    session = await Session.start(sandbox, HARNESS, command, log)
    events = [event async for event in session.events()]
    outcome = await session.wait()
    if Result() in events:
        first_result = events.index(Result())
        *_, streamed, final = [e for e in events[:first_result] if isinstance(e, Usage)]
        print(
            f"\nstreamed before the result: {streamed.output_tokens} output tokens, "
            f"${streamed.cost_usd:.6f}; result: {final.output_tokens}, ${final.cost_usd:.6f}"
        )
        assert streamed.cost_usd == pytest.approx(final.cost_usd, rel=tolerance)
    return outcome


def assert_finished(outcome: SessionOutcome) -> None:
    assert outcome.exit_code == 0
    assert outcome.result == Result()
    assert outcome.session_id
    assert outcome.usage.output_tokens > 0
    assert outcome.usage.cost_usd and outcome.usage.cost_usd > 0


async def test_start_then_resume(sandbox, check_dir):
    log = check_dir / "session.log"
    prompt = "Reply with the single word: ready"
    start = await run(sandbox, HARNESS.start_command(prompt, MODEL), log)
    show("start", start)
    assert_finished(start)
    assert "ready" in result_text(log).lower()
    assert {"system", "assistant", "result"} <= {line.get("type") for line in stream(log)}

    message = "Which single word did you reply with just before? Answer with that word only."
    resume = await run(sandbox, HARNESS.resume_command(start.session_id, message, MODEL), log)
    show("resume", resume)
    assert_finished(resume)
    assert resume.session_id == start.session_id
    assert "ready" in result_text(log).lower()


async def test_interrupt_then_resume(sandbox, check_dir):
    log = check_dir / "session.log"
    prompt = (
        "Count from 1 to 20. For every number run a separate Bash command `echo <number>`, "
        "one command per message, then reply with: counted"
    )
    session = await Session.start(sandbox, HARNESS, HARNESS.start_command(prompt, MODEL), log)
    seen: list = []
    async for event in session.events():
        seen.append(event)
        if sum(isinstance(e, Usage) for e in seen) == 6:
            break
    await session.interrupt()
    interrupted = await session.wait()
    show("interrupted", interrupted)
    assert isinstance(seen[0], SessionStarted)
    assert interrupted.result is None
    assert interrupted.usage.output_tokens > 0 and interrupted.usage.cost_usd > 0

    message = "You were stopped. Reply with only the last number you echoed."
    resume = await run(sandbox, HARNESS.resume_command(interrupted.session_id, message, MODEL), log)
    show("resume", resume)
    assert_finished(resume)
    assert resume.session_id == interrupted.session_id
    print("resume answer:", result_text(log))


async def test_not_logged_in_is_an_error_result(check_dir):
    sandbox = SubprocessSandbox()
    home = check_dir / "empty-home"
    await sandbox.start(check_dir / "workspace", {"HOME": str(home)}, time_limit=60)
    try:
        log = check_dir / "session.log"
        outcome = await run(sandbox, HARNESS.start_command("Reply with: ready", MODEL), log)
    finally:
        await sandbox.stop()
    show("not logged in", outcome)
    assert outcome.result and outcome.result.error
    assert outcome.usage.cost_usd == 0


async def test_file_written_by_a_sub_agent(sandbox, check_dir):
    log = check_dir / "session.log"
    prompt = (
        "Launch exactly one sub-agent with your Agent tool. It must create the file hello.txt in "
        "the current directory with the content `hello from etal` using its file tool. "
        "When it is done, reply with: done"
    )
    outcome = await run(sandbox, HARNESS.start_command(prompt, MODEL), log, tolerance=0.1)
    show("sub-agent", outcome)
    assert_finished(outcome)
    assert (check_dir / "workspace" / "hello.txt").read_text().strip() == "hello from etal"
    sub_agent_lines = [line for line in stream(log) if line.get("parent_tool_use_id")]
    print("lines from the sub-agent:", len(sub_agent_lines))
