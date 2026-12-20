"""Tests for seed reports and the overview agent in a running swarm of fake agents."""

import json

import pytest
from test_loop import STEP_COST, configure, fake, run_agents, serve, until

from etal.orchestrator import checker, library
from etal.orchestrator.loop import PROMPT_FILE, RESUME_FILE, LaunchError
from etal.reports.seed import import_seed
from etal.storage import (
    REGULAR_TYPES,
    TERMINAL_STATUSES,
    AgentStatus,
    AgentType,
    DeliveryReason,
    ReportType,
)

pytestmark = pytest.mark.anyio

INDEPENDENT, COMPOUND, CRITICIZE = REGULAR_TYPES
ONLY_COMPOUND = {INDEPENDENT: 0.0, COMPOUND: 1.0, CRITICIZE: 0.0}


@pytest.fixture
async def swarm(tmp_path):
    async with serve(tmp_path, sandbox_env={"ETAL_FAKE_SLOW_S": "60"}) as swarm:
        yield swarm


def prompt_of(storage, agent):
    return (storage.logs_dir(agent.id) / PROMPT_FILE).read_text()


async def ended(swarm, agent):
    await until(lambda: swarm.storage.get_agent(agent.id).status in TERMINAL_STATUSES)
    return swarm.storage.get_agent(agent.id)


async def run_one_more(swarm, **settings):
    """Spawn one agent next to those that hold a slot, pause again and wait for its end."""
    storage, orchestrator = swarm.storage, swarm.orchestrator
    before = len(storage.list_agents())
    slots = len(orchestrator.active_agent_ids) + 1
    configure(swarm, running=True, concurrency=slots, models=fake("mocked"), **settings)
    await until(lambda: len(storage.list_agents()) > before)
    configure(swarm, running=False)
    return await ended(swarm, storage.list_agents()[before])


async def test_seed_given_to_all_reaches_independent_agents_until_switched_off(swarm, tmp_path):
    storage = swarm.storage
    folder = tmp_path / "baseline"
    (folder / "code").mkdir(parents=True)
    (folder / "code" / "train.py").write_text("print('fast')\n")
    (folder / "report.md").write_text("# Fast baseline\n\n## Abstract\n\nA fast loop.\n")
    seed, problems = import_seed(storage, folder, max_bytes=10**6)
    assert problems == []
    configure(swarm, delete_workspaces=False)

    [agent] = await run_agents(swarm)
    assert (agent.type, agent.status) == (AgentType.INDEPENDENT, AgentStatus.DONE)
    [delivery] = storage.deliveries_to_agent(agent.id)
    assert (delivery.report_id, delivery.reason) == (seed.id, DeliveryReason.SEED)
    assert (storage.workspace_dir(agent.id) / "reports" / seed.id / "code" / "train.py").is_file()
    assert f"the seed report in `reports/{seed.id}/`" in prompt_of(storage, agent)
    assert [c.source_id for c in storage.citations_to(seed.id)] == [agent.report_id]

    storage.set_report_give_to_all(seed.id, False)
    [agent] = await run_agents(swarm)
    assert agent.type == AgentType.INDEPENDENT and storage.deliveries_to_agent(agent.id) == []
    assert "## Baseline" not in prompt_of(storage, agent)


async def test_overview_runs_beside_a_full_paused_swarm_and_stays_out_of_its_way(
    swarm, monkeypatch
):
    storage, orchestrator = swarm.storage, swarm.orchestrator
    configure(swarm, delete_workspaces=False)
    checked = []

    def write_library(storage, workspace, reports, **options):
        checked.append([report.id for report in reports])
        library.write_library(storage, workspace, reports, **options)

    monkeypatch.setattr(checker, "write_library", write_library)
    with pytest.raises(LaunchError, match="no reports"):
        orchestrator.launch_overview()
    await run_agents(swarm, count=3)
    written = [report.id for report in storage.list_reports()]
    configure(swarm, running=True, concurrency=1, models=fake("slow"))
    await until(lambda: storage.list_agents(AgentStatus.RESEARCHING))
    configure(swarm, running=False)
    [slow] = orchestrator.active_agent_ids

    launched = orchestrator.launch_overview(" Mind the learning rate. ")
    assert orchestrator.running_agent_ids == [slow, launched.id]
    writer = await ended(swarm, launched)
    assert (writer.type, writer.status) == (AgentType.OVERVIEW, AgentStatus.DONE)
    assert writer.report_id == f"overview-{writer.id}"
    assert orchestrator.active_agent_ids == [slow]
    assert storage.agent_usage(writer.id).cost_usd > 0 and not storage.list_proposals(writer.id)
    overview = storage.get_report(writer.report_id)
    assert overview.type == ReportType.OVERVIEW and overview.title == "Overview of 3 reports"
    citations = storage.citations_from(overview.id)
    assert {c.target_id for c in citations} == set(written)
    assert {c.type for c in citations} == {"relates"}
    text = (storage.report_dir(overview.id) / "report.md").read_text()
    assert f"](../{written[-1]}/assets/loss.svg)" in text

    prompt = prompt_of(storage, writer)
    assert prompt.startswith("You are the overview writer")
    assert "The human who asked for this overview adds:\n\nMind the learning rate.\n" in prompt
    assert f"There are 3 reports. Write the overview in `reports/{overview.id}/`." in prompt
    workspace = storage.workspace_dir(writer.id)
    index = json.loads((workspace / "index.json").read_text())
    assert [entry["id"] for entry in index] == written and "cited_by" in index[0]
    assert not (workspace / "reports" / written[0] / "assets").exists()
    [fetched] = storage.deliveries_to_agent(writer.id)
    assert (fetched.report_id, fetched.reason) == (written[-1], DeliveryReason.REQUEST)

    # Three research reports and the overview: the overview does not count as a fourth.
    early = await run_one_more(
        swarm, type_probabilities=ONLY_COMPOUND, min_reports_for_prior_types=4
    )
    assert early.type == AgentType.INDEPENDENT
    # A Compound agent that is given everything gets no overview, nor does its checker.
    reader = await run_one_more(swarm, min_reports_for_prior_types=4, subset_size=99)
    assert reader.spawned_type == AgentType.COMPOUND and reader.status == AgentStatus.DONE
    given = [delivery.report_id for delivery in storage.deliveries_to_agent(reader.id)]
    assert sorted(given) == sorted([*written, early.report_id])
    assert checked[-1] == [*written, early.report_id]


async def test_overview_agent_out_of_budget_writes_up_without_a_proposal(swarm):
    storage = swarm.storage
    await run_agents(swarm)
    configure(swarm, cost_budget_usd=0.5 * STEP_COST)
    writer = await ended(swarm, swarm.orchestrator.launch_overview())
    assert (writer.status, writer.report_id) == (AgentStatus.DONE, f"overview-{writer.id}")
    assert "Your budget is used up." in (storage.logs_dir(writer.id) / RESUME_FILE).read_text()
