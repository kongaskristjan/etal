"""Tests for the Claude Code adapter and the price table, on streams recorded from the real CLI."""

import logging
from pathlib import Path

import pytest

from etal.harness.base import Result, SessionStarted, Usage
from etal.harness.claude import ClaudeHarness
from etal.harness.pricing import FALLBACK, PRICES, prices_for, request_cost
from etal.settings import ModelRef

FIXTURES = Path(__file__).parent / "fixtures" / "claude"


def lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text().splitlines()


def parse(name: str, stop: int | None = None) -> list:
    """The events of a recorded stream, cut before line `stop` as when the run is interrupted."""
    parser = ClaudeHarness().parser()
    return [event for line in lines(name)[:stop] for event in parser(line)]


def usages(events) -> list[Usage]:
    return [event for event in events if isinstance(event, Usage)]


def test_commands():
    harness = ClaudeHarness()
    ref = ModelRef("claude", "claude-haiku-5-5")
    assert harness.model_env(ref) == {}
    flags = [
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--dangerously-skip-permissions", "--safe-mode",
    ]  # fmt: skip
    assert harness.start_command("-go", ref) == [
        "claude", "-p", "--model", "claude-haiku-5-5", *flags, "--", "-go",
    ]  # fmt: skip
    assert harness.resume_command("s1", "report now", ref) == [
        "claude", "-p", "--resume", "s1", "--model", "claude-haiku-5-5", *flags, "--", "report now",
    ]  # fmt: skip


def test_parent_and_subagent_settings_are_independent():
    harness = ClaudeHarness()
    ref = ModelRef("claude", "opus", effort="max", subagent_model="haiku", subagent_effort="low")
    assert harness.model_env(ref) == {
        "CLAUDE_CODE_SUBAGENT_MODEL": "haiku",
        "CLAUDE_CODE_SUBAGENT_EFFORT": "low",
    }
    for cmd in (harness.start_command("go", ref), harness.resume_command("s1", "finish", ref)):
        assert cmd[cmd.index("--effort") + 1] == "max"
        assert cmd[cmd.index("--model") + 1] == "opus"


def close_to(final: Usage, cost: float, output: float):
    """Matches a running total whose cost and output tokens are within the relative tolerances
    of `final`'s, and whose input and cache counts equal it."""
    return Usage(
        final.input_tokens,
        pytest.approx(final.output_tokens, rel=output),
        final.cache_read_tokens,
        final.cache_write_tokens,
        pytest.approx(final.cost_usd, rel=cost),
    )


def test_running_total_is_close_to_the_result_and_replaced_by_it():
    """A main session that thinks and a sub-agent that thinks: the main session's responses are
    counted from the API's streaming events, the sub-agent's estimated from their content."""
    events = parse("partial_sub_agent.jsonl")

    assert events[0] == SessionStarted("241470b9-47a0-40a9-b88a-c4349f517be4")
    assert events.count(events[0]) == 1
    *_, before_result, final, after_wake_up = usages(events)
    assert final == after_wake_up == Usage(12, 4241, 73738, 15008, pytest.approx(0.005360955))
    assert before_result == close_to(final, cost=0.05, output=0.1)
    assert before_result.output_tokens > 3000  # the stream's assistant lines say 27
    assert [e for e in events if isinstance(e, Result)] == [Result(), Result()]


def test_main_session_responses_are_counted_exactly():
    """Six responses of the main session, each with its final usage in a `message_delta`."""
    cache = [(14923, 4586), (19509, 105), (19614, 105), (19719, 105), (19824, 105), (19929, 105)]
    cost = sum(request_cost("claude-haiku-5-5", 2, 75, r, w, w) for r, w in cache)

    assert usages(parse("partial_interrupted.jsonl"))[-1] == Usage(
        12, 450, 113518, 5111, pytest.approx(cost)
    )


def test_interrupted_run_has_the_running_usage_and_no_result():
    """Cut while the sub-agent is at work, after two responses of the main session (1747 and 233
    output tokens) and one of the sub-agent's, whose thinking and tool call are estimated."""
    recorded = lines("partial_sub_agent.jsonl")
    stop = next(i for i, line in enumerate(recorded) if "task_progress" in line)
    events = parse("partial_sub_agent.jsonl", stop)

    assert not any(isinstance(event, Result) for event in events)
    assert usages(events)[-1].output_tokens > 1747 + 233 + 900  # the sub-agent's line says 2


def test_run_without_streaming_events_estimates_from_content():
    """Recorded without `--include-partial-messages`: every response is estimated."""
    *_, before_result, _, final = usages(parse("sub_agent.jsonl"))

    assert final == Usage(12, 613, 80605, 36274, 0.006905)
    assert before_result == close_to(final, cost=0.05, output=0.25)
    assert usages(parse("interrupted.jsonl"))[-1].output_tokens > 200  # the stream says 41


def test_resumed_run_counts_only_its_own_usage():
    """The result line's `total_cost_usd` and `modelUsage` also cover the interrupted run."""
    for name, usage in (
        ("resumed.jsonl", Usage(2, 3, 28823, 1407, 0.00057133)),
        ("partial_resumed.jsonl", Usage(2, 3, 20034, 192, 0.00024044)),
    ):
        events = parse(name)
        assert usages(events)[-1] == usage
        assert events[-1] == Result()
    assert parse("partial_resumed.jsonl")[0] == SessionStarted(
        "32ddb08b-7d3c-4061-8524-9d59990ce618"
    )


def test_only_the_final_usage_of_the_streaming_events_is_logged():
    harness = ClaudeHarness()
    recorded = lines("partial_sub_agent.jsonl")
    logged = [line for line in recorded if harness.logs(line)]
    stream_events = [line for line in logged if '"stream_event"' in line[:30]]

    assert len(recorded) > 5 * len(logged)
    assert len(stream_events) == 3 and all("message_delta" in line for line in stream_events)
    parser = harness.parser()
    assert (
        usages([e for line in logged for e in parser(line)])[-1]
        == usages(parse("partial_sub_agent.jsonl"))[-1]
    )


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
