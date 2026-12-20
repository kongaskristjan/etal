# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of its work that can be continued by other agents.

## Getting started

Requires [uv](https://docs.astral.sh/uv/).

```sh
make run    # serve on http://127.0.0.1:8000
make test   # run the test suite
make lint   # ruff check and format check
```

Checks against the real coding-agent CLIs (a few cents each, not part of `make test`):

```sh
make check-claude   # Claude Code, logged in
make check-codex    # Codex CLI, logged in (`codex login`) or with CODEX_API_KEY
```

`make check-codex` keeps the raw output of every run in `codex-check/`. If it fails, send back the output of `codex --version`, the full output of the make command and the `codex-check/` folder; the docstring of `checks/test_codex_real.py` has the details.

Environment variables:

- `PORT` - server port (default `8000`); the server only listens on localhost.
- `DATA_DIR` - where the swarm's database, reports and agent workspaces live (default `./data`). One data directory per swarm.

## Starting a swarm

1. Open `http://127.0.0.1:8000/settings`, enter the **research goal** and save.
2. Check the models agents are drawn from, the budget per agent and the number of concurrent agents. The defaults run the scripted `fake` agent, which needs no LLM.
3. Press **Start** in the top bar. **Pause** stops spawning; agents at work finish their report.

## The interface

Open `http://127.0.0.1:8000` in a browser. It is single-user, has no login and works offline.

The top bar of every page shows whether the swarm is running, how many agents are at work, and what the swarm has spent so far (at list price, against the spend cap if you set one), next to the Start/Pause button.

### Reports

- **List.** Every report with its type, author model, citation counts, cost, age and your boost. *Cited by* is split by citation type, so reproduced and contradicted reports stand out. *Read* counts the reports the author agent was given, *Read by* the agents that were given this report.
- **Find.** Search titles and abstracts, filter by type and model, sort by any column. The URL holds the view, so it can be bookmarked.
- **Skim.** Click a row to unfold its abstract, or tick *Abstracts* to unfold all of them.
- **Read.** The title opens the report: abstract, rendered text with figures, math and interactive figures, the reports it cites and is cited by, what its author read and who read it, and its code and asset files.
- **Steer.** Set a report's boost between 0.25x and 4x, in the list or in the report, to make agents receive it less or more often.
- **Seed.** *Add seed report* takes the path of a folder on this machine with a report you wrote yourself, typically a fast baseline implementation: `report.md` (a `# Title`, then a `## Abstract` section) and optionally `assets/` and `code/`, the format agents write. Problems with the folder are listed so you can fix it and add it again. With *Give to every agent* on (the default, changeable in the report), every new agent starts with the seed, Independent agents included; with it off, the seed is sampled like any other report.
- **Overview.** *Write overview* starts an agent that reads all reports and writes a digest for you: what is established and how well it is supported, where reports disagree, the promising directions and the dead ends, each linked to the reports it rests on. You can add a message, eg. what to focus on. It starts at once, also while the swarm is paused or full, and the page shows its progress. *Latest overview* in the list opens the newest one. Overviews are for you only: agents are never given them.

### Agents

What the swarm is doing right now, and what each agent did.

- **List.** Every agent, newest first, refreshed every few seconds: status, type (and whether it fell back to Compound), model, accepted direction, cost and time against its budget, the GPU memory it holds or waits for, its report or the reason it failed, and the assignment it came from. Filter by active, done or failed and by type; the URL holds the filter.
- **GPU.** Above the list: per GPU the memory in use and who holds it, and the queue of agents waiting for memory.
- **Follow.** The agent's id opens its page. The session log is shown as a transcript that keeps growing while the agent works: what it said, the tools it called, excerpts of their results, sub-agents, errors and usage. It follows the newest line until you scroll up; long logs open at their end and load earlier parts on demand. *raw log* gives the harness's own output.
- **Understand.** Next to the log: the directions the agent proposed with the duplicate checker's verdict and note for each, the closest reports the checker named, and the reports the agent was given with the reason. Below it: the checker's own session log, the agent's prompt and the message it was resumed with. The header links the settings revision the agent was spawned under.
- **Stop.** *Stop agent* ends an active agent's session and sandbox and marks it as failed with the reason "stopped by the human". It does not count towards the automatic pause after failed agents.

### Assignments

Steer the swarm directly: queue a number of agents of one type (independent, compound or criticize) with a message for them, eg. "3 criticize agents: check whether the effect survives a different optimiser". Queued agents are spawned before random ones, as slots free up.

- **Pick reports.** Compound and Criticize agents can be given reports you pick from a searchable list. Every agent of the assignment gets them; the rest of its usual prior reports is sampled as for any agent. In a report, *Assign agents to this report* opens the form with that report selected.
- **Follow.** The list shows each assignment with its reports, how many agents are spawned and still waiting, and every spawned agent with its status and resulting report. It refreshes itself while agents wait or run.
- **Cancel.** Stop spawning the waiting agents of an assignment; those already running carry on.

### Settings

- **Tune.** The goal, concurrency and spend cap; how often each agent type is spawned and what it is told; how prior reports are sampled; budgets per agent; the models and harnesses agents are drawn from; GPU and report limits; the instructions for the agents, the duplicate checker and the overview agent, and the overview agent's model. Probabilities and model weights are relative: enter any numbers and the page shows the resulting shares.
- **Apply.** A save takes effect for the agents spawned after it, without a restart. Agents at work keep the settings they started with.
- **Look back.** Every save, start and pause is kept as a revision. The revision list shows what each one changed and how many agents were spawned under it; a revision shows its changes (prompt texts as a diff) and all its values.
- **Restore.** *Load into the form* on an old revision fills the form with its values; saving puts them in effect as a new revision.
