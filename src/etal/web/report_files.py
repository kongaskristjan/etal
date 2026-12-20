"""Access to the files of stored reports for the UI: safe path resolution, listing, serving.

Report folders are written by agents. Every file is served with a `Content-Security-Policy:
sandbox` header, so agent-written HTML or SVG gets an opaque origin and cannot act on the app
even when it is opened directly.
"""

import os
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

from etal.storage import Storage
from etal.web.markdown import IFRAME_SANDBOX

FILE_HEADERS = {
    "Content-Security-Policy": f"sandbox {IFRAME_SANDBOX}",
    "X-Content-Type-Options": "nosniff",
}
MAX_LISTED = 500


@dataclass(frozen=True)
class FileEntry:
    path: str
    size: int


def resolve(storage: Storage, report_id: str, path: str) -> Path:
    """The existing file or folder at `path` inside a stored report; 404 for anything else.

    The resolved location must stay inside the report's folder, so `..`, absolute paths and
    symlinks cannot reach other files. `os.path` probes, since `Path.exists()` raises for some
    errors (a name too long) before Python 3.14.
    """
    if storage.get_report(report_id) is None:
        raise HTTPException(404, "no such report")
    root = storage.report_dir(report_id).resolve()
    try:
        target = (root / path).resolve()
    except (OSError, ValueError):
        raise HTTPException(404, "no such file") from None
    if not target.is_relative_to(root) or not os.path.exists(target):
        raise HTTPException(404, "no such file")
    return target


def raw_response(file: Path) -> FileResponse:
    return FileResponse(file, headers=FILE_HEADERS)


def list_files(report_dir: Path) -> tuple[dict[str, list[FileEntry]], int]:
    """A report's files grouped by top-level folder ("" for the folder itself), and how many
    were left out beyond `MAX_LISTED`."""
    paths = sorted(
        (
            Path(dirpath, name).relative_to(report_dir)
            for dirpath, _, names in os.walk(report_dir)
            for name in names
            if not Path(dirpath, name).is_symlink()
        ),
        key=lambda path: (len(path.parts) == 1, path),
    )
    groups: dict[str, list[FileEntry]] = {}
    for path in paths[:MAX_LISTED]:
        folder = path.parts[0] if len(path.parts) > 1 else ""
        entry = FileEntry(path.as_posix(), (report_dir / path).stat().st_size)
        groups.setdefault(folder, []).append(entry)
    return groups, max(0, len(paths) - MAX_LISTED)
