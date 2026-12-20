"""Tests for report folder validation and citations.json maintenance."""

import json
import os

import pytest

from etal.reports.ingest import Citation, validate_report, write_citations

PRIOR = "compound-1a2b3c"
OWN = "criticize-4d5e6f"
HEADER = "# Learning rate warmup\n\n## Abstract\n\nWarmup helps.\nA lot.\n\n## Results\n\n"
LIMIT = 10_000


@pytest.fixture
def roots(tmp_path):
    """An accepted prior report in the reports root and an empty submission workspace."""
    reports_root = tmp_path / "data" / "reports"
    prior = reports_root / PRIOR
    (prior / "assets").mkdir(parents=True)
    (prior / "report.md").write_text("# Prior\n\n## Abstract\n\nPrior.\n")
    (prior / "assets" / "fig.png").write_bytes(b"png")
    folder = tmp_path / "workspace" / "reports" / OWN
    (folder / "assets").mkdir(parents=True)
    (folder / "code").mkdir()
    (folder / "assets" / "results.json").write_text("{}")
    (folder / "code" / "train.py").write_text("print()\n")
    return reports_root, folder


def add_figures(folder):
    (folder / "assets" / "loss.png").write_bytes(b"png")
    (folder / "assets" / "loss.html").write_text("<html></html>")


def check(roots, body, header=HEADER):
    reports_root, folder = roots
    (folder / "report.md").write_text(header + body)
    return validate_report(folder, reports_root, LIMIT)


def test_valid_report(roots):
    add_figures(roots[1])
    result = check(
        roots,
        f"Agrees with [the prior (builds upon)](../{PRIOR}/report.md#results) and\n"
        f"[its figure (Reproduces)](../{PRIOR}/assets/fig.png), again "
        f"[here (builds upon)](../{PRIOR}/report.md).\n\n"
        f"![loss](assets/loss.png) ![interactive](assets/loss.html)\n"
        f"![theirs](../{PRIOR}/assets/fig.png)\n"
        f"[code](code/train.py) [self](../{OWN}/code/train.py) [top](#results) "
        "[paper](https://arxiv.org/abs/1706.03762)\n\n"
        "```\n[not a link](/etc/passwd)\n```\n\n"
        "    [indented code](../missing-000000/report.md)\n\n"
        "`[inline code](../missing-000000/report.md)`\n",
    )
    assert result.problems == []
    assert result.ok
    assert result.title == "Learning rate warmup"
    assert result.abstract == "Warmup helps.\nA lot."
    assert result.citations == [Citation(PRIOR, "builds upon"), Citation(PRIOR, "reproduces")]


@pytest.mark.parametrize(
    ("header", "problem"),
    [
        ("Intro\n\n# Title\n\n## Abstract\n\nText.\n\n", "must start with the title"),
        ("#\n\n## Abstract\n\nText.\n\n", "heading at the top of report.md is empty"),
        ("# Title\n\n## Abstract\n\nText.\n\n# Second\n\n", "2 level-1 headings"),
        ("# Title\n\n## Summary\n\nText.\n\n", "no `## Abstract` section"),
        ("# Title\n\n## Abstract\n\n## Results\n\n", "`## Abstract` section is empty"),
    ],
)
def test_structure_problems(roots, header, problem):
    result = check(roots, "", header)
    assert len(result.problems) == 1
    assert problem in result.problems[0]


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (f"[prior](../{PRIOR}/report.md)", "without a citation type"),
        (f"[prior (agrees)](../{PRIOR}/report.md)", "unknown type `(agrees)`"),
        ("[x (relates)](../compound-999999/report.md)", "`compound-999999`, which does not exist"),
        (f"[x (relates)](../{'a' * 300}/report.md)", "which does not exist"),
        (f"[x (relates)](../{PRIOR.upper()}/report.md)", "which does not exist"),
        (f"![long](assets/{'a' * 300}.png)", "not an existing file"),
        (f"[x (relates)](../{PRIOR}/missing.md)", "not an existing file"),
        ("![missing](assets/nope.png)", "not an existing file"),
        ("![dir](assets)", "not an existing file"),
        ("[escape](../../../secrets.txt)", "points outside the report folders"),
        ("[root](..)", "points outside the report folders"),
        ("[abs](/etc/passwd)", "absolute path"),
        ("![remote](https://example.com/a.png)", "is external"),
        ("[ftp](ftp://example.com/a)", "is not allowed"),
        ("[empty]()", "is empty"),
    ],
)
def test_link_problems(roots, body, problem):
    result = check(roots, f"Text.\n\n{body}\n")
    assert len(result.problems) == 1, result.problems
    assert result.problems[0].startswith("report.md line 12: ")
    assert problem in result.problems[0]


