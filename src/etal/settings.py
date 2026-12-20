"""Swarm settings: the immutable, validated `Settings` model and its timestamped revisions.

Every saved change is a new revision in storage. The orchestrator reads `current_settings`
on each decision, so a change takes effect without a restart. Stored documents are read
tolerantly: unknown keys are ignored and missing keys get their defaults. Every stored document
must read: `document_problems` is checked on all of them at startup.
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import KW_ONLY, asdict, dataclass, fields, replace
from enum import StrEnum
from typing import Any

from etal.harness.credentials import Billing
from etal.harness.models import effort_levels, harness_of
from etal.storage import SpecialType, Storage


@dataclass(frozen=True, slots=True)
class AgentType:
    """A researcher type: what its agents are told, how often they are spawned at random and
    how many prior reports they start with."""

    name: str
    """Also the first part of its reports' ids, `<name>-<agent id>`."""
    instruction: str
    weight: float = 1.0
    """Relative to the other types' weights; a type of weight 0 is not spawned."""
    reports: int = 0
    """How many prior reports an agent of this type is given; 0 for none."""
    min_reports: int = 0
    """How many research reports must exist before the type is spawned at random."""


DEFAULT_AGENT_TYPES = (
    AgentType(
        "independent",
        "Uncover and understand patterns or techniques that could be related to the core "
        "objective.",
        weight=30,
        min_reports=2,
    ),
    AgentType(
        "compound",
        "Find patterns and open questions in the available evidence. Run follow-up experiments "
        "to explain and improve existing techniques.",
        weight=30,
        reports=4,
        min_reports=3,
    ),
    AgentType(
        "criticize",
        "Test prior claims, assumptions and failure modes. Treat confirmation and refutation as "
        "equally useful. May reproduce prior results.",
        weight=30,
        reports=4,
        min_reports=3,
    ),
    AgentType(
        "online",
        "Actively search online for relevant information, favouring reliable primary sources "
        "such as research papers and official documentation. "
        "Your report must synthesize what the sources support, contradict or leave unresolved "
        "and explain how that bears on the research goal or the conclusions and open questions "
        "of prior reports. Distinguish their findings from your own interpretation, link to "
        "the original sources and cite the relevant "
        "swarm reports. A well-supported synthesis can be your contribution without new "
        "experiments.",
        weight=10,
        reports=4,
    ),
)
TYPE_NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
"""A type name: it names report folders and appears in URLs and HTML classes."""
MAX_TYPE_NAME = 30

DEFAULT_AGENT_INSTRUCTIONS = """\
You are one researcher in a swarm of autonomous research agents that work in parallel on the \
research goal below. Your job is to produce exactly one report with a well-supported finding. \
A negative result is as valuable as a positive one, as long as the evidence is solid. A human \
reads the reports and other agents build on them, so a report must be trustworthy and easy to \
digest.

You work unattended: nobody answers questions, and when your session ends your work ends. Do \
not stop, and do not wait for confirmation, before your report is accepted.

You reach the swarm's orchestrator through the `etal` command. Run `etal --help` first: it \
describes the commands and the report format. Your work has this lifecycle:

1. Look around: `etal status`, then `etal reports`. Read the prior reports you were given, if \
any, and fetch related ones through their citations where that helps.
2. Propose 3 to 5 research directions, best first, with `etal propose`. The command waits and \
returns the one direction that is accepted. Pursue that direction and no other. If the \
instruction of your agent type lets you reproduce results, you may propose to reproduce one by \
saying so in the direction and naming the report.
3. Research: run experiments in this directory unless your objective calls for a source \
review. You may consult online sources for evidence within the available network access. \
Get to the bottom of the questions that come up on the way rather \
than touching many things lightly. You may launch a sub-agent to work on parts of the accepted \
direction. If `etal status` shows a GPU memory limit, training scripts reserve their GPU memory \
through `etal_gpu` (see `etal --help`).
4. Write the report in the folder that `etal status` names.
5. Run `etal submit`, fix the problems it lists and submit again until the report is accepted. \
Then stop: your work is finished, and anything you do afterwards is lost.

The report must contain:
- A title and an abstract that state the finding, so that a reader can tell from them alone \
whether to read on.
- Your claims, each with its evidence. For experimental claims, include the number of seeds \
behind them, where applicable. When using external sources, link to them and distinguish their \
findings from your own results and interpretations. Claim no more than the evidence shows, \
and say what you did not check.
- Open questions, in a section `## Open questions`: every question and follow-up that came up \
and that you could not examine, whatever the reason (outside your direction, out of time, \
noticed too late). Leave none out, and make each specific enough that another agent can pick \
it up from the report alone.
- For experiments, data visualisation is a first-class priority: show every main result as a \
plot with labelled axes, saved in `assets/` (an image, or a standalone interactive HTML file) and \
shown in report.md with an image link, `![caption that says what to see in it](assets/fig.png)`, \
next to the text it supports; look at each figure you made before you describe it.
- For results generated by code, the code that reproduces them, in `code/`, with the commands \
to run it.
- Citations of the reports you used, as relative links with a citation type (see \
`etal submit --help`)."""

