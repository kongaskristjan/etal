"""The current models of each harness, which the Settings page offers, and whose a model id is.

The price table in `pricing.py` is separate: it also prices older models still in use.
"""

from etal.harness.fake_agent import BEHAVIOURS

CURRENT_MODELS: dict[str, tuple[str, ...]] = {
    "claude": ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
    "codex": ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna"),
    # The fake harness's model is the behaviour its scripted agent plays.
    "fake": BEHAVIOURS,
}

_PREFIXES = {"claude-": "claude", "gpt-": "codex"}
_COMMON_EFFORTS = ("low", "medium", "high", "xhigh", "max")


def effort_levels(harness: str, model: str) -> tuple[str, ...]:
    """Supported overrides for the listed models. Custom IDs get all of their CLI's levels."""
    if harness == "claude" or (harness == "codex" and model == "gpt-6-luna"):
        return _COMMON_EFFORTS
    if harness == "codex":
        if model in ("gpt-6.2-sol", "gpt-6.1-terra"):
            return (*_COMMON_EFFORTS, "ultra")
        return (*_COMMON_EFFORTS, "ultra", "persistent")
    return ()


def harness_of(model: str) -> str | None:
    """The harness that runs `model` going by its name; None if the name does not tell."""
    return next((h for prefix, h in _PREFIXES.items() if model.startswith(prefix)), None)
