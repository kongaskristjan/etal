"""The orchestrator: spawns agents while the swarm runs and plays each one through its life.

One `Orchestrator` per process, owned by the app's lifespan. It holds the GPU pool, the
duplicate checker, the harnesses and the sandbox backend, serves the agent API through
`router`, and runs one task per active agent next to the task that spawns them. The swarm
settings are read from storage for every spawning decision. When too many agents in a row
fail, it pauses the swarm itself; when it cannot spawn although a slot is free, it says why in
`idle_reason`. The overview agent is launched by the human and runs next to
the swarm: outside the concurrency limit, and also while the swarm is paused.
"""

import asyncio
import contextlib
import dataclasses
import logging
import random
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from etal.agentkit import install_kit
from etal.harness.base import Harness
from etal.harness.claude import ClaudeHarness
from etal.harness.codex import CodexHarness
from etal.harness.credentials import Billing, MissingApiKey, credentials_env
from etal.harness.fake import FakeHarness
from etal.harness.transcript import orchestrator_line
from etal.orchestrator.api import (
    WORKSPACE_REPORTS,
    agent_api_router,
    can_write,
    clear_workspace,
    create_report_folder,
    deliver_report,
    gpu_usage_logger,
    own_report_id,
)
from etal.orchestrator.checker import SessionChecker
from etal.orchestrator.gpu import GpuPool
from etal.orchestrator.library import write_library
from etal.orchestrator.prompts import (
    NOT_SUBMITTED_MESSAGE,
    agent_prompt,
    overview_prompt,
    wrap_up_message,
)
from etal.orchestrator.sampling import (
    choose_model,
    choose_type,
    roll_assignments,
    sample_reports,
)
from etal.orchestrator.sessions import (
    MODEL_FILE,
    SANDBOX_MARGIN_S,
    RunEnd,
    harness_failure,
    log_model,
    run_session,
)
from etal.sandbox.base import Sandbox
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import ModelRef, Settings, current_settings, save_settings
from etal.storage import Agent, AgentStatus, DeliveryReason, SpecialType, Storage, utc_now

logger = logging.getLogger(__name__)

KIT_DIR = "kit"
SESSION_LOG = "session.log"
PROMPT_FILE = "prompt.md"
RESUME_FILE = "resume.md"
SHUTDOWN_REASON = "The orchestrator was shut down while the agent was running."
STOPPED_REASON = "stopped by the human"


class LaunchError(Exception):
    """An agent the human asked for cannot be launched; the message says what to change."""


def default_harnesses(fake: FakeHarness | None = None) -> dict[str, Harness]:
    """Every harness by its name in the settings. `fake` replaces the fake harness, whose
    command depends on where the sandbox has the fake agent."""
    return {"fake": fake or FakeHarness(), "claude": ClaudeHarness(), "codex": CodexHarness()}


def session_log(storage: Storage, agent_id: str) -> Path:
    """The file an agent's harness output is appended to, across its start and its resume."""
    return storage.logs_dir(agent_id) / SESSION_LOG


