"""Validate a submitted report folder, parse its typed citations and maintain citations.json.

A report folder `<type>-<id>/` holds `report.md`, `assets/` and `code/`; the type is its
author's agent type or `seed`. It sits next to the folders of other reports, so links between
reports are relative (`../<report id>/report.md`). `validate_report` resolves every link
against that layout, looking up other reports in the reports root, requires every figure in
`assets/` to be shown, and returns every problem as a message the author can act on. A seed
report is validated in the human's folder, whatever its name, and gets its id when it is stored
(`reports/seed.py`).

citations.json, written by `write_citations` into every report folder:

    {
      "cites":    [{"report": "compound-1a2b3c", "type": "builds upon"}],
      "cited_by": [{"report": "criticize-4d5e6f", "type": "reproduces"}]
    }

Both lists are deduplicated and sorted by (report, type).
"""

import json
import os
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

from etal.storage.reports import CitationType

CITATION_TYPES = tuple(t.value for t in CitationType)
CITATIONS_FILE = "citations.json"
FIGURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".html")

_TYPES_HINT = ", ".join(f"`({t})`" for t in CITATION_TYPES)
_TRAILING_PARENS = re.compile(r"\(([^()]*)\)\s*$")
_md = MarkdownIt("commonmark")


@dataclass(frozen=True, order=True)
class Citation:
    target: str
    type: str


@dataclass
class IngestResult:
    title: str = ""
    abstract: str = ""
    citations: list[Citation] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def validate_report(folder: Path, reports_root: Path, max_bytes: int) -> IngestResult:
    """Parse and validate the report folder `folder`; its name is the report id.

    Links into other reports are checked against `reports_root`, the directory holding all
    accepted reports. An empty `problems` list means the report is accepted.
    """
    result = IngestResult()
    if not folder.is_dir():
        result.problems.append(f"Report folder `{folder.name}/` does not exist.")
        return result
    result.problems += _check_files(folder, max_bytes)

    report_md = folder / "report.md"
    if not report_md.is_file():
        result.problems.append(f"`{folder.name}/report.md` is missing; write the report there.")
        return result
    if not _readable(report_md):
        return result
    try:
        source = report_md.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        result.problems.append("report.md is not valid UTF-8 text.")
        return result

    tokens = _md.parse(source)
    _check_structure(tokens, source, result)
    citations: dict[Citation, None] = {}
    linked: set[str] = set()
    for block in tokens:
        if block.type == "inline":
            for line, target, text, is_image in _links(block):
                problem, citation = _check_link(target, text, is_image, folder, reports_root)
                if problem:
                    result.problems.append(f"report.md line {line}: {problem}")
                if citation:
                    citations[citation] = None
                linked.add(posixpath.normpath(unquote(urlsplit(target).path)))
    result.citations = list(citations)
    result.problems += _unshown_figures(folder, linked)
    return result


def write_citations(
    reports_root: Path, report_id: str, citations: list[Citation], one_way: bool = False
) -> None:
    """Write citations.json of a newly accepted report and add it to the cited reports' files.

    The report's own file is replaced, so a citations.json shipped by the agent is discarded.
    `one_way` leaves the cited reports' files as they are (an overview's citations).
    """
    own = {"cites": [{"report": c.target, "type": c.type} for c in citations], "cited_by": []}
    _save_citations(reports_root / report_id, own)
    for target in () if one_way else {c.target for c in citations}:
        data = _load_citations(reports_root / target)
        data["cited_by"] += [
            {"report": report_id, "type": c.type} for c in citations if c.target == target
        ]
        _save_citations(reports_root / target, data)


def _check_files(folder: Path, max_bytes: int) -> list[str]:
    problems = []
    sizes = []
    for dirpath, dirnames, filenames in os.walk(folder):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(folder)
            if path.is_symlink():
                problems.append(f"`{rel}` is a symlink; replace it with a regular file or copy.")
            elif not _readable(path):
                problems.append(f"`{rel}` cannot be read; make it readable (`chmod -R u+rwX`).")
            elif path.is_file():
                sizes.append((path.stat().st_size, rel))
    total = sum(size for size, _ in sizes)
    if total > max_bytes:
        largest = ", ".join(f"`{p}` ({s} bytes)" for s, p in sorted(sizes, reverse=True)[:3])
        problems.append(
            f"The report folder is {total} bytes, over the limit of {max_bytes} bytes. "
            f"Remove or shrink files; the largest are {largest}."
        )
    return problems


def _readable(path: Path) -> bool:
    """Whether the orchestrator can read a file, or list and enter a folder."""
    return os.access(path, os.R_OK | (os.X_OK if path.is_dir() else 0))


def _unshown_figures(folder: Path, linked: set[str]) -> list[str]:
    """A problem for each figure in `assets/` that report.md neither shows nor links to."""
    problems = []
    for path in sorted((folder / "assets").rglob("*")):
        rel = path.relative_to(folder).as_posix()
        own = posixpath.join("..", folder.name, rel)
        if path.suffix.lower() in FIGURE_SUFFIXES and not linked & {rel, own}:
            problems.append(
                f"`{rel}` is not shown in report.md. Show it next to the text it supports, "
                f"eg. `![what to see in it]({rel})`, or delete it."
            )
    return problems


