"""The library: what an agent with access to all reports finds in its workspace, namely every
report's text and an index of them. The duplicate checker and the overview agent get one.

    index.json                  one entry per report: id, title, abstract, file
    reports/<id>/report.md      the report's text, without its assets and code
"""

import json
import shutil
from collections.abc import Sequence
from pathlib import Path

from etal.storage import Report, Storage

INDEX_FILE = "index.json"


def write_library(
    storage: Storage, workspace: Path, reports: Sequence[Report], *, detailed: bool = False
) -> None:
    """Lay out the library of `reports` in a workspace.

    A `detailed` index also has each report's type, creation time and its citations among
    `reports` in both directions: `cites` and `cited_by`, lists of `{"report", "type"}`.
    """
    known = {report.id for report in reports}
    index = []
    for report in reports:
        file = Path("reports", report.id, "report.md")
        (workspace / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(storage.report_dir(report.id) / "report.md", workspace / file)
        entry = {
            "id": report.id,
            "title": report.title,
            "abstract": report.abstract,
            "file": str(file),
        }
        if detailed:
            entry |= {
                "type": report.type,
                "created_at": report.created_at,
                "cites": [
                    {"report": c.target_id, "type": c.type}
                    for c in storage.citations_from(report.id)
                    if c.target_id in known
                ],
                "cited_by": [
                    {"report": c.source_id, "type": c.type}
                    for c in storage.citations_to(report.id)
                    if c.source_id in known
                ],
            }
        index.append(entry)
    (workspace / INDEX_FILE).write_text(json.dumps(index, indent=1))
