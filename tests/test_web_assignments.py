"""Tests for the Assignments page: creating, preselected reports, validation, the list with its
changes and stops, and the switch for several assignments per agent."""

import dataclasses
import re

import pytest
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.settings import AgentType, current_settings, save_settings
from etal.storage import AgentStatus, Storage


@pytest.fixture
def client(tmp_path):
    """A client on a data directory with two reports, `client.reports` holding their ids."""
    with Storage(tmp_path) as storage:
        ids = []
        for kind, title in (("independent", "Warmup helps"), ("compound", "Why")):
            agent = storage.create_agent(
                type=kind, harness="fake", model="model-a", cost_budget_usd=1.0, time_budget_s=60
            )
            folder = storage.workspace_dir(agent.id) / "report"
            folder.mkdir()
            (folder / "report.md").write_text(f"# {title}\n")
            report = storage.store_report(
                folder,
                report_id=f"{kind}-{agent.id}",
                type=kind,
                title=title,
                abstract=f"Abstract of {title}.",
                agent_id=agent.id,
            )
            ids.append(report.id)
    with TestClient(create_app(Config(data_dir=tmp_path)), follow_redirects=False) as client:
        client.storage = client.app.state.storage
        client.reports = ids
        yield client


def checked_reports(html):
    return re.findall(r'name="report" value="([^"]+)" checked', html)


def test_create_with_the_defaults_and_with_reports_and_a_type(client):
    page = client.get("/assignments").text
    assert '<a href="/assignments" aria-current="page">Assignments</a>' in page
    assert "No assignments yet" in page
    assert 'name="probability" min="0" max="100" step="any" value="25"' in page
    assert 'name="max_agents" min="1" step="1" value="" placeholder="no maximum"' in page
    assert 'name="type" value="" checked><span>any type</span>' in page
    assert 'name="type" value="criticize">' in page

    response = client.post("/assignments", data={"instruction": " augment ", "probability": "25"})
    assert response.status_code == 303
    first = client.storage.list_assignments()[0]
    assert response.headers["location"] == f"/assignments?created={first.id}"
    assert (first.instruction, first.probability, first.max_agents) == ("augment", 0.25, None)
    assert (first.agent_type, first.report_ids) == (None, ())

    warmup, why = client.reports
    data = {"instruction": "other optimiser", "probability": "12.5", "max_agents": "3"}
    data |= {"type": "criticize", "report": [why, warmup, why]}
    assert client.post("/assignments", data=data).status_code == 303
    second = client.storage.list_assignments()[1]
    assert (second.probability, second.max_agents, second.agent_type) == (0.125, 3, "criticize")
    assert second.report_ids == (why, warmup)

    page = client.get(f"/assignments?created={second.id}").text
    assert "12.5% of the new criticize agents receive it, 3 at most." in page
    assert "The swarm is paused" in page
    assert page.index("other optimiser") < page.index("augment")
    assert f'<a href="/reports/{warmup}">Warmup helps</a>' in page
    assert "<b>0</b> of 3 received" in page and "<b>0</b> received" in page
    assert 'hx-trigger="every 3s"' in page


def test_reports_preselected_from_the_url(client):
    warmup, _ = client.reports
    page = client.get(f"/assignments?report={warmup}&report=compound-gone").text
    assert checked_reports(page) == [warmup]
    assert 'name="type" value="" checked' in page
    assert "There is no report &#39;compound-gone&#39;" in page

    view = client.get(f"/reports/{warmup}").text
    assert f'href="/assignments?report={warmup}">Assign agents to this report</a>' in view


def test_invalid_input_is_refused_at_its_field(client):
    warmup, _ = client.reports
    data = {"instruction": " ", "probability": "150", "max_agents": "0", "type": "boss"}
    response = client.post("/assignments", data=data | {"report": [warmup, "gone"]})
    assert response.status_code == 422
    page = response.text
    for problem, anchor in [
        ("Write the instruction", "instruction"),
        ("The probability must be a number from 0 to 100", "probability"),
        ("The maximum must be a whole number of 1 or more", "max-agents"),
        ("There is no agent type &#39;boss&#39;", "field-type"),
        ("There is no report &#39;gone&#39;", "picker"),
    ]:
        assert f'<a href="#{anchor}">{problem}' in page
        assert f'<p class="field-problem">{problem}' in page
    assert 'name="probability" min="0" max="100" step="any" value="150"' in page
    assert checked_reports(page) == [warmup]

    for probability, max_agents in [("x", "1.5"), ("-1", "-2"), ("nan", "two")]:
        data = {"instruction": "hi", "probability": probability, "max_agents": max_agents}
        page = client.post("/assignments", data=data).text
        assert "from 0 to 100" in page and "whole number of 1 or more" in page
        assert ">hi</textarea>" in page
    assert client.storage.list_assignments() == []


