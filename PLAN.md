# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of its work that can be continued by other agents.

The goal is to maximize the research efficiency, diversity and scalability. In other words, we optimize the pareto curve of research achievement vs total $ spent. Achievement is judged by the human rather than by a score, as optimizing a score favors endless parameter tuning over insight.

## 0. Assumptions

- NN Research is inherently open-ended and requires taste, but can be divided into clearly definable and measurable technical sub-tasks
- LLMs work exceptionally well for clearly defined tasks but struggle with ambiguous or open-ended ones
- Agents have a tendency to flock on a single research direction
- Neural networks (LLMs) perform best in a setting they're optimized for - containers with full coding and experimentation freedom
- Humans are inherently better suited for open-ended tasks and can have a level of originality/insight that are very unlikely to be discovered by current AI
- Agents are fast, humans are slow

## 1. Design principles

- `human -> AI` Humans should be able to hint at good directions for further investigation, but care should be taken to not bottleneck autonomous discovery. Methods:
  - Initial goal setting
  - Probabilistically injected "human insights", that are only given to a portion of agents
  - Ability for a human to "boost" certain research reports for improved visibility
  - Optionally a seed report by the human with accompanying implementation, mainly to give a good baseline with high performance GPU usage. A switch on the seed gives it to every agent, Independent ones included; with it off, the seed is sampled like any other report
- `AI -> human` communication should be optimized - most important verified results and experiment results should reach human in a way that is optimized for human to digest, verify and analyze. Methods:
  - Data visualization is first-class priority
  - Hierarchical information presentation - title -> abstract -> report
  - AI ranking system, so it's easy for humans to look at most promising research (deferred)
- Care must be taken to avoid research novelty collapse within agents while still allowing access to useful prior research. Methods:
  - Randomly hide part or all of the prior research before agent decides its research direction
    - Agents still have access to available cited research and research that cites that research
  - Agents which criticize prior research results and methods
  - Agents which search online and synthesize relevant findings from external sources
  - Novelty ranking which boosts outlier research directions (deferred)
  - Use different LLMs concurrently in parallel research tasks
- Parallel researchers must collaborate on GPU resources
  - Have a high quality fast baseline implementation which uses CPU/GPU resources optimally
  - research queue with a maximum parallelism, perhaps with VRAM limits

## 2. Agent model

Every agent is given a clean container with the ability to write and run any scripts. The sandbox itself is tightly limited: network access is restricted to the agent's LLM provider and an allowlist of package sources, datasets and paper sites. Regular agents also get their slice of GPU. Most regular agents also receive other agents' reports, with reproducing code and artifacts.

Every regular agent's goal is to produce a single report with well-supported findings. Negative results are just as valid as positive ones. By default the researcher chooses what to investigate within its accepted direction, delegates implementation and experiments or source discovery and review to one sub-agent, and interprets the evidence itself. The human can edit this guidance or turn it off in Settings.

### 2.1 Agent lifecycle

A regular agent will go through the following "life stages":

- Given a human prompt and partial prior research, propose 3-5 ranked research directions to be investigated
- The orchestrator (with the help of a "duplicate checker" agent) accepts the highest ranked direction that doesn't duplicate prior research. If all of them are duplicates, the agent continues as an agent of the fallback type (Compound by default) on the closest prior research and receives those reports
- Once a direction is accepted, the agent experiments in this direction, investigating thoroughly any immediate questions that may arise during the experimentation
- The agent writes a report and finishes

An agent whose type allows reproductions (Criticize by default) and that sees a need to reproduce a result says so in its proposal, and the checker does not count that as a duplicate. Its report then cites the result as `reproduces`. Each agent can have a token and time budget (none by default), and sees what remains of it. The token budget is counted in list-price dollars, so that it is comparable between models. When the budget runs out, the orchestrator interrupts the session and resumes it once with a short grace budget to write up what it has, then stops it.

An agent runs as one continuous harness session, where proposing directions is a blocking call that returns the accepted one. Agents interrupted by an orchestrator restart are marked failed, not resumed.

At any point in the lifecycle, the agent can request any cited or citing report. Here's a high level diagram how a regular agent interacts with the orchestrator and checker agent.

```mermaid
sequenceDiagram
    participant Orchestrator
    participant Agent@{ "type" : "control" }
    participant Checker@{ "type" : "control" }
    Orchestrator->>Agent: Human prompt, prior reports
    Agent->>Orchestrator: Request cited/citing reports
    Orchestrator-->>Agent: Reports
    Agent->>Orchestrator: Propose ranked research directions
    Orchestrator->>Checker: Proposed directions + prior research
    Checker-->>Orchestrator: First non-duplicate direction, or the closest prior reports
    Orchestrator-->>Agent: Accepted direction, or the closest prior reports to compound on
    Agent->>Orchestrator: Report, code for reproduction and artifacts
```

### 2.2 Agent types

The orchestrator spawns regular agents with a random type. The agent types are chosen so as to improve discovery diversity. The human can add, change and remove types in the settings, each with a name, an objective, a weight, the number of prior reports it is given and the number of reports that must exist before it is spawned. Online agents are eligible from the start, Independent agents after 2 reports, and Compound and Criticize agents after 3 reports. The weights of eligible types are normalized at each spawn.