DEFAULT_DELEGATION_PROMPT = """\
You coordinate the research. Propose the directions yourself and decide what to investigate \
within the accepted direction. Delegate research tasks to one sub-agent. For experiments, \
delegate the implementation and experiment runs. Ask it to return the measurements, any \
problems and the paths to the code and results. For source-based research, delegate source \
discovery and review, asking for links, relevant findings and limitations. Use the same \
sub-agent for follow-up work. Review the evidence yourself, interpret the findings and write \
and submit the report."""

DEFAULT_CHECKER_PROMPT = """\
You are the duplicate checker of a research swarm. An agent has proposed the research \
directions listed at the end, ranked best first. Decide which is the first of them that does \
not duplicate research the swarm has already done; the agent will then pursue that one.

The prior research is in this directory: `index.json` lists every report with its id, title \
and abstract, and `reports/<report id>/report.md` is the full report. Scan the index, and open \
the reports that look close to a direction before you judge it.

A direction is a duplicate only if an existing report has already answered substantially the \
same question with the same approach, so that doing it again would add no information. It is \
not a duplicate if it takes a different angle on the same topic, uses a different method, \
tests a prior result under new conditions or builds on a report. If the instruction of the \
proposing agent's type (given with the proposal) lets it reproduce results, a direction that \
states that it reproduces a result of a named report is a deliberate reproduction and never a \
duplicate. When you are unsure, it is not a duplicate: some overlap is acceptable, \
and blocking good research is worse than a little duplication.

Judge the directions in rank order and stop at the first that is not a duplicate. Do not judge \
whether a direction is good, only whether it has been done. Then write the file \
`verdict.json` in this directory, containing exactly one JSON object like this:

{"accepted": 2,
 "notes": ["Same question and method as compound-1a2b3c.",
           "Not covered: no report varies the batch size."],
 "closest_reports": ["compound-1a2b3c"]}

- "accepted": the rank (1 is the first direction) of the first direction that is not a \
duplicate, or null if every direction is a duplicate.
- "notes": one sentence for each direction you judged, in rank order, saying why it is or is \
not a duplicate. The agent reads them.
- "closest_reports": the ids of up to 5 existing reports closest to the directions you judged, \
closest first. If no direction is accepted, the agent continues by building on these reports, \
so name at least one whenever you call a direction a duplicate.

Do nothing else: run no experiments and change no other file. Finish once the file is written."""

DEFAULT_NETWORK_ALLOWLIST = (
    # LLM providers of the harness CLIs: API, login and token refresh
    "anthropic.com",
    "claude.ai",
    "claude.com",
    "openai.com",
    "chatgpt.com",
    # Python packages
    "pypi.org",
    "pythonhosted.org",
    "pytorch.org",
    "conda.anaconda.org",
    "repo.anaconda.com",
    # Code
    "github.com",
    "githubusercontent.com",
    # Models and datasets: Hugging Face with its file CDNs, torchvision's MNIST and CIFAR sources
    "huggingface.co",
    "hf.co",
    "ossci-datasets.s3.amazonaws.com",
    "www.cs.toronto.edu",
    "zenodo.org",
    # Papers
    "arxiv.org",
    "openreview.net",
    "semanticscholar.org",
    "aclanthology.org",
    "proceedings.mlr.press",
    "proceedings.neurips.cc",
    "papers.nips.cc",
    "jmlr.org",
    "openaccess.thecvf.com",
)
_HOST_NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")

