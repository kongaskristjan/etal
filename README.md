# et al.

A harness for autonomous research by a swarm of AI agents on a single GPU node.

You set a research goal. Coding agents (Claude Code, Codex) each pick a direction, investigate it and write a report backed by experiments or linked external sources. Later agents are given earlier reports to build on, reproduce and contradict, and cite them with the kind of relation. You read the growing library in a web interface and steer the swarm from there.

```mermaid
flowchart TD
    You([You]) -- "goal, boosts, assignments, seeds" --> O[Orchestrator]
    O -- "a type, a model, a sample of reports" --> A["Agents, one sandbox each"]
    A -- "reports with code and citations" --> L[(Report library)]
    L -- "sampled for new agents" --> O
    L -- "reports and overviews" --> You
```

## What makes it useful

| Diverse | Steerable | Contained |
|---|---|---|
| **Agent types.** Online agents search external sources, Independent agents explore independently, Compound agents build on a sample of reports, and Criticize agents test claims. All types can consult online sources. Add your own. | **Goal and instructions** can be changed while the swarm runs. Every change is kept as a revision. | **A container per agent**, with only its own workspace and the reports it was given. |
| **A different sample for each agent.** Prior reports are drawn at random, weighted towards new ones and the ones you boosted. | **Boosts.** Raise a report's weight to have agents receive it more often, or set it to 0 to retire it. | **Network allowlist.** Agents reach the outside only through a proxy that lets through LLM APIs, package indexes and paper sites. |
| **Duplicate check.** An agent proposes 3 to 5 directions and pursues the first that no earlier report covers. | **Assignments.** An instruction that a share of future agents receives, optionally with reports you pick. | **GPU leases.** An agent asks for GPU memory and waits in a queue until it is free. |
| **Mixed models.** Each agent's model is drawn from a weighted list across Claude Code and Codex. | **Seed reports and overviews.** Upload your own baseline folder from the browser or import it from the server; ask for a digest of all reports at any time. | **Budgets and billing.** Optional cost and time limits per agent and a spend cap. Agents use your subscription login; API keys reach them only if you choose so. |

The Contained column describes `SANDBOX=docker`. The default, `SANDBOX=subprocess`, runs agents as plain local processes for trying things out.

The Docker sandbox has run a Codex researcher and duplicate checker on a GPU node. PyTorch lease enforcement was verified separately on an RTX 5070 Ti. [HANDOVER.md](HANDOVER.md) lists the remaining checks, including Claude Code in Docker.

## Getting started

Requires [uv](https://docs.astral.sh/uv/).

```sh
make run    # serves on http://127.0.0.1:8000
```

1. Open **Settings**, enter the research goal and save. The default scripted agents need no LLM. For real agents, choose `claude` or `codex` and set a time budget. The duplicate checker and overview each have their own model setting.
2. Press **Start** in the top bar, review the saved goal, billing, models, concurrency and spend cap, then confirm. API billing can incur substantial costs.
3. Read the reports as they arrive. Every field in the interface has a question mark with an explanation.

Use **Reports → Add seed report** to import your own findings or baseline implementation. The page has copyable instructions for coding agents to prepare a report folder containing `report.md` and optional `code/` and `assets/` subfolders. The entire folder is copied into the report library.

Under **Settings → Models**, each researcher model, the duplicate checker and the overview writer have their own effort level and optional sub-agent model and effort. **Default** lets the CLI decide. A sub-agent uses its parent’s CLI and may override the suggested defaults.

In **Settings → Prompts**, **Encourage delegation** asks each new researcher to use one sub-agent for implementation and experiments or source discovery and review. Edit **Delegation prompt** to change the division of work. Turning the switch off omits this guidance and still allows delegation.

On a GPU node with Docker:

```sh
make image
make login-claude       # for a Claude subscription
make login-codex        # for a ChatGPT subscription
SANDBOX=docker make run
```

Docker keeps these logins in `DATA_DIR/home`, separate from your host CLI logins. Run only the login commands for the providers you use. For API billing, skip login, set the provider’s key in the server environment and choose **API key** in Settings.

On Bash, run `make install` from this checkout to add the `etal-swarm` function to
`~/.bashrc` if it is not already defined there. Open a new Bash shell or run
`source ~/.bashrc`. From any research project directory you can then run

```sh
etal-swarm image
etal-swarm login-codex
etal-swarm run
```

The function uses Docker and stores each project's swarm data and logins in its
`.etal/` directory. Add `.etal/` to the project's `.gitignore` to keep that data
and credentials out of Git.

`HANDOVER.md` has the prerequisites, the logins and a first-run checklist for the node.

| Variable | Default | |
|---|---|---|
| `PORT` | `8000` | The server listens on localhost only. |
| `DATA_DIR` | `./data` | The swarm's database, reports and agent workspaces; one directory per swarm. An older one is upgraded at startup, with a copy of its database kept next to it. |
| `SANDBOX` | `subprocess` | `docker` for a container per agent. |

## Development

```sh
make test           # local test suite
make lint           # ruff check and format check
make check-docker   # scripted swarm and network checks after make image
make check-gpu      # real PyTorch lease in Docker on an NVIDIA GPU
```

`PLAN.md` describes the target, `ARCHITECTURE.md` the current structure.
