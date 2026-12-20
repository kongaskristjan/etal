"""Tests for the versions of the data directory: the record of each version, the upgrade of
every recorded version, and the upgrade mechanism with steps given by the test."""

import json
import re
import sqlite3
from contextlib import closing

import pytest
import schema_record
from schema_record import create, describe, describe_record, load, settings_fields

from etal.settings import Settings, document_problems
from etal.storage import DataDirError, Storage, upgrade
from etal.storage import client as storage_client
from etal.storage.migrations import APPLICATION_ID, DB_NAME, VERSION


def test_the_current_schema_is_recorded(tmp_path):
    recorded = load(VERSION)
    assert recorded, f"There is no record of version {VERSION} in tests/schemas: run make schema."
    advice = (
        f"The tables or the settings fields differ from tests/schemas/v{VERSION}.json, the record "
        f"of version {VERSION}. Such a change needs a migration step: follow the docstring of "
        "src/etal/storage/migrations.py (add a step to STEPS, then run make schema). If you only "
        "added settings fields with defaults, just run make schema."
    )
    with Storage(tmp_path) as storage:
        assert describe(storage.db) == describe_record(recorded), advice
    assert settings_fields() == recorded["settings"], advice


@pytest.mark.parametrize("version", range(1, VERSION + 1))
def test_every_recorded_version_upgrades_to_a_fresh_schema(tmp_path, version):
    recorded = load(version)
    assert recorded, f"There is no record of version {version} in tests/schemas."
    data_dir = tmp_path / "old"
    data_dir.mkdir()
    with closing(sqlite3.connect(data_dir / DB_NAME)) as db:
        create(db, recorded)
        db.executescript(
            "BEGIN;\n" + "\n".join(recorded["sample"]) + "\nCOMMIT;\n"
            f"PRAGMA application_id = {APPLICATION_ID}; PRAGMA user_version = {version};"
        )
    rows = {}
    for line in recorded["sample"]:
        table = re.match(r'INSERT INTO "(\w+)"', line)[1]
        rows[table] = rows.get(table, 0) + 1

    done = upgrade(data_dir, check=document_problems)

    assert bool(done) == (version < VERSION)
    with Storage(tmp_path / "fresh") as fresh:
        expected = describe(fresh.db)
    with Storage(data_dir) as storage:
        assert describe(storage.db) == expected
        for table, count in rows.items():
            if table in expected:
                assert storage.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == count
        read_everything(storage)


def read_everything(storage):
    agents, reports = storage.list_agents(), storage.list_report_summaries()
    assert agents and reports and storage.list_citations()
    for agent in agents:
        storage.list_proposals(agent.id)
        storage.deliveries_to_agent(agent.id)
        storage.assignments_of(agent.id)
        storage.agent_usage(agent.id)
    assert storage.list_assignments() and storage.agents_by_assignment()
    assert storage.total_usage().cost_usd > 0
    revisions = storage.list_settings_revisions()
    assert revisions
    for revision in revisions:
        Settings.from_dict(revision.document)


def test_make_schema_refuses_to_overwrite_a_record_with_other_tables(tmp_path, monkeypatch):
    monkeypatch.setattr(schema_record, "SCHEMAS", tmp_path)
    current = schema_record.snapshot()
    path = schema_record.record_path(VERSION)
    added = {**current, "settings": dict(list(current["settings"].items())[1:])}
    path.write_text(json.dumps(added))
    schema_record.main()  # an added settings field is recorded
    assert load(VERSION)["settings"] == current["settings"]

    path.write_text(json.dumps({**current, "tables": current["tables"][1:]}))
    with pytest.raises(SystemExit, match="Add a migration step"):
        schema_record.main()


def make_db(data_dir, version, application_id=APPLICATION_ID, documents=({"concurrency": 2},)):
    """A small database of `version` in WAL mode, with a table of notes and settings documents."""
    data_dir.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(data_dir / DB_NAME)) as db:
        db.executescript(
            "PRAGMA journal_mode = WAL;"
            "CREATE TABLE notes (text TEXT);"
            "CREATE TABLE settings_revisions (id INTEGER PRIMARY KEY, created_at TEXT, document);"
            "INSERT INTO notes VALUES ('first');"
            f"PRAGMA application_id = {application_id}; PRAGMA user_version = {version};"
        )
        for document in documents:
            db.execute(
                "INSERT INTO settings_revisions VALUES (NULL, '', ?)", (json.dumps(document),)
            )
        db.commit()


def state(data_dir):
    """Every file and folder of the data directory, and the database's content."""
    files = {
        str(path.relative_to(data_dir)): path.read_bytes() if path.is_file() else None
        for path in sorted(data_dir.rglob("*"))
        if not path.name.startswith(DB_NAME)
    }
    with closing(sqlite3.connect(data_dir / DB_NAME)) as db:
        return files, db.execute("PRAGMA user_version").fetchone(), list(db.iterdump())


def documents(db):
    return [json.loads(row[0]) for row in db.execute("SELECT document FROM settings_revisions")]


