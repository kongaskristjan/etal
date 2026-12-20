"""Reports area: the `reports` and `citations` tables and the `reports/<id>/` folders."""

import shutil
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from etal.storage.agents import AgentType
from etal.storage.base import StoreBase, utc_now

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    agent_id TEXT REFERENCES agents(id),
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    abstract TEXT NOT NULL,
    created_at TEXT NOT NULL,
    boost REAL NOT NULL DEFAULT 1.0,
    give_to_all INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS citations (
    source_id TEXT NOT NULL REFERENCES reports(id),
    target_id TEXT NOT NULL REFERENCES reports(id),
    type TEXT NOT NULL,
    PRIMARY KEY (source_id, target_id, type)
);
CREATE INDEX IF NOT EXISTS citations_target ON citations(target_id);
"""


ReportType = StrEnum("ReportType", {kind.name: kind.value for kind in AgentType} | {"SEED": "seed"})
"""The type of a report: its author agent's type, or `seed` for one written by the human.
Overviews are digests for the human: they are never given to agents, and their citations do
not count as citations of the reports they mention."""


_PYTHON_CACHES = shutil.ignore_patterns("__pycache__")
"""Left out when a report is copied: the bytecode of the agent's last runs."""


class CitationType(StrEnum):
    BUILDS_UPON = "builds upon"
    REPRODUCES = "reproduces"
    CONTRADICTS = "contradicts"
    EXPLAINS = "explains"
    REUSES = "reuses"
    RELATES = "relates"
    OTHER = "other"


_CITING = f"""(
    SELECT c.rowid, c.* FROM citations c JOIN reports source ON source.id = c.source_id
    WHERE source.type != '{ReportType.OVERVIEW}'
)"""
"""The citations that count for the cited report: all but those made by overviews."""


@dataclass(frozen=True, slots=True)
class Report:
    id: str
    agent_id: str | None
    type: ReportType
    title: str
    abstract: str
    created_at: str
    boost: float
    give_to_all: bool
    """A seed that every new researcher is given, instead of taking part in sampling."""


@dataclass(frozen=True, slots=True)
class ReportSummary(Report):
    """A report with its author and the relationship counts of the Reports page."""

    author_model: str | None
    author_harness: str | None
    cites: int
    cited_by: int
    cited_by_type: dict[CitationType, int]
    read: int
    read_by: int


@dataclass(frozen=True, slots=True)
class Citation:
    source_id: str
    target_id: str
    type: CitationType


def _report_values(row: sqlite3.Row) -> dict:
    values = dict(row)
    values["type"] = ReportType(values["type"])
    values["give_to_all"] = bool(values["give_to_all"])
    return values


def _citation(row: sqlite3.Row) -> Citation:
    return Citation(row["source_id"], row["target_id"], CitationType(row["type"]))


