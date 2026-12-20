"""The harness interface: how to start, resume and read a session of a coding-agent CLI."""

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from etal.harness import transcript
from etal.harness.transcript import Entry
from etal.settings import ModelRef


@dataclass(frozen=True)
class SessionStarted:
    """The harness's own id of the session, which is what resuming it takes."""

    session_id: str


@dataclass(frozen=True)
class Usage:
    """Token usage of one run (one start or resume command) so far: a running total, not a delta.

    `input_tokens` excludes the cached ones. `cost_usd` is the list-price cost in dollars, if known.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None


@dataclass(frozen=True)
class Result:
    """The harness finished the run by itself; `error` is its message if it reports a failure."""

    error: str | None = None


Event = SessionStarted | Usage | Result

# Turns one output line into the events it carries; none for a line that is not an event.
Parser = Callable[[str], Iterable[Event]]


class Harness(ABC):
    """A coding-agent CLI. Commands are argument lists to run in the agent's sandbox."""

    @abstractmethod
    def start_command(self, prompt: str, ref: ModelRef) -> list[str]:
        """The command that starts a new session with `prompt`."""

    @abstractmethod
    def resume_command(self, session_id: str, message: str, ref: ModelRef) -> list[str]:
        """The command that continues the session `session_id` with a new user `message`."""

    def model_env(self, ref: ModelRef) -> dict[str, str]:
        """Model options applied to every command in this session's sandbox."""
        return {}

    @abstractmethod
    def parser(self) -> Parser:
        """A parser for the output of one run. It may keep state, so every run gets a new one."""

    def logs(self, line: str) -> bool:
        """Whether an output line goes into the session log. Every line is parsed either way."""
        return True

    def transcribe(self, line: str) -> list[Entry]:
        """What one output line adds to the human-readable transcript of a session.

        Must depend on this line alone, so that any part of a log can be shown. A harness
        without a translation of its own shows its lines as they are.
        """
        return transcript.raw(line)
