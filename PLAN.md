# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of it's work that can be continued by other agents.

The goal is to maximize the research efficiency, diversity and scalability. In other words, we optimize the pareto curve of research achievement vs total $ spent.

## 0. Assumptions

- NN Research is inherently open-ended and requires taste, but can be divided into clearly definable and measureable technical sub-tasks
- LLMs work exceptionally well for clearly defined tasks but struggle with ambiguous or open-ended ones
- Agents have a tendency to flock on a single research direction
- Neural networks (LLMs) perform best in a setting they're optimized for - containers with full coding and experimentation freedom
- Humans are inherently better suited for open-ended tasks and can have a level originality/insights that are very unlikely to be discovered by current AI
- Agents are fast, humans are slow

## 1. Design principles

- `human -> AI` Humans should be able hint at good directions for further investigation, but care should be taken to not bottleneck autonomous discovery. Methods:
  - Initial goal setting
  - Probabilistically injected "human insights", that are only given to a portion of agents
  - Ability for a human to "boost" certain research reports for improved visibility
  - Optionally a seed report by the human with accompanying implementation, mainly to give a good baseline with high performance GPU usage
- `AI -> human` communication should be optimized - most important verified results and experiment results should reach human in a way that is optimized for human to digest, verify and analyze. Methods:
  - Data visualization is first-class priority
  - Hierarchical information persentation - title -> abstract -> report
  - AI ranking system, so it's easy for humans to look at most promising research
- Care must be taken to avoid research novelty collapse within agents while still allowing access to useful prior research. Methods:
  - Randomly hide part or all of the prior research before agent decides it's research direction
    - Agents still have access to available cited research and research that cites that research
  - Agents which criticize prior research results and methods
  - Novelty ranking which boosts outlier research directions
  - Use different LLMs concurrently in parallel research tasks
- Parallel researchers must collaborate on GPU resources
  - Have a high quality fast baseline implementation which uses CPU/GPU resources optimally
  - research queue with a maximum parallelism, perhaps with VRAM limits

## 2. Agent model

Every agent is given a clean container with the ability to write and run any scripts. Regular agents also get their slice of GPU. Most regular agents also receive other agent's reports, with reproducing code and artifacts.

Every regular agent's goal is to produce a single report with a novel result. The agent is allowed to launch sub-agents to pursue in the proposed direction.

### 2.1 Agent lifecycle

A regular agent will go through the following "life stages":

- Given a human prompt and partial prior research, propose research direction(s) to be investigated
- The orchestrator (with the help of a "duplicate checker" agent) will either accept or reject the proposal based on duplication, giving an explanation and citations if rejecting
- Once a direction is accepted, the agent experiments in this direction, investigating thoroughly any immediate questions that may arise during the experimentation
- The agent writes a report finishes

At any point in the lifecycle, the agent can request any cited or citing report. Here's a high level diagram how a regular agent interacts with the orchestrator and checker agent.

```mermaid
sequenceDiagram
    participant Orchestrator
    participant Agent@{ "type" : "control" }
    participant Checker@{ "type" : "control" }
    Orchestrator->>Agent: Human prompt, prior reports
    Agent->>Orchestrator: Request cited/citing reports
    Orchestrator-->>Agent: Reports
    Agent->>Orchestrator: Propose research direction
    Orchestrator->>Checker: Proposed direction + prior research
    Checker-->>Orchestrator: Duplicate verdict + explanation and citations if duplication
    Orchestrator-->>Agent: Accept or reject proposal based on duplicate checking
    Agent->>Orchestrator: Report, code for reproduction and artifacts
```

### 2.2 Agent types

The orchestrator spawns regular agents with a random type. The agent types are chosen so as to improve discovery diversity.

| Type | Probability | Report access | Objective |
|---|---:|---|---|
| **Regular** |
| Independent Research | 30% | None | Uncover and understand patterns or techniques that could be related to the core objective. |
| Compound | 40% | Subset | Find patterns and open questions in the available evidence. Run follow-up experiments to explain and improve existing techniques. |
| Criticize | 30% | Subset | Test prior claims, assumptions and failure modes. Treat confirmation and refutation as equally useful. Also rank existing research for credibility, novelty and usefulness. |
| **Special** |
| Duplication checker | every regular agent | Full | Checks for existing research to verify agents don't waste time on identical research |
| Full overview | human launched | Full | A summary of the most useful directions and results |

For improved diversity, different models and coding harnesses are sampled. Initially claude and codex will be supported, with a subscription passthrough (check whether this is allowed).

Note that the exact parameters and prompts of each of the researchers should be changeable during a swarm session.

Some agents have access to previous agent's reports. Those who have access to a subset of prior reports have an ability to request related work (through citations).

### 2.3 Agent IO

In order to encourage diversity of output, the agent's starting context needs to be chosen carefully. Identical prior context from prior results can easily prime the swarm into one single direction, destroying the advantage of many agents. Thus most regular agents will only be given a small subset of prior reports, with an ability to ask for citing reports (both ways).

The agents will have access to prior results in the following format:

```
- reports/
  - [independent|compound|criticizing]-{hash}/
    - report.md
    - assets/
      - {figures and other generated artifacts}
    - code/
      - {reproducing code files}
    - citations.json
```

If an agent asks for a citing result, the corresponding folder will be given to it.

The agent must produce a new `report.md`, `assets/` and `code/` artifacts at a given name/hash. Note that `citations.json` does not need to be filled, as this is done by the orchestrator.

The report should cite other reports with regular markdown links. Images are linked as markdown images. All links/images should be referenced by their relative path, which stays fixed.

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

So a typical reference could be like this: "This document is in full agreement of [this report (builds upon)](./swarm-harness-plan.md#23-agent-io). The `(builds upon)` will be read by orchestrator's deterministic code, so it must be accurate and one of the 6 prior classes.

## 3. Human controls

The human should have a good overview of the reports generated and have the ability to steer the swarm. The frontend should include the following pages:

- **Reports.** Show a filterable list with Title, Author model, Cited by, Cites, Viewed by and Views. Open the rendered report from its title and linked lists from relationship counts. Let the human boost or downgrade visibility.
- **Assignments.** Queue N researchers of a chosen type with a specific message. For types with prior access, optionally select reports to include.
- **Settings.** Control the central agent prompt, type probabilities, concurrency, models and coding harnesses. Keep timestamped revisions so the human can inspect the settings in effect at any point.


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

All swarm settings and prompts should be changeable during a single swarm run. All such changes should be versioned and stored.

### 4.1. GPU resolution

Each agent can request a shard of GPU VRAM on training startup. The orchestrator will not allow to request more than than what is allowed for the particular agent. If multiple agents use the GPU in parallel so that the new agent will not get it's script run, it will wait in a queue until GPU memory has been released.

### 4.2. Implementation principles

Implementation and frameworks should strive to be simple.

Each run's resolved configuration, prompts, model and harness, messages, report deliveries and requests, proposals, hardware performance logs, etc. should be logged.