DEFAULT_OVERVIEW_PROMPT = """\
You are the overview writer of a research swarm. Many autonomous agents have worked in \
parallel on the research goal below, and each has written one report. The human who steers \
the swarm cannot read them all. Write one report for that human: a digest of what the swarm \
has found, from which they can decide where to steer it next. You run no experiments; your \
material is the reports.

You work unattended: nobody answers questions, and when your session ends your work ends. Do \
not stop, and do not wait for confirmation, before your report is accepted.

What you have, in this directory:
- `index.json` lists every report: its id, type, title, abstract, when it was written, the \
path of its text, and its citations in both directions with their types (`cites`, \
`cited_by`). A report of type `seed` was written by the human as a baseline.
- `reports/<report id>/report.md` is the full text of every report. The figures and code a \
report links to are not copied. When you need to look at them, `etal fetch <report id>` \
copies the whole report folder (`assets/`, `code/`) to the same place; you may fetch any \
report.
- `etal status` names your report folder. `etal submit --help` describes the report format.

How to work:
1. Read the whole index first. Group the reports by the question they address, not by their \
author or type.
2. Read the reports themselves, the important and the contested ones in full. An abstract \
says what its author claims; the body describes the evidence, including measurements, seeds \
and external sources where applicable. Do not pass on a claim that you have not checked \
against the body of its report. You may launch sub-agents to read groups of reports; have them \
return the evidence and their doubts, with the report ids.
3. Use the citations to weigh the evidence. A `reproduces` citation means that another agent \
has repeated a result, `contradicts` that one disputes it. Read both sides of every \
contradiction, and say what differs between the evidence or conditions if you can tell.
4. Write `report.md` in your report folder and run `etal submit`. Fix the problems it lists \
and submit again until the report is accepted. Then stop.

After its title and abstract, the report has these sections:
- **Established results.** What the swarm has found, the most important first. For each \
result, say how well it is supported: reproduced independently (by which reports), one report \
with several seeds, a single seed, evidence from cited external sources, or contradicted. \
Give the numbers that matter, with the setting they were measured in. Distinguish findings \
from external sources from results measured by the swarm.
- **Disagreements.** Where reports contradict each other or cannot both be right: what each \
side found and which investigation would settle it.
- **Promising open directions.** The questions that the evidence makes worth pursuing next, \
ranked, each with the reports that raise it and the reason it looks promising.
- **Dead ends.** What was tried and did not work, and how firmly that is shown, so that the \
swarm does not try it again without a new idea.
- **Gaps and doubts.** Parts of the research goal that no report addresses, many reports \
crowding on one narrow question, and results you do not trust, with the reason.

Rules:
- Every statement about a finding links to the reports it rests on, as a relative link whose \
text ends in a citation type: `[warmup removes the early loss spike \
(relates)](../compound-1a2b3c/report.md)`. The type says how your overview relates to the \
cited report, so it is nearly always `relates`: you ran no experiments that could reproduce \
or contradict anything. Say in the sentence itself how the reports relate to each other.
- Report what the reports show, not what you expect to be true. Keep apart what was measured, \
what a report's author concluded and what you conclude yourself. Do not smooth over weak \
evidence: "one report, one seed" is what the human needs to know.
- Be selective and short. The human reads this instead of all the reports: lead with what \
changes their decisions, and leave out reports that add nothing rather than listing \
everything. The abstract must carry the three to five most important points by itself.
- Reuse the key figures of the reports instead of describing or redrawing them: \
`![what to see in it](../compound-1a2b3c/assets/loss.png)`, with the path taken from the \
report that shows the figure, and name that report in the caption. A table that puts the \
numbers of several reports side by side is welcome.
- Write for a reader who has not seen the reports: explain a term or an abbreviation that a \
report made up before you use it.

With many reports, do not read all of them in full before you write: start the report early \
and fill it in as you read."""

