# Handover

What is left to do, for whoever continues on a machine with Docker, a GPU and the Codex CLI, and how to set up such a node (section 4).
`PLAN.md` is the target, `ARCHITECTURE.md` the current structure, `README.md` the overview.

## State

All 19 steps of `PLAN.md` §5 are implemented. The machine it was built on had no Docker, no GPU and no Codex CLI, so this is what has run:

- `make test`: the whole suite, including a fake swarm end to end.
- The four pages, seed reports and the overview, by hand in a browser against a fake swarm.
- Real Claude Code agents with the subprocess sandbox: `make check-claude`, and seven `claude-haiku-5-5` agents through the full lifecycle (propose, check, research, report, wrap-up).

Everything below has not run or is not built.

## 1. Never run: verify on the GPU node

Go through the checklist in section 4, "Running real agents on a GPU node"; it is ordered cheapest first and says what must happen at each step. What each step is the first run of:

- **The image.** `docker/Dockerfile` has never been built. Expect to fix something here (base image tag, CLI install steps, user and home set-up).
- **The Docker sandbox** (`sandbox/docker.py`, `backend.py`): container start and removal, `docker exec` sessions, the interrupt reaching the processes in the container, stale containers removed at start.
- **The network** (`sandbox/proxy.py`): the allowlisting proxy, the agents' own listener with only the agent API, no route around the proxy. After the first real agents, read their `logs/denied-hosts.log`: the default *Network allowlist* was written from documentation and probably misses hosts the CLIs or package managers legitimately need.
- **Your Claude Code login in containers** (`shared_login_volumes` in `harness/credentials.py`): every container mounts the host's `~/.claude/.credentials.json` as a single file. Whether a token renewal works through that mount is the main open point, because a file mounted on its own cannot be replaced by rename. The CLI's binary suggests it falls back to writing in place; this is not confirmed.
  1. *The mount.* In `make agent-shell`, `claude auth status` shows your own account. On the host, `ls -la data/home/.claude` shows nothing owned by root.
  2. *A renewal in a container reaches the host.* On the host, note `stat -c '%i %Y' ~/.claude/.credentials.json`. In `make agent-shell`, expire the token without replacing the file:

     ```sh
     jq '.claudeAiOauth.expiresAt=0' ~/.claude/.credentials.json > /tmp/c
     cat /tmp/c > ~/.claude/.credentials.json
     claude -p "say ok"
     ```

     It must answer; on the host the file must have the same inode, a newer time and an `expiresAt` in the future, and `claude -p "say ok"` must still work there. If the host's file still says 0, or the host is logged out, single-file mounting does not work: use `CLAUDE_CODE_OAUTH_TOKEN` (below) and correct the "Token renewal" bullet in section 4.
  3. *A renewal on the host does not reach running containers.* Claude Code replaces the file on the host, and a running container keeps the old one. An agent that then has to renew fails with an expired login. Watch for this when you use Claude Code yourself during a swarm.
  - `CLAUDE_CODE_OAUTH_TOKEN` (one year, from `claude setup-token`) has no renewals and is the robust choice for long runs. It is passed to agents whenever it is set and *Billing* is *Subscription*.
- **Codex logins are not shared.** Codex saves a renewed token by rename only (`codex-rs/login/src/auth/storage.rs`), which fails on a file mounted on its own and would leave the host with a spent token. Codex agents use the login of `make login-codex` in `DATA_DIR/home`. Sharing would need the host's whole `~/.codex` directory mounted into the containers, with `auth.json` in the agents' home as a symlink into it (Codex follows the symlink before renaming). That shows agents more of your home, so it is undecided. The alternative is to copy only `auth.json` between the host's and the agents' home in both directions, the newer file winning, at server start and whenever an agent starts or ends; OpenAI's CI guidance describes this write-back for separate copies. Not built.
- **Several Codex agents on one login.** They share the one `auth.json` in `DATA_DIR/home`. Per the source, a renewal takes a lock in that directory and reads the file again first, so a second agent should adopt the first one's renewal. Never seen running, and a renewal only happens about every 8 days, so a short run does not exercise it.
- **GPUs.** Detection through `nvidia-smi`, a lease with real torch (`etal_gpu.request_gpu`), and that torch numbers the devices like `nvidia-smi` on a node with different GPUs.
- **The GPU parts of the interface.** The GPU settings and the GPU summary of the Agents page are only shown on a node with a GPU, so they and their tooltips have not been seen in a browser since they were last changed.
- **Codex** (`harness/codex.py`): written from the documentation and source of `rust-v0.179.0` without running the CLI.
  - `make check-codex` is the first real run. It keeps every raw stream in `codex-check/`.
  - The fixtures in `tests/fixtures/codex/constructed/` are hand-written. Replace them with recorded streams from `codex-check/` (scrubbed of home paths and session ids), as was done for Claude in `tests/fixtures/claude/`.
  - Then one real Codex agent in Docker, which is also the first run of Codex through the proxy.
- **Claude Code in Docker.** `--safe-mode` together with the home shared by all containers, and several agents on one login at the same time.
- **Billing with a real CLI.** The *Billing* setting is covered by unit tests only: with *Subscription* and `ANTHROPIC_API_KEY` set on the server, the first line of a real agent's `logs/session.log` must contain `"apiKeySource":"none"`; with *API key* it must name `ANTHROPIC_API_KEY`, and in Docker `claude auth status` in a container must show no login of yours.
- **The overview agent with a real model.** The overview prompt has only run with the fake agent.

## 2. Known gaps

Not built. Each is small; none blocks a first real swarm.

