"""The Docker sandbox: one container per agent, driven through the `docker` CLI.

A container is started detached with `sleep <time limit>` as its main process, so it ends by
itself when the limit passes, even if the orchestrator has died. Without a limit it is
`sleep infinity`: then only the orchestrator, or its sweep of stale containers at startup,
removes it. Commands are run in it with `docker exec`. The workspace is mounted at its host
path, so every agent has a working directory of its own name; the user is the workspace's owner,
so the files stay manageable from the host.

Containers are attached to one internal bridge network (`NETWORK`): they have no route out and
cannot reach each other, only the host's address on that network (its gateway), where the
orchestrator serves the agent API and the allowlisting proxy.

Not run by the test suite against a real Docker: the tests check the command lines with a fake
`docker` executable. `HANDOVER.md` has the procedure to verify it on a real node.
"""

import asyncio
import contextlib
import functools
import io
import logging
import math
import uuid
from collections.abc import Mapping, MutableMapping, Sequence
from pathlib import Path

from etal.sandbox.base import Sandbox
from etal.sandbox.subprocess import SubprocessProcess, spawn

logger = logging.getLogger(__name__)

NETWORK = "etal"
INSTANCE_LABEL = "etal.instance"
WORKSPACE_LABEL = "etal.workspace"
SHM_SIZE = "8g"
"""Docker's default /dev/shm is too small for torch data loader workers."""

# `docker exec` cannot signal what it started, so a command notes its pid in a file. `setsid`
# has made it the leader of a process group, which SIGNAL_SCRIPT signals as a whole.
RUN_SCRIPT = 'echo $$ > "$0" && exec "$@" < /dev/null'
SIGNAL_SCRIPT = 'kill -s "$1" -- -"$(cat "$0")"'

_INSPECT_NETWORK = "{{.Internal}} {{(index .IPAM.Config 0).Gateway}}"
_INSPECT_ADDRESS = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"


class DockerError(RuntimeError):
    """A `docker` command failed; the message carries what it wrote to stderr."""


async def docker(*args: str) -> str:
    """Run one `docker` command to its end and return what it printed."""
    process = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await process.communicate()
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
        raise
    if process.returncode:
        raise DockerError(f"docker {args[0]} failed: {err.decode(errors='replace').strip()}")
    return out.decode(errors="replace").strip()


async def ensure_network() -> str:
    """Create the sandboxes' network unless it exists, and return its gateway address.

    The network is internal (no route to other networks, so none to the internet) and has
    inter-container connectivity off. The gateway is the host's own address on the bridge: what
    the host serves on it is all a container can reach.
    """
    inspect = ("network", "inspect", "--format", _INSPECT_NETWORK, NETWORK)
    try:
        described = await docker(*inspect)
    except DockerError:
        await docker(
            "network", "create", "--internal",
            "--opt", "com.docker.network.bridge.enable_icc=false", NETWORK,
        )  # fmt: skip
        described = await docker(*inspect)
    internal, _, gateway = described.partition(" ")
    if internal != "true" or not gateway:
        raise DockerError(
            f"The Docker network `{NETWORK}` exists but is not an internal network with a "
            f"gateway ({described!r}). Remove it with `docker network rm {NETWORK}` and start "
            "again."
        )
    return gateway


async def remove_stale_containers(instance: str) -> None:
    """Remove the containers of `instance` that an earlier orchestrator process left behind."""
    label = f"label={INSTANCE_LABEL}={instance}"
    if ids := (await docker("ps", "--all", "--quiet", "--filter", label)).split():
        logger.warning("Removing %d sandbox containers left by an earlier run", len(ids))
        await docker("rm", "--force", *ids)


