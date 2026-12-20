"""Versions of the data directory and the steps that upgrade an older one.

The database is marked as et al.'s by `PRAGMA application_id` and holds its version in `PRAGMA
user_version`; one without the mark but with tables predates versions and is refused. At
startup `upgrade()` brings an older data directory to `VERSION`, one step per version, all or
nothing, after keeping a copy of the database as `etal-v<old version>-<time>.db` next to it.

How to change a table, a setting or the layout of the data directory:

1. Change the code: an area's `SCHEMA`, a field of `Settings`, where files live.
2. Append a step to `STEPS` that turns the data of the previous version into the new one; this
   makes the next `VERSION`. A step is SQL, or a function given an `Upgrade`: its transaction
   (`db`, `sql()`), `rewrite_settings()` for the stored settings documents, and `move()`,
   `write()`, `remove()` for files under the data directory, undone if the upgrade fails. Write
   it against the tables as they were, never with the current `SCHEMA`, and without BEGIN or
   COMMIT. Foreign keys are off during the steps (rebuild a table SQLite's way) and checked
   after the last one.
3. `make schema` records the new version's tables, settings fields and sample data in
   `tests/schemas/`.
4. `make test` upgrades the sample data of every recorded version and compares the result with a
   fresh database; it fails while the code differs from the record of `VERSION`. Nothing detects
   a change to where files live: test its step yourself.

A setting added with a default needs no step: older documents read with the default (still run
`make schema`). A removed, renamed or restructured setting, or a stricter validation that
stored values may fail, needs a step that rewrites the documents. Every stored document must
read after the steps and at every start, else the data directory is refused.
"""

import json
import shutil
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DB_NAME = "etal.db"
APPLICATION_ID = int.from_bytes(b"etal")

type Step = str | Callable[[Upgrade], None]
STEPS: tuple[Step, ...] = ()
"""`STEPS[i]` upgrades version i + 1 to version i + 2."""
VERSION = len(STEPS) + 1

type Check = Callable[[Any], list[str]]
"""The problems of one stored settings document, none if it reads."""

_TRASH = ".upgrade-trash"


class DataDirError(Exception):
    """A data directory this et al. cannot use; the message names it and says what to do."""


