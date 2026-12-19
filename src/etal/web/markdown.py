"""Render agent-written report markdown into HTML that is safe to put into a page.

Reports may contain anything, including raw HTML, so the pipeline ends in a sanitiser:

1. markdown-it parses the text (CommonMark, tables, strikethrough, raw HTML passed through).
   Two extra rules keep `$...$` and `$$...$$` away from the markdown syntax and emit the
   TeX source in `.math` elements, which KaTeX renders in the browser. A markdown image
   whose target is an `.html` file becomes an `<iframe>`: an interactive figure.
2. nh3 drops every tag and attribute outside an allowlist and forces `sandbox` on iframes.
   Its attribute filter rewrites every URL (`rewrite_url`), so only links to the app's own
   report routes and external http(s) links survive.
"""

import posixpath
import re
from functools import lru_cache
from html import escape
from urllib.parse import quote, unquote, urlsplit

import nh3
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token

IFRAME_SANDBOX = "allow-scripts"
_ID_PREFIX = "s-"
_HTML_SUFFIXES = (".html", ".htm")
_MATH_CLASSES = {"math", "display"}
_CODE_CLASS = re.compile(r"language-[\w+#.-]+")
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

_TAGS = nh3.ALLOWED_TAGS | {"iframe"}
_ATTRIBUTES = {
    **nh3.ALLOWED_ATTRIBUTES,
    **{tag: {"id"} for tag in _HEADINGS},
    "td": nh3.ALLOWED_ATTRIBUTES["td"] | {"style"},
    "th": nh3.ALLOWED_ATTRIBUTES["th"] | {"style"},
    "code": {"class"},
    "span": {"class"},
    "div": {"class"},
    "details": {"open"},
    "iframe": {"src", "title"},
}


@lru_cache(maxsize=2048)
def render_markdown(report_id: str, text: str) -> str:
    """Safe HTML of a piece of a report's markdown, eg. its abstract."""
    return _to_html(report_id, _md.parse(text))


@lru_cache(maxsize=64)
def render_report(report_id: str, source: str) -> str:
    """Safe HTML of a `report.md`, without its title and abstract (the page shows those)."""
    return _to_html(report_id, _body_tokens(_md.parse(source)))


def rewrite_url(report_id: str, tag: str, url: str) -> str | None:
    """Map a URL found in a report to one the page may use, or None to drop it.

    Relative paths are resolved like on disk, where report folders are siblings: links go
    to the report view or the file viewer, embedded content to the raw file route. Only
    links may leave the app, and only to http(s) and mailto targets.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme or parts.netloc:
        web = parts.scheme in ("http", "https") and parts.netloc
        return url if tag == "a" and (web or parts.scheme == "mailto") else None
    fragment = f"#{_ID_PREFIX}{_slug(unquote(parts.fragment))}" if parts.fragment else ""
    path = unquote(parts.path)
    if not path:
        return fragment or None
    if path.startswith("/"):
        return None
    target_id, _, rest = posixpath.normpath(posixpath.join(report_id, path)).partition("/")
    if target_id in (".", ".."):
        return None
    base = f"/reports/{quote(target_id)}"
    if tag != "a":
        return f"{base}/raw/{quote(rest)}" if rest else None
    if rest in ("", "report.md"):
        return base + fragment
    return f"{base}/files/{quote(rest)}"


def _to_html(report_id: str, tokens: list[Token]) -> str:
    _add_heading_ids(tokens)
    html = _md.renderer.render(tokens, _md.options, {})

    def filter_attribute(tag: str, name: str, value: str) -> str | None:
        if name in ("href", "src"):
            return rewrite_url(report_id, tag, value)
        if name == "class":
            if tag == "code":
                return value if _CODE_CLASS.fullmatch(value) else None
            return " ".join(c for c in value.split() if c in _MATH_CLASSES) or None
        return value

    return nh3.clean(
        html,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=filter_attribute,
        set_tag_attribute_values={
            "iframe": {"sandbox": IFRAME_SANDBOX, "loading": "lazy"},
            "img": {"loading": "lazy"},
        },
        filter_style_properties={"text-align"},
        id_prefix=_ID_PREFIX,
    )


def _body_tokens(tokens: list[Token]) -> list[Token]:
    """The tokens without the leading `# Title` heading and the `## Abstract` section."""
    body = []
    in_abstract = False
    skip_until = 3 if tokens and tokens[0].type == "heading_open" and tokens[0].tag == "h1" else 0
    for i, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0 and token.tag in ("h1", "h2"):
            in_abstract = token.tag == "h2" and tokens[i + 1].content.strip().lower() == "abstract"
        if i >= skip_until and not in_abstract:
            body.append(token)
    return body


def _add_heading_ids(tokens: list[Token]) -> None:
    """Give headings GitHub-style ids, so `#section` links inside a report work."""
    seen: dict[str, int] = {}
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            text = "".join(c.content for c in tokens[i + 1].children or [] if c.content)
            slug = _slug(text)
            count = seen.get(slug, 0)
            seen[slug] = count + 1
            token.attrSet("id", f"{slug}-{count}" if count else slug)


def _slug(text: str) -> str:
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def _math_inline(state: StateInline, silent: bool) -> bool:
    """`$x$` and `$$x$$` inside a paragraph, with pandoc's rules so that prices stay text."""
    src, pos = state.src, state.pos
    if src[pos] != "$":
        return False
    marker = "$$" if src.startswith("$$", pos) else "$"
    start = pos + len(marker)
    end = src.find(marker, start)
    while end != -1 and src[end - 1] == "\\":
        end = src.find(marker, end + 1)
    if end == -1 or end >= state.posMax:
        return False
    content = src[start:end]
    after = src[end + len(marker) : end + len(marker) + 1]
    if not content.strip() or (
        marker == "$" and (content[0].isspace() or content[-1].isspace() or after.isdigit())
    ):
        return False
    if not silent:
        token = state.push("math", "span", 0)
        token.content = content
        token.meta = {"display": marker == "$$"}
    state.pos = end + len(marker)
    return True


