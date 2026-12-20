"""Credentials for the harness CLIs: which variables of the orchestrator's own environment are
passed into the sandboxes of a harness.

A CLI without any of them uses its login in the sandbox's home directory.
"""

import os
from collections.abc import Mapping

CREDENTIAL_VARIABLES: Mapping[str, tuple[str, ...]] = {
    # An API key, or a long-lived subscription token made by `claude setup-token`.
    "claude": ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"),
    "codex": ("CODEX_API_KEY",),
}


def credentials_env(harness: str) -> dict[str, str]:
    """The credential variables of `harness` that are set in the orchestrator's environment."""
    names = CREDENTIAL_VARIABLES.get(harness, ())
    return {name: os.environ[name] for name in names if os.environ.get(name)}
