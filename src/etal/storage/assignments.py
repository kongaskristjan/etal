"""Assignments area: work the human queued, as a number of agents of one type with a message."""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass

from etal.storage.agents import AgentType
from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY,
    agent_type TEXT NOT NULL,
    count INTEGER NOT NULL,
    remaining INTEGER NOT NULL,
    cancelled INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL,
    report_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class Assignment:
    """`remaining` of the `count` agents are still to be spawned; `cancelled` will not be."""

    id: int
    agent_type: AgentType
    count: int
    remaining: int
    cancelled: int
    message: str
    report_ids: tuple[str, ...]
    created_at: str


def _assignment(row: sqlite3.Row) -> Assignment:
    values = dict(row)
    values["agent_type"] = AgentType(values["agent_type"])
    values["report_ids"] = tuple(json.loads(values["report_ids"]))
    return Assignment(**values)


class AssignmentsStore(StoreBase):
    def create_assignment(
        self, *, agent_type: AgentType, count: int, message: str, report_ids: Iterable[str] = ()
    ) -> Assignment:
        """Queue `count` agents of a type, optionally with reports the human picked for them."""
        with self.db:
            row = self.db.execute(
                "INSERT INTO assignments (agent_type, count, remaining, message, report_ids,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?) RETURNING *",
                (agent_type, count, count, message, json.dumps(list(report_ids)), utc_now()),
            ).fetchone()
        return _assignment(row)

    def get_assignment(self, assignment_id: int) -> Assignment | None:
        row = self.db.execute("SELECT * FROM assignments WHERE id = ?", (assignment_id,)).fetchone()
        return _assignment(row) if row else None

    def list_assignments(self) -> list[Assignment]:
        """All assignments, oldest first."""
        rows = self.db.execute("SELECT * FROM assignments ORDER BY id")
        return [_assignment(row) for row in rows]

    def cancel_assignment(self, assignment_id: int) -> Assignment | None:
        """Spawn no more agents for an assignment; those already spawned keep running."""
        with self.db:
            row = self.db.execute(
                "UPDATE assignments SET cancelled = cancelled + remaining, remaining = 0"
                " WHERE id = ? RETURNING *",
                (assignment_id,),
            ).fetchone()
        return _assignment(row) if row else None

    def take_assignment_slot(self) -> Assignment | None:
        """Claim one agent of the oldest assignment that has any left to spawn.

        Returns that assignment with `remaining` already decremented, or None.
        """
        with self.db:
            row = self.db.execute(
                "UPDATE assignments SET remaining = remaining - 1 WHERE id ="
                " (SELECT id FROM assignments WHERE remaining > 0 ORDER BY id LIMIT 1)"
                " RETURNING *"
            ).fetchone()
        return _assignment(row) if row else None
