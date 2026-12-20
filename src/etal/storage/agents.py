"""Agents area: the `agents` table, each agent's lifecycle state and its folders on disk."""

import secrets
import sqlite3
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import Path
from typing import Any

from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    spawned_type TEXT NOT NULL,
    status TEXT NOT NULL,
    harness TEXT NOT NULL,
    model TEXT NOT NULL,
    settings_revision_id INTEGER REFERENCES settings_revisions(id),
    assignment_id INTEGER REFERENCES assignments(id),
    human_message TEXT,
    accepted_direction TEXT,
    session_id TEXT,
    api_token TEXT NOT NULL UNIQUE,
    cost_budget_usd REAL,
    time_budget_s REAL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    failure_reason TEXT,
    report_id TEXT REFERENCES reports(id)
);
"""


class AgentType(StrEnum):
    """The type of an agent, and of the report it writes."""

    INDEPENDENT = "independent"
    COMPOUND = "compound"
    CRITICIZE = "criticize"
    OVERVIEW = "overview"


REGULAR_TYPES = (AgentType.INDEPENDENT, AgentType.COMPOUND, AgentType.CRITICIZE)
"""The researchers: the types that are spawned at random and that the human can assign. The
other types are special agents, which the human launches."""


class AgentStatus(StrEnum):
    QUEUED = "queued"
    STARTING = "starting"
    PROPOSING = "proposing"
    RESEARCHING = "researching"
    WRAPPING_UP = "wrapping_up"
    DONE = "done"
    FAILED = "failed"


TERMINAL_STATUSES = frozenset({AgentStatus.DONE, AgentStatus.FAILED})


@dataclass(frozen=True, slots=True)
class Agent:
    id: str
    type: AgentType
    spawned_type: AgentType
    status: AgentStatus
    harness: str
    model: str
    settings_revision_id: int | None
    assignment_id: int | None
    human_message: str | None
    accepted_direction: str | None
    session_id: str | None
    api_token: str
    cost_budget_usd: float | None
    """None is no limit, as for `time_budget_s`."""
    time_budget_s: float | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    failure_reason: str | None
    report_id: str | None


_IMMUTABLE = {"id", "spawned_type", "api_token", "created_at"}
_UPDATABLE = {field.name for field in fields(Agent)} - _IMMUTABLE


def _agent(row: sqlite3.Row) -> Agent:
    values = dict(row)
    values["type"] = AgentType(values["type"])
    values["spawned_type"] = AgentType(values["spawned_type"])
    values["status"] = AgentStatus(values["status"])
    return Agent(**values)


class AgentsStore(StoreBase):
    def agent_dir(self, agent_id: str) -> Path:
        return self.data_dir / "agents" / agent_id

    def workspace_dir(self, agent_id: str) -> Path:
        return self.agent_dir(agent_id) / "workspace"

    def logs_dir(self, agent_id: str) -> Path:
        return self.agent_dir(agent_id) / "logs"

    def create_agent(
        self,
        *,
        type: AgentType,
        harness: str,
        model: str,
        cost_budget_usd: float | None,
        time_budget_s: float | None,
        settings_revision_id: int | None = None,
        assignment_id: int | None = None,
        human_message: str | None = None,
        status: AgentStatus = AgentStatus.QUEUED,
    ) -> Agent:
        """Insert an agent with a fresh id and API token, and create its workspace and logs."""
        agent_id = secrets.token_hex(3)
        while self.get_agent(agent_id) is not None:
            agent_id = secrets.token_hex(3)
        with self.db:
            self.db.execute(
                "INSERT INTO agents (id, type, spawned_type, status, harness, model,"
                " settings_revision_id, assignment_id, human_message, api_token,"
                " cost_budget_usd, time_budget_s, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    agent_id,
                    type,
                    type,
                    status,
                    harness,
                    model,
                    settings_revision_id,
                    assignment_id,
                    human_message,
                    secrets.token_urlsafe(32),
                    cost_budget_usd,
                    time_budget_s,
                    utc_now(),
                ),
            )
        self.workspace_dir(agent_id).mkdir(parents=True)
        self.logs_dir(agent_id).mkdir()
        return self._require_agent(agent_id)

    def get_agent(self, agent_id: str) -> Agent | None:
        row = self.db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
        return _agent(row) if row else None

    def get_agent_by_token(self, api_token: str) -> Agent | None:
        row = self.db.execute("SELECT * FROM agents WHERE api_token = ?", (api_token,)).fetchone()
        return _agent(row) if row else None

    def list_agents(self, *statuses: AgentStatus) -> list[Agent]:
        """Agents in creation order; all of them, or only those in the given statuses."""
        where = f"WHERE status IN ({', '.join('?' * len(statuses))})" if statuses else ""
        rows = self.db.execute(f"SELECT * FROM agents {where} ORDER BY rowid", statuses)
        return [_agent(row) for row in rows]

    def agents_by_assignment(self) -> dict[int, list[Agent]]:
        """The agents spawned for each assignment, in creation order."""
        result: dict[int, list[Agent]] = {}
        rows = self.db.execute(
            "SELECT * FROM agents WHERE assignment_id IS NOT NULL ORDER BY rowid"
        )
        for row in rows:
            result.setdefault(row["assignment_id"], []).append(_agent(row))
        return result

    def update_agent(self, agent_id: str, **changes: Any) -> Agent:
        """Set the given columns of an agent.

        Unless given, `started_at` is stamped when the status becomes `starting`
        and `finished_at` when it becomes terminal.
        """
        unknown = changes.keys() - _UPDATABLE
        if unknown:
            raise ValueError(f"not updatable agent columns: {sorted(unknown)}")
        status = changes.get("status")
        if status == AgentStatus.STARTING:
            changes.setdefault("started_at", utc_now())
        if status in TERMINAL_STATUSES:
            changes.setdefault("finished_at", utc_now())
        if changes:
            assignments = ", ".join(f"{column} = ?" for column in changes)
            with self.db:
                self.db.execute(
                    f"UPDATE agents SET {assignments} WHERE id = ?", (*changes.values(), agent_id)
                )
        return self._require_agent(agent_id)

    def fail_interrupted_agents(self, reason: str = "interrupted by a restart") -> list[str]:
        """Mark every agent that is not in a terminal status as failed; returns their ids."""
        with self.db:
            rows = self.db.execute(
                "UPDATE agents SET status = ?, finished_at = ?, failure_reason = ?"
                " WHERE status NOT IN (?, ?) RETURNING id",
                (AgentStatus.FAILED, utc_now(), reason, *sorted(TERMINAL_STATUSES)),
            ).fetchall()
        return [row["id"] for row in rows]

    def _require_agent(self, agent_id: str) -> Agent:
        agent = self.get_agent(agent_id)
        if agent is None:
            raise KeyError(agent_id)
        return agent
