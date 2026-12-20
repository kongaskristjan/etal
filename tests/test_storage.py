"""Tests for the storage client: the SQLite index and the report and agent folders."""

import re
import sqlite3

import pytest

from etal.storage import (
    AgentStatus,
    Citation,
    CitationType,
    DeliveryReason,
    OutdatedDataDir,
    SpecialType,
    Storage,
    Usage,
    Verdict,
)


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "data") as storage:
        yield storage


def make_agent(storage, type="compound", **overrides):
    values = {"harness": "fake", "model": "fake-1", "cost_budget_usd": 1.0, "time_budget_s": 60.0}
    return storage.create_agent(type=type, **(values | overrides))


def make_report(storage, tmp_path, agent=None, citations=(), **overrides):
    """Store a minimal report folder, authored by a fresh agent unless one is given."""
    agent = agent or make_agent(storage)
    source = tmp_path / f"source-{agent.id}"
    (source / "assets").mkdir(parents=True, exist_ok=True)
    (source / "code" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (source / "report.md").write_text("# Title\n")
    values = {
        "report_id": f"{agent.type}-{agent.id}",
        "type": agent.type,
        "title": "Title",
        "abstract": "Abstract",
        "agent_id": agent.id,
    }
    return storage.store_report(source, citations=citations, **(values | overrides))


def test_agent_lifecycle(storage):
    agent = make_agent(storage, type="independent", human_message="try sparsity")
    assert re.fullmatch(r"[0-9a-f]{6}", agent.id)
    assert agent.status is AgentStatus.QUEUED
    assert storage.workspace_dir(agent.id).is_dir()
    assert storage.logs_dir(agent.id).is_dir()
    assert storage.get_agent_by_token(agent.api_token) == agent
    assert storage.get_agent_by_token("wrong") is None

    started = storage.update_agent(agent.id, status=AgentStatus.STARTING, session_id="s1")
    assert started.started_at is not None and started.finished_at is None

    fallen_back = storage.update_agent(agent.id, type="compound")
    assert (fallen_back.type, fallen_back.spawned_type) == ("compound", "independent")

    failed = storage.update_agent(agent.id, status=AgentStatus.FAILED, failure_reason="boom")
    assert failed.finished_at is not None
    assert storage.list_agents(AgentStatus.FAILED) == [failed]
    assert storage.list_agents(AgentStatus.QUEUED, AgentStatus.DONE) == []

    with pytest.raises(ValueError):
        storage.update_agent(agent.id, api_token="stolen")
    with pytest.raises(KeyError):
        storage.update_agent("000000", status=AgentStatus.DONE)


def test_fail_interrupted_agents(storage):
    agents = {status: make_agent(storage, status=status) for status in AgentStatus}
    done_before = storage.update_agent(agents[AgentStatus.DONE].id, status=AgentStatus.DONE)

    interrupted = storage.fail_interrupted_agents()

    assert len(interrupted) == len(AgentStatus) - 2
    for agent_id in interrupted:
        agent = storage.get_agent(agent_id)
        assert agent.status is AgentStatus.FAILED
        assert agent.finished_at and agent.failure_reason
    assert storage.get_agent(done_before.id) == done_before
    assert storage.get_agent(agents[AgentStatus.FAILED].id).failure_reason is None
    assert storage.fail_interrupted_agents() == []


def test_store_report_and_citations_in_both_directions(storage, tmp_path):
    seed = make_report(
        storage,
        tmp_path / "seed",
        report_id="seed-5eed00",
        type=SpecialType.SEED,
        agent_id=None,
        give_to_all=True,
    )
    base = make_report(storage, tmp_path)
    author = make_agent(storage, type="criticize")
    report = make_report(
        storage,
        tmp_path,
        agent=author,
        citations=[
            (base.id, CitationType.CONTRADICTS),
            (base.id, CitationType.REUSES),
            (seed.id, "relates"),
        ],
    )

    assert seed.agent_id is None and seed.boost == 1.0 and seed.give_to_all
    assert (seed.type, report.type) == (SpecialType.SEED, "criticize")
    assert report.type == "criticize" and not report.give_to_all
    assert not storage.set_report_give_to_all(seed.id, False).give_to_all
    seed = storage.get_report(seed.id)
    assert (storage.report_dir(report.id) / "report.md").read_text() == "# Title\n"
    assert (storage.report_dir(report.id) / "assets").is_dir()
    assert (storage.report_dir(report.id) / "code").is_dir()
    assert not (storage.report_dir(report.id) / "code" / "__pycache__").exists()
    assert (tmp_path / f"source-{author.id}").exists()
    assert storage.get_agent(author.id).report_id == report.id
    assert storage.list_reports() == [seed, base, report]

    assert storage.citations_from(report.id) == [
        Citation(report.id, base.id, CitationType.CONTRADICTS),
        Citation(report.id, base.id, CitationType.REUSES),
        Citation(report.id, seed.id, CitationType.RELATES),
    ]
    assert storage.citations_to(seed.id) == [Citation(report.id, seed.id, CitationType.RELATES)]
    assert storage.citations_to(report.id) == storage.citations_from(seed.id) == []

    overview = make_report(storage, tmp_path, agent=make_agent(storage, type=SpecialType.OVERVIEW))
    assert storage.list_reports()[-1] == overview
    assert storage.list_research_reports() == [seed, base, report]


def test_store_report_can_move_the_source(storage, tmp_path):
    agent = make_agent(storage)
    report = make_report(storage, tmp_path, agent=agent, move=True)
    assert (storage.report_dir(report.id) / "report.md").is_file()
    assert not (tmp_path / f"source-{agent.id}").exists()


def test_store_report_is_all_or_nothing(storage, tmp_path):
    agent = make_agent(storage)
    with pytest.raises(sqlite3.IntegrityError):
        make_report(storage, tmp_path, agent=agent, citations=[("compound-nosuch", "relates")])
    report_id = f"compound-{agent.id}"
    assert storage.get_report(report_id) is None
    assert not storage.report_dir(report_id).exists()
    assert storage.get_agent(agent.id).report_id is None

    with pytest.raises(FileNotFoundError):
        storage.store_report(
            tmp_path / "missing", report_id=report_id, type=agent.type, title="T", abstract="A"
        )
    assert storage.get_report(report_id) is None

    make_report(storage, tmp_path, agent=agent)
    with pytest.raises(FileExistsError):
        make_report(storage, tmp_path, agent=agent)


def test_report_summaries_count_relationships(storage, tmp_path):
    old = make_report(storage, tmp_path)
    reader = make_agent(storage, model="fake-2")
    assert storage.record_delivery(reader.id, old.id, DeliveryReason.INITIAL)
    assert not storage.record_delivery(reader.id, old.id, DeliveryReason.CITATION)
    middle = make_report(
        storage,
        tmp_path,
        agent=reader,
        citations=[(old.id, CitationType.BUILDS_UPON), (old.id, CitationType.REUSES)],
    )
    critic = make_agent(storage, type="criticize")
    storage.record_delivery(critic.id, old.id, DeliveryReason.INITIAL)
    storage.record_delivery(critic.id, middle.id, DeliveryReason.CITATION)
    new = make_report(
        storage,
        tmp_path,
        agent=critic,
        citations=[(old.id, CitationType.REUSES), (middle.id, CitationType.CONTRADICTS)],
    )
    storage.record_delivery(make_agent(storage).id, new.id, DeliveryReason.ASSIGNMENT)
    storage.set_report_boost(middle.id, 2.5)

    summaries = {summary.id: summary for summary in storage.list_report_summaries()}

    assert list(summaries) == [old.id, middle.id, new.id]
    counts = {
        report_id: (s.cites, s.cited_by, s.cited_by_type, s.read, s.read_by)
        for report_id, s in summaries.items()
    }
    assert counts == {
        old.id: (0, 2, {CitationType.BUILDS_UPON: 1, CitationType.REUSES: 2}, 0, 2),
        middle.id: (1, 1, {CitationType.CONTRADICTS: 1}, 1, 1),
        new.id: (2, 0, {}, 2, 1),
    }
    assert summaries[middle.id].author_model == "fake-2"
    assert summaries[middle.id].boost == 2.5
    assert [d.reason for d in storage.deliveries_to_agent(critic.id)] == ["initial", "citation"]
    assert [d.agent_id for d in storage.deliveries_of_report(old.id)] == [reader.id, critic.id]


def test_usage_totals_per_agent_and_report(storage, tmp_path):
    busy, idle = make_agent(storage), make_agent(storage)
    report = make_report(storage, tmp_path, agent=busy)
    seed = make_report(storage, tmp_path / "seed", report_id="independent-seed00", agent_id=None)
    storage.log_usage(busy.id, Usage(input_tokens=100, output_tokens=20, cost_usd=0.5))
    storage.log_usage(
        busy.id,
        Usage(10, 5, cache_read_tokens=300, cache_write_tokens=40, cost_usd=0.25, gpu_mb_seconds=8),
    )
    other = make_agent(storage)
    storage.log_usage(other.id, Usage(output_tokens=7))

    total = Usage(110, 25, 300, 40, 0.75, 8.0)
    assert storage.agent_usage(busy.id) == total
    assert storage.report_usage(report.id) == total
    assert storage.agent_usage(idle.id) == storage.report_usage(seed.id) == Usage()
    assert storage.usage_by_agent() == {busy.id: total, other.id: Usage(output_tokens=7)}
    assert storage.total_usage() == Usage(110, 32, 300, 40, 0.75, 8.0)


def test_proposals_and_checker_verdicts(storage, tmp_path):
    prior = make_report(storage, tmp_path)
    agent = make_agent(storage)
    proposals = storage.add_proposals(agent.id, ["prune heads", "wider layers", "new optimiser"])
    assert [(p.rank, p.direction, p.verdict) for p in proposals] == [
        (1, "prune heads", None),
        (2, "wider layers", None),
        (3, "new optimiser", None),
    ]

    storage.set_proposal_verdict(
        agent.id, 1, Verdict.DUPLICATE, note="already pruned", closest_report_ids=[prior.id]
    )
    storage.set_proposal_verdict(agent.id, 2, Verdict.ACCEPTED)

    first, second, third = storage.list_proposals(agent.id)
    assert (first.verdict, first.checker_note, first.closest_report_ids) == (
        Verdict.DUPLICATE,
        "already pruned",
        (prior.id,),
    )
    assert (second.verdict, second.closest_report_ids) == (Verdict.ACCEPTED, ())
    assert third.verdict is None
    with pytest.raises(KeyError):
        storage.set_proposal_verdict(agent.id, 9, Verdict.ACCEPTED)


def test_assignments_count_their_agents_until_their_maximum_or_a_stop(storage):
    capped = storage.create_assignment(
        instruction="check the baseline", probability=1.0, max_agents=2, report_ids=["r-1"]
    )
    open_ended = storage.create_assignment(
        instruction="go on", probability=0.25, agent_type="compound"
    )
    assert (capped.received, capped.report_ids, capped.agent_type) == (0, ("r-1",), None)
    first, second = make_agent(storage), make_agent(storage)

    storage.record_received(first.id, [capped.id, open_ended.id])
    storage.record_received(second.id, [capped.id])

    assert storage.get_assignment(capped.id).full
    assert storage.active_assignments() == [storage.get_assignment(open_ended.id)]
    assert storage.assignments_of(first.id) == storage.list_assignments()
    assert storage.assignment_ids_by_agent() == {
        first.id: [capped.id, open_ended.id],
        second.id: [capped.id],
    }
    by_assignment = storage.agents_by_assignment()
    assert [agent.id for agent in by_assignment[capped.id]] == [first.id, second.id]
    assert [agent.id for agent in by_assignment[open_ended.id]] == [first.id]

    raised = storage.change_assignment(capped.id, probability=0.5, max_agents=None)
    assert (raised.probability, raised.max_agents, raised.active) == (0.5, None, True)
    stopped = storage.stop_assignment(open_ended.id)
    assert stopped.stopped_at and not stopped.active and stopped.received == 1
    assert storage.stop_assignment(open_ended.id).stopped_at == stopped.stopped_at
    assert storage.stop_assignment(99) is None


def test_settings_revisions(storage):
    assert storage.latest_settings_revision() is None
    first = storage.add_settings_revision({"concurrency": 2})
    second = storage.add_settings_revision({"concurrency": 4, "models": ["a", "b"]})

    assert storage.latest_settings_revision() == second
    assert storage.get_settings_revision(first.id).document == {"concurrency": 2}
    assert storage.get_settings_revision(999) is None
    assert storage.list_settings_revisions() == [first, second]
    assert make_agent(storage, settings_revision_id=second.id).settings_revision_id == second.id


def test_reopening_keeps_the_data(tmp_path):
    with Storage(tmp_path) as storage:
        agent = make_agent(storage)
        report = make_report(storage, tmp_path, agent=agent)
        revision = storage.add_settings_revision({"concurrency": 2})
        agent = storage.get_agent(agent.id)

    with Storage(tmp_path) as reopened:
        assert reopened.get_agent(agent.id) == agent
        assert reopened.get_report(report.id) == report
        assert reopened.latest_settings_revision() == revision
        assert reopened.report_dir(report.id).is_dir()
        with pytest.raises(sqlite3.IntegrityError):
            reopened.record_delivery("nosuch", report.id, DeliveryReason.INITIAL)


def test_a_data_directory_of_another_version_is_refused(tmp_path):
    data_dir = tmp_path / "data"
    Storage(data_dir).close()
    Storage(data_dir).close()  # the stamp of this version
    with Storage(data_dir) as storage:
        storage.db.execute("PRAGMA user_version = 1")
    with pytest.raises(OutdatedDataDir, match="new DATA_DIR"):
        Storage(data_dir)


def test_an_unstamped_database_with_tables_is_refused(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    with sqlite3.connect(data_dir / "etal.db") as db:
        db.execute("CREATE TABLE agents (id TEXT PRIMARY KEY, assignment_id INTEGER)")
    with pytest.raises(OutdatedDataDir, match=str(data_dir)):
        Storage(data_dir)
