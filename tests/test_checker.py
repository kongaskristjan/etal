"""Tests for the duplicate checker: verdict validation, the scripted fake checker, and how a
check that goes wrong still ends with an accepted direction."""

import asyncio
import dataclasses
import json

import pytest
from test_agent_api import make_agent
from test_harness_session import ScriptHarness

from etal.harness.fake import FakeHarness
from etal.orchestrator.checker import (
    CHECKER_DIR,
    CHECKER_LOG,
    CHECKER_PROMPT_FILE,
    CheckEnded,
    CheckResult,
    SessionChecker,
    VerdictError,
    parse_verdict,
)
from etal.orchestrator.sessions import SANDBOX_MARGIN_S
from etal.sandbox.subprocess import SubprocessSandbox
from etal.settings import AgentType, ModelRef, Settings
from etal.storage import AgentStatus, Storage

pytestmark = pytest.mark.anyio

REPORTS = {"compound-aaaaaa", "criticize-bbbbbb"}
LR = "How does the learning rate change the loss curve?"
NOISE = "How does label noise change the final accuracy?"
SEEDS = "How does the seed change the weight norm?"


def verdict(**changes):
    valid = {"accepted": 2, "notes": ["Same.", " New. "], "closest_reports": ["compound-aaaaaa"]}
    return json.dumps(valid | changes)


def test_valid_verdicts():
    assert parse_verdict(verdict(), 3, REPORTS) == CheckResult(
        2, ("Same.", "New."), ("compound-aaaaaa",)
    )
    accepted_first = verdict(accepted=1, notes=["New.", "extra"], closest_reports=[])
    assert parse_verdict(accepted_first, 3, REPORTS) == CheckResult(1, ("New.",), ())
    none = verdict(accepted=None, notes=["a", "b", "c"], closest_reports=[*sorted(REPORTS)] * 2)
    assert parse_verdict(none, 3, REPORTS) == CheckResult(
        None, ("a", "b", "c"), tuple(sorted(REPORTS))
    )


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("{not json", "it is not valid JSON"),
        ("[1]", "it must hold one JSON object."),
        (verdict(accepted=4), '"accepted" must be a rank from 1 to 3, or null'),
        (verdict(accepted=True), '"accepted" must be a rank'),
        (verdict(accepted="2"), '"accepted" must be a rank'),
        (verdict(notes=["Same."]), "one sentence for each of the 2 directions you judged"),
        (verdict(accepted=None), "one sentence for each of the 3 directions you judged"),
        (verdict(notes=["Same.", " "]), '"notes" must be a list'),
        (verdict(closest_reports="compound-aaaaaa"), '"closest_reports" must be a list'),
        (verdict(closest_reports=["compound-cccccc"]), "do not exist: compound-cccccc"),
        (verdict(closest_reports=[]), "must name at least one report"),
    ],
)
def test_invalid_verdicts(text, problem):
    with pytest.raises(VerdictError, match=problem):
        parse_verdict(text, 3, REPORTS)


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path / "data") as storage:
        yield storage


def add_report(storage, tmp_path, text):
    author = make_agent(storage, type="independent", status=AgentStatus.DONE)
    report_id = f"independent-{author.id}"
    folder = tmp_path / "drafts" / report_id
    folder.mkdir(parents=True)
    (folder / "report.md").write_text(
        f"# Report\n\n## Abstract\n\nShort.\n\n## Direction\n\n{text}\n"
    )
    storage.store_report(
        folder, report_id=report_id, type="independent", title="Report", abstract="Short.",
        agent_id=author.id, move=True,
    )  # fmt: skip
    return report_id


TIME_LIMITS = []


class RecordingSandbox(SubprocessSandbox):
    async def start(self, workspace, env, time_limit):
        TIME_LIMITS.append(time_limit)
        await super().start(workspace, env, time_limit)


def make_checker(storage, harness, **settings):
    settings = dataclasses.replace(Settings(), **settings)
    return SessionChecker(
        storage,
        {"fake": FakeHarness(), "script": harness},
        lambda billing: RecordingSandbox(interrupt_grace=0.05),
        lambda: settings,
    )


class VerdictHarness(ScriptHarness):
    """Ignores the prompt: each run writes the next of the given verdict texts (None: no file)
    and then runs `then`."""

    def __init__(self, *verdicts, then="echo result"):
        self.verdicts = list(verdicts)
        self.then = then
        self.messages = []
        self.models = []

    def start_command(self, prompt, model):
        self.models.append(model)
        text = self.verdicts.pop(0)
        write = "" if text is None else 'printf %s "$1" > verdict.json;'
        return [
            "sh",
            "-c",
            f"echo session s1; echo usage 10 5; {write} {self.then}",
            "sh",
            text or "",
        ]

    def resume_command(self, session_id, message, model):
        self.messages.append(message)
        return self.start_command(message, model)


SCRIPTED = {"checker_model": ModelRef("script", "claude-opus-5")}


