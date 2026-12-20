"""Tests for the Docker sandbox against a fake `docker` executable: the exact command lines, and
the scripts that run and signal a command, which the fake executes locally."""

import asyncio
import os
import subprocess

import pytest

from etal.sandbox.docker import (
    RUN_SCRIPT,
    SIGNAL_SCRIPT,
    DockerError,
    DockerSandbox,
    ensure_network,
    remove_stale_containers,
)

pytestmark = pytest.mark.anyio


def runs(pid: int) -> bool:
    ps = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return bool(ps.stdout.strip()) and not ps.stdout.strip().startswith("Z")


async def output(process) -> list[str]:
    return [line async for line in process.lines()]


@pytest.fixture
async def sandbox(tmp_path, fake_docker):
    clients = {}
    sandbox = DockerSandbox(
        "image",
        "/data",
        volumes=["/data/kit:/opt/etal/kit:ro"],
        env={"HOME": "/home/agent", "SHARED": "backend"},
        gpus=True,
        clients=clients,
        interrupt_grace=2,
    )
    sandbox.clients = clients
    sandbox.workspace = tmp_path / "agents" / "ab12cd" / "workspace"
    await sandbox.start(sandbox.workspace, {"ETAL_TOKEN": "token", "SHARED": "caller"}, 90.5)
    yield sandbox
    await sandbox.stop()


async def test_start_runs_a_container_that_ends_at_the_time_limit(sandbox, fake_docker):
    workspace = str(sandbox.workspace)
    [run, inspect] = fake_docker.calls()
    name = run[run.index("--name") + 1]

    assert run == [
        "run", "--detach", "--rm", "--init",
        "--name", name,
        "--label", "etal.instance=/data",
        "--label", f"etal.workspace={workspace}",
        "--network", "etal",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--shm-size", "8g",
        "--gpus", "all",
        "--workdir", workspace,
        "--volume", f"{workspace}:{workspace}",
        "--volume", "/data/kit:/opt/etal/kit:ro",
        "--env", "HOME=/home/agent",
        "--env", "SHARED=caller",
        "--env", "ETAL_TOKEN=token",
        "image", "sleep", "91",
    ]  # fmt: skip
    assert name.startswith("etal-")
    assert inspect[0] == "inspect" and inspect[-1] == name
    assert sandbox.clients == {"127.0.0.1": workspace}


async def test_a_container_without_a_time_limit_sleeps_forever(tmp_path, fake_docker):
    sandbox = DockerSandbox("image", "/data")
    await sandbox.start(tmp_path, {}, None)
    assert fake_docker.calls()[0][-3:] == ["image", "sleep", "infinity"]
    await sandbox.stop()


async def test_run_executes_in_the_container_and_stop_removes_it(sandbox, fake_docker):
    name = fake_docker.calls()[0][5]
    process = await sandbox.run(["sh", "-c", "pwd; echo $ETAL_TOKEN >&2; exit 3"])
    lines = await output(process)
    await sandbox.stop()

    assert lines == [str(sandbox.workspace), "token"]
    assert await process.wait() == 3
    [_, _, exec_, rm] = fake_docker.calls()
    assert exec_ == [
        "exec", "--workdir", str(sandbox.workspace), name,
        "setsid", "--wait", "sh", "-c", RUN_SCRIPT, f"/tmp/{name}-0.pid",
        "sh", "-c", "pwd; echo $ETAL_TOKEN >&2; exit 3",
    ]  # fmt: skip
    assert rm == ["rm", "--force", name]
    assert sandbox.clients == {}
    with pytest.raises(RuntimeError):
        await sandbox.run(["true"])


async def test_interrupt_stops_the_process_tree_in_the_container(sandbox, fake_docker):
    name = fake_docker.calls()[0][5]
    process = await sandbox.run(["sh", "-c", "sleep 30 & echo $!; sleep 30"])
    lines = process.lines()
    child = int(await anext(lines))
    assert runs(child)

    async with asyncio.timeout(5):
        await process.interrupt()
        rest = [line async for line in lines]  # the output ends
        assert await process.wait() != 0

    assert not runs(child)
    assert len(rest) <= 1  # `setsid` may say that its child was killed
    signal = ["exec", name, "sh", "-c", SIGNAL_SCRIPT, f"/tmp/{name}-0.pid", "TERM"]
    assert fake_docker.calls()[-1] == signal


async def test_interrupt_kills_what_ignores_the_termination(sandbox, fake_docker):
    process = await sandbox.run(["sh", "-c", "trap '' TERM; echo ready; sleep 30"])
    lines = process.lines()
    assert await anext(lines) == "ready"
    process._interrupt_grace = 0.2

    async with asyncio.timeout(5):
        await process.interrupt()
        await process.wait()

    assert [call[-1] for call in fake_docker.calls()[-2:]] == ["TERM", "KILL"]


async def test_a_failing_docker_command_raises_its_message(tmp_path, fake_docker):
    (fake_docker.state / "fail-run").touch()
    sandbox = DockerSandbox("missing", "/data")
    with pytest.raises(DockerError, match="docker run failed: Unable to find image"):
        await sandbox.start(tmp_path / "workspace", {}, 60)
    await sandbox.stop()


async def test_stale_containers_of_the_instance_are_removed(fake_docker):
    await remove_stale_containers("/data")
    assert fake_docker.calls() == [
        ["ps", "--all", "--quiet", "--filter", "label=etal.instance=/data"]
    ]

    (fake_docker.state / "stale").write_text("0a1b\n2c3d\n")
    await remove_stale_containers("/data")
    assert fake_docker.calls()[-1] == ["rm", "--force", "0a1b", "2c3d"]


async def test_network_is_created_once_and_must_be_internal(fake_docker):
    assert await ensure_network() == "127.0.0.1"
    assert await ensure_network() == "127.0.0.1"
    inspect = ["network", "inspect", "--format", "{{.Internal}} {{(index .IPAM.Config 0).Gateway}}"]
    assert fake_docker.calls() == [
        [*inspect, "etal"],
        ["network", "create", "--internal",
         "--opt", "com.docker.network.bridge.enable_icc=false", "etal"],
        [*inspect, "etal"],
        [*inspect, "etal"],
    ]  # fmt: skip

    (fake_docker.state / "network").write_text("false 172.18.0.1")
    with pytest.raises(DockerError, match="not an internal network"):
        await ensure_network()
