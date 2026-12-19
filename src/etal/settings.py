"""Swarm settings: the immutable, validated `Settings` model and its timestamped revisions.

Every saved change is a new revision in storage. The orchestrator reads `current_settings`
on each decision, so a change takes effect without a restart. Stored documents are read
tolerantly: unknown keys are ignored and missing keys get their defaults.
"""

import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, fields
from types import MappingProxyType
from typing import Any

from etal.storage import AgentType, Storage

REGULAR_TYPES = (AgentType.INDEPENDENT, AgentType.COMPOUND, AgentType.CRITICIZE)

DEFAULT_OBJECTIVES = {
    AgentType.INDEPENDENT: (
        "Uncover and understand patterns or techniques that could be related to the core objective."
    ),
    AgentType.COMPOUND: (
        "Find patterns and open questions in the available evidence. Run follow-up experiments "
        "to explain and improve existing techniques."
    ),
    AgentType.CRITICIZE: (
        "Test prior claims, assumptions and failure modes. Treat confirmation and refutation as "
        "equally useful. May reproduce prior results."
    ),
}
DEFAULT_PROBABILITIES = {
    AgentType.INDEPENDENT: 0.3,
    AgentType.COMPOUND: 0.4,
    AgentType.CRITICIZE: 0.3,
}

LABELS = {
    "running": "Running",
    "goal": "Research goal",
    "type_objectives": "Agent objectives",
    "type_probabilities": "Type probabilities",
    "min_reports_for_prior_types": "Reports needed before Compound and Criticize agents",
    "concurrency": "Concurrent agents",
    "subset_size": "Prior reports per agent",
    "new_report_boost": "New report boost",
    "new_report_count": "Number of new reports boosted",
    "cost_budget_usd": "Cost budget per agent (USD)",
    "time_budget_s": "Time budget per agent (s)",
    "grace_cost_usd": "Wrap-up cost budget (USD)",
    "grace_time_s": "Wrap-up time budget (s)",
    "spend_cap_usd": "Swarm spend cap (USD)",
    "gpu_limit_mb": "GPU memory per agent (MB)",
    "fake_gpu_mb": "Fake GPU memory (MB)",
    "max_report_mb": "Report size limit (MB)",
    "models": "Models",
    "checker_model": "Duplicate checker model",
}
_AT_LEAST = {
    "min_reports_for_prior_types": 0,
    "concurrency": 1,
    "subset_size": 1,
    "new_report_count": 0,
    "gpu_limit_mb": 1,
    "fake_gpu_mb": 1,
    "max_report_mb": 1,
}
_POSITIVE = (
    "new_report_boost",
    "cost_budget_usd",
    "time_budget_s",
    "grace_cost_usd",
    "grace_time_s",
)


