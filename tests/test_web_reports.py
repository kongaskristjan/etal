"""Tests for the Reports page: list and filters, report view, sanitised rendering, files, boost,
adding a seed report and asking for an overview."""

import dataclasses
import re
import subprocess
import sys
from html import unescape
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.settings import ModelRef, current_settings, save_settings
from etal.storage import AgentStatus, CitationType, DeliveryReason, SpecialType, Storage, Usage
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
            "independent",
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
            "criticize",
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
    cited_by = page.split(f'id="pop-cited-by-{swarm.warmup}"')[1].split("</div>")[0]
    assert f'<a href="/reports/{swarm.repro}">Reproduction of the spikes</a>' in cited_by
    assert 'title="reproduces">reproduces</span>' in cited_by
    assert f'id="pop-cites-{swarm.repro}"' in page
    assert f'id="pop-cites-{swarm.warmup}"' not in page, "no popover for a zero"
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
    response = swarm.post(url, data={"boost": "1000", "compact": "1"})
    assert response.status_code == 200
    assert storage.get_report(swarm.warmup).boost == 1000
    assert 'class="boost boost-up compact"' in response.text
    assert 'value="1000"' in response.text and '"step": "0"' in response.text
    assert 'value="1000"' in swarm.get("/reports").text

    cycle = {
        "0.1": ("down", "0.25"),
        "0.25": ("down", "1"),
        "1": ("neutral", "4"),
        "-0": ("off", "0.25"),
    }
    for typed, (state, step) in cycle.items():
        html = swarm.post(url, data={"boost": typed}).text
        assert f'class="boost boost-{state}"' in html and f'"step": "{step}"' in html, typed
    assert "Hidden" in swarm.get(f"/reports/{swarm.warmup}").text
    swarm.post(url, data={"boost": "7.5", "step": "4"})
    assert storage.get_report(swarm.warmup).boost == 4.0

    for bad in ("-1", "abc", "", "nan", "inf"):
        response = swarm.post(url, data={"boost": bad})
        assert response.status_code == 422 and "Enter 0 or more. Kept 4x." in response.text, bad
        assert 'value="4" aria-invalid="true"' in response.text
    assert swarm.post("/reports/independent-000000/boost", data={"boost": "2"}).status_code == 404
    for headers in ({"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"}):
        assert swarm.post(url, data={"boost": "2"}, headers=headers).status_code == 403
    assert storage.get_report(swarm.warmup).boost == 4.0


def test_seed_is_added_from_a_folder_once_its_problems_are_fixed(swarm, tmp_path):
    storage = swarm.app.state.storage
    folder = tmp_path / "my baseline"
    (folder / "code").mkdir(parents=True)
    (folder / "code" / "train.py").write_text("print('fast')\n")
    report = "# Fast baseline\n\n## Abstract\n\nA fast loop.\n\n![curve](assets/curve.svg)\n"
    (folder / "report.md").write_text(f"{report}See [the spikes](../{swarm.warmup}/report.md).\n")
    assert "<code>report.md</code>" in swarm.get("/reports/seed").text

    form = {"path": str(folder), "give_to_all": "1"}
    refused = swarm.post("/reports/seed", data=form)
    assert refused.status_code == 422 and f'value="{folder}"' in refused.text
    assert "assets/curve.svg" in refused.text and "without a citation type" in refused.text
    assert "Enter the path" in swarm.post("/reports/seed", data={"path": " "}).text
    for missing in ("/no/such", f"/{'a' * 300}"):
        assert "There is no folder" in swarm.post("/reports/seed", data={"path": missing}).text
    assert "unknown user" in swarm.post("/reports/seed", data={"path": "~no-such-user/x"}).text
    (tmp_path / "locked").mkdir(mode=0)
    locked = swarm.post("/reports/seed", data={"path": str(tmp_path / "locked")})
    assert locked.status_code == 422 and "cannot be read" in locked.text
    assert len(storage.list_reports()) == 2

    (folder / "assets").mkdir()
    (folder / "assets" / "curve.svg").write_text("<svg/>")
    (folder / "report.md").write_text(
        f"{report}[the spikes (reuses)](../{swarm.warmup}/report.md)\n"
    )
    added = swarm.post("/reports/seed", data=form)
    seed = storage.list_reports()[-1]
    assert added.headers["location"] == f"/reports/{seed.id}?added=1"
    assert re.fullmatch("seed-[0-9a-f]{6}", seed.id)
    assert (seed.title, seed.agent_id, seed.give_to_all) == ("Fast baseline", None, True)
    assert (storage.report_dir(seed.id) / "code" / "train.py").is_file()
    assert [c.target_id for c in storage.citations_from(seed.id)] == [swarm.warmup]

    view = swarm.get(added.headers["location"]).text
    assert "Your seed report is stored" in view and "written by the human" in view
    assert f'<img src="/reports/{seed.id}/raw/assets/curve.svg"' in view
    assert 'name="on" value="1" checked' in view and f"/reports/{seed.id}/boost" not in view
    listed = swarm.get("/reports?type=seed").text
    assert titles(listed) == ["Fast baseline"] and "every agent</span>" in listed

    switch = f"/reports/{seed.id}/give-to-all"
    off = swarm.post(switch, data={}, headers={"HX-Request": "true"})
    assert 'name="on" value="1">' in off.text and f"/reports/{seed.id}/boost" in off.text
    assert not storage.get_report(seed.id).give_to_all
    assert swarm.post(switch, data={"on": "1"}).headers["location"] == f"/reports/{seed.id}"
    assert storage.get_report(seed.id).give_to_all
    assert swarm.post(f"/reports/{swarm.warmup}/give-to-all", data={"on": "1"}).status_code == 422


