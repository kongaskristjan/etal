#!/usr/bin/env python3
"""The `etal` command: a research agent's link to the et al. orchestrator. Standard library only.

Shipped into the sandbox as a single executable file named `etal`. It calls the orchestrator's
agent API at `ETAL_URL` with the bearer token `ETAL_TOKEN` and prints short plain text.

Exit codes: 0 done, 1 refused (the reason and what to do next are on stderr), 2 wrong usage,
3 the orchestrator could not be reached.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import select
import sys
import urllib.parse

HELP = """\
Your link to the research orchestrator. Run it from your workspace directory.

Commands:
  etal status              Who you are, your direction and your report folder
  etal reports             List the prior reports you were given, with their abstracts
  etal citations <report>  Show what a report cites and which reports cite it
  etal fetch <report>      Get a cited or citing report copied into reports/
  etal propose "<direction 1>" "<direction 2>" "<direction 3>"
                           Propose ranked research directions; waits for the accepted one
  etal submit              Submit your finished report
  etal <command> --help    Details of a command

Your work has five steps:
  1. Look around  `etal status` shows who you are. `etal reports` lists the
                  prior reports you were given; read them in reports/<report id>/report.md.
                  `etal citations <report>` shows related reports, `etal fetch <report>`
                  gets one of them.
  2. Propose      etal propose "<direction 1>" "<direction 2>" "<direction 3>"
                  Waits, possibly for minutes, and prints the one direction you must pursue.
  3. Research     Run your experiments. If `etal status` shows a GPU memory limit, a training
                  script reserves its GPU memory first (in MB, up to that limit) and waits
                  until that much is free:
                      from etal_gpu import request_gpu
                      device = request_gpu(4000)  # a torch device, eg. "cuda:0"
  4. Write        report.md, assets/ and code/ in your report folder, which `etal propose`
                  and `etal status` name. `etal submit --help` describes the format.
  5. Submit       `etal submit`. Fix the problems it lists and submit again until it is
                  accepted. Then you are finished: stop.

If you have a budget, every command prints what is left of it. Any command is safe to run
again.
"""

PROPOSE_HELP = """\
Propose 3 to 5 research directions, best first. Each direction is one quoted argument: a
question and how you would investigate it, understandable on its own.

The orchestrator compares them with all prior research, including reports you were not given,
and accepts your first direction that is not a duplicate. The command waits for that decision,
which can take several minutes, then prints the direction you must pursue and your report
folder. If all your directions are duplicates you continue as a Compound agent instead: the
closest prior reports are copied into reports/ for you to build on.

You propose once; a proposal cannot be changed. If the command is cut off (eg. by a timeout
of your shell tool), run it again unchanged: it goes on waiting for the same decision.

A Criticize agent may propose to reproduce a result: a direction that says so and names the
report (eg. "Reproduce the warmup result of compound-1a2b3c with 5 new seeds") is not a
duplicate. Cite that report with the type `reproduces` in your report.
"""

SUBMIT_HELP = """\
Submit the report in your report folder, reports/<your report id>/ (see `etal status`):

  report.md  Starts with `# Title`, followed by a `## Abstract` section. List your claims,
             each with its evidence and the number of seeds behind it.
  assets/    Figures and other generated files. Show a figure with a relative image link:
             ![loss curves](assets/loss.png)
  code/      The code that reproduces your results.

Cite another report with a relative link whose text ends in the citation type in brackets:
  [the baseline run (builds upon)](../<report id>/report.md)
The types are: builds upon, reproduces, contradicts, explains, reuses, relates, other.

If the report has problems they are listed and nothing is stored: fix them and run
`etal submit` again. Once it is accepted you are finished and must stop working.
"""

PROPOSE_EXAMPLE = 'etal propose "<direction 1>" "<direction 2>" "<direction 3>"'
WAIT_NOTE = (
    "Waiting for the orchestrator to check your directions against prior research; this can "
    "take several minutes. If this command is cut off, run it again unchanged: it goes on "
    "waiting for the same decision."
)


class Failure(Exception):
    """Ends the command with an exit code and a message for stderr."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def call(method: str, path: str, body: dict | None = None, blocking: bool = False) -> dict:
    """Call the agent API and return its JSON reply; raises Failure if it refuses or is down.

    A blocking call has no timeout and tells the agent that it is waiting.
    """
    try:
        base = os.environ["ETAL_URL"]
        token = os.environ["ETAL_TOKEN"]
    except KeyError as e:
        raise Failure(
            3, f"{e.args[0]} is not set. This command only works inside an et al. agent sandbox."
        ) from None
    url = urllib.parse.urlsplit(base)
    https = url.scheme == "https"
    connection_class = http.client.HTTPSConnection if https else http.client.HTTPConnection
    connection = connection_class(url.netloc, timeout=None if blocking else 120)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    try:
        connection.request(
            method,
            url.path.rstrip("/") + "/agent-api" + path,
            None if body is None else json.dumps(body),
            headers,
        )
        if blocking and not select.select([connection.sock], [], [], 2.0)[0]:
            print(WAIT_NOTE, file=sys.stderr, flush=True)
        response = connection.getresponse()
        raw = response.read()
    except (OSError, http.client.HTTPException) as e:
        raise Failure(
            3,
            f"cannot reach the orchestrator at {base} ({e}). This is not caused by your work. "
            "Wait a minute and run the same command again; repeating a command is safe.",
        ) from None
    finally:
        connection.close()
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if response.status >= 400 or not isinstance(data, dict):
        detail = data.get("detail") if isinstance(data, dict) else None
        if not isinstance(detail, str):
            detail = (
                f"the orchestrator answered HTTP {response.status}. Wait a minute and run the "
                "same command again."
            )
        raise Failure(1, detail)
    return data


