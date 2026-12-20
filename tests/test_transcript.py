"""Session transcripts from recorded Claude Code and Codex streams, fake agents and raw lines."""

import json
from pathlib import Path

from test_harness_session import ScriptHarness

from etal.harness.claude import ClaudeHarness
from etal.harness.codex import CodexHarness
from etal.harness.fake import FakeHarness
from etal.harness.transcript import Entry, Kind, entries, orchestrator_line

FIXTURES = Path(__file__).parent / "fixtures" / "claude"


def claude(name):
    """The transcript of a recorded stream as (kind, label, text) and the entries themselves."""
    lines = (FIXTURES / f"{name}.jsonl").read_text().splitlines()
    entries = [entry for line in lines for entry in ClaudeHarness().transcribe(line)]
    return [(entry.kind, entry.label, entry.text) for entry in entries], entries


def test_claude_tool_calls_with_their_results():
    shown, entries = claude("interrupted")
    assert shown == [
        (Kind.EVENT, "Session started", "claude-haiku-5-5 · Claude Code 2.1.351 · /workspace"),
        (Kind.TOOL, "Bash", "echo 1"),
        (Kind.RESULT, "", "1"),
        (Kind.TOOL, "Bash", "echo 2"),
        (Kind.RESULT, "", "2"),
        (Kind.TOOL, "Bash", "echo 3"),
    ]
    assert entries[1].time == "2026-12-19T21:27:40.200Z"
    assert all(entry.sub_agent is None for entry in entries)


def test_claude_sub_agent_activity_is_marked_and_usage_reported():
    shown, entries = claude("sub_agent")
    task = "Create hello.txt file"
    assert (Kind.TOOL, "Agent", f"{task} (general-purpose)") in shown
    created = "Created `/workspace/hello.txt` with the content `hello from etal`."
    by_sub_agent = [
        (e.sub_agent, e.kind, e.label, e.text) for e in entries if e.sub_agent is not None
    ]
    assert by_sub_agent[0][:3] == (task, Kind.EVENT, "Sub-agent started")
    assert by_sub_agent[3][3].startswith("File created successfully")
    assert by_sub_agent[1:3] + by_sub_agent[4:] == [
        (task, Kind.TOOL, "Write", "/workspace/hello.txt"),
        ("", Kind.EVENT, "", "Writing hello.txt · 16.1k tokens · 1 tool call · 1.3 s"),
        (task, Kind.SAID, "", created),
        ("", Kind.EVENT, "Sub-agent completed", created),
        ("", Kind.USAGE, "", "19.6k tokens · 1 tool call · 2.0 s"),
    ]
    assert (Kind.SAID, "", "done") in shown
    turn = (
        "2 turns · 2.0 s · $0.0069 · 12 input · 613 output · 80.6k cache read · 36.3k cache write"
    )
    assert shown[-2] == (Kind.USAGE, "Turn finished", turn)


def test_claude_streaming_events_add_nothing_to_the_transcript():
    """The logged lines of a stream with `--include-partial-messages` read like one without."""
    harness = ClaudeHarness()
    lines = (FIXTURES / "partial_sub_agent.jsonl").read_text().splitlines()
    logged = [line for line in lines if harness.logs(line)]
    entries = [entry for line in lines for entry in harness.transcribe(line)]

    assert entries == [entry for line in logged for entry in harness.transcribe(line)]
    assert [entry.kind for entry in entries] == [
        Kind.EVENT, Kind.TOOL, Kind.EVENT, Kind.RESULT, Kind.SAID,  # the sub-agent is launched
        Kind.TOOL, Kind.EVENT, Kind.RESULT, Kind.SAID, Kind.EVENT, Kind.USAGE,  # it works
        Kind.EVENT, Kind.SAID, Kind.USAGE, Kind.USAGE,  # the session wakes up and ends
    ]  # fmt: skip


def test_claude_bash_tasks_are_not_sub_agents():
    started = {
        "type": "system", "subtype": "task_started", "task_id": "bawpn99e8",
        "description": "Install numpy", "is_backgrounded": False, "task_type": "local_bash",
    }  # fmt: skip
    ended = {
        "type": "system", "subtype": "task_notification", "task_id": "bawpn99e8",
        "status": "completed", "output_file": "", "summary": "Install numpy",
    }  # fmt: skip
    in_background = {**started, "is_backgrounded": True}
    ended_in_background = {**ended, "output_file": "/tmp/tasks/bawpn99e8.output"}

    def shown(data):
        entries = ClaudeHarness().transcribe(json.dumps(data))
        return [(e.kind, e.label, e.text, e.sub_agent) for e in entries]

    assert shown(started) == shown(ended) == []
    assert shown(in_background) == [
        (Kind.EVENT, "Background command started", "Install numpy", None)
    ]
    assert shown(ended_in_background) == [
        (Kind.EVENT, "Background command completed", "Install numpy", None)
    ]


