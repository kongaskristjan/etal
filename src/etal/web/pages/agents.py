"""The Agents page: the live list of agents with the GPU summary, and the view of one agent
with its proposals, the reports it was given, its prompts, its live session log and Stop.

Everything an agent or the duplicate checker wrote (directions, notes, log lines) is untrusted
and only ever reaches a page as escaped text.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from etal.harness import transcript
from etal.orchestrator.api import proposal_state
from etal.orchestrator.checker import CHECKER_LOG
from etal.orchestrator.loop import SESSION_LOG, Orchestrator
from etal.orchestrator.sessions import CHECKER_MODEL_FILE, MODEL_FILE
from etal.settings import current_settings, settings_at
from etal.storage import (
    TERMINAL_STATUSES,
    Agent,
    DeliveryReason,
    Report,
    SpecialType,
    Storage,
    Usage,
)
from etal.web import agent_logs
from etal.web.ui import NavEntry, get_storage, gpu_time, render, templates, type_choices

NAV = NavEntry("Agents", "/agents", order=20)
router = APIRouter(prefix="/agents")

GROUPS = ("active", "done", "failed")
LIST_LIMIT = 100
NEAR_LIMIT = 0.8
"""The share of a budget from which its meter warns."""
SETTLE_S = 5.0
"""How long after an agent ended its logs are still followed, for the last lines to land."""

DOCUMENTS = (
    ("prompt.md", "Prompt"),
    ("resume.md", "Resume message"),
    ("checker-prompt.md", "Duplicate checker's prompt"),
)
REASONS = {
    DeliveryReason.INITIAL: ("initial subset", "Sampled for the agent when it was spawned"),
    DeliveryReason.ASSIGNMENT: ("picked by the human", "Picked for an assignment it received"),
    DeliveryReason.CITATION: (
        "requested through a citation",
        "Fetched by the agent: it cites, or is cited by, a report the agent had",
    ),
    DeliveryReason.FALLBACK: (
        "closest report (fallback)",
        "Every proposed direction was a duplicate; the checker named this as a closest report",
    ),
    DeliveryReason.SEED: ("seed for every agent", "A seed report that you give to every agent"),
    DeliveryReason.REQUEST: (
        "requested",
        "Fetched by the overview agent, which has every report's text and may fetch any report",
    ),
}


@dataclass(frozen=True)
class Meter:
    """How much of a budget is used; without a limit (None) it only shows what is used."""

    used: float
    limit: float | None

    @property
    def share(self) -> float:
        if self.limit is None:
            return 0.0
        return self.used / self.limit if self.limit > 0 else 1.0

    @property
    def percent(self) -> int:
        return round(min(1.0, self.share) * 100)

    @property
    def level(self) -> str:
        return "over" if self.share >= 1 else ("near" if self.share >= NEAR_LIMIT else "ok")


@dataclass(frozen=True)
class Row:
    """An agent with what the list and the view show next to its own columns."""

    agent: Agent
    usage: Usage
    cost: Meter
    time: Meter
    gpu_held_mb: int
    gpu_waiting_mb: int
    report: Report | None
    running: bool
    """It holds a slot of the orchestrator, so it can be stopped."""

    @property
    def group(self) -> str:
        status = self.agent.status
        return status if status in TERMINAL_STATUSES else "active"

    @property
    def gpu_time(self) -> str | None:
        """The GPU memory the agent held over time; None if it is too little to show."""
        text = gpu_time(self.usage.gpu_mb_seconds)
        return None if text.startswith("0.0 ") else text


@router.get("")
async def agent_list(
    request: Request, status: str = "", type: str = "", revision: str = "", all: str = ""
) -> HTMLResponse:
    """The list page, or the list with the GPU summary when htmx refreshes or filters it.
    `revision` keeps the agents spawned under that settings revision."""
    storage = get_storage(request)
    gpu = _gpu(request)
    reports = {report.id: report for report in storage.list_reports()}
    usage = storage.usage_by_agent()
    active = set(_orchestrator(request).running_agent_ids)
    agents = storage.list_agents()
    rows = [
        _row(agent, usage.get(agent.id, Usage()), gpu, reports, active)
        for agent in reversed(agents)
    ]
    counts = {group: sum(row.group == group for row in rows) for group in GROUPS}
    rows = [
        row
        for row in rows
        if (not status or row.group == status)
        and (not type or row.agent.type == type)
        and (not revision or str(row.agent.settings_revision_id) == revision)
    ]
    filters = {"status": status, "type": type, "revision": revision}
    filters = {name: value for name, value in filters.items() if value}
    partial = request.headers.get("hx-target") == "agent-list"
    query = urlencode(filters | ({"all": "1"} if all else {}))
    context = {
        "rows": rows if all else rows[:LIST_LIMIT],
        "matching": len(rows),
        "total": len(agents),
        "assignment_ids": storage.assignment_ids_by_agent(),
        "counts": counts,
        "filters": filters,
        "refresh_url": f"{router.prefix}?{query}" if query else router.prefix,
        "all_url": f"{router.prefix}?{urlencode(filters | {'all': '1'})}",
        "groups": GROUPS,
        "types": type_choices(
            (kind.name for kind in current_settings(storage)[0].agent_types),
            [SpecialType.OVERVIEW, *(agent.type for agent in agents)],
        ),
        "gpu": gpu,
        "partial": partial,
    }
    response = render(request, "agents/_list.html" if partial else "agents/list.html", context)
    response.headers["Vary"] = "HX-Target"
    return response


@router.get("/{agent_id}")
async def agent_view(request: Request, agent_id: str) -> HTMLResponse:
    """The agent's page, or its changing parts when htmx refreshes them."""
    storage = get_storage(request)
    agent = _require_agent(storage, agent_id)
    gpu = _gpu(request)
    summaries = {summary.id: summary for summary in storage.list_report_summaries()}
    row = _row(
        agent,
        storage.agent_usage(agent.id),
        gpu,
        summaries,
        set(_orchestrator(request).running_agent_ids),
    )
    proposals = storage.list_proposals(agent.id)
    closest = next((p.closest_report_ids for p in proposals if p.closest_report_ids), ())
    folder = storage.agent_dir(agent.id)
    logs = storage.logs_dir(agent.id)
    documents = [
        (name, title, (folder / agent_logs.FILES[name]).read_text(errors="replace"))
        for name, title in DOCUMENTS
        if (folder / agent_logs.FILES[name]).is_file()
    ]
    live = _live(agent, row.running)
    partial = request.headers.get("hx-target") == "agent-facts"
    context = {
        "row": row,
        "agent": agent,
        "model_settings": agent_logs.model_settings(logs / MODEL_FILE),
        "checker_settings": agent_logs.model_settings(logs / CHECKER_MODEL_FILE),
        "live": live,
        "assignments": storage.assignments_of(agent.id),
        "leases": [
            (device["index"], holder["mb"])
            for device in gpu["devices"]
            for holder in device["holders"]
            if holder["agent_id"] == agent.id
        ],
        "proposals": proposals,
        "proposal_state": proposal_state(proposals),
        "closest": [summaries[report_id] for report_id in closest if report_id in summaries],
        "deliveries": [
            (summaries[delivery.report_id], *REASONS[delivery.reason])
            for delivery in storage.deliveries_to_agent(agent.id)
            if delivery.report_id in summaries
        ],
        "documents": documents,
        "checker_log": agent.type != SpecialType.OVERVIEW
        and (live or (folder / agent_logs.FILES[CHECKER_LOG]).is_file()),
        "denied_hosts": agent_logs.denied_hosts(folder / agent_logs.FILES["denied-hosts.log"]),
        "partial": partial,
    }
    response = render(request, "agents/_refresh.html" if partial else "agents/view.html", context)
    response.headers["Vary"] = "HX-Target"
    return response


