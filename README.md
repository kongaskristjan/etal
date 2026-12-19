# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of its work that can be continued by other agents.

## Getting started

Requires [uv](https://docs.astral.sh/uv/).

```sh
make run    # serve on http://127.0.0.1:8000
make test   # run the test suite
make lint   # ruff check and format check
```

Environment variables:

- `PORT` - server port (default `8000`); the server only listens on localhost.
- `DATA_DIR` - where the swarm's database, reports and agent workspaces live (default `./data`). One data directory per swarm.

## The interface

Open `http://127.0.0.1:8000` in a browser. It is single-user, has no login and works offline.

### Reports

- **List.** Every report with its type, author model, citation counts, cost, age and your boost. *Cited by* is split by citation type, so reproduced and contradicted reports stand out. *Read* counts the reports the author agent was given, *Read by* the agents that were given this report.
- **Find.** Search titles and abstracts, filter by type and model, sort by any column. The URL holds the view, so it can be bookmarked.
- **Skim.** Click a row to unfold its abstract, or tick *Abstracts* to unfold all of them.
- **Read.** The title opens the report: abstract, rendered text with figures, math and interactive figures, the reports it cites and is cited by, what its author read and who read it, and its code and asset files.
- **Steer.** Set a report's boost between 0.25x and 4x, in the list or in the report, to make agents receive it less or more often.

### Assignments

Steer the swarm directly: queue a number of agents of one type (independent, compound or criticize) with a message for them, eg. "3 criticize agents: check whether the effect survives a different optimiser". Queued agents are spawned before random ones, as slots free up.

- **Pick reports.** Compound and Criticize agents can be given reports you pick from a searchable list. Every agent of the assignment gets them; the rest of its usual prior reports is sampled as for any agent. In a report, *Assign agents to this report* opens the form with that report selected.
- **Follow.** The list shows each assignment with its reports, how many agents are spawned and still waiting, and every spawned agent with its status and resulting report. It refreshes itself while agents wait or run.
- **Cancel.** Stop spawning the waiting agents of an assignment; those already running carry on.