LABELS = {
    "running": "Running",
    "goal": "Research goal",
    "agent_instructions": "Agent instructions",
    "encourage_delegation": "Encourage delegation",
    "delegation_prompt": "Delegation prompt",
    "agent_types": "Agent types",
    "fallback_type": "Fallback type",
    "concurrency": "Concurrent agents",
    "new_report_boost": "New report boost",
    "new_report_count": "Number of new reports boosted",
    "cost_budget_usd": "Cost budget per agent (USD)",
    "time_budget_s": "Time budget per agent (s)",
    "grace_cost_usd": "Wrap-up cost budget (USD)",
    "grace_time_s": "Wrap-up time budget (s)",
    "spend_cap_usd": "Swarm spend cap (USD)",
    "pause_after_failures": "Failed agents in a row before the swarm pauses",
    "several_assignments": "An agent can receive several assignments",
    "gpu_limit_mb": "GPU memory per agent (MB)",
    "fake_gpu_mb": "Fake GPU memory (MB)",
    "max_report_mb": "Report size limit (MB)",
    "delete_workspaces": "Delete the workspaces of ended agents",
    "network_allowlist": "Network allowlist",
    "models": "Models",
    "billing": "Billing",
    "checker_model": "Duplicate checker model",
    "checker_prompt": "Duplicate checker prompt",
    "checker_time_s": "Duplicate check time limit (s)",
    "overview_model": "Overview model",
    "overview_prompt": "Overview prompt",
}
_AT_LEAST = {
    "concurrency": 1,
    "pause_after_failures": 1,
    "new_report_count": 0,
    "gpu_limit_mb": 1,
    "fake_gpu_mb": 1,
    "max_report_mb": 1,
}
_POSITIVE = (
    "new_report_boost",
    "grace_cost_usd",
    "grace_time_s",
    "checker_time_s",
)
_OPTIONAL_LIMITS = ("cost_budget_usd", "time_budget_s", "spend_cap_usd")
"""Limits that are off when empty (None)."""
_REQUIRED_TEXT = ("agent_instructions", "checker_prompt", "overview_prompt")
_MODEL_REFS = ("checker_model", "overview_model")


