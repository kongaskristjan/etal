"""Tests for the agent-facing API: the rules of each operation and the rows they leave."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi import FastAPI

from etal.orchestrator.api import agent_api_router
from etal.orchestrator.checker import CheckResult
from etal.orchestrator.gpu import GpuPool
from etal.reports.ingest import validate_report, write_citations
from etal.settings import Settings
from etal.storage import (
    AgentStatus,
    DeliveryReason,
    SpecialType,
    Storage,
    Usage,
    Verdict,
)

pytestmark = pytest.mark.anyio

SETTINGS = Settings(max_report_mb=1, gpu_limit_mb=500, fallback_type="criticize")
DIRECTIONS = ["Vary the learning rate", "Vary the batch size", "Vary the initialisation"]


class ScriptedChecker:
    """Returns (or raises) `result`; waits for `gate` first when one is set."""

    def __init__(self):
        self.result = CheckResult(accepted_rank=1)
        self.gate = None
        self.calls = 0

    async def check(self, agent, directions):
        self.calls += 1
        if self.gate:
            await self.gate.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def make_agent(storage, type="compound", **overrides):
    values = {"harness": "fake", "model": "mocked", "cost_budget_usd": 1.0, "time_budget_s": 600.0}
    return storage.create_agent(type=type, **(values | overrides))


def write_report(folder, title="A title", cites=(), abstract="A short summary."):
    """Write a report.md citing the given (report id, citation type) pairs."""
    folder.mkdir(parents=True, exist_ok=True)
    links = "".join(f"See [{target} ({kind})](../{target}/report.md).\n" for target, kind in cites)
    section = f"## Abstract\n\n{abstract}\n\n" if abstract else ""
    (folder / "report.md").write_text(f"# {title}\n\n{section}## Related work\n\n{links}")


def make_report(storage, tmp_path, cites=()):
    """Store a report by a fresh, finished agent."""
    author = make_agent(storage, type="independent", status=AgentStatus.DONE)
    report_id = f"independent-{author.id}"
    folder = tmp_path / "drafts" / report_id
    write_report(folder, title=f"Report {author.id}", cites=cites)
    reports_root = storage.report_dir(report_id).parent
    result = validate_report(folder, reports_root, 10**6)
    assert result.ok, result.problems
    report = storage.store_report(
        folder,
        report_id=report_id,
        type="independent",
        title=result.title,
        abstract=result.abstract,
        agent_id=author.id,
        citations=[(c.target, c.type) for c in result.citations],
        move=True,
    )
    write_citations(reports_root, report_id, result.citations)
    return report


def give(storage, agent, report):
    """What the loop does for the initial subset, without the copy into the workspace."""
    storage.record_delivery(agent.id, report.id, DeliveryReason.INITIAL)


def auth(agent):
    return {"Authorization": f"Bearer {agent.api_token}"}


def workspace_reports(storage, agent):
    return storage.workspace_dir(agent.id) / "reports"


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "data") as storage:
        yield storage


@pytest.fixture
def checker():
    return ScriptedChecker()


@pytest.fixture
async def client(storage, checker):
    app = FastAPI()
    app.include_router(agent_api_router(storage, GpuPool([1000]), checker, lambda: SETTINGS))
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://etal") as client:
        yield client


async def propose(client, agent, directions=DIRECTIONS):
    body = {"directions": directions}
    return await client.post("/agent-api/propose", json=body, headers=auth(agent))


async def test_every_route_needs_the_agent_token(client, storage):
    make_agent(storage)
    for method, path in [
        ("GET", "/agent-api/status"),
        ("GET", "/agent-api/reports"),
        ("POST", "/agent-api/propose"),
        ("POST", "/agent-api/submit"),
        ("POST", "/agent-api/gpu/lease"),
    ]:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = await client.request(method, path, headers=headers, json={"mb": 1})
            assert response.status_code == 401, path
            assert "ETAL_TOKEN" in response.json()["detail"]


async def test_status_shows_the_objective_and_the_remaining_budget(client, storage):
    agent = make_agent(storage, cost_budget_usd=2.0, time_budget_s=600.0)
    reply = (await client.get("/agent-api/status", headers=auth(agent))).json()
    assert reply["budget"] == {
        "cost_budget_usd": 2.0,
        "cost_left_usd": 2.0,
        "time_budget_s": 600.0,
        "time_left_s": 600,
    }
    assert (reply["type"], reply["proposal"], reply["report_folder"]) == (
        "compound",
        "not_proposed",
        None,
    )
    assert reply["instruction"] == SETTINGS.agent_type("compound").instruction
    assert reply["gpu_limit_mb"] == 500
    unlimited = make_agent(storage, cost_budget_usd=None, time_budget_s=None)
    reply = (await client.get("/agent-api/status", headers=auth(unlimited))).json()
    assert set(reply["budget"].values()) == {None}

    started = datetime.now(UTC) - timedelta(seconds=100)
    storage.update_agent(agent.id, status=AgentStatus.STARTING, started_at=started.isoformat())
    storage.log_usage(agent.id, Usage(cost_usd=0.5))
    await propose(client, agent)
    reply = (await client.get("/agent-api/status", headers=auth(agent))).json()
    assert reply["budget"]["cost_left_usd"] == 1.5
    assert 495 <= reply["budget"]["time_left_s"] <= 500
    assert (reply["status"], reply["proposal"], reply["direction"]) == (
        "researching",
        "accepted",
        DIRECTIONS[0],
    )
    assert reply["report_folder"] == f"reports/compound-{agent.id}/"


async def test_reports_are_fetched_only_along_citation_links(client, storage, tmp_path):
    cited = make_report(storage, tmp_path)
    given = make_report(storage, tmp_path, cites=[(cited.id, "builds upon")])
    citing = make_report(storage, tmp_path, cites=[(given.id, "contradicts")])
    unrelated = make_report(storage, tmp_path)
    agent = make_agent(storage)
    give(storage, agent, given)

    reply = (await client.get("/agent-api/reports", headers=auth(agent))).json()
    assert reply["reports"] == [
        {
            "id": given.id,
            "type": "independent",
            "title": given.title,
            "abstract": "A short summary.",
        }
    ]
    assert "budget" in reply

    url = f"/agent-api/reports/{given.id}/citations"
    reply = (await client.get(url, headers=auth(agent))).json()
    assert reply["cites"] == [
        {"report": cited.id, "type": "builds upon", "title": cited.title, "have": False}
    ]
    assert reply["cited_by"] == [
        {"report": citing.id, "type": "contradicts", "title": citing.title, "have": False}
    ]
    response = await client.get(f"/agent-api/reports/{cited.id}/citations", headers=auth(agent))
    assert response.status_code == 404

    async def fetch(report_id):
        return await client.post(f"/agent-api/reports/{report_id}/fetch", headers=auth(agent))

    refused = await fetch(unrelated.id)
    assert refused.status_code == 403 and "etal citations" in refused.json()["detail"]
    assert (await fetch("independent-000000")).status_code == 404

    for report in (cited, citing):
        reply = (await fetch(report.id)).json()
        assert (reply["folder"], reply["already_had"]) == (f"reports/{report.id}/", False)
        assert (workspace_reports(storage, agent) / report.id / "report.md").is_file()
    assert (await fetch(cited.id)).json()["already_had"] is True
    reasons = {d.report_id: d.reason for d in storage.deliveries_to_agent(agent.id)}
    assert reasons == {given.id: "initial", cited.id: "citation", citing.id: "citation"}
    reply = (await client.get(url, headers=auth(agent))).json()
    assert reply["cites"][0]["have"] is True


async def test_propose_accepts_the_first_non_duplicate(client, storage, checker, tmp_path):
    prior = make_report(storage, tmp_path)
    agent = make_agent(storage, type="independent")
    refused = await propose(client, agent, DIRECTIONS[:2])
    assert refused.status_code == 422 and "3 to 5" in refused.json()["detail"]

    checker.result = CheckResult(
        2, notes=["Same as an earlier report"], closest_report_ids=[prior.id]
    )
    reply = (await propose(client, agent)).json()
    assert (reply["proposal"], reply["direction"], reply["repeated"]) == (
        "accepted",
        DIRECTIONS[1],
        False,
    )
    assert reply["report_folder"] == f"reports/independent-{agent.id}/"
    assert [(p["verdict"], p["note"]) for p in reply["proposals"]] == [
        ("duplicate", "Same as an earlier report"),
        ("accepted", None),
        (None, None),
    ]
    assert "budget" in reply

    stored = storage.get_agent(agent.id)
    assert (stored.status, stored.type, stored.accepted_direction) == (
        AgentStatus.RESEARCHING,
        "independent",
        DIRECTIONS[1],
    )
    assert storage.list_proposals(agent.id)[0].closest_report_ids == (prior.id,)
    folder = workspace_reports(storage, agent) / f"independent-{agent.id}"
    assert sorted(p.name for p in folder.iterdir()) == ["assets", "code"]
    assert storage.deliveries_to_agent(agent.id) == []


async def test_all_duplicates_turn_the_agent_into_one_of_the_fallback_type(
    client, storage, checker, tmp_path
):
    closest = [make_report(storage, tmp_path), make_report(storage, tmp_path)]
    agent = make_agent(storage, type="independent")
    checker.result = CheckResult(None, ["dup"] * 3, [r.id for r in closest])
    reply = (await propose(client, agent)).json()

    assert (reply["proposal"], reply["type"], reply["direction"]) == (
        "fallback",
        "criticize",
        None,
    )
    assert reply["instruction"] == SETTINGS.agent_type("criticize").instruction
    assert reply["report_folder"] == f"reports/criticize-{agent.id}/"
    assert reply["closest_reports"] == [{"id": r.id, "title": r.title} for r in closest]
    stored = storage.get_agent(agent.id)
    assert (stored.type, stored.spawned_type, stored.status) == (
        "criticize",
        "independent",
        AgentStatus.RESEARCHING,
    )
    assert {p.verdict for p in storage.list_proposals(agent.id)} == {Verdict.DUPLICATE}
    for report in closest:
        assert (workspace_reports(storage, agent) / report.id / "report.md").is_file()
    assert [d.reason for d in storage.deliveries_to_agent(agent.id)] == ["fallback"] * 2
    assert (workspace_reports(storage, agent) / f"criticize-{agent.id}" / "code").is_dir()


async def test_propose_again_waits_for_the_same_check(client, storage, checker):
    agent = make_agent(storage)
    checker.gate = asyncio.Event()
    cut_off = asyncio.create_task(propose(client, agent))
    while not checker.calls:
        await asyncio.sleep(0)
    assert storage.get_agent(agent.id).status == AgentStatus.PROPOSING
    cut_off.cancel()

    again = asyncio.create_task(propose(client, agent, ["Something else"] * 3))
    await asyncio.sleep(0.01)
    assert not again.done()
    checker.gate.set()
    reply = (await again).json()
    assert (reply["repeated"], reply["direction"]) == (True, DIRECTIONS[0])
    stored = (await propose(client, agent)).json()
    assert stored == reply
    assert checker.calls == 1


async def test_failed_check_is_run_again_on_the_next_propose(client, storage, checker):
    agent = make_agent(storage)
    checker.result = RuntimeError("checker down")
    failed = await propose(client, agent)
    assert failed.status_code == 503 and "again" in failed.json()["detail"]
    assert storage.get_agent(agent.id).status == AgentStatus.PROPOSING

    checker.result = CheckResult(accepted_rank=3)
    assert (await propose(client, agent)).json()["direction"] == DIRECTIONS[2]
    assert checker.calls == 2


async def test_online_agent_can_submit_a_source_review(client, storage, tmp_path):
    prior = make_report(storage, tmp_path)
    agent = make_agent(storage, type="online")
    give(storage, agent, prior)
    await propose(client, agent)
    report_id = f"online-{agent.id}"
    folder = workspace_reports(storage, agent) / report_id
    source = "https://example.com/paper"
    synthesis = (
        "# Source review\n\n## Abstract\n\nThe prior finding is consistent with published work.\n\n"
        f"[A paper]({source}) describes a similar result to "
        f"[the prior report (relates)](../{prior.id}/report.md).\n"
    )
    (folder / "report.md").write_text(synthesis)

    reply = (await client.post("/agent-api/submit", headers=auth(agent))).json()
    assert reply["accepted"] and reply["report"] == report_id
    assert storage.get_report(report_id).type == "online"
    assert (storage.report_dir(report_id) / "report.md").read_text() == synthesis
    assert [(c.target_id, c.type) for c in storage.citations_from(report_id)] == [
        (prior.id, "relates")
    ]


async def test_submit_lists_problems_then_stores_the_report(client, storage, tmp_path):
    cited = make_report(storage, tmp_path)
    given = make_report(storage, tmp_path, cites=[(cited.id, "relates")])
    agent = make_agent(storage)
    give(storage, agent, given)

    async def submit():
        return await client.post("/agent-api/submit", headers=auth(agent))

    early = await submit()
    assert early.status_code == 409 and "etal propose" in early.json()["detail"]
    await propose(client, agent)
    report_id = f"compound-{agent.id}"
    folder = workspace_reports(storage, agent) / report_id

    write_report(folder, cites=[(cited.id, "reproduces")], abstract=None)
    reply = (await submit()).json()
    assert (reply["accepted"], reply["folder"]) == (False, f"reports/{report_id}/")
    assert len(reply["problems"]) == 2
    assert "## Abstract" in reply["problems"][0]
    assert f"etal fetch {cited.id}" in reply["problems"][1]
    assert "budget" in reply
    assert storage.get_report(report_id) is None

    write_report(folder, title="My finding", cites=[(given.id, "builds upon")])
    (folder / "citations.json").write_text("made up by the agent")
    reply = (await submit()).json()
    assert reply == {
        "accepted": True,
        "repeated": False,
        "report": report_id,
        "title": "My finding",
        "budget": reply["budget"],
    }

    report = storage.get_report(report_id)
    assert (report.type, report.title, report.abstract, report.agent_id) == (
        "compound",
        "My finding",
        "A short summary.",
        agent.id,
    )
    assert [(c.target_id, c.type) for c in storage.citations_from(report_id)] == [
        (given.id, "builds upon")
    ]
    stored = storage.get_agent(agent.id)
    assert (stored.status, stored.report_id) == (AgentStatus.DONE, report_id)
    assert stored.finished_at is not None
    own = json.loads((storage.report_dir(report_id) / "citations.json").read_text())
    assert own == {"cites": [{"report": given.id, "type": "builds upon"}], "cited_by": []}
    theirs = json.loads((storage.report_dir(given.id) / "citations.json").read_text())
    assert theirs["cited_by"] == [{"report": report_id, "type": "builds upon"}]
    assert (folder / "report.md").is_file(), "the workspace copy stays"

    reply = (await submit()).json()
    assert (reply["accepted"], reply["repeated"]) == (True, True)
    assert (await propose(client, agent)).status_code == 409


async def test_overview_agent_has_its_own_rules_and_its_report_is_hidden_from_agents(
    client, storage, tmp_path
):
    first = make_report(storage, tmp_path)
    second = make_report(storage, tmp_path, cites=[(first.id, "reproduces")])
    writer = make_agent(storage, type=SpecialType.OVERVIEW)
    report_id = f"overview-{writer.id}"

    async def call(agent, method, path):
        return await client.request(method, f"/agent-api{path}", headers=auth(agent))

    status = (await call(writer, "GET", "/status")).json()
    assert (status["type"], status["report_folder"]) == ("overview", f"reports/{report_id}/")
    assert (await propose(client, writer)).status_code == 409
    assert "index.json" in (await call(writer, "GET", "/reports")).json()["detail"]

    # Its workspace has every report's text; a fetch adds the rest of any report's folder.
    text_only = workspace_reports(storage, writer) / first.id
    text_only.mkdir(parents=True)
    (text_only / "report.md").write_text("the text")
    reply = (await call(writer, "POST", f"/reports/{first.id}/fetch")).json()
    assert reply["already_had"] is False and (text_only / "citations.json").is_file()
    [delivery] = storage.deliveries_to_agent(writer.id)
    assert (delivery.report_id, delivery.reason) == (first.id, DeliveryReason.REQUEST)
    cited_by = (await call(writer, "GET", f"/reports/{second.id}/citations")).json()["cites"]
    assert [entry["report"] for entry in cited_by] == [first.id]

    # It cites reports it never fetched; its citations do not show on the cited reports.
    folder = workspace_reports(storage, writer) / report_id
    write_report(
        folder, title="Where we stand", cites=[(first.id, "relates"), (second.id, "other")]
    )
    reply = (await call(writer, "POST", "/submit")).json()
    assert (reply["accepted"], reply["report"]) == (True, report_id)
    assert storage.get_report(report_id).type == SpecialType.OVERVIEW
    assert storage.get_agent(writer.id).status == AgentStatus.DONE
    assert len(storage.citations_from(report_id)) == 2
    assert [c.source_id for c in storage.citations_to(first.id)] == [second.id]
    cited = json.loads((storage.report_dir(first.id) / "citations.json").read_text())
    assert cited["cited_by"] == [{"report": second.id, "type": "reproduces"}]

    reader = make_agent(storage)
    give(storage, reader, first)
    citing = (await call(reader, "GET", f"/reports/{first.id}/citations")).json()["cited_by"]
    assert [entry["report"] for entry in citing] == [second.id]
    assert (await call(reader, "POST", f"/reports/{report_id}/fetch")).status_code == 404