def test_claude_errors():
    shown, _ = claude("not_logged_in")
    text = "Not logged in · Please run /login"
    assert shown[1:3] == [
        (Kind.ERROR, "authentication_failed", text),
        (Kind.ERROR, "Turn failed", text),
    ]


def test_claude_results_are_excerpts_and_unknown_lines_stay_raw():
    def transcribe(data):
        return ClaudeHarness().transcribe(data if isinstance(data, str) else json.dumps(data))

    output = "\n".join(f"line {number}" for number in range(1, 31))
    result = {"type": "tool_result", "content": [{"type": "text", "text": output}]}
    message = {"type": "user", "message": {"content": [result | {"is_error": True}]}}
    [entry] = transcribe(message | {"parent_tool_use_id": "toolu_1", "subagent_type": "Explore"})
    assert (entry.kind, entry.sub_agent) == (Kind.ERROR, "Explore")
    assert entry.text.splitlines()[5:8] == ["line 6", "… (20 more lines)", "line 27"]

    command = {"type": "tool_use", "name": "Bash", "input": {"command": "x" * 5000}}
    [entry] = transcribe({"type": "assistant", "message": {"content": [command]}})
    assert len(entry.text) < 700 and entry.text.endswith("(+4400 chars)")

    assert transcribe({"type": "system", "subtype": "thinking_tokens"}) == []
    assert transcribe({"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}}) == []
    assert transcribe({"type": "new_kind"}) == [Entry(Kind.RAW, '{"type": "new_kind"}')]
    assert transcribe("Traceback <b>") == [Entry(Kind.RAW, "Traceback <b>")]
    assert transcribe("") == []


def codex(name):
    lines = (FIXTURES.parent / "codex" / f"{name}.jsonl").read_text().splitlines()
    entries = [entry for line in lines for entry in CodexHarness().transcribe(line)]
    return [(entry.kind, entry.label, entry.text) for entry in entries]


def test_codex_events():
    assert codex("file") == [
        (Kind.EVENT, "Session started", "thread-3"),
        (
            Kind.SAID,
            "",
            "I\u2019ll write `hello.txt` in the current directory with the requested text.",
        ),
        (Kind.TOOL, "shell", "/bin/bash -lc \"printf '%s' 'hello from etal' > hello.txt\""),
        (Kind.RESULT, "", "(no output)"),
        (Kind.SAID, "", "done"),
        (Kind.USAGE, "Turn finished", "23.3k input · 21.2k of it cached · 66 output"),
    ]
    assert codex("sub_agent")[2:-2] == [
        (Kind.TOOL, "spawn_agent", ""),
        (Kind.TOOL, "wait", ""),
        (Kind.EVENT, "Sub-agent", "completed"),
    ]
    assert codex("not_logged_in")[-1][0] == Kind.ERROR


def test_codex_failed_command_and_raw_fallback():
    failed = {"type": "command_execution", "aggregated_output": "no such file\n", "exit_code": 2}
    [entry] = CodexHarness().transcribe(json.dumps({"type": "item.completed", "item": failed}))
    assert (entry.kind, entry.text) == (Kind.ERROR, "no such file\n(exit status 2)")
    assert CodexHarness().transcribe("Reading additional input from stdin.")[0].kind == Kind.RAW


def test_fake_agent_lines():
    def transcribe(line):
        return FakeHarness().transcribe(line if isinstance(line, str) else json.dumps(line))

    assert transcribe({"type": "session", "session_id": "fake-1"}) == [
        Entry(Kind.EVENT, "fake-1", "Session started")
    ]
    usage = {"type": "usage", "input_tokens": 12000, "output_tokens": 300, "cost_usd": 0.018}
    assert transcribe(usage) == [
        Entry(Kind.USAGE, "$0.0180 · 12.0k input · 300 output", "Used so far")
    ]
    assert transcribe({"type": "result", "ok": True, "text": "Report accepted."}) == [
        Entry(Kind.EVENT, "Report accepted.", "Finished")
    ]
    assert transcribe({"type": "result", "ok": False, "text": "refused"}) == [
        Entry(Kind.ERROR, "refused", "Failed")
    ]
    assert transcribe("fake agent: scripted crash") == [
        Entry(Kind.RAW, "fake agent: scripted crash")
    ]


def test_orchestrator_lines_are_shown_between_the_harness_lines():
    time = "2026-12-20T01:30:00.000000+00:00"
    resume = orchestrator_line("Your budget is used up. Write up what you have.", time)
    lines = ['{"type": "session", "session_id": "s1"}', resume, '{"etal": 1}']

    shown = [entry for line in lines for entry in entries(line, FakeHarness().transcribe)]

    assert shown[1] == Entry(
        Kind.ORCHESTRATOR,
        "Your budget is used up. Write up what you have.",
        "Resumed by the orchestrator with",
        time=time,
    )
    assert [entry.kind for entry in shown] == [Kind.EVENT, Kind.ORCHESTRATOR, Kind.RAW]


def test_harness_without_a_translation_shows_its_lines():
    assert ScriptHarness().transcribe("usage 1 2") == [Entry(Kind.RAW, "usage 1 2")]
