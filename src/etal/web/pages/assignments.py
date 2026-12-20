"""The Assignments page: queue agents of a chosen type with a message and picked reports.

Queued assignments are spawned by the orchestrator before random agents, as slots free up.
The page also lists every assignment with the agents spawned for it, and cancels the rest.
"""

from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from etal.settings import current_settings
from etal.storage import (
    REGULAR_TYPES,
    TERMINAL_STATUSES,
    Agent,
    AgentType,
    Assignment,
    ReportSummary,
    ReportType,
    Storage,
)
from etal.web.markdown import render_markdown
from etal.web.ui import NavEntry, form_lists, get_storage, render

NAV = NavEntry("Assignments", "/assignments", order=30)
router = APIRouter(prefix="/assignments")

MAX_COUNT = 50
ANCHORS = {"type": "field-type", "count": "count", "message": "message", "report": "picker"}
"""Where the form shows each field that a problem can be about."""
REPORT_TYPES = frozenset({AgentType.COMPOUND, AgentType.CRITICIZE})


@dataclass
class Draft:
    """The values of the queue form, as entered."""

    type: str = AgentType.INDEPENDENT
    count: str = "1"
    message: str = ""
    report_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Entry:
    """An assignment in the list, with its picked reports and the agents spawned for it."""

    assignment: Assignment
    reports: list[ReportSummary]
    agents: list[Agent]

    @property
    def active(self) -> bool:
        return self.assignment.remaining > 0 or any(
            agent.status not in TERMINAL_STATUSES for agent in self.agents
        )


@router.get("")
async def assignments_page(
    request: Request, report: Annotated[list[str] | None, Query()] = None, queued: int | None = None
) -> HTMLResponse:
    """The page; `report` preselects reports, `queued` names the assignment just queued."""
    storage = get_storage(request)
    reports = _reports(storage)
    picked = list(dict.fromkeys(report or ()))
    draft = Draft(
        type=AgentType.COMPOUND if picked else AgentType.INDEPENDENT,
        report_ids=[report_id for report_id in picked if report_id in reports],
    )
    problems = [(_missing(report_id), "report") for report_id in picked if report_id not in reports]
    return _page(request, storage, reports, draft, problems, queued=queued)


@router.post("")
async def queue(request: Request) -> Any:
    """Queue an assignment, or show the form again with what to fix."""
    storage = get_storage(request)
    reports = _reports(storage)
    fields = await form_lists(request)
    draft = Draft(
        type=fields.get("type", [""])[-1],
        count=fields.get("count", [""])[-1].strip(),
        message=fields.get("message", [""])[-1].strip(),
        report_ids=list(dict.fromkeys(fields.get("report", []))),
    )
    problems = _problems(draft, reports)
    if problems:
        return _page(request, storage, reports, draft, problems, status_code=422)
    assignment = storage.create_assignment(
        agent_type=AgentType(draft.type),
        count=int(draft.count),
        message=draft.message,
        report_ids=draft.report_ids,
    )
    return RedirectResponse(f"{router.prefix}?queued={assignment.id}", status_code=303)


@router.get("/list")
async def assignment_list(request: Request) -> HTMLResponse:
    """The list alone, polled by htmx while anything is waiting or running."""
    storage = get_storage(request)
    return render(request, "assignments/_list.html", _list_context(storage, _reports(storage)))


@router.post("/{assignment_id}/cancel")
async def cancel(request: Request, assignment_id: int) -> Any:
    """Spawn no more agents for an assignment; htmx gets the list back, a plain form a redirect."""
    storage = get_storage(request)
    if storage.cancel_assignment(assignment_id) is None:
        raise HTTPException(404, "no such assignment")
    if request.headers.get("hx-request"):
        return render(request, "assignments/_list.html", _list_context(storage, _reports(storage)))
    return RedirectResponse(router.prefix, status_code=303)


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
    problems: list[tuple[str, str]],
    queued: int | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    settings, _ = current_settings(storage)
    context = {
        "draft": draft,
        "problems": problems,
        "field_problems": _by_field(problems),
        "anchors": ANCHORS,
        "types": REGULAR_TYPES,
        "report_types": REPORT_TYPES,
        "objectives": settings.type_objectives,
        "subset_size": settings.subset_size,
        "running": settings.running,
        "max_count": MAX_COUNT,
        "picks": [(r, render_markdown(r.id, r.abstract)) for r in reports.values()],
        "queued": storage.get_assignment(queued) if queued is not None else None,
        **_list_context(storage, reports),
    }
    response = render(request, "assignments/page.html", context)
    response.status_code = status_code
    return response


def _list_context(storage: Storage, reports: dict[str, ReportSummary]) -> dict[str, Any]:
    agents = storage.agents_by_assignment()
    entries = [
        Entry(
            assignment,
            [reports[report_id] for report_id in assignment.report_ids if report_id in reports],
            agents.get(assignment.id, []),
        )
        for assignment in reversed(storage.list_assignments())
    ]
    return {
        "entries": entries,
        "active": any(entry.active for entry in entries),
        "reports_by_id": reports,
    }


def _problems(draft: Draft, reports: dict[str, ReportSummary]) -> list[tuple[str, str]]:
    """What keeps the draft from being queued, each phrased so the human can fix it, with the
    field it is about.

    Unknown reports are also dropped from the draft, as the form cannot show them.
    """
    problems = []
    if draft.type not in REGULAR_TYPES:
        problems.append(
            ("Choose the type of the agents: independent, compound or criticize.", "type")
        )
    if not (draft.count.isdigit() and 1 <= int(draft.count) <= MAX_COUNT):
        problems.append(
            (f"The number of agents must be a whole number from 1 to {MAX_COUNT}.", "count")
        )
    if not draft.message:
        problems.append(("Write a message for the agents: what should they look into?", "message"))
    if draft.report_ids and draft.type == AgentType.INDEPENDENT:
        problems.append(
            (
                "Independent agents get no prior reports. Choose compound or criticize to give"
                " them the selected reports, or deselect them.",
                "type",
            )
        )
    problems += [
        (_missing(report_id), "report")
        for report_id in draft.report_ids
        if report_id not in reports
    ]
    draft.report_ids = [report_id for report_id in draft.report_ids if report_id in reports]
    return problems


def _by_field(problems: list[tuple[str, str]]) -> dict[str, list[str]]:
    by_field: dict[str, list[str]] = {}
    for problem, name in problems:
        by_field.setdefault(name, []).append(problem)
    return by_field


def _missing(report_id: str) -> str:
    return f"There is no report {report_id!r}; it was left out of the selection."
