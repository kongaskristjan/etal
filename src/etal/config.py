"""Process configuration read from the environment."""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

HOST = "127.0.0.1"
SANDBOXES = ("subprocess", "docker")
OFF = ("0", "false", "no", "off")


@dataclass(frozen=True)
class Config:
    port: int = 8000
    data_dir: Path = Path("data")
    sandbox: str = "subprocess"
    """The sandbox backend agents run in, one of `SANDBOXES`."""
    docker_image: str = "etal-agent"
    """The image of the Docker sandboxes, built by `make image`."""
    share_host_logins: bool = True
    """Whether the Docker sandboxes use the Claude Code login of the orchestrator's user."""
    gpus_mb: tuple[int, ...] = ()
    """The memory of the node's GPUs, detected at startup. Without any, agents share the fake
    GPU of the settings."""

    def __post_init__(self) -> None:
        if self.sandbox not in SANDBOXES:
            raise ValueError(f"SANDBOX must be one of {', '.join(SANDBOXES)}, not {self.sandbox!r}")

    @classmethod
    def from_env(cls) -> "Config":
        sandbox = os.environ.get("SANDBOX", cls.sandbox)
        if sandbox == "docker" and sys.platform != "linux":
            raise ValueError(
                "SANDBOX=docker needs Linux with Docker Engine: the containers reach the "
                "orchestrator at the host's address on the Docker bridge, which Docker Desktop "
                "keeps inside its VM. Use SANDBOX=subprocess on this machine."
            )
        return cls(
            port=int(os.environ.get("PORT", cls.port)),
            data_dir=Path(os.environ.get("DATA_DIR", cls.data_dir)),
            sandbox=sandbox,
            docker_image=os.environ.get("DOCKER_IMAGE", cls.docker_image),
            share_host_logins=os.environ.get("SHARE_HOST_LOGINS", "1").lower() not in OFF,
        )
