"""Tests for the Agents page: the list with its filters and GPU summary, the agent view, the
session log read by offset, raw files and Stop. Agent rows and log files are made by hand."""

import dataclasses
import json
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_harness_session import ScriptHarness

from etal.app import create_app
from etal.config import Config
from etal.harness.claude import ClaudeHarness
from etal.harness.fake import FakeHarness
from etal.orchestrator.loop import session_log
from etal.orchestrator.sessions import CHECKER_MODEL_FILE, MODEL_FILE, log_model
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import (
    DEFAULT_AGENT_TYPES,
    ModelChoice,
    ModelRef,
    current_settings,
    save_settings,
)
from etal.storage import AgentStatus, DeliveryReason, SpecialType, Usage, Verdict
from etal.web import agent_logs
from etal.web.ui import type_class

FIXTURES = Path(__file__).parent / "fixtures" / "claude"
LONG_AGO = "2020-01-01T00:00:00+00:00"


class SleepHarness(ScriptHarness):
    def start_command(self, prompt, model):
        return ["sh", "-c", "echo session s1; exec sleep 30"]


@pytest.fixture
def client(tmp_path):
    """A client on an empty data directory, with the paused orchestrator of the app."""
    app = create_app(
        Config(data_dir=tmp_path, gpus_mb=(16384,)),
        harnesses={"fake": FakeHarness(), "claude": ClaudeHarness(), "sleep": SleepHarness()},
        sandbox_factory=lambda billing: SubprocessSandbox(interrupt_grace=0.05),
    )
    with TestClient(app, follow_redirects=False) as client:
        client.storage = app.state.storage
        client.orchestrator = app.state.orchestrator
        yield client


def spawn(storage, kind="independent", status=AgentStatus.RESEARCHING, **values):
    """An agent row as the orchestrator leaves it once the agent has started."""
    created = {name: values.pop(name) for name in ("harness",) if name in values}
    agent = storage.create_agent(
        type=kind,
        **{"harness": "fake", "model": "mocked", "cost_budget_usd": 5.0, "time_budget_s": 7200.0}
        | created,
    )
    storage.update_agent(agent.id, status=AgentStatus.STARTING)
    return storage.update_agent(agent.id, status=status, **values)


def write_report(storage, agent, title):
    folder = storage.workspace_dir(agent.id) / "report"
    folder.mkdir()
    (folder / "report.md").write_text(f"# {title}\n")
    report = storage.store_report(
        folder,
        report_id=f"{agent.type}-{agent.id}",
        type=agent.type,
        title=title,
        abstract="Abstract.",
        agent_id=agent.id,
    )
    storage.update_agent(agent.id, status=AgentStatus.DONE, report_id=report.id)
    return report.id


def listed(page):
    """The agents of the list, as (status group, agent id) in page order."""
    cell = r'<td class="col-agent"><a class="agent-link" href="/agents/(\w+)"'
    return re.findall(rf'<tr class="agent-row is-(\w+)">\s*{cell}', page)


