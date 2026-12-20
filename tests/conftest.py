"""Shared pytest fixtures."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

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
    (bin_dir / "docker").write_text(f'#!/bin/sh\nexec {sys.executable} {FAKE_DOCKER} "$@"\n')
    (bin_dir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_DIR", str(state))

    def calls() -> list[list[str]]:
        log = state / "calls.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    return SimpleNamespace(calls=calls, state=state)
