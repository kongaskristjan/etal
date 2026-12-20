"""The Reports page: the filterable list, the report view, its files and the human boost;
adding a seed report from a folder, and asking for an overview of all reports."""

import math
import mimetypes
from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response

from etal.orchestrator.loop import LaunchError
from etal.reports.seed import import_seed
from etal.settings import current_settings
from etal.storage import (
    TERMINAL_STATUSES,
    Agent,
    Citation,
    CitationType,
    ReportSummary,
    SpecialType,
    Storage,
)
from etal.web import report_files
from etal.web.markdown import IFRAME_SANDBOX, render_markdown, render_report
from etal.web.seed_upload import MAX_UPLOAD_FILES, receive_seed
from etal.web.ui import (
    WEB_DIR,
    NavEntry,
    form_values,
    get_storage,
    multiplier,
    render,
    type_choices,
)

NAV = NavEntry("Reports", "/reports", order=10)
router = APIRouter(prefix="/reports")

MAX_TEXT_BYTES = 512_000
SEED_EXAMPLE = WEB_DIR / "examples" / "seed-baseline"

# Cited-by counts in display order, named from the cited report's point of view.
CITED_BY_LABELS = {
    CitationType.REPRODUCES: "reproduced",
    CitationType.CONTRADICTS: "contradicted",
    CitationType.BUILDS_UPON: "built upon",
    CitationType.EXPLAINS: "explained",
    CitationType.REUSES: "reused",
    CitationType.RELATES: "related",
    CitationType.OTHER: "other",
}


@dataclass(frozen=True)
class Row:
    report: ReportSummary
    cost_usd: float | None
    abstract_html: str
    cites: list[tuple[ReportSummary, list[CitationType]]]
    cited_by: list[tuple[ReportSummary, list[CitationType]]]


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    sort_key: Callable[[Row], Any]
    descending: bool = True
    numeric: bool = True
    hint: str = ""


COLUMNS = (
    Column("title", "Title", lambda r: r.report.title.lower(), descending=False, numeric=False),
    Column(
        "type",
        "Type",
        lambda r: r.report.type,
        descending=False,
        numeric=False,
        hint="The agent type of the report's author, as set in the settings. A seed is a report "
        "you added, an overview a digest written for you.",
    ),
    Column(
        "model",
        "Model",
        lambda r: r.report.author_model or "",
        descending=False,
        numeric=False,
        hint="The model of the agent that wrote the report; human for a seed report.",
    ),
    Column(
        "cites",
        "Cites",
        lambda r: r.report.cites,
        hint="Reports this report cites. Hover or tap a count to see them with the citation types.",
    ),
    Column(
        "cited_by",
        "Cited by",
        lambda r: r.report.cited_by,
        hint="Reports that cite this report. Hover or tap a count to see them, with which ones "
        "reproduce or contradict it.",
    ),
    Column(
        "read",
        "Read",
        lambda r: r.report.read,
        hint="How many reports the author agent was given before it wrote this one.",
    ),
    Column(
        "read_by",
        "Read by",
        lambda r: r.report.read_by,
        hint="How many agents were given this report, whether or not they have written their own.",
    ),
    Column(
        "cost",
        "Cost",
        lambda r: r.cost_usd or 0.0,
        hint="What the author agent cost, at the list price of its tokens: what they would cost "
        "at API prices, also when a subscription pays for them.",
    ),
    Column(
        "created",
        "Age",
        lambda r: r.report.created_at,
        hint="How long ago the report was submitted. Hover a cell for the date.",
    ),
    Column(
        "boost",
        "Boost",
        lambda r: r.report.boost,
        numeric=False,
        hint="Your multiplier on how often agents are given this report: 0 never, 1 normal, any "
        "number from 0 up; the icon steps through 0, 0.25, 1 and 4. A seed given to every agent "
        "shows every agent; an overview is never given to agents.",
    ),
)
_COLUMNS_BY_KEY = {column.key: column for column in COLUMNS}
DEFAULT_SORT = "created"


