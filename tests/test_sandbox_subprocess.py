"""Tests for the subprocess sandbox."""

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from etal.sandbox.subprocess import MARKER_VARIABLE, SubprocessSandbox

pytestmark = pytest.mark.anyio

# Leaves a `sleep` behind and prints its pid. It either stays in the command's process group
# but without the environment, or keeps the environment but gets a session of its own.
SPAWN = """
import subprocess, sys
own_session = sys.argv[1] == "own-session"
child = subprocess.Popen(
    ["sleep", "30"], env=None if own_session else {}, start_new_session=own_session
)
print(child.pid)
"""


async def output(process) -> list[str]:
    return [line async for line in process.lines()]


def runs(pid: int) -> bool:
    """Whether the process is alive; a killed orphan can stay around as a zombie."""
    ps = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(ps.stdout.strip()) and not ps.stdout.strip().startswith("Z")


async def test_commands_get_the_workspace_and_a_small_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", "/home/someone")
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("CODEX_API_KEY", "sk-codex")
    workspace, tools = tmp_path / "workspace", tmp_path / "tools"
    tools.mkdir()
    (tools / "where-am-i").write_text("#!/bin/sh\npwd\n")
    (tools / "where-am-i").chmod(0o755)

    sandbox = SubprocessSandbox(path=[tools])
    await sandbox.start(workspace, {"ETAL_URL": "http://etal", "ETAL_TOKEN": "token"}, time_limit=5)
    try:
        env = dict(line.split("=", 1) for line in await output(await sandbox.run(["env"])))
        directory = await output(await sandbox.run(["where-am-i"]))
    finally:
        await sandbox.stop()

    assert env.keys() == {"PATH", "HOME", "LANG", "ETAL_URL", "ETAL_TOKEN", MARKER_VARIABLE}
    assert env["PATH"] == f"{tools}{os.pathsep}{os.environ['PATH']}"
    assert (env["HOME"], env["ETAL_TOKEN"]) == ("/home/someone", "token")
    assert directory == [str(workspace.resolve())]


async def test_a_long_line_arrives_whole(sandbox):
    script = "head -c 300000 /dev/zero | tr '\\0' x; echo; echo end"
    process = await sandbox.run(["sh", "-c", script])

    assert await output(process) == ["x" * 300000, "end"]


async def test_interrupt_stops_the_command_and_leaves_the_sandbox_usable(sandbox):
    polite = await sandbox.run(["sleep", "30"])
    await polite.interrupt()
    assert await polite.wait() == -signal.SIGTERM
    assert await output(polite) == []

    stubborn = await sandbox.run(["sh", "-c", "trap '' TERM; echo ready; sleep 30"])
    lines = stubborn.lines()
    assert await anext(lines) == "ready"
    await stubborn.interrupt()
    assert await stubborn.wait() == -signal.SIGKILL
    assert [line async for line in lines] == []

    again = await sandbox.run(["echo", "again"])
    assert await output(again) == ["again"]
    assert await again.wait() == 0


@pytest.mark.parametrize(
    "mode",
    [
        "no-environment",
        pytest.param(
            "own-session",
            marks=pytest.mark.skipif(
                not Path("/proc/self/environ").exists(),
                reason="processes that left their group are only found through /proc",
            ),
        ),
    ],
)
async def test_stop_kills_a_background_grandchild(sandbox, mode):
    process = await sandbox.run([sys.executable, "-c", SPAWN, mode])
    [pid] = map(int, await output(process))  # ends although the grandchild holds the pipe open
    assert await process.wait() == 0
    assert runs(pid)

    await sandbox.stop()

    async with asyncio.timeout(2):
        while runs(pid):
            await asyncio.sleep(0.005)


async def test_time_limit_stops_the_sandbox(tmp_path):
    sandbox = SubprocessSandbox()
    await sandbox.start(tmp_path, {}, time_limit=0.05)
    process = await sandbox.run(["sleep", "5"])

    assert await output(process) == []
    assert await process.wait() == -signal.SIGKILL
    with pytest.raises(RuntimeError):
        await sandbox.run(["true"])
