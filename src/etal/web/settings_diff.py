"""What a settings revision says and how it differs from another: values, changes, line diffs."""

import dataclasses
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from etal.settings import Settings
from etal.web.settings_form import GROUPS, Leaf

STATE = "Swarm"
STATE_HINT = "Whether the swarm spawned agents (running) or not (paused) under these settings."
CONTEXT_LINES = 2
_WORDS = re.compile(r"\s+|\w+|[^\w\s]")


@dataclass(frozen=True)
class Change:
    """A displayed value that differs between two revisions; `kind` is state, value or text."""

    label: str
    old: str
    new: str
    kind: str


@dataclass(frozen=True)
class DiffLine:
    """A line of a text diff: `same`, `add`, `del`, or `skip` for left-out unchanged lines.

    `parts` are the line's pieces, each flagged if it is what changed within the line.
    """

    kind: str
    parts: tuple[tuple[str, bool], ...]


def grouped_leaves(settings: Settings) -> list[tuple[str, list[Leaf]]]:
    """Every displayed value of the settings under its group title, the swarm state first.
    The first value of each setting carries the setting's tooltip text."""
    groups = []
    for group in GROUPS:
        leaves = []
        for field in group.fields:
            first, *rest = field.leaves(getattr(settings, field.name))
            leaves += [dataclasses.replace(first, hint=field.hint), *rest]
        groups.append((group.title, leaves))
    state = "running" if settings.running else "paused"
    groups[0][1].insert(0, Leaf(STATE, state, hint=STATE_HINT))
    return groups


def changes(old: Settings, new: Settings) -> list[Change]:
    """The displayed values in which `new` differs from `old`, in form order, then those only
    `old` has (eg. of a deleted agent type). A missing value is "none", a missing text empty."""
    before = {leaf.label: leaf for _, leaves in grouped_leaves(old) for leaf in leaves}
    after = {leaf.label: leaf for _, leaves in grouped_leaves(new) for leaf in leaves}
    found = []
    for label in after | before:
        leaf = after.get(label) or before[label]
        missing = "" if leaf.long else "none"
        was = before[label].text if label in before else missing
        now = after[label].text if label in after else missing
        if now != was:
            kind = "state" if label == STATE else ("text" if leaf.long else "value")
            found.append(Change(label, was, now, kind))
    return found


def line_diff(old: str, new: str) -> list[DiffLine]:
    """A line diff of two texts with little context; replaced lines mark the changed words."""
    a, b = old.splitlines(), new.splitlines()
    lines: list[DiffLine] = []
    opcodes = SequenceMatcher(None, a, b, autojunk=False).get_opcodes()
    for position, (tag, i1, i2, j1, j2) in enumerate(opcodes):
        if tag == "equal":
            head = 0 if position == 0 else CONTEXT_LINES
            tail = 0 if position == len(opcodes) - 1 else CONTEXT_LINES
            same = [DiffLine("same", ((line, False),)) for line in a[i1:i2]]
            if len(same) > head + tail + 1:
                skipped = len(same) - head - tail
                skip = DiffLine("skip", ((f"{skipped} unchanged lines", False),))
                same = [*same[:head], skip, *same[len(same) - tail :]]
            lines += same
        elif tag == "replace" and i2 - i1 == j2 - j1:
            pairs = [_word_diff(x, y) for x, y in zip(a[i1:i2], b[j1:j2], strict=True)]
            lines += [DiffLine("del", removed) for removed, _ in pairs]
            lines += [DiffLine("add", added) for _, added in pairs]
        else:
            lines += [DiffLine("del", ((line, False),)) for line in a[i1:i2]]
            lines += [DiffLine("add", ((line, False),)) for line in b[j1:j2]]
    return lines


def _word_diff(old: str, new: str) -> tuple[tuple, tuple]:
    """The pieces of a replaced line and of its replacement, changed words flagged.

    Lines with little in common are left unflagged, as flagging most of a line says nothing.
    """
    a, b = _WORDS.findall(old), _WORDS.findall(new)
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    if matcher.ratio() < 0.5:
        return ((old, False),), ((new, False),)
    removed, added = [], []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if i2 > i1:
            removed.append(("".join(a[i1:i2]), tag != "equal"))
        if j2 > j1:
            added.append(("".join(b[j1:j2]), tag != "equal"))
    return tuple(removed), tuple(added)
