"""The Settings form as data: its fields in groups, their form encoding and their display.

A `Field` describes one attribute of `Settings`: `widget` names the macro in
`templates/settings/_widgets.html` that draws it, `to_form` and `from_form` translate
between its value and flat form fields, `leaves` are its human-readable values in a
revision. A new setting is one more entry in `GROUPS`.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from etal.settings import LABELS, REGULAR_TYPES, ModelChoice, ModelRef, Settings
from etal.web.ui import duration, usd

_UNIT = re.compile(r"(.*) \((USD|s|MB)\)")

Form = Mapping[str, str]


@dataclass(frozen=True)
class Leaf:
    """One displayed value of a revision; `long` ones are compared line by line."""

    label: str
    text: str
    long: bool = False


@dataclass(frozen=True)
class Field:
    """A number, unless a subclass says otherwise; the unit comes from its label."""

    name: str
    hint: str = ""
    placeholder: str = ""
    rows: int = 4
    # Phrases, besides the label, by which the model's problems name this field.
    mentions: tuple[str, ...] = ()

    widget: ClassVar[str] = "number"

    @property
    def label(self) -> str:
        match = _UNIT.fullmatch(LABELS[self.name])
        return match[1] if match else LABELS[self.name]

    @property
    def unit(self) -> str:
        match = _UNIT.fullmatch(LABELS[self.name])
        return match[2] if match else ""

    def concerns(self, problem: str) -> bool:
        return any(phrase in problem for phrase in (LABELS[self.name], *self.mentions))

    def to_form(self, value: Any) -> dict[str, str]:
        return {self.name: "" if value is None else _number(value)}

    def from_form(self, form: Form) -> Any:
        """The field's part of a settings document; `Settings.from_dict` parses numbers."""
        return form.get(self.name, "").strip()

    def leaves(self, value: Any) -> list[Leaf]:
        if value is None:
            return [Leaf(self.label, self.placeholder or "none")]
        if self.unit == "USD":
            return [Leaf(self.label, usd(value))]
        if self.unit == "s":
            return [Leaf(self.label, f"{_number(value)} s ({duration(value)})")]
        return [Leaf(self.label, f"{_number(value)} {self.unit}".strip())]


class Text(Field):
    widget = "text"

    def to_form(self, value: str) -> dict[str, str]:
        return {self.name: value}

    def from_form(self, form: Form) -> str:
        return _text(form.get(self.name, ""))

    def leaves(self, value: str) -> list[Leaf]:
        return [Leaf(self.label, value, long=True)]


class Hosts(Text):
    """A list of host names, edited as one per line."""

    def to_form(self, value: tuple[str, ...]) -> dict[str, str]:
        return {self.name: "\n".join(value)}

    def from_form(self, form: Form) -> list[str]:
        return form.get(self.name, "").replace(",", " ").split()

    def leaves(self, value: tuple[str, ...]) -> list[Leaf]:
        return [Leaf(self.label, "\n".join(value), long=True)]


class Switch(Field):
    """On or off, as a checkbox."""

    widget = "switch"

    def to_form(self, value: bool) -> dict[str, str]:
        return {self.name: "on" if value else ""}

    def from_form(self, form: Form) -> bool:
        return form.get(self.name) == "on"

    def leaves(self, value: bool) -> list[Leaf]:
        return [Leaf(self.label, "on" if value else "off")]


@dataclass(frozen=True)
class Choice(Field):
    """One of fixed values, as a dropdown; `choices` are (value, label) pairs."""

    choices: tuple[tuple[str, str], ...] = ()

    widget: ClassVar[str] = "choice"

    def to_form(self, value: str) -> dict[str, str]:
        return {self.name: str(value)}

    def from_form(self, form: Form) -> str:
        return form.get(self.name, "").strip()

    def leaves(self, value: str) -> list[Leaf]:
        return [Leaf(self.label, dict(self.choices).get(value, str(value)))]


class BillingChoice(Choice):
    """The billing dropdown, with a warning about API keys missing on the server."""

    widget = "billing"


class PerType(Field):
    """A value for each regular agent type."""

    def key(self, kind: str) -> str:
        return f"{self.name}.{kind}"


class TypeWeights(PerType):
    """A weight per agent type, entered in any scale and shown as percentages."""

    widget = "type_weights"

    def to_form(self, value: Mapping[str, float]) -> dict[str, str]:
        return {self.key(kind): _number(round(value[kind] * 100, 1)) for kind in REGULAR_TYPES}

    def from_form(self, form: Form) -> dict[str, str]:
        return {str(kind): form.get(self.key(kind), "").strip() for kind in REGULAR_TYPES}

    def leaves(self, value: Mapping[str, float]) -> list[Leaf]:
        return [
            Leaf(f"{self.label}: {kind}", f"{_number(round(value[kind] * 100, 1))}%")
            for kind in REGULAR_TYPES
        ]


