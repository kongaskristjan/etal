# Handover

[PLAN.md](PLAN.md) describes the target and [ARCHITECTURE.md](ARCHITECTURE.md) the implementation. For a new node, start with [section 4](#4-running-real-agents-on-a-gpu-node).

## State

All 19 steps in the plan have implementations. The following checks passed.

- **Local suite.** `make test` and `make lint`, including a scripted swarm end to end. Browser checks covered all four pages, seed reports and a scripted overview.
- **Docker.** The `etal-agent` image built successfully. `make check-docker` covered a scripted report, allowed and denied network requests, the agent API, an isolated home for API billing, process interruption and cleanup. Two concurrent scripted agents also wrapped up and submitted reports after a 30-second limit. Restarting the backend removed a stale container for its instance.
- **GPU.** On an RTX 5070 Ti, `make check-gpu` matched the device UUID, ran a calculation under a 128 MiB lease, saw PyTorch reject a 256 MiB allocation and checked release and usage accounting. Playwright checks covered the settings, active lease and queue on desktop and mobile.
- **Codex.** Five host CLI checks passed with Codex 0.179.0. Scrubbed recordings are in `tests/fixtures/codex/`. A Docker researcher and duplicate checker both ran `gpt-6-luna` through the proxy using a dedicated ChatGPT login. With a seed report present, the checker accepted the first proposal. The researcher submitted a report, code, plot and citations. Both sessions recorded usage. The proxy denied requests to regional `sdmntpr*.oaiusercontent.com` hosts without preventing completion.
- **Claude Code.** The subprocess checks and seven `claude-haiku-5-5` researchers exercised proposal, checking, research, submission and wrap-up on the host.

## 1. Remaining live checks

- Sign in with `make login-claude` and run the Docker smoke check below with Claude Code, including `--safe-mode` and the proxy.
- Observe concurrent agents sharing a provider login through a natural token renewal.
- Verify API billing with live provider keys. Docker home isolation has been checked with a scripted test.
- Run `make check-gpu` on a node with several different GPUs to check device ordering.
- Choose a real **Overview model** and request an overview of completed reports.

## 2. Known gaps

- **Empty wrap-up reports.** An agent that runs out of budget before it has results still submits a report, which enters the library and is sampled like any other. One of the seven real agents produced such a stub. Undecided: keep them out of sampling, mark them, or leave it.
- **Codex cost.** Usage arrives only at the end of a turn, sometimes a few seconds after the report is accepted, so the cost budget cannot stop a Codex run early (the time budget can), and the usage of Codex's own sub-agents is not counted at all. Undecided: disable its sub-agents (`--no-subagents`).
- **Claude sub-agent cost mid-run.** Exact for the main session; for Claude Code's sub-agents an estimate until the run ends (`harness/claude.py`), fitted on Haiku only. Check it against a larger model: `checks/test_claude_real.py` compares the streamed with the final cost.
- **No limits by default.** Agents have no cost or time budget and the swarm no spend cap until they are set in Settings. An agent that never submits then runs until the human stops it, and its Docker container until the orchestrator removes it; set a time budget for unattended runs.
- **One resume per agent.** An agent is resumed once, either to wrap up at the end of its budget or as a reminder when its session ended without a report. An agent that would need a second resume fails.
- **Pages that go stale.**
  - The Reports list does not refresh while agents submit.
  - The Settings page's "revision N in effect" does not follow Start/Pause in the top bar.
  - A "Paused" revision does not say whether the human or the automatic pause made it.
- **Agent page.** The collapsed "Resume message" box repeats what the transcript now shows inline; remove it.
- **The agents' home in Docker** (`DATA_DIR/home`) keeps subscription agents’ CLI session files indefinitely.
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
- The reports picked for an assignment reach every agent that receives it, also of a type that is given no prior reports; the type filter keeps them away.
- A new assignment's probability defaults to 25%.
- With *API key* billing, an agent whose harness has no key on the server fails before it starts, and counts towards the automatic pause.
- An agent type of weight 0 is never spawned.
- The duplicate checker keeps its time limit of 30 minutes, although agents have no limits by default.

## 4. Running real agents on a GPU node

### Prerequisites

Use Linux with Docker Engine and a non-root user who can run Docker. The backend requires a host bridge that containers can reach. Rootless Docker and Docker Desktop are unsupported. For CUDA, install the NVIDIA driver and [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html). Check that `docker run --rm --gpus all ubuntu nvidia-smi` lists the GPUs.

The internal Docker network `etal` reaches the host through its gateway. Allow connections from that bridge to the agent API and proxy ports logged at startup. Other host services listening on all addresses may also be reachable at the gateway.

### Build and check the node

```sh
make image           # builds etal-agent for the current user
make check-docker    # needs access to PyPI
make check-gpu       # needs at least 512 MiB free on GPU 0
```

These checks use temporary data directories and require no CLI login. Set `DOCKER_IMAGE` to choose another image name. If the driver requires a different CUDA version, set `BASE=pytorch/pytorch:<tag>` for `make image`.

### Choose billing and start the server

Use the same `DATA_DIR` for login and server commands. The default is `./data`. For **Subscription** billing, run the login command for each provider you intend to use.

```sh
make login-codex     # approve device sign-in with ChatGPT
make login-claude    # sign in with Claude
make agent-shell     # optional, for codex login status or claude auth status
SANDBOX=docker make run
```

Subscription containers share `DATA_DIR/home` with the login commands. The CLIs store their dedicated logins there in `.codex/auth.json` and `.claude/.credentials.json`. The host CLI login files stay outside Docker. If set on the server, `CLAUDE_CODE_OAUTH_TOKEN` takes precedence for Claude subscription sessions.

For **API key** billing, skip the login commands. Set `ANTHROPIC_API_KEY` or `CODEX_API_KEY` in the server environment and select **API key** in Settings. Each container uses a private home and receives only its provider’s key. A missing key fails the agent before startup. The container and its private home are removed together.

### Run one researcher

1. To test duplicate checking, first import a seed on **Reports**. With an empty library, the first direction is accepted automatically.
2. In **Settings**, choose a small goal, such as comparing three learning rates on a synthetic dataset. Choose a single researcher model, for example `codex` / `gpt-6-luna` or `claude` / `claude-haiku-5-5`. Set **Duplicate checker model** separately. Both the checker and **Overview model** default to scripted agents.
3. Set **Concurrent agents** to 1. For a short run, try a 180-second time budget, 35 seconds for wrap-up, a 60-second duplicate check limit and a $0.50 cost budget. Codex reports usage at turn completion, so use a time limit even when you set a cost budget.
4. Press **Start**, then **Pause** once the researcher appears. The running agent continues. On **Agents**, check the proposals, verdict, transcript and eventual usage. On **Reports**, open the report and its code.
5. For connection failures, inspect `DATA_DIR/agents/<id>/logs/denied-hosts.log` alongside `session.log`. Check what the agent needed before changing **Network allowlist**.

### Host CLI checks

`make check-codex` and `make check-claude` use the subprocess backend and consume real provider quota. They use the host CLIs and credentials independently of the Docker login commands. `make check-codex` writes raw streams to `codex-check/`. Scrub local paths and session IDs before using recordings as fixtures.

On macOS only the subprocess sandbox runs. Stopping an agent there kills its process groups but can miss detached processes. Linux finds them through `/proc`.
