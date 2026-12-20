"""The sandbox interface: where the orchestrator runs commands on one agent's workspace."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path


class Process(ABC):
    """A command running in a sandbox."""

    @abstractmethod
    def lines(self) -> AsyncIterator[str]:
        """Yield the output (stdout and stderr merged) line by line until the command has exited.

        It has to be consumed, once: a command blocks when its unread output piles up.
        """

    @abstractmethod
    async def wait(self) -> int:
        """Wait for the command to exit and return its exit status; 0 is success."""

    @abstractmethod
    async def interrupt(self) -> None:
        """Stop the command if it still runs: ask it to terminate, then kill it.

        The sandbox stays usable, and what the command left running in the background may survive.
        """


class Sandbox(ABC):
    """One agent's sandbox. The constructor takes what configures the backend, `start` the rest."""

    @abstractmethod
    async def start(
        self, workspace: Path, env: Mapping[str, str], time_limit: float | None
    ) -> None:
        """Bring the sandbox up on `workspace` with `env` as additional environment variables.

        `time_limit` (seconds) is the safety net: when it passes, the sandbox stops by itself.
        None is no limit.
        """

    @abstractmethod
    async def run(self, argv: Sequence[str]) -> Process:
        """Start a command with the workspace as its working directory."""

    @abstractmethod
    async def stop(self) -> None:
        """Kill everything that still runs in the sandbox. The workspace stays. Idempotent."""
