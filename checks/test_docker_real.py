"""Opt-in Docker checks with a scripted agent, a temporary data directory and no logins.

Run `make image`, then `make check-docker`. The host must be able to reach PyPI.
"""

import asyncio
import os
from dataclasses import replace

import pytest

from etal.app import create_app
from etal.config import Config
from etal.harness.credentials import Billing
from etal.sandbox.docker import INSTANCE_LABEL, docker
from etal.settings import current_settings, save_settings
from etal.storage import AgentStatus

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def swarm(tmp_path):
    config = Config(
        data_dir=tmp_path.resolve(),
        sandbox="docker",
        docker_image=os.environ.get("DOCKER_IMAGE", Config.docker_image),
    )
    app = create_app(config)
    async with app.router.lifespan_context(app):
        yield app.state
    label = f"{INSTANCE_LABEL}={config.data_dir}"
    assert not await docker("ps", "--all", "--quiet", "--filter", f"label={label}")


async def test_scripted_researcher(swarm):
    storage = swarm.storage
    settings = replace(
        current_settings(storage)[0],
        goal="Measure convergence.",
        running=True,
        concurrency=1,
        time_budget_s=90,
        pause_after_failures=1,
    )
    save_settings(storage, settings)
    swarm.orchestrator.wake()
    async with asyncio.timeout(100):
        while not storage.list_agents():
            await asyncio.sleep(0.05)
        save_settings(storage, replace(settings, running=False))
        while swarm.orchestrator.active_agent_ids:
            await asyncio.sleep(0.1)
    [agent] = storage.list_agents()
    assert agent.status == AgentStatus.DONE, agent.failure_reason
    assert agent.report_id
    assert storage.report_usage(agent.report_id).gpu_mb_seconds > 0


async def test_private_home_network_and_interrupt(swarm):
    storage = swarm.storage
    (storage.data_dir / "home" / "subscription").touch()
    sandbox = swarm.orchestrator._new_sandbox(Billing.API)
    agent = storage.create_agent(
        type="independent", harness="fake", model="mocked", cost_budget_usd=None, time_budget_s=90
    )

    async def run(*command):
        process = await sandbox.run(command)
        output = "\n".join([line async for line in process.lines()])
        assert await process.wait() == 0, output
        return output

    try:
        await sandbox.start(storage.workspace_dir(agent.id), {}, time_limit=90)
        await run("sh", "-c", 'test ! -e "$HOME/subscription" && touch "$HOME/writable"')
        curl = ["curl", "-sS", "-m", "15", "-o", "/dev/null", "-w", "%{http_code}"]
        assert await run(*curl, "https://pypi.org/simple/pytest/") == "200"
        assert await run(*curl, "http://example.com/") == "403"
        assert (storage.logs_dir(agent.id) / "denied-hosts.log").read_text() == "example.com\n"
        assert await run(*curl, "--noproxy", "", "http://127.0.0.1/") == "403"
        assert await run(*curl, swarm.orchestrator._base_url + "/settings") == "404"
        for url in ("https://pypi.org/", "http://1.1.1.1/"):
            await run("sh", "-c", "! curl -s -m 5 --noproxy '*' \"$1\"", "sh", url)

        process = await sandbox.run(["sh", "-c", "sleep 60 & echo $!; wait"])
        lines = process.lines()
        child = int(await anext(lines))
        async with asyncio.timeout(5):
            await process.interrupt()
            async for _ in lines:
                pass
            assert await process.wait() != 0
        await run("sh", "-c", f"! kill -0 {child}")
    finally:
        await sandbox.stop()
