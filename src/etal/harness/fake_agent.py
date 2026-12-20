#!/usr/bin/env python3
"""A scripted research agent without an LLM, for tests and development. Standard library only.

It plays an agent's whole lifecycle with the real `etal` command, reading its text output as
an LLM agent would; the command is run in this process to save a Python start per turn. It is
started like a harness CLI, in the agent's workspace, with `etal` on `PATH`, `etal_gpu` on
`PYTHONPATH` and `ETAL_URL`/`ETAL_TOKEN` set:

    fake_agent.py --model <behaviour> "<prompt>"
    fake_agent.py --model <behaviour> --resume <session id> "<message>"

The prompt and the message are ignored. Behaviours (`--model`):

    mocked      look at the given reports (fetching a cited or citing one), propose three
                directions, train a tiny logistic regression with a GPU lease, write a valid
                report citing every report it has, submit
    slow        like `mocked`, but sleeps after training (`ETAL_FAKE_SLOW_S` seconds, default 3600)
                with a usage line every tenth of a second; when resumed it skips the sleep
    crash       exits with code 3 after proposing
    bad-report  like `mocked`, but first submits an invalid report, then fixes it and resubmits
    linger      like `mocked`, but does not end after submitting: goes on with a usage line every
                tenth of a second
    checker     not a researcher: the scripted duplicate checker, see `check_duplicates`
    overview    not a researcher: the scripted overview agent, see `write_overview`

Every step is skipped or repeated safely when its result exists, so any behaviour can be
resumed.

The directions are questions drawn from a small pool by the agent id, so agents collide now
and then. An agent that was given reports flocks: its first direction repeats the direction
stated in the first of them, which the checker calls a duplicate. An agent with an even id
whose type's instruction mentions reproducing proposes to reproduce that report instead, and
cites it as `reproduces`.

Output: one JSON object per line on stdout.

    {"type": "session", "session_id": "fake-1a2b3c4d"}      first line; the id to resume with
    {"type": "usage", "input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.006}
                                                            after each step: the running total
                                                            of this run, like `harness.base.Usage`
    {"type": "result", "ok": true, "text": "..."}           last line

The exit code is 0 after a submitted report, 1 with an `"ok": false` result when a step
failed, and 3 without a result line for the scripted crash.
"""

import argparse
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import random
import re
import secrets
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

BEHAVIOURS = ("mocked", "slow", "crash", "bad-report", "linger", "checker", "overview")
SLOW_TICK_S = 0.1
STEP_USAGE = {"input_tokens": 1000, "output_tokens": 200, "cost_usd": 0.006}
CITATION_TYPES = ("builds upon", "relates", "reuses", "explains", "contradicts", "other")
TOPICS = (
    "the learning rate",
    "the weight initialisation scale",
    "label noise",
    "the class imbalance",
    "the number of training points",
    "feature scaling",
    "the number of epochs",
    "L2 regularisation",
)
ASPECTS = ("the loss curve", "the final accuracy", "the speed of convergence", "the weight norm")
DATASETS = ("two Gaussian blobs", "two concentric rings", "two interleaved moons", "a noisy XOR")
REPRODUCE = "Reproduce the loss curve of {report} with a new seed"
REPRODUCED = re.compile(r"Reproduce the loss curve of (\S+) with a new seed$")
DIRECTION_HEADING = "## Direction\n\n"

# The duplicate checker's workspace, as `orchestrator/checker.py` lays it out. The overview
# agent's workspace has the same index, with each report's citations.
CHECK_PROPOSAL, CHECK_INDEX, CHECK_VERDICT = "proposal.json", "index.json", "verdict.json"
OVERVIEW_CITES = 5

TRAIN_CODE = '''\
"""Logistic regression on two generated Gaussian blobs, full-batch gradient descent."""

import json
import math
import random
import sys

from etal_gpu import request_gpu

seed, learning_rate, out = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
device = request_gpu(16)
rng = random.Random(seed)
centres = [-1] * 100 + [1] * 100
points = [(rng.gauss(c, 1.0), rng.gauss(c, 1.0), (c + 1) // 2) for c in centres]
w0 = w1 = bias = 0.0
losses = []
for epoch in range(40):
    g0 = g1 = gb = loss = 0.0
    for x0, x1, label in points:
        p = 1.0 / (1.0 + math.exp(-(w0 * x0 + w1 * x1 + bias)))
        loss -= math.log(p if label else 1.0 - p)
        g0, g1, gb = g0 + (p - label) * x0, g1 + (p - label) * x1, gb + (p - label)
    losses.append(loss / len(points))
    w0 -= learning_rate * g0 / len(points)
    w1 -= learning_rate * g1 / len(points)
    bias -= learning_rate * gb / len(points)
correct = sum((w0 * x0 + w1 * x1 + bias > 0) == bool(label) for x0, x1, label in points)
result = {"seed": seed, "learning_rate": learning_rate, "device": device, "losses": losses}
result["accuracy"] = correct / len(points)
with open(out, "w") as f:
    json.dump(result, f)
'''