class DockerProcess(SubprocessProcess):
    """A command in a container. Locally it is the `docker exec` client, whose output ends when
    the command exits; signals go to the command's process group inside the container."""

    def __init__(
        self,
        container: str,
        pid_file: str,
        process: asyncio.subprocess.Process,
        output: io.FileIO,
        interrupt_grace: float,
    ) -> None:
        super().__init__(process, output, interrupt_grace)
        self._container = container
        self._pid_file = pid_file

    async def interrupt(self) -> None:
        """SIGTERM, then SIGKILL, to the command's process group; then the client itself, in
        case the container no longer answers."""
        for signal_name in ("TERM", "KILL"):
            if self._process.returncode is not None:
                return
            with contextlib.suppress(DockerError):
                await docker(
                    "exec", self._container, "sh", "-c", SIGNAL_SCRIPT, self._pid_file, signal_name
                )
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._interrupt_grace):
                    await self._process.wait()
        await super().interrupt()


class DockerSandbox(Sandbox):
    """One container of `image`, labelled with `instance` (the swarm it belongs to).

    `volumes` are further `--volume` values and `env` the environment every container gets,
    under the variables given to `start`. `gpus` passes all of the node's GPUs. `clients`, if
    given, maps the address of each running container to its workspace, for the proxy to name
    its clients by.
    """

    def __init__(
        self,
        image: str,
        instance: str,
        *,
        volumes: Sequence[str] = (),
        env: Mapping[str, str] | None = None,
        gpus: bool = False,
        clients: MutableMapping[str, str] | None = None,
        interrupt_grace: float = 5.0,
    ) -> None:
        self._image = image
        self._instance = instance
        self._volumes = volumes
        self._env = dict(env or {})
        self._gpus = gpus
        self._clients = clients
        self._interrupt_grace = interrupt_grace
        self._name = f"etal-{uuid.uuid4().hex[:12]}"
        self._workspace = ""
        self._address = ""
        self._processes: list[DockerProcess] = []
        self._running = False

    async def start(
        self, workspace: Path, env: Mapping[str, str], time_limit: float | None
    ) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        self._workspace = str(workspace.resolve())
        owner = workspace.stat()
        variables = {**self._env, **env}
        await docker(
            "run", "--detach", "--rm", "--init",
            "--name", self._name,
            "--label", f"{INSTANCE_LABEL}={self._instance}",
            "--label", f"{WORKSPACE_LABEL}={self._workspace}",
            "--network", NETWORK,
            "--user", f"{owner.st_uid}:{owner.st_gid}",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--shm-size", SHM_SIZE,
            *(("--gpus", "all") if self._gpus else ()),
            "--workdir", self._workspace,
            "--volume", f"{self._workspace}:{self._workspace}",
            *(arg for volume in self._volumes for arg in ("--volume", volume)),
            *(arg for name, value in variables.items() for arg in ("--env", f"{name}={value}")),
            self._image, "sleep", "infinity" if time_limit is None else str(math.ceil(time_limit)),
        )  # fmt: skip
        self._running = True
        if self._clients is not None:
            self._address = await docker("inspect", "--format", _INSPECT_ADDRESS, self._name)
            self._clients[self._address] = self._workspace

    async def run(self, argv: Sequence[str]) -> DockerProcess:
        self._require_running()
        pid_file = f"/tmp/{self._name}-{len(self._processes)}.pid"
        command = [
            "docker", "exec", "--workdir", self._workspace, self._name,
            "setsid", "--wait", "sh", "-c", RUN_SCRIPT, pid_file, *argv,
        ]  # fmt: skip
        process_class = functools.partial(DockerProcess, self._name, pid_file)
        handle = await spawn(command, None, None, self._interrupt_grace, process_class)
        self._processes.append(handle)
        if not self._running:  # stopped while the command was being started
            handle.kill_group()
            self._require_running()
        return handle

    async def stop(self) -> None:
        """Remove the container, which kills everything in it and drops its file system."""
        self._running = False
        if self._clients is not None and self._clients.get(self._address) == self._workspace:
            del self._clients[self._address]
        try:
            await docker("rm", "--force", self._name)
        except DockerError as error:  # eg. already removed by `--rm` at its time limit
            logger.debug("%s", error)
        for process in self._processes:
            process.kill_group()

    def _require_running(self) -> None:
        if not self._running:
            raise RuntimeError("the sandbox is not running")