class Upgrade:
    """What a step works with. File changes made through it are undone if the upgrade fails;
    paths are relative to the data directory."""

    def __init__(self, db: sqlite3.Connection, data_dir: Path) -> None:
        self.db = db
        self.data_dir = data_dir
        self._undo: list[Callable[[], None]] = []

    def sql(self, script: str) -> None:
        self.db.executescript(script)

    def rewrite_settings(self, change: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
        """Replace every stored settings document by `change(document)`."""
        rows = self.db.execute("SELECT id, document FROM settings_revisions").fetchall()
        for revision_id, document in rows:
            self.db.execute(
                "UPDATE settings_revisions SET document = ? WHERE id = ?",
                (json.dumps(change(json.loads(document))), revision_id),
            )

    def move(self, source: str | Path, target: str | Path) -> None:
        """Move a file or folder to a path that does not exist yet."""
        source, target = self.data_dir / source, self.data_dir / target
        if target.exists():
            raise FileExistsError(f"{target} exists")
        self._make_parents(target)
        source.rename(target)
        self._undo.append(lambda: target.rename(source))

    def remove(self, path: str | Path) -> None:
        """Remove a file or folder; it is deleted once the upgrade is committed."""
        self.move(path, Path(_TRASH) / str(len(self._undo)))

    def write(self, path: str | Path, data: str | bytes) -> None:
        """Write a file, replacing the one there."""
        target = self.data_dir / path
        if target.exists():
            self.remove(path)
        self._make_parents(target)
        if isinstance(data, str):
            target.write_text(data)
        else:
            target.write_bytes(data)
        self._undo.append(target.unlink)

    def _make_parents(self, path: Path) -> None:
        missing = [parent for parent in path.parents if not parent.exists()]
        for folder in reversed(missing):
            folder.mkdir()
            self._undo.append(folder.rmdir)

    def _roll_back_files(self) -> None:
        for undo in reversed(self._undo):
            undo()

    def _finish(self) -> None:
        shutil.rmtree(self.data_dir / _TRASH, ignore_errors=True)


def stored_version(db: sqlite3.Connection, data_dir: Path, current: int = VERSION) -> int | None:
    """The version of an open database, None if it is empty. `DataDirError` if it predates
    versions or is newer than `current`."""
    if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0:
        return None
    where = data_dir.resolve()
    if db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID:
        raise DataDirError(
            f"The data directory {where} predates the versioned data directories of et al., "
            "so it cannot be upgraded. Start with a new DATA_DIR, or move it away to start "
            "afresh in its place."
        )
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > current:
        raise DataDirError(
            f"The data directory {where} holds version {version} of the data, but this et al. "
            f"knows versions up to {current}: a newer et al. has used it. Run that et al. on "
            "it, or start this one with another DATA_DIR."
        )
    return version


def upgrade(data_dir: Path, check: Check | None = None, steps: Sequence[Step] = STEPS) -> str:
    """Bring the data directory to the version after `steps` and `check` every stored settings
    document. Says what was done ('' if nothing); `DataDirError` if it cannot be used."""
    path = data_dir / DB_NAME
    if not path.exists():
        return ""
    db = sqlite3.connect(path, autocommit=True)
    try:
        return _upgrade(db, data_dir, check, steps)
    finally:
        db.close()


def _upgrade(
    db: sqlite3.Connection, data_dir: Path, check: Check | None, steps: Sequence[Step]
) -> str:
    target = len(steps) + 1
    version = stored_version(db, data_dir, target)
    if version is None:
        return ""
    where = data_dir.resolve()
    if version == target:
        if problems := _settings_problems(db, check):
            raise DataDirError(
                f"The data directory {where} holds settings this et al. cannot read. "
                f"{' '.join(problems)} A change to the settings needs a migration step that "
                "rewrites the stored documents; until it has one, run the previous et al. on it."
            )
        return ""
    backup = data_dir / f"etal-v{version}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
    context = Upgrade(db, data_dir)
    stage = "keeping a copy of the database"
    try:
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)  # a consistent snapshot, the write-ahead log included
        db.execute("BEGIN IMMEDIATE")
        for start in range(version, target):
            step = steps[start - 1]
            stage = f"step {start} → {start + 1} ({getattr(step, '__name__', 'SQL')})"
            if isinstance(step, str):
                context.sql(step)
            else:
                step(context)
        stage = "the checks after the last step"
        if broken := db.execute("PRAGMA foreign_key_check").fetchall():
            tables = ", ".join(sorted({row[0] for row in broken}))
            raise ValueError(f"rows in {tables} refer to rows that do not exist")
        if problems := _settings_problems(db, check):
            raise ValueError(" ".join(problems))
        db.execute(f"PRAGMA user_version = {target}")
        db.execute("COMMIT")
    except BaseException as error:
        if db.in_transaction:
            db.execute("ROLLBACK")
        context._roll_back_files()
        backup.unlink(missing_ok=True)
        if not isinstance(error, Exception):
            raise
        raise DataDirError(
            f"Could not upgrade the data directory {where} from version {version} to {target}: "
            f"{stage} failed with {type(error).__name__}: {str(error).rstrip('.')}. Nothing was "
            f"changed; it still holds version {version}."
        ) from error
    context._finish()
    return (
        f"Upgraded the data directory {where} from version {version} to {target}. The database "
        f"of version {version} is kept as {backup.resolve()}."
    )


def _settings_problems(db: sqlite3.Connection, check: Check | None) -> list[str]:
    if check is None:
        return []
    rows = db.execute("SELECT id, document FROM settings_revisions ORDER BY id").fetchall()
    return [
        f"Settings revision {revision_id}: {problem}"
        for revision_id, document in rows
        for problem in check(json.loads(document))
    ]
