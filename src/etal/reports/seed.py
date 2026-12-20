"""Import a seed report: a report folder the human wrote on this machine, eg. a fast baseline
implementation for the agents to build on.

The folder has the format agents write (`report.md`, optionally `assets/` and `code/`) and
goes through the same validation. It is stored as `seed-<id>` without an author agent.
"""

import os
import secrets
from pathlib import Path

from etal.reports.ingest import validate_report, write_citations
from etal.storage import Report, SpecialType, Storage


def import_seed(
    storage: Storage, folder: Path, *, max_bytes: int, give_to_all: bool = True
) -> tuple[Report | None, list[str]]:
    """Copy the folder into storage as a seed report, unless it has problems.

    Returns the stored report, or None and what the human has to fix in the folder.
    """
    try:
        folder = folder.expanduser()
    except RuntimeError:
        return None, [f"`{folder}` starts with an unknown user's `~`; give the full path."]
    if not folder.is_absolute():
        return None, [f"`{folder}` is not an absolute path; give the full path of the folder."]
    if not os.path.isdir(folder):  # os.path: never raises for odd paths
        return None, [f"There is no folder `{folder}` on this machine."]
    if not os.access(folder, os.R_OK | os.X_OK):
        return None, [f"`{folder}` cannot be read; make it readable (`chmod -R u+rwX`)."]
    resolved = folder.resolve()
    data_dir = storage.data_dir.resolve()
    if data_dir.is_relative_to(resolved) or any(
        resolved.is_relative_to((data_dir / name).resolve())
        for name in ("agents", "reports", "home", "kit")
    ):
        return None, ["Choose a dedicated report folder outside the swarm's managed data."]
    if not os.path.isfile(folder / "report.md"):
        return None, [f"`{folder}` has no `report.md`; write the report there."]
    if any(part.casefold() == ".etal" for part in resolved.parts) or any(
        path.name.casefold() == ".etal" for path in folder.rglob("*")
    ):
        return None, ["The folder contains .etal data. Choose a dedicated report folder."]
    if any((folder / name).is_dir() for name in ("citations.json", ".citations.json.tmp")):
        return None, [
            "Remove directories named citations.json or .citations.json.tmp from the report."
        ]
    report_id = _new_id(storage)
    reports_root = storage.report_dir(report_id).parent
    result = validate_report(folder, reports_root, max_bytes)
    if result.problems:
        return None, result.problems
    report = storage.store_report(
        folder,
        report_id=report_id,
        type=SpecialType.SEED,
        title=result.title,
        abstract=result.abstract,
        citations=[(citation.target, citation.type) for citation in result.citations],
        give_to_all=give_to_all,
    )
    write_citations(reports_root, report_id, result.citations)
    return report, []


def _new_id(storage: Storage) -> str:
    """A report id whose hex part is not the id of an agent, so it stays unique among them."""
    while True:
        suffix = secrets.token_hex(3)
        report_id = f"{SpecialType.SEED}-{suffix}"
        if storage.get_agent(suffix) is None and storage.get_report(report_id) is None:
            return report_id
