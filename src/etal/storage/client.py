"""The `Storage` client: one SQLite connection and the data directory, composed of area mixins.

A new data directory is created at the current `migrations.VERSION`; one of an older version
must have been upgraded (`migrations.upgrade`) before it is opened here.
"""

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
from etal.storage.migrations import APPLICATION_ID, DB_NAME, VERSION, DataDirError, stored_version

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
        """Open the data directory, creating the folders, the database and its tables.
        `DataDirError` if its database is not of the current `VERSION`."""
        self.data_dir = Path(data_dir)
        for folder in ("reports", "agents"):
            (self.data_dir / folder).mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / DB_NAME, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        try:
            version = stored_version(self.db, self.data_dir)
            if version not in (None, VERSION):
                raise DataDirError(
                    f"The data directory {self.data_dir.resolve()} holds version {version} of "
                    f"the data, and this et al. uses version {VERSION}. Start et al. (make run) "
                    "to upgrade it."
                )
        except DataDirError:
            self.db.close()
            raise
        self.db.execute("PRAGMA journal_mode = WAL")
        self.db.execute("PRAGMA synchronous = NORMAL")
        self.db.execute("PRAGMA foreign_keys = ON")
        if version is None:
            schema = "".join(area.SCHEMA for area in _AREAS)
            self.db.executescript(
                f"BEGIN; {schema} PRAGMA application_id = {APPLICATION_ID}; "
                f"PRAGMA user_version = {VERSION}; COMMIT;"
            )

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
