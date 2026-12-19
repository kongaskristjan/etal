"""The texts sent to harness sessions: an agent's prompt, its resume messages and the checker's
prompt. The human-editable parts are settings fields; this module adds the per-agent facts."""

from collections.abc import Sequence

from etal.settings import Settings
from etal.storage import Agent, AgentType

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


def agent_prompt(settings: Settings, agent: Agent) -> str:
    """The prompt that starts an agent's session."""
    sections = [settings.agent_instructions]
    if settings.goal:
        sections.append(f"## Research goal\n\n{settings.goal}")
    sections.append(
        f"## Your objective\n\nYour agent type is {agent.type.capitalize()}. "
        f"{settings.type_objectives[agent.type]}"
    )
    if agent.human_message:
        sections.append(
            "## Message from the human\n\n"
            f"The human who steers the swarm asks this of you in particular:\n\n"
            f"{agent.human_message}"
        )
    sections.append(
        f"## Your budget\n\n${agent.cost_budget_usd:.2f} of model usage at list price, your "
        f"sub-agents included, and {duration(agent.time_budget_s)} from now."
    )
    return "\n\n".join(sections) + "\n"


def wrap_up_message(settings: Settings) -> str:
    """The message that resumes an agent whose budget is used up."""
    return (
        "Your budget is used up. Stop experimenting now. Write your report from the results you "
        "already have, say plainly in it what is unfinished or uncertain, and run `etal submit` "
        f"until it is accepted. You have ${settings.grace_cost_usd:.2f} and "
        f"{duration(settings.grace_time_s)} for this. Then you are stopped, and work that is "
        "not submitted is lost."
    )


def checker_prompt(settings: Settings, agent_type: AgentType, directions: Sequence[str]) -> str:
    """The prompt of a duplicate check: the editable instructions, then the proposal."""
    ranked = "\n".join(f"{rank}. {text}" for rank, text in enumerate(directions, start=1))
    return (
        f"{settings.checker_prompt}\n\n## The proposal\n\n"
        f"Proposed by a {agent_type.capitalize()} agent, best first:\n\n{ranked}\n"
    )


def checker_retry_message(problem: str, verdict_file: str) -> str:
    """The message that resumes a checker whose verdict file was not usable."""
    return (
        f"Your `{verdict_file}` cannot be used: {problem} Write the file again, as one JSON "
        'object with the keys "accepted", "notes" and "closest_reports" as described before.'
    )
