"""Assignments area: instructions the human promotes, given to future agents with a probability,
and which agents received them."""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from etal.storage.agents import Agent, _agent
from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,
    instruction TEXT NOT NULL,
    probability REAL NOT NULL,
    max_agents INTEGER,
    agent_type TEXT,
    report_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    stopped_at TEXT
);
CREATE TABLE IF NOT EXISTS received_assignments (
    agent_id TEXT NOT NULL REFERENCES agents(id),
    assignment_id INTEGER NOT NULL REFERENCES assignments(id),
    PRIMARY KEY (agent_id, assignment_id)
);
"""

_SELECT = (
    "SELECT assignments.*, (SELECT COUNT(*) FROM received_assignments"
    " WHERE assignment_id = assignments.id) AS received FROM assignments"
)


@dataclass(frozen=True, slots=True)
class Assignment:
    """Each new agent receives `instruction` (and the picked `report_ids`) with `probability`,
    if its type is `agent_type` (None: any type), until `max_agents` (None: no maximum) have
    received it or the human stopped it. `received` counts the agents that did."""

    id: int
    instruction: str
    probability: float
    max_agents: int | None
    agent_type: str | None
    report_ids: tuple[str, ...]
    created_at: str
    stopped_at: str | None
    received: int

    @property
    def full(self) -> bool:
        return self.max_agents is not None and self.received >= self.max_agents

    @property
    def active(self) -> bool:
        return self.stopped_at is None and not self.full


def _assignment(row: sqlite3.Row) -> Assignment:
    values = dict(row)
    values["report_ids"] = tuple(json.loads(values["report_ids"]))
    return Assignment(**values)


class AssignmentsStore(StoreBase):
    def create_assignment(
        self,
        *,
        instruction: str,
        probability: float,
        max_agents: int | None = None,
        agent_type: str | None = None,
        report_ids: Iterable[str] = (),
    ) -> Assignment:
        with self.db:
            (assignment_id,) = self.db.execute(
                "INSERT INTO assignments (instruction, probability, max_agents, agent_type,"
                " report_ids, created_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
                (
                    instruction,
                    probability,
                    max_agents,
                    agent_type,
                    json.dumps(list(report_ids)),
                    utc_now(),
                ),
            ).fetchone()
        return self._require_assignment(assignment_id)

    def get_assignment(self, assignment_id: int) -> Assignment | None:
        row = self.db.execute(f"{_SELECT} WHERE id = ?", (assignment_id,)).fetchone()
        return _assignment(row) if row else None

    def list_assignments(self) -> list[Assignment]:
        """All assignments, oldest first."""
        return [_assignment(row) for row in self.db.execute(f"{_SELECT} ORDER BY id")]

    def active_assignments(self) -> list[Assignment]:
        """The assignments new agents can still receive, oldest first."""
        return [assignment for assignment in self.list_assignments() if assignment.active]

    def change_assignment(
        self, assignment_id: int, *, probability: float, max_agents: int | None
    ) -> Assignment | None:
        with self.db:
            self.db.execute(
                "UPDATE assignments SET probability = ?, max_agents = ? WHERE id = ?",
                (probability, max_agents, assignment_id),
            )
        return self.get_assignment(assignment_id)

    def stop_assignment(self, assignment_id: int) -> Assignment | None:
        """No further agent receives the assignment; those that did keep it."""
        with self.db:
            self.db.execute(
                "UPDATE assignments SET stopped_at = ? WHERE id = ? AND stopped_at IS NULL",
                (utc_now(), assignment_id),
            )
        return self.get_assignment(assignment_id)

    def record_received(self, agent_id: str, assignment_ids: Iterable[int]) -> None:
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO received_assignments (agent_id, assignment_id)"
                " VALUES (?, ?)",
                [(agent_id, assignment_id) for assignment_id in assignment_ids],
            )

    def assignments_of(self, agent_id: str) -> list[Assignment]:
        """The assignments an agent received, oldest first."""
        rows = self.db.execute(
            f"{_SELECT} WHERE id IN (SELECT assignment_id FROM received_assignments"
            " WHERE agent_id = ?) ORDER BY id",
            (agent_id,),
        )
        return [_assignment(row) for row in rows]

    def assignment_ids_by_agent(self) -> dict[str, list[int]]:
        """The ids of the assignments each agent received, ascending."""
        result: dict[str, list[int]] = {}
        rows = self.db.execute(
            "SELECT agent_id, assignment_id FROM received_assignments ORDER BY assignment_id"
        )
        for agent_id, assignment_id in rows:
            result.setdefault(agent_id, []).append(assignment_id)
        return result

    def agents_by_assignment(self) -> dict[int, list[Agent]]:
        """The agents that received each assignment, in creation order."""
        result: dict[int, list[Agent]] = {}
        rows = self.db.execute(
            "SELECT received_assignments.assignment_id AS received_id, agents.*"
            " FROM received_assignments JOIN agents ON agents.id = received_assignments.agent_id"
            " ORDER BY agents.rowid"
        )
        for row in rows:
            values = dict(row)
            result.setdefault(values.pop("received_id"), []).append(_agent(values))
        return result

    def _require_assignment(self, assignment_id: int) -> Assignment:
        assignment = self.get_assignment(assignment_id)
        if assignment is None:
            raise KeyError(assignment_id)
        return assignment
