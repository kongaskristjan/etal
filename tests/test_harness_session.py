"""Tests for the session runner, with shell scripts standing in for a harness."""

import signal

import pytest

from etal.harness.base import Harness, Result, SessionStarted, Usage
from etal.harness.session import Session, SessionOutcome

pytestmark = pytest.mark.anyio


class ScriptHarness(Harness):
    """The prompt is a shell script; its output lines `session <id>`, `usage <numbers>` and
    `result [<error>]` are the events, and `crash` is a line the parser fails on."""

    def start_command(self, prompt, model):
        return ["sh", "-c", prompt]

    def resume_command(self, session_id, message, model):
        return ["sh", "-c", message, "sh", session_id]

    def parser(self):
        def parse(line):
            match line.split(maxsplit=1):
                case ["session", session_id]:
                    return [SessionStarted(session_id)]
                case ["usage", numbers]:
                    return [Usage(*map(int, numbers.split()))]
                case ["result", *error]:
                    return [Result(*error)]
                case ["crash"]:
                    raise ValueError(line)
            return []

        return parse


async def test_session_is_followed_live_then_interrupted_and_resumed(sandbox, tmp_path):
    harness, log = ScriptHarness(), tmp_path / "logs" / "session.log"
    command = harness.start_command("echo session s1; echo usage 10 2 30 4; sleep 30", "model")
    session = await Session.start(sandbox, harness, command, log)
    events = session.events()

    assert [await anext(events), await anext(events)] == [SessionStarted("s1"), Usage(10, 2, 30, 4)]
    assert log.read_text() == "session s1\nusage 10 2 30 4\n"

    await session.interrupt()
    outcome = await session.wait()
    assert outcome == SessionOutcome(-signal.SIGTERM, "s1", Usage(10, 2, 30, 4), None)
    assert [event async for event in events] == []

    script = 'echo "session $1"; echo usage 1 1; echo result'
    command = harness.resume_command(outcome.session_id, script, "model")
    resumed = await Session.start(sandbox, harness, command, log)

    assert await resumed.wait() == SessionOutcome(0, "s1", Usage(1, 1), Result())
    assert log.read_text().splitlines()[2:] == ["session s1", "usage 1 1", "result"]


async def test_outcome_of_a_run_that_the_harness_reports_as_failed(sandbox, tmp_path):
    harness, log = ScriptHarness(), tmp_path / "session.log"
    script = "echo usage 1 1; echo some warning >&2; echo usage 5 3; echo result no credit; exit 3"
    session = await Session.start(sandbox, harness, harness.start_command(script, "model"), log)

    events = [event async for event in session.events()]

    assert events == [Usage(1, 1), Usage(5, 3), Result("no credit")]
    assert await session.wait() == SessionOutcome(3, None, Usage(5, 3), Result("no credit"))
    assert "some warning\n" in log.read_text()


async def test_parser_failure_ends_the_run(sandbox, tmp_path):
    harness, log = ScriptHarness(), tmp_path / "session.log"
    command = harness.start_command("echo crash; sleep 30", "model")
    session = await Session.start(sandbox, harness, command, log)

    with pytest.raises(ValueError):
        await session.wait()
    assert [event async for event in session.events()] == []


async def test_lines_the_harness_does_not_log_are_still_parsed(sandbox, tmp_path):
    class Quiet(ScriptHarness):
        def logs(self, line):
            return not line.startswith("usage")

    harness, log = Quiet(), tmp_path / "session.log"
    command = harness.start_command("echo session s1; echo usage 1 1; echo result", "model")
    outcome = await (await Session.start(sandbox, harness, command, log)).wait()

    assert outcome == SessionOutcome(0, "s1", Usage(1, 1), Result())
    assert log.read_text() == "session s1\nresult\n"