| Type | Probability | Report access | Objective |
|---|---:|---|---|
| **Regular** |
| Independent Research | 30% | None | Uncover and understand patterns or techniques that could be related to the core objective. |
| Compound | 30% | Subset | Find patterns and open questions in the available evidence. Run follow-up experiments to explain and improve existing techniques. |
| Criticize | 30% | Subset | Test prior claims, assumptions and failure modes. Treat confirmation and refutation as equally useful. May reproduce prior results. |
| Online | 10% | Subset | Actively search online and synthesize evidence from linked sources relevant to the research goal or prior reports' conclusions and open questions. |
| **Special** |
| Duplication checker | every regular agent | Full | Picks the first of an agent's proposed directions that doesn't duplicate existing research, so agents don't waste time on identical research |
| Full overview | human launched | Full | A summary of the most useful directions and results |

A full overview is written for the human only: it is never given to another agent (not sampled, not fetchable, not shown to the duplication checker), and neither the overview nor its citations count as research.

Every regular type may use external sources within the available network access. The Online type explicitly prioritizes source research and its reports can be based on a synthesis without new experiments.

For improved diversity, different models and coding harnesses are sampled. Initially Claude Code and Codex will be supported, each as the vendor's unmodified CLI, authenticated with either a subscription login or an API key. A setting chooses between the two: with subscription billing no API key reaches the sandboxes, with API billing the API key in the orchestrator's environment is passed into the sandboxes of its harness and no subscription login is used. Subscription logins live in one agent home directory inside the data directory, shared by subscription containers. The human logs in once per CLI there. API-billed containers have private homes. Both modes keep the human's CLI logins outside the containers.

The human can set effort for each weighted researcher model, the duplicate checker and the overview writer. Each can also specify a default model and effort for sub-agents of the same CLI. These settings and prompts can change during a swarm. Resumed sessions keep their original model choices.

Some agents have access to previous agents' reports. Those who have access to a subset of prior reports have an ability to request related work (through citations).

### 2.3 Agent IO

In order to encourage diversity of output, the agent's starting context needs to be chosen carefully. Identical prior context from prior results can easily prime the swarm into one single direction, destroying the advantage of many agents. Thus most regular agents will only be given a small subset of prior reports, with an ability to ask for citing reports (both ways).

The subset is sampled uniformly, with simple probability multipliers (boosts) for new reports and for reports boosted by the human. Automatic ratings (eg. novelty, quality, reproducibility) can later be added as further boosts.

The agents will have access to prior results in the following format:

```
- reports/
  - {type}-{id}/  (the agent type, or seed)
    - report.md
    - assets/
      - {figures and other generated artifacts}
    - code/
      - {reproducing code files}
    - citations.json
```

If an agent asks for a citing result, the corresponding folder will be given to it.

The agent must produce a new `report.md` and include any figures and code used for experiments in `assets/` and `code/` at a given name/id. Note that `citations.json` does not need to be filled, as this is done by the orchestrator. It lists citations in both directions with their type, so a reader immediately sees whether a report has been reproduced or contradicted.

The report should list its claims, each with its evidence. Experimental claims should include the number of seeds where applicable. Source-based findings must link the external sources they use.

The report should cite other reports with regular markdown links. Images are linked as markdown images. Interactive figures are standalone HTML files in `assets/`, linked the same way and shown in a sandboxed frame. Links to reports and local images should use their relative path, which stays fixed.

To improve citation network quality, they should be classified according to this table:

| Type | Meaning |
|---|---|
| builds upon | Builds upon prior report|
| reproduces | Reproduces a finding |
| contradicts | Contradicts a finding |
| explains | Explains a previously unexplained observation |
| reuses | Reuses an implementation |
| relates | For related work |
| other | Any other type of mention that doesn't fit here |

So a typical reference could be like this: "This document is in full agreement with [this report (builds upon)](../compound-1a2b3c/report.md)." The `(builds upon)` will be read by orchestrator's deterministic code, so it must be accurate and one of the 7 classes above.

## 3. Human controls

The human should have a good overview of the reports generated and have the ability to steer the swarm. The interface is single-user without login and only served on localhost. The frontend should include the following pages:

- **Reports.** Show a filterable list with Title, Author model, Cites, Cited by, Read and Read by. *Read* counts the reports its author agent received, *Read by* the later agents that received this report. Hovering *Cites* or *Cited by* lists the reports with their citation types, so reproduced and contradicted reports can be told apart. Open the rendered report from its title and linked lists from relationship counts. Let the human boost or downgrade visibility, add a seed report from a local folder and ask for a full overview.
- **Agents.** Show running, queued, finished and failed agents with their type, model, accepted direction, used budget and GPU slot. Open an agent to see its proposals, the checker's verdict and a live tail of its session log.
- **Assignments.** Promote a direction: an instruction that each new researcher receives with a chosen probability, optionally up to a maximum number of agents, limited to one type, and with selected reports.
- **Settings.** Control the central agent prompt, the agent types, concurrency, budgets, models and coding harnesses. Keep timestamped revisions so the human can inspect the settings in effect at any point.