def test_list_with_filters_and_gpu_summary(client):
    storage, pool = client.storage, client.orchestrator.pool
    assert "No agents yet" in client.get("/agents").text

    assignments = [storage.create_assignment(instruction="m", probability=1) for _ in range(2)]
    done = spawn(storage, cost_budget_usd=None, time_budget_s=None)
    report_id = write_report(storage, done, "Warmup helps")
    failed = spawn(storage, "criticize", AgentStatus.FAILED, failure_reason="crashed <script>")
    active = spawn(
        storage,
        type="compound",
        accepted_direction="Vary the <b>batch</b> size",
    )
    storage.record_received(active.id, [a.id for a in assignments])
    storage.log_usage(active.id, Usage(cost_usd=4.5))
    storage.record_delivery(active.id, report_id, DeliveryReason.INITIAL)
    client.portal.call(pool.acquire, active.id, 4096, 8192)
    waiting = client.portal.start_task_soon(pool.acquire, done.id, 14000, 16384)
    try:
        page = client.get("/agents").text
    finally:
        waiting.cancel()

    assert '<a href="/agents" aria-current="page">Agents</a>' in page
    assert listed(page) == [("active", active.id), ("failed", failed.id), ("done", done.id)]
    assert "<b>1</b> active · <b>1</b> done · <b>1</b> failed" in page
    assert 'chip chip-info chip-live">researching' in page
    assert "was independent" in page
    assert "Vary the &lt;b&gt;batch&lt;/b&gt; size" in page and "<b>batch" not in page
    assert "crashed &lt;script&gt;" in page
    assert "meter meter-near" in page and "<b>$4.50</b> / $5.00" in page
    assert re.search(r"<b>\d+ s</b> / 2 h", page)  # the time meter, in the units of every page
    assert 'title="Cost: $0.00, no limit"><span class="meter-text"><b>$0.00</b></span>' in page
    first, second = (a.id for a in assignments)
    assert (
        f'<a href="/assignments#assignment-{first}">assignment {first}</a>, '
        f'<a href="/assignments#assignment-{second}">assignment {second}</a>'
    ) in page
    assert f'href="/reports/{report_id}">Warmup helps</a>' in page

    assert "<b>4 GB</b> of 16 GB" in page
    assert f'title="Agent {active.id} holds 4 GB"' in page and "<b>4 GB</b> held" in page
    assert "waits for <b>13.7 GB</b>" in page

    assert listed(client.get("/agents?status=failed").text) == [("failed", failed.id)]
    both = client.get("/agents?status=active&type=compound").text
    assert listed(both) == [("active", active.id)] and "1 of 3 agents" in both
    assert "No agent matches" in client.get("/agents?status=done&type=criticize").text
    storage.update_agent(failed.id, settings_revision_id=None)
    save_settings(storage, current_settings(storage)[0])
    storage.update_agent(done.id, settings_revision_id=1)
    under = client.get("/agents?revision=1").text
    assert listed(under) == [("done", done.id)] and 'name="revision" value="1"' in under

    refreshed = client.get("/agents?status=done", headers={"HX-Target": "agent-list"}).text
    assert refreshed.lstrip().startswith(
        '<div id="agent-list" hx-get="/agents?status=done" hx-trigger="every 3s"'
    )
    assert listed(refreshed) == [("done", done.id)]
    assert '<section id="gpu" class="gpu" aria-label="GPU memory" hx-swap-oob="true">' in refreshed

    # A type that is no longer configured keeps its filter and its colour.
    gone = spawn(storage, "deep-dive", AgentStatus.DONE)
    page = client.get("/agents").text
    options = re.findall(r'<option value="([^"]*)"', page)
    assert options == [
        "",
        "independent",
        "compound",
        "criticize",
        "online",
        "deep-dive",
        "overview",
    ]
    assert f'<span class="tag {type_class("deep-dive")}">deep-dive</span>' in page
    assert listed(client.get("/agents?type=deep-dive").text) == [("done", gone.id)]
    assert type_class("overview") == "type-overview"
    assert len({type_class(kind.name) for kind in DEFAULT_AGENT_TYPES}) == len(DEFAULT_AGENT_TYPES)

    # The report view links to its author and to the agents that read it.
    report = client.get(f"/reports/{report_id}").text
    assert f'agent <a href="/agents/{done.id}">' in report
    assert f'agent <a href="/agents/{active.id}">' in report