def test_the_steps_after_the_stored_version_run_in_order(tmp_path):
    data_dir = tmp_path / "data"
    make_db(data_dir, version=2)
    (data_dir / "reports").mkdir()
    (data_dir / "reports" / "old.txt").write_text("old")
    (data_dir / "obsolete.txt").write_text("gone")
    (data_dir / "config.txt").write_text("version 2")
    ran = []

    def never_runs(upgrade):
        ran.append("1 → 2")

    def rename_a_setting(upgrade):
        ran.append("3 → 4")
        upgrade.sql("UPDATE notes SET n = n * 10")
        upgrade.rewrite_settings(lambda doc: {"workers": doc.pop("concurrency"), **doc})
        upgrade.move("reports/old.txt", "archive/2024/old.txt")
        upgrade.write("config.txt", "version 4")
        upgrade.remove("obsolete.txt")

    steps = (never_runs, "ALTER TABLE notes ADD COLUMN n INTEGER; UPDATE notes SET n = 1;")
    steps += (rename_a_setting,)
    with closing(sqlite3.connect(data_dir / DB_NAME)) as writer:
        # Committed to the write-ahead log only, as the writer stays open: the backup has it.
        with writer:
            writer.execute("INSERT INTO notes VALUES ('in the log')")

        done = upgrade(data_dir, check=document_problems, steps=steps)

    [backup] = data_dir.glob("etal-v2-*.db")
    assert done == (
        f"Upgraded the data directory {data_dir} from version 2 to 4. The database of version 2 "
        f"is kept as {backup}."
    )
    assert ran == ["3 → 4"]
    with closing(sqlite3.connect(data_dir / DB_NAME)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        assert db.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
        assert db.execute("SELECT * FROM notes").fetchall() == [("first", 10), ("in the log", 10)]
        assert documents(db) == [{"workers": 2}]
    assert (data_dir / "archive" / "2024" / "old.txt").read_text() == "old"
    assert (data_dir / "config.txt").read_text() == "version 4"
    assert sorted(path.name for path in data_dir.iterdir() if not path.name.startswith("etal")) == [
        "archive",
        "config.txt",
        "reports",
    ]
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert db.execute("SELECT * FROM notes").fetchall() == [("first",), ("in the log",)]
    assert upgrade(data_dir, steps=steps) == ""


def fails(upgrade):
    raise RuntimeError("the disk is full")


def breaks_a_setting(upgrade):
    upgrade.rewrite_settings(lambda doc: {"concurrency": 0})


@pytest.mark.parametrize(
    ("last_step", "failure"),
    [
        (fails, "step 3 → 4 (fails) failed with RuntimeError: the disk is full"),
        ("SELECT * FROM nosuch;", "step 3 → 4 (SQL) failed with OperationalError: no such table"),
        (
            "CREATE TABLE a (id INTEGER PRIMARY KEY); CREATE TABLE b (a REFERENCES a(id));"
            "INSERT INTO b VALUES (7);",
            "the checks after the last step failed with ValueError: rows in b refer to rows",
        ),
        (
            breaks_a_setting,
            "the checks after the last step failed with ValueError: Settings revision 1: "
            "Concurrent agents must be at least 1",
        ),
    ],
)
def test_a_failed_upgrade_leaves_the_data_directory_as_it_was(tmp_path, last_step, failure):
    data_dir = tmp_path / "data"
    make_db(data_dir, version=1)
    (data_dir / "reports").mkdir()
    (data_dir / "reports" / "old.txt").write_text("old")
    (data_dir / "config.txt").write_text("version 1")

    def change_files(upgrade):
        upgrade.move("reports", "archive/reports")
        upgrade.write("config.txt", "version 3")
        upgrade.write("new/file.txt", "new")
        upgrade.remove("archive/reports/old.txt")

    before = state(data_dir)
    steps = ("ALTER TABLE notes ADD COLUMN n INTEGER; UPDATE notes SET n = 1;", change_files)

    with pytest.raises(DataDirError) as raised:
        upgrade(data_dir, check=document_problems, steps=(*steps, last_step))

    assert str(raised.value).startswith(
        f"Could not upgrade the data directory {data_dir} from version 1 to 4: {failure}"
    )
    assert str(raised.value).endswith("Nothing was changed; it still holds version 1.")
    assert state(data_dir) == before


@pytest.mark.parametrize(
    ("application_id", "version", "message"),
    [
        (APPLICATION_ID, VERSION + 1, f"holds version {VERSION + 1} .* up to {VERSION}: a newer"),
        (0, 123456789, "predates the versioned data directories"),  # a schema hash stamp
        (0, 0, "predates the versioned data directories"),
    ],
)
def test_a_newer_or_unversioned_data_directory_is_refused(
    tmp_path, application_id, version, message
):
    data_dir = tmp_path / "data"
    make_db(data_dir, version, application_id)
    before = state(data_dir)
    with pytest.raises(DataDirError, match=f"{data_dir} {message}"):
        upgrade(data_dir)
    assert state(data_dir) == before
    with pytest.raises(DataDirError, match=message):
        Storage(data_dir)


def test_storage_opens_only_the_current_version(tmp_path, monkeypatch):
    assert upgrade(tmp_path / "new") == ""
    with Storage(tmp_path / "new") as storage:
        assert storage.db.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
        assert storage.db.execute("PRAGMA user_version").fetchone()[0] == VERSION
    assert upgrade(tmp_path / "new", check=document_problems) == ""

    monkeypatch.setattr(storage_client, "VERSION", VERSION + 1)
    with pytest.raises(
        DataDirError,
        match=f"holds version {VERSION} of the data, and this et al. uses version {VERSION + 1}",
    ):
        Storage(tmp_path / "new")


def test_stored_settings_that_do_not_read_are_refused(tmp_path):
    make_db(tmp_path, version=1, documents=[{"concurrency": 2}, {"concurrency": 0}])
    with pytest.raises(DataDirError, match="Settings revision 2: Concurrent agents must be"):
        upgrade(tmp_path, check=document_problems, steps=())
