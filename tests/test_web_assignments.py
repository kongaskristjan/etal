"""Tests for the Assignments page: queueing, preselected reports, validation, cancel, the list."""

import re

import pytest
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.storage import AgentStatus, AgentType, Storage


@pytest.fixture
def client(tmp_path):
    """A client on a data directory with two reports, `client.reports` holding their ids."""
    with Storage(tmp_path) as storage:
        ids = []
        for kind, title in ((AgentType.INDEPENDENT, "Warmup helps"), (AgentType.COMPOUND, "Why")):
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


def test_queue_without_and_with_reports(client):
    page = client.get("/assignments")
    assert '<a href="/assignments" aria-current="page">Assignments</a>' in page.text
    assert "No assignments yet" in page.text
    assert 'id="picker" disabled' in page.text

    response = client.post(
        "/assignments", data={"type": "independent", "count": "5", "message": "  augmentation "}
    )
    assert response.status_code == 303
    first = client.storage.list_assignments()[0]
    assert response.headers["location"] == f"/assignments?queued={first.id}"
    assert (first.agent_type, first.count, first.remaining) == (AgentType.INDEPENDENT, 5, 5)
    assert (first.message, first.report_ids) == ("augmentation", ())

    warmup, why = client.reports
    response = client.post(
        "/assignments",
        data={"type": "criticize", "count": "3", "message": "other optimiser"}
        | {"report": [why, warmup, why]},
    )
    assert response.status_code == 303
    second = client.storage.list_assignments()[1]
    assert (second.agent_type, second.report_ids) == (AgentType.CRITICIZE, (why, warmup))

    page = client.get(f"/assignments?queued={second.id}").text
    assert "Queued 3 criticize agents." in page
    assert page.index("other optimiser") < page.index("augmentation")
    assert f'<a href="/reports/{warmup}">Warmup helps</a>' in page
    assert 'hx-trigger="every 3s"' in page


def test_reports_preselected_from_the_url(client):
    warmup, _ = client.reports
    page = client.get(f"/assignments?report={warmup}&report=compound-gone").text
    assert checked_reports(page) == [warmup]
    assert 'value="compound" checked' in page
    assert 'id="picker" disabled' not in page
    assert "There is no report &#39;compound-gone&#39;" in page

    view = client.get(f"/reports/{warmup}").text
    assert f'href="/assignments?report={warmup}">Assign agents to this report</a>' in view


def test_validation_keeps_the_entered_values(client):
    warmup, _ = client.reports
    response = client.post(
        "/assignments",
        data={"type": "independent", "count": "500", "message": " ", "report": [warmup, "gone"]},
    )
    assert response.status_code == 422
    page = response.text
    assert "from 1 to 50" in page
    assert "Write a message for the agents" in page
    assert "Independent agents get no prior reports" in page
    assert "There is no report &#39;gone&#39;" in page
    assert 'name="count" min="1" max="50" value="500"' in page
    assert '<a href="#count">The number of agents must be' in page
    assert re.search(r'<fieldset class="picker invalid" id="picker"', page)
    assert '<p class="field-problem">Write a message for the agents' in page
    assert checked_reports(page) == [warmup]
    assert client.storage.list_assignments() == []

    page = client.post("/assignments", data={"type": "boss", "count": "x", "message": "hi"}).text
    assert "Choose the type of the agents" in page
    assert "whole number" in page
    assert ">hi</textarea>" in page


def test_cancel_and_the_spawned_agents(client):
    storage = client.storage
    warmup, _ = client.reports
    assignment = storage.create_assignment(
        agent_type=AgentType.CRITICIZE, count=3, message="check it", report_ids=[warmup]
    )
    storage.take_assignment_slot()
    done = storage.create_agent(
        type=AgentType.CRITICIZE,
        harness="fake",
        model="model-z",
        cost_budget_usd=1.0,
        time_budget_s=60,
        assignment_id=assignment.id,
        status=AgentStatus.DONE,
    )
    storage.update_agent(done.id, report_id=warmup, type=AgentType.COMPOUND)

    page = client.get("/assignments/list").text
    assert "<html" not in page
    assert "<b>1</b> of 3 spawned" in page
    assert "<b>2</b> waiting" in page
    assert f'<a class="agent-link" href="/agents/{done.id}"><code>{done.id}</code></a>' in page
    assert '<span class="chip chip-good">done</span>' in page
    assert "became" in page
    assert f'class="result" href="/reports/{warmup}">Warmup helps</a>' in page
    assert "Cancel 2 waiting" in page

    storage.take_assignment_slot()  # taken, but no agent came of it
    page = client.post(f"/assignments/{assignment.id}/cancel", headers={"HX-Request": "true"}).text
    cancelled = storage.get_assignment(assignment.id)
    assert (cancelled.remaining, cancelled.cancelled) == (0, 1)
    assert storage.take_assignment_slot() is None
    assert "1 cancelled" in page
    assert "Cancel 1 waiting" not in page
    assert 'hx-trigger="every 3s"' not in page

    assert client.post("/assignments/99/cancel").status_code == 404
    response = client.post(f"/assignments/{assignment.id}/cancel")
    assert response.headers["location"] == "/assignments"
