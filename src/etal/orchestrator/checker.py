"""The duplicate checker: decides which of an agent's ranked directions is the first that does
not duplicate existing research.

`Checker` is the interface the propose route awaits. `SessionChecker` is the real one: an LLM
session in its own sandbox, on a workspace holding the library of all research reports (see
`library.py`) and the proposal, that writes its verdict as a small JSON file. A check never blocks
research: whenever it fails, the agent's first direction is accepted. Its workspace is deleted
once it ends; the prompt, the session log and the verdict file stay in the agent's logs.
"""

import asyncio
import json
import logging
import shutil
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from etal.harness.base import Harness
from etal.harness.credentials import Billing, MissingApiKey, credentials_env
from etal.orchestrator.library import INDEX_FILE, write_library
from etal.orchestrator.prompts import checker_prompt, checker_retry_message
from etal.orchestrator.sessions import (
    CHECKER_MODEL_FILE,
    SANDBOX_MARGIN_S,
    harness_failure,
    log_model,
    run_session,
)
from etal.sandbox.base import Sandbox
from etal.settings import Settings
from etal.storage import Agent, Report, Storage

logger = logging.getLogger(__name__)

CHECKER_DIR = "checker"
"""The checker's workspace inside the folder of the agent whose proposal it checks. It is
deleted after the check; the verdict file is kept in the agent's logs."""
CHECKER_LOG = "checker.log"
CHECKER_PROMPT_FILE = "checker-prompt.md"
PROPOSAL_FILE = "proposal.json"
VERDICT_FILE = "verdict.json"
MAX_CLOSEST = 5


@dataclass(frozen=True)
class CheckResult:
    """The checker's decision on an agent's ranked directions."""

    accepted_rank: int | None
    """1-based rank of the first direction that does not duplicate prior research; None if
    all of them do, which turns the agent into one of the fallback type."""
    notes: Sequence[str] = ()
    """One remark per direction in rank order, shown to the agent. May be shorter than the
    directions; remarks on ranks after the accepted one are dropped."""
    closest_report_ids: Sequence[str] = ()
    """The prior reports closest to the duplicates. When nothing is accepted they are given to
    the agent to continue on."""


class Checker(Protocol):
    async def check(self, agent: Agent, directions: Sequence[str]) -> CheckResult:
        """Judge the directions, best first. May take minutes; an exception means the check
        failed and is run again when the agent repeats its proposal."""
        ...


class AcceptFirstChecker:
    """Accepts every agent's favourite direction without looking at prior research."""

    async def check(self, agent: Agent, directions: Sequence[str]) -> CheckResult:
        return CheckResult(accepted_rank=1)


class CheckEnded(Exception):
    """The check was ended because its agent ended; the proposal stays unchecked."""


class VerdictError(ValueError):
    """A verdict file that cannot be used; the message tells the checker session what to fix."""


def parse_verdict(text: str, direction_count: int, report_ids: Collection[str]) -> CheckResult:
    """Validate the content of a verdict file:

    {"accepted": rank or null, "notes": [a sentence per judged direction],
     "closest_reports": [report ids, at least one unless the first direction is accepted]}
    """
    try:
        data = json.loads(text)
    except ValueError as error:
        raise VerdictError(f"it is not valid JSON ({error}).") from None
    if not isinstance(data, dict):
        raise VerdictError("it must hold one JSON object.")
    accepted = data.get("accepted")
    if accepted is not None and not (type(accepted) is int and 1 <= accepted <= direction_count):
        raise VerdictError(
            f'"accepted" must be a rank from 1 to {direction_count}, or null if every '
            "direction is a duplicate."
        )
    judged = accepted or direction_count
    notes = data.get("notes")
    if (
        not isinstance(notes, list)
        or len(notes) < judged
        or not all(isinstance(note, str) and note.strip() for note in notes)
    ):
        raise VerdictError(
            f'"notes" must be a list with one sentence for each of the {judged} directions '
            "you judged, in rank order."
        )
    closest = data.get("closest_reports")
    if not isinstance(closest, list) or not all(isinstance(item, str) for item in closest):
        raise VerdictError('"closest_reports" must be a list of report ids.')
    unknown = [item for item in closest if item not in report_ids]
    if unknown:
        raise VerdictError(
            f'"closest_reports" names reports that do not exist: {", ".join(unknown)}. Use the '
            f"ids of {INDEX_FILE}."
        )
    if accepted != 1 and not closest:
        raise VerdictError(
            '"closest_reports" must name at least one report, because you called a direction '
            "a duplicate."
        )
    return CheckResult(
        accepted,
        tuple(note.strip() for note in notes[:judged]),
        tuple(dict.fromkeys(closest))[:MAX_CLOSEST],
    )


def _unchecked(reason: str) -> CheckResult:
    logger.warning("A duplicate check failed, the first direction is accepted: %s", reason)
    return CheckResult(
        1, (f"Accepted without a duplicate check, because the check failed: {reason}",)
    )


