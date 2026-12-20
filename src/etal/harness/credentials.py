"""Credentials for the harness CLIs: which variables of the orchestrator's own environment are
passed into the sandboxes of a harness, and which login files of the host's user the Docker
sandboxes share.

A subscription token is always passed. An API key bills per token at API prices, so it is
passed only when the `pass_api_keys` setting is on. A CLI without any of them uses its login in
the sandbox's home directory.
"""

import os
from collections.abc import Mapping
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


def credentials_env(harness: str, pass_api_keys: bool) -> dict[str, str]:
    """The credential variables of `harness` that are set in the orchestrator's environment."""
    names = SUBSCRIPTION_TOKEN_VARIABLES.get(harness, ())
    if pass_api_keys:
        names += API_KEY_VARIABLES.get(harness, ())
    return {name: os.environ[name] for name in names if os.environ.get(name)}


def api_keys_set() -> list[str]:
    """The names of the API key variables that are set in the orchestrator's environment."""
    return [name for names in API_KEY_VARIABLES.values() for name in names if os.environ.get(name)]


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