@router.get("/{agent_id}/log/{name}")
async def log(
    request: Request,
    agent_id: str,
    name: Literal["session", "checker"],
    offset: int | None = None,
    before: int | None = None,
) -> Response:
    """A part of a session log as transcript entries, with the controls that fetch the rest.

    Without parameters it is the log's tail. `offset` continues from where an earlier reply
    ended: the reply carries the element that asks again, as long as the log can still grow,
    and is empty (204) if nothing was added. `before` gives the part that ends there.
    """
    storage = get_storage(request)
    agent = _require_agent(storage, agent_id)
    orchestrator = _orchestrator(request)
    live = _live(agent, agent.id in orchestrator.running_agent_ids)
    if name == "checker":
        state = proposal_state(storage.list_proposals(agent.id))
        live = live and state in ("not_proposed", "checking")
        file, harness = CHECKER_LOG, _checker_harness(storage, agent)
    else:
        file, harness = SESSION_LOG, agent.harness
    chunk = agent_logs.read(
        storage.agent_dir(agent.id) / agent_logs.FILES[file],
        offset=offset,
        before=before,
        final=not live,
    )
    if live and before is None and chunk.end == offset:
        return Response(status_code=204)
    known = orchestrator.harnesses.get(harness)
    transcribe = known.transcribe if known else transcript.raw
    context = {
        "entries": [e for line in chunk.lines for e in transcript.entries(line, transcribe)],
        "chunk": chunk,
        "url": f"{router.prefix}/{agent.id}/log/{name}",
        "earlier": chunk.start > 0 and offset is None,
        "follow": live and before is None,
    }
    return render(request, "agents/_log.html", context)