def test_agent_view_with_proposals_deliveries_and_prompts(client):
    storage = client.storage
    settings = dataclasses.replace(current_settings(storage)[0], goal="Understand warmup.")
    revision = save_settings(storage, settings)
    assignment = storage.create_assignment(instruction="Look <u>here</u>.", probability=0.5)
    reports = [write_report(storage, spawn(storage), f"Report {n}") for n in range(6)]
    agent = spawn(
        storage,
        "criticize",
        settings_revision_id=revision,
        human_message="Check <i>this</i>.",
        accepted_direction="Second idea",
    )
    storage.record_received(agent.id, [assignment.id])
    storage.add_proposals(agent.id, ["First <img src=x> idea", "Second idea", "Third idea"])
    storage.set_proposal_verdict(
        agent.id, 1, Verdict.DUPLICATE, note="Same as <b>that</b>.", closest_report_ids=reports[:1]
    )
    storage.set_proposal_verdict(agent.id, 2, Verdict.ACCEPTED, note="New.")
    for report_id, reason in zip(reports, DeliveryReason, strict=True):
        storage.record_delivery(agent.id, report_id, reason)
    logs = storage.logs_dir(agent.id)
    (logs / "prompt.md").write_text("You are <one> researcher.")
    (logs / "resume.md").write_text("Write it up.")

    url = f"/agents/{agent.id}"
    page = client.get(url).text
    assert (
        f'<header id="agent-facts" class="agent-header" hx-get="{url}" hx-trigger="every 3s"'
        in page
    )
    assert f'<a href="/settings/revisions/{revision}">settings revision {revision}</a>' in page
    assert client.get(f"/settings/revisions/{revision}").status_code == 200
    assert "<dt>Assignment received<button" in page
    assert (
        f'<a href="/assignments#assignment-{assignment.id}">Assignment {assignment.id}</a>: '
        "Look &lt;u&gt;here&lt;/u&gt;."
    ) in page
    assert "Check &lt;i&gt;this&lt;/i&gt;." in page
    assert "Stop agent" not in page  # a hand-made row holds no slot of the orchestrator

    side = page[page.index('<aside id="agent-side"') :]
    assert "First &lt;img src=x&gt; idea" in side and "Same as &lt;b&gt;that&lt;/b&gt;." in side
    verdicts = re.findall(r'<span class="chip[^>]*>(duplicate|accepted|not judged)', side)
    assert verdicts == ["duplicate", "accepted", "not judged"]
    closest = side[side.index("Closest reports") : side.index('id="given"')]
    assert re.findall(r'href="/reports/([\w-]+)"', closest) == reports[:1]
    given = side[side.index('id="given"') :]
    assert re.findall(r'href="/reports/([\w-]+)"', given) == reports
    reasons = re.findall(r'<span class="chip">([^<]+)</span>', given)
    assert reasons == [
        "initial subset",
        "requested through a citation",
        "closest report (fallback)",
        "picked by the human",
        "seed for every agent",
        "requested",
    ]
    assert "Picked by the human: picked for an assignment it received." in given

    assert '<details class="panel" id="document-prompt-md" hx-preserve>' in page
    assert "You are &lt;one&gt; researcher." in page
    assert "Resume message" in page and "Write it up." in page

    refreshed = client.get(url, headers={"HX-Target": "agent-facts"}).text
    assert refreshed.lstrip().startswith('<header id="agent-facts"')
    assert '<aside id="agent-side" class="side agent-side" hx-swap-oob="true">' in refreshed
    assert '<section id="agent-documents" class="documents" hx-swap-oob="true">' in refreshed

    storage.update_agent(agent.id, status=AgentStatus.FAILED, finished_at=LONG_AGO)
    ended = client.get(url).text
    assert '<header id="agent-facts" class="agent-header">' in ended  # refreshes no more
    assert "<b>Failed:</b> no reason was recorded." in ended
    assert client.get("/agents/nobody").status_code == 404


