"""Credentials for the harness CLIs: which variables of the orchestrator's own environment are
passed into the sandboxes of a harness.

A subscription token is always passed. An API key bills per token at API prices, so it is
passed only when the `pass_api_keys` setting is on. A CLI without any of them uses its login in
the sandbox's home directory.
"""

import os
from collections.abc import Mapping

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
