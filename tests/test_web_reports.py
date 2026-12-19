"""Tests for the Reports page: list and filters, report view, sanitised rendering, files, boost."""

import re

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.storage import AgentType, CitationType, DeliveryReason, Storage, Usage
from etal.web import report_files
from etal.web.markdown import render_markdown, rewrite_url

HOSTILE = """
<script>alert(1)</script>
<img src="assets/loss.png" onerror="alert(2)">
<a href="javascript:alert(3)" onclick="alert(4)">link</a>
<div hx-post="boost" hx-trigger="load">htmx</div>
<iframe src="https://evil.example/" sandbox="allow-same-origin allow-scripts"></iframe>
<form action="boost" method="post"><button>go</button></form>
<style>body { display: none }</style>
"""

WARMUP = f"""# Warmup helps

## Abstract

Warmup removes the loss spikes, $x_i$ <script>alert(0)</script>

## Results

Costs $3 and $4. Inline $a_b$ and

$$
E = mc^2
$$

| a | b |
|:--|--:|
| 1 | 2 |

![loss](assets/loss.png) ![explorer](assets/explorer.html)
[code](code/train.py) [paper](https://arxiv.org/abs/1) [results](#results)
{HOSTILE}
"""


def store(storage, kind, model, body, citations=(), files=()):
    """Create an agent and store its report; returns the report id."""
    agent = storage.create_agent(
        type=kind, harness="fake", model=model, cost_budget_usd=5.0, time_budget_s=60.0
    )
    report_id = f"{kind}-{agent.id}"
    folder = storage.workspace_dir(agent.id) / report_id
    for path, content in (("report.md", body), *files):
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_text(content)
    title = body.split("\n")[0].removeprefix("# ")
    abstract = body.split("## Abstract\n")[1].split("\n## ")[0].strip()
    storage.store_report(
        folder,
        report_id=report_id,
        type=kind,
        title=title,
        abstract=abstract,
        agent_id=agent.id,
        citations=citations,
    )
    return report_id


@pytest.fixture
def swarm(tmp_path):
    """A client on a data directory with a report, and a second one that reproduces it."""
    with Storage(tmp_path) as storage:
        warmup = store(
            storage,
            AgentType.INDEPENDENT,
            "model-a",
            WARMUP,
            files=(
                ("assets/loss.png", "png"),
                ("assets/explorer.html", "<script>document.title = 'figure'</script>"),
                ("code/train.py", "print('<b>hi</b>')\n"),
            ),
        )
        repro = store(
            storage,
            AgentType.CRITICIZE,
            "model-b",
            "# Reproduction of the spikes\n\n## Abstract\n\nIt holds.\n\n## Results\n\n"
            f"See [the original (reproduces)](../{warmup}/report.md#results).\n",
            citations=[(warmup, CitationType.REPRODUCES)],
        )
        reader = storage.get_report(repro).agent_id
        storage.record_delivery(reader, warmup, DeliveryReason.INITIAL)
        storage.log_usage(reader, Usage(cost_usd=1.5, gpu_mb_seconds=3_686_400))
    with TestClient(create_app(Config(data_dir=tmp_path)), follow_redirects=False) as client:
        client.warmup, client.repro = warmup, repro
        yield client


def titles(html):
    return re.findall(r'<td class="col-title"><a href="[^"]+">([^<]+)</a>', html)


def test_root_redirects_to_the_reports_page(swarm):
    response = swarm.get("/")
    assert response.headers["location"] == "/reports"
    page = swarm.get("/reports")
    assert '<a href="/reports" aria-current="page">Reports</a>' in page.text
    assert "default-src 'self'" in page.headers["content-security-policy"]