def test_log_is_followed_by_offset(client):
    storage = client.storage
    agent = spawn(storage)
    log = session_log(storage, agent.id)
    url = f"/agents/{agent.id}/log/session"

    def follows_from(page):
        [offset] = re.findall(rf'hx-get="{url}\?offset=(\d+)" hx-trigger="every 2s"', page)
        return int(offset)

    assert follows_from(client.get(url).text) == 0  # nothing logged yet
    start = (
        json.dumps({"type": "session", "session_id": "fake-1"}) + "\n<script>alert(1)</script>\n"
    )
    log.write_text(start + '{"type": "usage", "input_')
    page = client.get(f"{url}?offset=0").text
    assert "Session started" in page and "fake-1" in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script" not in page
    assert "usage" not in page  # the line that is still being written waits
    offset = follows_from(page)
    assert offset == len(start)
    assert client.get(f"{url}?offset={offset}").status_code == 204

    with log.open("a") as file:
        file.write('tokens": 1000, "output_tokens": 20, "cost_usd": 0.5}\n')
        file.write('{"type": "result", "ok": false, "text": "gave <up>')
    page = client.get(f"{url}?offset={offset}").text
    assert "$0.5000 · 1.0k input · 20 output" in page and "gave" not in page

    # Once the agent has ended, the unterminated last line counts and nothing asks for more.
    storage.update_agent(agent.id, status=AgentStatus.FAILED, finished_at=LONG_AGO)
    page = client.get(f"{url}?offset={follows_from(page)}").text
    assert "gave &lt;up&gt;" in page and "hx-get" not in page

    raw = client.get(f"/agents/{agent.id}/raw/session.log")
    assert raw.text == log.read_text()
    assert raw.headers["content-type"] == "text/plain; charset=utf-8"
    assert raw.headers["x-content-type-options"] == "nosniff"
    assert client.get(f"/agents/{agent.id}/raw/resume.md").status_code == 404
    assert client.get(f"/agents/{agent.id}/raw/etal.db").status_code == 404


def test_long_log_opens_at_its_tail_and_loads_earlier_parts(client, monkeypatch):
    monkeypatch.setattr(agent_logs, "TAIL_BYTES", 40)
    storage = client.storage
    # No adapter knows this harness, so its lines are shown as they are.
    agent = spawn(storage, status=AgentStatus.FAILED, finished_at=LONG_AGO, harness="other")
    session_log(storage, agent.id).write_text(
        "".join(f"line {number:02} of the log\n" for number in range(10))
    )
    url = f"/agents/{agent.id}/log/session"

    def shown(page):
        return re.findall(r'<span class="t-text">line (\d+)', page)

    tail = client.get(url).text
    assert shown(tail) == ["07", "08", "09"]
    assert f'hx-get="{url}?before=133"' in tail and "log-next" not in tail
    earlier = client.get(f"{url}?before=133").text
    assert shown(earlier) == ["04", "05", "06"] and f'hx-get="{url}?before=76"' in earlier
    first = client.get(f"{url}?before=19").text
    assert shown(first) == ["00"] and "hx-get" not in first


def test_reading_forward_takes_whole_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_logs, "MAX_BYTES", 4)
    path = tmp_path / "log"
    path.write_bytes("first line\nsecond \u2028 line\nthird".encode())
    chunk = agent_logs.read(path, offset=0)
    assert (chunk.lines, chunk.start, chunk.end) == (["first line"], 0, 11)
    chunk = agent_logs.read(path, offset=11)
    assert chunk.lines == ["second \u2028 line"]
    assert agent_logs.read(path, offset=chunk.end).lines == []
    assert agent_logs.read(path, offset=chunk.end, final=True).lines == ["third"]
    assert agent_logs.read(tmp_path / "missing") == agent_logs.Chunk([], 0, 0, 0)


def test_logs_are_translated_by_their_harness(client):
    storage = client.storage
    agent = spawn(storage, status=AgentStatus.FAILED, finished_at=LONG_AGO, harness="claude")
    session_log(storage, agent.id).write_text((FIXTURES / "sub_agent.jsonl").read_text())
    (storage.logs_dir(agent.id) / "checker.log").write_text(
        '{"type": "result", "ok": true, "text": "accepted direction: 1"}\n'
    )

    page = client.get(f"/agents/{agent.id}/log/session").text
    assert (
        '<span class="t-label">Write</span> <span class="t-text">/workspace/hello.txt</span>'
        in page
    )
    assert '<div class="t t-tool t-sub">' in page
    assert '<span class="t-who">sub-agent · Create hello.txt file</span>' in page
    assert 'title="2026-12-19T21:27:45.734Z">21:27:45</span>' in page

    # The checker ran on the harness of the settings, which is the fake one.
    checker = client.get(f"/agents/{agent.id}/log/checker").text
    assert (
        '<span class="t-label">Finished</span> <span class="t-text">accepted direction: 1'
        in checker
    )
    assert "Duplicate checker's session log" in client.get(f"/agents/{agent.id}").text
    assert "Denied network hosts" not in client.get(f"/agents/{agent.id}").text

    writer = spawn(storage, SpecialType.OVERVIEW, status=AgentStatus.FAILED, finished_at=LONG_AGO)
    (storage.logs_dir(writer.id) / "denied-hosts.log").write_text("evil.com\npypi.io\nevil.com\n")
    page = client.get(f"/agents/{writer.id}").text
    assert "Duplicate checker's session log" not in page
    assert '<code>evil.com</code> <span class="dim">2' in page


