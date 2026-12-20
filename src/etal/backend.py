"""The sandbox backend of the process, chosen by `Config.sandbox`: what the orchestrator needs
to run its agents in it.

- `subprocess`: local processes that reach the agent API on the server's own localhost address.
- `docker`: containers on an internal Docker network. On the host's address in that network this
  module serves the two things a container can reach: a second listener with the agent API only
  (never the human's interface), and the allowlisting proxy. Every container gets the agent kit,
  the fake agent and the agents' shared home directory mounted where `docker/Dockerfile` expects
  them, and over that home the host user's Claude Code login file, with subscription billing
  unless `share_host_logins` is off.
"""

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI

from etal.config import HOST, Config
from etal.harness import fake_agent
from etal.harness.credentials import (
    CLAUDE_LOGIN,
    CODEX_LOGIN,
    Billing,
    host_claude_login,
    shared_login_volumes,
)
from etal.harness.fake import FakeHarness
from etal.orchestrator.loop import KIT_DIR, default_harnesses
from etal.sandbox.docker import DockerSandbox, ensure_network, remove_stale_containers
from etal.sandbox.proxy import AllowlistProxy
from etal.settings import current_settings
from etal.storage import Storage

logger = logging.getLogger("uvicorn.error")  # the server's logger, which shows INFO lines

HOME_DIR = "home"
DENIED_HOSTS_LOG = "denied-hosts.log"
# Where the image expects the mounts: the kit is on its PATH, the home is its user's.
KIT_PATH = "/opt/etal/kit"
FAKE_AGENT_PATH = "/opt/etal/fake_agent.py"
HOME_PATH = "/home/agent"


@dataclass
class Backend:
    base_url: str
    """Where the sandboxes reach the agent API."""
    options: dict[str, Any] = field(default_factory=dict)
    """Options for the `Orchestrator`."""
    agent_app: FastAPI | None = None
    """The app of the sandboxes' own listener; the agent API router has to be added to it."""


@contextlib.asynccontextmanager
async def sandbox_backend(config: Config, storage: Storage) -> AsyncIterator[Backend]:
    """The backend of `config.sandbox`, up for the duration of the context."""
    if config.sandbox == "docker":
        async with _docker_backend(config, storage) as backend:
            yield backend
    else:
        if not Path("/proc/self/environ").exists():
            logger.warning(
                "No /proc on this host: a stopped agent's processes that left their process "
                "group (setsid, daemons) are not found and keep running"
            )
        yield Backend(f"http://{HOST}:{config.port}")


def denied_host_logger(storage: Storage) -> Callable[[str, str], None]:
    """The proxy's `on_denied` hook: appends the host to `logs/denied-hosts.log` of the agent
    whose sandbox asked for it. The proxy names a sandbox by its workspace, a folder of the
    agent's."""
    agents = storage.agent_dir("x").resolve().parent

    def log(client: str, host: str) -> None:
        agent_dir = Path(client).parent
        if agent_dir.parent == agents and agent_dir.is_dir():
            with (storage.logs_dir(agent_dir.name) / DENIED_HOSTS_LOG).open("a") as file:
                file.write(host + "\n")

    return log


def _log_login(cli: str, login: Path) -> None:
    state = "" if login.is_file() and login.stat().st_size else " (none there)"
    logger.info(
        "With subscription billing, Docker sandboxes use the %s login in %s%s", cli, login, state
    )


class _Listener(uvicorn.Server):
    """A second uvicorn server in the process: it leaves the signals to the main one."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@contextlib.asynccontextmanager
async def _docker_backend(config: Config, storage: Storage) -> AsyncIterator[Backend]:
    data_dir = storage.data_dir.resolve()
    instance = str(data_dir)
    gateway = await ensure_network()
    await remove_stale_containers(instance)
    home = data_dir / HOME_DIR
    home.mkdir(exist_ok=True)

    proxy = AllowlistProxy(
        lambda: current_settings(storage)[0].network_allowlist, denied_host_logger(storage)
    )
    proxy_url = f"http://{gateway}:{await proxy.start(gateway)}"
    no_proxy = f"{gateway},localhost,127.0.0.1"
    env = {
        "HOME": HOME_PATH,
        **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), proxy_url),
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
        # Makes CUDA number the GPUs like nvidia-smi, which the GPU pool's device indices follow.
        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
    }
    host_login = host_claude_login()
    shared = config.share_host_logins and host_login.is_file()
    _log_login("Claude Code", host_login if shared else home / CLAUDE_LOGIN)
    _log_login("Codex", home / CODEX_LOGIN)
    volumes = [
        f"{data_dir / KIT_DIR}:{KIT_PATH}:ro",
        f"{fake_agent.__file__}:{FAKE_AGENT_PATH}:ro",
        f"{home}:{HOME_PATH}",
    ]

    def new_sandbox(billing: Billing) -> DockerSandbox:
        """A container that shares the host's login only with subscription billing. With API
        billing the placeholder of the mount is left alone: unlinking it would also unmount the
        login of running containers."""
        login_volumes = []
        if billing == Billing.SUBSCRIPTION:
            login_volumes = shared_login_volumes(
                config.share_host_logins, host_login, home, HOME_PATH
            )
        return DockerSandbox(
            config.docker_image,
            instance,
            volumes=[*volumes, *login_volumes],
            env=env,
            gpus=bool(config.gpus_mb),
            clients=proxy.clients,
        )

    agent_app = FastAPI(title="et al. agent API", docs_url=None, redoc_url=None, openapi_url=None)
    listening = socket.socket()
    listening.bind((gateway, 0))
    base_url = f"http://{gateway}:{listening.getsockname()[1]}"
    # Open GPU lease connections never end by themselves, so shutdown must not wait for them.
    server = _Listener(
        uvicorn.Config(agent_app, lifespan="off", log_config=None, timeout_graceful_shutdown=2)
    )
    serving = asyncio.create_task(server.serve(sockets=[listening]))
    logger.info(
        "Docker sandboxes reach the agent API on %s and the proxy on %s", base_url, proxy_url
    )
    try:
        yield Backend(
            base_url,
            {
                "sandbox_factory": new_sandbox,
                "harnesses": default_harnesses(FakeHarness("python3", FAKE_AGENT_PATH)),
                "kit_path": KIT_PATH,
            },
            agent_app,
        )
    finally:
        server.should_exit = True
        await serving
        await proxy.stop()
