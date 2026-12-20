"""The Settings form as data: its fields in groups, their form encoding and their display.

A `Field` describes one attribute of `Settings`: `widget` names the macro in
`templates/settings/_widgets.html` that draws it, `hint` is the text of its tooltip,
`to_form` and `from_form` translate between its value and flat form fields, `leaves` are its
human-readable values in a revision. A new setting is one more entry in `GROUPS`.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from etal.settings import LABELS, AgentType, ModelChoice, ModelRef, Settings
from etal.web.ui import duration, usd

_UNIT = re.compile(r"(.*) \((USD|s|MB)\)")
_TYPE_PROBLEM = re.compile(r"Agent type (\d+):")

Form = Mapping[str, str]


@dataclass(frozen=True)
class Leaf:
    """One displayed value of a revision; `long` ones are compared line by line. `hint` is the
    tooltip text of the first value of a setting."""

    label: str
    text: str
    long: bool = False
    hint: str = ""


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
    # Drawn across the group under its title, which stands for the label.
    wide: ClassVar[bool] = False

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

    def row_of(self, problem: str) -> int | None:
        """The 1-based row of a list field that a problem is about, which shows it itself."""
        return None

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


class TypeChoice(Field):
    """One of the agent types listed in the form, as a dropdown."""

    widget = "type_choice"

    def names(self, form: Form) -> list[str]:
        """The names of the types in the form, in order."""
        return [row["name"] for _, row in AGENT_TYPES.numbered_rows(form) if row["name"]]

    def to_form(self, value: str) -> dict[str, str]:
        return {self.name: value}

    def from_form(self, form: Form) -> str:
        return form.get(self.name, "").strip()

    def leaves(self, value: str) -> list[Leaf]:
        return [Leaf(self.label, value)]


class Rows(Field):
    """A list of records: one numbered set of form fields `<name>.<n>.<part>` per record.
    `hints` are the tooltip texts of its parts, and of the columns it shows besides them."""

    parts: ClassVar[tuple[str, ...]] = ()
    hints: ClassVar[dict[str, str]] = {}

    def numbered_rows(self, form: Form) -> list[tuple[int, dict[str, str]]]:
        """The rows present in a form, in order, each with its number."""
        pattern = re.compile(rf"{re.escape(self.name)}\.(\d+)\.\w+")
        numbers = sorted({int(match[1]) for key in form if (match := pattern.fullmatch(key))})
        return [
            (n, {part: _text(form.get(f"{self.name}.{n}.{part}", "")) for part in self.parts})
            for n in numbers
        ]

    def from_form(self, form: Form) -> list[dict[str, str]]:
        return [row for _, row in self.numbered_rows(form)]


class AgentTypes(Rows):
    """The editable list of agent types, one card per type. A problem about one type names
    its position, and is shown on its card."""

    widget = "agent_types"
    wide = True
    parts = ("name", "instruction", "weight", "reports", "min_reports")
    hints: ClassVar[dict[str, str]] = {
        "name": "Lower-case letters, digits and hyphens. It starts the ids of the type's "
        "reports. Agents and reports of a renamed type keep the old name.",
        "weight": "How often this type is drawn, relative to the other types; the share next "
        "to it is the result. A type of weight 0 is not spawned.",
        "reports": "How many prior reports an agent of this type is given, sampled from all "
        "reports (fewer if there are fewer). It can fetch more along their citations.",
        "min_reports": "How many reports must exist before agents of this type are spawned.",
        "instruction": "The objective of agents of this type. Their prompt gives it after the "
        "agent instructions and the research goal.",
    }

    def to_form(self, value: tuple[AgentType, ...]) -> dict[str, str]:
        form = {}
        for index, kind in enumerate(value):
            form[f"{self.name}.{index}.name"] = kind.name
            form[f"{self.name}.{index}.instruction"] = kind.instruction
            form[f"{self.name}.{index}.weight"] = _number(kind.weight)
            form[f"{self.name}.{index}.reports"] = str(kind.reports)
            form[f"{self.name}.{index}.min_reports"] = str(kind.min_reports)
        return form

    def concerns(self, problem: str) -> bool:
        return super().concerns(problem) or self.row_of(problem) is not None

    def row_of(self, problem: str) -> int | None:
        match = _TYPE_PROBLEM.match(problem)
        return int(match[1]) if match else None

    def row_problems(self, problems: list[str], row: int) -> list[str]:
        return [problem for problem in problems if self.row_of(problem) == row]

    def leaves(self, value: tuple[AgentType, ...]) -> list[Leaf]:
        """The names in order, then per type its numbers and its instruction, labelled by its
        name, so a renamed type shows as one removed and one added."""
        leaves = [Leaf(self.label, ", ".join(kind.name for kind in value))]
        for kind in value:
            leaves.append(
                Leaf(
                    f"Agent type {kind.name}",
                    f"weight {_number(kind.weight)}, {_count(kind.reports, 'prior report')}, "
                    f"spawned from {_count(kind.min_reports, 'report')}",
                )
            )
            leaves.append(Leaf(f"Agent type {kind.name}: instruction", kind.instruction, True))
        return leaves


def _describe_model(ref: ModelRef) -> str:
    parts = [f"{ref.harness} {ref.model}"]
    if ref.effort:
        parts.append(f"effort {ref.effort}")
    if ref.subagent_model:
        parts.append(f"sub-agent model {ref.subagent_model}")
    if ref.subagent_effort:
        parts.append(f"sub-agent effort {ref.subagent_effort}")
    return ", ".join(parts)


class Model(Field):
    """A model and its defaults for delegated work."""

    widget = "model"
    parts: ClassVar[tuple[str, ...]] = (
        "harness",
        "model",
        "effort",
        "subagent_model",
        "subagent_effort",
    )
    hints: ClassVar[dict[str, str]] = {
        "harness": "The program that runs the agent. Choose claude for Claude Code, codex for "
        "Codex CLI or fake for a scripted agent.",
        "model": "The model the agent uses. Choose other… to type a model ID. For fake, "
        "choose the behaviour to simulate.",
        "effort": "How much reasoning to request. Higher effort can take longer and cost more. "
        "Default leaves the choice to the CLI.",
        "subagent_model": "Default model for work the agent delegates through the same CLI. "
        "Individual sub-agents can override it. Default leaves the choice to the CLI.",
        "subagent_effort": "Reasoning effort to request for delegated work. Sub-agents can "
        "override it. Default leaves the choice to the CLI.",
    }

    def values(self, form: Form) -> dict[str, str]:
        return {part: form.get(f"{self.name}.{part}", "") for part in self.parts}

    def to_form(self, value: ModelRef) -> dict[str, str]:
        return {f"{self.name}.{part}": getattr(value, part) for part in self.parts}

    def from_form(self, form: Form) -> dict[str, str]:
        return {part: value.strip() for part, value in self.values(form).items()}

    def leaves(self, value: ModelRef) -> list[Leaf]:
        return [Leaf(self.label, _describe_model(value))]


class Models(Rows):
    """The weighted list of models: one numbered row of form fields per model."""

    widget = "models"
    parts = (*Model.parts, "weight")
    hints: ClassVar[dict[str, str]] = {
        **Model.hints,
        "weight": "How often this model is drawn, relative to the other rows.",
        "share": "The share of new agents that get this model, from the weights.",
    }

    def to_form(self, value: tuple[ModelChoice, ...]) -> dict[str, str]:
        form = {}
        for index, choice in enumerate(value):
            form |= Model(f"{self.name}.{index}").to_form(choice)
            form[f"{self.name}.{index}.weight"] = _number(choice.weight)
        return form

    def leaves(self, value: tuple[ModelChoice, ...]) -> list[Leaf]:
        lines = [f"{_describe_model(m)}, weight {_number(m.weight)}" for m in value]
        return [Leaf(self.label, "\n".join(lines), long=True)]


@dataclass(frozen=True)
class Group:
    title: str
    fields: tuple[Field, ...]

    @property
    def anchor(self) -> str:
        return "section-" + self.title.lower().replace(" ", "-")


AGENT_TYPES = AgentTypes(
    "agent_types",
    "Each new agent is given one of these types, drawn in proportion to the weights among the "
    "types that have enough reports to be spawned. Add, change or remove types freely.",
    rows=3,
    mentions=("at least one agent type",),
)

GROUPS = (
    Group(
        "Swarm",
        (
            Text(
                "goal",
                "What the swarm researches. Every agent is given this text; "
                "the swarm cannot run without it.",
            ),
            Field(
                "concurrency",
                "How many research agents run at the same time. Overviews you ask for do not "
                "count.",
            ),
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
            AGENT_TYPES,
            TypeChoice(
                "fallback_type",
                "When every direction an agent proposes duplicates prior research, it continues "
                "as an agent of this type, with the closest reports the duplicate checker named.",
            ),
        ),
    ),
    Group(
        "Report sampling",
        (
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
                "CLAUDE_CODE_OAUTH_TOKEN, and count against its usage limits. API key: agents use "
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
                "When an agent is done, its workspace is deleted: datasets, checkpoints and the "
                "copies of the reports it was given. Its report, code and assets stay with the "
                "reports, logs are always kept, and a failed agent keeps its own files.",
            ),
        ),
    ),
    Group(
        "Prompts",
        (
            Text(
                "agent_instructions",
                "The start of every researcher's prompt. The research goal, the instruction of the "
                "agent's type, the instructions of the assignments it received and the budget, "
                "if there is one, follow it.",
                rows=16,
            ),
            Switch(
                "encourage_delegation",
                "Append the delegation prompt to each new researcher's instructions. Turning "
                "this off still allows delegation. Codex does not report sub-agent usage.",
            ),
            Text(
                "delegation_prompt",
                "How to divide work between the researcher and a sub-agent. You can edit "
                "and save this text even when Encourage delegation is off.",
                rows=6,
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


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _number(value: float) -> str:
    return format(value, ".12g")


def _text(value: str) -> str:
    """Submitted text with the line ends browsers send turned back into newlines."""
    return value.replace("\r\n", "\n").strip()