def duration(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def budget_line(reply: dict, finished: bool = False) -> str:
    """What is left of the agent's cost and time budget; empty if it has neither."""
    budget = reply["budget"]
    parts, left = [], []
    if budget["cost_budget_usd"] is not None:
        parts.append(f"${budget['cost_left_usd']:.2f} of ${budget['cost_budget_usd']:.2f}")
        left.append(budget["cost_left_usd"])
    if budget["time_budget_s"] is not None:
        parts.append(f"{duration(budget['time_left_s'])} of {duration(budget['time_budget_s'])}")
        left.append(budget["time_left_s"])
    if not parts:
        return ""
    amounts = ", ".join(parts)
    if finished or all(amount > 0 for amount in left):
        return f"Budget left: {amounts}."
    return (
        f"Budget left: none ({amounts}). Finish now: write the report from what you have "
        "and run `etal submit`."
    )


def print_budget(reply: dict, finished: bool = False) -> None:
    if line := budget_line(reply, finished):
        print(line)


def report_folder_lines(reply: dict) -> list[str]:
    return [
        f"Report folder: {reply['report_folder']}",
        "Write report.md there, with figures in assets/ and code in code/ "
        "(`etal submit --help` describes the format). When it is done, run `etal submit`.",
    ]


def cmd_status(args: argparse.Namespace) -> int:
    reply = call("GET", "/status")
    finished = reply["status"] in ("done", "failed")
    print(f"Agent {reply['agent_id']}, type: {reply['type']}")
    if reply["status"] == "failed":
        print(f"The orchestrator has stopped this agent ({reply['failure_reason']}). Stop working.")
    elif reply["submitted_report"]:
        print(f"Your report {reply['submitted_report']} is submitted. You are finished: stop.")
    elif reply["type"] == "overview":
        print(
            "Task: write the overview of the swarm's reports. You propose no direction and run "
            "no experiments.\nindex.json lists every report and reports/<report id>/report.md "
            "is its text; `etal fetch <report id>` adds the figures and code of any report."
        )
        print("\n".join(report_folder_lines(reply)))
    elif reply["proposal"] == "not_proposed":
        print(f"Direction: none yet. Look around, then run: {PROPOSE_EXAMPLE}")
        if reply["type"] == "criticize":
            print(
                "As a Criticize agent you may propose to reproduce a result: say so in the "
                "direction and name the report."
            )
        print("Report folder: named once your direction is accepted.")
    elif reply["proposal"] == "checking":
        print(
            "Direction: your proposal is being checked. Run your `etal propose` command again "
            "to wait for the decision."
        )
    else:
        if reply["proposal"] == "accepted":
            print(f"Direction (accepted): {reply['direction']}")
        else:
            print(
                "Direction: none accepted, because all your directions duplicate prior "
                "research. Build on the reports you were given instead (`etal reports`): run "
                "follow-up experiments that explain or improve their results."
            )
        print("\n".join(report_folder_lines(reply)))
    if not finished and reply["type"] != "overview":
        if reply["gpu_limit_mb"] is None:
            print("GPU: none on this node. Run your experiments on the CPU.")
        else:
            print(
                f"GPU memory limit: {reply['gpu_limit_mb']} MB. In a training script: "
                "from etal_gpu import request_gpu; device = request_gpu(<MB>)"
            )
    print_budget(reply, finished)
    return 0


def cmd_reports(args: argparse.Namespace) -> int:
    reply = call("GET", "/reports")
    reports = reply["reports"]
    if not reports:
        print("You have no prior reports.")
    else:
        print(
            f"You have {len(reports)} prior report(s). Each is a folder reports/<report id>/ "
            "with report.md, assets/, code/ and citations.json."
        )
    for report in reports:
        print(f"\n{report['id']}  {report['title']}")
        for line in report["abstract"].splitlines():
            print(f"    {line}")
    print()
    print_budget(reply)
    return 0


def cmd_citations(args: argparse.Namespace) -> int:
    reply = call("GET", f"/reports/{urllib.parse.quote(args.report, safe='')}/citations")
    print(f"{reply['report']}  {reply['title']}")
    for heading, key in (("It cites:", "cites"), ("It is cited by:", "cited_by")):
        print(heading)
        for entry in reply[key]:
            where = (
                f"you have it in reports/{entry['report']}/"
                if entry["have"]
                else f"get it with: etal fetch {entry['report']}"
            )
            print(f"  {entry['report']} ({entry['type']})  {entry['title']}  [{where}]")
        if not reply[key]:
            print("  nothing")
    print_budget(reply)
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    reply = call("POST", f"/reports/{urllib.parse.quote(args.report, safe='')}/fetch")
    if reply["already_had"]:
        print(f"You already have report {reply['report']} in {reply['folder']}")
    else:
        print(f"Report {reply['report']} is now in {reply['folder']} (start with report.md).")
    print(f"Title: {reply['title']}")
    print_budget(reply)
    return 0


def cmd_propose(args: argparse.Namespace) -> int:
    reply = call("POST", "/propose", {"directions": args.directions}, blocking=True)
    if reply["repeated"]:
        print("You had already proposed, and a proposal cannot be changed. Its outcome:")
    duplicates = [
        f"  #{p['rank']} {p['direction'][:70]}: {p['note'] or 'duplicate'}"
        for p in reply["proposals"]
        if p["verdict"] == "duplicate"
    ]
    if reply["proposal"] == "accepted":
        rank = next(p["rank"] for p in reply["proposals"] if p["verdict"] != "duplicate")
        print(f"Accepted direction (your #{rank}):")
        print(f"  {reply['direction']}")
        if duplicates:
            print("Not accepted, as they duplicate prior research:")
            print("\n".join(duplicates))
        print("\nResearch the accepted direction now, and only that one.")
    else:
        print("None of your directions is accepted: they all duplicate prior research.")
        print("\n".join(duplicates))
        print(
            "\nYou are now a Compound agent. Drop your directions and build on the closest "
            "prior reports instead: read them, then run follow-up experiments that explain or "
            "improve their results."
        )
        for report in reply["closest_reports"]:
            print(f"  {report['id']}  {report['title']}")
        print("They are in reports/<report id>/; `etal reports` shows their abstracts.")
    print("\n".join(report_folder_lines(reply)))
    print_budget(reply)
    return 0


def cmd_submit(args: argparse.Namespace) -> int:
    reply = call("POST", "/submit")
    if not reply["accepted"]:
        problems = "\n".join(f"  {n}. {p}" for n, p in enumerate(reply["problems"], start=1))
        raise Failure(
            1,
            f"your report is not accepted yet. Fix these problems in {reply['folder']} and run "
            f"`etal submit` again:\n{problems}\n{budget_line(reply)}".rstrip(),
        )
    already = "was already" if reply["repeated"] else "is"
    print(f'Your report {reply["report"]} "{reply["title"]}" {already} submitted and stored.')
    print("You are finished: stop working now.")
    print_budget(reply, finished=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog="etal", usage="etal <command> [arguments]", description=HELP, formatter_class=raw
    )
    commands = parser.add_subparsers(help=argparse.SUPPRESS)

    def command(name: str, run, description: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, description=description, formatter_class=raw)
        sub.set_defaults(run=run)
        return sub

    command(
        "status",
        cmd_status,
        "Show who you are, your accepted direction, the folder to write your report to, your "
        "GPU\nmemory limit and what is left of your budget, if you have one.",
    )
    command(
        "reports",
        cmd_reports,
        "List the prior reports you were given, with their abstracts. Each one is a folder\n"
        "reports/<report id>/ with report.md, assets/, code/ and citations.json.",
    )
    command(
        "citations",
        cmd_citations,
        "Show what a report you have cites and which reports cite it, with the citation "
        "types.\nAny report listed can be copied into reports/ with `etal fetch <report>`.",
    ).add_argument("report", help="id of a report you have, eg. compound-1a2b3c")
    command(
        "fetch",
        cmd_fetch,
        "Copy a report into reports/<report id>/. Only a report that cites, or is cited by, a "
        "report you\nalready have can be fetched; `etal citations <report>` lists them.",
    ).add_argument("report", help="id of the report to get, as listed by `etal citations`")
    propose = command("propose", cmd_propose, PROPOSE_HELP)
    propose.add_argument("directions", nargs="*", metavar="direction", help="best first")
    command("submit", cmd_submit, SUBMIT_HELP)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not hasattr(args, "run"):
        parser.print_help()
        return 0
    try:
        return args.run(args)
    except Failure as e:
        print(f"etal: {e}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
