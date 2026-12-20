"""Following one harness run on behalf of an agent: its usage goes to the agent's usage log as
it accrues, and the run is interrupted when it reaches its cost limit or its deadline, or when
it lingers after the agent's report was accepted."""

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from etal.harness.base import Harness, SessionStarted
from etal.harness.base import Usage as RunUsage
from etal.harness.pricing import summed_cost
from etal.harness.session import Session, SessionOutcome
from etal.sandbox.base import Sandbox
from etal.settings import ModelRef
from etal.storage import Storage, Usage

MODEL_FILE = "model.json"
CHECKER_MODEL_FILE = "checker-model.json"
ERROR_TEXT_LIMIT = 500
SANDBOX_MARGIN_S = 120.0
"""How much later than the deadlines of the runs in a sandbox its own safety time limit is."""


def log_model(path: Path, ref: ModelRef) -> None:
    """Keep the exact model choice requested for this session, including any CLI defaults."""
    path.write_text(json.dumps(asdict(ref), indent=2) + "\n")


@dataclass(frozen=True)
class RunEnd:
    outcome: SessionOutcome
    over_limit: bool
    """The run was interrupted because it reached its cost limit or its deadline."""


async def run_session(
    storage: Storage,
    agent_id: str,
    sandbox: Sandbox,
    harness: Harness,
    command: Sequence[str],
    log_path: Path,
    *,
    model: str,
    deadline: float | None,
    cost_limit: float | None = None,
    on_session_id: Callable[[str], None] | None = None,
    submitted: asyncio.Event | None = None,
    end_after_submit_s: float = 0.0,
) -> RunEnd:
    """Run one start or resume command to its end and log its usage to `agent_id`.

    `deadline` is a time of the event loop's clock. `cost_limit` is compared with the agent's
    total logged cost, so it also counts what others logged for the agent meanwhile. None is no
    limit. Once
    `submitted` is set, the run has `end_after_submit_s` seconds to end by itself before it is
    interrupted.
    """
    session = await Session.start(sandbox, harness, command, log_path)
    logged = RunUsage()

    def log(usage: RunUsage) -> None:
        nonlocal logged
        increment = _increment(model, logged, usage)
        if increment != Usage():
            storage.log_usage(agent_id, increment)
        logged = usage

    async def follow() -> bool:
        """Log the usage as it comes; True if the run reached its cost limit or deadline."""
        try:
            async with asyncio.timeout_at(deadline):
                async for event in session.events():
                    if isinstance(event, SessionStarted) and on_session_id:
                        on_session_id(event.session_id)
                    elif isinstance(event, RunUsage):
                        log(event)
                        spent = storage.agent_usage(agent_id).cost_usd
                        if cost_limit is not None and spent >= cost_limit:
                            return True
        except TimeoutError:
            return True
        return False

    async def end_after_submit(submitted: asyncio.Event) -> None:
        await submitted.wait()
        await asyncio.sleep(end_after_submit_s)
        await session.interrupt()

    ender = asyncio.create_task(end_after_submit(submitted)) if submitted else None
    try:
        if over_limit := await follow():
            await session.interrupt()
        outcome = await session.wait()
    finally:
        if ender:
            ender.cancel()
    log(outcome.usage)
    return RunEnd(outcome, over_limit)


def harness_failure(outcome: SessionOutcome) -> str | None:
    """How a run that ended by itself went wrong, as the end of a sentence; None if it did not."""
    if outcome.result is None:
        return f"crashed with exit status {outcome.exit_code}"
    if outcome.result.error:
        return f"reported an error: {outcome.result.error[:ERROR_TEXT_LIMIT]}"
    return None


def _increment(model: str, before: RunUsage, now: RunUsage) -> Usage:
    """What a run used between two of its running totals, as a usage log entry. A harness that
    reports no cost has its totals priced by the table."""

    def cost(usage: RunUsage) -> float:
        if usage.cost_usd is not None:
            return usage.cost_usd
        if usage == RunUsage():
            return 0.0
        return summed_cost(
            model,
            usage.input_tokens,
            usage.output_tokens,
            usage.cache_read_tokens,
            usage.cache_write_tokens,
        )

    return Usage(
        input_tokens=now.input_tokens - before.input_tokens,
        output_tokens=now.output_tokens - before.output_tokens,
        cache_read_tokens=now.cache_read_tokens - before.cache_read_tokens,
        cache_write_tokens=now.cache_write_tokens - before.cache_write_tokens,
        cost_usd=cost(now) - cost(before),
    )
