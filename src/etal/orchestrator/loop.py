"""The orchestrator: spawns agents while the swarm runs and plays each one through its life.

One `Orchestrator` per process, owned by the app's lifespan. It holds the GPU pool, the
duplicate checker, the harnesses and the sandbox backend, serves the agent API through
`router`, and runs one task per active agent next to the task that spawns them. The swarm
settings are read from storage for every spawning decision. When too many agents in a row
fail, it pauses the swarm itself.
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
from etal.harness.fake import FakeHarness
from etal.orchestrator.api import agent_api_router, deliver_report, gpu_usage_logger, proposal_state
from etal.orchestrator.checker import SessionChecker
from etal.orchestrator.gpu import GpuPool
from etal.orchestrator.prompts import NOT_SUBMITTED_MESSAGE, agent_prompt, wrap_up_message
from etal.orchestrator.sampling import choose_model, choose_type, sample_reports
from etal.orchestrator.sessions import RunEnd, harness_failure, run_session
from etal.sandbox.base import Sandbox
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import Settings, current_settings, save_settings
from etal.storage import Agent, AgentStatus, DeliveryReason, Storage

logger = logging.getLogger(__name__)

KIT_DIR = "kit"
SESSION_LOG = "session.log"
PROMPT_FILE = "prompt.md"
RESUME_FILE = "resume.md"
SANDBOX_MARGIN_S = 120.0
"""How much later than the agent's own deadlines the sandbox's safety time limit is."""
SHUTDOWN_REASON = "The orchestrator was shut down while the agent was running."
STOPPED_REASON = "stopped by the human"


def session_log(storage: Storage, agent_id: str) -> Path:
    """The file an agent's harness output is appended to, across its start and its resume."""
    return storage.logs_dir(agent_id) / SESSION_LOG


