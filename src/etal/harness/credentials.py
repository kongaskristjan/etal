"""Credential variables for the harness CLIs. Subscription billing passes the optional
subscription token, API billing requires the harness's key. Docker handles login files
separately by mounting the agents' home only for subscription billing.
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
