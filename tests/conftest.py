"""Shared pytest fixtures and helpers."""

import asyncio
import json
import os
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn

from etal.sandbox.subprocess import SubprocessSandbox

FAKE_DOCKER = Path(__file__).with_name("fake_docker.py")


@pytest.fixture
def anyio_backend():
    """Run `@pytest.mark.anyio` tests on asyncio only."""
    return "asyncio"


@pytest.fixture
async def sandbox(tmp_path):
    """A running subprocess sandbox. Its time limit also ends a test that would otherwise hang."""
    sandbox = SubprocessSandbox(interrupt_grace=0.05)
    await sandbox.start(tmp_path / "workspace", {}, time_limit=5)
    yield sandbox
    await sandbox.stop()


@pytest.fixture
def fake_docker(tmp_path, monkeypatch):
    """Puts a fake `docker` first on PATH (see `fake_docker.py`). `calls()` gives the argument
    lists of its invocations so far, `state` is the directory of the files that steer it."""
    state, bin_dir = tmp_path / "fake-docker", tmp_path / "fake-docker-bin"
    state.mkdir()
    bin_dir.mkdir()
    command = shlex.join([sys.executable, str(FAKE_DOCKER)])
    (bin_dir / "docker").write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    (bin_dir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_DIR", str(state))

    def calls() -> list[list[str]]:
        log = state / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return SimpleNamespace(calls=calls, state=state)


class QuickServer(uvicorn.Server):
    """uvicorn's server without the tenth-of-a-second ticks of its main loop and shutdown,
    which would add up over the tests. It is told to exit with `exit.set()`."""

    def __init__(self, config):
        super().__init__(config)
        self.exit = asyncio.Event()

    async def main_loop(self):
        await self.exit.wait()

    async def shutdown(self, sockets=None):
        for server in self.servers:
            server.close()
        for connection in list(self.server_state.connections):
            connection.shutdown()
        async with asyncio.timeout(5):
            for server in self.servers:
                await server.wait_closed()
        await self.lifespan.shutdown()
