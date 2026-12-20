"""Tests for the VRAM pool, the lease endpoint and the sandbox GPU helper."""

import asyncio
import os
import socket
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI, Header

import etal.agentkit.gpu as helper
from etal.orchestrator.gpu import (
    GpuError,
    GpuPool,
    detect_gpus,
    gpu_router,
    parse_nvidia_smi,
)

pytestmark = pytest.mark.anyio


def start(pool, agent_id, mb, limit_mb=10_000):
    return asyncio.create_task(pool.acquire(agent_id, mb, limit_mb))


async def test_first_fit_over_devices_and_snapshot():
    pool = GpuPool([1000, 2000])
    a = await pool.acquire("a", 800, 10_000)
    b = await pool.acquire("b", 500, 10_000)
    c = await pool.acquire("c", 1500, 10_000)
    assert (a.device, b.device, c.device) == (0, 1, 1)
    snapshot = pool.snapshot()
    assert [d["used_mb"] for d in snapshot["devices"]] == [800, 2000]
    assert [lease["agent_id"] for lease in snapshot["devices"][1]["leases"]] == ["b", "c"]
    assert snapshot["queue"] == []


async def test_queue_is_strict_fifo_and_release_wakes_it():
    pool = GpuPool([1000])
    a = await pool.acquire("a", 600, 10_000)
    big, small = start(pool, "b", 600), start(pool, "c", 100)
    await asyncio.sleep(0)
    assert not small.done(), "a small request must not overtake the queued big one"
    assert [w["agent_id"] for w in pool.snapshot()["queue"]] == ["b", "c"]
    pool.release(a)
    assert ((await big).device, (await small).device) == (0, 0)
    assert pool.snapshot()["devices"][0]["used_mb"] == 700


async def test_cancel_while_queued_leaves_the_queue():
    pool = GpuPool([1000])
    await pool.acquire("a", 600, 10_000)
    big, small = start(pool, "b", 600), start(pool, "c", 300)
    await asyncio.sleep(0)
    big.cancel()
    assert (await small).device == 0
    assert big.cancelled()
    assert pool.snapshot()["queue"] == []


async def test_refused_requests():
    pool = GpuPool([2000])
    await pool.acquire("a", 1700, 3000)
    queued = start(pool, "a", 400, 3000)
    await asyncio.sleep(0)
    for mb, limit, message in [
        (0, 3000, "positive"),
        (3500, 3000, "your limit is 3000 MB"),
        (1000, 3000, "already hold or wait for 2100 MB"),
        (2500, 5000, "largest GPU has 2000 MB"),
    ]:
        with pytest.raises(GpuError, match=message):
            await pool.acquire("a", mb, limit)
    queued.cancel()


async def test_release_reports_mb_seconds():
    ended = []
    pool = GpuPool(
        [1000],
        on_release=lambda lease, mbs: ended.append((lease.agent_id, mbs)),
        clock=iter([100.0, 104.0]).__next__,
    )
    lease = await pool.acquire("a", 500, 1000)
    assert pool.release(lease) == 2000.0
    assert pool.release(lease) == 0.0
    assert ended == [("a", 2000.0)]


def test_helper_limits_torch(monkeypatch):
    calls = []
    cuda = SimpleNamespace(
        is_available=lambda: True,
        get_device_properties=lambda device: SimpleNamespace(total_memory=8000 * 2**20),
        set_per_process_memory_fraction=lambda fraction, device: calls.append((fraction, device)),
    )
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(cuda=cuda))
    assert helper._limit_torch(1, 2000) == "cuda:1"
    assert calls == [(0.25, 1)]


CHILD = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("etal_gpu", sys.argv[1])
gpu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gpu)
assert not [name for name in sys.modules if name.startswith("etal.")]
print(gpu.request_gpu(int(sys.argv[2])), flush=True)
time.sleep(60)
"""


@asynccontextmanager
async def lease_server(pool, limit_mb):
    def current_agent(authorization: str = Header()) -> str:
        return authorization.removeprefix("Bearer ")

    app = FastAPI()
    app.include_router(gpu_router(pool, current_agent, lambda agent: limit_mb, keepalive=0.05))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = uvicorn.Config(app, log_level="warning", lifespan="off", timeout_graceful_shutdown=1)
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    await wait_until(lambda: server.started)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


async def wait_until(condition, timeout=3.0):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def test_lease_lives_as_long_as_the_process():
    ended = []
    pool = GpuPool([1000], on_release=lambda lease, mbs: ended.append(lease.agent_id))

    def queue():
        return [waiter["agent_id"] for waiter in pool.snapshot()["queue"]]

    def leases():
        return [lease["agent_id"] for lease in pool.snapshot()["devices"][0]["leases"]]

    children = []

    async def spawn(agent_id, mb):
        child = await asyncio.create_subprocess_exec(
            *[sys.executable, "-I", "-c", CHILD, helper.__file__, str(mb)],
            env={**os.environ, "ETAL_URL": url, "ETAL_TOKEN": agent_id},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        children.append(child)
        return child

    async with lease_server(pool, limit_mb=1000) as url:
        try:
            a = await spawn("a", 800)
            assert await a.stdout.readline() == b"cpu\n"
            assert leases() == ["a"]

            b = await spawn("b", 500)
            await wait_until(lambda: queue() == ["b"])
            b.kill()
            await wait_until(lambda: queue() == [])

            c = await spawn("c", 500)
            await wait_until(lambda: queue() == ["c"])
            a.kill()
            assert await c.stdout.readline() == b"cpu\n"
            assert leases() == ["c"]
            c.kill()
            await wait_until(lambda: leases() == [])
            assert ended == ["a", "c"]

            refused = await spawn("d", 2000)
            _, stderr = await refused.communicate()
            assert refused.returncode != 0
            assert b"GPU request refused (400): Requested 2000 MB" in stderr
        finally:
            for child in children:
                if child.returncode is None:
                    child.kill()
                await child.wait()


def test_nvidia_smi_output_gives_the_memory_per_gpu_in_index_order():
    assert parse_nvidia_smi("1, 24564\n0, 81559\n") == [81559, 24564]
    assert parse_nvidia_smi("") == []
    for unusable in ("0, [N/A]\n", "1, 24564\n", "NVIDIA-SMI has failed\n"):
        with pytest.raises(ValueError):
            parse_nvidia_smi(unusable)


def test_gpu_detection_falls_back_to_no_gpus(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert detect_gpus() == []  # no nvidia-smi

    (tmp_path / "nvidia-smi").write_text("#!/bin/sh\necho '0, 16384'\n")
    (tmp_path / "nvidia-smi").chmod(0o755)
    assert detect_gpus() == [16384]

    (tmp_path / "nvidia-smi").write_text("#!/bin/sh\necho 'No devices were found'; exit 6\n")
    assert detect_gpus() == []
