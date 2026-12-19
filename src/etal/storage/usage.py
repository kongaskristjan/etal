"""Usage area: the append-only token, cost and GPU log, and its totals per agent and report."""

import sqlite3
from dataclasses import dataclass

from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_log (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents(id),
    created_at TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cache_read_tokens INTEGER NOT NULL,
    cache_write_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    gpu_mb_seconds REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_log_agent ON usage_log(agent_id);
"""

_TOTALS = (
    "COALESCE(SUM(u.input_tokens), 0) AS input_tokens,"
    " COALESCE(SUM(u.output_tokens), 0) AS output_tokens,"
    " COALESCE(SUM(u.cache_read_tokens), 0) AS cache_read_tokens,"
    " COALESCE(SUM(u.cache_write_tokens), 0) AS cache_write_tokens,"
    " COALESCE(SUM(u.cost_usd), 0.0) AS cost_usd,"
    " COALESCE(SUM(u.gpu_mb_seconds), 0.0) AS gpu_mb_seconds"
)


@dataclass(frozen=True, slots=True)
class Usage:
    """Summed usage: tokens by kind, list-price cost and GPU memory held over time."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    gpu_mb_seconds: float = 0.0


def _usage(row: sqlite3.Row) -> Usage:
    return Usage(**{name: row[name] for name in Usage.__slots__})


class UsageStore(StoreBase):
    def log_usage(self, agent_id: str, usage: Usage) -> None:
        """Append the usage an agent incurred since its previous entry."""
        with self.db:
            self.db.execute(
                "INSERT INTO usage_log (agent_id, created_at, input_tokens, output_tokens,"
                " cache_read_tokens, cache_write_tokens, cost_usd, gpu_mb_seconds)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    agent_id,
                    utc_now(),
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cache_read_tokens,
                    usage.cache_write_tokens,
                    usage.cost_usd,
                    usage.gpu_mb_seconds,
                ),
            )

    def agent_usage(self, agent_id: str) -> Usage:
        """An agent's total usage; all zero if it has none."""
        row = self.db.execute(
            f"SELECT {_TOTALS} FROM usage_log u WHERE u.agent_id = ?", (agent_id,)
        ).fetchone()
        return _usage(row)

    def report_usage(self, report_id: str) -> Usage:
        """The total usage of a report's author agent; all zero for a report without one."""
        row = self.db.execute(
            f"SELECT {_TOTALS} FROM reports r JOIN usage_log u ON u.agent_id = r.agent_id"
            " WHERE r.id = ?",
            (report_id,),
        ).fetchone()
        return _usage(row)

    def usage_by_agent(self) -> dict[str, Usage]:
        """Total usage of every agent that has any, keyed by agent id."""
        rows = self.db.execute(f"SELECT u.agent_id, {_TOTALS} FROM usage_log u GROUP BY u.agent_id")
        return {row["agent_id"]: _usage(row) for row in rows}

    def total_usage(self) -> Usage:
        """The usage of the whole swarm."""
        return _usage(self.db.execute(f"SELECT {_TOTALS} FROM usage_log u").fetchone())
