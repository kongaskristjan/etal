"""The `Storage` client: one SQLite connection and the data directory, composed of area mixins.

There are no migrations. The database is stamped with `schema_version()`, and a data directory
with another stamp is refused when it is opened.
"""

import hashlib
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


class OutdatedDataDir(Exception):
    """The data directory was made by a version of et al. with other tables or settings."""

    def __init__(self, data_dir: Path) -> None:
        super().__init__(
            f"The data directory {data_dir.resolve()} was made by another version of et al.: its "
            "database tables or settings differ, and there are no migrations. Start with a new "
            f"DATA_DIR, or move {data_dir.resolve()} away to start afresh in its place."
        )


def schema_version() -> int:
    """A stamp of what the data directory holds: every area's schema statements and the keys of
    the settings documents. Any change to them changes it, so nobody has to remember a bump."""
    from etal.settings import DOCUMENT_KEYS  # settings imports storage

    parts = [" ".join(area.SCHEMA.split()) for area in _AREAS] + list(DOCUMENT_KEYS)
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()
    return int(digest[:7], 16)  # SQLite's user_version is a signed 32-bit number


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
        """Open the data directory, creating the folders, the database and its tables.
        `OutdatedDataDir` if its database has another `schema_version()`."""
        self.data_dir = Path(data_dir)
        for folder in ("reports", "agents"):
            (self.data_dir / folder).mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / DB_NAME, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        version = schema_version()
        stamp = self.db.execute("PRAGMA user_version").fetchone()[0]
        empty = self.db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        if stamp != version and not empty:
            self.db.close()
            raise OutdatedDataDir(self.data_dir)
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.execute("PRAGMA foreign_keys = ON")
        for area in _AREAS:
            self.db.executescript(area.SCHEMA)
        self.db.execute(f"PRAGMA user_version = {version}")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