class StepFailed(Exception):
    pass


_usage = dict.fromkeys(STEP_USAGE, 0)


def emit(**line: object) -> None:
    print(json.dumps(line), flush=True)


def emit_usage() -> None:
    """Count one more step and print the run's usage so far."""
    for name, amount in STEP_USAGE.items():
        _usage[name] = round(_usage[name] + amount, 6)
    emit(type="usage", **_usage)


_cli = None


def run_etal(args: list[str]) -> subprocess.CompletedProcess:
    """Run the `etal` command found on `PATH` like a shell would, but in this process: the same
    file, arguments and environment, without starting a Python for every turn."""
    global _cli
    if _cli is None:
        path = shutil.which("etal")
        if path is None:
            raise OSError("`etal` is not on PATH")
        loader = importlib.machinery.SourceFileLoader("etal_cli", path)
        _cli = importlib.util.module_from_spec(importlib.util.spec_from_loader("etal_cli", loader))
        loader.exec_module(_cli)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = _cli.main(args)
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        except Exception:
            traceback.print_exc()
            code = 1
    return subprocess.CompletedProcess(["etal", *args], code, out.getvalue(), err.getvalue())


def etal(*args: str, refused_ok: bool = False) -> subprocess.CompletedProcess:
    """Run one `etal` command, as one turn of the agent."""
    try:
        done = run_etal(list(args))
    except OSError as e:
        raise StepFailed(f"cannot run the etal command: {e}") from e
    emit_usage()
    if done.returncode != 0 and not (refused_ok and done.returncode == 1):
        raise StepFailed(f"`etal {args[0]}` exited with {done.returncode}: {done.stderr.strip()}")
    return done


def report_ids(listing: str) -> list[str]:
    return re.findall(r"^([a-z][a-z0-9-]*-[0-9a-f]{6})  ", listing, flags=re.MULTILINE)


def look_around() -> list[str]:
    """List the given reports and fetch one related report, if the first one has any."""
    reports = report_ids(etal("reports").stdout)
    if reports:
        fetchable = re.search(r"etal fetch (\S+?)\]", etal("citations", reports[0]).stdout)
        if fetchable:
            etal("fetch", fetchable.group(1))
    return reports


def stated_direction(report: str) -> str | None:
    """The direction a report says it pursued, if it is a question and not a reproduction."""
    try:
        body = Path("reports", report, "report.md").read_text()
    except OSError:
        return None
    stated = re.search(re.escape(DIRECTION_HEADING) + r"(.+\?)$", body, flags=re.MULTILINE)
    return stated and stated.group(1)


def may_reproduce(instruction: str) -> bool:
    return "reproduc" in instruction.lower()


def directions(agent_id: str, instruction: str, reports: list[str]) -> list[str]:
    rng = random.Random(agent_id)
    pools = (TOPICS, ASPECTS, DATASETS)
    own = [
        f"How does {topic} change {aspect} of logistic regression on {dataset}?"
        for topic, aspect, dataset in zip(*(rng.sample(pool, 3) for pool in pools), strict=True)
    ]
    if not reports:
        return own
    if may_reproduce(instruction) and int(agent_id, 16) % 2 == 0:
        return [REPRODUCE.format(report=reports[0]), *own[:2]]
    read = stated_direction(reports[0])
    return [read, *own[:2]] if read else own


def propose(agent_id: str, instruction: str, reports: list[str]) -> tuple[Path, str | None]:
    """Propose, or collect the stored outcome: the report folder and the accepted direction."""
    outcome = etal("propose", *directions(agent_id, instruction, reports)).stdout
    folder = re.search(r"^Report folder: (\S+)$", outcome, flags=re.MULTILINE).group(1)
    accepted = re.search(r"^Accepted direction [^\n]*\n  (.+)$", outcome, flags=re.MULTILINE)
    return Path(folder), accepted and accepted.group(1)