def test_list_filters_sorts_and_shows_relationships(swarm):
    page = swarm.get("/reports").text
    assert titles(page) == ["Reproduction of the spikes", "Warmup helps"]
    assert f'href="/reports/{swarm.warmup}#cited-by">1</a>' in page
    assert 'title="reproduces">reproduced <b>1</b>' in page
    assert f'href="/reports/{swarm.repro}#read">1</a>' in page
    assert f'href="/reports/{swarm.warmup}#read-by">1</a>' in page
    assert "$1.50" in page
    assert "Warmup removes the loss spikes" in page

    assert titles(swarm.get("/reports?q=SPIKES+warmup").text) == ["Warmup helps"]
    assert titles(swarm.get("/reports?q=holds").text) == ["Reproduction of the spikes"]
    assert titles(swarm.get("/reports?type=criticize").text) == ["Reproduction of the spikes"]
    assert titles(swarm.get("/reports?model=model-a").text) == ["Warmup helps"]
    assert "No report matches" in swarm.get("/reports?q=nothing").text
    by_title = swarm.get("/reports?sort=title&dir=desc&model=model-a").text
    assert titles(swarm.get("/reports?sort=cited_by").text)[0] == "Warmup helps"
    assert "model=model-a&amp;sort=title&amp;dir=asc" in by_title

    partial = swarm.get("/reports?q=holds", headers={"HX-Target": "report-list"}).text
    assert "<html" not in partial
    assert titles(partial) == ["Reproduction of the spikes"]


def test_report_view_renders_and_rewrites_links(swarm):
    base = f"/reports/{swarm.warmup}"
    page = swarm.get(base).text
    body = page.split('class="prose report-body"')[1].split("</article>")[0]
    assert "<h1" not in body and "Abstract" not in body
    assert '<h2 id="s-results">Results</h2>' in body
    assert "Costs $3 and $4." in body
    assert '<span class="math">a_b</span>' in body
    assert '<div class="math display">E = mc^2</div>' in body
    assert '<td style="text-align:right">2</td>' in body
    assert f'<img src="{base}/raw/assets/loss.png" alt="loss"' in body
    assert f'<iframe src="{base}/raw/assets/explorer.html"' in body
    assert f'<a href="{base}/files/code/train.py"' in body
    assert '<a href="https://arxiv.org/abs/1"' in body
    assert '<a href="#s-results"' in body
    assert f'href="/reports/{swarm.repro}">Reproduction of the spikes</a>' in page
    assert "$0.00" in page

    citing = swarm.get(f"/reports/{swarm.repro}").text
    assert f'<a href="{base}#s-results"' in citing
    assert f'href="{base}">Warmup helps</a>' in citing
    assert "$1.50" in citing and "1.00 GB·h" in citing
    assert swarm.get("/reports/independent-000000").status_code == 404


def test_hostile_markup_is_sanitised_everywhere(swarm):
    view = swarm.get(f"/reports/{swarm.warmup}").text
    rendered = view.split("<article")[1].split("</article>")[0]
    listed = swarm.get("/reports").text.split("<tbody>")[1]
    for html in (rendered, listed):
        assert "alert(" not in html
        for needle in ("<script", "onerror", "onclick", "javascript:", "<form", "<style"):
            assert needle not in html.replace('<form class="boost', "")
        assert "hx-post" not in html.replace('hx-post="/reports/', "")
    assert "evil.example" not in rendered
    assert rendered.count("<iframe") == rendered.count('sandbox="allow-scripts"') == 2
    assert "allow-same-origin" not in rendered