def test_problem_line_numbers(roots):
    result = check(roots, "First line\n![a](assets/a.png) and\n![b](assets/b.png)\n")
    assert [p[:17] for p in result.problems] == ["report.md line 11", "report.md line 12"]


def test_figures_must_be_shown(roots):
    add_figures(roots[1])
    result = check(roots, f"[the plot](../{OWN}/assets/loss.html)\n")
    assert result.problems == [
        "`assets/loss.png` is not shown in report.md. Show it next to the text it supports, "
        "eg. `![what to see in it](assets/loss.png)`, or delete it."
    ]


def test_missing_report_md(roots):
    reports_root, folder = roots
    result = validate_report(folder, reports_root, LIMIT)
    assert result.problems == [f"`{OWN}/report.md` is missing; write the report there."]


def test_size_limit_and_symlinks(roots):
    reports_root, folder = roots
    (folder / "report.md").write_text(HEADER)
    (folder / "assets" / "big.bin").write_bytes(b"0" * LIMIT)
    os.symlink("/etc/passwd", folder / "code" / "link")
    problems = validate_report(folder, reports_root, LIMIT).problems
    assert len(problems) == 2
    assert "`code/link` is a symlink" in problems[0]
    assert "over the limit of 10000 bytes" in problems[1]
    assert "`assets/big.bin` (10000 bytes)" in problems[1]


def test_unreadable_files_are_problems(roots):
    reports_root, folder = roots
    (folder / "report.md").write_text(HEADER)
    (folder / "code").chmod(0)
    (folder / "assets" / "results.json").chmod(0)
    try:
        problems = validate_report(folder, reports_root, LIMIT).problems
        (folder / "report.md").chmod(0)
        unreadable_md = validate_report(folder, reports_root, LIMIT).problems
    finally:
        (folder / "code").chmod(0o755)
    assert sorted(problems) == [
        "`assets/results.json` cannot be read; make it readable (`chmod -R u+rwX`).",
        "`code` cannot be read; make it readable (`chmod -R u+rwX`).",
    ]
    assert "`report.md` cannot be read; make it readable (`chmod -R u+rwX`)." in unreadable_md


def test_write_citations_both_directions(roots):
    reports_root, _ = roots
    other = reports_root / "independent-777777"
    other.mkdir()
    (other / "citations.json").write_text(
        json.dumps({"cites": [], "cited_by": [{"report": "compound-000000", "type": "relates"}]})
    )
    (reports_root / OWN).mkdir()
    (reports_root / OWN / "citations.json").write_text(
        '{"cited_by": [{"report": "x", "type": "y"}]}'
    )
    citations = [
        Citation(PRIOR, "reproduces"),
        Citation(PRIOR, "builds upon"),
        Citation("independent-777777", "contradicts"),
    ]
    write_citations(reports_root, OWN, citations)
    write_citations(reports_root, OWN, citations)

    def load(report_id):
        return json.loads((reports_root / report_id / "citations.json").read_text())

    assert load(OWN) == {
        "cites": [
            {"report": PRIOR, "type": "builds upon"},
            {"report": PRIOR, "type": "reproduces"},
            {"report": "independent-777777", "type": "contradicts"},
        ],
        "cited_by": [],
    }
    assert load(PRIOR) == {
        "cites": [],
        "cited_by": [
            {"report": OWN, "type": "builds upon"},
            {"report": OWN, "type": "reproduces"},
        ],
    }
    assert load("independent-777777")["cited_by"] == [
        {"report": "compound-000000", "type": "relates"},
        {"report": OWN, "type": "contradicts"},
    ]