def train(folder: Path, agent_id: str) -> dict:
    """Write and run the training script, unless its results are already there."""
    results = folder / "assets" / "results.json"
    if not results.exists():
        (folder / "code" / "train.py").write_text(TRAIN_CODE)
        seed = int(agent_id, 16)
        command = [sys.executable, "code/train.py", str(seed), "0.5", "assets/results.json"]
        done = subprocess.run(command, cwd=folder, capture_output=True, text=True)
        emit_usage()
        if done.returncode != 0:
            raise StepFailed(f"training failed: {done.stderr.strip()}")
    return json.loads(results.read_text())


def loss_svg(losses: list[float]) -> str:
    width, height, pad = 320, 200, 30
    top = max(losses)
    span = (top - min(losses)) or 1.0
    points = " ".join(
        f"{pad + i * (width - 2 * pad) / (len(losses) - 1):.1f},"
        f"{pad + (top - loss) / span * (height - 2 * pad):.1f}"
        for i, loss in enumerate(losses)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">\n'
        f'  <rect width="{width}" height="{height}" fill="white"/>\n'
        f'  <polyline points="{points}" fill="none" stroke="#1f77b4" stroke-width="2"/>\n'
        f'  <text x="{pad}" y="18" font-size="12">Training loss per epoch</text>\n'
        "</svg>\n"
    )


def write_report(
    folder: Path, agent_id: str, result: dict, reports: list[str], direction: str | None
) -> None:
    losses = result["losses"]
    (folder / "assets" / "loss.svg").write_text(loss_svg(losses))
    kinds = {r: CITATION_TYPES[i % len(CITATION_TYPES)] for i, r in enumerate(reports)}
    reproduced = REPRODUCED.match(direction or "")
    if reproduced and reproduced.group(1) in kinds:
        kinds[reproduced.group(1)] = "reproduces"
    related = [f"- [{r} ({kind})](../{r}/report.md)" for r, kind in kinds.items()]
    (folder / "report.md").write_text(
        f"# Logistic regression on two Gaussian blobs (fake agent {agent_id})\n\n"
        "## Abstract\n\n"
        f"Full-batch gradient descent with learning rate {result['learning_rate']} lowers the "
        f"loss from {losses[0]:.3f} to {losses[-1]:.3f} in {len(losses)} epochs and reaches "
        f"{result['accuracy']:.0%} training accuracy. One seed.\n\n"
        f"{DIRECTION_HEADING}{direction or 'Follow-up on the closest prior reports.'}\n\n"
        "## Claims\n\n"
        f"1. The loss falls monotonically from {losses[0]:.3f} to {losses[-1]:.3f}. Evidence: "
        "the loss curve below and [the raw losses](assets/results.json). Seeds: 1.\n"
        f"2. The two blobs are separated with {result['accuracy']:.0%} accuracy. Evidence: "
        "[the training script](code/train.py). Seeds: 1.\n\n"
        "![Training loss per epoch](assets/loss.svg)\n\n"
        "## Related work\n\n" + ("\n".join(related) or "None.") + "\n\n"
        "## Reproduction\n\n"
        f"`python code/train.py {result['seed']} {result['learning_rate']} out.json` "
        f"(ran on `{result['device']}`).\n"
    )


def write_bad_report(folder: Path, reports: list[str]) -> None:
    """A report without an abstract, with a missing figure and an untyped citation."""
    citation = f"See [prior work](../{reports[0]}/report.md).\n" if reports else ""
    (folder / "report.md").write_text(
        f"# Unfinished report\n\n![missing figure](assets/missing.png)\n\n{citation}"
    )


def play(behaviour: str, resumed: bool) -> str:
    status = etal("status").stdout
    agent_id = re.search(r"^Agent (\w+), type: ", status, flags=re.MULTILINE).group(1)
    instruction = re.search(r"^Your type's instruction: (.*)$", status, flags=re.MULTILINE)
    reports = look_around()
    folder, direction = propose(agent_id, instruction.group(1) if instruction else "", reports)
    if behaviour == "crash":
        print("fake agent: scripted crash", file=sys.stderr)
        sys.exit(3)
    result = train(folder, agent_id)
    if behaviour == "slow" and not resumed:
        deadline = time.monotonic() + float(os.environ.get("ETAL_FAKE_SLOW_S", "3600"))
        while time.monotonic() < deadline:
            time.sleep(SLOW_TICK_S)
            emit_usage()
    reports = report_ids(etal("reports").stdout)
    refusal = ""
    if behaviour == "bad-report":
        write_bad_report(folder, reports)
        refused = etal("submit", refused_ok=True)
        if refused.returncode != 1 or "Abstract" not in refused.stderr:
            raise StepFailed(f"the bad report was not refused as expected: {refused.stderr}")
        problems = re.findall(r"^  [0-9]+[.] ", refused.stderr, flags=re.MULTILINE)
        refusal = f" (after fixing {len(problems)} problems)"
    write_report(folder, agent_id, result, reports, direction)
    submitted = etal("submit").stdout.splitlines()[0] + refusal
    while behaviour == "linger":
        time.sleep(SLOW_TICK_S)
        emit_usage()
    return submitted


