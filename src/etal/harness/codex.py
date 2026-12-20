"""The Codex adapter: the unmodified OpenAI `codex` CLI in non-interactive mode, with JSON events.

Written from the source and documentation of Codex CLI rust-v0.179.0 (2026-12-17), not checked
against the real CLI yet (`make check-codex` does that):

- codex-rs/exec/src/exec_events.rs: the JSONL event types.
- codex-rs/exec/src/event_processor_with_jsonl_output.rs: when each event is written.
- codex-rs/exec/src/cli.rs, codex-rs/utils/cli/src/shared_options.rs: the flags.
- https://learn.chatgpt.com/docs/non-interactive-mode, .../docs/cli/reference, .../docs/auth
  (developers.openai.com/codex/* redirects there).

Each stdout line is one JSON event; stderr (merged into the same output by the sandbox) carries
progress text, which is ignored. The parser reads:

- `thread.started`: the thread id, which `codex exec resume` takes. Also written on a resume.
- `turn.completed`: the usage of the turn. It is the only usage in the stream, so a run's usage is
  known only when it ends. `input_tokens` includes the cached input and the cache writes,
  `output_tokens` includes the reasoning tokens.
- `turn.failed`: the run's error. A failed turn reports no usage.

An interrupted run writes neither (the CLI ends an interrupted turn silently), so its usage is not
seen. The CLI counts usage from the thread's running total, which a resume restores from the stored
session, so the first turn of a resumed run reports the earlier runs' usage as well. The harness
remembers what it has already reported per thread and reports only the rest: on a resume after an
interruption that is the interrupted run's usage plus the new turn's.

Sub-agents run as threads of their own, whose usage the stream does not show.
"""

import json
from collections.abc import Iterable
from dataclasses import astuple, dataclass

from etal.harness import codex_transcript
from etal.harness.base import Event, Harness, Parser, Result, SessionStarted, Usage
from etal.harness.transcript import Entry

# Agents run unattended in a sandbox of their own: no approval prompts, no Codex sandbox, and a
# workspace that is not a git repository.
COMMON_FLAGS = ("--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check")


@dataclass(frozen=True)
class _Tokens:
    input: int = 0  # without the cached input and the cache writes
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0

    def __add__(self, other: "_Tokens") -> "_Tokens":
        return _Tokens(*(a + b for a, b in zip(astuple(self), astuple(other), strict=True)))

    def minus(self, other: "_Tokens") -> "_Tokens":
        """What is left after `other`, never below zero."""
        return _Tokens(*(max(a - b, 0) for a, b in zip(astuple(self), astuple(other), strict=True)))


class CodexHarness(Harness):
    """Codex CLI (`codex exec`). Its sessions ("threads") live under `$CODEX_HOME/sessions`
    (default `~/.codex`), next to the login in `auth.json`; `CODEX_API_KEY` in the environment
    takes precedence over the login. A resume needs the same home as the start.

    One instance serves every run of a swarm: it remembers the usage reported per thread.
    """

    def __init__(self, executable: str = "codex") -> None:
        self._executable = executable
        self._reported: dict[str, _Tokens] = {}

    def start_command(self, prompt: str, model: str) -> list[str]:
        return [self._executable, "exec", "--model", model, *COMMON_FLAGS, "--", prompt]

    def resume_command(self, session_id: str, message: str, model: str) -> list[str]:
        return [
            self._executable, "exec", "--model", model, *COMMON_FLAGS, "resume", session_id,
            "--", message,
        ]  # fmt: skip

    def parser(self) -> Parser:
        return CodexParser(self._reported)

    def transcribe(self, line: str) -> list[Entry]:
        return codex_transcript.transcribe(line)


class CodexParser:
    """Parses the output of one run; callable as a `Parser`. `reported` is shared by the runs of
    one harness: per thread id, the tokens reported so far."""

    def __init__(self, reported: dict[str, _Tokens]) -> None:
        self._reported = reported
        self._thread_id: str | None = None
        self._run = _Tokens()
        self._first_turn = True

    def __call__(self, line: str) -> Iterable[Event]:
        try:
            data = json.loads(line)
        except ValueError:
            return []
        if not isinstance(data, dict):
            return []
        match data.get("type"):
            case "thread.started" if isinstance(data.get("thread_id"), str):
                self._thread_id = data["thread_id"]
                return [SessionStarted(self._thread_id)]
            case "turn.completed":
                self._turn_completed(_tokens(data.get("usage") or {}))
                return [self._usage(), Result()]
            case "turn.failed":
                error = (data.get("error") or {}).get("message")
                return [Result(str(error or "turn failed"))]
        return []

    def _turn_completed(self, turn: _Tokens) -> None:
        before = self._reported.get(self._thread_id or "", _Tokens())
        if self._first_turn and self._thread_id in self._reported:
            turn = turn.minus(before)
        self._first_turn = False
        self._run = self._run + turn
        if self._thread_id:
            self._reported[self._thread_id] = before + turn

    def _usage(self) -> Usage:
        run = self._run
        return Usage(run.input, run.output, run.cache_read, run.cache_write)


def _tokens(usage: dict) -> _Tokens:
    def count(key: str) -> int:
        value = usage.get(key)
        return value if isinstance(value, int) else 0

    cache_read, cache_write = count("cached_input_tokens"), count("cache_write_input_tokens")
    return _Tokens(
        max(count("input_tokens") - cache_read - cache_write, 0),
        count("output_tokens"),
        cache_read,
        cache_write,
    )
