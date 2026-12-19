"""Proposals area: an agent's ranked research directions and the duplicate checker's verdicts."""

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    agent_id TEXT NOT NULL REFERENCES agents(id),
    rank INTEGER NOT NULL,
    direction TEXT NOT NULL,
    verdict TEXT,
    checker_note TEXT,
    closest_report_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, rank)
);
"""


class Verdict(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REPRODUCTION = "reproduction"
    """A Criticize agent's reproduction of a named report: accepted without the duplicate check."""


@dataclass(frozen=True, slots=True)
class Proposal:
    """One proposed direction; rank 1 is the agent's favourite, no verdict means unchecked."""

    agent_id: str
    rank: int
    direction: str
    verdict: Verdict | None
    checker_note: str | None
    closest_report_ids: tuple[str, ...]
    created_at: str


def _proposal(row: sqlite3.Row) -> Proposal:
    values = dict(row)
    values["verdict"] = Verdict(values["verdict"]) if values["verdict"] else None
    values["closest_report_ids"] = tuple(json.loads(values["closest_report_ids"]))
    return Proposal(**values)


class ProposalsStore(StoreBase):
    def add_proposals(self, agent_id: str, directions: Sequence[str]) -> list[Proposal]:
        """Store an agent's proposed directions, ranked in the given order."""
        now = utc_now()
        with self.db:
            self.db.executemany(
                "INSERT INTO proposals (agent_id, rank, direction, created_at) VALUES (?, ?, ?, ?)",
                [(agent_id, rank, text, now) for rank, text in enumerate(directions, start=1)],
            )
        return self.list_proposals(agent_id)

    def list_proposals(self, agent_id: str) -> list[Proposal]:
        rows = self.db.execute(
            "SELECT * FROM proposals WHERE agent_id = ? ORDER BY rank", (agent_id,)
        )
        return [_proposal(row) for row in rows]

    def set_proposal_verdict(
        self,
        agent_id: str,
        rank: int,
        verdict: Verdict,
        *,
        note: str | None = None,
        closest_report_ids: Iterable[str] = (),
    ) -> None:
        """Record the checker's verdict on one proposal, with its note and closest reports."""
        with self.db:
            cursor = self.db.execute(
                "UPDATE proposals SET verdict = ?, checker_note = ?, closest_report_ids = ?"
                " WHERE agent_id = ? AND rank = ?",
                (verdict, note, json.dumps(list(closest_report_ids)), agent_id, rank),
            )
        if cursor.rowcount == 0:
            raise KeyError((agent_id, rank))
