"""Tests for the Claude Code adapter and the price table, on streams recorded from the real CLI."""

import logging
from pathlib import Path

import pytest

from etal.harness.base import Result, SessionStarted, Usage
from etal.harness.claude import ClaudeHarness
from etal.harness.pricing import FALLBACK, PRICES, prices_for, request_cost

FIXTURES = Path(__file__).parent / "fixtures" / "claude"


def parse(name: str) -> list:
    parser = ClaudeHarness().parser()
    lines = (FIXTURES / name).read_text().splitlines()
    return [event for line in lines for event in parser(line)]


def usages(events) -> list[Usage]:
    return [event for event in events if isinstance(event, Usage)]


def test_commands():
    harness = ClaudeHarness()
    flags = [
        "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
        "--safe-mode",
    ]  # fmt: skip
    assert harness.start_command("-go", "claude-haiku-5-5") == [
        "claude", "-p", "--model", "claude-haiku-5-5", *flags, "--", "-go",
    ]  # fmt: skip
    assert harness.resume_command("s1", "report now", "claude-haiku-5-5") == [
        "claude", "-p", "--resume", "s1", "--model", "claude-haiku-5-5", *flags, "--", "report now",
    ]  # fmt: skip


def test_run_with_a_sub_agent():
    """The session id comes first; usage is counted once per API response, the sub-agent's
    included, priced from the table while running and taken from the result lines at the end."""
    events = parse("sub_agent.jsonl")

    assert events[0] == SessionStarted("ffc13824-6a1d-457b-a045-0fa3d6e3d041")
    assert events.count(events[0]) == 1
    *running, before_result, _, final = usages(events)
    assert len(running) == 4  # five responses; the sub-agent's first one spans two lines
    # Streamed output counts are not final; input and cache counts are.
    assert before_result == Usage(12, 33, 80605, 36274, pytest.approx(0.006615))
    assert final == Usage(12, 613, 80605, 36274, 0.006905)
    assert [e for e in events if isinstance(e, Result)] == [Result(), Result()]


def test_interrupted_run_has_the_running_usage_and_no_result():
    events = parse("interrupted.jsonl")

    assert usages(events)[-1] == Usage(6, 41, 63698, 16373, pytest.approx(0.00393268))
    assert not any(isinstance(event, Result) for event in events)


def test_resumed_run_counts_only_its_own_usage():
    """The result line's `total_cost_usd` and `modelUsage` also cover the interrupted run."""
    events = parse("resumed.jsonl")

    assert events[0] == SessionStarted("4c299d01-33c1-4b03-b30c-dfe135e5963a")
    assert usages(events)[-1] == Usage(2, 3, 28823, 1407, 0.00057133)
    assert events[-1] == Result()


def test_error_result():
    events = parse("not_logged_in.jsonl")

    assert events[-2:] == [Usage(cost_usd=0.0), Result("Not logged in · Please run /login")]


def test_lines_that_are_not_events_are_ignored():
    parser = ClaudeHarness().parser()

    for line in ("", "Warning: something", "[1, 2]", '{"type": "assistant"}', "{broken"):
        assert list(parser(line)) == []


def test_prices_ignore_snapshot_and_context_suffixes():
    assert prices_for("claude-opus-5-5[1m]") is PRICES["claude-opus-5-5"]
    assert prices_for("claude-haiku-4-5-20251001") is PRICES["claude-haiku-4-5"]


def test_unknown_model_costs_the_fallback_and_is_logged(caplog):
    with caplog.at_level(logging.WARNING):
        assert request_cost("claude-future-9", 1_000_000, 0) == FALLBACK.input
    assert "claude-future-9" in caplog.text
    assert all(FALLBACK.output >= prices.output for prices in PRICES.values())


def test_cost_of_a_request():
    # Haiku 5.5: a prompt over 100K tokens is billed at the higher rates, 1-hour writes at 2x input.
    assert request_cost("claude-haiku-5-5", 1_000_000, 1_000_000) == pytest.approx(0.5 + 2.5)
    assert request_cost("claude-opus-5-5", 0, 0, 1_000_000, 2_000_000, 1_000_000) == (
        pytest.approx(0.2 + 5 + 8)
    )
