"""Credentials for the harness CLIs: which variables of the orchestrator's own environment are
passed into the sandboxes of a harness, and which login files of the host's user the Docker
sandboxes share.

The `billing` setting decides. With subscription billing, the subscription token is passed and
the Docker sandboxes share the host's Claude Code login; API keys are never passed. With API
billing, only the harness's API key is passed and no login is shared; an agent whose key is not
set fails before it starts, instead of falling back to a login it finds in its home.
"""

import os
from collections.abc import Iterable, Mapping
from enum import StrEnum
from pathlib import Path

# The logins, relative to the home directory.
CLAUDE_LOGIN = Path(".claude/.credentials.json")
CODEX_LOGIN = Path(".codex/auth.json")

API_KEY_VARIABLES: Mapping[str, tuple[str, ...]] = {
    "claude": ("ANTHROPIC_API_KEY",),
    "codex": ("CODEX_API_KEY",),
}
# A long-lived token of the subscription login, made by `claude setup-token`.
SUBSCRIPTION_TOKEN_VARIABLES: Mapping[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CODE_OAUTH_TOKEN",),
}


class Billing(StrEnum):
    """How the LLM usage of agents is paid for."""

    SUBSCRIPTION = "subscription"
    API = "api"


class MissingApiKey(Exception):
    """API billing is selected, but the harness's API key is not set; the message says so."""


def credentials_env(harness: str, billing: Billing) -> dict[str, str]:
    """The credential variables of `harness` for `billing`, from the orchestrator's environment.

    Raises `MissingApiKey` with API billing when a key of the harness is not set.
    """
    if billing == Billing.API:
        if missing := missing_api_keys([harness]):
            raise MissingApiKey(
                f"API billing is selected in the settings, but {' and '.join(missing)} is not "
                "set in the server's environment. Set it and restart the server, or choose "
                "subscription billing."
            )
        names = API_KEY_VARIABLES.get(harness, ())
    else:
        names = SUBSCRIPTION_TOKEN_VARIABLES.get(harness, ())
    return {name: os.environ[name] for name in names if os.environ.get(name)}


def missing_api_keys(harnesses: Iterable[str]) -> list[str]:
    """The API key variables of `harnesses` that are not set in the orchestrator's environment."""
    return [
        name
        for harness in sorted(set(harnesses))
        for name in API_KEY_VARIABLES.get(harness, ())
        if not os.environ.get(name)
    ]


def host_claude_login() -> Path:
    """The Claude Code login file of the orchestrator's user, in `CLAUDE_CONFIG_DIR` if set."""
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(config_dir) if config_dir else Path.home() / CLAUDE_LOGIN.parent
    return (base / CLAUDE_LOGIN.name).absolute()


def shared_login_volumes(share: bool, host_login: Path, home: Path, mounted_home: str) -> list[str]:
    """The `--volume` values that mount `host_login` over the Claude Code login of the agents'
    home `home` (mounted at `mounted_home`): one if `share` and the host has a login, else none.

    The mount point is made in `home` beforehand, as the orchestrator's user: Docker would make
    it as root. Without a mount, an empty placeholder left from an earlier one is removed, so
    that it does not stand in the way of `make login-claude`.
    """
    placeholder = home / CLAUDE_LOGIN
    if share and host_login.is_file():
        placeholder.parent.mkdir(parents=True, exist_ok=True)
        if not placeholder.exists():
            placeholder.touch(mode=0o600)
        return [f"{host_login}:{mounted_home}/{CLAUDE_LOGIN}"]
    if placeholder.is_file() and placeholder.stat().st_size == 0:
        placeholder.unlink()
    return []