- **Empty wrap-up reports.** An agent that runs out of budget before it has results still submits a report, which enters the library and is sampled like any other. One of the seven real agents produced such a stub. Undecided: keep them out of sampling, mark them, or leave it.
- **Codex cost.** Usage arrives only at the end of a turn, so the cost budget cannot stop a Codex run early (the time budget can), and the usage of Codex's own sub-agents is not counted at all. Undecided: disable its sub-agents (`--no-subagents`).
- **Claude sub-agent cost mid-run.** Exact for the main session; for Claude Code's sub-agents an estimate until the run ends (`harness/claude.py`), fitted on Haiku only. Check it against a larger model: `checks/test_claude_real.py` compares the streamed with the final cost.
- **No limits by default.** Agents have no cost or time budget and the swarm no spend cap until they are set in Settings. An agent that never submits then runs until the human stops it, and its Docker container until the orchestrator removes it; set a time budget for unattended runs.
- **One resume per agent.** An agent is resumed once, either to wrap up at the end of its budget or as a reminder when its session ended without a report. An agent that would need a second resume fails.
- **Pages that go stale.**
  - The Reports list does not refresh while agents submit.
  - The Settings page's "revision N in effect" does not follow Start/Pause in the top bar.
  - A "Paused" revision does not say whether the human or the automatic pause made it.
- **Agent page.** The collapsed "Resume message" box repeats what the transcript now shows inline; remove it.
- **The agents' home in Docker** (`DATA_DIR/home`) holds the CLIs' session files of every agent and is never cleaned.
- **Migrations are only as good as their steps.** An older data directory is upgraded at startup by the steps in `storage/migrations.py` (all or nothing, with a backup of the database). The tests catch a changed table or settings field without a step, but not a changed file layout under `DATA_DIR` or a stricter settings validation: a stored revision that no longer validates makes the server refuse to start until a step rewrites it. A crash during an upgrade leaves the database as it was, but file changes a step made are not undone; the backup is the way back. Data directories from before the versions (stamped with a schema hash) cannot be upgraded. No step exists yet, so the stepping has run only in tests.
- **List prices** (`harness/pricing.py`) are a hand-kept table; an unknown model is priced at the most expensive one.
- **A data directory changed by hand.** A deleted report folder fails every duplicate check and the agents given that report; a corrupt `citations.json` in a cited report fails an agent's submit after its report is stored. The pages themselves survive both.
- **Settings have no upper bounds**, eg. the number of concurrent agents.
- **The fake GPU's size** cannot be changed from the interface any more; it only matters for tests on a node without a GPU.
- **The tooltip texts** were written without the human reading them; worth one pass.

## 3. Decisions taken without the human, open to change

- Seed reports go to every new agent by default (a switch per seed) and count towards the minimum of reports an agent type needs before it is spawned (three for Compound and Criticize by default).
- The citations of an overview do not appear under "Cited by" of the reports it cites.
- The workspace of a done agent is deleted by default (the *Delete the workspaces of ended agents* setting).
- The swarm pauses itself after three failed agents in a row (*Pause after failures*).
- `CLAUDE_CODE_OAUTH_TOKEN` counts as a subscription login: it is passed to agents with *Subscription* billing only.
- `SHARE_HOST_LOGINS` is on by default, and a host login shadows one made with `make login-claude`.
- The reports picked for an assignment reach every agent that receives it, also of a type that is given no prior reports; the type filter keeps them away.
- A new assignment's probability defaults to 25%.
- With *API key* billing, an agent whose harness has no key on the server fails before it starts, and counts towards the automatic pause.
- An agent type of weight 0 is never spawned.
- The duplicate checker keeps its time limit of 30 minutes, although agents have no limits by default.

## 4. Running real agents on a GPU node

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

6. **Codex.** `make check-codex` (see Opt-in checks), then one agent like in step 5 with the model `codex` `gpt-6-luna`.

Pause the swarm and restart the server to get rid of the slow agents. If agents fail at once, the swarm pauses after three and the top bar shows the last failure. Containers of a crashed orchestrator are removed at the next start; `docker ps -a --filter label=etal.instance` lists what is there.

### Environment variables for real agents

- `DOCKER_IMAGE` - the image of the Docker sandboxes (default `etal-agent`, built by `make image`).
- `SHARE_HOST_LOGINS` - whether the Docker sandboxes use your own Claude Code login (default `1`; `0` for the login made by `make login-claude`, eg. to run the agents on another account).
- `CLAUDE_CODE_OAUTH_TOKEN` - a subscription token of Claude Code (from `claude setup-token`); with **Billing** *Subscription* (the default) passed to the Claude agents, which then use it instead of a login.
- `ANTHROPIC_API_KEY`, `CODEX_API_KEY` - API keys, passed to the agents of that CLI only with **Billing** *API key* in the settings, and then nothing of a subscription is: agents are billed per token at API prices. An agent whose key is not set fails at its start, with the missing variable named on the Agents page.

On macOS only the subprocess sandbox runs. Stopping an agent there kills the process groups of its commands, but not processes that left them (`setsid`, daemons): Linux finds those through `/proc`.

With the subprocess sandbox, real agents use the CLI logins of your own account (or the token or keys above; with API billing a key always wins over a login). Claude Code is started with `--safe-mode`, so your personal `CLAUDE.md`, skills, hooks, plugins and MCP servers do not reach the agents.

### Opt-in checks

Checks against the real coding-agent CLIs (a few cents each, not part of `make test`):

```sh
make check-claude   # Claude Code, logged in
make check-codex    # Codex CLI, logged in (`codex login`) or with CODEX_API_KEY
```

`make check-codex` keeps the raw output of every run in `codex-check/`. If it fails, send back the output of `codex --version`, the full output of the make command and the `codex-check/` folder; the docstring of `checks/test_codex_real.py` has the details.
