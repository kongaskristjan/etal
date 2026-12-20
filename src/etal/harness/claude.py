"""The Claude Code adapter: the unmodified `claude` CLI in headless mode with streamed JSON output.

Each output line is one JSON object. The parser reads these kinds of them:

- any line with a `session_id`; the first is the `system`/`init` line, before the model replies.
- `stream_event` lines (`--include-partial-messages`): the API's streaming events of the main
  session's responses, keyed by `api_message_id`. `message_start` has the input and cache counts,
  `message_delta` the final output count of a response. Sub-agents' responses have none.
- `assistant` lines, the main session's and its sub-agents' alike: one line per content block,
  each repeating the usage of its response as known when the line was written: input and cache
  counts are final, output counts are not. Until its final count is known, a response's output
  is estimated from its content blocks (thinking from its signature), or for the main session's
  thinking from the CLI's `thinking_tokens` lines.
- `result` lines, one per finished turn (a run has more than one when a background sub-agent wakes
  the session up again). Their `model_usage_since_last_result` holds the exact usage and cost of
  the turn, sub-agents included; their `modelUsage` and `total_cost_usd` add up the whole session,
  earlier runs included, so they are not this run's.

Each response is priced from the list-price table. The run's usage is what the result lines
reported plus what was streamed since the last of them.
"""

import json
import operator
from collections.abc import Iterable
from dataclasses import astuple, dataclass

from etal.harness import claude_transcript
from etal.harness.base import Event, Harness, Parser, Result, SessionStarted, Usage
from etal.harness.claude_transcript import result_error
from etal.harness.pricing import request_cost
from etal.harness.transcript import Entry
from etal.settings import ModelRef

# `--safe-mode` starts the CLI without the customisations found in its home and workspace
# (CLAUDE.md, skills, plugins, hooks, MCP servers, auto memory) but with its login, so an agent
# is shaped neither by the human's personal setup nor by what another agent left in a shared home.
COMMON_FLAGS = (
    "--output-format", "stream-json", "--verbose", "--include-partial-messages",
    "--dangerously-skip-permissions", "--safe-mode",
)  # fmt: skip

# The streaming events kept in the session log: the final usage of each response. The others,
# mostly text and argument deltas, are many and repeat what the `assistant` lines hold.
_LOGGED_STREAM_EVENT = '{"type":"stream_event","event":{"type":"message_delta"'

# Estimating a response's output tokens from its content, fitted on recorded Haiku streams:
# arguments and text at 2.5 characters per token, plus a fixed part per tool call; a thinking
# block's signature grows by about 2.8 characters per thinking token from about 1000.
CHARS_PER_TOKEN = 2.5
TOKENS_PER_TOOL_CALL = 50
SIGNATURE_BASE_CHARS = 1000
SIGNATURE_CHARS_PER_TOKEN = 2.8


class ClaudeHarness(Harness):
    """Claude Code (`claude -p`). Agents run unattended in a sandbox, so permissions are skipped.

    A session is stored under the CLI's home directory per working directory, so a resume has to
    run with the same home and workspace as the start.
    """

    def __init__(self, executable: str = "claude") -> None:
        self._executable = executable

    def model_env(self, ref: ModelRef) -> dict[str, str]:
        env = {}
        if ref.subagent_model:
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = ref.subagent_model
        if ref.subagent_effort:
            env["CLAUDE_CODE_SUBAGENT_EFFORT"] = ref.subagent_effort
        return env

    def start_command(self, prompt: str, ref: ModelRef) -> list[str]:
        return [self._executable, "-p", *_model_flags(ref), *COMMON_FLAGS, "--", prompt]

    def resume_command(self, session_id: str, message: str, ref: ModelRef) -> list[str]:
        return [
            self._executable, "-p", "--resume", session_id, *_model_flags(ref), *COMMON_FLAGS,
            "--", message,
        ]  # fmt: skip

    def parser(self) -> Parser:
        return ClaudeParser()

    def logs(self, line: str) -> bool:
        return not line.startswith('{"type":"stream_event"') or line.startswith(
            _LOGGED_STREAM_EVENT
        )

    def transcribe(self, line: str) -> list[Entry]:
        return claude_transcript.transcribe(line)


def _model_flags(ref: ModelRef) -> list[str]:
    flags = ["--model", ref.model]
    if ref.effort:
        flags.extend(["--effort", ref.effort])
    return flags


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


class _Response:
    """What the stream told about one API response so far."""

    def __init__(self) -> None:
        self.model = ""
        self.usage: dict = {}
        self.final = False  # `usage` holds the final output count
        self.written = 0.0  # output estimated from the content blocks seen
        self.signed = 0.0  # thinking estimated from the signatures of its thinking blocks
        self.thinking = 0  # the CLI's own running estimate of the thinking tokens

    def tally(self) -> _Tally:
        output = self.usage.get("output_tokens") or 0
        if not self.final:
            output = max(output, round(self.written + max(self.signed, self.thinking)))
        return _message_tally(self.model, self.usage, output)


