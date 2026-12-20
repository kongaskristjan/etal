"""The Claude Code adapter: the unmodified `claude` CLI in headless mode with streamed JSON output.

Each output line is one JSON object. The parser reads three kinds of them:

- any line with a `session_id`; the first is the `system`/`init` line, before the model replies.
- `assistant` messages, the main session's and its sub-agents' alike: one line per content block,
  each repeating the usage of its API response, so usage is kept per message id and priced from
  the list-price table. The CLI writes a line before the response is complete: input and cache
  tokens are final, output tokens are not.
- `result` lines, one per finished turn (a run has more than one when a background sub-agent wakes
  the session up again). Their `model_usage_since_last_result` holds the exact usage and cost of
  the turn, sub-agents included; their `modelUsage` and `total_cost_usd` add up the whole session,
  earlier runs included, so they are not this run's.

The run's usage is what the result lines reported plus what was streamed since the last of them.
"""

import json
import operator
from collections.abc import Iterable
from dataclasses import astuple, dataclass

from etal.harness.base import Event, Harness, Parser, Result, SessionStarted, Usage
from etal.harness.pricing import request_cost

# `--safe-mode` starts the CLI without the customisations found in its home and workspace
# (CLAUDE.md, skills, plugins, hooks, MCP servers, auto memory) but with its login, so an agent
# is shaped neither by the human's personal setup nor by what another agent left in a shared home.
COMMON_FLAGS = (
    "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions", "--safe-mode",
)  # fmt: skip


class ClaudeHarness(Harness):
    """Claude Code (`claude -p`). Agents run unattended in a sandbox, so permissions are skipped.

    A session is stored under the CLI's home directory per working directory, so a resume has to
    run with the same home and workspace as the start.
    """

    def __init__(self, executable: str = "claude") -> None:
        self._executable = executable

    def start_command(self, prompt: str, model: str) -> list[str]:
        return [self._executable, "-p", "--model", model, *COMMON_FLAGS, "--", prompt]

    def resume_command(self, session_id: str, message: str, model: str) -> list[str]:
        return [
            self._executable, "-p", "--resume", session_id, "--model", model, *COMMON_FLAGS,
            "--", message,
        ]  # fmt: skip

    def parser(self) -> Parser:
        return ClaudeParser()


@dataclass(frozen=True)
class _Tally:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cost: float = 0.0

    def __add__(self, other: "_Tally") -> "_Tally":
        return _Tally(*map(operator.add, astuple(self), astuple(other)))

    def __sub__(self, other: "_Tally") -> "_Tally":
        return _Tally(*map(operator.sub, astuple(self), astuple(other)))


class ClaudeParser:
    """Parses the output of one run; callable as a `Parser`."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._messages: dict[str, _Tally] = {}  # message id -> its usage as last streamed
        self._reported = _Tally()  # what the result lines reported
        self._streamed_at_result = _Tally()  # the streamed total at the last result line

    def __call__(self, line: str) -> Iterable[Event]:
        try:
            data = json.loads(line)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        events: list[Event] = []
        session_id = data.get("session_id")
        if isinstance(session_id, str) and session_id != self._session_id:
            self._session_id = session_id
            events.append(SessionStarted(session_id))
        match data.get("type"):
            case "assistant":
                if self._assistant(data.get("message") or {}):
                    events.append(self._usage())
            case "result":
                self._result(data)
                events += [self._usage(), Result(_error(data))]
        return events

    def _assistant(self, message: dict) -> bool:
        """Record a message's usage; whether it changed."""
        message_id, usage = message.get("id"), message.get("usage")
        if not message_id or not isinstance(usage, dict):
            return False
        tally = _message_tally(message.get("model", ""), usage)
        if self._messages.get(message_id) == tally:
            return False
        self._messages[message_id] = tally
        return True

    def _result(self, data: dict) -> None:
        streamed = self._streamed()
        since_last = data.get("model_usage_since_last_result")
        if isinstance(since_last, dict):
            self._reported += sum(map(_model_usage_tally, since_last.values()), _Tally())
        else:
            self._reported += streamed - self._streamed_at_result
        self._streamed_at_result = streamed

    def _streamed(self) -> _Tally:
        return sum(self._messages.values(), _Tally())

    def _usage(self) -> Usage:
        t = self._reported + self._streamed() - self._streamed_at_result
        return Usage(t.input, t.output, t.cache_read, t.cache_write, t.cost)


def _message_tally(model: str, usage: dict) -> _Tally:
    tokens = (
        usage.get("input_tokens") or 0,
        usage.get("output_tokens") or 0,
        usage.get("cache_read_input_tokens") or 0,
        usage.get("cache_creation_input_tokens") or 0,
    )
    if not any(tokens):  # eg. the CLI's own error messages
        return _Tally()
    write_1h = (usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens") or 0
    return _Tally(*tokens, request_cost(model, *tokens, cache_write_1h_tokens=write_1h))


def _model_usage_tally(usage: dict) -> _Tally:
    return _Tally(
        usage.get("inputTokens") or 0,
        usage.get("outputTokens") or 0,
        usage.get("cacheReadInputTokens") or 0,
        usage.get("cacheCreationInputTokens") or 0,
        usage.get("costUSD") or 0.0,
    )


def _error(result: dict) -> str | None:
    """The error text of a result line, None if the turn succeeded."""
    if not result.get("is_error") and result.get("subtype", "success") == "success":
        return None
    for text in (result.get("result"), "; ".join(map(str, result.get("errors") or ()))):
        if isinstance(text, str) and text.strip():
            return text.strip()
    return str(result.get("subtype") or "error")
