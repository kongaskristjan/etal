"""Tests for the orchestrator loop: fake agents run by the real app on a real socket."""

import asyncio
import contextlib
import dataclasses
import json
import random
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from conftest import QuickServer
from test_harness_session import ScriptHarness

from etal.app import create_app
from etal.config import Config
from etal.harness.credentials import Billing
from etal.harness.fake import FakeHarness
from etal.orchestrator.loop import PROMPT_FILE, RESUME_FILE, session_log
from etal.orchestrator.prompts import agent_prompt, checker_prompt, overview_prompt
from etal.orchestrator.sessions import MODEL_FILE
from etal.settings import (
    DEFAULT_AGENT_TYPES,
    AgentType,
    ModelChoice,
    ModelRef,
    current_settings,
    save_settings,
)
from etal.storage import TERMINAL_STATUSES, AgentStatus, DeliveryReason, Verdict

pytestmark = pytest.mark.anyio

STEP_COST = 0.006


@asynccontextmanager
async def serve(tmp_path, **orchestrator_options):
    """The app with its orchestrator, served on an ephemeral port in the test's event loop."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = Config(port=sock.getsockname()[1], data_dir=tmp_path / "data")
    options = {"tick_s": 0.01, "rng": random.Random(1)} | orchestrator_options
    app = create_app(config, **options)
    server = QuickServer(uvicorn.Config(app, log_level="warning"))
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started and not serving.done():
        await asyncio.sleep(0.002)
    try:
        yield SimpleNamespace(storage=app.state.storage, orchestrator=app.state.orchestrator)
    finally:
        await app.state.orchestrator.stop()
        server.exit.set()
        await serving


@pytest.fixture
async def swarm(tmp_path):
    async with serve(tmp_path) as swarm:
        yield swarm


def configure(swarm, **changes):
    """Save changed settings, as the Settings page does."""
    settings = dataclasses.replace(current_settings(swarm.storage)[0], **changes)
    save_settings(swarm.storage, settings)
    swarm.orchestrator.wake()


async def until(condition, timeout=20):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.002)


async def run_agents(swarm, count=1, **settings):
    """Run the swarm until `count` agents were spawned, pause it and wait for them to end."""
    storage = swarm.storage
    before = len(storage.list_agents())
    configure(swarm, running=True, concurrency=count, **settings)
    await until(lambda: len(storage.list_agents()) >= before + count)
    configure(swarm, running=False)
    await until(lambda: not swarm.orchestrator.active_agent_ids)
    agents = storage.list_agents()[before:]
    assert all(agent.status in TERMINAL_STATUSES for agent in agents)
    return agents


def fake(model):
    return (ModelChoice("fake", model),)


def types(**changes):
    """The default agent types, those named changed, eg. `compound={"min_reports": 4}`."""
    return tuple(
        dataclasses.replace(kind, **changes.get(kind.name, {})) for kind in DEFAULT_AGENT_TYPES
    )


def most_at_once(agents):
    """The largest number of the agents that held a slot at the same time."""
    changes = [(a.started_at, 1) for a in agents] + [(a.finished_at, -1) for a in agents]
    active = most = 0
    for _, change in sorted(changes):
        active += change
        most = max(most, active)
    return most


def log_lines(storage, agent):
    return [json.loads(line) for line in session_log(storage, agent.id).read_text().splitlines()]


async def test_agent_runs_to_a_stored_report(swarm):
    storage = swarm.storage
    [agent] = await run_agents(swarm, goal="Understand logistic regression.")

    assert (agent.status, agent.failure_reason) == (AgentStatus.DONE, None)
    assert agent.type == "online"  # no reports yet, so no other type is drawn
    assert agent.settings_revision_id == storage.list_settings_revisions()[0].id
    assert agent.report_id == f"online-{agent.id}"
    assert (storage.report_dir(agent.report_id) / "report.md").is_file()

    lines = log_lines(storage, agent)
    assert lines[0] == {"type": "session", "session_id": agent.session_id}
    assert lines[-1]["type"] == "result" and lines[-1]["ok"]
    usage = storage.agent_usage(agent.id)
    assert usage.cost_usd == pytest.approx(lines[-2]["cost_usd"])
    assert usage.input_tokens == lines[-2]["input_tokens"]
    assert usage.gpu_mb_seconds > 0
    [proposal, *_] = storage.list_proposals(agent.id)
    assert (proposal.verdict, proposal.direction) == (Verdict.ACCEPTED, agent.accepted_direction)

    prompt = (storage.logs_dir(agent.id) / PROMPT_FILE).read_text()
    assert prompt.startswith("You are one researcher")
    assert "## Research goal\n\nUnderstand logistic regression." in prompt
    assert "## Your objective\n\nYour agent type is online. Actively search online" in prompt
    assert prompt.endswith(current_settings(storage)[0].delegation_prompt + "\n")
    assert "one sub-agent" in prompt
    assert "budget" not in prompt.lower()


async def test_custom_delegation_applies_only_to_new_researcher_prompts_when_enabled(swarm):
    guidance = "Delegate the implementation.\nReview the measurements."
    configure(swarm, agent_instructions="Study this.", delegation_prompt=guidance)
    settings = current_settings(swarm.storage)[0]
    agent = swarm.storage.create_agent(
        type="independent", harness="fake", model="mocked", cost_budget_usd=None, time_budget_s=60
    )
    plain = agent_prompt(dataclasses.replace(settings, encourage_delegation=False), agent)
    assert plain.startswith("Study this.\n") and guidance not in plain
    assert agent_prompt(settings, agent) == plain + "\n" + guidance + "\n"
    assert guidance not in checker_prompt(settings, agent.type, ["Test this."])
    assert guidance not in overview_prompt(settings, agent, 1, "reports/overview/")


async def test_crashed_agent_is_failed_and_frees_its_slot(swarm):
    storage = swarm.storage
    [crashed] = await run_agents(swarm, models=fake("crash"))

    assert crashed.status == AgentStatus.FAILED
    assert "fake session crashed with exit status 3" in crashed.failure_reason
    assert crashed.failure_reason.endswith("the end of its session log shows what happened.")
    assert "scripted crash" in session_log(storage, crashed.id).read_text()
    assert swarm.orchestrator.active_agent_ids == []


async def test_api_billing_without_the_key_fails_the_agent_before_it_starts(swarm, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    claude = (ModelChoice("claude", "claude-haiku-5-5"),)
    agent, *_ = await run_agents(swarm, models=claude, billing=Billing.API)
    assert agent.status == AgentStatus.FAILED and agent.started_at is None
    assert "but ANTHROPIC_API_KEY is not set" in agent.failure_reason
    assert not session_log(swarm.storage, agent.id).exists()


async def test_agent_out_of_budget_submits_in_the_wrap_up(tmp_path):
    async with serve(tmp_path, sandbox_env={"ETAL_FAKE_SLOW_S": "60"}) as swarm:
        storage = swarm.storage
        # An agent without reports has spent four steps when it starts to sleep.
        budget = {"cost_budget_usd": 4.5 * STEP_COST, "concurrency": 1}
        configure(swarm, running=True, models=fake("slow"), **budget)
        await until(lambda: storage.list_agents(AgentStatus.WRAPPING_UP))
        configure(swarm, running=False)
        await until(lambda: not swarm.orchestrator.active_agent_ids)

        [agent] = storage.list_agents()
        assert (agent.status, agent.report_id) == (AgentStatus.DONE, f"online-{agent.id}")
        prompt = (storage.logs_dir(agent.id) / PROMPT_FILE).read_text()
        assert "## Your budget\n\nYou have $0.03 of model usage at list price" in prompt
        assert "from now" not in prompt
        message = (storage.logs_dir(agent.id) / RESUME_FILE).read_text()
        assert "Your budget is used up." in message and "You have $50.00 for this." in message
        lines = log_lines(storage, agent)
        types = [line.get("type") or line.get("etal") for line in lines]
        assert types.index("resume") == types.index("session", 1) - 1
        resumed = lines[types.index("resume")]
        assert resumed == {"etal": "resume", "message": message.strip(), "time": resumed["time"]}
        sessions = [line for line in lines if line.get("type") == "session"]
        assert sessions == [{"type": "session", "session_id": agent.session_id}] * 2
        # Both runs count their steps from one, and every step is one usage line.
        steps = [line for line in lines if line.get("type") == "usage"]
        assert len(steps) > 5
        assert storage.agent_usage(agent.id).cost_usd == pytest.approx(len(steps) * STEP_COST)


async def test_agent_without_a_direction_when_the_budget_ends_is_failed(swarm):
    for agent in await run_agents(swarm, cost_budget_usd=0.5 * STEP_COST):
        assert agent.status == AgentStatus.FAILED
        assert "before a research direction was accepted" in agent.failure_reason
        assert not (swarm.storage.logs_dir(agent.id) / RESUME_FILE).exists()


class FixedHarness(ScriptHarness):
    """Ignores the prompt and the message: runs one fixed command to start, one to resume."""

    def __init__(self, start, resume="echo result"):
        self.start, self.resume = start, resume

    def start_command(self, prompt, model):
        return self.start if isinstance(self.start, list) else ["sh", "-c", self.start]

    def resume_command(self, session_id, message, model):
        return ["sh", "-c", self.resume]


SESSIONS_WITHOUT_A_REPORT = {
    "ends twice": (
        FixedHarness("echo session s1; echo result"),
        "ended twice without a submitted report",
    ),
    "crashes when reminded": (FixedHarness("echo session s1; echo result", "exit 7"), "status 7"),
    "no session id": (FixedHarness("echo result"), "without a session id to resume it with"),
    "harness error": (FixedHarness("echo result Not logged in; exit 1"), "error: Not logged in"),
    "not installed": (FixedHarness(["/no/such/harness"]), "harness could not be run: [Errno 2]"),
}


async def test_sampled_model_overrides_follow_the_agent_into_a_resume(tmp_path):
    seen = []

    class Recorder(ScriptHarness):
        def start_command(self, prompt, ref):
            seen.append(ref)
            return ["sh", "-c", "echo session s1; echo result"]

        def resume_command(self, session_id, message, ref):
            seen.append(ref)
            return ["sh", "-c", "echo result"]

    selected = ModelChoice(
        "codex", "gpt-6.2-sol", effort="high", subagent_model="gpt-6-luna", subagent_effort="low"
    )
    skipped = dataclasses.replace(selected, effort="low", weight=0)
    async with serve(tmp_path, harnesses={"codex": Recorder()}) as swarm:
        [agent] = await run_agents(swarm, models=(skipped, selected), cost_budget_usd=1)
        assert seen == [selected, selected]
        logs = swarm.storage.logs_dir(agent.id)
        assert json.loads((logs / MODEL_FILE).read_text()) == dataclasses.asdict(selected)
        assert "sub-agent usage is untracked" in (logs / PROMPT_FILE).read_text()


async def test_sessions_that_end_without_a_report(tmp_path):
    harnesses = {name: harness for name, (harness, _) in SESSIONS_WITHOUT_A_REPORT.items()}
    async with serve(tmp_path, harnesses=harnesses) as swarm:
        for name, (_, reason) in SESSIONS_WITHOUT_A_REPORT.items():
            agents = await run_agents(swarm, models=(ModelChoice(name, "any"),))
            reminded = name in ("ends twice", "crashes when reminded")
            for agent in agents:
                assert agent.status == AgentStatus.FAILED and reason in agent.failure_reason, name
                resume = swarm.storage.logs_dir(agent.id) / RESUME_FILE
                assert resume.exists() == reminded
                assert not reminded or "you have not submitted a report" in resume.read_text()


async def test_pause_concurrency_and_spend_cap_limit_spawning(swarm):
    storage, orchestrator = swarm.storage, swarm.orchestrator

    def idle():
        return not orchestrator.active_agent_ids

    # The cap is passed by the first step of the first three agents, so no fourth is spawned.
    configure(swarm, running=True, concurrency=3, spend_cap_usd=STEP_COST)
    await until(lambda: len(storage.list_agents()) == 3)
    await until(idle)
    await asyncio.sleep(0.05)
    assert len(storage.list_agents()) == 3 and most_at_once(storage.list_agents()) == 3

    configure(swarm, running=False, spend_cap_usd=None)
    await asyncio.sleep(0.05)
    assert len(storage.list_agents()) == 3

    configure(swarm, running=True, concurrency=2)
    await until(lambda: len(storage.list_agents()) >= 6)
    configure(swarm, running=False)
    await until(idle)
    assert most_at_once(storage.list_agents()[3:]) == 2
    assert all(agent.status == AgentStatus.DONE for agent in storage.list_agents())


async def test_assignments_are_received_with_their_instructions_and_reports(swarm):
    storage = swarm.storage
    authors = await run_agents(swarm, count=3)
    picked = authors[1].report_id
    first = storage.create_assignment(
        instruction="Check the seeds.", probability=1.0, max_agents=1, report_ids=[picked]
    )
    second = storage.create_assignment(
        instruction="Try a wider model.", probability=1.0, max_agents=1, agent_type="independent"
    )
    storage.create_assignment(instruction="Never.", probability=1.0, agent_type="compound")

    receiver, other = await run_agents(
        swarm,
        count=2,
        agent_types=types(
            compound={"min_reports": 99}, criticize={"min_reports": 99}, online={"weight": 0}
        ),
        several_assignments=True,
    )

    assert receiver.spawned_type == "independent"
    assert storage.assignments_of(receiver.id) == [
        storage.get_assignment(first.id),
        storage.get_assignment(second.id),
    ]
    prompt = (storage.logs_dir(receiver.id) / PROMPT_FILE).read_text()
    assert "## Messages from the human" in prompt and "these 2 things" in prompt
    assert "Check the seeds." in prompt and "Try a wider model." in prompt
    assert f"The human picked this report for it: `reports/{picked}/`." in prompt
    [selected] = storage.deliveries_to_agent(receiver.id)
    assert (selected.report_id, selected.reason) == (picked, DeliveryReason.ASSIGNMENT)
    assert receiver.status == AgentStatus.DONE

    assert storage.assignments_of(other.id) == []
    assert "from the human" not in (storage.logs_dir(other.id) / PROMPT_FILE).read_text()
    assert [a.active for a in storage.list_assignments()] == [False, False, True]


async def test_configured_types_decide_spawning_and_name_the_reports(swarm):
    storage, orchestrator = swarm.storage, swarm.orchestrator
    [author] = await run_agents(swarm)
    digger = AgentType("deep-dive", "Dig into one report.", weight=1, reports=2, min_reports=2)
    configure(swarm, running=True, agent_types=(digger,), fallback_type="deep-dive")
    await until(lambda: orchestrator.idle_reason)
    assert "more reports than the 1 that exist (deep-dive 2)" in orchestrator.idle_reason
    assert len(storage.list_agents()) == 1

    [agent] = await run_agents(swarm, agent_types=(dataclasses.replace(digger, min_reports=1),))
    assert orchestrator.idle_reason is None
    assert (agent.type, agent.report_id) == ("deep-dive", f"deep-dive-{agent.id}")
    assert [d.report_id for d in storage.deliveries_to_agent(agent.id)] == [author.report_id]
    prompt = (storage.logs_dir(agent.id) / PROMPT_FILE).read_text()
    assert "Your agent type is deep-dive. Dig into one report." in prompt


async def test_shutdown_fails_running_agents_without_pausing_the_swarm(tmp_path):
    async with serve(tmp_path, sandbox_env={"ETAL_FAKE_SLOW_S": "60"}) as swarm:
        storage = swarm.storage
        configure(swarm, running=True, models=fake("slow"), pause_after_failures=1)
        await until(lambda: storage.list_agents(AgentStatus.RESEARCHING))
        await swarm.orchestrator.stop()
        for agent in storage.list_agents():
            assert agent.status == AgentStatus.FAILED and "shut down" in agent.failure_reason
        assert swarm.orchestrator.active_agent_ids == []
        assert swarm.orchestrator.pause_reason is None
        assert current_settings(storage)[0].running


def processes_of(agent):
    """The ids of the live processes that carry the agent's token in their environment; None
    without /proc (macOS)."""
    if not Path("/proc/self/environ").exists():
        return None
    token = f"ETAL_TOKEN={agent.api_token}".encode()
    found = []
    for environment in Path("/proc").glob("[0-9]*/environ"):
        with contextlib.suppress(OSError):
            if token in environment.read_bytes():
                found.append(int(environment.parent.name))
    return found


async def test_agent_stopped_by_the_human_fails_without_pausing_the_swarm(tmp_path):
    async with serve(tmp_path, sandbox_env={"ETAL_FAKE_SLOW_S": "60"}) as swarm:
        storage, orchestrator = swarm.storage, swarm.orchestrator
        configure(swarm, running=True, concurrency=1, models=fake("slow"), pause_after_failures=1)
        await until(lambda: storage.list_agents(AgentStatus.RESEARCHING))
        [agent] = storage.list_agents()
        assert processes_of(agent) != []

        assert await orchestrator.stop_agent(agent.id)
        agent = storage.get_agent(agent.id)
        assert (agent.status, agent.failure_reason) == (AgentStatus.FAILED, "stopped by the human")
        assert not processes_of(agent)
        assert orchestrator.pause_reason is None and current_settings(storage)[0].running
        await until(lambda: len(storage.list_agents()) == 2)  # its slot is free again
        assert orchestrator.active_agent_ids == [storage.list_agents()[1].id]
        assert not await orchestrator.stop_agent(agent.id)


@pytest.fixture
async def fragile_swarm(tmp_path):
    """A swarm with a harness whose sessions fail at once, as when its CLI is not logged in.
    They take a moment, so that `run_agents` pauses the swarm before the next one is spawned."""
    broken = FixedHarness("sleep 0.05; echo result Not logged in")
    harnesses = {"fake": FakeHarness(), "broken": broken}
    async with serve(tmp_path, harnesses=harnesses) as swarm:
        configure(swarm, pause_after_failures=2)
        yield swarm


BROKEN = (ModelChoice("broken", "any"),)


async def test_failures_in_a_row_pause_the_swarm_until_it_is_started_again(fragile_swarm):
    swarm = fragile_swarm
    storage, orchestrator = swarm.storage, swarm.orchestrator
    configure(swarm, running=True, concurrency=1, models=BROKEN)
    await until(lambda: orchestrator.pause_reason)
    await until(lambda: not orchestrator.active_agent_ids)

    assert not current_settings(storage)[0].running
    _, last = storage.list_agents()
    assert orchestrator.pause_reason == (
        f"Paused after 2 failed agents in a row. Last failure: {last.failure_reason}"
    )
    assert "error: Not logged in" in last.failure_reason

    [agent] = await run_agents(swarm, models=fake("mocked"))
    assert agent.status == AgentStatus.DONE and orchestrator.pause_reason is None


async def test_a_success_resets_the_failures_in_a_row(fragile_swarm):
    swarm = fragile_swarm
    for models in (BROKEN, fake("mocked"), BROKEN):
        await run_agents(swarm, models=models)
    assert swarm.orchestrator.pause_reason is None

    await run_agents(swarm, models=BROKEN)
    assert swarm.orchestrator.pause_reason.startswith("Paused after 2 failed agents in a row.")


async def test_session_that_lingers_after_its_report_is_ended(tmp_path):
    async with serve(tmp_path, end_after_submit_s=0.05) as swarm:
        storage = swarm.storage
        [agent] = await run_agents(swarm, models=fake("linger"))

        assert (agent.status, agent.failure_reason) == (AgentStatus.DONE, None)
        assert storage.get_report(agent.report_id)
        lines = log_lines(storage, agent)
        assert "result" not in {line["type"] for line in lines}
        steps = [line for line in lines if line["type"] == "usage"]
        assert storage.agent_usage(agent.id).cost_usd == pytest.approx(len(steps) * STEP_COST)


async def test_swarm_of_fake_agents_end_to_end(swarm):
    """The milestone check: about ten agents, four at a time, leave a complete record."""
    storage = swarm.storage
    configure(swarm, running=True, concurrency=4, goal="Understand logistic regression.")
    await until(lambda: len(storage.list_reports()) >= 3)
    # Agents that are given a report repeat its direction first, which the checker rejects.
    storage.create_assignment(
        instruction="Follow this report up.",
        probability=1.0,
        max_agents=2,
        report_ids=[storage.list_reports()[0].id],
    )
    await until(lambda: len(storage.list_reports()) >= 10)
    configure(swarm, running=False)
    await until(lambda: not swarm.orchestrator.active_agent_ids)

    agents = storage.list_agents()
    reports = storage.list_reports()
    assert 10 <= len(reports) <= 16 and len(agents) == len(reports)
    assert {agent.status for agent in agents} == {AgentStatus.DONE}
    assert len({agent.type for agent in agents}) > 1

    citations = [c for report in reports for c in storage.citations_from(report.id)]
    assert len({citation.type for citation in citations}) > 1
    for citation in citations:
        entry = {"report": citation.target_id, "type": citation.type}
        back = {"report": citation.source_id, "type": citation.type}
        source = json.loads((storage.report_dir(citation.source_id) / "citations.json").read_text())
        target = json.loads((storage.report_dir(citation.target_id) / "citations.json").read_text())
        assert entry in source["cites"] and back in target["cited_by"]

    for report in reports:
        folder = storage.report_dir(report.id)
        for name in ["report.md", "assets/loss.svg", "code/train.py", "citations.json"]:
            assert (folder / name).is_file(), (report.id, name)
        usage = storage.report_usage(report.id)
        assert usage.cost_usd > 0 and usage.input_tokens > 0 and usage.gpu_mb_seconds > 0

    deliveries = [d for agent in agents for d in storage.deliveries_to_agent(agent.id)]
    assert {d.reason for d in deliveries} >= {DeliveryReason.INITIAL, DeliveryReason.ASSIGNMENT}

    proposals = [p for agent in agents for p in storage.list_proposals(agent.id)]
    assert all(storage.list_proposals(agent.id)[0].verdict for agent in agents)
    rejected = [p for p in proposals if p.verdict == Verdict.DUPLICATE]
    assert rejected and all(p.checker_note and p.closest_report_ids for p in rejected)
    assigned = [agent for agent in agents if storage.assignments_of(agent.id)]
    assert len(assigned) == 2
    for agent in assigned:
        prompt = (storage.logs_dir(agent.id) / PROMPT_FILE).read_text()
        assert "## Message from the human" in prompt
        assert "in particular:\n\nFollow this report up.\n\nThe human picked this report" in prompt
        # A Criticize agent may propose to reproduce the report instead, which is no duplicate.
        verdict = storage.list_proposals(agent.id)[0].verdict
        assert verdict == Verdict.DUPLICATE or agent.spawned_type == "criticize", agent.spawned_type
        assert (storage.logs_dir(agent.id) / "verdict.json").is_file()
    # Only the logs of the agents and their checks are left; the reports hold the rest.
    assert {path.name for agent in agents for path in storage.agent_dir(agent.id).iterdir()} == {
        "logs"
    }


async def test_ended_agents_leave_their_logs_and_what_they_wrote(swarm):
    storage = swarm.storage
    [author] = await run_agents(swarm)
    assert not storage.workspace_dir(author.id).exists()
    assert [path.name for path in storage.agent_dir(author.id).iterdir()] == ["logs"]

    storage.create_assignment(
        instruction="Go on.", probability=1.0, max_agents=1, report_ids=[author.report_id]
    )
    [crashed] = await run_agents(swarm, models=fake("crash"))
    assert crashed.status == AgentStatus.FAILED
    reports = storage.workspace_dir(crashed.id) / "reports"
    assert [folder.name for folder in reports.iterdir()] == [f"{crashed.type}-{crashed.id}"]
    assert not (storage.agent_dir(crashed.id) / "checker").exists()
    assert json.loads((storage.logs_dir(crashed.id) / "verdict.json").read_text())["notes"]

    writer = swarm.orchestrator.launch_overview()
    await until(lambda: not swarm.orchestrator.running_agent_ids)
    assert storage.get_agent(writer.id).report_id
    assert not storage.workspace_dir(writer.id).exists()

    [kept] = await run_agents(swarm, models=fake("mocked"), delete_workspaces=False)
    assert (storage.workspace_dir(kept.id) / "reports" / kept.report_id / "report.md").is_file()


@pytest.mark.parametrize("end", ["stopped", "out of time"])
async def test_a_running_duplicate_check_ends_with_its_agent(tmp_path, end):
    harnesses = {"fake": FakeHarness(), "stuck": FixedHarness("echo session c1; sleep 30")}
    async with serve(tmp_path, harnesses=harnesses) as swarm:
        storage, orchestrator = swarm.storage, swarm.orchestrator
        await run_agents(swarm)  # a report, so that proposals are checked
        budget = {"time_budget_s": 0.5} if end == "out of time" else {}
        configure(swarm, checker_model=ModelRef("stuck", "any"), checker_time_s=60)
        configure(swarm, running=True, concurrency=1, **budget)
        await until(lambda: len(storage.list_agents()) == 2)
        configure(swarm, running=False)
        agent = storage.list_agents()[-1]
        checker_log = storage.logs_dir(agent.id) / "checker.log"
        await until(lambda: checker_log.exists() and checker_log.read_text())
        if end == "stopped":
            await orchestrator.stop_agent(agent.id)
        await until(lambda: storage.get_agent(agent.id).status == AgentStatus.FAILED, timeout=5)

        assert not orchestrator.checker._judging
        assert [p.verdict for p in storage.list_proposals(agent.id)] == [None] * 3
