"""The Reports page: the filterable list, the report view, its files and the human boost."""

import mimetypes
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from etal.storage import AgentType, CitationType, ReportSummary, Storage
from etal.web import report_files
from etal.web.markdown import IFRAME_SANDBOX, render_markdown, render_report
from etal.web.ui import NavEntry, form_values, get_storage, render

NAV = NavEntry("Reports", "/reports", order=10)
router = APIRouter(prefix="/reports")

BOOST_STEPS = (0.25, 0.5, 1.0, 2.0, 4.0)
MAX_TEXT_BYTES = 512_000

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
    Column("type", "Type", lambda r: r.report.type, descending=False, numeric=False),
    Column(
        "model", "Model", lambda r: r.report.author_model or "", descending=False, numeric=False
    ),
    Column("cites", "Cites", lambda r: r.report.cites, hint="Reports this report cites"),
    Column(
        "cited_by",
        "Cited by",
        lambda r: r.report.cited_by,
        numeric=False,
        hint="Reports citing this report, by citation type",
    ),
    Column("read", "Read", lambda r: r.report.read, hint="Reports the author agent received"),
    Column(
        "read_by", "Read by", lambda r: r.report.read_by, hint="Agents that received this report"
    ),
    Column("cost", "Cost", lambda r: r.cost_usd or 0.0, hint="Author agent's list-price cost"),
    Column("created", "Age", lambda r: r.report.created_at),
    Column(
        "boost",
        "Boost",
        lambda r: r.report.boost,
        numeric=False,
        hint="Your multiplier on how often agents are given this report",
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
    costs = storage.usage_by_agent()
    summaries = storage.list_report_summaries()
    terms = q.lower().split()
    rows = [
        Row(
            report,
            costs[report.agent_id].cost_usd if report.agent_id in costs else None,
            render_markdown(report.id, report.abstract),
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
        "types": list(AgentType),
        "models": sorted({s.author_model for s in summaries if s.author_model}),
        "cited_by_labels": CITED_BY_LABELS,
        "boost_steps": BOOST_STEPS,
    }
    partial = request.headers.get("hx-target") == "report-list"
    response = render(request, "reports/_table.html" if partial else "reports/list.html", context)
    response.headers["Vary"] = "HX-Target"
    return response


@router.get("/{report_id}")
async def report_view(request: Request, report_id: str) -> HTMLResponse:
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
        "boost_steps": BOOST_STEPS,
    }
    return render(request, "reports/view.html", context)


@router.post("/{report_id}/boost")
async def set_boost(request: Request, report_id: str) -> HTMLResponse:
    """Store the human's boost multiplier and return the updated control."""
    storage = get_storage(request)
    form = await form_values(request)
    try:
        boost = float(form.get("boost", ""))
    except ValueError:
        boost = None
    if boost not in BOOST_STEPS:
        raise HTTPException(422, f"boost must be one of {BOOST_STEPS}")
    if storage.get_report(report_id) is None:
        raise HTTPException(404, "no such report")
    report = storage.set_report_boost(report_id, boost)
    context = {"report": report, "boost_steps": BOOST_STEPS, "compact": "compact" in form}
    return render(request, "reports/_boost.html", context)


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


def _matches(report: ReportSummary, terms: list[str]) -> bool:
    """Whether every search term occurs in the report's title, abstract or id."""
    haystack = f"{report.title}\n{report.abstract}\n{report.id}".lower()
    return all(term in haystack for term in terms)
