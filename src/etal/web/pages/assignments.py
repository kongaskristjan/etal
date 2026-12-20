"""The Assignments page: promote an instruction to a share of the future agents.

An assignment is an instruction with the probability that a new agent receives it, optionally
a maximum number of agents, picked reports and an agent type it is limited to. The page
creates them, lists them with the agents that received them, changes their probability and
maximum, stops them, and switches whether one agent can receive several.
"""

import dataclasses
import math
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from etal.settings import Settings, current_settings
from etal.storage import (
    TERMINAL_STATUSES,
    Agent,
    Assignment,
    ReportSummary,
    ReportType,
    Storage,
)
from etal.web.markdown import render_markdown
from etal.web.swarm import save_checked
from etal.web.ui import NavEntry, form_lists, form_values, get_storage, render

NAV = NavEntry("Assignments", "/assignments", order=30)
router = APIRouter(prefix="/assignments")

DEFAULT_PERCENT = "25"
ANCHORS = {
    "instruction": "instruction",
    "probability": "probability",
    "max_agents": "max-agents",
    "type": "field-type",
    "report": "picker",
}
"""Where the form shows each field that a problem can be about."""

Problems = list[tuple[str, str]]


def type_names(settings: Settings) -> list[str]:
    """The agent types an assignment can be limited to."""
    return [str(kind) for kind in settings.type_probabilities]


@dataclass
class Draft:
    """The values of the form, as entered; an empty `type` is any type."""

    instruction: str = ""
    probability: str = DEFAULT_PERCENT
    max_agents: str = ""
    type: str = ""
    report_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Entry:
    """An assignment in the list, with its picked reports and the agents that received it."""

    assignment: Assignment
    reports: list[ReportSummary]
    agents: list[Agent]
    type_exists: bool

    @property
    def state(self) -> str:
        """`active`, `full` (reached its maximum) or `stopped`."""
        a = self.assignment
        return "stopped" if a.stopped_at else ("full" if a.full else "active")

    @property
    def running_agents(self) -> bool:
        return any(agent.status not in TERMINAL_STATUSES for agent in self.agents)


@dataclass(frozen=True)
class Edit:
    """The change form of one listed assignment, as entered, with its problems."""

    assignment_id: int
    probability: str
    max_agents: str
    problems: Problems


def percent(probability: float) -> str:
    return format(probability * 100, ".4g")


@router.get("")
async def assignments_page(
    request: Request,
    report: Annotated[list[str] | None, Query()] = None,
    created: int | None = None,
) -> HTMLResponse:
    """The page; `report` preselects reports, `created` names the assignment just created."""
    storage = get_storage(request)
    reports = _reports(storage)
    picked = list(dict.fromkeys(report or ()))
    draft = Draft(report_ids=[report_id for report_id in picked if report_id in reports])
    problems = [(_missing(report_id), "report") for report_id in picked if report_id not in reports]
    return _page(request, storage, reports, draft, problems, created=created)


@router.post("")
async def create(request: Request) -> Any:
    """Create an assignment, or show the form again with what to fix."""
    storage = get_storage(request)
    settings, _ = current_settings(storage)
    reports = _reports(storage)
    fields = await form_lists(request)
    draft = Draft(
        instruction=fields.get("instruction", [""])[-1].strip(),
        probability=fields.get("probability", [""])[-1].strip(),
        max_agents=fields.get("max_agents", [""])[-1].strip(),
        type=fields.get("type", [""])[-1],
        report_ids=list(dict.fromkeys(fields.get("report", []))),
    )
    probability, max_agents, problems = _limits(draft.probability, draft.max_agents)
    if not draft.instruction:
        problems.insert(
            0, ("Write the instruction: what should the agents look into?", "instruction")
        )
    if draft.type and draft.type not in type_names(settings):
        problems.append((f"There is no agent type {draft.type!r}; choose one or any.", "type"))
    problems += [(_missing(r), "report") for r in draft.report_ids if r not in reports]
    draft.report_ids = [r for r in draft.report_ids if r in reports]
    if problems:
        return _page(request, storage, reports, draft, problems, status_code=422)
    assignment = storage.create_assignment(
        instruction=draft.instruction,
        probability=probability,
        max_agents=max_agents,
        agent_type=draft.type or None,
        report_ids=draft.report_ids,
    )
    return RedirectResponse(f"{router.prefix}?created={assignment.id}", status_code=303)


@router.get("/list")
async def assignment_list(request: Request) -> HTMLResponse:
    """The list alone, polled by htmx while an assignment is active or its agents work."""
    return _list(request, get_storage(request))


@router.post("/several")
async def several(request: Request) -> Any:
    """Switch whether one agent can receive several assignments (a settings revision)."""
    storage = get_storage(request)
    settings, _ = current_settings(storage)
    on = (await form_values(request)).get("several") == "on"
    save_checked(storage, dataclasses.replace(settings, several_assignments=on))
    if request.headers.get("hx-request"):
        return render(request, "assignments/_several.html", {"several": on})
    return RedirectResponse(router.prefix, status_code=303)


