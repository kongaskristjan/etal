"""The agent-facing HTTP API: everything a research agent does with the orchestrator.

All routes are under `/agent-api/` and authenticated with the agent's bearer token. Agents
reach them through the `etal` command (`agentkit/cli.py`), so every refusal is a
`{"detail": text}` reply whose text names the command to run next. Successful replies carry
`budget`, what is left of the agent's cost and time budget.

    GET  /agent-api/status                    who the agent is, its direction and report folder
    GET  /agent-api/reports                   the reports the agent has
    GET  /agent-api/reports/{id}/citations    what a report cites and what cites it
    POST /agent-api/reports/{id}/fetch        copy a cited or citing report into the workspace
    POST /agent-api/propose                   propose directions; open until the checker decides
    POST /agent-api/submit                    validate and store the agent's report
    POST /agent-api/gpu/lease                 see `orchestrator/gpu.py`

Reports are never sent over HTTP: the workspace is a host directory mounted into the sandbox,
and the orchestrator copies report folders into its `reports/` subfolder.
"""

import asyncio
import logging
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from etal.orchestrator.checker import Checker
from etal.orchestrator.gpu import GpuPool, Lease, gpu_router
from etal.reports.ingest import validate_report, write_citations
from etal.storage import (
    Agent,
    AgentStatus,
    AgentType,
    DeliveryReason,
    Proposal,
    Report,
    Storage,
    Usage,
    Verdict,
)

logger = logging.getLogger(__name__)

WORKSPACE_REPORTS = "reports"
"""The folder in an agent's workspace holding the reports given to it and the one it writes."""

_LIFECYCLE = list(AgentStatus)
_PROPOSE_HINT = '`etal propose "<direction 1>" "<direction 2>" "<direction 3>"`'


def gpu_usage_logger(storage: Storage) -> Callable[[Lease, float], None]:
    """The `on_release` hook for the `GpuPool`: logs an ended lease's MB-seconds to the usage log.

    The pool is built by the caller: `GpuPool(devices_mb, on_release=gpu_usage_logger(storage))`.
    """

    def log(lease: Lease, mb_seconds: float) -> None:
        storage.log_usage(lease.agent_id, Usage(gpu_mb_seconds=mb_seconds))

    return log


def deliver_report(storage: Storage, agent_id: str, report_id: str, reason: DeliveryReason) -> bool:
    """Copy a stored report into the agent's `workspace/reports/<report id>/` and record it.

    Returns False if the agent already had the report; a copy the agent deleted is restored.
    """
    target = storage.workspace_dir(agent_id) / WORKSPACE_REPORTS / report_id
    if not target.exists():
        shutil.copytree(storage.report_dir(report_id), target)
    return storage.record_delivery(agent_id, report_id, reason)


def own_report_id(agent: Agent) -> str:
    """The id of the report the agent writes; final once its proposal is decided."""
    return f"{agent.type}-{agent.id}"


def remaining_budget(storage: Storage, agent: Agent) -> dict[str, float]:
    """What is left of the agent's list-price cost budget and of its time budget."""
    elapsed = 0.0
    if agent.started_at:
        started = datetime.fromisoformat(agent.started_at)
        elapsed = (datetime.now(UTC) - started).total_seconds()
    spent = storage.agent_usage(agent.id).cost_usd
    return {
        "cost_budget_usd": agent.cost_budget_usd,
        "cost_left_usd": round(max(0.0, agent.cost_budget_usd - spent), 4),
        "time_budget_s": agent.time_budget_s,
        "time_left_s": round(max(0.0, agent.time_budget_s - elapsed)),
    }


def proposal_state(proposals: list[Proposal]) -> str:
    """Where an agent's proposal stands: `not_proposed`, `checking`, `accepted` (a direction,
    or a reproduction) or `compound_fallback` (every direction was a duplicate)."""
    verdicts = {proposal.verdict for proposal in proposals}
    if not proposals:
        return "not_proposed"
    if verdicts == {None}:
        return "checking"
    if verdicts & {Verdict.ACCEPTED, Verdict.REPRODUCTION}:
        return "accepted"
    return "compound_fallback"


