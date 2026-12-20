"""The swarm's state for the header of every page, and the checked way to change settings."""

import dataclasses
from dataclasses import dataclass

from fastapi import Request

from etal.settings import LABELS, Settings, SettingsError, current_settings, save_settings
from etal.storage import TERMINAL_STATUSES, AgentStatus, SpecialType, Storage
from etal.web.ui import get_storage

ACTIVE_STATUSES = tuple(sorted(set(AgentStatus) - TERMINAL_STATUSES))


@dataclass(frozen=True)
class SwarmStatus:
    running: bool
    active: int
    """The researchers at work; agents the human launched are outside the concurrency limit."""
    concurrency: int
    spent_usd: float
    cap_usd: float | None
    pause_reason: str | None
    idle_reason: str | None
    """Why the running swarm spawns nothing into a free slot."""

    @property
    def state(self) -> str:
        """`running`, `paused`, or `capped`: running, but the spend cap stops new agents."""
        capped = self.cap_usd is not None and self.spent_usd >= self.cap_usd
        return "paused" if not self.running else ("capped" if capped else "running")


def swarm_status(request: Request) -> SwarmStatus:
    storage = get_storage(request)
    settings, _ = current_settings(storage)
    at_work = storage.list_agents(*ACTIVE_STATUSES)
    return SwarmStatus(
        running=settings.running,
        active=sum(agent.type != SpecialType.OVERVIEW for agent in at_work),
        concurrency=settings.concurrency,
        spent_usd=storage.total_usage().cost_usd,
        cap_usd=settings.spend_cap_usd,
        pause_reason=request.app.state.orchestrator.pause_reason,
        idle_reason=request.app.state.orchestrator.idle_reason,
    )


def save_checked(storage: Storage, settings: Settings) -> int:
    """Save the settings as `save_settings` does, but refuse a running swarm without a goal."""
    if settings.running and not settings.goal:
        raise SettingsError(
            [f"{LABELS['goal']} is empty, but the swarm is running: keep a goal, or pause first."]
        )
    return save_settings(storage, settings)


def set_running(storage: Storage, running: bool) -> int:
    """Start or pause the swarm as a new settings revision; `SettingsError` without a goal."""
    settings, _ = current_settings(storage)
    return save_checked(storage, dataclasses.replace(settings, running=running))
