"""Opt-in checks of the Codex adapter against the real `codex` CLI (`make check-codex`).

These checks run a few short real sessions through the subprocess sandbox and keep their raw
output. Scrub paths and thread ids before using the streams as test fixtures.

How to run, on a machine with Codex CLI installed and logged in (`codex login`, or
`CODEX_API_KEY` set: the sandbox passes it on):

    codex --version
    make check-codex          # or eg. ETAL_CHECK_MODEL=gpt-6.2-sol make check-codex

- `ETAL_CHECK_MODEL` picks the model (default: the cheapest, gpt-6-luna).
- `ETAL_CHECK_DIR` is where the streams go (default: `codex-check/` in the current directory):
  one folder per check with one `<run>.jsonl` per run. Each check gets a fresh workspace.

Use the printed turn totals to check usage across a resume.
"""

import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest

from etal.harness.base import Result, Usage
from etal.harness.codex import CodexHarness
from etal.harness.session import Session, SessionOutcome
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import ModelRef

pytestmark = pytest.mark.anyio

MODEL = ModelRef("codex", os.environ.get("ETAL_CHECK_MODEL", "gpt-6-luna"))
API_KEY = {k: v for k, v in os.environ.items() if k == "CODEX_API_KEY"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def harness() -> CodexHarness:
    return CodexHarness()


@pytest.fixture
def check_dir(request) -> Path:
    path = Path(os.environ.get("ETAL_CHECK_DIR", "codex-check")) / request.node.name
    path.mkdir(parents=True, exist_ok=True)
    for old in path.glob("*.jsonl"):
        old.unlink()
    return path


@pytest.fixture
def workspace(check_dir):
    with tempfile.TemporaryDirectory(dir=check_dir.resolve()) as path:
        yield Path(path)


@pytest.fixture
async def sandbox(workspace):
    sandbox = SubprocessSandbox()
    await sandbox.start(workspace, API_KEY, time_limit=180)
    yield sandbox
    await sandbox.stop()


def stream(log: Path) -> list[dict]:
    lines = []
    for line in log.read_text().splitlines():
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict):
            lines.append(data)
    return lines


def items(log: Path, kind: str) -> list[dict]:
    return [
        line["item"]
        for line in stream(log)
        if line.get("type") == "item.completed" and line["item"].get("type") == kind
    ]


def answer(log: Path) -> str:
    return items(log, "agent_message")[-1]["text"]


def show(name: str, outcome: SessionOutcome, log: Path) -> None:
    print(f"\n{name}: {outcome}")
    print("event types:", sorted({line.get("type") for line in stream(log)}))
    for line in stream(log):
        if line.get("type") in ("turn.completed", "turn.failed", "error"):
            print("  ", json.dumps(line))


async def run(sandbox, harness, command, log: Path) -> SessionOutcome:
    return await (await Session.start(sandbox, harness, command, log)).wait()


def assert_finished(outcome: SessionOutcome) -> None:
    assert outcome.exit_code == 0
    assert outcome.result == Result()
    assert outcome.session_id
    assert outcome.usage.output_tokens > 0


def prompt_tokens(usage: Usage) -> int:
    return usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens


async def test_start_then_resume(sandbox, harness, check_dir):
    """Also tells whether a resumed run reports the thread's earlier usage again: the adapter
    assumes it does and subtracts it. The resume sends the whole conversation again, so its own
    prompt is at least as long as the start's; if it comes out shorter, the assumption is wrong."""
    log = check_dir / "start.jsonl"
    start = await run(sandbox, harness, harness.start_command("Reply with: ready", MODEL), log)
    show("start", start, log)
    assert_finished(start)
    assert "ready" in answer(log).lower()

    log = check_dir / "resume.jsonl"
    message = "Which single word did you reply with just before? Answer with that word only."
    command = harness.resume_command(start.session_id, message, MODEL)
    resume = await run(sandbox, harness, command, log)
    show("resume", resume, log)
    assert_finished(resume)
    assert resume.session_id == start.session_id
    assert "ready" in answer(log).lower()
    assert prompt_tokens(resume.usage) >= prompt_tokens(start.usage)


async def test_interrupt_then_resume(sandbox, harness, check_dir):
    """Check that the original prompt survives a stop, even during a batch of tool calls."""
    log = check_dir / "interrupted.jsonl"
    prompt = (
        "Remember the word pistachio. Count from 1 to 20. "
        "For every number run a separate shell command `echo <number>`, "
        "one command at a time, then reply with: counted"
    )
    session = await Session.start(sandbox, harness, harness.start_command(prompt, MODEL), log)
    async with asyncio.timeout(120):
        while not log.exists() or len(items(log, "command_execution")) < 3:
            await asyncio.sleep(0.5)
    await session.interrupt()
    interrupted = await session.wait()
    show("interrupted", interrupted, log)
    assert interrupted.session_id
    assert interrupted.result is None
    assert interrupted.usage == Usage()

    log = check_dir / "resume.jsonl"
    message = "You were stopped. Reply with just the word I asked you to remember."
    command = harness.resume_command(interrupted.session_id, message, MODEL)
    resume = await run(sandbox, harness, command, log)
    show("resume", resume, log)
    assert_finished(resume)
    assert resume.session_id == interrupted.session_id
    assert "pistachio" in answer(log).lower()


async def test_file_written_with_a_tool(sandbox, harness, check_dir, workspace):
    log = check_dir / "start.jsonl"
    prompt = (
        "Create the file hello.txt in the current directory with the content `hello from etal`. "
        "Then reply with: done"
    )
    outcome = await run(sandbox, harness, harness.start_command(prompt, MODEL), log)
    show("file", outcome, log)
    assert_finished(outcome)
    assert (workspace / "hello.txt").read_text().strip() == "hello from etal"


async def test_sub_agent(sandbox, harness, check_dir, workspace):
    """Records how a sub-agent shows in the stream; the adapter assumes its usage does not."""
    log = check_dir / "start.jsonl"
    prompt = (
        "Spawn exactly one sub-agent. It must create the file sub.txt in the current directory "
        "with the content `hello from a sub-agent`. Wait for it to finish, then reply with: done"
    )
    outcome = await run(sandbox, harness, harness.start_command(prompt, MODEL), log)
    show("sub-agent", outcome, log)
    assert_finished(outcome)
    tools = [item.get("tool") for item in items(log, "collab_tool_call")]
    assert tools.count("spawn_agent") == 1
    assert (workspace / "sub.txt").read_text().strip() == "hello from a sub-agent"


async def test_not_logged_in_fails(harness, check_dir, workspace):
    sandbox = SubprocessSandbox()
    await sandbox.start(workspace, {"HOME": str(workspace / "empty-home")}, 60)
    try:
        log = check_dir / "start.jsonl"
        command = harness.start_command("Reply with: ready", MODEL)
        outcome = await run(sandbox, harness, command, log)
    finally:
        await sandbox.stop()
    show("not logged in", outcome, log)
    print("output:", log.read_text()[-500:])
    assert outcome.exit_code != 0
    assert outcome.result and "not logged in" in (outcome.result.error or "").lower()
    assert outcome.usage == Usage()
