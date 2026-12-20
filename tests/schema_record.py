"""The recorded versions of the data directory: `tests/schemas/v<version>.json`.

A record holds the version's CREATE statements (as lists of lines), the fields of the stored
settings documents and a little sample data (INSERT statements) made through that version's
storage client. Running this file (`make schema`) records the current `VERSION`; it refuses to
overwrite a record with other tables or other settings fields, as those need a new version and
a migration step.
"""

import dataclasses
import json
import re
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from etal.settings import AgentType, ModelChoice, ModelRef, Settings
from etal.storage import (
    AgentStatus,
    CitationType,
    DeliveryReason,
    Storage,
    Usage,
    Verdict,
)
from etal.storage.migrations import VERSION

SCHEMAS = Path(__file__).with_name("schemas")


def record_path(version: int) -> Path:
    return SCHEMAS / f"v{version}.json"


def load(version: int) -> dict[str, Any] | None:
    path = record_path(version)
    return json.loads(path.read_text()) if path.exists() else None


def settings_fields() -> dict[str, str]:
    """The fields of a stored settings document and of its records, with their types."""
    kinds = (Settings, AgentType, ModelRef, ModelChoice)
    return {
        f"{kind.__name__}.{f.name}": _type(f.type)
        for kind in kinds
        for f in dataclasses.fields(kind)
    }


def _type(kind: Any) -> str:
    return kind.__name__ if isinstance(kind, type) else re.sub(r"[\w.]+\.(\w+)", r"\1", str(kind))


def statements(db: sqlite3.Connection) -> list[str]:
    """The CREATE statements of a database."""
    rows = db.execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
        " ORDER BY type DESC, name"
    )
    return [row[0] for row in rows]


def describe(db: sqlite3.Connection) -> dict[str, Any]:
    """The structure of a database's tables, independent of how their statements are worded."""
    result = {}
    rows = db.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    for kind, name, sql in rows:
        if kind == "index":
            continue  # described with its table
        if kind != "table":
            result[name] = {kind: " ".join(sql.split())}
            continue
        indexes = []
        for index in db.execute(f"PRAGMA index_list('{name}')").fetchall():
            columns = [row[2] for row in db.execute(f"PRAGMA index_info('{index[1]}')")]
            origin = index[1] if index[3] == "c" else index[3]
            indexes.append([origin, index[2], columns])
        result[name] = {
            "columns": [list(row)[1:6] for row in db.execute(f"PRAGMA table_xinfo('{name}')")],
            "foreign keys": sorted(
                list(row)[2:7] for row in db.execute(f"PRAGMA foreign_key_list('{name}')")
            ),
            "indexes": sorted(indexes),
        }
    return result


def create(db: sqlite3.Connection, record: dict[str, Any]) -> None:
    """Create the recorded tables in an empty database."""
    db.executescript("".join("\n".join(lines) + ";\n" for lines in record["tables"]))


def describe_record(record: dict[str, Any]) -> dict[str, Any]:
    with closing(sqlite3.connect(":memory:")) as db:
        create(db, record)
        return describe(db)


def build_sample(storage: Storage, scratch: Path) -> None:
    """A little of everything, made through the storage client."""
    settings = dataclasses.replace(
        Settings(),
        goal="Find a better optimiser",
        agent_instructions="Research.",
        delegation_prompt="Delegate experiments.",
        checker_prompt="Check.",
        overview_prompt="Summarise.",
        concurrency=3,
    )
    revision = storage.add_settings_revision(settings.to_dict())
    budgets = {"harness": "fake", "model": "mocked", "cost_budget_usd": 1.0, "time_budget_s": 60.0}
    author = storage.create_agent(type="compound", settings_revision_id=revision.id, **budgets)
    critic = storage.create_agent(type="criticize", human_message="check it", **budgets)

    def report(agent: Any, citations: list[tuple[str, CitationType]]) -> Any:
        (scratch / agent.id).mkdir()
        (scratch / agent.id / "report.md").write_text("# Title\n")
        return storage.store_report(
            scratch / agent.id,
            report_id=f"{agent.type}-{agent.id}",
            type=agent.type,
            title=f"Report of {agent.id}",
            abstract="What it found.",
            agent_id=agent.id,
            citations=citations,
        )

    first = report(author, [])
    report(critic, [(first.id, CitationType.REPRODUCES)])
    storage.update_agent(author.id, status=AgentStatus.DONE, accepted_direction="tune it")
    storage.add_proposals(critic.id, ["repeat it", "break it"])
    storage.set_proposal_verdict(
        critic.id, 1, Verdict.DUPLICATE, note="done", closest_report_ids=[first.id]
    )
    storage.set_proposal_verdict(critic.id, 2, Verdict.ACCEPTED)
    storage.record_delivery(critic.id, first.id, DeliveryReason.INITIAL)
    storage.log_usage(author.id, Usage(100, 20, 300, 40, 0.5, 8.0))
    assignment = storage.create_assignment(
        instruction="Check the baseline", probability=0.5, max_agents=3, report_ids=[first.id]
    )
    storage.record_received(critic.id, [assignment.id])
    storage.set_report_boost(first.id, 2.0)


def snapshot() -> dict[str, Any]:
    """The record of the current version."""
    with TemporaryDirectory() as scratch, Storage(Path(scratch) / "data") as storage:
        build_sample(storage, Path(scratch))
        sample = [line for line in storage.db.iterdump() if line.startswith("INSERT INTO")]
        return {
            "version": VERSION,
            "tables": [sql.splitlines() for sql in statements(storage.db)],
            "settings": settings_fields(),
            "sample": sample,
        }


def main() -> None:
    current, recorded = snapshot(), load(VERSION)
    if recorded:
        if describe_record(recorded) != describe_record(current):
            sys.exit(
                f"The tables differ from those recorded for version {VERSION}. Add a migration "
                "step to STEPS in src/etal/storage/migrations.py first (it makes version "
                f"{VERSION + 1}), then run make schema again."
            )
        changed = sorted(
            key
            for key, kind in recorded["settings"].items()
            if current["settings"].get(key) != kind
        )
        if changed:
            sys.exit(
                f"Settings fields removed or changed since version {VERSION} was recorded: "
                f"{', '.join(changed)}. Add a migration step to STEPS in "
                "src/etal/storage/migrations.py that rewrites the stored documents first, then "
                "run make schema again."
            )
    record_path(VERSION).write_text(json.dumps(current, indent=1, ensure_ascii=False) + "\n")
    print(f"Recorded version {VERSION} in {record_path(VERSION)}")


if __name__ == "__main__":
    main()