class SettingsError(ValueError):
    """Settings a human has to fix; `problems` holds one actionable message per issue."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class ModelRef:
    harness: str
    model: str


@dataclass(frozen=True, slots=True)
class ModelChoice(ModelRef):
    """A model regular agents are sampled from, with its relative sampling weight."""

    weight: float = 1.0


@dataclass(frozen=True)
class Settings:
    """Everything the human can change during a swarm run. Valid and normalised once built.

    Construction strips text, normalises the type probabilities to sum to 1 and raises
    `SettingsError` listing every problem.
    """

    running: bool = False
    goal: str = ""
    type_objectives: Mapping[AgentType, str] = field(
        default_factory=lambda: dict(DEFAULT_OBJECTIVES)
    )
    type_probabilities: Mapping[AgentType, float] = field(
        default_factory=lambda: dict(DEFAULT_PROBABILITIES)
    )
    min_reports_for_prior_types: int = 3
    concurrency: int = 2
    subset_size: int = 4
    new_report_boost: float = 2.0
    new_report_count: int = 5
    cost_budget_usd: float = 5.0
    time_budget_s: float = 7200.0
    grace_cost_usd: float = 0.5
    grace_time_s: float = 600.0
    spend_cap_usd: float | None = None
    gpu_limit_mb: int = 8192
    fake_gpu_mb: int = 16384
    max_report_mb: int = 200
    models: tuple[ModelChoice, ...] = (ModelChoice("fake", "ok"),)
    checker_model: ModelRef = ModelRef("fake", "ok")

    def __post_init__(self) -> None:
        problems: list[str] = []
        set_ = object.__setattr__
        set_(self, "goal", self.goal.strip())
        set_(self, "type_objectives", self._objectives(problems))
        set_(self, "type_probabilities", self._probabilities(problems))
        set_(self, "models", self._models(problems))
        set_(self, "checker_model", _model_ref(self.checker_model, problems))
        for name, minimum in _AT_LEAST.items():
            if getattr(self, name) < minimum:
                problems.append(f"{LABELS[name]} must be at least {minimum}.")
        for name in _POSITIVE:
            if not getattr(self, name) > 0:
                problems.append(f"{LABELS[name]} must be greater than 0.")
        if self.spend_cap_usd is not None and not self.spend_cap_usd > 0:
            problems.append(f"{LABELS['spend_cap_usd']} must be greater than 0, or left empty.")
        if problems:
            raise SettingsError(problems)

    def _objectives(self, problems: list[str]) -> Mapping[AgentType, str]:
        objectives = {kind: self.type_objectives.get(kind, "").strip() for kind in REGULAR_TYPES}
        for kind, text in objectives.items():
            if not text:
                problems.append(f"The objective of {kind} agents is empty; describe their task.")
        return MappingProxyType(objectives)

    def _probabilities(self, problems: list[str]) -> Mapping[AgentType, float]:
        weights = {kind: self.type_probabilities.get(kind, 0.0) for kind in REGULAR_TYPES}
        if any(not (math.isfinite(w) and w >= 0) for w in weights.values()):
            problems.append("Type probabilities must be 0 or greater.")
        elif (total := sum(weights.values())) <= 0:
            problems.append("At least one type probability must be greater than 0.")
        elif abs(total - 1) > 1e-9:
            weights = {kind: w / total for kind, w in weights.items()}
        return MappingProxyType(weights)

    def _models(self, problems: list[str]) -> tuple[ModelChoice, ...]:
        models = tuple(
            ModelChoice(m.harness.strip(), m.model.strip(), m.weight) for m in self.models
        )
        for m in models:
            if not (m.harness and m.model):
                problems.append("Every model needs both a harness and a model name.")
            if not (math.isfinite(m.weight) and m.weight >= 0):
                problems.append(f"The weight of {m.harness} {m.model} must be 0 or greater.")
        if not any(m.weight > 0 for m in models):
            problems.append("At least one model needs a weight greater than 0.")
        pairs = [(m.harness, m.model) for m in models]
        for harness, model in sorted({p for p in pairs if pairs.count(p) > 1}):
            problems.append(f"{harness} {model} is listed more than once; keep one entry.")
        return models

    def to_dict(self) -> dict[str, Any]:
        """A JSON-serialisable document that `from_dict` reads back to equal settings."""
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["type_objectives"] = {str(k): v for k, v in self.type_objectives.items()}
        data["type_probabilities"] = {str(k): v for k, v in self.type_probabilities.items()}
        data["models"] = [asdict(m) for m in self.models]
        data["checker_model"] = asdict(self.checker_model)
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Settings":
        """Parse a stored or submitted document; numbers may be given as numeric text.

        Unknown keys are ignored and missing ones get their defaults. Raises
        `SettingsError` with the problems of all fields at once.
        """
        problems: list[str] = []
        values = {}
        for f in fields(cls):
            if f.name not in data:
                continue
            try:
                values[f.name] = _PARSERS[f.name](data[f.name])
            except _Invalid as error:
                problems.append(str(error))
        try:
            settings = cls(**values)
        except SettingsError as error:
            problems += error.problems
        if problems:
            raise SettingsError(problems)
        return settings


def current_settings(storage: Storage) -> tuple[Settings, int | None]:
    """The settings in effect and their revision id; the defaults and None before any save."""
    revision = storage.latest_settings_revision()
    if revision is None:
        return Settings(), None
    return Settings.from_dict(revision.document), revision.id


def save_settings(storage: Storage, settings: Settings) -> int:
    """Store the settings as a new revision unless they equal the current one; its id."""
    current, revision_id = current_settings(storage)
    if revision_id is not None and settings == current:
        return revision_id
    return storage.add_settings_revision(settings.to_dict()).id


def settings_at(storage: Storage, revision_id: int) -> Settings | None:
    """The settings of a revision, or None if there is no such revision."""
    revision = storage.get_settings_revision(revision_id)
    return Settings.from_dict(revision.document) if revision else None


def _model_ref(ref: ModelRef, problems: list[str]) -> ModelRef:
    ref = ModelRef(ref.harness.strip(), ref.model.strip())
    if not (ref.harness and ref.model):
        problems.append(f"{LABELS['checker_model']} needs both a harness and a model name.")
    return ref


class _Invalid(ValueError):
    """A value of the wrong shape; its message is shown to the human."""


_KIND_WORDS = {bool: "true or false", str: "text", int: "a whole number", float: "a number"}


def _value(kind: type, value: Any, label: str) -> Any:
    """`value` as `kind`; numbers may also come as numeric text."""
    if kind in (bool, str):
        if isinstance(value, kind):
            return value
    elif isinstance(value, int | float | str) and not isinstance(value, bool):
        try:
            number = float(value)
        except (ValueError, OverflowError):
            number = math.nan
        if kind is float and math.isfinite(number):
            return number
        if kind is int and number.is_integer():
            return int(number)
    raise _Invalid(f"{label} must be {_KIND_WORDS[kind]}, not {value!r}.")


def _scalar(name: str, kind: type, optional: bool = False) -> Callable[[Any], Any]:
    def parse(value: Any) -> Any:
        if optional and value in (None, ""):
            return None
        return _value(kind, value, LABELS[name])

    return parse


def _type_map(name: str, noun: str, kind: type, defaults: Mapping[AgentType, Any]) -> Callable:
    def parse(value: Any) -> dict[AgentType, Any]:
        if not isinstance(value, Mapping):
            raise _Invalid(f"{LABELS[name]} must map each agent type to a value.")
        return {
            t: _value(kind, value[t], f"The {noun} of {t} agents") if t in value else d
            for t, d in defaults.items()
        }

    return parse


def _model(value: Any, weighted: bool) -> ModelRef:
    if not isinstance(value, Mapping):
        raise _Invalid(f"A model must have a harness and a model name, not {value!r}.")
    harness = _value(str, value.get("harness", ""), "A model's harness")
    model = _value(str, value.get("model", ""), "A model's name")
    if not weighted:
        return ModelRef(harness, model)
    weight = _value(float, value.get("weight", 1.0), f"The weight of {harness} {model}")
    return ModelChoice(harness, model, weight)


def _models(value: Any) -> tuple[ModelChoice, ...]:
    if not isinstance(value, list | tuple):
        raise _Invalid(f"{LABELS['models']} must be a list of harness, model and weight.")
    return tuple(_model(item, weighted=True) for item in value)


_PARSERS: dict[str, Callable[[Any], Any]] = {
    "type_objectives": _type_map("type_objectives", "objective", str, DEFAULT_OBJECTIVES),
    "type_probabilities": _type_map(
        "type_probabilities", "probability", float, DEFAULT_PROBABILITIES
    ),
    "spend_cap_usd": _scalar("spend_cap_usd", float, optional=True),
    "models": _models,
    "checker_model": lambda value: _model(value, weighted=False),
}
_PARSERS |= {
    f.name: _scalar(f.name, f.type) for f in fields(Settings) if f.type in (bool, str, int, float)
}