@router.get("")
async def report_list(
    request: Request,
    q: str = "",
    type: str = "",
    model: str = "",
    sort: str = DEFAULT_SORT,
    dir: str = "",
    abstracts: str = "",
) -> HTMLResponse:
    """The list page, or only its table when htmx asks for it after a filter change."""
    storage = get_storage(request)
    partial = request.headers.get("hx-target") == "report-list"
    costs = storage.usage_by_agent()
    summaries = storage.list_report_summaries()
    by_id = {summary.id: summary for summary in summaries}
    cites = _group_citations(storage.list_citations(), by_target=False)
    cited_by = _group_citations(storage.list_citations(counted=True), by_target=True)
    terms = q.lower().split()
    rows = [
        Row(
            report,
            costs[report.agent_id].cost_usd if report.agent_id in costs else None,
            render_markdown(report.id, report.abstract),
            [(by_id[other], types) for other, types in cites.get(report.id, {}).items()],
            [(by_id[other], types) for other, types in cited_by.get(report.id, {}).items()],
        )
        for report in reversed(summaries)
        if (not type or report.type == type)
        and (not model or report.author_model == model)
        and _matches(report, terms)
    ]
    column = _COLUMNS_BY_KEY.get(sort, _COLUMNS_BY_KEY[DEFAULT_SORT])
    descending = dir == "desc" if dir in ("asc", "desc") else column.descending
    rows.sort(key=column.sort_key, reverse=descending)

    filters = {"q": q, "type": type, "model": model, "abstracts": abstracts}
    filters = {name: value for name, value in filters.items() if value}

    def sort_url(target: Column) -> str:
        flipped = not descending if target is column else target.descending
        order = {"sort": target.key, "dir": "desc" if flipped else "asc"}
        return f"{router.prefix}?{urlencode({**filters, **order})}"

    context = {
        "rows": rows,
        "total": len(summaries),
        "filters": filters,
        "columns": COLUMNS,
        "sort": column.key,
        "descending": descending,
        "default_sort": column.key == DEFAULT_SORT and descending == column.descending,
        "sort_url": sort_url,
        "types": type_choices(
            (kind.name for kind in current_settings(storage)[0].agent_types),
            [*SpecialType, *(summary.type for summary in summaries)],
        ),
        "models": sorted({s.author_model for s in summaries if s.author_model}),
        **_actions_context(storage, summaries),
        "partial": partial,
    }
    response = render(request, "reports/_table.html" if partial else "reports/list.html", context)
    response.headers["Vary"] = "HX-Target"
    return response


@router.get("/seed")
async def seed_form(request: Request) -> HTMLResponse:
    """The form that adds a seed report from a folder."""
    return _seed_page(request)


def _seed_page(
    request: Request,
    *,
    source: str = "upload",
    path: str = "",
    give_to_all: bool = True,
    problems: list[str] | None = None,
) -> HTMLResponse:
    max_bytes = int(current_settings(get_storage(request))[0].max_report_mb * 2**20)
    response = render(
        request,
        "reports/seed.html",
        {
            "source": source,
            "path": path,
            "give_to_all": give_to_all,
            "problems": problems or [],
            "max_bytes": max_bytes,
            "max_files": MAX_UPLOAD_FILES,
            "example_markdown": (SEED_EXAMPLE / "report.md").read_text(encoding="utf-8"),
        },
    )
    response.status_code = 422 if problems else 200
    return response


@router.get("/seed/example.zip")
async def seed_example() -> Response:
    """Download a complete example report folder, including its code and figure."""
    data = BytesIO()
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as archive:
        for path in ("report.md", "code/search.py", "assets/comparisons.svg"):
            archive.write(SEED_EXAMPLE / path, f"{SEED_EXAMPLE.name}/{path}")
    return Response(
        data.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="seed-baseline.zip"'},
    )


@router.post("/seed")
async def add_seed(request: Request) -> Any:
    """Import a report folder on the server."""
    storage = get_storage(request)
    form = await form_values(request)
    path = form.get("path", "").strip()
    give_to_all = "give_to_all" in form
    report, problems = None, ["Enter the path of the folder that holds your report."]
    if path:
        max_bytes = int(current_settings(storage)[0].max_report_mb * 2**20)
        report, problems = import_seed(
            storage, Path(path), max_bytes=max_bytes, give_to_all=give_to_all
        )
    if report is None:
        return _seed_page(
            request, source="server", path=path, give_to_all=give_to_all, problems=problems
        )
    return RedirectResponse(f"{router.prefix}/{report.id}?added=1", status_code=303)


@router.post("/seed/upload")
async def upload_seed(request: Request) -> Any:
    """Upload a browser folder and validate it with the same importer."""
    storage = get_storage(request)
    max_bytes = int(current_settings(storage)[0].max_report_mb * 2**20)
    report, problems, give_to_all = await receive_seed(request, storage, max_bytes)
    if report is None:
        return _seed_page(request, give_to_all=give_to_all, problems=problems)
    return RedirectResponse(f"{router.prefix}/{report.id}?added=1", status_code=303)


@dataclass(frozen=True)
class OverviewRun:
    """An overview agent with what it has cost and the report it wrote, if any."""

    agent: Agent
    report: ReportSummary | None
    cost_usd: float

    @property
    def finished(self) -> bool:
        return self.agent.status in TERMINAL_STATUSES