def _check_structure(tokens: list[Token], source: str, result: IngestResult) -> None:
    """Extract title and abstract, recording problems with the heading structure."""
    headings = [
        (i, int(t.tag[1:]), tokens[i + 1].content.strip())
        for i, t in enumerate(tokens)
        if t.type == "heading_open"
    ]
    titles = [h for h in headings if h[1] == 1]
    if not tokens or tokens[0].type != "heading_open" or tokens[0].tag != "h1":
        result.problems.append("report.md must start with the title as a `# Title` heading.")
    elif not titles[0][2]:
        result.problems.append("The `# Title` heading at the top of report.md is empty.")
    else:
        result.title = titles[0][2]
    if len(titles) > 1:
        result.problems.append(
            f"report.md has {len(titles)} level-1 headings; keep only the `# Title` heading "
            "and use `##` or deeper for sections."
        )

    lines = source.splitlines()
    for n, (i, level, text) in enumerate(headings):
        if level == 2 and text.lower() == "abstract":
            start = tokens[i].map[1]
            end = next((tokens[j].map[0] for j, lv, _ in headings[n + 1 :] if lv <= 2), None)
            result.abstract = "\n".join(lines[start:end]).strip()
            if not result.abstract:
                result.problems.append("The `## Abstract` section is empty; summarise the report.")
            return
    result.problems.append(
        "report.md has no `## Abstract` section; add one right after the title with a short "
        "summary of the findings."
    )


def _links(inline: Token):
    """Yield (line, target, link text, is_image) for each link and image in an inline token."""
    line = inline.map[0] + 1 if inline.map else 0
    text_parts = None
    href = ""
    for child in inline.children or []:
        if child.type in ("softbreak", "hardbreak"):
            line += 1
        if child.type == "image":
            yield line, child.attrs.get("src", ""), child.content, True
        elif child.type == "link_open":
            href, text_parts = str(child.attrs.get("href", "")), []
        elif child.type == "link_close" and text_parts is not None:
            yield line, href, " ".join("".join(text_parts).split()), False
            text_parts = None
        elif text_parts is not None:
            if child.type in ("text", "code_inline"):
                text_parts.append(child.content)
            elif child.type in ("softbreak", "hardbreak"):
                text_parts.append(" ")


def _check_link(
    target: str, text: str, is_image: bool, folder: Path, reports_root: Path
) -> tuple[str | None, Citation | None]:
    """Return the problem with one link or image, and the citation it makes, if any."""
    shown = unquote(target)
    what = f"{'image' if is_image else 'link'} `{shown}`"
    parts = urlsplit(target)
    if parts.scheme in ("http", "https") and parts.netloc:
        return (f"{what} is external; save the image into `assets/`." if is_image else None), None
    if parts.scheme or parts.netloc:
        return f"{what} is not allowed; use a relative path or an http(s) URL.", None
    path = unquote(parts.path)
    if not path:
        return (None if parts.fragment else f"{what} is empty; give it a target."), None
    if path.startswith("/"):
        return (
            f"{what} is an absolute path; use a path relative to report.md, eg. "
            "`assets/fig.png` or `../<report id>/report.md`."
        ), None

    resolved = posixpath.normpath(posixpath.join(folder.name, path))
    if resolved in (".", "..") or resolved.startswith("../"):
        return f"{what} points outside the report folders.", None
    report_id, _, rest = resolved.partition("/")
    if report_id == folder.name:
        base = folder
    # os.path never raises for odd names; the listing is exact where the file system ignores case.
    elif os.path.isdir(reports_root / report_id) and report_id in os.listdir(reports_root):
        base = reports_root / report_id
    else:
        return f"{what} refers to report `{report_id}`, which does not exist.", None
    file = base / rest if rest else base
    if not (os.path.isfile(file) if is_image else os.path.exists(file)):
        return f"{what} points at `{resolved}`, which is not an existing file.", None
    if is_image or base == folder:
        return None, None

    match = _TRAILING_PARENS.search(text)
    ctype = " ".join(match.group(1).split()).lower() if match else ""
    if ctype in CITATION_TYPES:
        return None, Citation(report_id, ctype)
    if match:
        return (
            f"{what} cites `{report_id}` with unknown type `({match.group(1)})`; "
            f"end the link text with one of {_TYPES_HINT}."
        ), None
    return (
        f"{what} cites `{report_id}` without a citation type; end the link text with one of "
        f"{_TYPES_HINT}, eg. `[this report (builds upon)]({shown})`."
    ), None


def _load_citations(folder: Path) -> dict[str, list[dict[str, str]]]:
    path = folder / CITATIONS_FILE
    data = json.loads(path.read_text()) if path.exists() else {}
    return {"cites": data.get("cites", []), "cited_by": data.get("cited_by", [])}


def _save_citations(folder: Path, data: dict[str, list[dict[str, str]]]) -> None:
    for key, entries in data.items():
        unique = {(e["report"], e["type"]) for e in entries}
        data[key] = [{"report": r, "type": t} for r, t in sorted(unique)]
    tmp = folder / f".{CITATIONS_FILE}.tmp"
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(folder / CITATIONS_FILE)
