"""The subprocess sandbox: commands are plain local processes. For development and tests.

It isolates nothing. It gives commands the workspace as working directory and a small environment,
and it can kill everything that was started in it.
"""

import asyncio
import contextlib
import io
import logging
import os
import signal
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from pathlib import Path

from etal.sandbox.base import Process, Sandbox

logger = logging.getLogger(__name__)

INHERITED_VARIABLES = ("PATH", "HOME", "LANG")
MARKER_VARIABLE = "ETAL_SANDBOX_ID"
SWEEP_INTERVAL = 0.01
SWEEP_ROUNDS = 300
_GONE = (ProcessLookupError, PermissionError)


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class SubprocessProcess(Process):
    """A local process that leads its own session and process group."""

    def __init__(
        self, process: asyncio.subprocess.Process, output: io.FileIO, interrupt_grace: float
    ) -> None:
        self._process = process
        self._output = output  # non-blocking read end of the command's stdout and stderr pipe
        self._interrupt_grace = interrupt_grace
        self._group_killed = False

    async def lines(self) -> AsyncIterator[str]:
        rest = b""
        async for chunk in self._chunks():
            *complete, rest = (rest + chunk).split(b"\n")
            for line in complete:
                yield line.decode(errors="replace")
        if rest:
            yield rest.decode(errors="replace")

    async def _chunks(self) -> AsyncIterator[bytes]:
        """Yield output until end of file, or until the command has exited and the pipe is drained.

        End of file may not come with the exit: a background process the command left behind
        holds the pipe open. Whatever the command itself wrote is in the pipe once it has exited,
        so one more drain after the exit gets all of it.
        """
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        exited = asyncio.ensure_future(self._process.wait())
        exited.add_done_callback(lambda _: wake.set())
        try:
            while True:
                # Watch the pipe only while waiting: an unread pipe would wake the loop endlessly.
                loop.add_reader(self._output, wake.set)
                try:
                    await wake.wait()
                finally:
                    loop.remove_reader(self._output)
                wake.clear()
                last_drain = exited.done()
                while chunk := self._output.read(1 << 16):
                    yield chunk
                if chunk == b"" or last_drain:  # b"" is end of file, None an empty pipe
                    return
        finally:
            exited.cancel()
            self._output.close()

    async def wait(self) -> int:
        return await self._process.wait()

    async def interrupt(self) -> None:
        if self._process.returncode is not None:
            return
        with contextlib.suppress(*_GONE):
            os.killpg(self._process.pid, signal.SIGTERM)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._interrupt_grace):
                await self._process.wait()
        self.kill_group()
        await self._process.wait()

    def kill_group(self) -> None:
        """Kill the command's process group, which can outlive the command itself."""
        if self._group_killed:
            return
        self._group_killed = True
        # The pid of a reaped command is free again. If it is taken, the group id is not ours.
        if self._process.returncode is not None and _exists(self._process.pid):
            return
        with contextlib.suppress(*_GONE):
            os.killpg(self._process.pid, signal.SIGKILL)


async def spawn[P: SubprocessProcess](
    argv: Sequence[str],
    cwd: Path | None,
    env: Mapping[str, str] | None,
    interrupt_grace: float,
    process_class: Callable[..., P] = SubprocessProcess,
) -> P:
    """Start a local command in its own session, with stdout and stderr merged into one pipe.

    `process_class` is called like `SubprocessProcess` to make the handle.
    """
    read_fd, write_fd = os.pipe()
    os.set_blocking(read_fd, False)
    output = os.fdopen(read_fd, "rb", buffering=0)
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=write_fd,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
    except BaseException:
        output.close()
        raise
    finally:
        os.close(write_fd)
    return process_class(process, output, interrupt_grace)


class SubprocessSandbox(Sandbox):
    """Runs commands locally with a small environment.

    The environment is `INHERITED_VARIABLES` from this process, `path` put in front of `PATH`,
    the variables given to `start`, and a marker variable that identifies the sandbox.
    """

    def __init__(self, path: Sequence[Path] = (), interrupt_grace: float = 5.0) -> None:
        self._path = path
        self._interrupt_grace = interrupt_grace
        self._id = uuid.uuid4().hex
        self._workspace: Path | None = None
        self._env: dict[str, str] = {}
        self._processes: list[SubprocessProcess] = []
        self._timer: asyncio.Task | None = None
        self._running = False

    async def start(
        self, workspace: Path, env: Mapping[str, str], time_limit: float | None
    ) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        self._workspace = workspace
        inherited = {name: os.environ[name] for name in INHERITED_VARIABLES if name in os.environ}
        search_path = [*map(str, self._path), inherited.get("PATH", os.defpath)]
        self._env = {
            **inherited,
            "PATH": os.pathsep.join(search_path),
            **env,
            MARKER_VARIABLE: self._id,
        }
        if time_limit is not None:
            self._timer = asyncio.create_task(self._stop_after(time_limit))
        self._running = True

    async def run(self, argv: Sequence[str]) -> SubprocessProcess:
        self._require_running()
        handle = await spawn(argv, self._workspace, self._env, self._interrupt_grace)
        self._processes.append(handle)
        if not self._running:  # stopped while the command was being started
            handle.kill_group()
            self._require_running()
        return handle

    async def stop(self) -> None:
        if self._timer:
            self._timer.cancel()
        await self._kill_everything()

    def _require_running(self) -> None:
        if not self._running:
            raise RuntimeError("the sandbox is not running")

    async def _stop_after(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        logger.warning("sandbox on %s hit its time limit of %s s", self._workspace, seconds)
        await self._kill_everything()

    async def _kill_everything(self) -> None:
        """Kill the process group of every command, then sweep for processes that left their group.

        A process that started its own session (`setsid`, a daemon) is not in any of the groups,
        but it still carries the marker variable it inherited. The sweep repeats until no live
        process carries it, which also covers processes forked during a sweep.
        """
        self._running = False
        for process in self._processes:
            process.kill_group()
        for _ in range(SWEEP_ROUNDS):
            pids = self._marked_pids()
            if not pids:
                return
            for pid in pids:
                with contextlib.suppress(*_GONE):
                    os.kill(pid, signal.SIGKILL)
            await asyncio.sleep(SWEEP_INTERVAL)
        logger.warning("sandbox on %s: processes %s survived the kill", self._workspace, pids)

    def _marked_pids(self) -> list[int]:
        """Live processes that carry this sandbox's marker. Empty where there is no /proc."""
        marker = f"{MARKER_VARIABLE}={self._id}".encode()
        pids = []
        for entry in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if marker in (entry / "environ").read_bytes().split(b"\0"):
                    pids.append(int(entry.name))
        return pids