@router.get("/{agent_id}/raw/{name}")
async def raw_file(request: Request, agent_id: str, name: str) -> Response:
    """One of the agent's log files as plain text, as it is at this moment."""
    agent = _require_agent(get_storage(request), agent_id)
    if name not in agent_logs.FILES:
        raise HTTPException(404, "no such file")
    file = get_storage(request).agent_dir(agent.id) / agent_logs.FILES[name]
    if file.is_symlink() or not file.is_file():
        raise HTTPException(404, "this file does not exist (yet)")
    return agent_logs.plain_response(file)


@router.post("/{agent_id}/stop")
async def stop(request: Request, agent_id: str) -> Response:
    """Stop an active agent; an agent that has ended meanwhile is left as it is."""
    agent = _require_agent(get_storage(request), agent_id)
    await _orchestrator(request).stop_agent(agent.id)
    if request.headers.get("hx-request"):
        return Response(status_code=204, headers={"HX-Refresh": "true"})
    return RedirectResponse(f"{router.prefix}/{agent.id}", status_code=303)


def _orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


def _require_agent(storage: Storage, agent_id: str) -> Agent:
    agent = storage.get_agent(agent_id)
    if agent is None:
        raise HTTPException(404, "no such agent")
    return agent


def _seconds_between(start: str, end: str | None) -> float:
    """From one ISO timestamp to another, or to now."""
    until = datetime.fromisoformat(end) if end else datetime.now(UTC)
    return max(0.0, (until - datetime.fromisoformat(start)).total_seconds())


def _live(agent: Agent, running: bool) -> bool:
    """Whether the agent's state and logs can still change."""
    if running or agent.status not in TERMINAL_STATUSES:
        return True
    return bool(agent.finished_at) and _seconds_between(agent.finished_at, None) < SETTLE_S


def _checker_harness(storage: Storage, agent: Agent) -> str:
    """The checker can start under a newer revision than the researcher."""
    if recorded := agent_logs.model_settings(storage.logs_dir(agent.id) / CHECKER_MODEL_FILE):
        return recorded["harness"]
    revision = agent.settings_revision_id
    settings = settings_at(storage, revision) if revision is not None else None
    return (settings or current_settings(storage)[0]).checker_model.harness


def _gpu(request: Request) -> dict[str, Any]:
    """The GPU pool for the page: per device its holders (one entry per agent, with the share
    of the device it holds), the queue with the time waited, what each agent holds and waits
    for in total, and whether the GPU is real (the summary is not shown for a fake one)."""
    pool = _orchestrator(request).pool
    snapshot = pool.snapshot()
    held: dict[str, int] = {}
    waiting: dict[str, int] = {}
    devices = []
    for device in snapshot["devices"]:
        holders: dict[str, dict[str, Any]] = {}
        for lease in device["leases"]:
            holder = holders.setdefault(lease["agent_id"], {**lease, "mb": 0})
            holder["mb"] += lease["mb"]
            held[lease["agent_id"]] = held.get(lease["agent_id"], 0) + lease["mb"]
        for holder in holders.values():
            holder["percent"] = round(100 * holder["mb"] / device["total_mb"], 2)
        devices.append({**device, "holders": list(holders.values())})
    queue = [
        {**lease, "waited_s": _seconds_between(lease["since"], None)} for lease in snapshot["queue"]
    ]
    for lease in queue:
        waiting[lease["agent_id"]] = waiting.get(lease["agent_id"], 0) + lease["mb"]
    return {
        "devices": devices,
        "queue": queue,
        "held": held,
        "waiting": waiting,
        "real": not pool.fake,
    }


def _row(
    agent: Agent, usage: Usage, gpu: dict[str, Any], reports: Mapping[str, Report], active: set[str]
) -> Row:
    elapsed = _seconds_between(agent.started_at, agent.finished_at) if agent.started_at else 0.0
    return Row(
        agent=agent,
        usage=usage,
        cost=Meter(usage.cost_usd, agent.cost_budget_usd),
        time=Meter(elapsed, agent.time_budget_s),
        gpu_held_mb=gpu["held"].get(agent.id, 0),
        gpu_waiting_mb=gpu["waiting"].get(agent.id, 0),
        report=reports.get(agent.report_id) if agent.report_id else None,
        running=agent.id in active,
    )


def memory(mb: float) -> str:
    """GPU memory: `512 MB`, `4 GB`, `7.5 GB`."""
    return f"{mb:,.0f} MB" if mb < 1024 else f"{mb / 1024:.1f}".removesuffix(".0") + " GB"


templates.env.filters.update(memory=memory, tokens=transcript.tokens)