def test_agent_model_settings_and_checker_harness_at_launch(client):
    storage = client.storage
    revision = save_settings(storage, current_settings(storage)[0])
    agent = storage.create_agent(
        type="independent",
        harness="codex",
        model="gpt-6-luna",
        settings_revision_id=revision,
        cost_budget_usd=None,
        time_budget_s=None,
    )
    logs = storage.logs_dir(agent.id)
    url = f"/agents/{agent.id}"
    model = ModelChoice(agent.harness, agent.model, effort="high")
    log_model(logs / MODEL_FILE, model)
    (logs / "checker.log").write_text((FIXTURES / "sub_agent.jsonl").read_text())
    checker = ModelRef(
        "claude",
        "claude-sonnet-5-5",
        effort="medium",
        subagent_model="claude-<custom>",
        subagent_effort="low",
    )
    record = logs / CHECKER_MODEL_FILE
    log_model(record, checker)
    page = client.get(url, headers={"HX-Target": "agent-facts"}).text
    assert "high effort<button" in page and 'id="tip-agent-subagents"' not in page
    assert "claude-sonnet-5-5" in page and "medium effort" in page
    assert 'id="tip-checker-subagents"' in page
    assert "claude-&lt;custom&gt; · low effort" in page
    assert '<span class="t-label">Write</span>' in client.get(f"{url}/log/checker").text

    record.write_text("{")
    (logs / MODEL_FILE).write_text(json.dumps(dataclasses.asdict(model) | {"effort": []}))
    page = client.get(url).text
    assert "tip-agent-effort" not in page and "tip-checker-model" not in page


def test_stop(client):
    storage, orchestrator = client.storage, client.orchestrator

    def configure(**changes):
        settings = dataclasses.replace(current_settings(storage)[0], **changes)
        client.portal.call(save_settings, storage, settings)
        client.portal.call(orchestrator.wake)

    configure(running=True, concurrency=1, models=(ModelChoice("sleep", "any"),))
    deadline = time.monotonic() + 10
    while not (ids := orchestrator.active_agent_ids) or not session_log(storage, ids[0]).exists():
        assert time.monotonic() < deadline
        time.sleep(0.005)
    configure(running=False)
    [agent_id] = ids

    page = client.get(f"/agents/{agent_id}").text
    assert f'hx-post="/agents/{agent_id}/stop"' in page and 'hx-confirm="Stop agent' in page
    response = client.post(f"/agents/{agent_id}/stop", headers={"HX-Request": "true"})
    assert (response.status_code, response.headers["hx-refresh"]) == (204, "true")
    agent = storage.get_agent(agent_id)
    assert (agent.status, agent.failure_reason) == (AgentStatus.FAILED, "stopped by the human")
    assert orchestrator.active_agent_ids == []

    page = client.get(f"/agents/{agent_id}").text
    assert "<b>Failed:</b> stopped by the human" in page and "/stop" not in page
    assert client.post(f"/agents/{agent_id}/stop").status_code == 303  # ended: nothing to stop
    assert client.post("/agents/nobody/stop").status_code == 404


def test_no_gpu_summary_on_a_node_without_a_gpu(tmp_path):
    with TestClient(create_app(Config(data_dir=tmp_path))) as client:
        assert 'id="gpu"' not in client.get("/agents").text