class ProposeRequest(BaseModel):
    directions: list[str]
    reproduce: str | None = None
    """A report the agent has; makes this a Criticize agent's reproduction proposal."""


def agent_api_router(
    storage: Storage, pool: GpuPool, checker: Checker, settings: Callable[[], Any]
) -> APIRouter:
    """The agent API, including the GPU lease endpoint, as one router to mount in the app.

    `settings()` returns the current swarm settings; `max_report_mb` and `gpu_limit_mb` are
    read from it on every request.
    """
    checks: dict[str, asyncio.Task[bool]] = {}

    async def current_agent(authorization: Annotated[str, Header()] = "") -> Agent:
        scheme, _, token = authorization.partition(" ")
        agent = storage.get_agent_by_token(token.strip()) if scheme.lower() == "bearer" else None
        if agent is None:
            raise HTTPException(
                401,
                "The orchestrator does not know this agent token. ETAL_TOKEN must be the value "
                "your sandbox was started with; do not change it.",
            )
        return agent

    Caller = Annotated[Agent, Depends(current_agent)]

    async def current_agent_id(agent: Caller) -> str:
        return agent.id

    def reply(agent_id: str, /, **fields: Any) -> dict[str, Any]:
        return {**fields, "budget": remaining_budget(storage, storage.get_agent(agent_id))}

    def delivered_ids(agent_id: str) -> set[str]:
        return {delivery.report_id for delivery in storage.deliveries_to_agent(agent_id)}

    def require_running(agent: Agent) -> None:
        if agent.status == AgentStatus.FAILED:
            raise HTTPException(
                409,
                f"The orchestrator has stopped this agent ({agent.failure_reason or 'failed'}). "
                "Stop working now.",
            )
        if agent.status == AgentStatus.DONE:
            raise HTTPException(
                409, "Your report is already submitted. You are finished: stop working now."
            )

    def require_report(agent: Agent, report_id: str) -> Report:
        report = storage.get_report(report_id)
        if report is None or report_id not in delivered_ids(agent.id):
            raise HTTPException(
                404,
                f"You do not have a report `{report_id}`. Run `etal reports` to list the "
                "reports you have.",
            )
        return report

    def advance(agent_id: str, status: AgentStatus) -> None:
        """Move the agent forward to `status`; a status further along the lifecycle is kept."""
        current = storage.get_agent(agent_id).status
        if _LIFECYCLE.index(current) < _LIFECYCLE.index(status):
            storage.update_agent(agent_id, status=status)

    def situation(agent: Agent) -> dict[str, Any]:
        state = proposal_state(storage.list_proposals(agent.id))
        decided = state in ("accepted", "compound_fallback")
        return {
            "agent_id": agent.id,
            "type": agent.type,
            "status": agent.status,
            "failure_reason": agent.failure_reason,
            "proposal": state,
            "direction": agent.accepted_direction,
            "report_folder": f"{WORKSPACE_REPORTS}/{own_report_id(agent)}/" if decided else None,
            "submitted_report": agent.report_id,
        }

    def decide(
        agent_id: str,
        verdicts: dict[int, Verdict],
        notes: dict[int, str],
        closest_report_ids: list[str],
        direction: str | None,
    ) -> None:
        """Make the outcome of a proposal final: the direction, or the Compound fallback.

        The verdicts are written last: their presence marks the outcome as stored, so a failure
        on the way leaves the proposal pending and it is checked again.
        """
        changes: dict[str, Any] = {"accepted_direction": direction}
        closest_report_ids = [r for r in closest_report_ids if storage.get_report(r)]
        if direction is None:
            changes["type"] = AgentType.COMPOUND
            for report_id in closest_report_ids:
                deliver_report(storage, agent_id, report_id, DeliveryReason.COMPOUND_FALLBACK)
        agent = storage.update_agent(agent_id, **changes)
        folder = storage.workspace_dir(agent_id) / WORKSPACE_REPORTS / own_report_id(agent)
        for part in ("assets", "code"):
            (folder / part).mkdir(parents=True, exist_ok=True)
        advance(agent_id, AgentStatus.RESEARCHING)
        for rank, verdict in verdicts.items():
            storage.set_proposal_verdict(
                agent_id,
                rank,
                verdict,
                note=notes.get(rank) or None,
                closest_report_ids=closest_report_ids,
            )

    async def run_check(agent_id: str) -> bool:
        """Have the checker judge the stored proposals and store the outcome; False if it failed.

        Runs as its own task, so it survives the request that started it.
        """
        try:
            proposals = storage.list_proposals(agent_id)
            result = await checker.check(
                storage.get_agent(agent_id), [proposal.direction for proposal in proposals]
            )
            accepted = result.accepted_rank
            if accepted is not None and not 1 <= accepted <= len(proposals):
                raise ValueError(f"the checker accepted rank {accepted} of {len(proposals)}")
            judged = proposals[:accepted] if accepted else proposals
            decide(
                agent_id,
                {
                    p.rank: Verdict.ACCEPTED if p.rank == accepted else Verdict.DUPLICATE
                    for p in judged
                },
                dict(enumerate(result.notes, start=1)),
                list(result.closest_report_ids),
                proposals[accepted - 1].direction if accepted else None,
            )
            return True
        except Exception:
            logger.exception("The duplicate check of agent %s failed", agent_id)
            return False
        finally:
            checks.pop(agent_id, None)

    def store_directions(agent: Agent, directions: list[str]) -> None:
        if not 3 <= len(directions) <= 5 or not all(directions):
            raise HTTPException(
                422,
                f"You gave {len(directions)} direction(s), or an empty one. Give 3 to 5, best "
                f"first, each as its own quoted argument: {_PROPOSE_HINT}",
            )
        storage.add_proposals(agent.id, directions)
        advance(agent.id, AgentStatus.PROPOSING)

    def accept_reproduction(agent: Agent, report_id: str, directions: list[str]) -> None:
        if agent.type != AgentType.CRITICIZE:
            raise HTTPException(
                403,
                f"Only Criticize agents may propose a reproduction, and you are a {agent.type} "
                f"agent. Propose 3 to 5 directions instead: {_PROPOSE_HINT}",
            )
        require_report(agent, report_id)
        if len(directions) != 1 or not directions[0]:
            raise HTTPException(
                422,
                "A reproduction takes exactly one direction: "
                f'`etal propose --reproduce {report_id} "<which result you reproduce and how>"`',
            )
        storage.add_proposals(agent.id, directions)
        decide(
            agent.id,
            {1: Verdict.REPRODUCTION},
            {1: f"Reproduction of {report_id}, exempt from the duplicate check."},
            [report_id],
            f"Reproduce {report_id}: {directions[0]}",
        )

    api = APIRouter(prefix="/agent-api")

    @api.get("/status")
    async def status(agent: Caller) -> dict[str, Any]:
        return reply(agent.id, **situation(agent), gpu_limit_mb=settings().gpu_limit_mb)

    @api.get("/reports")
    async def reports(agent: Caller) -> dict[str, Any]:
        have = [storage.get_report(d.report_id) for d in storage.deliveries_to_agent(agent.id)]
        return reply(
            agent.id,
            reports=[
                {"id": r.id, "type": r.type, "title": r.title, "abstract": r.abstract} for r in have
            ],
        )

    @api.get("/reports/{report_id}/citations")
    async def citations(report_id: str, agent: Caller) -> dict[str, Any]:
        report = require_report(agent, report_id)
        have = delivered_ids(agent.id)

        def entry(other_id: str, kind: str) -> dict[str, Any]:
            other = storage.get_report(other_id)
            return {
                "report": other_id,
                "type": kind,
                "title": other.title,
                "have": other_id in have,
            }

        return reply(
            agent.id,
            report=report.id,
            title=report.title,
            cites=[entry(c.target_id, c.type) for c in storage.citations_from(report_id)],
            cited_by=[entry(c.source_id, c.type) for c in storage.citations_to(report_id)],
        )

    @api.post("/reports/{report_id}/fetch")
    async def fetch(report_id: str, agent: Caller) -> dict[str, Any]:
        require_running(agent)
        report = storage.get_report(report_id)
        if report is None:
            raise HTTPException(
                404,
                f"There is no report `{report_id}`. `etal citations <report>` lists the reports "
                "you can fetch.",
            )
        have = delivered_ids(agent.id)
        linked = {c.target_id for c in storage.citations_from(report_id)}
        linked |= {c.source_id for c in storage.citations_to(report_id)}
        if report_id not in have and not linked & have:
            raise HTTPException(
                403,
                f"Report `{report_id}` neither cites nor is cited by a report you have, so you "
                "cannot fetch it. `etal citations <report>` lists the reports you can fetch.",
            )
        new = deliver_report(storage, agent.id, report_id, DeliveryReason.CITATION)
        return reply(
            agent.id,
            report=report.id,
            title=report.title,
            folder=f"{WORKSPACE_REPORTS}/{report.id}/",
            already_had=not new,
        )

    @api.post("/propose")
    async def propose(body: ProposeRequest, agent: Caller) -> dict[str, Any]:
        require_running(agent)
        repeated = bool(storage.list_proposals(agent.id))
        if not repeated:
            directions = [direction.strip() for direction in body.directions]
            if body.reproduce is not None:
                accept_reproduction(agent, body.reproduce, directions)
            else:
                store_directions(agent, directions)
        if proposal_state(storage.list_proposals(agent.id)) == "checking":
            task = checks.get(agent.id)
            if task is None:
                task = checks[agent.id] = asyncio.create_task(run_check(agent.id))
            if not await asyncio.shield(task):
                raise HTTPException(
                    503,
                    "The duplicate check failed inside the orchestrator; your directions are "
                    "kept. Run the same `etal propose` command again.",
                )
        proposals = storage.list_proposals(agent.id)
        closest = [storage.get_report(r) for r in proposals[0].closest_report_ids]
        return reply(
            agent.id,
            **situation(storage.get_agent(agent.id)),
            repeated=repeated,
            proposals=[
                {
                    "rank": p.rank,
                    "direction": p.direction,
                    "verdict": p.verdict,
                    "note": p.checker_note,
                }
                for p in proposals
            ],
            closest_reports=[{"id": r.id, "title": r.title} for r in closest],
        )

    @api.post("/submit")
    async def submit(agent: Caller) -> dict[str, Any]:
        if agent.report_id:
            stored = storage.get_report(agent.report_id)
            return reply(
                agent.id, accepted=True, repeated=True, report=stored.id, title=stored.title
            )
        require_running(agent)
        state = proposal_state(storage.list_proposals(agent.id))
        if state == "not_proposed":
            raise HTTPException(
                409,
                "You have no direction yet, so there is no report to submit. First run "
                f"{_PROPOSE_HINT}",
            )
        if state == "checking":
            raise HTTPException(
                409,
                "Your proposal is still being checked. Run your `etal propose` command again to "
                "wait for the decision.",
            )
        report_id = own_report_id(agent)
        folder = storage.workspace_dir(agent.id) / WORKSPACE_REPORTS / report_id
        reports_root: Path = storage.report_dir(report_id).parent
        result = validate_report(folder, reports_root, int(settings().max_report_mb * 2**20))
        cited = {citation.target for citation in result.citations}
        problems = result.problems + [
            f"report.md cites `{target}`, which you were not given. Run `etal fetch {target}` and "
            "read it before citing it, or remove the link."
            for target in sorted(cited - delivered_ids(agent.id))
        ]
        if problems:
            return reply(
                agent.id,
                accepted=False,
                report=report_id,
                folder=f"{WORKSPACE_REPORTS}/{report_id}/",
                problems=problems,
            )
        storage.store_report(
            folder,
            report_id=report_id,
            type=agent.type,
            title=result.title,
            abstract=result.abstract,
            agent_id=agent.id,
            citations=[(citation.target, citation.type) for citation in result.citations],
        )
        write_citations(reports_root, report_id, result.citations)
        storage.update_agent(agent.id, status=AgentStatus.DONE)
        return reply(agent.id, accepted=True, repeated=False, report=report_id, title=result.title)

    router = APIRouter()
    router.include_router(api)
    router.include_router(
        gpu_router(pool, current_agent_id, lambda agent_id: settings().gpu_limit_mb)
    )
    return router