async def test_fake_checker_accepts_rejects_and_falls_back(storage, tmp_path):
    checker = make_checker(storage, None)
    agent = make_agent(storage)
    assert await checker.check(agent, [LR, NOISE, SEEDS]) == CheckResult(
        1, ("Accepted without a check: there are no reports yet.",)
    )
    assert not (storage.agent_dir(agent.id) / CHECKER_DIR).exists()

    lr = add_report(storage, tmp_path, LR.upper())
    noise = add_report(storage, tmp_path, NOISE.replace(" ", "\n"))
    assert (await checker.check(agent, [SEEDS, LR, NOISE])).accepted_rank == 1
    second = await checker.check(agent, [LR, SEEDS, NOISE])
    assert second == CheckResult(
        2, (f"Asks the same question as {lr}.", "No report asks this question."), (lr,)
    )
    fallback = await checker.check(agent, [NOISE, LR, NOISE])
    assert (fallback.accepted_rank, fallback.closest_report_ids) == (None, (noise, lr))
    assert len(fallback.notes) == 3

    assert storage.agent_usage(agent.id).cost_usd == pytest.approx(3 * 0.006)
    assert (storage.logs_dir(agent.id) / CHECKER_LOG).read_text().count('"result"') == 3
    assert TIME_LIMITS[-1] == Settings().checker_time_s + SANDBOX_MARGIN_S


async def test_reproduction_is_not_a_duplicate_if_the_type_instruction_allows_it(storage, tmp_path):
    types = (
        AgentType("replicate", "Repeat key results: you may reproduce them.", weight=1),
        AgentType("criticize", "Test prior claims.", weight=1),
    )
    checker = make_checker(storage, None, agent_types=types, fallback_type="criticize")
    lr = add_report(storage, tmp_path, LR)
    reproduction = f"Reproduce the loss curve of {lr} with a new seed"
    add_report(storage, tmp_path, reproduction)

    replicator = make_agent(storage, type="replicate")
    result = await checker.check(replicator, [reproduction, LR, NOISE])
    assert (result.accepted_rank, result.closest_report_ids) == (1, (lr,))
    prompt = (storage.logs_dir(replicator.id) / CHECKER_PROMPT_FILE).read_text()
    assert (
        "Proposed by an agent of type replicate. Its type's instruction: Repeat key results: "
        "you may reproduce them.\n\nIts directions, best first:\n\n1. Reproduce" in prompt
    )
    critic = make_agent(storage, type="criticize")
    assert (await checker.check(critic, [reproduction, LR, NOISE])).accepted_rank == 3


async def test_unusable_verdict_gets_one_resume(storage, tmp_path):
    report = add_report(storage, tmp_path, LR)
    agent = make_agent(storage)
    good = json.dumps({"accepted": None, "notes": ["a", "b", "c"], "closest_reports": [report]})
    harness = VerdictHarness('{"accepted": 7}', good)

    result = await make_checker(storage, harness, **SCRIPTED).check(agent, [LR, NOISE, SEEDS])

    assert result == CheckResult(None, ("a", "b", "c"), (report,))
    assert harness.models == [SCRIPTED["checker_model"]] * 2
    requested = json.loads((storage.logs_dir(agent.id) / "checker-model.json").read_text())
    assert requested == dataclasses.asdict(SCRIPTED["checker_model"])
    [message] = harness.messages
    assert '"accepted" must be a rank from 1 to 3' in message
    usage = storage.agent_usage(agent.id)
    assert (usage.input_tokens, usage.output_tokens) == (20, 10) and usage.cost_usd > 0


@pytest.mark.parametrize(
    ("verdicts", "then", "time_limit", "reason"),
    [
        ([None, "[]"], "echo result", 60, "its verdict.json was not usable: it must hold one"),
        ([None, None], "echo result", 60, "its verdict.json was not usable: the file does not"),
        ([None], "exit 3", 60, "the script session crashed with exit status 3"),
        ([None], "echo result no login", 60, "the script session reported an error: no login"),
        ([None], "sleep 30", 0.05, "it took longer than 0 s"),
    ],
)
async def test_failed_check_accepts_the_first_direction(
    storage, tmp_path, verdicts, then, time_limit, reason
):
    add_report(storage, tmp_path, LR)
    harness = VerdictHarness(*verdicts, then=then)
    checker = make_checker(storage, harness, **SCRIPTED, checker_time_s=time_limit)

    result = await checker.check(make_agent(storage), [LR, NOISE, SEEDS])

    assert result.accepted_rank == 1 and result.closest_report_ids == ()
    [note] = result.notes
    assert note.startswith("Accepted without a duplicate check, because the check failed: ")
    assert reason in note


@pytest.mark.parametrize("how", ["end", "close"])
async def test_a_running_check_can_be_ended(storage, tmp_path, how):
    add_report(storage, tmp_path, LR)
    harness = VerdictHarness(None, then="sleep 30")
    checker = make_checker(storage, harness, **SCRIPTED)
    agent = make_agent(storage)
    check = asyncio.create_task(checker.check(agent, [LR, NOISE, SEEDS]))
    while harness.verdicts:
        await asyncio.sleep(0.001)

    await (checker.end(agent.id) if how == "end" else checker.close())

    with pytest.raises(CheckEnded):
        await check
