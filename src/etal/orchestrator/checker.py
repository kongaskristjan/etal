"""The duplicate checker interface awaited by the propose route, and a checker that accepts all."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from etal.storage import Agent


@dataclass(frozen=True)
class CheckResult:
    """The checker's decision on an agent's ranked directions."""

    accepted_rank: int | None
    """1-based rank of the first direction that does not duplicate prior research; None if
    all of them do, which turns the agent into a Compound agent."""
    notes: Sequence[str] = ()
    """One remark per direction in rank order, shown to the agent. May be shorter than the
    directions; remarks on ranks after the accepted one are dropped."""
    closest_report_ids: Sequence[str] = ()
    """The prior reports closest to the duplicates. When nothing is accepted they are given to
    the agent to compound on."""


class Checker(Protocol):
    async def check(self, agent: Agent, directions: Sequence[str]) -> CheckResult:
        """Judge the directions, best first. May take minutes; an exception means the check
        failed and is run again when the agent repeats its proposal."""
        ...


class AcceptFirstChecker:
    """Accepts every agent's favourite direction without looking at prior research."""

    async def check(self, agent: Agent, directions: Sequence[str]) -> CheckResult:
        return CheckResult(accepted_rank=1)