def _math_block(state: StateBlock, start_line: int, end_line: int, silent: bool) -> bool:
    """A `$$` ... `$$` block, on one line or closed at the end of a later line."""
    if state.is_code_block(start_line):
        return False

    def line_text(line: int) -> str:
        return state.src[state.bMarks[line] + state.tShift[line] : state.eMarks[line]].rstrip()

    first = line_text(start_line)
    if not first.startswith("$$"):
        return False
    lines = [first[2:]]
    line = start_line
    if "$$" in lines[0]:
        if not lines[0].endswith("$$"):
            return False
        lines[0] = lines[0][:-2]
    else:
        while True:
            line += 1
            if line >= end_line:
                return False
            text = line_text(line)
            if text.endswith("$$"):
                lines.append(text[:-2])
                break
            lines.append(text)
    if not silent:
        token = state.push("math", "div", 0)
        token.block = True
        token.content = "\n".join(lines).strip()
        token.meta = {"display": True}
        token.map = [start_line, line + 1]
    state.line = line + 1
    return True


def _render_math(self, tokens: list[Token], idx: int, options, env) -> str:
    token = tokens[idx]
    classes = "math display" if token.meta["display"] else "math"
    end = "\n" if token.block else ""
    return f'<{token.tag} class="{classes}">{escape(token.content)}</{token.tag}>{end}'


def _render_image(self, tokens: list[Token], idx: int, options, env) -> str:
    token = tokens[idx]
    src = str(token.attrGet("src") or "")
    if not urlsplit(src).path.lower().endswith(_HTML_SUFFIXES):
        return self.image(tokens, idx, options, env)
    title = escape(self.renderInlineAsText(token.children or [], options, env))
    return (
        f'<iframe src="{escape(src)}" title="{title}"></iframe>'
        f'<small><a href="{escape(src)}">Open the interactive figure on its own</a></small>'
    )


def _markdown() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    md.inline.ruler.before("escape", "math", _math_inline)
    md.block.ruler.before(
        "fence", "math_block", _math_block, {"alt": ["paragraph", "reference", "blockquote"]}
    )
    md.add_render_rule("math", _render_math)
    md.add_render_rule("image", _render_image)
    return md


_md = _markdown()