class Orchestrator:
    """The swarm of one data directory. Use it as an async context manager, or `start`/`stop`.

    `base_url` is where the agents reach `router`, which the app has to mount. `tick_s` is
    how often the settings and assignments are looked at when nothing else happens; `wake`
    makes the next look immediate. `end_after_submit_s` is how long a session may go on after
    its report was accepted before it is interrupted.
    """

    def __init__(
        self,
        storage: Storage,
        base_url: str,
        *,
        harnesses: Mapping[str, Harness] | None = None,
        sandbox_factory: Callable[[], Sandbox] | None = None,
        sandbox_env: Mapping[str, str] | None = None,
        rng: random.Random | None = None,
        tick_s: float = 1.0,
        end_after_submit_s: float = 10.0,
    ) -> None:
        self.storage = storage
        self.harnesses: Mapping[str, Harness] = harnesses or {
            "fake": FakeHarness(),
            "claude": ClaudeHarness(),
            "codex": CodexHarness(),
        }
        self.pool = GpuPool([self.settings().fake_gpu_mb], on_release=gpu_usage_logger(storage))
        self._kit = (storage.data_dir / KIT_DIR).resolve()
        install_kit(self._kit)
        self._new_sandbox = sandbox_factory or (lambda: SubprocessSandbox(path=[self._kit]))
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
        self._submitted: dict[str, asyncio.Event] = {}
        self._failures_in_a_row = 0
        self.pause_reason: str | None = None
        """Why the orchestrator paused the swarm itself; None once the swarm is started again."""
        self._wake = asyncio.Event()
        self._spawner: asyncio.Task[None] | None = None
        self._unusable_models: object = None
        self._stopped: set[str] = set()

    def settings(self) -> Settings:
        return current_settings(self.storage)[0]

    @property
    def active_agent_ids(self) -> list[str]:
        """The agents that hold a concurrency slot, oldest first."""
        return list(self._runs)

    def wake(self) -> None:
        """Look at the settings and assignments now instead of at the next tick."""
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
        """Spawn agents until the swarm is paused, full or at its spend cap."""
        storage = self.storage
        settings, revision_id = current_settings(storage)
        if settings.running:
            self.pause_reason = None
        models = [model for model in settings.models if model.harness in self.harnesses]
        if settings.running and not any(model.weight > 0 for model in models):
            if self._unusable_models != settings.models:
                self._unusable_models = settings.models
                logger.warning(
                    "No agent can be spawned: none of the models in the settings uses a known "
                    "harness (%s)",
                    ", ".join(self.harnesses),
                )
            return
        while (
            settings.running
            and len(self._runs) < settings.concurrency
            and not (
                settings.spend_cap_usd is not None
                and storage.total_usage().cost_usd >= settings.spend_cap_usd
            )
        ):
            assignment = storage.take_assignment_slot()
            reports = storage.list_reports()
            model = choose_model(models, self._rng)
            agent = storage.create_agent(
                type=assignment.agent_type
                if assignment
                else choose_type(
                    settings.type_probabilities,
                    len(reports),
                    settings.min_reports_for_prior_types,
                    self._rng,
                ),
                harness=model.harness,
                model=model.model,
                cost_budget_usd=settings.cost_budget_usd,
                time_budget_s=settings.time_budget_s,
                settings_revision_id=revision_id,
                assignment_id=assignment.id if assignment else None,
                human_message=(assignment.message or None) if assignment else None,
            )
            subset = sample_reports(
                agent.type,
                reports,
                selected=assignment.report_ids if assignment else (),
                subset_size=settings.subset_size,
                new_report_boost=settings.new_report_boost,
                new_report_count=settings.new_report_count,
                rng=self._rng,
            )
            self._runs[agent.id] = asyncio.create_task(
                self._run(agent, settings, subset), name=f"agent-{agent.id}"
            )

    async def _run(
        self, agent: Agent, settings: Settings, subset: Sequence[tuple[str, DeliveryReason]]
    ) -> None:
        """An agent's task: play it, then always stop its sandbox and settle its outcome.

        Cancelling the task is a deliberate stop, by a shutdown or by `stop_agent`: the agent
        fails, but does not count as a failure in a row.
        """
        sandbox = self._new_sandbox()
        self._submitted[agent.id] = asyncio.Event()
        failure: str | None = SHUTDOWN_REASON
        stopped = False
        try:
            failure = await self._play(agent, settings, subset, sandbox)
        except asyncio.CancelledError:
            stopped = True
            raise
        except OSError as error:
            failure = f"The {agent.harness} harness could not be run: {error}"
        except Exception as error:
            logger.exception("Running agent %s failed", agent.id)
            failure = f"The orchestrator failed while running the agent: {error!r}"
        finally:
            try:
                await sandbox.stop()
            finally:
                if agent.id in self._stopped:
                    stopped, failure = True, STOPPED_REASON
                succeeded = bool(self.storage.get_agent(agent.id).report_id)
                if not succeeded:
                    self.storage.update_agent(
                        agent.id, status=AgentStatus.FAILED, failure_reason=failure
                    )
                del self._runs[agent.id]
                del self._submitted[agent.id]
                if not stopped:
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
        subset: Sequence[tuple[str, DeliveryReason]],
        sandbox: Sandbox,
    ) -> str | None:
        """Run the agent's session, with at most one resume. Returns why it has no report, or
        None once its report is submitted.

        The resume is the wrap-up under the grace budgets if the budget ran out, or a reminder
        to submit if the session ended early; the reminder runs on what is left of the budget
        plus the grace budgets.
        """
        storage = self.storage
        for report_id, reason in subset:
            deliver_report(storage, agent.id, report_id, reason)
        prompt = agent_prompt(settings, agent)
        logs = storage.logs_dir(agent.id)
        (logs / PROMPT_FILE).write_text(prompt)
        harness = self.harnesses[agent.harness]
        log_hint = f"the end of {session_log(storage, agent.id)} shows what happened."
        env = {
            **self._sandbox_env,
            "ETAL_URL": self._base_url,
            "ETAL_TOKEN": agent.api_token,
            "PYTHONPATH": str(self._kit),
        }
        clock = asyncio.get_running_loop().time
        storage.update_agent(agent.id, status=AgentStatus.STARTING)
        deadline = clock() + agent.time_budget_s
        await sandbox.start(
            storage.workspace_dir(agent.id),
            env,
            agent.time_budget_s + settings.grace_time_s + SANDBOX_MARGIN_S,
        )

        async def session(command: list[str], cost_limit: float, deadline: float) -> RunEnd:
            return await run_session(
                storage, agent.id, sandbox, harness, command, session_log(storage, agent.id),
                model=agent.model, deadline=deadline, cost_limit=cost_limit,
                on_session_id=lambda session_id: storage.update_agent(
                    agent.id, session_id=session_id
                ),
                submitted=self._submitted[agent.id], end_after_submit_s=self._end_after_submit_s,
            )  # fmt: skip

        command = harness.start_command(prompt, agent.model)
        first = await session(command, agent.cost_budget_usd, deadline)
        if storage.get_agent(agent.id).report_id:
            return None
        if first.over_limit:
            if proposal_state(storage.list_proposals(agent.id)) in ("not_proposed", "checking"):
                return (
                    "The budget ran out before a research direction was accepted, so there "
                    "was nothing to write up."
                )
            storage.update_agent(agent.id, status=AgentStatus.WRAPPING_UP)
            message = wrap_up_message(settings)
            cost_limit = storage.agent_usage(agent.id).cost_usd + settings.grace_cost_usd
            deadline = clock() + settings.grace_time_s
        else:
            if failure := harness_failure(first.outcome):
                return f"The {agent.harness} session {failure}; {log_hint}"
            message = NOT_SUBMITTED_MESSAGE
            cost_limit = agent.cost_budget_usd + settings.grace_cost_usd
            deadline += settings.grace_time_s
        session_id = first.outcome.session_id
        if not session_id:
            return (
                f"The {agent.harness} session stopped without a submitted report and without "
                f"a session id to resume it with; {log_hint}"
            )
        (logs / RESUME_FILE).write_text(message + "\n")
        command = harness.resume_command(session_id, message, agent.model)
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