## 4. Implementation architecture

Here's a high level overview of the implementation architecture:

```mermaid
%%{init: {"layout": "elk"}}%%
flowchart TD

frontend[User interface]
subgraph main [Main process]
    human[Human interface API]
    orchestrator[Orchestrator API]
    storage[Storage client]
end
subgraph Sandbox container
    agent[LLM Agent]
end
subgraph results [Storage]
    index[SQLite index]
    reports[Filesystem: reports, code repositories, artifacts]
end
frontend<-->human
orchestrator<-->agent
storage<-->results
```

The agent reaches the orchestrator through a small API it can call from inside its container, eg. to request reports or GPU memory, propose directions and submit its report.

One running instance manages a single swarm. A second swarm is a second instance with its own data directory.

The sandbox is a pluggable backend: Docker with GPU access for real runs, and a plain subprocess with a fake GPU for development and tests.

All swarm settings and prompts should be changeable during a single swarm run. All such changes should be versioned and stored.

### 4.1. GPU resolution

Each agent can request a shard of GPU VRAM on training startup, through a predefined function that also makes torch enforce the limit. The orchestrator will not allow to request more than what is allowed for the particular agent. If multiple agents use the GPU in parallel so that the new agent will not get its script run, it will wait in a queue until GPU memory has been released. The memory is released when the training process exits or its container dies.

### 4.2. Implementation principles

Implementation and frameworks should strive to be simple. The main process is a single Python process with SQLite, and the user interface is server-rendered HTML with htmx.

Automated tests use a scripted fake agent and a tiny CPU-only training task. Real harness sessions are only used for a few trivial end-to-end checks.

Each run's resolved configuration, prompts, model and harness, messages, report deliveries and requests, proposals, hardware performance logs, etc. should be logged. Token and GPU usage are logged per report, with tokens priced at list price so that cost stays comparable between subscription and API key use.

## 5. Implementation steps

Steps are parallelized on the fly where their dependencies allow.

### 5.1. Milestone 1: a fake swarm runs end to end (no UI)

1. **Skeleton.** uv project, `make run` / `make test`, FastAPI app on `PORT` with a `DATA_DIR`, ruff and pytest, stub `ARCHITECTURE.md` and `README.md`.
2. **Storage.** SQLite schema (agents, reports, citations, proposals, report deliveries, settings revisions, usage log) and the `reports/` folder layout behind one storage client.
3. **Report ingestion.** Validate a submitted report folder, parse typed citations from the markdown links, write `citations.json` in both directions.
4. **Settings revisions.** Prompts, agent types, concurrency, budgets, models and harnesses, each change stored as a timestamped revision.
5. **Sandbox interface + subprocess backend.** Workspace folder per agent, start, stop, time budget.
6. **Harness interface + scripted fake agent.** The fake agent plays a full lifecycle on the tiny CPU-only training task.
7. **Orchestrator API + agent CLI.** Get reports, request cited or citing reports, propose directions (blocking), request GPU memory, submit report.
8. **Orchestrator loop.** Spawn up to the concurrency limit, pick the agent type, sample the report subset, enforce budgets with the wrap-up grace, mark interrupted agents failed on restart.
9. **Duplicate checker.** Picks the first non-duplicate of the ranked proposals, falls back to Compound on the closest reports, lets through reproductions proposed by Criticize agents.
10. **GPU leases.** VRAM queue in the orchestrator with a fake GPU, plus the Python helper that requests a slot and makes torch enforce it.

Check: a test starts a swarm of about 10 fake agents and ends with reports, typed citations and a usage log on disk.

### 5.2. Milestone 2: the human can see and steer it

11. **Reports page.** Filterable list, sanitised rendered report with math and interactive figures, relationship lists, boost and downgrade.
12. **Agents page.** Live list of agents, and per agent its proposals, checker verdict and session log tail.
13. **Assignments page.** Instructions given to new researchers with a probability, optionally with a maximum, a type and selected reports.
14. **Settings page.** Edit everything from step 4 and browse past revisions.
15. **Full overview agent and seed report.** Human-launched summary agent, and importing a human-written seed report with its code.

Check: a browser pass over the four pages against the fake swarm.

### 5.3. Milestone 3: real agents

16. **Claude Code adapter.** `claude -p` with streamed JSON to a log, token usage and list-price cost recorded. Checked with a few trivial real runs.
17. **Codex adapter.** Written against recorded output and verified by the human outside the development machine.
18. **Docker backend.** Base image (torch, both CLIs, agent CLI, GPU helper), mounts, network allowlist proxy, real GPU. Verified by the human on the GPU node.
19. **Credentials.** How logins or API keys reach the sandbox.

Check: one real Claude Code agent completes a full lifecycle on the smoke task with the subprocess backend.

### 5.4. Not yet scheduled

- Automatic ranking and novelty boosts
- Probabilistically injected human insights