class TypeTexts(PerType):
    """A text per agent type."""

    widget = "type_texts"

    def to_form(self, value: Mapping[str, str]) -> dict[str, str]:
        return {self.key(kind): value[kind] for kind in REGULAR_TYPES}

    def from_form(self, form: Form) -> dict[str, str]:
        return {str(kind): _text(form.get(self.key(kind), "")) for kind in REGULAR_TYPES}

    def leaves(self, value: Mapping[str, str]) -> list[Leaf]:
        return [Leaf(f"{self.label}: {kind}", value[kind], long=True) for kind in REGULAR_TYPES]


class Model(Field):
    """One harness and model."""

    widget = "model"
    parts: ClassVar[tuple[str, ...]] = ("harness", "model")

    def to_form(self, value: ModelRef) -> dict[str, str]:
        return {f"{self.name}.harness": value.harness, f"{self.name}.model": value.model}

    def from_form(self, form: Form) -> dict[str, str]:
        return {part: form.get(f"{self.name}.{part}", "").strip() for part in self.parts}

    def leaves(self, value: ModelRef) -> list[Leaf]:
        return [Leaf(self.label, f"{value.harness} {value.model}")]


class Models(Model):
    """The weighted list of models: one numbered row of form fields per model."""

    widget = "models"
    parts = ("harness", "model", "weight")

    def to_form(self, value: tuple[ModelChoice, ...]) -> dict[str, str]:
        form = {}
        for index, choice in enumerate(value):
            form[f"{self.name}.{index}.harness"] = choice.harness
            form[f"{self.name}.{index}.model"] = choice.model
            form[f"{self.name}.{index}.weight"] = _number(choice.weight)
        return form

    def numbered_rows(self, form: Form) -> list[tuple[int, dict[str, str]]]:
        """The rows present in a form, in order, each with its number."""
        pattern = re.compile(rf"{re.escape(self.name)}\.(\d+)\.\w+")
        numbers = sorted({int(match[1]) for key in form if (match := pattern.fullmatch(key))})
        return [
            (n, {part: form.get(f"{self.name}.{n}.{part}", "").strip() for part in self.parts})
            for n in numbers
        ]

    def from_form(self, form: Form) -> list[dict[str, str]]:
        return [row for _, row in self.numbered_rows(form)]

    def leaves(self, value: tuple[ModelChoice, ...]) -> list[Leaf]:
        lines = [f"{m.harness} {m.model}, weight {_number(m.weight)}" for m in value]
        return [Leaf(self.label, "\n".join(lines), long=True)]


@dataclass(frozen=True)
class Group:
    title: str
    fields: tuple[Field, ...]

    @property
    def anchor(self) -> str:
        return "section-" + self.title.lower().replace(" ", "-")


