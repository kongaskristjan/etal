# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of its work that can be continued by other agents.

## Getting started

Requires [uv](https://docs.astral.sh/uv/).

```sh
make run    # serve on http://127.0.0.1:8000
make test   # run the test suite
make lint   # ruff check and format check
```

1. Open `http://127.0.0.1:8000/settings`, enter the **research goal** and save.
2. Check the models agents are drawn from and the number of concurrent agents. The defaults run the scripted `fake` agent, which needs no LLM. Agents have no cost or time budget and the swarm no spend cap until you set them.
3. Press **Start** in the top bar. **Pause** stops spawning; agents at work finish their report.

Environment variables:

- `PORT` - server port (default `8000`); the server only listens on localhost.
- `DATA_DIR` - where the swarm's database, reports and agent workspaces live (default `./data`). One data directory per swarm. When a new version of et al. stores its data differently, the server upgrades an older data directory at startup and keeps a copy of its database next to it (`etal-v<old version>-<time>.db`); the log says so. If the upgrade fails, nothing is changed and the server stops with a message naming the directory and the failed step. A data directory used by a newer et al., or one from before these versions, is refused with a message naming it; run the matching et al. on it, or start with a new `DATA_DIR`.
- `SANDBOX` - where agents run: `subprocess` (default; plain local processes without isolation, for development) or `docker` (see [Running real agents on a GPU node](#running-real-agents-on-a-gpu-node)).
- `DOCKER_IMAGE` - the image of the Docker sandboxes (default `etal-agent`, built by `make image`).
- `SHARE_HOST_LOGINS` - whether the Docker sandboxes use your own Claude Code login (default `1`; `0` for the login made by `make login-claude`, eg. to run the agents on another account).
- `CLAUDE_CODE_OAUTH_TOKEN` - a subscription token of Claude Code (from `claude setup-token`); with **Billing** *Subscription* (the default) passed to the Claude agents, which then use it instead of a login.
- `ANTHROPIC_API_KEY`, `CODEX_API_KEY` - API keys, passed to the agents of that CLI only with **Billing** *API key* in the settings, and then nothing of a subscription is: agents are billed per token at API prices. An agent whose key is not set fails at its start, with the missing variable named on the Agents page.

With the subprocess sandbox, real agents use the CLI logins of your own account (or the token or keys above; with API billing a key always wins over a login). Claude Code is started with `--safe-mode`, so your personal `CLAUDE.md`, skills, hooks, plugins and MCP servers do not reach the agents.

## The interface

The interface is single-user, has no login and works offline. The top bar of every page shows whether the swarm is running, how many agents are at work, and what the swarm has spent so far (at list price, against the spend cap if you set one), next to the Start/Pause button.

### Reports

- **List.** Every report with its type, author model, citation counts, cost, age and your boost. Hover, focus or tap a *Cites* or *Cited by* count to see the reports behind it with their citation types, so reproduced and contradicted reports stand out. *Read* counts the reports the author agent was given, *Read by* the agents that were given this report.
- **Find.** Search titles and abstracts, filter by type and model, sort by any column. The URL holds the view, so it can be bookmarked.
- **Skim.** Click a row to unfold its abstract, or tick *Abstracts* to unfold all of them.
- **Read.** The title opens the report: abstract, rendered text with figures, math and interactive figures, the reports it cites and is cited by, what its author read and who read it, and its code and asset files.
- **Steer.** Set a report's boost, in the list or in the report, to make agents receive it less or more often: type any number from 0 up, or click the icon next to it to step through 0 (never), 0.25, 1 (normal) and 4. A boost of 0 keeps the report out of the sampling; agents that receive an assignment you picked it for still receive it.
- **Seed.** *Add seed report* takes the path of a folder on this machine with a report you wrote yourself, typically a fast baseline implementation: `report.md` (a `# Title`, then a `## Abstract` section) and optionally `assets/` and `code/`, the format agents write. Problems with the folder are listed so you can fix it and add it again. With *Give to every agent* on (the default, changeable in the report), every new agent starts with the seed, Independent agents included; with it off, the seed is sampled like any other report.
- **Overview.** *Write overview* starts an agent that reads all reports and writes a digest for you: what is established and how well it is supported, where reports disagree, the promising directions and the dead ends, each linked to the reports it rests on. You can add a message, eg. what to focus on. It starts at once, also while the swarm is paused or full, and the page shows its progress. *Latest overview* in the list opens the newest one. Overviews are for you only: agents are never given them.

### Agents

What the swarm is doing right now, and what each agent did.

- **List.** Every agent, newest first, refreshed every few seconds: status, type (and whether it fell back to the fallback type), model, accepted direction, cost and time (against its budget, if it has one), the GPU memory it holds or waits for, its report or the reason it failed, and the assignments it received. Filter by active, done or failed and by type; the URL holds the filter.
- **GPU.** On a node with GPUs, above the list: per GPU the memory in use and who holds it, and the queue of agents waiting for memory.
- **Follow.** The agent's id opens its page. The session log is shown as a transcript that keeps growing while the agent works: what it said, the tools it called, excerpts of their results, sub-agents, errors and usage. It follows the newest line until you scroll up; long logs open at their end and load earlier parts on demand. *raw log* gives the harness's own output.
- **Understand.** Next to the log: the directions the agent proposed with the duplicate checker's verdict and note for each, the closest reports the checker named, the reports the agent was given with the reason, and the network hosts the Docker proxy denied it. Below it: the checker's own session log, the agent's prompt and the message it was resumed with. The header links the settings revision the agent was spawned under.
- **Stop.** *Stop agent* ends an active agent's session and sandbox and marks it as failed with the reason "stopped by the human". It does not count towards the automatic pause after failed agents.

### Assignments

Promote a direction or idea you think is worth pursuing: an assignment is an instruction that each new agent receives with the probability you set, eg. "25%: check whether the effect survives a different optimiser". Agents are spawned and their type drawn as always; the assignment only decides what some of them are told. The duplicate checker and the overview agent never receive assignments.

- **Create.** The instruction, the probability (25% by default), an optional maximum number of agents (empty: no maximum), and optionally an agent type: then only agents of that type can receive it.
- **Pick reports.** Reports you pick from a searchable list go to every agent that receives the assignment, also to agents of a type that is normally given none, such as Independent by default; limit the type to avoid that. The rest of an agent's usual prior reports is sampled as for any agent. In a report, *Assign agents to this report* opens the form with that report selected.
- **Several at once.** *An agent can receive several assignments* (off by default, also in Settings): off, an agent whose rolls hit several assignments receives one of them, chosen at random; on, it receives all of them.
- **Follow.** The list shows each assignment with its probability, type, reports, how many agents received it (of how many, with a maximum), whether it is active, reached its maximum or was stopped, and every receiving agent with its status and resulting report. It refreshes itself while an assignment is active or its agents work. An agent's page shows the assignments it received.
- **Change and stop.** *Change* sets a new probability and maximum; *Stop* gives the assignment to no further agent, while those that received it carry on.

### Settings

- **Tune.** The goal, concurrency and spend cap; the agent types; how prior reports are sampled; optional cost and time budgets per agent; the models and harnesses agents are drawn from and whether they bill a subscription or an API key; GPU memory per agent (shown only on a node with a GPU), network and storage limits; the instructions for the agents, the duplicate checker and the overview agent, and the overview agent's model. Type and model weights are relative: enter any numbers and the page shows the resulting shares.
- **Agent types.** Independent, Compound and Criticize are the defaults; add, change or remove types freely. Each has a name (lower-case letters, digits and hyphens; it starts the ids of its reports), an instruction (its objective), a weight, the number of prior reports it is given and the number of reports that must exist before it is spawned. A type of weight 0 is not spawned. The *Fallback type* is the type an agent continues as when all its directions duplicate prior research. A type may let its agents reproduce results by saying so in its instruction, as Criticize does. Agents and reports of a renamed or removed type keep its name and stay listed and filterable. If no type can be spawned yet for lack of reports, the swarm control in the header says so.
- **Apply.** A save takes effect for the agents spawned after it, without a restart. Agents at work keep the settings they started with.
- **Look back.** Every save, start and pause is kept as a revision. The revision list shows what each one changed and links the agents spawned under it; a revision shows its changes (prompt texts as a diff) and all its values.
- **Restore.** *Load into the form* on an old revision fills the form with its values; saving puts them in effect as a new revision.

Disk: reports, with their code and assets, and every agent's logs are kept. *Delete the workspaces of ended agents* (on by default) deletes a done agent's workspace, with its datasets and checkpoints; a failed agent keeps its own files there, without the copies of the reports it was given.

## Running real agents on a GPU node

With `SANDBOX=docker` every agent gets a container of its own: its workspace, the node's GPUs, the `etal` command, both coding-agent CLIs, and no network except the orchestrator's agent API and a proxy that only lets through the hosts of the **Network allowlist** setting. None of this is covered by `make test` beyond the command lines, so go through the checklist below once on a new node.

### Prerequisites

- Linux with Docker Engine, and your user in the `docker` group. Not rootless Docker and not Docker Desktop: containers must be able to reach the host on the Docker bridge. Do not run the orchestrator as root (Claude Code refuses to run unattended as root).
- For GPUs: the NVIDIA driver and the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). `docker run --rm --gpus all ubuntu nvidia-smi` must list them.
- A host firewall (ufw, firewalld), if any, must accept connections from the Docker network `etal` to the host; the ports are picked at startup and logged.

### Set up

```sh
make image              # builds etal-agent for your user; BASE=pytorch/pytorch:<tag> if the CUDA version does not fit your driver
make login-codex        # Codex subscription login, once (enable device code login in your ChatGPT security settings first)
make login-claude       # only if you are not logged in to Claude Code on this machine, or with SHARE_HOST_LOGINS=0
make agent-shell        # optional: a shell in the image with the agents' logins, eg. to run `claude auth status` or `codex login status`
SANDBOX=docker make run
```

- **Logins.** `DATA_DIR/home` is the home directory of every container. Claude Code agents use your own login: every container mounts your `~/.claude/.credentials.json` (in `CLAUDE_CONFIG_DIR` if you set it) read-write at the same place in its home, so you log in once. Nothing else of your home is mounted. Without a login of your own, or with `SHARE_HOST_LOGINS=0`, they use the one `make login-claude` keeps in `DATA_DIR/home`. Codex agents always use the login of `make login-codex` there: Codex saves a renewed token by replacing its file, which fails on a mounted file. The server log names the login file of each CLI at startup.
- **Token renewal.** A token an agent renews reaches your own file. One your own session renews (Claude Code replaces the file then) reaches the containers started after it, not those already running; if a running agent then needs to renew too, it fails with an expired login.
- **Keys instead of logins:** start with `CLAUDE_CODE_OAUTH_TOKEN` (a one-year subscription token printed by `claude setup-token`) in the environment, or with `ANTHROPIC_API_KEY` or `CODEX_API_KEY` and **Billing** set to *API key* in the settings (billed at API prices; then your login is not mounted either). A passed key or token wins over a login.
- **Codex with a login:** all agents use the one login file in `DATA_DIR/home`, which Codex renews about every 8 days. The agents should pick up each other's renewals, as Codex takes a lock and reads the file again before it renews; this has not been seen running. Do not copy that file elsewhere and use both copies: OpenAI warns that a renewal of one copy leaves the other with a spent token. To keep renewals out of a long run, log in again before it, or use `CODEX_API_KEY` with **Billing** set to *API key*.
- The server log shows `Docker sandboxes: agent API on http://<gateway>:<port>, proxy on ...` and, with GPUs, the GPU pool holds their real memory instead of the fake GPU.

### Checklist, cheapest first

1. **A fake swarm in Docker.** Set a goal, keep the model `fake` `mocked`, press Start. Agents end `done` with reports within seconds, as without Docker. Then change the model to `fake` `slow`: its agent stays in its container for an hour, which the next steps use.

   ```sh
   C=$(docker ps -q --filter label=etal.instance | head -1)      # the slow agent's container
   GW=$(docker network inspect etal -f '{{(index .IPAM.Config 0).Gateway}}')
   ```

2. **The network.** Each line with what must happen:

   ```sh
   docker exec $C etal status                                    # prints the agent's status: the agent API is reachable
   docker exec $C curl -sS -o /dev/null -w '%{http_code}\n' https://pypi.org/simple/    # 200: allowed, through the proxy
   docker exec $C curl -sS https://example.com                   # fails with a 403 from the proxy
   cat data/agents/*/logs/denied-hosts.log                       # lists example.com, as does the agent's page
   docker exec $C curl -sS -m 5 --noproxy '*' https://pypi.org   # fails: no name resolution or route without the proxy
   docker exec $C curl -sS -m 5 --noproxy '*' http://1.1.1.1     # fails: no route out
   docker exec $C curl -sS -m 5 --noproxy '*' http://$GW:8000/   # fails, connection refused: the interface is not reachable
   docker exec $C curl -sS -o /dev/null -w '%{http_code}\n' --noproxy '' http://127.0.0.1:8000/   # 403: not through the proxy either
   docker exec $C sh -c 'curl -sS -o /dev/null -w "%{http_code}\n" --noproxy "*" $ETAL_URL/settings'   # 404: the agents' listener has no interface
   time docker exec $C sh -c 'sleep 300 & echo started'          # returns within a few seconds
   ```

   Other services of the host that listen on all addresses (eg. sshd) are reachable from containers at `$GW`; firewall them if that matters.

3. **Interrupting.** Set *Time budget per agent* to 30 s and raise *Concurrent agents* by one, still with `fake` `slow`. The new agent turns `wrapping_up` after 30 s and `done` a second or two later. Ten seconds or more in between mean that the signal did not reach the processes in the container.

4. **A GPU lease with real torch**, in the slow agent's container:

   ```sh
   docker exec $C nvidia-smi --query-gpu=index,name,memory.total --format=csv    # the same list as on the host
   docker exec $C python3 -c "
   from etal_gpu import request_gpu
   import torch
   device = request_gpu(1000)
   print(device, torch.cuda.get_device_name(device))
   torch.empty(512, 2**20, device=device)   # 2 GB, over the lease of 1000 MB
   "
   ```

   It prints `cuda:0` with the name of GPU 0 of the list and then fails with `torch.OutOfMemoryError`, although the GPU has memory free: the lease limits torch. With GPUs of different kinds, also check that torch numbers them like the list.

5. **Claude Code.** On a machine with `claude` installed and logged in, `make check-claude` runs a few real sessions through the subprocess sandbox; it is also what checks that `--safe-mode` works together with `-p` and `--resume` (if it does not, drop the flag in `src/etal/harness/claude.py`). Then one real agent in Docker: model `claude` `claude-haiku-5-5` only, 1 concurrent agent, cost budget $0.50, a goal like "Find out how the learning rate affects the convergence of logistic regression on a small synthetic dataset; keep every run under a minute." It should propose, research and end `done` with a report. `data/agents/<id>/logs/session.log` is its output, and `denied-hosts.log` next to it shows what else it wanted to reach. With your login shared, `claude auth status` in `make agent-shell` shows your own account.

6. **Codex.** `make check-codex` (see below), then one agent like in step 5 with the model `codex` `gpt-6-luna`.

Pause the swarm and restart the server to get rid of the slow agents. If agents fail at once, the swarm pauses after three and the top bar shows the last failure. Containers of a crashed orchestrator are removed at the next start; `docker ps -a --filter label=etal.instance` lists what is there.

## Opt-in checks

Checks against the real coding-agent CLIs (a few cents each, not part of `make test`):

```sh
make check-claude   # Claude Code, logged in
make check-codex    # Codex CLI, logged in (`codex login`) or with CODEX_API_KEY
```

`make check-codex` keeps the raw output of every run in `codex-check/`. If it fails, send back the output of `codex --version`, the full output of the make command and the `codex-check/` folder; the docstring of `checks/test_codex_real.py` has the details.