class SettingsError(ValueError):
    """Settings a human has to fix; `problems` holds one actionable message per issue."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(" ".join(problems))
        self.problems = problems


@dataclass(frozen=True, slots=True)
class ModelRef:
    """One CLI model with optional overrides. Empty strings leave the CLI defaults in effect."""

    harness: str
    model: str
    _: KW_ONLY
    effort: str = ""
    subagent_model: str = ""
    subagent_effort: str = ""


@dataclass(frozen=True, slots=True)
class ModelChoice(ModelRef):
    """A model regular agents are sampled from, with its relative sampling weight."""

    weight: float = 1.0


@dataclass(frozen=True)
class Settings:
    """Everything the human can change during a swarm run. Valid and normalised once built.

    Construction strips text, writes type names in lower case and raises `SettingsError`
    listing every problem.
    """

    running: bool = False
    goal: str = ""
    agent_instructions: str = DEFAULT_AGENT_INSTRUCTIONS
    encourage_delegation: bool = True
    delegation_prompt: str = DEFAULT_DELEGATION_PROMPT
    agent_types: tuple[AgentType, ...] = DEFAULT_AGENT_TYPES
    fallback_type: str = "compound"
    """The type an agent continues as when all its directions are duplicates."""
    concurrency: int = 2
    new_report_boost: float = 2.0
    new_report_count: int = 5
    cost_budget_usd: float | None = None
    time_budget_s: float | None = None
    grace_cost_usd: float = 50.0
    grace_time_s: float = 1800.0
    spend_cap_usd: float | None = None
    pause_after_failures: int = 3
    several_assignments: bool = False
    gpu_limit_mb: int = 8192
    fake_gpu_mb: int = 16384
    max_report_mb: int = 200
    delete_workspaces: bool = True
    network_allowlist: tuple[str, ...] = DEFAULT_NETWORK_ALLOWLIST
    models: tuple[ModelChoice, ...] = (ModelChoice("fake", "mocked"),)
    billing: Billing = Billing.SUBSCRIPTION
    checker_model: ModelRef = ModelRef("fake", "checker")
    checker_prompt: str = DEFAULT_CHECKER_PROMPT
    checker_time_s: float = 1800.0
    overview_model: ModelRef = ModelRef("fake", "overview")
    overview_prompt: str = DEFAULT_OVERVIEW_PROMPT

    def __post_init__(self) -> None:
        problems: list[str] = []
        set_ = object.__setattr__
        set_(self, "goal", self.goal.strip())
        set_(self, "delegation_prompt", self.delegation_prompt.strip())
        if self.encourage_delegation and not self.delegation_prompt:
            problems.append("Delegation prompt must not be empty when delegation is encouraged.")
        for name in _REQUIRED_TEXT:
            set_(self, name, getattr(self, name).strip())
            if not getattr(self, name):
                problems.append(f"{LABELS[name]} must not be empty.")
        set_(self, "agent_types", self._agent_types(problems))
        set_(self, "fallback_type", self._fallback_type(problems))
        set_(self, "models", self._models(problems))
        set_(self, "network_allowlist", self._hosts(problems))
        for name in _MODEL_REFS:
            set_(self, name, _model_ref(name, getattr(self, name), problems))
        for name, minimum in _AT_LEAST.items():
            if getattr(self, name) < minimum:
                problems.append(f"{LABELS[name]} must be at least {minimum}.")
        for name in _POSITIVE:
            if not getattr(self, name) > 0:
                problems.append(f"{LABELS[name]} must be greater than 0.")
        for name in _OPTIONAL_LIMITS:
            if getattr(self, name) is not None and not getattr(self, name) > 0:
                problems.append(f"{LABELS[name]} must be greater than 0, or left empty.")
        if problems:
            raise SettingsError(problems)

    def agent_type(self, name: str) -> AgentType | None:
        """The configured type of that name; None for a type that was renamed or deleted."""
        return next((kind for kind in self.agent_types if kind.name == name), None)

    def _agent_types(self, problems: list[str]) -> tuple[AgentType, ...]:
        """The types with stripped texts and lower-case names. A problem about one type
        starts with `Agent type <position>:`."""
        types = tuple(
            AgentType(t.name.strip().lower(), t.instruction.strip(), t.weight, t.reports,
                      t.min_reports)
            for t in self.agent_types
        )  # fmt: skip
        if not types:
            problems.append("Keep at least one agent type.")
        names: list[str] = []
        for position, kind in enumerate(types, start=1):
            label = f"Agent type {position}:"
            if not kind.name:
                problems.append(f"{label} enter a name.")
            elif not TYPE_NAME.fullmatch(kind.name) or len(kind.name) > MAX_TYPE_NAME:
                problems.append(
                    f"{label} `{kind.name}` cannot be a name. Use lower-case letters, digits "
                    f"and single hyphens, start with a letter, at most {MAX_TYPE_NAME} "
                    "characters; no spaces or slashes."
                )
            elif kind.name in SpecialType:
                problems.append(
                    f"{label} `{kind.name}` is the type of the {kind.name} reports; choose "
                    "another name."
                )
            elif kind.name in names:
                problems.append(
                    f"{label} `{kind.name}` is also the name of agent type "
                    f"{names.index(kind.name) + 1}; every type needs its own name."
                )
            names.append(kind.name)
            if not kind.instruction:
                problems.append(f"{label} the instruction is empty; describe the agents' task.")
            if not (math.isfinite(kind.weight) and kind.weight >= 0):
                problems.append(f"{label} the weight must be 0 or greater.")
            if kind.reports < 0:
                problems.append(f"{label} the number of prior reports must be 0 or greater.")
            if kind.min_reports < 0:
                problems.append(f"{label} the minimum of reports must be 0 or greater.")
        if types and not any(kind.weight > 0 for kind in types):
            problems.append("Give at least one agent type a weight greater than 0.")
        return types

    def _fallback_type(self, problems: list[str]) -> str:
        name = self.fallback_type.strip().lower()
        if self.agent_types and self.agent_type(name) is None:
            problems.append(
                f"{LABELS['fallback_type']}: `{name}` is not in the list of types; choose one "
                "of them."
            )
        return name

    def _models(self, problems: list[str]) -> tuple[ModelChoice, ...]:
        models = tuple(_model_ref("models", m, problems) for m in self.models)
        for m in models:
            if not (math.isfinite(m.weight) and m.weight >= 0):
                problems.append(f"The weight of {m.harness} {m.model} must be 0 or greater.")
        if not any(m.weight > 0 for m in models):
            problems.append("At least one model needs a weight greater than 0.")
        seen = set()
        for m in models:
            key = replace(m, weight=1.0)
            if key in seen:
                problems.append(f"{m.harness} {m.model} is listed more than once; keep one entry.")
            seen.add(key)
        return models

    def _hosts(self, problems: list[str]) -> tuple[str, ...]:
        """Lower-case host names without a leading `*.` or dot, each once."""
        hosts = []
        for entry in self.network_allowlist:
            host = entry.strip().lower().removeprefix("*").strip(".")
            if not _HOST_NAME.fullmatch(host):
                problems.append(
                    f"{LABELS['network_allowlist']}: `{entry}` is not a host name. Enter names "
                    "like `pypi.org`, without `https://`, a port or a path."
                )
            elif host not in hosts:
                hosts.append(host)
        return tuple(hosts)

    def model_mismatches(self) -> list[str]:
        """Problems of models set under a harness that evidently cannot run them, eg. a gpt
        model under claude. Checked when the form is saved, not on stored settings."""
        refs = [("models", m) for m in self.models]
        refs += [(name, getattr(self, name)) for name in _MODEL_REFS]
        return [
            f"{LABELS[name]}: {ref.model} is a {owner} model; "
            f"choose the {owner} harness or a {ref.harness} model."
            for name, ref in refs
            if (owner := harness_of(ref.model)) and owner != ref.harness
        ]

    def to_dict(self) -> dict[str, Any]:
        """A JSON-serialisable document that `from_dict` reads back to equal settings."""
        data = {f.name: getattr(self, f.name) for f in fields(self)}
        data["agent_types"] = [asdict(kind) for kind in self.agent_types]
        data["models"] = [asdict(m) for m in self.models]
        data["network_allowlist"] = list(self.network_allowlist)
        for name in _MODEL_REFS:
            data[name] = asdict(getattr(self, name))
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Settings":
        """Parse a stored or submitted document; numbers may be given as numeric text.

        Missing keys get their defaults, so a setting added with a default needs no migration
        step. Unknown keys are ignored: the recorded schema test makes sure a removed or renamed
        setting comes with a step that rewrites the stored documents (`storage.migrations`).
        Raises `SettingsError` with the problems of all fields at once.
        """
        problems: list[str] = []
        values = {}
        for f in fields(cls):
            if f.name not in data:
                continue
            try:
                values[f.name] = _PARSERS[f.name](data[f.name])
            except _Invalid as error:
                problems += error.args
        try:
            settings = cls(**values)
        except SettingsError as error:
            problems += error.problems
        if problems:
            raise SettingsError(problems)
        return settings


def document_problems(document: Any) -> list[str]:
    """Why a stored settings document does not read; none if it does."""
    try:
        Settings.from_dict(document)
    except SettingsError as error:
        return error.problems
    return []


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


def _model_ref[T: ModelRef](name: str, ref: T, problems: list[str]) -> T:
    ref = replace(ref, **{f.name: getattr(ref, f.name).strip() for f in fields(ModelRef)})
    label = LABELS[name]
    if not (ref.harness and ref.model):
        subject = "Every model" if name == "models" else label
        problems.append(f"{subject} needs both a harness and a model name.")
    if ref.subagent_model:
        owner = harness_of(ref.subagent_model)
        if not effort_levels(ref.harness, ref.model):
            problems.append(f"{label}: {ref.harness} does not support a sub-agent model.")
        elif owner and owner != ref.harness:
            problems.append(
                f"{label}: {ref.subagent_model} needs {owner}. "
                f"Choose a {ref.harness} sub-agent model."
            )
    for role, model, effort in (
        ("effort", ref.model, ref.effort),
        ("sub-agent effort", ref.subagent_model or ref.model, ref.subagent_effort),
    ):
        if effort and effort not in effort_levels(ref.harness, model):
            problems.append(f"{label}: {model} does not support {role} `{effort}`.")
    return ref


class _Invalid(ValueError):
    """A value of the wrong shape; its messages are shown to the human."""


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


def _choice(name: str, kind: type[StrEnum]) -> Callable[[Any], StrEnum]:
    def parse(value: Any) -> StrEnum:
        try:
            return kind(value)
        except (ValueError, TypeError):
            choices = " or ".join(f"`{choice}`" for choice in kind)
            raise _Invalid(f"{LABELS[name]} must be {choices}, not {value!r}.") from None

    return parse


_TYPE_PARTS = (
    ("name", str, "the name", ""),
    ("instruction", str, "the instruction", ""),
    ("weight", float, "the weight", 1.0),
    ("reports", int, "the number of prior reports", 0),
    ("min_reports", int, "the minimum of reports", 0),
)


def _agent_types(value: Any) -> tuple[AgentType, ...]:
    if not isinstance(value, list | tuple) or not all(isinstance(i, Mapping) for i in value):
        raise _Invalid(f"{LABELS['agent_types']} must be a list of types.")
    types, problems = [], []
    for position, item in enumerate(value, start=1):
        parts = {}
        for key, kind, noun, default in _TYPE_PARTS:
            try:
                parts[key] = _value(kind, item.get(key, default), f"Agent type {position}: {noun}")
            except _Invalid as error:
                problems.append(str(error))
        if len(parts) == len(_TYPE_PARTS):
            types.append(AgentType(**parts))
    if problems:
        raise _Invalid(*problems)
    return tuple(types)


def _model(value: Any, weighted: bool) -> ModelRef:
    if not isinstance(value, Mapping):
        raise _Invalid(f"A model must have a harness and a model name, not {value!r}.")
    label = LABELS["models"] if weighted else "Model"
    parts = {
        f.name: _value(str, value.get(f.name, ""), f"{label}: {f.name.replace('_', ' ')}")
        for f in fields(ModelRef)
    }
    if not weighted:
        return ModelRef(**parts)
    title = f"The weight of {parts['harness']} {parts['model']}"
    return ModelChoice(**parts, weight=_value(float, value.get("weight", 1.0), title))


def _models(value: Any) -> tuple[ModelChoice, ...]:
    if not isinstance(value, list | tuple):
        raise _Invalid(f"{LABELS['models']} must be a list of harness, model and weight.")
    return tuple(_model(item, weighted=True) for item in value)


def _hosts(value: Any) -> tuple[str, ...]:
    if isinstance(value, list | tuple) and all(isinstance(item, str) for item in value):
        return tuple(value)
    raise _Invalid(f"{LABELS['network_allowlist']} must be a list of host names.")


_PARSERS: dict[str, Callable[[Any], Any]] = {
    "agent_types": _agent_types,
    "models": _models,
    "network_allowlist": _hosts,
    "billing": _choice("billing", Billing),
}
_PARSERS |= {name: lambda value: _model(value, weighted=False) for name in _MODEL_REFS}
_PARSERS |= {name: _scalar(name, float, optional=True) for name in _OPTIONAL_LIMITS}
_PARSERS |= {
    f.name: _scalar(f.name, f.type) for f in fields(Settings) if f.type in (bool, str, int, float)
}
