"""The human-readable transcript of a harness session.

A session log holds the harness CLI's raw output, one line per event in the harness's own
format. `Harness.transcribe` turns one such line into the `Entry` items a person follows the
agent by. It looks at one line at a time, so any part of a log can be translated on its own.
The helpers here keep entries short; the full text stays in the raw log.
"""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

SAID_LIMIT = 4000
ARGUMENT_LIMIT = 600
RAW_LIMIT = 1000
LINE_LIMIT = 300


class Kind(StrEnum):
    SAID = "said"
    """What the agent wrote."""
    THINKING = "thinking"
    TOOL = "tool"
    """A tool call: `label` is the tool, `text` what it was called with."""
    RESULT = "result"
    """An excerpt of what a tool returned."""
    ERROR = "error"
    USAGE = "usage"
    EVENT = "event"
    """Something that happened to the session: started, finished, a sub-agent launched."""
    RAW = "raw"
    """A line that was not understood, as it is."""


@dataclass(frozen=True)
class Entry:
    kind: Kind
    text: str = ""
    label: str = ""
    sub_agent: str | None = None
    """Set when a sub-agent did this: its task, or empty if the line does not name it."""
    time: str = ""
    """ISO 8601 UTC, if the line carries a time."""


def shorten(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else f"{text[:limit].rstrip()} … (+{len(text) - limit} chars)"


def excerpt(text: str, head: int = 6, tail: int = 4) -> str:
    """The first and last lines of a longer text, long lines cut, with a note on what is left
    out. The end is kept because that is where commands report their outcome."""
    lines = [line.rstrip() for line in text.strip().splitlines()]
    if len(lines) > head + tail + 1:
        left_out = len(lines) - head - tail
        lines = [*lines[:head], f"… ({left_out} more lines)", *lines[-tail:]]
    return "\n".join(shorten(line, LINE_LIMIT) for line in lines)


def compact_json(value: Any, limit: int = ARGUMENT_LIMIT) -> str:
    return shorten(json.dumps(value, ensure_ascii=False), limit)


def tokens(count: int) -> str:
    """A token count in at most four digits: `613`, `80.6k`, `1.2M`."""
    if count < 1000:
        return str(count)
    if count < 999_950:
        return f"{count / 1000:.1f}k"
    return f"{count / 1_000_000:.1f}M"


def cost(usd: float) -> str:
    """Dollars, with enough digits to show a single model call."""
    return f"${usd:,.2f}" if usd >= 1 else f"${usd:.4f}"


def raw(line: str) -> list[Entry]:
    """The fallback translation: the line itself, shortened."""
    return [Entry(Kind.RAW, shorten(line, RAW_LIMIT))] if line.strip() else []