@router.get("/overview")
async def overview_page(request: Request, launched: str = "") -> HTMLResponse:
    """The form that asks for an overview, and the overviews asked for so far."""
    return _overview_page(request, launched=launched)


@router.post("/overview")
async def launch_overview(request: Request) -> Any:
    """Start an overview agent now, or show the form again with why it cannot be started."""
    message = (await form_values(request)).get("message", "").replace("\r\n", "\n").strip()
    try:
        agent = request.app.state.orchestrator.launch_overview(message)
    except LaunchError as error:
        return _overview_page(request, message=message, problem=str(error))
    return RedirectResponse(f"{router.prefix}/overview?launched={agent.id}", status_code=303)


@router.get("/overview/runs")
async def overview_runs(request: Request) -> HTMLResponse:
    """The list of overviews alone, polled by htmx while one is being written."""
    runs = _overview_runs(get_storage(request))
    return render(request, "reports/_overview_runs.html", {"runs": runs})


@router.get("/actions")
async def list_actions(request: Request) -> HTMLResponse:
    """The actions next to the list filters alone, polled while an overview is being written."""
    storage = get_storage(request)
    context = _actions_context(storage, storage.list_report_summaries())
    return render(request, "reports/_actions.html", context)


@router.get("/{report_id}")
async def report_view(request: Request, report_id: str, added: str = "") -> HTMLResponse:
    storage = get_storage(request)
    summaries = {summary.id: summary for summary in storage.list_report_summaries()}
    report = summaries.get(report_id)
    if report is None:
        raise HTTPException(404, "no such report")
    report_dir = storage.report_dir(report_id)
    source_file = report_dir / "report.md"
    source = source_file.read_text(errors="replace") if source_file.is_file() else ""

    files, files_left_out = report_files.list_files(report_dir)
    context = {
        "report": report,
        "agent": storage.get_agent(report.agent_id) if report.agent_id else None,
        "usage": storage.report_usage(report_id),
        "abstract_html": render_markdown(report_id, report.abstract),
        "body_html": render_report(report_id, source),
        **_relationships(storage, report, summaries),
        "cited_by_labels": CITED_BY_LABELS,
        "files": files,
        "files_left_out": files_left_out,
        "added": bool(added),
    }
    return render(request, "reports/view.html", context)


@router.post("/{report_id}/give-to-all")
async def set_give_to_all(request: Request, report_id: str) -> Any:
    """Switch whether a seed report is given to every agent; returns the visibility controls."""
    storage = get_storage(request)
    report = storage.get_report(report_id)
    if report is None:
        raise HTTPException(404, "no such report")
    if report.type != SpecialType.SEED:
        raise HTTPException(422, "only a seed report can be given to every agent")
    report = storage.set_report_give_to_all(report_id, "on" in await form_values(request))
    if not request.headers.get("hx-request"):
        return RedirectResponse(f"{router.prefix}/{report_id}", status_code=303)
    context = {"report": report}
    return render(request, "reports/_visibility.html", context)


@router.post("/{report_id}/boost")
async def set_boost(request: Request, report_id: str) -> HTMLResponse:
    """Store the human's boost multiplier, a number from 0 up, and return the updated control.

    The icon sends the next step of its cycle as `step`, the number field its value as `boost`.
    Anything else keeps the stored boost and returns the control with the problem (422).
    """
    storage = get_storage(request)
    form = await form_values(request)
    report = storage.get_report(report_id)
    if report is None:
        raise HTTPException(404, "no such report")
    boost = _parse_boost(form.get("step") or form.get("boost", ""))
    problem = ""
    if boost is None:
        problem = f"Enter 0 or more. Kept {multiplier(report.boost)}."
    else:
        report = storage.set_report_boost(report_id, boost)
    context = {"report": report, "compact": "compact" in form, "problem": problem}
    response = render(request, "reports/_boost.html", context)
    response.status_code = 422 if problem else 200
    return response


@router.get("/{report_id}/raw/{path:path}")
async def raw_file(request: Request, report_id: str, path: str) -> FileResponse:
    """A file of a report as it is, for images, frames and downloads."""
    file = report_files.resolve(get_storage(request), report_id, path)
    if not file.is_file():
        raise HTTPException(404, "no such file")
    return report_files.raw_response(file)