GROUPS = (
    Group(
        "Swarm",
        (
            Text(
                "goal",
                "What the swarm researches. Every agent is given this text; "
                "the swarm cannot run without it.",
            ),
            Field("concurrency", "How many agents run at the same time."),
            Field(
                "spend_cap_usd",
                "No agents are spawned once the list-price spend of all agents reaches this. "
                "Empty for no limit.",
                placeholder="no limit",
            ),
            Field(
                "pause_after_failures",
                "The swarm pauses itself when this many agents in a row fail, eg. because the "
                "harness is not logged in or has reached its usage limit.",
            ),
        ),
    ),
    Group(
        "Agent types",
        (
            TypeWeights(
                "type_probabilities",
                "How often each type is spawned. Enter relative weights in any scale: "
                "they are scaled to add up to 100%.",
                mentions=("type probability", "The probability of"),
            ),
            TypeTexts(
                "type_objectives",
                "What an agent of each type is told to pursue.",
                rows=3,
                mentions=("The objective of",),
            ),
            Field(
                "min_reports_for_prior_types",
                "Until the swarm has this many reports, every agent is an Independent one.",
            ),
        ),
    ),
    Group(
        "Report sampling",
        (
            Field(
                "subset_size",
                "How many prior reports a Compound or Criticize agent starts with. "
                "It can fetch more along their citations.",
            ),
            Field(
                "new_report_boost",
                "Multiplies the chance of each of the newest reports to be picked, "
                "on top of your own boost of a report. 1 treats new and old alike.",
            ),
            Field("new_report_count", "How many of the newest reports get the new report boost."),
        ),
    ),
    Group(
        "Assignments",
        (
            Switch(
                "several_assignments",
                "When the rolls of several assignments hit a new agent: on, it receives all of "
                "them; off, one of them, chosen at random. Also switched on the Assignments page.",
            ),
        ),
    ),
    Group(
        "Budgets",
        (
            Field(
                "cost_budget_usd",
                "List-price cost of the tokens an agent may use before it has to wrap up. "
                "Empty for no limit.",
                placeholder="no limit",
            ),
            Field(
                "time_budget_s",
                "How long an agent may run before it has to wrap up. Empty for no limit.",
                placeholder="no limit",
            ),
            Field(
                "grace_cost_usd",
                "What an agent that ran out of budget may still spend on writing up its report. "
                "Only used with a cost budget.",
            ),
            Field(
                "grace_time_s",
                "How long an agent that ran out of budget has to write up its report "
                "before it is stopped. Only used with a time budget.",
            ),
        ),
    ),
    Group(
        "Models",
        (
            Models(
                "models",
                "Each new agent draws its harness and model from this list, "
                "in proportion to the weights.",
                mentions=(
                    "Every model needs",
                    "At least one model needs",
                    "The weight of",
                    "is listed more than once",
                    "A model",
                ),
            ),
            Model("checker_model", "Checks every agent's proposed directions for duplicates."),
            Field(
                "checker_time_s",
                "A check that takes longer is given up, and the agent's first direction "
                "is accepted unchecked.",
            ),
            Model(
                "overview_model",
                "Writes the overview of all reports when you ask for one on the Reports page. "
                "It has the budgets of any agent.",
            ),
            BillingChoice(
                "billing",
                "Subscription: agents use your Claude or ChatGPT plan, through your login or "
                "CLAUDE_CODE_OAUTH_TOKEN, and count against its usage limits. API: agents use "
                "ANTHROPIC_API_KEY or CODEX_API_KEY from the server's environment, and every "
                "token is billed at API prices.",
                choices=(("subscription", "Subscription"), ("api", "API key")),
            ),
        ),
    ),
    Group(
        "GPU",
        (
            Field("gpu_limit_mb", "The most GPU memory one agent may hold at a time."),
            Field(
                "fake_gpu_mb",
                "Size of the simulated GPU that agents share when the node has no real one. "
                "Read when the server starts.",
            ),
        ),
    ),
    Group(
        "Network",
        (
            Hosts(
                "network_allowlist",
                "The hosts that agents in Docker sandboxes can reach, one per line; a name "
                "includes its subdomains. A change applies at once, also to agents at work. "
                "What an agent was denied is listed in its logs/denied-hosts.log.",
                rows=10,
            ),
        ),
    ),
    Group(
        "Storage",
        (
            Field(
                "max_report_mb",
                "A submitted report folder (text, assets and code) above this size is refused.",
            ),
            Switch(
                "delete_workspaces",
                "An agent's report, code and assets are kept with the reports. When it is done, "
                "its workspace with the copies of the reports it was given, datasets and "
                "checkpoints is deleted; a failed agent keeps its own files, without the copies "
                "of reports. Logs are always kept.",
            ),
        ),
    ),
    Group(
        "Prompts",
        (
            Text(
                "agent_instructions",
                "The start of every agent's prompt. The research goal, the objective of the "
                "agent's type, the instructions of the assignments it received and the budget, "
                "if there is one, follow it.",
                rows=16,
            ),
            Text(
                "checker_prompt",
                "The instructions of the duplicate checker. The proposed directions follow it.",
                rows=16,
            ),
            Text(
                "overview_prompt",
                "The instructions of the overview agent. The research goal, your message for "
                "the overview, the number of reports and the budget, if there is one, follow it.",
                rows=16,
            ),
        ),
    ),
)
FIELDS = tuple(field for group in GROUPS for field in group.fields)


def hidden_fields(real_gpu: bool) -> frozenset[str]:
    """The fields the page leaves out: the GPU settings on a node without a GPU, and the size
    of the fake GPU, which only stands in for a missing one, on a node with a GPU."""
    return frozenset({"fake_gpu_mb"} if real_gpu else {"gpu_limit_mb", "fake_gpu_mb"})


def shown_groups(hidden: frozenset[str]) -> list[Group]:
    """`GROUPS` without the `hidden` fields, and without the groups left empty."""
    groups = (Group(g.title, tuple(f for f in g.fields if f.name not in hidden)) for g in GROUPS)
    return [group for group in groups if group.fields]


def to_form(settings: Settings) -> dict[str, str]:
    """The form fields that show `settings`."""
    form: dict[str, str] = {}
    for field in FIELDS:
        form |= field.to_form(getattr(settings, field.name))
    return form


def from_form(form: Form, base: Settings, hidden: frozenset[str] = frozenset()) -> dict[str, Any]:
    """The settings document of a form post that was filled in from `base`.

    A field left as the form showed it keeps its exact value in `base`, so the rounding
    of displayed numbers never changes a setting; so does a field the form did not show.
    """
    document = base.to_dict()
    shown = to_form(base)
    for field in FIELDS:
        if field.name in hidden:
            continue
        entered = field.from_form(form)
        if entered != field.from_form(shown):
            document[field.name] = entered
    return document


def assign_problems(problems: list[str]) -> list[tuple[str, Field | None]]:
    """Each problem with the field it is about, where that can be told."""
    return [
        (problem, next((field for field in FIELDS if field.concerns(problem)), None))
        for problem in problems
    ]


def _number(value: float) -> str:
    return format(value, ".12g")


def _text(value: str) -> str:
    """Submitted text with the line ends browsers send turned back into newlines."""
    return value.replace("\r\n", "\n").strip()
