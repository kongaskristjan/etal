"""Tests for the Codex adapter and the OpenAI prices, on streams constructed from the documented
format (fixtures/codex/constructed/), not recorded from the real CLI."""

from pathlib import Path

import pytest

from etal.harness.base import Result, SessionStarted, Usage
from etal.harness.codex import CodexHarness
from etal.harness.pricing import PRICES, prices_for, request_cost, summed_cost

FIXTURES = Path(__file__).parent / "fixtures" / "codex" / "constructed"
THREAD = SessionStarted("019b3c4e-7a10-7d21-9c3e-5f2a8b6d4e01")
START_USAGE = Usage(315, 122, 24192, 256)


def parse(harness: CodexHarness, name: str) -> list:
    parser = harness.parser()
    return [event for line in (FIXTURES / name).read_text().splitlines() for event in parser(line)]


def test_commands():
    harness = CodexHarness()
    flags = ["--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
    assert harness.start_command("-go", "gpt-6.2-sol") == [
        "codex", "exec", "--model", "gpt-6.2-sol", *flags, "--", "-go",
    ]  # fmt: skip
    assert harness.resume_command("t1", "report now", "gpt-6.2-sol") == [
        "codex", "exec", "--model", "gpt-6.2-sol", *flags, "resume", "t1", "--", "report now",
    ]  # fmt: skip


def test_run_reports_its_thread_then_the_usage_of_its_turn():
    """Usage arrives only with the completed turn; cached input and cache writes are taken out of
    the input tokens, reasoning tokens stay in the output tokens."""
    assert parse(CodexHarness(), "start.jsonl") == [THREAD, START_USAGE, Result()]


def test_resumed_run_counts_only_its_own_usage():
    harness = CodexHarness()
    parse(harness, "start.jsonl")

    assert parse(harness, "resumed.jsonl") == [THREAD, Usage(288, 9, 24704, 128), Result()]


def test_resume_after_an_interruption_counts_the_interrupted_usage():
    """An interrupted run reports nothing, so the thread total of the resume is all new."""
    harness = CodexHarness()
    assert parse(harness, "interrupted.jsonl") == [THREAD]

    assert parse(harness, "resumed.jsonl") == [THREAD, Usage(603, 131, 48896, 384), Result()]


def test_failed_turn_is_an_error_result():
    events = parse(CodexHarness(), "failed.jsonl")

    assert events == [THREAD, Result("You've hit your usage limit. Try again later.")]


def test_lines_that_are_not_events_are_ignored():
    parser = CodexHarness().parser()

    for line in ("", "Reading prompt from stdin...", "[1, 2]", '{"type": "thread.started"}', "{"):
        assert list(parser(line)) == []


def test_cost_of_a_run_from_the_price_table():
    """A run's usage adds up many requests, so it is priced without the long-prompt rates."""
    tokens = (START_USAGE.input_tokens, START_USAGE.output_tokens, 24192, 256)
    assert summed_cost("gpt-6.2-sol", *tokens) == pytest.approx(
        (315 * 2 + 122 * 10 + 24192 * 0.10 + 256 * 2.5) / 1e6
    )
    assert summed_cost("gpt-6.2-sol", 300_000, 0) == pytest.approx(0.6)
    assert request_cost("gpt-6.2-sol", 300_000, 1_000) == pytest.approx(1.2 + 0.015)
    assert prices_for("gpt-5.5-2026-04-23") is PRICES["gpt-5.5"]
