"""The session runner: one run of a harness command in a sandbox, logged and parsed as it goes."""

import asyncio
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from etal.harness.base import Event, Harness, Parser, Result, SessionStarted, Usage
from etal.sandbox.base import Process, Sandbox


@dataclass(frozen=True)
class SessionOutcome:
    """How a run ended. `result` is None if the harness did not finish by itself."""

    exit_code: int
    session_id: str | None
    usage: Usage
    result: Result | None


class Session:
    """A running start or resume command of a harness.

    A background task parses every output line and appends those the harness keeps to the log
    file, whether or not anyone reads the events.
    """

    def __init__(
        self,
        process: Process,
        parser: Parser,
        log_path: Path,
        logs: Callable[[str], bool] = lambda _: True,
    ) -> None:
        self._process = process
        self._events: asyncio.Queue[Event | None] = asyncio.Queue()
        self._pump = asyncio.create_task(self._run(parser, log_path, logs))

    @classmethod
    async def start(
        cls, sandbox: Sandbox, harness: Harness, command: Sequence[str], log_path: Path
    ) -> "Session":
        """Run `command`, one of `harness`'s start or resume commands, in `sandbox`."""
        return cls(await sandbox.run(command), harness.parser(), log_path, harness.logs)

    async def events(self) -> AsyncIterator[Event]:
        """Yield the parsed events as they arrive, until the output ends. For one consumer."""
        while (event := await self._events.get()) is not None:
            yield event
        self._events.put_nowait(None)

    async def interrupt(self) -> None:
        """Stop the harness process if it still runs. The session can be resumed afterwards."""
        await self._process.interrupt()

    async def wait(self) -> SessionOutcome:
        """Wait for the run to end. Raises if the log could not be written or the parser failed."""
        return await asyncio.shield(self._pump)

    async def _run(
        self, parser: Parser, log_path: Path, logs: Callable[[str], bool]
    ) -> SessionOutcome:
        session_id, usage, result = None, Usage(), None
        log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with log_path.open("a", buffering=1, encoding="utf-8") as log:
                async for line in self._process.lines():
                    if logs(line):
                        log.write(line + "\n")
                    for event in parser(line):
                        match event:
                            case SessionStarted():
                                session_id = event.session_id
                            case Usage():
                                usage = event
                            case Result():
                                result = event
                        self._events.put_nowait(event)
            return SessionOutcome(await self._process.wait(), session_id, usage, result)
        except Exception:
            await self._process.interrupt()
            raise
        finally:
            self._events.put_nowait(None)