@pytest.mark.parametrize(
    "tag, url, expected",
    [
        ("a", "../compound-1a2b3c/report.md#Key-Results", "/reports/compound-1a2b3c#s-key-results"),
        (
            "a",
            "../compound-1a2b3c/assets/a b.png",
            "/reports/compound-1a2b3c/files/assets/a%20b.png",
        ),
        ("img", "../compound-1a2b3c/assets/fig.png", "/reports/compound-1a2b3c/raw/assets/fig.png"),
        ("a", "report.md", "/reports/own-000000"),
        ("a", "../../etc/passwd", None),
        ("a", "..", None),
        ("a", "/etc/passwd", None),
        ("a", "//evil.example/x", None),
        ("a", "javascript:alert(1)", None),
        ("a", " JaVaScRiPt:alert(1)", None),
        ("a", "data:text/html,x", None),
        ("img", "https://evil.example/pixel.png", None),
        ("iframe", "https://evil.example/", None),
        ("a", "mailto:someone@example.com", "mailto:someone@example.com"),
    ],
)
def test_rewrite_url(tag, url, expected):
    assert rewrite_url("own-000000", tag, url) == expected


def test_math_is_kept_away_from_markdown():
    html = render_markdown("own-000000", r"$a_i * b_i * c$ and \$5, `$x$`, $$\sum_i x_i < 1$$")
    assert '<span class="math">a_i * b_i * c</span>' in html
    assert '<span class="math display">\\sum_i x_i &lt; 1</span>' in html
    assert "$5" in html and "<code>$x$</code>" in html


def test_report_files_are_served_sandboxed_and_only_from_the_report(swarm, tmp_path):
    base = f"/reports/{swarm.warmup}"
    raw = swarm.get(f"{base}/raw/assets/explorer.html")
    assert raw.text.startswith("<script>")
    assert raw.headers["content-security-policy"] == "sandbox allow-scripts"
    assert raw.headers["x-content-type-options"] == "nosniff"

    viewer = swarm.get(f"{base}/files/code/train.py").text
    assert "print(&#39;&lt;b&gt;hi&lt;/b&gt;&#39;)" in viewer
    framed = swarm.get(f"{base}/files/assets/explorer.html").text
    assert f'src="{base}/raw/assets/explorer.html" sandbox="allow-scripts"' in framed
    assert swarm.get(f"{base}/files/code").headers["location"] == f"{base}#files"
    assert 'href="' + base + '/files/code/train.py">train.py</a>' in swarm.get(base).text

    (tmp_path / "reports" / swarm.warmup / "code" / "link").symlink_to(tmp_path / "etal.db")
    for path in (
        "..%2f..%2fetal.db",
        "%2e%2e/%2e%2e/etal.db",
        f"..%2f{swarm.repro}%2freport.md",
        "code/link",
        "%2fetc%2fpasswd",
        "code/missing.py",
        "code",
    ):
        assert swarm.get(f"{base}/raw/{path}").status_code == 404, path
    assert swarm.get(f"{base}/files/..%2f..%2fetal.db").status_code == 404
    assert swarm.get("/reports/..%2f..%2fagents/raw/x").status_code == 404
    storage = swarm.app.state.storage
    for path in ("../../etal.db", "/etc/passwd", "code/link", "code/\0"):
        with pytest.raises(HTTPException):
            report_files.resolve(storage, swarm.warmup, path)


def test_boost_is_stored_and_guarded(swarm):
    url = f"/reports/{swarm.warmup}/boost"
    storage = swarm.app.state.storage
    response = swarm.post(url, data={"boost": "4.0", "compact": "1"})
    assert response.status_code == 200
    assert storage.get_report(swarm.warmup).boost == 4.0
    assert '<option value="4.0" selected>4x</option>' in response.text
    assert '<option value="4.0" selected>4x</option>' in swarm.get("/reports").text
    assert 'value="0.25" checked' in swarm.post(url, data={"boost": "0.25"}).text
    assert "Downgraded" in swarm.get(f"/reports/{swarm.warmup}").text

    assert swarm.post(url, data={"boost": "100"}).status_code == 422
    assert swarm.post(url, data={}).status_code == 422
    assert swarm.post("/reports/independent-000000/boost", data={"boost": "2"}).status_code == 404
    for headers in ({"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert swarm.post(url, data={"boost": "2"}, headers=headers).status_code == 403
    assert storage.get_report(swarm.warmup).boost == 0.25
