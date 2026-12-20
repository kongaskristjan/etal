"""Reading an agent's log files for the Agents page: whole lines by byte range.

A session log grows while the agent runs and can get long, so it is never read whole: the
page opens it at its tail, follows it from the offset it has reached, and loads earlier parts
on demand. Offsets are byte positions of line starts.
"""

import json
import os
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from fastapi.responses import StreamingResponse

TAIL_BYTES = 256_000
"""How much of the end of a log is shown first, and how much each step back adds."""
MAX_BYTES = 1_000_000
"""The most that one read forward returns, unless a single line is longer."""
_BLOCK = 65_536
PLAIN_HEADERS = {"Content-Security-Policy": "sandbox", "X-Content-Type-Options": "nosniff"}

# The files of an agent that the page may serve, by the name used in its URLs.
FILES = {
    "session.log": Path("logs", "session.log"),
    "checker.log": Path("logs", "checker.log"),
    "prompt.md": Path("logs", "prompt.md"),
    "resume.md": Path("logs", "resume.md"),
    "checker-prompt.md": Path("logs", "checker-prompt.md"),
    "verdict.json": Path("logs", "verdict.json"),
    "denied-hosts.log": Path("logs", "denied-hosts.log"),
}
DENIED_HOSTS_MAX_BYTES = 256_000


def model_settings(path: Path) -> dict[str, str] | None:
    """The model options recorded at launch, if this run has a readable record."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _BLOCK:
            return None
        data = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not data.get("harness") or not data.get("model"):
        return None
    keys = ("harness", "model", "effort", "subagent_model", "subagent_effort")
    if not all(isinstance(data.get(key, ""), str) for key in keys):
        return None
    return {key: data.get(key, "") for key in keys}


@dataclass(frozen=True)
class Chunk:
    """Consecutive lines of a file: they start at byte `start`, and `end` follows the last."""

    lines: list[str]
    start: int
    end: int
    size: int
    """The size of the whole file."""


def read(
    path: Path, *, offset: int | None = None, before: int | None = None, final: bool = False
) -> Chunk:
    """Lines of a log: from `offset` on, or the lines that end at `before`, or its tail.

    Only complete lines are returned, so a line that is still being written is left for the
    next read. `final` says that the file will not grow, which makes an unterminated last
    line count. A missing file (or a folder in its place) reads as an empty one.
    """
    try:
        file = path.open("rb")
    except (FileNotFoundError, IsADirectoryError):
        return Chunk([], 0, 0, 0)
    with file:
        size = os.fstat(file.fileno()).st_size
        if before is not None:
            end = max(0, min(before, size))
            start = _line_start(file, max(0, end - TAIL_BYTES))
            file.seek(start)
            data = file.read(end - start)
        else:
            if offset is None:
                start = _line_start(file, max(0, size - TAIL_BYTES))
            else:
                start = max(0, min(offset, size))
            file.seek(start)
            data = file.read(MAX_BYTES)
            if b"\n" not in data and len(data) == MAX_BYTES:
                data += file.readline()
            if not (final and start + len(data) >= size):
                data = data[: data.rfind(b"\n") + 1]
    lines = [line.decode(errors="replace") for line in data.split(b"\n") if line.strip()]
    return Chunk(lines, start, start + len(data), size)


def denied_hosts(path: Path) -> list[tuple[str, int]] | None:
    """The hosts of a denied-hosts log with how often each was denied, most often first; None
    without the file, and an empty list if it is too long to show."""
    try:
        if path.stat().st_size > DENIED_HOSTS_MAX_BYTES:
            return []
        hosts = Counter(path.read_text(errors="replace").split())
    except FileNotFoundError:
        return None
    return hosts.most_common()


def _line_start(file: BinaryIO, position: int) -> int:
    """Where the line that contains byte `position` starts."""
    while position > 0:
        block_start = max(0, position - _BLOCK)
        file.seek(block_start)
        newline = file.read(position - block_start).rfind(b"\n")
        if newline >= 0:
            return block_start + newline + 1
        position = block_start
    return 0


def plain_response(file: Path) -> StreamingResponse:
    """The file as plain text that a browser will not interpret. It is streamed without a
    declared length, as a log may grow while it is sent."""

    def blocks() -> Iterator[bytes]:
        with file.open("rb") as stream:
            while block := stream.read(_BLOCK):
                yield block

    return StreamingResponse(
        blocks(), media_type="text/plain; charset=utf-8", headers=PLAIN_HEADERS
    )