def test_seed_folder_upload_preserves_files_and_citations(swarm):
    storage = swarm.app.state.storage
    content = (
        "# Uploaded baseline\n\n## Abstract\n\nA baseline.\n\n"
        "![curve](assets/plots/plot.svg)\n[code](code/train.py)\n"
        f"[warmup (builds upon)](../{swarm.warmup}/report.md)\n"
    )
    files = [
        ("files", ("my folder/report.md", content.encode(), "text/markdown")),
        ("files", ("my folder/assets/plots/plot.svg", b"<svg/>", "image/svg+xml")),
        ("files", ("my folder/code/train.py", b"print('fast')", "text/plain")),
    ]
    response = swarm.post("/reports/seed/upload", files=files, data={"source": "upload"})
    assert response.status_code == 303
    seed = storage.list_reports()[-1]
    assert response.headers["location"] == f"/reports/{seed.id}?added=1"
    assert (seed.title, seed.agent_id, seed.give_to_all) == ("Uploaded baseline", None, False)
    assert (storage.report_dir(seed.id) / "code/train.py").read_bytes() == b"print('fast')"
    assert not (storage.report_dir(seed.id) / "my folder").exists()
    assert [citation.target_id for citation in storage.citations_from(seed.id)] == [swarm.warmup]
    view = swarm.get(response.headers["location"]).text
    assert f'<img src="/reports/{seed.id}/raw/assets/plots/plot.svg"' in view
    assert swarm.get(f"/reports/{seed.id}/raw/code/train.py").content == b"print('fast')"
    response = swarm.post("/reports/seed/upload", files=files, data={"give_to_all": "1"})
    assert response.status_code == 303 and storage.list_reports()[-1].give_to_all


@pytest.mark.parametrize(
    ("extra", "problem"),
    [
        ("../escaped.txt", "invalid relative file path"),
        ("baseline/../escaped.txt", "invalid relative file path"),
        ("/baseline/absolute.txt", "invalid relative file path"),
        ("C:/baseline/absolute.txt", "invalid relative file path"),
        ("other/data.txt", "single report folder"),
        ("baseline/report.md", "duplicate file paths"),
        ("baseline/.etal/home/logins", "contains .etal"),
    ],
)
def test_seed_folder_upload_rejects_bad_paths(swarm, extra, problem):
    files = [
        ("files", ("baseline/report.md", b"# Title\n\n## Abstract\n\nHello.")),
        ("files", (extra, b"other")),
    ]
    response = swarm.post("/reports/seed/upload", files=files)
    assert response.status_code == 422 and problem in response.text
    assert len(swarm.app.state.storage.list_reports()) == 2


def test_seed_upload_validates_report_and_size_limits(swarm):
    storage = swarm.app.state.storage
    settings = current_settings(storage)[0]
    save_settings(storage, dataclasses.replace(settings, max_report_mb=1))
    valid = b"# Title\n\n## Abstract\n\nHello."
    for files, problem in (
        ([], "Choose a folder"),
        ([("baseline/code/main.py", b"x")], "no report.md"),
        ([("baseline/report.md", b"Invalid")], "must start with the title"),
        ([("baseline/report.md", valid), ("baseline/assets/plot.svg", b"<svg/>")], "is not shown"),
        ([("baseline/report.md", valid), ("baseline/code/a", b"x" * 2**20)], "size limit"),
        ([("baseline/report.md", valid), ("baseline/code/a", b"x" * 10 * 2**20)], "too large"),
    ):
        response = swarm.post(
            "/reports/seed/upload",
            files=[("files", file) for file in files],
        )
        assert response.status_code == 422 and problem in response.text
        assert len(storage.list_reports()) == 2


def test_seed_server_path_cannot_copy_swarm_data(swarm, tmp_path):
    storage = swarm.app.state.storage
    for folder in (storage.data_dir, storage.report_dir(swarm.warmup), storage.data_dir.parent):
        response = swarm.post("/reports/seed", data={"path": str(folder)})
        assert response.status_code == 422 and "outside the swarm" in response.text
    folder = tmp_path / "project"
    (folder / ".etal").mkdir(parents=True)
    (folder / "report.md").write_text("# Title\n\n## Abstract\n\nHello.")
    response = swarm.post("/reports/seed", data={"path": str(folder)})
    assert response.status_code == 422 and "contains .etal" in response.text
    assert len(storage.list_reports()) == 2


