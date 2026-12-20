"""The texts sent to harness sessions: a researcher's prompt, the overview agent's prompt, the
resume messages and the checker's prompt. The human-editable parts are settings fields; this
module adds the per-agent facts."""

from collections.abc import Collection, Sequence

from etal.settings import Settings
from etal.storage import Agent, Assignment

NOT_SUBMITTED_MESSAGE = (
    "Your session ended, but you have not submitted a report, so your work is not finished and "
    "would be lost. Run `etal status` to see where you are, continue from there, and run "
    "`etal submit` until your report is accepted. Do not stop before that."
)


def duration(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} seconds"
    if seconds < 7200:
        return f"{seconds / 60:.0f} minutes"
    return f"{seconds / 3600:.1f} hours"


def agent_prompt(
    settings: Settings,
    agent: Agent,
    seeds: Sequence[str] = (),
    assignments: Sequence[Assignment] = (),
    given: Collection[str] = (),
) -> str:
    """The prompt that starts a researcher's session; `seeds` are the ids of the seed reports
    it was given as a baseline, `assignments` those it received and `given` the ids of all
    reports it was given."""
    sections = [settings.agent_instructions, *_goal(settings)]
    kind = settings.agent_type(agent.type)
    sections.append(
        f"## Your objective\n\nYour agent type is {agent.type}."
        + (f" {kind.instruction}" if kind else "")
    )
    if seeds:
        folders = " and ".join(f"`reports/{seed}/`" for seed in seeds)
        sections.append(
            "## Baseline\n\nThe human has given you a baseline to build on instead of writing "
            f"everything from scratch: the seed report{'s' if len(seeds) > 1 else ''} in "
            f"{folders}, with the implementation in `code/`."
        )
    sections += _assignments(assignments, given)
    sections += _budget(agent)
    if settings.encourage_delegation:
        sections.append(settings.delegation_prompt)
    return "\n\n".join(sections) + "\n"


def overview_prompt(settings: Settings, agent: Agent, report_count: int, folder: str) -> str:
    """The prompt that starts the overview agent's session; `folder` is where it writes."""
    sections = [settings.overview_prompt, *_goal(settings)]
    sections += _message(agent, "The human who asked for this overview adds:")
    sections.append(
        f"## Your task\n\nThere are {report_count} reports. Write the overview in `{folder}`."
    )
    sections += _budget(agent)
    return "\n\n".join(sections) + "\n"


def _goal(settings: Settings) -> list[str]:
    return [f"## Research goal\n\n{settings.goal}"] if settings.goal else []


def _message(agent: Agent, introduction: str) -> list[str]:
    if not agent.human_message:
        return []
    return [f"## Message from the human\n\n{introduction}\n\n{agent.human_message}"]


def _assignments(assignments: Sequence[Assignment], given: Collection[str]) -> list[str]:
    """The instructions of the human's assignments, each with the reports picked for it."""
    if not assignments:
        return []
    several = len(assignments) > 1
    parts = [
        f"## Messages from the human\n\nThe human who steers the swarm asks these "
        f"{len(assignments)} things of you in particular. Follow all of them."
        if several
        else "## Message from the human\n\nThe human who steers the swarm asks this of you in "
        "particular:"
    ]
    for number, assignment in enumerate(assignments, start=1):
        text = f"### {number}.\n\n{assignment.instruction}" if several else assignment.instruction
        picked = [f"`reports/{r}/`" for r in assignment.report_ids if r in given]
        if picked:
            text += (
                f"\n\nThe human picked {'this report' if len(picked) == 1 else 'these reports'}"
                f" for it: {', '.join(picked)}."
            )
        parts.append(text)
    return ["\n\n".join(parts)]


def _budget(agent: Agent) -> list[str]:
    """The budget section, if the agent has a cost or a time budget."""
    parts = []
    if agent.cost_budget_usd is not None:
        accounting = (
            "sub-agent usage is untracked and turn costs arrive only at the end"
            if agent.harness == "codex"
            else "your sub-agents included"
        )
        parts.append(f"${agent.cost_budget_usd:.2f} of model usage at list price ({accounting})")
    if agent.time_budget_s is not None:
        parts.append(f"{duration(agent.time_budget_s)} from now")
    if not parts:
        return []
    return [
        f"## Your budget\n\nYou have {', and '.join(parts)}. Every `etal` command prints what "
        "is left of it. Plan your work to fit and submit before it runs out: when it is used up "
        "you are interrupted, get one short chance to write up what you have, and are then "
        "stopped. Work that is not submitted is lost."
    ]


def wrap_up_message(settings: Settings, agent: Agent) -> str:
    """The message that resumes an agent whose budget is used up, with the grace budgets of
    the limits it has."""
    grace = []
    if agent.cost_budget_usd is not None:
        grace.append(f"${settings.grace_cost_usd:.2f}")
    if agent.time_budget_s is not None:
        grace.append(duration(settings.grace_time_s))
    return (
        "Your budget is used up. Stop investigating now. Write your report from the evidence you "
        "already have, say plainly in it what is unfinished or uncertain, and run `etal submit` "
        f"until it is accepted. You have {' and '.join(grace)} for this. Then you are stopped, "
        "and work that is not submitted is lost."
    )


def checker_prompt(settings: Settings, agent_type: str, directions: Sequence[str]) -> str:
    """The prompt of a duplicate check: the editable instructions, then the proposal with the
    instruction of the proposing agent's type, which may let it reproduce results."""
    ranked = "\n".join(f"{rank}. {text}" for rank, text in enumerate(directions, start=1))
    kind = settings.agent_type(agent_type)
    instruction = f" Its type's instruction: {kind.instruction}" if kind else ""
    return (
        f"{settings.checker_prompt}\n\n## The proposal\n\n"
        f"Proposed by an agent of type {agent_type}.{instruction}\n\n"
        f"Its directions, best first:\n\n{ranked}\n"
    )


def checker_retry_message(problem: str, verdict_file: str) -> str:
    """The message that resumes a checker whose verdict file was not usable."""
    return (
        f"Your `{verdict_file}` cannot be used: {problem} Write the file again, as one JSON "
        'object with the keys "accepted", "notes" and "closest_reports" as described before.'
    )