class ClaudeParser:
    """Parses the output of one run; callable as a `Parser`."""

    def __init__(self) -> None:
        self._session_id: str | None = None
        self._responses: dict[str, _Response] = {}
        self._tallies: dict[str, _Tally] = {}  # message id -> its usage as last counted
        self._streamed = _Tally()  # the sum of `_tallies`
        self._thinking_in: str | None = None  # the main session's response being generated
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
            case "stream_event":
                if self._stream_event(data):
                    events.append(self._usage())
            case "assistant":
                if self._assistant(data.get("message") or {}):
                    events.append(self._usage())
            case "system" if data.get("subtype") == "thinking_tokens":
                if self._thinking(data.get("estimated_tokens")):
                    events.append(self._usage())
            case "result":
                self._result(data)
                events += [self._usage(), Result(result_error(data))]
        return events

    def _stream_event(self, data: dict) -> bool:
        """The API's own streaming events: the start of a response, with its final input and
        cache counts, and its end, with its final output count."""
        event = data.get("event") or {}
        match event.get("type"):
            case "message_start":
                message = event.get("message") or {}
                if not data.get("parent_tool_use_id"):
                    self._thinking_in = message.get("id")
                message_id = message.get("id")
                response = self._update(message_id, message.get("model"), message.get("usage"))
            case "message_delta":
                message_id = data.get("api_message_id")
                response = self._update(message_id, None, event.get("usage"), final=True)
            case _:
                return False
        return response is not None and self._count(message_id)

    def _assistant(self, message: dict) -> bool:
        """One content block of a response, with the response's usage as known when it was
        written: input and cache counts are final, the output count is not."""
        message_id = message.get("id")
        response = self._update(message_id, message.get("model"), message.get("usage"))
        if response is None:
            return False
        for block in message.get("content") or ():
            if isinstance(block, dict):
                written, signed = _estimate(block)
                response.written += written
                response.signed += signed
        return self._count(message_id)

    def _thinking(self, estimate: object) -> bool:
        """The CLI's running estimate of the thinking tokens of the main session's response."""
        if not isinstance(estimate, int) or self._thinking_in not in self._responses:
            return False
        self._responses[self._thinking_in].thinking = estimate
        return self._count(self._thinking_in)

    def _update(
        self, message_id: object, model: object, usage: object, *, final: bool = False
    ) -> "_Response | None":
        """Record a response's usage; None if the line does not carry one."""
        if not isinstance(message_id, str) or not isinstance(usage, dict):
            return None
        response = self._responses.setdefault(message_id, _Response())
        if isinstance(model, str) and model:
            response.model = model
        if not response.final:
            # The final usage lacks the split of the cache writes; keep it from the start.
            response.usage = {**response.usage, **usage}
            response.final = final
        return response

    def _count(self, message_id: str) -> bool:
        """Bring the streamed total up to date with a response; whether it changed."""
        before = self._tallies.get(message_id, _Tally())
        now = self._responses[message_id].tally()
        self._tallies[message_id] = now
        self._streamed += now - before
        return now != before

    def _result(self, data: dict) -> None:
        since_last = data.get("model_usage_since_last_result")
        if isinstance(since_last, dict):
            self._reported += sum(map(_model_usage_tally, since_last.values()), _Tally())
        else:
            self._reported += self._streamed - self._streamed_at_result
        self._streamed_at_result = self._streamed

    def _usage(self) -> Usage:
        t = self._reported + self._streamed - self._streamed_at_result
        return Usage(t.input, t.output, t.cache_read, t.cache_write, t.cost)


def _estimate(block: dict) -> tuple[float, float]:
    """The output tokens of a content block, estimated from its text: what it wrote, and what
    it thought (only the signature of a thinking block is streamed, not its text)."""
    match block.get("type"):
        case "text":
            return len(str(block.get("text") or "")) / CHARS_PER_TOKEN, 0.0
        case "tool_use":
            arguments = json.dumps(block.get("input"), ensure_ascii=False)
            return len(arguments) / CHARS_PER_TOKEN + TOKENS_PER_TOOL_CALL, 0.0
        case "thinking":
            text = len(str(block.get("thinking") or "")) / CHARS_PER_TOKEN
            signature = len(str(block.get("signature") or "")) - SIGNATURE_BASE_CHARS
            return 0.0, max(text, signature / SIGNATURE_CHARS_PER_TOKEN, 0.0)
    return 0.0, 0.0


_USAGE_KEYS = (
    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
)  # fmt: skip


def _message_tally(model: str, usage: dict, output: int) -> _Tally:
    tokens = (
        usage.get("input_tokens") or 0,
        output,
        usage.get("cache_read_input_tokens") or 0,
        usage.get("cache_creation_input_tokens") or 0,
    )
    if not any(usage.get(key) for key in _USAGE_KEYS):  # eg. the CLI's own error messages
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