@router.post("/{assignment_id}")
async def change(request: Request, assignment_id: int) -> Any:
    """Change the probability and the maximum of an assignment that is not stopped."""
    storage = get_storage(request)
    assignment = _require(storage, assignment_id)
    form = await form_values(request)
    entered = form.get("probability", "").strip(), form.get("max_agents", "").strip()
    probability, max_agents, problems = _limits(*entered)
    if assignment.stopped_at:
        problems.insert(0, ("The assignment is stopped; create a new one instead.", "probability"))
    if max_agents is not None and max_agents < assignment.received:
        problems.append(
            (
                f"{assignment.received} agents already received it: the maximum cannot be "
                "lower. Stop the assignment to give it to no more agents.",
                "max_agents",
            )
        )
    if problems:
        edit = Edit(assignment_id, *entered, problems)
        return _list(request, storage, edit=edit, status_code=422)
    storage.change_assignment(assignment_id, probability=probability, max_agents=max_agents)
    return _list_or_redirect(request, storage)


@router.post("/{assignment_id}/stop")
async def stop(request: Request, assignment_id: int) -> Any:
    """No further agent receives the assignment; htmx gets the list back, a form a redirect."""
    storage = get_storage(request)
    _require(storage, assignment_id)
    storage.stop_assignment(assignment_id)
    return _list_or_redirect(request, storage)


def _require(storage: Storage, assignment_id: int) -> Assignment:
    assignment = storage.get_assignment(assignment_id)
    if assignment is None:
        raise HTTPException(404, "no such assignment")
    return assignment


def _list_or_redirect(request: Request, storage: Storage) -> Any:
    if request.headers.get("hx-request"):
        return _list(request, storage)
    return RedirectResponse(router.prefix, status_code=303)


def _list(
    request: Request, storage: Storage, edit: Edit | None = None, status_code: int = 200
) -> HTMLResponse:
    settings, _ = current_settings(storage)
    context = _list_context(storage, settings, _reports(storage)) | {"edit": edit}
    response = render(request, "assignments/_list.html", context)
    response.status_code = status_code
    return response


def _reports(storage: Storage) -> dict[str, ReportSummary]:
    """Every report agents can be given (no overviews) by id, newest first."""
    return {
        summary.id: summary
        for summary in reversed(storage.list_report_summaries())
        if summary.type != ReportType.OVERVIEW
    }


def _page(
    request: Request,
    storage: Storage,
    reports: dict[str, ReportSummary],
    draft: Draft,
    problems: Problems,
    created: int | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings, _ = current_settings(storage)
    context = {
        "draft": draft,
        "problems": problems,
        "field_problems": _by_field(problems),
        "anchors": ANCHORS,
        "types": type_names(settings),
        "objectives": settings.type_objectives,
        "subset_size": settings.subset_size,
        "running": settings.running,
        "several": settings.several_assignments,
        "picks": [(r, render_markdown(r.id, r.abstract)) for r in reports.values()],
        "created": storage.get_assignment(created) if created is not None else None,
        "edit": None,
        **_list_context(storage, settings, reports),
    }
    response = render(request, "assignments/page.html", context)
    response.status_code = status_code
    return response


def _list_context(
    storage: Storage, settings: Settings, reports: dict[str, ReportSummary]
) -> dict[str, Any]:
    agents = storage.agents_by_assignment()
    types = type_names(settings)
    entries = [
        Entry(
            assignment,
            [reports[report_id] for report_id in assignment.report_ids if report_id in reports],
            agents.get(assignment.id, []),
            assignment.agent_type is None or assignment.agent_type in types,
        )
        for assignment in reversed(storage.list_assignments())
    ]
    live = any(entry.running_agents or entry.state == "active" for entry in entries)
    return {"entries": entries, "live": live, "reports_by_id": reports, "percent": percent}


def _limits(probability: str, max_agents: str) -> tuple[float, int | None, Problems]:
    """The probability (a percentage) and the maximum as entered, parsed, with their
    problems."""
    problems = []
    try:
        value = float(probability.removesuffix("%"))
    except ValueError:
        value = math.nan
    if not 0 <= value <= 100:
        problems.append(("The probability must be a number from 0 to 100.", "probability"))
    limit = None
    if max_agents:
        if max_agents.isdigit() and int(max_agents) >= 1:
            limit = int(max_agents)
        else:
            problems.append(
                (
                    "The maximum must be a whole number of 1 or more, or empty for no maximum.",
                    "max_agents",
                )
            )
    return value / 100, limit, problems


def _by_field(problems: Problems) -> dict[str, list[str]]:
    by_field: dict[str, list[str]] = {}
    for problem, name in problems:
        by_field.setdefault(name, []).append(problem)
    return by_field


def _missing(report_id: str) -> str:
    return f"There is no report {report_id!r}; it was left out of the selection."