def test_list_change_and_stop(client):
    storage = client.storage
    warmup, _ = client.reports
    assignment = storage.create_assignment(
        instruction="check it", probability=1.0, max_agents=3, report_ids=[warmup]
    )
    gone_type = storage.create_assignment(instruction="x", probability=0.5, agent_type="gone")
    full = storage.create_assignment(instruction="once", probability=1.0, max_agents=1)
    done = storage.create_agent(
        type="criticize",
        harness="fake",
        model="model-z",
        cost_budget_usd=1.0,
        time_budget_s=60,
        status=AgentStatus.DONE,
    )
    storage.update_agent(done.id, report_id=warmup, type="compound")
    storage.record_received(done.id, [assignment.id, full.id])

    page = client.get("/assignments/list").text
    full_row = page[page.index(f'id="assignment-{full.id}"') :].split("</tr>")[0]
    assert "reached its maximum" in full_row and "Change" in full_row
    assert "Stop</button>" not in full_row
    assert "<html" not in page
    row = page[page.index(f'id="assignment-{assignment.id}"') :]
    assert "<b>100%</b> of all agents" in row and "3 at most" in row
    assert "<b>1</b> of 3 received" in row and 'chip chip-info">active' in row
    assert "Stop</button>" in row
    assert f'<a class="agent-link" href="/agents/{done.id}"><code>{done.id}</code></a>' in row
    assert '<span class="chip chip-good">done</span>' in row and "became" in row
    assert f'class="result" href="/reports/{warmup}">Warmup helps</a>' in row
    assert "There is no gone type any more: no agent receives it." in page
    assert 'hx-trigger="every 3s"' in page

    url, htmx = f"/assignments/{assignment.id}", {"HX-Request": "true"}
    response = client.post(url, data={"probability": "50", "max_agents": ""}, headers=htmx)
    assert response.status_code == 200 and "<b>50%</b> of all agents" in response.text
    changed = storage.get_assignment(assignment.id)
    assert (changed.probability, changed.max_agents) == (0.5, None)

    storage.record_received(storage.list_agents()[0].id, [assignment.id])
    response = client.post(url, data={"probability": "x", "max_agents": "1"}, headers=htmx)
    assert response.status_code == 422
    assert '<details class="edit" open>' in response.text
    assert "from 0 to 100" in response.text and "2 agents already received it" in response.text
    assert 'value="x"' in response.text
    assert storage.get_assignment(assignment.id).max_agents is None

    page = client.post(f"{url}/stop", headers=htmx).text
    assert storage.get_assignment(assignment.id).stopped_at
    assert not any(a.id == assignment.id for a in storage.active_assignments())
    row = page[page.index(f'id="assignment-{assignment.id}"') :].split("</tr>")[0]
    assert ">stopped</span>" in row and "Stop</button>" not in row and "Change" not in row
    assert client.post(url, data={"probability": "5"}, headers=htmx).status_code == 422

    assert client.post("/assignments/99/stop").status_code == 404
    assert client.post(f"/assignments/{gone_type.id}/stop").headers["location"] == "/assignments"
    assert 'hx-trigger="every 3s"' not in client.get("/assignments/list").text


def test_the_type_choice_follows_the_configured_types(client):
    settings = current_settings(client.storage)[0]
    digger = AgentType("deep-dive", "Dig into <b>one</b> report.", weight=1)
    save_settings(
        client.storage,
        dataclasses.replace(settings, agent_types=(digger,), fallback_type="deep-dive"),
    )
    page = client.get("/assignments").text
    assert 'name="type" value="deep-dive">' in page and 'value="criticize"' not in page
    assert "Only deep-dive agents can receive it: Dig into &lt;b&gt;one&lt;/b&gt; report." in page

    data = {"instruction": "x", "probability": "50", "type": "criticize"}
    assert (
        "There is no agent type &#39;criticize&#39;" in client.post("/assignments", data=data).text
    )
    data["type"] = "deep-dive"
    assert client.post("/assignments", data=data).status_code == 303


def test_several_assignments_switch(client):
    page = client.get("/assignments").text
    assert 'name="several" value="on">' in page and "one of them, chosen at random" in page

    htmx = {"HX-Request": "true"}
    fragment = client.post("/assignments/several", data={"several": "on"}, headers=htmx).text
    assert 'value="on" checked' in fragment and "every assignment whose roll hits" in fragment
    settings, revision = current_settings(client.storage)
    assert settings.several_assignments and revision is not None

    response = client.post("/assignments/several", data={})
    assert response.headers["location"] == "/assignments"
    assert not current_settings(client.storage)[0].several_assignments