@router.get("/{report_id}/files/{path:path}")
async def file_view(request: Request, report_id: str, path: str):
    """A file of a report inside the UI: text is shown, images and HTML figures embedded."""
    storage = get_storage(request)
    file = report_files.resolve(storage, report_id, path)
    if not file.is_file():
        return RedirectResponse(f"{router.prefix}/{report_id}#files")
    relative = file.relative_to(storage.report_dir(report_id).resolve()).as_posix()
    media_type = mimetypes.guess_type(file.name)[0] or ""
    text = None
    if media_type == "text/html":
        kind = "html"
    elif media_type.startswith("image/"):
        kind = "image"
    else:
        with file.open("rb") as stream:
            head = stream.read(MAX_TEXT_BYTES)
        kind = "binary" if b"\0" in head else "text"
        text = head.decode(errors="replace")
    context = {
        "report": storage.get_report(report_id),
        "path": relative,
        "kind": kind,
        "text": text,
        "size": file.stat().st_size,
        "truncated": file.stat().st_size > MAX_TEXT_BYTES,
        "sandbox": IFRAME_SANDBOX,
    }
    return render(request, "reports/file.html", context)


def _actions_context(storage: Storage, summaries: list[ReportSummary]) -> dict[str, Any]:
    overviews = [summary for summary in summaries if summary.type == SpecialType.OVERVIEW]
    return {
        "latest_overview": overviews[-1] if overviews else None,
        "overview_in_progress": any(
            agent.type == SpecialType.OVERVIEW and agent.status not in TERMINAL_STATUSES
            for agent in storage.list_agents()
        ),
    }


def _overview_runs(storage: Storage) -> list[OverviewRun]:
    """Every overview agent, newest first."""
    costs = storage.usage_by_agent()
    reports = {summary.id: summary for summary in storage.list_report_summaries()}
    return [
        OverviewRun(
            agent,
            reports.get(agent.report_id or ""),
            costs[agent.id].cost_usd if agent.id in costs else 0.0,
        )
        for agent in reversed(storage.list_agents())
        if agent.type == SpecialType.OVERVIEW
    ]


def _overview_page(
    request: Request, launched: str = "", message: str = "", problem: str = ""
) -> HTMLResponse:
    storage = get_storage(request)
    settings, _ = current_settings(storage)
    context = {
        "runs": _overview_runs(storage),
        "launched": launched,
        "message": message,
        "problem": problem,
        "settings": settings,
        "report_count": len(storage.list_research_reports()),
    }
    response = render(request, "reports/overview.html", context)
    response.status_code = 422 if problem else 200
    return response


def _relationships(
    storage: Storage, report: ReportSummary, summaries: dict[str, ReportSummary]
) -> dict[str, list]:
    """The four relationship lists of the report view, each entry with the related report.

    `cites` is grouped by cited report, `cited_by` by citation type; `read_by` lists the
    agents that received the report with the report each of them wrote, if any.
    """
    cites: dict[str, list[CitationType]] = {}
    for citation in storage.citations_from(report.id):
        cites.setdefault(citation.target_id, []).append(citation.type)
    citing: dict[CitationType, list[ReportSummary]] = {}
    for citation in storage.citations_to(report.id):
        citing.setdefault(citation.type, []).append(summaries[citation.source_id])
    deliveries = storage.deliveries_to_agent(report.agent_id) if report.agent_id else []
    readers = [storage.get_agent(d.agent_id) for d in storage.deliveries_of_report(report.id)]
    return {
        "cites": [(summaries[target], types) for target, types in cites.items()],
        "cited_by": [(t, label, citing[t]) for t, label in CITED_BY_LABELS.items() if t in citing],
        "read": [(summaries[d.report_id], d.reason) for d in deliveries],
        "read_by": [(reader, summaries.get(reader.report_id or "")) for reader in readers],
    }


def _group_citations(
    citations: list[Citation], *, by_target: bool
) -> dict[str, dict[str, list[CitationType]]]:
    """Per citing report (or per cited one, `by_target`), the reports on the other end of its
    citations, oldest citation first, each with its citation types."""
    grouped: dict[str, dict[str, list[CitationType]]] = {}
    for citation in citations:
        key, other = citation.target_id, citation.source_id
        if not by_target:
            key, other = other, key
        grouped.setdefault(key, {}).setdefault(other, []).append(citation.type)
    return grouped


def _parse_boost(text: str) -> float | None:
    """A finite number of 0 or more, or None."""
    try:
        value = float(text)
    except ValueError:
        return None
    return (value or 0.0) if math.isfinite(value) and value >= 0 else None


def _matches(report: ReportSummary, terms: list[str]) -> bool:
    """Whether every search term occurs in the report's title, abstract or id."""
    haystack = f"{report.title}\n{report.abstract}\n{report.id}".lower()
    return all(term in haystack for term in terms)
