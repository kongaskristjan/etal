"""Opt-in GPU check for a Linux node with NVIDIA Container Toolkit and the agent image.

Run `make check-gpu` with at least 512 MiB free on GPU 0. No CLI login is required.
"""

import asyncio
import os
import subprocess

import pytest

from etal.backend import KIT_PATH, sandbox_backend
from etal.config import Config
from etal.harness.credentials import Billing
from etal.orchestrator.gpu import detect_gpus
from etal.orchestrator.loop import Orchestrator
from etal.storage import Storage

PROBE = """
import sys
import torch
from etal_gpu import request_gpu

device = request_gpu(128)
assert device == "cuda:0", device
assert torch.cuda.device_count() == len(sys.argv) - 1
for index, expected in enumerate(sys.argv[1:]):
    props = torch.cuda.get_device_properties(index)
    print(f"cuda:{index}: {props.name}")
    assert str(props.uuid) == expected, (index, props.uuid, expected)

assert torch.ones(1024, device=device).sum().item() == 1024
free, _ = torch.cuda.mem_get_info(device)
assert free > 256 * 2**20, "Not enough physical memory free to test the lease"
try:
    torch.empty(256 * 2**20, dtype=torch.uint8, device=device)
except torch.OutOfMemoryError:
    print("Torch refused 256 MiB under a 128 MiB lease")
else:
    raise AssertionError("Torch allocated more than the lease")
"""


@pytest.mark.anyio
async def test_cuda_lease(tmp_path):
    devices = tuple(detect_gpus())
    assert devices, "nvidia-smi detected no GPUs on the host"
    uuids = subprocess.check_output(
        ["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader"], text=True, timeout=30
    )
    config = Config(
        data_dir=tmp_path,
        sandbox="docker",
        docker_image=os.environ.get("DOCKER_IMAGE", Config.docker_image),
        gpus_mb=devices,
    )
    with Storage(tmp_path) as storage:
        agent = storage.create_agent(
            type="independent",
            harness="fake",
            model="mocked",
            cost_budget_usd=None,
            time_budget_s=120,
        )
        async with sandbox_backend(config, storage) as backend:
            swarm = Orchestrator(storage, backend.base_url, gpus_mb=devices, **backend.options)
            backend.agent_app.include_router(swarm.router)
            sandbox = backend.options["sandbox_factory"](Billing.SUBSCRIPTION)
            env = {
                "ETAL_URL": backend.base_url,
                "ETAL_TOKEN": agent.api_token,
                "PYTHONPATH": KIT_PATH,
            }
            try:
                await sandbox.start(storage.workspace_dir(agent.id), env, time_limit=120)
                expected = [uuid.removeprefix("GPU-") for uuid in uuids.splitlines()]
                process = await sandbox.run(["python3", "-c", PROBE, *expected])
                async for line in process.lines():
                    print(line)
                assert await process.wait() == 0
                async with asyncio.timeout(5):
                    while storage.agent_usage(agent.id).gpu_mb_seconds == 0:
                        await asyncio.sleep(0.05)
                assert swarm.pool.snapshot()["devices"][0]["used_mb"] == 0
            finally:
                await sandbox.stop()
