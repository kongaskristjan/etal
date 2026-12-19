"""The `Storage` client: one SQLite connection and the data directory, composed of area mixins."""

import sqlite3
from pathlib import Path
from typing import Self

from etal.storage import (
    agents,
    assignments,
    deliveries,
    proposals,
    reports,
    settings_revisions,
    usage,
)

DB_NAME = "etal.db"
_AREAS = (agents, assignments, deliveries, proposals, reports, settings_revisions, usage)


class Storage(
    agents.AgentsStore,
    assignments.AssignmentsStore,
    deliveries.DeliveriesStore,
    proposals.ProposalsStore,
    reports.ReportsStore,
    settings_revisions.SettingsRevisionsStore,
    usage.UsageStore,
):
    """Everything the swarm persists, opened on a data directory.

    Calls are short and synchronous, meant for the event loop thread. Every write
    commits before it returns.
    """

    def __init__(self, data_dir: Path) -> None:
        """Open the data directory, creating the folders, the database and missing tables."""
        self.data_dir = Path(data_dir)
        for folder in ("reports", "agents"):
            (self.data_dir / folder).mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / DB_NAME, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.execute("PRAGMA foreign_keys = ON")
        for area in _AREAS:
            self.db.executescript(area.SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
