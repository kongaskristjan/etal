"""Deliveries area: which report was given to which agent, when and why."""

import sqlite3
from dataclasses import dataclass
from enum import StrEnum

from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    agent_id TEXT NOT NULL REFERENCES agents(id),
    report_id TEXT NOT NULL REFERENCES reports(id),
    reason TEXT NOT NULL,
    delivered_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, report_id)
);
CREATE INDEX IF NOT EXISTS deliveries_report ON deliveries(report_id);
"""


class DeliveryReason(StrEnum):
    INITIAL = "initial"
    CITATION = "citation"
    FALLBACK = "fallback"
    """A closest report of an agent whose directions were all duplicates."""
    ASSIGNMENT = "assignment"
    SEED = "seed"
    """A seed report the human gives to every agent."""
    REQUEST = "request"
    """Fetched by an agent that may fetch any report (the overview agent)."""


@dataclass(frozen=True, slots=True)
class Delivery:
    agent_id: str
    report_id: str
    reason: DeliveryReason
    delivered_at: str


def _delivery(row: sqlite3.Row) -> Delivery:
    return Delivery(**{**dict(row), "reason": DeliveryReason(row["reason"])})


class DeliveriesStore(StoreBase):
    def record_delivery(self, agent_id: str, report_id: str, reason: DeliveryReason) -> bool:
        """Record that a report was given to an agent; False if the agent already had it."""
        with self.db:
            cursor = self.db.execute(
                "INSERT OR IGNORE INTO deliveries (agent_id, report_id, reason, delivered_at)"
                " VALUES (?, ?, ?, ?)",
                (agent_id, report_id, DeliveryReason(reason), utc_now()),
            )
        return cursor.rowcount == 1

    def deliveries_to_agent(self, agent_id: str) -> list[Delivery]:
        """The reports an agent received ("Read"), in delivery order."""
        rows = self.db.execute(
            "SELECT * FROM deliveries WHERE agent_id = ? ORDER BY rowid", (agent_id,)
        )
        return [_delivery(row) for row in rows]

    def deliveries_of_report(self, report_id: str) -> list[Delivery]:
        """The agents a report was given to ("Read by"), in delivery order."""
        rows = self.db.execute(
            "SELECT * FROM deliveries WHERE report_id = ? ORDER BY rowid", (report_id,)
        )
        return [_delivery(row) for row in rows]