def test_seed_example_download_matches_preview_and_imports(swarm, tmp_path):
    preview = swarm.get("/reports/seed").text
    response = swarm.get("/reports/seed/example.zip")
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip"
    assert 'filename="seed-baseline.zip"' in response.headers["content-disposition"]
    with ZipFile(BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            "seed-baseline/report.md",
            "seed-baseline/code/search.py",
            "seed-baseline/assets/comparisons.svg",
        }
        archive.extractall(tmp_path)
    folder = tmp_path / "seed-baseline"
    source = (folder / "report.md").read_text()
    displayed = re.search(r'<pre id="seed-markdown"[^>]*>(.*?)</pre>', preview, re.S)[1]
    assert unescape(displayed) == source
    figure = folder / "assets/comparisons.svg"
    original = figure.read_text()
    run = subprocess.run(
        [sys.executable, "code/search.py"], cwd=folder, check=True, capture_output=True, text=True
    )
    assert "40 items: 40 comparisons" in run.stdout and figure.read_text() == original

    added = swarm.post("/reports/seed", data={"path": str(folder)})
    assert added.status_code == 303
    seed = swarm.app.state.storage.list_reports()[-1]
    assert seed.title == "Linear search baseline" and not seed.give_to_all
    view = swarm.get(added.headers["location"]).text
    assert f"/reports/{seed.id}/raw/assets/comparisons.svg" in view
    assert f"/reports/{seed.id}/files/code/search.py" in view


def test_overviews_are_asked_for_and_easy_to_find(swarm, monkeypatch):
    storage = swarm.app.state.storage
    orchestrator = swarm.app.state.orchestrator
    assert "Latest overview" not in swarm.get("/reports").text
    assert "No overview has been asked for yet" in swarm.get("/reports/overview").text

    settings = current_settings(storage)[0]
    save_settings(storage, dataclasses.replace(settings, overview_model=ModelRef("nope", "x")))
    refused = swarm.post("/reports/overview", data={"message": "Mind the seeds."})
    assert refused.status_code == 422 and "harness `nope`" in refused.text
    assert "Mind the seeds.</textarea>" in refused.text

    asked = []
    launch = lambda message: asked.append(message) or SimpleNamespace(id="abc123")  # noqa: E731
    monkeypatch.setattr(orchestrator, "launch_overview", launch)
    launched = swarm.post("/reports/overview", data={"message": " Mind the seeds.\r\n"})
    assert launched.headers["location"] == "/reports/overview?launched=abc123"
    assert asked == ["Mind the seeds."]

    overview = store(
        storage,
        SpecialType.OVERVIEW,
        "model-o",
        "# Where we stand\n\n## Abstract\n\nIt holds.\n\n"
        f"[warmup (relates)](../{swarm.warmup}/report.md)",
        citations=[(swarm.warmup, CitationType.RELATES)],
    )
    writer = storage.get_report(overview).agent_id
    storage.update_agent(writer, status=AgentStatus.DONE, human_message="Mind the seeds.")
    failed = storage.create_agent(
        type=SpecialType.OVERVIEW, harness="fake", model="o", cost_budget_usd=1, time_budget_s=1
    )
    storage.update_agent(failed.id, status=AgentStatus.FAILED, failure_reason="It crashed.")
    launched_row = storage.create_agent(
        type=SpecialType.OVERVIEW, harness="fake", model="o", cost_budget_usd=1, time_budget_s=1
    )

    assert 'hx-get="/reports/actions"' in swarm.get("/reports").text, "polls while in progress"
    storage.update_agent(launched_row.id, status=AgentStatus.DONE)
    listed = swarm.get("/reports").text
    assert f'<a class="latest-overview" href="/reports/{overview}"' in listed
    assert 'hx-get="/reports/actions"' not in listed
    swapped = swarm.get("/reports?q=stand", headers={"HX-Target": "report-list"}).text
    assert '<p id="list-actions" class="list-actions" hx-swap-oob="true">' in swapped
    assert f'href="/reports/{overview}"' in swarm.get("/reports/actions").text
    assert f'action="/reports/{overview}/boost"' not in listed
    assert f'href="/reports/{swarm.warmup}#cited-by">1</a>' in listed, "overviews do not count"
    cited_by = listed.split(f'id="pop-cited-by-{swarm.warmup}"')[1].split("</div>")[0]
    assert swarm.repro in cited_by and overview not in cited_by
    assert f'id="pop-cites-{overview}"' in listed
    assert titles(swarm.get("/reports?type=overview").text) == ["Where we stand"]
    view = swarm.get(f"/reports/{overview}").text
    assert "Agents are never given it" in view and "Assign agents" not in view
    runs = swarm.get("/reports/overview?launched=abc123").text
    assert 'Overview agent <a href="/agents/abc123"><code>abc123</code></a> was started' in runs
    assert f'href="/reports/{overview}">Where we stand</a>' in runs and "It crashed." in runs
    assert "hx-trigger" not in swarm.get("/reports/overview/runs").text
    assert f'value="{overview}"' not in swarm.get("/assignments").text