class ReportsStore(StoreBase):
    def report_dir(self, report_id: str) -> Path:
        return self.data_dir / "reports" / report_id

    def store_report(
        self,
        source_dir: Path,
        *,
        report_id: str,
        type: ReportType | AgentType,
        title: str,
        abstract: str,
        agent_id: str | None = None,
        citations: Iterable[tuple[str, CitationType]] = (),
        give_to_all: bool = False,
        move: bool = False,
    ) -> Report:
        """Copy (or move) a finished report folder to `reports/<id>/` and index it.

        `citations` are the (target report id, citation type) pairs of the report.
        With an author agent, the report becomes that agent's resulting report.
        Either the folder and all rows are stored, or nothing is.
        """
        target = self.report_dir(report_id)
        if target.exists():
            raise FileExistsError(target)
        with self.db:
            self.db.execute(
                "INSERT INTO reports"
                " (id, agent_id, type, title, abstract, created_at, give_to_all)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (report_id, agent_id, ReportType(type), title, abstract, utc_now(), give_to_all),
            )
            self.db.executemany(
                "INSERT INTO citations (source_id, target_id, type) VALUES (?, ?, ?)",
                [(report_id, target_id, CitationType(kind)) for target_id, kind in citations],
            )
            if agent_id is not None:
                self.db.execute(
                    "UPDATE agents SET report_id = ? WHERE id = ?", (report_id, agent_id)
                )
            try:
                if move:
                    shutil.move(source_dir, target)
                else:
                    shutil.copytree(source_dir, target, ignore=_PYTHON_CACHES)
            except BaseException:
                shutil.rmtree(target, ignore_errors=True)
                raise
        return self._require_report(report_id)

    def get_report(self, report_id: str) -> Report | None:
        row = self.db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        return Report(**_report_values(row)) if row else None

    def list_reports(self) -> list[Report]:
        """All reports, oldest first."""
        rows = self.db.execute("SELECT * FROM reports ORDER BY rowid")
        return [Report(**_report_values(row)) for row in rows]

    def list_research_reports(self) -> list[Report]:
        """The reports agents work with, oldest first: all but the overviews."""
        return [report for report in self.list_reports() if report.type != ReportType.OVERVIEW]

    def list_report_summaries(self) -> list[ReportSummary]:
        """All reports, oldest first, each with its author and relationship counts.

        `cites` and `cited_by` count distinct reports (`cited_by` without the overviews),
        `read` the reports delivered to the author and `read_by` the agents this report was
        delivered to.
        """
        by_type: dict[str, dict[CitationType, int]] = {}
        for row in self.db.execute(
            f"SELECT target_id, type, COUNT(*) AS n FROM {_CITING} GROUP BY target_id, type"
        ):
            by_type.setdefault(row["target_id"], {})[CitationType(row["type"])] = row["n"]
        rows = self.db.execute(
            "SELECT r.*, a.model AS author_model, a.harness AS author_harness,"
            " (SELECT COUNT(DISTINCT target_id) FROM citations WHERE source_id = r.id) AS cites,"
            f" (SELECT COUNT(DISTINCT source_id) FROM {_CITING} WHERE target_id = r.id)"
            "   AS cited_by,"
            " (SELECT COUNT(*) FROM deliveries WHERE agent_id = r.agent_id) AS read,"
            " (SELECT COUNT(*) FROM deliveries WHERE report_id = r.id) AS read_by"
            " FROM reports r LEFT JOIN agents a ON a.id = r.agent_id ORDER BY r.rowid"
        )
        return [
            ReportSummary(**_report_values(row), cited_by_type=by_type.get(row["id"], {}))
            for row in rows
        ]

    def set_report_boost(self, report_id: str, boost: float) -> Report:
        """Set the human's visibility multiplier: above 1 boosts, below 1 downgrades."""
        with self.db:
            self.db.execute("UPDATE reports SET boost = ? WHERE id = ?", (boost, report_id))
        return self._require_report(report_id)

    def set_report_give_to_all(self, report_id: str, give_to_all: bool) -> Report:
        """Switch whether a seed report is given to every new researcher."""
        with self.db:
            self.db.execute(
                "UPDATE reports SET give_to_all = ? WHERE id = ?", (give_to_all, report_id)
            )
        return self._require_report(report_id)

    def list_citations(self, *, counted: bool = False) -> list[Citation]:
        """All citations, oldest first; with `counted`, only those that count for the cited
        report (not made by overviews)."""
        source = _CITING if counted else "citations"
        rows = self.db.execute(f"SELECT * FROM {source} ORDER BY rowid")
        return [_citation(row) for row in rows]

    def citations_from(self, report_id: str) -> list[Citation]:
        """The citations this report makes."""
        rows = self.db.execute(
            "SELECT * FROM citations WHERE source_id = ? ORDER BY rowid", (report_id,)
        )
        return [_citation(row) for row in rows]

    def citations_to(self, report_id: str) -> list[Citation]:
        """The citations other reports make to this report, not counting overviews."""
        rows = self.db.execute(
            f"SELECT * FROM {_CITING} WHERE target_id = ? ORDER BY rowid", (report_id,)
        )
        return [_citation(row) for row in rows]

    def _require_report(self, report_id: str) -> Report:
        report = self.get_report(report_id)
        if report is None:
            raise KeyError(report_id)
        return report
