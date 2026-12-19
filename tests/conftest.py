"""Shared pytest fixtures."""

import pytest

from etal.sandbox.subprocess import SubprocessSandbox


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