def check_duplicates() -> str:
    """Play the duplicate checker in its workspace and write the verdict file.

    The rule: a direction duplicates every report whose `report.md` contains its text (case
    and white space aside). A direction that starts with "Reproduce" and names a report of the
    index is a reproduction, never a duplicate, if the instruction of the agent's type mentions
    reproducing.
    """

    def squeeze(text: str) -> str:
        return " ".join(text.lower().split())

    proposal = json.loads(Path(CHECK_PROPOSAL).read_text())
    bodies = {
        entry["id"]: squeeze(Path(entry["file"]).read_text())
        for entry in json.loads(Path(CHECK_INDEX).read_text())
    }
    accepted, notes, closest = None, [], []
    for rank, direction in enumerate(proposal["directions"], start=1):
        named = [report for report in bodies if report in direction]
        duplicated = [report for report, body in bodies.items() if squeeze(direction) in body]
        reproducing = may_reproduce(proposal["instruction"]) and direction.startswith("Reproduce")
        if reproducing and named:
            closest += named
            notes.append(f"A deliberate reproduction of {named[0]}.")
        elif duplicated:
            closest += duplicated
            notes.append(f"Asks the same question as {duplicated[0]}.")
            continue
        else:
            notes.append("No report asks this question.")
        accepted = rank
        break
    verdict = {
        "accepted": accepted,
        "notes": notes,
        "closest_reports": list(dict.fromkeys(closest)),
    }
    Path(CHECK_VERDICT).write_text(json.dumps(verdict, indent=1))
    emit_usage()
    return f"accepted direction: {accepted}"


def write_overview() -> str:
    """Play the overview agent: read the index of all reports, fetch the newest one for its
    figure, write an overview that cites the newest reports and reuses the figure, submit."""
    status = etal("status").stdout
    folder = Path(re.search(r"^Report folder: (\S+)$", status, flags=re.MULTILINE).group(1))
    index = json.loads(Path(CHECK_INDEX).read_text())
    newest = index[-OVERVIEW_CITES:][::-1]
    etal("fetch", newest[0]["id"])
    figures = sorted(Path("reports", newest[0]["id"], "assets").glob("*.svg"))

    def link(entry: dict) -> str:
        return f"[{entry['title']} (relates)](../{entry['id']}/report.md)"

    def cited_as(entry: dict, kind: str) -> int:
        return sum(citation["type"] == kind for citation in entry["cited_by"])

    results = [
        f"- {link(entry)}: {cited_as(entry, 'reproduces')} reproduction(s), "
        f"{len(entry['cited_by'])} citing report(s)."
        for entry in newest
    ]
    disputed = [f"- {link(entry)}" for entry in index if cited_as(entry, "contradicts")]
    figure = [
        f"![The figure of {newest[0]['id']}](../{newest[0]['id']}/assets/{path.name})\n"
        for path in figures[:1]
    ]
    (folder / "report.md").write_text(
        f"# Overview of {len(index)} reports\n\n"
        "## Abstract\n\n"
        f"The swarm has written {len(index)} reports, of which {len(disputed)} are "
        "contradicted by another report. Written by the fake overview agent.\n\n"
        "## Established results\n\nThe newest reports:\n\n"
        + "\n".join(results)
        + "\n\n"
        + "\n".join(figure)
        + "\n## Disagreements\n\n"
        + ("\n".join(disputed[:OVERVIEW_CITES]) or "No report contradicts another.")
        + "\n"
    )
    return etal("submit").stdout.splitlines()[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The scripted fake research agent.")
    parser.add_argument("prompt")
    parser.add_argument("--model", choices=BEHAVIOURS, default="mocked")
    parser.add_argument("--resume", metavar="SESSION_ID")
    args = parser.parse_args(argv)
    emit(type="session", session_id=args.resume or f"fake-{secrets.token_hex(4)}")
    try:
        if args.model == "checker":
            text = check_duplicates()
        elif args.model == "overview":
            text = write_overview()
        else:
            text = play(args.model, resumed=args.resume is not None)
    except StepFailed as e:
        emit(type="result", ok=False, text=str(e))
        return 1
    emit(type="result", ok=True, text=text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
