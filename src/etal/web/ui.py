"""What the pages of the human UI share: templates, navigation, formatting, request helpers."""

import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from pydantic import Field

from etal.storage import SpecialType, Storage

WEB_DIR = Path(__file__).parent

# Pages load nothing from outside the app and run no inline script.
PAGE_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

templates = Jinja2Templates(directory=WEB_DIR / "templates")

MAX_ROW_ID = 2**63 - 1
RowId = Annotated[int, Field(ge=0, le=MAX_ROW_ID)]
"""A database row id in a path or query: out of SQLite's range is refused (422) at the edge."""


@dataclass(frozen=True)
class NavEntry:
    """A page's entry in the top navigation; entries are shown in ascending `order`."""

    label: str
    href: str
    order: int


def render(request: Request, template: str, context: dict[str, Any]) -> HTMLResponse:
    """A page or an htmx partial from a template, with the page security headers."""
    response = templates.TemplateResponse(request, template, context)
    response.headers["Content-Security-Policy"] = PAGE_CSP
    return response


def tip(label: str, text: str, key: str = "") -> Markup:
    """A question mark icon after `label` whose tooltip says `text` (opened by popovers.js).

    The id is `tip-<key>`, by default derived from label and text, so a refreshed page part
    gets the same ids and an open tooltip opens again; the text has the id `tip-<key>-text`.
    """
    tip_id = "tip-" + (key or format(zlib.crc32(f"{label}\n{text}".encode()), "08x"))
    return Markup(
        '<button type="button" class="tip" id="{id}" aria-label="About {label}" '
        'aria-describedby="{id}-text">?</button>'
        '<span class="pop tip-text" id="{id}-text" role="tooltip" popover="manual">{text}</span>'
    ).format(id=tip_id, label=label, text=text)


def get_storage(request: Request) -> Storage:
    return request.app.state.storage


async def form_lists(request: Request) -> dict[str, list[str]]:
    """The fields of a urlencoded form post, each with all its values. A body that no browser
    form sends (not UTF-8, a NUL character, which no file path or prompt can hold) is a 400."""
    try:
        fields = parse_qs((await request.body()).decode(), keep_blank_values=True, errors="strict")
    except UnicodeDecodeError:
        raise HTTPException(400, "The form is not UTF-8 text.") from None
    if any("\0" in text for name, values in fields.items() for text in (name, *values)):
        raise HTTPException(400, "The form contains a NUL character.")
    return fields


async def form_values(request: Request) -> dict[str, str]:
    """The fields of a urlencoded form post; the last value of a repeated field wins."""
    return {name: values[-1] for name, values in (await form_lists(request)).items()}


def whole_number(text: str) -> int | None:
    """A whole number of 0 up to `MAX_ROW_ID` as typed into a form field, or None."""
    text = text.strip()
    return int(text) if text.isdecimal() and int(text) <= MAX_ROW_ID else None


def require_same_origin(request: Request) -> None:
    """Refuse state-changing requests a browser sends on behalf of another origin.

    That covers other websites and the sandboxed frames of agent-written figures, whose
    origin is opaque. Requests without these browser headers (scripts, tests) pass.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    site = request.headers.get("sec-fetch-site")
    origin = request.headers.get("origin")
    foreign_origin = origin is not None and urlsplit(origin).netloc != request.headers.get("host")
    if site not in (None, "same-origin") or foreign_origin:
        raise HTTPException(403, "cross-origin request refused")


def age(timestamp: str) -> str:
    """How long ago an ISO timestamp was, in one short unit: `now`, `12m`, `5h`, `3d`."""
    seconds = (datetime.now(UTC) - datetime.fromisoformat(timestamp)).total_seconds()
    if seconds < 60:
        return "now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 48 * 3600:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def ago(timestamp: str) -> str:
    """`age` as a phrase: `just now`, `12m ago`."""
    short = age(timestamp)
    return "just now" if short == "now" else f"{short} ago"


def when(timestamp: str) -> str:
    return datetime.fromisoformat(timestamp).astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def duration(seconds: float) -> str:
    """A time span in its two largest units: `45 s`, `10 min`, `2 h 30 min`, `3 d 4 h`."""
    left = round(seconds)
    parts = []
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60), ("s", 1)):
        count, left = divmod(left, size)
        if count:
            parts.append(f"{count} {unit}")
    return " ".join(parts[:2]) or "0 s"


def usd(amount: float) -> str:
    return f"${amount:,.2f}"


def gpu_time(mb_seconds: float) -> str:
    """GPU memory held over time, in GB·h (GB·min for small amounts)."""
    gb_hours = mb_seconds / 1024 / 3600
    return f"{gb_hours:.2f} GB·h" if gb_hours >= 0.1 else f"{gb_hours * 60:.1f} GB·min"


def file_size(size: int) -> str:
    for unit in ("B", "kB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    return f"{size:.1f} GB"


def multiplier(value: float) -> str:
    return f"{value:.15g}x"


TYPE_COLOURS = 6


def type_class(name: str) -> str:
    """The class that colours an agent or report type: the special types have their own, the
    others one of `TYPE_COLOURS` derived from the name, so a type deleted from the settings
    keeps its colour."""
    if name in SpecialType:
        return f"type-{name}"
    return f"type-c{zlib.crc32(name.encode()) % TYPE_COLOURS}"


def type_choices(configured: Iterable[str], present: Iterable[str]) -> list[str]:
    """The types a filter offers: the configured ones in their order, then the other types
    found in the data (renamed or deleted ones, the special ones) in alphabetical order."""
    configured = list(configured)
    return configured + sorted(set(present) - set(configured))


templates.env.filters.update(
    age=age, when=when, usd=usd, gpu_time=gpu_time, file_size=file_size, multiplier=multiplier
)
templates.env.filters.update(ago=ago, duration=duration, type_class=type_class)
templates.env.globals["tip"] = tip