class Orchestrator:
    """The swarm of one data directory. Use it as an async context manager, or `start`/`stop`.

    `base_url` is where the agents reach `router`, which the app has to mount.
    `sandbox_factory(billing)` makes a sandbox for a session billed that way. `gpus_mb` is
    the memory of the node's GPUs; without any, agents share the fake GPU of the settings.
    `kit_path` is where the sandboxes see the agent kit, if not at its host path. `tick_s` is
    how often the settings are looked at when nothing else happens; `wake` makes the next
    look immediate. `end_after_submit_s` is how long a session may go on after its report was
    accepted before it is interrupted.
    """

    def __init__(
        self,
        storage: Storage,
        base_url: str,
        *,
        harnesses: Mapping[str, Harness] | None = None,
        sandbox_factory: Callable[[Billing], Sandbox] | None = None,
        sandbox_env: Mapping[str, str] | None = None,
        gpus_mb: Sequence[int] = (),
        kit_path: str | None = None,
        rng: random.Random | None = None,
        tick_s: float = 1.0,
        end_after_submit_s: float = 10.0,
    ) -> None:
        self.storage = storage
        self.harnesses: Mapping[str, Harness] = harnesses or default_harnesses()
        self.pool = GpuPool(
            gpus_mb or [self.settings().fake_gpu_mb],
            on_release=gpu_usage_logger(storage),
            fake=not gpus_mb,
        )
        self._kit = (storage.data_dir / KIT_DIR).resolve()
        install_kit(self._kit)
        self._kit_path = kit_path or str(self._kit)
        self._new_sandbox = sandbox_factory or (lambda billing: SubprocessSandbox(path=[self._kit]))
        self._sandbox_env = dict(sandbox_env or {})
        self.checker = SessionChecker(
            storage, self.harnesses, self._new_sandbox, self.settings, self._sandbox_env
        )
        self.router = agent_api_router(
            storage, self.pool, self.checker, self.settings, self._report_submitted
        )
        self._base_url = base_url
        self._rng = rng or random.Random()
        self._tick_s = tick_s
        self._end_after_submit_s = end_after_submit_s
        self._runs: dict[str, asyncio.Task[None]] = {}
        self._special: set[str] = set()
        """The running agents that hold no concurrency slot and do not count as the swarm's
        successes or failures: the ones launched by the human."""
        self._submitted: dict[str, asyncio.Event] = {}
        self._failures_in_a_row = 0
        self.pause_reason: str | None = None
        """Why the orchestrator paused the swarm itself; None once the swarm is started again."""
        self.idle_reason: str | None = None
        """Why the running swarm spawns no agent into a free slot, eg. no type is eligible."""
        self._wake = asyncio.Event()
        self._spawner: asyncio.Task[None] | None = None
        self._stopped: set[str] = set()

    def settings(self) -> Settings:
        return current_settings(self.storage)[0]

    @property
    def active_agent_ids(self) -> list[str]:
        """The agents that hold a concurrency slot, oldest first."""
        return [agent_id for agent_id in self._runs if agent_id not in self._special]

    @property
    def running_agent_ids(self) -> list[str]:
        """Every agent whose task runs, those launched by the human included; oldest first."""
        return list(self._runs)

    def wake(self) -> None:
        """Look at the settings now instead of at the next tick."""
        self._wake.set()

    async def stop_agent(self, agent_id: str) -> bool:
        """Stop an active agent's session and sandbox; without a report it fails as stopped by
        the human. False if the agent is not active."""
        task = self._runs.get(agent_id)
        if task is None:
            return False
        if agent_id not in self._stopped:
            self._stopped.add(agent_id)
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self._stopped.discard(agent_id)
        return True

    async def start(self) -> None:
        self._spawner = asyncio.create_task(self._spawn_forever(), name="orchestrator")

    async def stop(self) -> None:
        """Stop spawning, fail the agents that still run and stop every sandbox. Idempotent."""
        tasks = [*self._runs.values()]
        if self._spawner:
            tasks.append(self._spawner)
            self._spawner = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.checker.close()

    async def __aenter__(self) -> "Orchestrator":
        await self.start()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.stop()

    async def _spawn_forever(self) -> None:
        while True:
            self._wake.clear()
            try:
                self._spawn_due()
            except Exception:
                logger.exception("Spawning agents failed; trying again at the next tick")
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self._tick_s):
                    await self._wake.wait()

    def _spawn_due(self) -> None:
        """Spawn agents until the swarm is paused, full or at its spend cap, or no type is due."""
        storage = self.storage
        settings, revision_id = current_settings(storage)
        if settings.running:
            self.pause_reason = None
        was_idle, self.idle_reason = self.idle_reason, None
        models = [model for model in settings.models if model.harness in self.harnesses]
        if settings.running and not any(model.weight > 0 for model in models):
            self._idle(
                "No agent can be spawned: no model with a weight above 0 uses a harness of this "
                f"server ({', '.join(self.harnesses)}). Change the models in Settings.",
                was_idle,
            )
            return
        while (
            settings.running
            and len(self.active_agent_ids) < settings.concurrency
            and not (
                settings.spend_cap_usd is not None
                and storage.total_usage().cost_usd >= settings.spend_cap_usd
            )
        ):
            reports = storage.list_research_reports()
            kind = choose_type(settings.agent_types, len(reports), self._rng)
            if kind is None:
                self._idle(_no_eligible_type(settings, len(reports)), was_idle)
                return
            model = choose_model(models, self._rng)
            agent = storage.create_agent(
                type=kind.name,
                harness=model.harness,
                model=model.model,
                cost_budget_usd=settings.cost_budget_usd,
                time_budget_s=settings.time_budget_s,
                settings_revision_id=revision_id,
            )
            received = roll_assignments(
                storage.active_assignments(), agent.type, settings.several_assignments, self._rng
            )
            storage.record_received(agent.id, [assignment.id for assignment in received])
            subset = sample_reports(
                reports,
                count=kind.reports,
                selected=[report_id for a in received for report_id in a.report_ids],
                new_report_boost=settings.new_report_boost,
                new_report_count=settings.new_report_count,
                rng=self._rng,
            )
            self._runs[agent.id] = asyncio.create_task(
                self._run(agent, settings, model, subset), name=f"agent-{agent.id}"
            )

    def _idle(self, reason: str, was: str | None) -> None:
        """Show why nothing is spawned; logged when the reason is new."""
        if reason != was:
            logger.warning("%s", reason)
        self.idle_reason = reason

    def launch_overview(self, message: str = "") -> Agent:
        """Start an overview agent at once, with the human's `message` if there is one.

        Raises `LaunchError` when there is nothing to summarise or no harness to run it.
        """
        storage = self.storage
        settings, revision_id = current_settings(storage)
        ref = settings.overview_model
        if ref.harness not in self.harnesses:
            raise LaunchError(
                f"The overview model uses the harness `{ref.harness}`, which this server does "
                f"not have. Choose one of {', '.join(self.harnesses)} in the settings."
            )
        if not storage.list_research_reports():
            raise LaunchError("There are no reports to summarise yet.")
        agent = storage.create_agent(
            type=SpecialType.OVERVIEW,
            harness=ref.harness,
            model=ref.model,
            cost_budget_usd=settings.cost_budget_usd,
            time_budget_s=settings.time_budget_s,
            settings_revision_id=revision_id,
            human_message=message.strip() or None,
        )
        self._special.add(agent.id)
        self._runs[agent.id] = asyncio.create_task(
            self._run(agent, settings, ref, ()), name=f"agent-{agent.id}"
        )
        return agent

    async def _run(
        self,
        agent: Agent,
        settings: Settings,
        ref: ModelRef,
        subset: Sequence[tuple[str, DeliveryReason]],
    ) -> None:
        """An agent's task: play it, then always stop its sandbox and settle its outcome.

        Cancelling the task is a deliberate stop, by a shutdown or by `stop_agent`: the agent
        fails, but does not count as a failure in a row.
        """
        sandbox = self._new_sandbox(settings.billing)
        self._submitted[agent.id] = asyncio.Event()
        failure: str | None = SHUTDOWN_REASON
        stopped = False
        try:
            log_model(self.storage.logs_dir(agent.id) / MODEL_FILE, ref)
            failure = await self._play(agent, settings, ref, subset, sandbox)
        except asyncio.CancelledError:
            stopped = True
            raise
        except MissingApiKey as error:
            failure = str(error)
        except OSError as error:
            failure = f"The {agent.harness} harness could not be run: {error}"
        except Exception as error:
            logger.exception("Running agent %s failed", agent.id)
            failure = f"The orchestrator failed while running the agent: {error!r}"
        finally:
            try:
                await self.checker.end(agent.id)
                await sandbox.stop()
            finally:
                if agent.id in self._stopped:
                    stopped, failure = True, STOPPED_REASON
                ended = self.storage.get_agent(agent.id)
                succeeded = bool(ended.report_id)
                if not succeeded:
                    self.storage.update_agent(
                        agent.id, status=AgentStatus.FAILED, failure_reason=failure
                    )
                if self.settings().delete_workspaces:
                    clear_workspace(self.storage, ended)
                del self._runs[agent.id]
                del self._submitted[agent.id]
                if agent.id in self._special:
                    self._special.remove(agent.id)
                elif not stopped:
                    self._count_outcome(succeeded, failure)
                self._wake.set()

    def _report_submitted(self, agent_id: str) -> None:
        if event := self._submitted.get(agent_id):
            event.set()

    def _count_outcome(self, succeeded: bool, failure: str | None) -> None:
        """Count the failed agents in a row; pause the swarm once there are
        `pause_after_failures` of them, naming the last `failure`."""
        if succeeded:
            self._failures_in_a_row = 0
            return
        self._failures_in_a_row += 1
        settings = self.settings()
        if self._failures_in_a_row < settings.pause_after_failures:
            return
        self.pause_reason = (
            f"Paused after {self._failures_in_a_row} failed agents in a row. "
            f"Last failure: {failure}"
        )
        self._failures_in_a_row = 0
        save_settings(self.storage, dataclasses.replace(settings, running=False))
        logger.warning("%s", self.pause_reason)

    async def _play(
        self,
        agent: Agent,
        settings: Settings,
        ref: ModelRef,
        subset: Sequence[tuple[str, DeliveryReason]],
        sandbox: Sandbox,
    ) -> str | None:
        """Run the agent's session, with at most one resume. Returns why it has no report, or
        None once its report is submitted.

        A researcher starts with the reports of its `subset`, an overview agent with the
        library of all research reports and its report folder.

        The resume is the wrap-up under the grace budgets if the budget ran out, or a reminder
        to submit if the session ended early; the reminder runs on what is left of the budget
        plus the grace budgets.
        """
        storage = self.storage
        overview = agent.type == SpecialType.OVERVIEW
        if overview:
            reports = storage.list_research_reports()
            write_library(storage, storage.workspace_dir(agent.id), reports, detailed=True)
            create_report_folder(storage, agent)
            folder = f"{WORKSPACE_REPORTS}/{own_report_id(agent)}/"
            prompt = overview_prompt(settings, agent, len(reports), folder)
        else:
            for report_id, reason in subset:
                deliver_report(storage, agent.id, report_id, reason)
            seeds = [report_id for report_id, reason in subset if reason == DeliveryReason.SEED]
            given = {report_id for report_id, _ in subset}
            prompt = agent_prompt(settings, agent, seeds, storage.assignments_of(agent.id), given)
        logs = storage.logs_dir(agent.id)
        (logs / PROMPT_FILE).write_text(prompt)
        harness = self.harnesses[agent.harness]
        log_hint = "the end of its session log shows what happened."
        env = {
            **self._sandbox_env,
            **credentials_env(agent.harness, settings.billing),
            **harness.model_env(ref),
            "ETAL_URL": self._base_url,
            "ETAL_TOKEN": agent.api_token,
            "PYTHONPATH": self._kit_path,
        }
        clock = asyncio.get_running_loop().time
        storage.update_agent(agent.id, status=AgentStatus.STARTING)
        limited_time = agent.time_budget_s is not None
        deadline = sandbox_limit = None
        if limited_time:
            deadline = clock() + agent.time_budget_s
            sandbox_limit = agent.time_budget_s + settings.grace_time_s + SANDBOX_MARGIN_S
        await sandbox.start(storage.workspace_dir(agent.id), env, sandbox_limit)
        if overview:
            storage.update_agent(agent.id, status=AgentStatus.RESEARCHING)

        async def session(
            command: list[str], cost_limit: float | None, deadline: float | None
        ) -> RunEnd:
            return await run_session(
                storage, agent.id, sandbox, harness, command, session_log(storage, agent.id),
                model=agent.model, deadline=deadline, cost_limit=cost_limit,
                on_session_id=lambda session_id: storage.update_agent(
                    agent.id, session_id=session_id
                ),
                submitted=self._submitted[agent.id], end_after_submit_s=self._end_after_submit_s,
            )  # fmt: skip

        def plus_grace_cost(cost_usd: float) -> float | None:
            return cost_usd + settings.grace_cost_usd if agent.cost_budget_usd is not None else None

        command = harness.start_command(prompt, ref)
        first = await session(command, agent.cost_budget_usd, deadline)
        if storage.get_agent(agent.id).report_id:
            return None
        if first.over_limit:
            if not can_write(storage, agent):
                return (
                    "The budget ran out before a research direction was accepted, so there "
                    "was nothing to write up."
                )
            storage.update_agent(agent.id, status=AgentStatus.WRAPPING_UP)
            message = wrap_up_message(settings, agent)
            cost_limit = plus_grace_cost(storage.agent_usage(agent.id).cost_usd)
            deadline = clock() + settings.grace_time_s if limited_time else None
        else:
            if failure := harness_failure(first.outcome):
                return f"The {agent.harness} session {failure}; {log_hint}"
            message = NOT_SUBMITTED_MESSAGE
            cost_limit = plus_grace_cost(agent.cost_budget_usd or 0.0)
            deadline = deadline + settings.grace_time_s if limited_time else None
        session_id = first.outcome.session_id
        if not session_id:
            return (
                f"The {agent.harness} session stopped without a submitted report and without "
                f"a session id to resume it with; {log_hint}"
            )
        (logs / RESUME_FILE).write_text(message + "\n")
        with session_log(storage, agent.id).open("a", encoding="utf-8") as log:
            log.write(orchestrator_line(message, utc_now()) + "\n")
        command = harness.resume_command(session_id, message, ref)
        second = await session(command, cost_limit, deadline)
        if storage.get_agent(agent.id).report_id:
            return None
        if first.over_limit:
            return "The budget ran out and the agent did not submit a report in its wrap-up."
        if second.over_limit:
            return "The budget ran out before the agent submitted a report."
        if failure := harness_failure(second.outcome):
            return f"The {agent.harness} session {failure}; {log_hint}"
        return (
            f"The {agent.harness} session ended twice without a submitted report, the second "
            f"time after being reminded; {log_hint}"
        )


def _no_eligible_type(settings: Settings, report_count: int) -> str:
    """Why no agent type can be spawned at random with `report_count` research reports."""
    needs = ", ".join(
        f"{kind.name} {kind.min_reports}" for kind in settings.agent_types if kind.weight > 0
    )
    return (
        f"No agent can be spawned: every agent type with a weight needs more reports than the "
        f"{report_count} that exist ({needs}). Lower a minimum in Settings, or add a seed report."
    )
