"""Settings revisions area: timestamped, immutable JSON documents; their content is opaque here."""

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings_revisions (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class SettingsRevision:
    id: int
    created_at: str
    document: Any


def _revision(row: sqlite3.Row) -> SettingsRevision:
    return SettingsRevision(row["id"], row["created_at"], json.loads(row["document"]))


class SettingsRevisionsStore(StoreBase):
    def add_settings_revision(self, document: Any) -> SettingsRevision:
        """Store a JSON-serialisable document as the newest revision."""
        with self.db:
            row = self.db.execute(
                "INSERT INTO settings_revisions (created_at, document) VALUES (?, ?) RETURNING *",
                (utc_now(), json.dumps(document)),
            ).fetchone()
        return _revision(row)

    def get_settings_revision(self, revision_id: int) -> SettingsRevision | None:
        row = self.db.execute(
            "SELECT * FROM settings_revisions WHERE id = ?", (revision_id,)
        ).fetchone()
        return _revision(row) if row else None

    def latest_settings_revision(self) -> SettingsRevision | None:
        row = self.db.execute(
            "SELECT * FROM settings_revisions ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return _revision(row) if row else None

    def list_settings_revisions(self) -> list[SettingsRevision]:
        """All revisions, oldest first."""
        rows = self.db.execute("SELECT * FROM settings_revisions ORDER BY id")
        return [_revision(row) for row in rows]