def _keep_verdict(verdict: Path, kept: Path) -> None:
    """Copy the session's verdict file next to the logs, unless it is not a plain file."""
    kept.unlink(missing_ok=True)
    if verdict.is_file() and not verdict.is_symlink():
        shutil.copyfile(verdict, kept)


class SessionChecker:
    """Runs each check as a harness session of `settings.checker_model` in its own sandbox.

    The session's usage is logged to the agent whose proposal it checks.
    """

    def __init__(
        self,
        storage: Storage,
        harnesses: Mapping[str, Harness],
        new_sandbox: Callable[[Billing], Sandbox],
        settings: Callable[[], Settings],
        sandbox_env: Mapping[str, str] | None = None,
    ) -> None:
        self._storage = storage
        self._harnesses = harnesses
        self._new_sandbox = new_sandbox
        self._settings = settings
        self._sandbox_env = dict(sandbox_env or {})
        self._judging: dict[str, asyncio.Task[CheckResult]] = {}

    async def check(self, agent: Agent, directions: Sequence[str]) -> CheckResult:
        """Raises `CheckEnded` when the check is ended by `end` or `close`."""
        reports = self._storage.list_research_reports()
        if not reports:
            return CheckResult(1, ("Accepted without a check: there are no reports yet.",))
        judge = asyncio.create_task(self._judge(agent, directions, reports))
        self._judging[agent.id] = judge
        try:
            return await judge
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            raise CheckEnded(f"the check of agent {agent.id} was ended") from None
        except Exception as error:
            logger.exception("The duplicate check of agent %s raised", agent.id)
            return _unchecked(f"{error}")
        finally:
            self._judging.pop(agent.id, None)

    async def end(self, agent_id: str) -> None:
        """End the agent's running check, if any, and wait until its sandbox is stopped. Its
        proposal stays unchecked."""
        await self._cancel([task] if (task := self._judging.get(agent_id)) else [])

    async def close(self) -> None:
        """End every running check."""
        await self._cancel(list(self._judging.values()))

    async def _cancel(self, tasks: list[asyncio.Task]) -> None:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _judge(
        self, agent: Agent, directions: Sequence[str], reports: Sequence[Report]
    ) -> CheckResult:
        """One session, resumed once if its verdict file is missing or invalid."""
        settings = self._settings()
        ref = settings.checker_model
        logs = self._storage.logs_dir(agent.id)
        log_model(logs / CHECKER_MODEL_FILE, ref)
        harness = self._harnesses.get(ref.harness)
        if harness is None:
            return _unchecked(f"there is no harness named `{ref.harness}`.")
        try:
            env = {
                **self._sandbox_env,
                **credentials_env(ref.harness, settings.billing),
                **harness.model_env(ref),
            }
        except MissingApiKey as error:
            return _unchecked(str(error))
        workspace = self._prepare(agent, directions, reports)
        prompt = checker_prompt(settings, agent.type, directions)
        (logs / CHECKER_PROMPT_FILE).write_text(prompt)
        report_ids = {report.id for report in reports}
        deadline = asyncio.get_running_loop().time() + settings.checker_time_s
        command = harness.start_command(prompt, ref)
        sandbox = self._new_sandbox(settings.billing)
        try:
            await sandbox.start(workspace, env, settings.checker_time_s + SANDBOX_MARGIN_S)
            for last_try in (False, True):
                end = await run_session(
                    self._storage, agent.id, sandbox, harness, command, logs / CHECKER_LOG,
                    model=ref.model, deadline=deadline,
                )  # fmt: skip
                if end.over_limit:
                    return _unchecked(f"it took longer than {settings.checker_time_s:.0f} s.")
                if failure := harness_failure(end.outcome):
                    return _unchecked(f"the {ref.harness} session {failure}")
                try:
                    return parse_verdict(
                        (workspace / VERDICT_FILE).read_text(), len(directions), report_ids
                    )
                except FileNotFoundError:
                    problem = "the file does not exist."
                except VerdictError as error:
                    problem = str(error)
                if last_try or not end.outcome.session_id:
                    return _unchecked(f"its {VERDICT_FILE} was not usable: {problem}")
                message = checker_retry_message(problem, VERDICT_FILE)
                command = harness.resume_command(end.outcome.session_id, message, ref)
        finally:
            await sandbox.stop()
            _keep_verdict(workspace / VERDICT_FILE, logs / VERDICT_FILE)
            shutil.rmtree(workspace, ignore_errors=True)

    def _prepare(self, agent: Agent, directions: Sequence[str], reports: Sequence[Report]) -> Path:
        """Lay out a fresh checker workspace: the library of the reports and the proposal."""
        workspace = self._storage.agent_dir(agent.id) / CHECKER_DIR
        shutil.rmtree(workspace, ignore_errors=True)
        write_library(self._storage, workspace, reports)
        kind = self._settings().agent_type(agent.type)
        proposal = {
            "agent_type": agent.type,
            "instruction": kind.instruction if kind else "",
            "directions": list(directions),
        }
        (workspace / PROPOSAL_FILE).write_text(json.dumps(proposal, indent=1))
        return workspace
