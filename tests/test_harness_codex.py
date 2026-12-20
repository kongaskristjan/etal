"""Codex adapter on scrubbed CLI 0.179.0 streams from make check-codex, and OpenAI pricing."""

import tomllib
from pathlib import Path

import pytest

from etal.harness.base import Result, SessionStarted, Usage
from etal.harness.codex import CodexHarness
from etal.harness.pricing import PRICES, prices_for, request_cost, summed_cost
from etal.settings import ModelRef

FIXTURES = Path(__file__).parent / "fixtures" / "codex"


def parse(harness: CodexHarness, name: str) -> list:
    parser = harness.parser()
    return [event for line in (FIXTURES / name).read_text().splitlines() for event in parser(line)]


def test_commands():
    harness = CodexHarness()
    ref = ModelRef("codex", "gpt-6.2-sol")
    flags = ["--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
    assert harness.start_command("-go", ref) == [
        "codex", "exec", "--model", "gpt-6.2-sol", *flags, "--", "-go",
    ]  # fmt: skip
    assert harness.resume_command("t1", "report now", ref) == [
        "codex", "exec", "--model", "gpt-6.2-sol", *flags, "resume", "t1", "--", "report now",
    ]  # fmt: skip


def test_model_config_is_local_to_start_and_resume_commands():
    harness = CodexHarness()
    ref = ModelRef(
        "codex", "gpt-6.2-sol", effort="high", subagent_model='a"b\\c', subagent_effort="low"
    )
    for cmd in (harness.start_command("go", ref), harness.resume_command("t1", "finish", ref)):
        flags = cmd[: cmd.index("resume")] if "resume" in cmd else cmd
        config = tomllib.loads(
            "\n".join(flags[i + 1] for i, flag in enumerate(flags) if flag == "-c")
        )
        assert config == {
            "model_reasoning_effort": "high",
            "agents": {
                "default_subagent_model": ref.subagent_model,
                "default_subagent_reasoning_effort": "low",
            },
        }


def test_resumed_run_counts_only_its_own_usage():
    harness = CodexHarness()
    thread = SessionStarted("thread-1")
    assert parse(harness, "start.jsonl") == [thread, Usage(1962, 5, 9600), Result()]
    assert parse(harness, "resumed.jsonl") == [thread, Usage(30, 17, 11559), Result()]


def test_resume_after_an_interruption_counts_the_interrupted_usage():
    """An interrupted run reports nothing, so the thread total of the resume is all new."""
    harness = CodexHarness()
    thread = SessionStarted("thread-2")
    assert parse(harness, "interrupted.jsonl") == [thread]
    assert parse(harness, "after_interrupt.jsonl") == [thread, Usage(2293, 141, 44654), Result()]


def test_missing_login_is_an_error_before_the_thread_starts():
    assert parse(CodexHarness(), "not_logged_in.jsonl") == [
        Result("Not logged in. Run `codex login` or set CODEX_API_KEY.")
    ]


def test_failed_turn_is_an_error_result():
    events = CodexHarness().parser()('{"type":"turn.failed","error":{"message":"limit"}}')
    assert list(events) == [Result("limit")]


def test_lines_that_are_not_events_are_ignored():
    parser = CodexHarness().parser()

    for line in ("", "Reading prompt from stdin...", "[1, 2]", '{"type": "thread.started"}', "{"):
        assert list(parser(line)) == []


def test_cost_of_a_run_from_the_price_table():
    """A run's usage adds up many requests, so it is priced without the long-prompt rates."""
    events = CodexHarness().parser()(
        '{"type":"turn.completed","usage":{"input_tokens":24763,"cached_input_tokens":24192,'
        '"cache_write_input_tokens":256,"output_tokens":122}}'
    )
    assert list(events) == [Usage(315, 122, 24192, 256), Result()]
    assert summed_cost("gpt-6.2-sol", 315, 122, 24192, 256) == pytest.approx(
        (315 * 2 + 122 * 10 + 24192 * 0.10 + 256 * 2.5) / 1e6
    )
    assert summed_cost("gpt-6.2-sol", 300_000, 0) == pytest.approx(0.6)
    assert request_cost("gpt-6.2-sol", 300_000, 1_000) == pytest.approx(1.2 + 0.015)
    assert prices_for("gpt-5.5-2026-04-23") is PRICES["gpt-5.5"]
