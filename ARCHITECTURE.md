# Architecture

See `PLAN.md` for the target design. This file describes what exists.

## Process

One Python process: a FastAPI app served by uvicorn on `127.0.0.1:$PORT`. Its lifespan hook owns the process-wide resources: it opens the `Storage` on `DATA_DIR` (`app.state.storage`), marks agents interrupted by the previous shutdown as failed, brings up the sandbox backend chosen by `SANDBOX` (`backend.py`), builds the `Orchestrator` (`app.state.orchestrator`) with it, mounts its agent API and runs it until shutdown. With the subprocess backend, agents reach the API at the server's own address, `http://127.0.0.1:$PORT`; the Docker backend serves it to its containers on a second listener (see Docker sandbox).

```mermaid
flowchart LR
    main["__main__.py<br/>Config.from_env()"] --> app["app.py<br/>create_app(config)"]
    app --> healthz["GET /healthz"]
    app --> web["web.install(app)<br/>human UI pages, /static"]
    app --> storage["storage.Storage<br/>app.state.storage"]
    app --> backend["backend.sandbox_backend<br/>subprocess or docker"]
    backend --> orchestrator
    app --> orchestrator["orchestrator.loop.Orchestrator<br/>app.state.orchestrator"]
    orchestrator --> api["/agent-api/*"]
    orchestrator --> storage
    storage --> db[("DATA_DIR/etal.db")]
    storage --> files[("DATA_DIR/reports, agents, kit")]
```

## Directory structure

```
pyproject.toml   uv project, ruff and pytest config
Makefile         install, run, test, test-min-python (the suite on Python 3.12), lint, format;
                 check-claude, check-codex (opt-in real CLI sessions);
                 check-docker, check-gpu (opt-in checks in real containers);
                 image, login-claude, login-codex, agent-shell (the Docker sandboxes)
docker/Dockerfile  the image of the Docker sandboxes
scripts/install.sh  installs the per-project Bash launcher into ~/.bashrc
src/etal/
  config.py      Config from env: PORT (default 8000), DATA_DIR (default ./data), SANDBOX
                 (subprocess, or docker on Linux only), DOCKER_IMAGE; plus the
                 detected GPUs
  app.py         create_app(config): FastAPI app with /healthz and the human UI; its lifespan
                 owns the storage, the sandbox backend and the orchestrator
  backend.py     sandbox_backend(config, storage): what the orchestrator needs for the chosen
                 backend; for Docker also the containers' agent API listener and the proxy
  __main__.py    detects the GPUs, upgrades the data directory (or refuses it), runs the app with
                 uvicorn on 127.0.0.1
  settings.py    Settings (immutable, validated swarm settings) and their revisions in storage
  storage/       persistence behind one client; re-exports Storage and the row types
    client.py              Storage: opens the connection, checks the version, creates the
                           schema, composes the areas
    migrations.py          VERSION, STEPS, upgrade(), Upgrade (what a step gets), DataDirError
    base.py                StoreBase (connection + data dir shared by the areas), utc_now()
    agents.py              AgentsStore: agents table, agent folders; SpecialType, AgentStatus
    reports.py             ReportsStore: reports + citations tables, reports/ folders;
                           CitationType
    proposals.py           ProposalsStore: ranked directions and checker verdicts; Verdict
    deliveries.py          DeliveriesStore: reports given to agents; DeliveryReason
    usage.py               UsageStore: append-only usage log and its totals
    assignments.py         AssignmentsStore: instructions new agents receive with a probability,
                           and which agents received them
    settings_revisions.py  SettingsRevisionsStore: opaque JSON revisions
  sandbox/
    base.py        Sandbox and Process interfaces
    subprocess.py  SubprocessSandbox: local processes with a small environment; spawn()
    docker.py      DockerSandbox: a container per agent through the docker CLI;
                   ensure_network(), remove_stale_containers()
    proxy.py       AllowlistProxy: the containers' only way out, by host name; host_allowed()
  harness/
    base.py        Harness interface, the events SessionStarted/Usage/Result, Parser
    transcript.py  Entry and Kind: the human-readable transcript of a session log; its helpers
    session.py     Session (runs one harness command, logs and parses its output), SessionOutcome
    claude.py      ClaudeHarness: the Claude Code CLI (`claude -p`, stream-json) and its parser
    codex.py       CodexHarness: the Codex CLI (`codex exec --json`) and its parser
    claude_transcript.py, codex_transcript.py   their output lines as transcript entries
    pricing.py     list prices per model, request_cost(), summed_cost(); a fallback price for
                   unknown models
    models.py      CURRENT_MODELS: the models the Settings page offers per harness; harness_of()
    credentials.py Billing (subscription or api); credentials_env(harness, billing): the
                   subscription token or the API key passed into its sandboxes, MissingApiKey;
                   missing_api_keys() for the Settings page
    fake.py        FakeHarness: runs fake_agent.py; the model name is its behaviour
    fake_agent.py  scripted agent, duplicate checker and overview agent without an LLM
  orchestrator/
    loop.py      Orchestrator: spawns agents and runs each through its life, launches the
                 overview agent; session_log()
    sampling.py  choose_type, choose_model, roll_assignments, sample_reports: the random
                 choices at spawn
    prompts.py   agent_prompt, overview_prompt, the resume messages, checker_prompt
    sessions.py  run_session: one harness run with usage logging, cost limit and deadline
    api.py       agent_api_router: the agent-facing HTTP API; deliver_report, clear_workspace,
                 gpu_usage_logger
    checker.py   Checker protocol, CheckResult; SessionChecker (LLM session), parse_verdict,
                 CheckEnded
    library.py   write_library: every report's text and an index, for the checker and the
                 overview agent
    gpu.py       GpuPool (VRAM leases, FIFO queue), gpu_router (the lease endpoint),
                 detect_gpus (nvidia-smi)
  agentkit/      stdlib-only files shipped into the sandbox; install_kit(directory)
    cli.py       the `etal` command: the agent's only way to the agent API
    gpu.py       request_gpu(mb): holds a lease for the process's life, limits torch
  reports/
    ingest.py    validate_report, write_citations: report folder validation and citations.json
    seed.py      import_seed: a folder written by the human becomes a seed report
  web/           the human UI: server-rendered pages with htmx
    __init__.py      install(app): discovers the pages, builds the navigation, mounts /static
    ui.py            shared by pages: templates, render(), NavEntry, formatting filters,
                     form_values(), form_lists(), RowId, whole_number(), require_same_origin(),
                     type_class(), type_choices(), tip()
    errors.py        the answers to refused and failed requests (see Errors)
    swarm.py         SwarmStatus for the header control; save_checked(), set_running()
    settings_form.py the Settings form as data: Field types, GROUPS, to_form(), from_form()
    settings_diff.py a revision's displayed values, changes between two revisions, line_diff()
    markdown.py      render_markdown, render_report: report markdown to sanitised HTML; rewrite_url
    report_files.py  resolve (safe paths inside a report folder), list_files, raw_response
    seed_upload.py   bounded multipart folder upload and temporary staging for seed import
    seed-guide.md    copyable instructions for coding agents preparing seed reports
    agent_logs.py    read (whole lines of a log by byte range), the agent files a page may
                     serve, denied_hosts
    pages/
      reports.py     the Reports page: list, report view, file viewer, raw files, boost,
                     adding a seed report, asking for an overview
      agents.py      the Agents page: live list with the GPU summary, agent view, logs, stop
      assignments.py the Assignments page: form with report picker, live list, change, stop,
                     the switch for several assignments per agent
      settings.py    the Settings page: form, revisions, and the swarm start/pause routes
    templates/
      base.html      page frame, top navigation, the swarm control (`_swarm.html`), the bar
                     for refused requests
      error.html     the page of a refused or failed request
      <page>/        a page's templates, partials start with `_`; `agents/_macros.html` has the
                     agent link and status chip used everywhere, `settings/_widgets.html` a
                     macro per field type
    static/
      app.css        shared look: colours (light and dark), frame with the swarm control,
                     tables, controls, filters, notices, field problems, side columns, chips
      app.js         shows refused and failed htmx requests in the bar
      filters.js     keeps empty filters out of the URLs of filter forms
      popovers.js    tooltips and citation popovers: open, place, close
      <page>.css, <page>.js   a page's own styles and behaviour
      vendor/        htmx and KaTeX (script, styles, woff2 fonts), served locally
tests/           pytest suite; conftest.py has the fake swarm fixtures and QuickServer;
                 fixtures/claude/ and fixtures/codex/ hold scrubbed CLI streams;
                 fake_docker.py stands in for the docker CLI;
                 schemas/v<N>.json records each data directory version (tables, settings fields,
                 sample rows), written by schema_record.py (`make schema`)
checks/          opt-in checks against the real CLIs, not part of `make test`
```

## Storage

`Storage(data_dir)` is the only way to the persisted state. It holds one SQLite connection (WAL, foreign keys on, plain SQL) and the folder tree below. Its calls are short, synchronous and commit before returning; they are made from the event loop thread.

Each area module owns its `SCHEMA` (`CREATE TABLE` statements, run when a new database is created), its row dataclasses and a mixin class with its queries. `Storage` inherits all the mixins, so the client has one flat method namespace and a new query is added in its area's module only.

```mermaid
classDiagram
    StoreBase <|-- AgentsStore
    StoreBase <|-- ReportsStore
    StoreBase <|-- ProposalsStore
    StoreBase <|-- DeliveriesStore
    StoreBase <|-- UsageStore
    StoreBase <|-- AssignmentsStore
    StoreBase <|-- SettingsRevisionsStore
    AgentsStore <|-- Storage
    ReportsStore <|-- Storage
    ProposalsStore <|-- Storage
    DeliveriesStore <|-- Storage
    UsageStore <|-- Storage
    AssignmentsStore <|-- Storage
    SettingsRevisionsStore <|-- Storage
    class StoreBase {
        data_dir
        db
    }
```

Rows are returned as frozen dataclasses; timestamps are ISO 8601 UTC text; closed value sets (`AgentStatus`, `SpecialType`, `CitationType`, `DeliveryReason`, `Verdict`) are `StrEnum`s stored as their text. Agent and report types are plain text.

### Versions and migrations

`PRAGMA application_id` marks the database as et al.'s, and `PRAGMA user_version` holds its version. `migrations.VERSION` is one more than the number of `STEPS`; `STEPS[i]` turns version i + 1 into i + 2, as SQL or as a function given an `Upgrade` (the transaction, `rewrite_settings()` for the stored settings documents, `move()`/`write()`/`remove()` for files, undone on failure). `__main__` calls `upgrade(data_dir, check=settings.document_problems)` before anything else opens the data directory; `Storage` then opens only a database of `VERSION` (or creates a new one at it) and raises `DataDirError` otherwise.

```mermaid
flowchart TD
    start["upgrade(data_dir)"] --> kind{"database"}
    kind -->|none or empty| fresh["Storage creates it at VERSION"]
    kind -->|no et al. mark| predates["refused: predates versions"]
    kind -->|version > VERSION| newer["refused: newer et al."]
    kind -->|version = VERSION| check{"every settings document reads?"}
    check -->|no| refused["refused: needs a step"]
    kind -->|version < VERSION| backup["copy the database to etal-v&lt;version&gt;-&lt;time&gt;.db<br/>(SQLite backup API, WAL included)"]
    backup --> steps["BEGIN IMMEDIATE; the steps after the version, in order"]
    steps --> final["foreign_key_check; every settings document reads; user_version = VERSION; COMMIT"]
    steps -->|a step raises| undo["ROLLBACK, undo file changes, delete the copy;<br/>refused, naming the directory, versions and step"]
    final -->|fails| undo
```

`tests/schemas/v<N>.json` records each version's tables, the settings fields with their types and sample rows made by that version's client. `test_migrations.py` fails when the current tables or settings fields differ from the record of `VERSION`, and upgrades the sample of every recorded version, comparing the result with a new database (columns, keys, indexes) and reading it through `Storage` and `Settings.from_dict`. Stored settings documents read tolerantly (a missing key gets its default, an unknown one is ignored), so a setting added with a default needs no step.

### Types

| | Values | Meaning |
|---|---|---|
| researcher types | the names of `Settings.agent_types` (by default `independent`, `compound`, `criticize`, `online`) | Spawned at random, receive assignments. The human can rename or remove a type; its agents and reports keep the old name. |
| `SpecialType.OVERVIEW` | `overview` | A special agent, launched by the human, and its report. The duplicate checker is a session on behalf of an agent, not an agent row. |
| `SpecialType.SEED` | `seed` | A report written by the human, without an author. |

An agent row's type is a researcher type or `overview`; a report has its author's type or `seed`. A type name is lower-case letters, digits and single hyphens, starting with a letter, at most 30 characters, so that `<type>-<agent id>` is a safe report id, folder name and URL segment.

Research reports are all but the overviews (`list_research_reports`): only they are given to agents, sampled, counted for a type's `min_reports` and shown to the checker. `citations_to`, `list_citations(counted=True)` and the cited-by counts of `list_report_summaries` leave out citations made by overviews, so an overview never changes how a report looks.

### Tables

```mermaid
erDiagram
    settings_revisions ||--o{ agents : "spawned under"
    assignments ||--o{ received_assignments : "received as"
    agents ||--o{ received_assignments : "receives"
    agents |o--o| reports : "writes"
    agents ||--o{ proposals : "proposes"
    agents ||--o{ deliveries : "receives"
    reports ||--o{ deliveries : "given to"
    reports ||--o{ citations : "source"
    reports ||--o{ citations : "target"
    agents ||--o{ usage_log : "incurs"

    agents {
        text id PK "6 hex chars"
        text type "current type"
        text spawned_type
        text status
        text harness
        text model
        int settings_revision_id FK
        text human_message "the overview agent's"
        text accepted_direction
        text session_id "harness session, for resuming"
        text api_token UK
        float cost_budget_usd "null: no limit"
        real time_budget_s "null: no limit"
        text created_at
        text started_at
        text finished_at
        text failure_reason
        text report_id FK
    }
    reports {
        text id PK "type-agent id, the folder name"
        text agent_id FK "null for a human seed report"
        text type
        text title
        text abstract
        text created_at
        real boost "human multiplier, default 1.0"
        int give_to_all "a seed every new researcher gets"
    }
    citations {
        text source_id PK, FK
        text target_id PK, FK
        text type PK
    }
    proposals {
        text agent_id PK, FK
        int rank PK "1 is the favourite"
        text direction
        text verdict "null until checked"
        text checker_note
        text closest_report_ids "JSON list"
        text created_at
    }
    deliveries {
        text agent_id PK, FK
        text report_id PK, FK
        text reason
        text delivered_at
    }
    usage_log {
        int id PK
        text agent_id FK
        text created_at
        int input_tokens
        int output_tokens
        int cache_read_tokens
        int cache_write_tokens
        real cost_usd "list price"
        real gpu_mb_seconds
    }
    assignments {
        int id PK
        text instruction
        real probability "0 to 1"
        int max_agents "null: no maximum"
        text agent_type "null: any type"
        text report_ids "JSON list"
        text created_at
        text stopped_at
    }
    received_assignments {
        text agent_id PK, FK
        int assignment_id PK, FK
    }
    settings_revisions {
        int id PK
        text created_at
        text document "opaque JSON"
    }
```

A report is delivered to an agent at most once; the first reason is kept (`initial`, `assignment`, `seed`, `citation`, `fallback`, or `request` for a fetch by the overview agent). Usage rows are increments, and a report's usage is the total of its author agent.

### Data directory

```
DATA_DIR/
  etal.db                     the SQLite index (plus its -wal and -shm files)
  reports/<report id>/        a stored report folder: report.md, assets/, code/, citations.json
  agents/<agent id>/
    workspace/                the agent's working directory; cleared when the agent ends (below)
    logs/                     model.json, prompt.md, session.log, resume.md
                              checker-model.json, checker-prompt.md, checker.log, verdict.json
                              denied-hosts.log (hosts the proxy refused the agent)
    checker/                  the workspace of a running duplicate check, deleted when it ends
  kit/                        the agent kit, on PATH and PYTHONPATH of every sandbox
  home/                       shared Docker home for subscription logins, sessions and caches
```

`store_report` indexes a report and copies or moves its folder into `reports/` as one step: the rows are only committed once the folder is in place. `create_agent` creates the agent's `workspace/` and `logs/`.

Only `reports/` and `logs/` are read by the pages. With the `delete_workspaces` setting on (the default), `clear_workspace` runs when an agent's task ends, and at startup for the agents a restart interrupted: a `done` agent's workspace is deleted (its report, code and assets are in `reports/`), a failed agent's keeps what it wrote but loses the copies of stored reports in `workspace/reports/`.

## Report ingestion

`reports/ingest.py` is pure filesystem code; the citation types are storage's `CitationType`. `validate_report(folder, reports_root, max_bytes)` checks a submitted `<type>-<id>/` folder (its name is the report id) and returns title, abstract, typed citations and a list of problems (broken links, untyped citations, figures in `assets/` that report.md does not show, ...), each phrased so the submitting agent can fix it. The caller copies an accepted folder into storage and then calls `write_citations`; for an overview it writes the report's own file only (`one_way`), so the cited reports' files do not name it.

`reports/seed.py` has `import_seed(storage, folder, max_bytes, give_to_all)` for the human's own report: the folder is validated where it lies, under its own name, and then stored as `seed-<6 hex>` (an id no agent has) without an author. It returns the report, or the problems to fix in the folder. The seed form can copy a folder from an absolute path on the server or upload a folder chosen in the browser. `web/seed_upload.py` uses a bounded multipart stream with disk spooling, rejects unsafe or conflicting relative paths, restores the folder tree in temporary storage and passes it to `import_seed`. The seed importer also rejects `.etal` and active swarm data folders.

The Add seed report page displays `web/seed-guide.md` as copyable Markdown instructions for coding agents, with a complete example report, training script and figure.

```mermaid
flowchart LR
    submit["submitted folder"] --> validate["validate_report"]
    validate -->|problems| agent["back to the agent"]
    validate -->|ok| copy["caller copies into reports/"] --> write["write_citations"]
```

Rules (headings and links come from the markdown-it token stream, so code is ignored):

- `report.md` starts with the only `# Title` heading and has a non-empty `## Abstract` section.
- No symlinks; total folder size within the limit.
- Links and images are `http(s)` URLs (links only) or relative paths that stay inside the report folders and point at existing files: the report's own, or those of a report in `reports_root`.
- A link into another report is a citation; its text must end in one of the seven types, eg. `[this report (builds upon)](../compound-1a2b3c/report.md)`.

`citations.json` in every report folder, deduplicated and sorted:

```json
{"cites":    [{"report": "compound-1a2b3c", "type": "builds upon"}],
 "cited_by": [{"report": "criticize-4d5e6f", "type": "reproduces"}]}
```

## Agent API

`agent_api_router(storage, pool, checker, settings, on_submitted)` builds the router an agent talks to, with its bearer token (`agents.api_token`) on every request. `settings` is a callable returning the current settings; `max_report_mb` and `gpu_limit_mb` are read per request. `on_submitted(agent_id)` is called once a report is stored. Replies are JSON: a success carries `budget` (cost left in list-price dollars from the usage log, time left since `started_at`; null for a budget the agent does not have), a refusal is `{"detail": text}` whose text names the `etal` command to run next. All routes run on the event loop.

| Route under `/agent-api` | Operation |
|---|---|
| `GET /status` | type, proposal state (`not_proposed`, `checking`, `accepted`, `fallback`), its type's instruction, direction, report folder, GPU limit (null on a node without a GPU, which `etal status` tells the agent) |
| `GET /reports` | the reports delivered to the agent: id, type, title, abstract |
| `GET /reports/{id}/citations` | live from the database: what a delivered report cites and what cites it, each with type, title and whether the agent has it |
| `POST /reports/{id}/fetch` | deliver a report that cites, or is cited by, a delivered one (reason `citation`); any report for an overview agent (reason `request`) |
| `POST /propose` | `{"directions": [3 to 5]}`; stays open until the outcome is stored |
| `POST /submit` | validate the agent's report folder; problems go back to the agent, a valid report is stored |
| `POST /gpu/lease` | see GPU leases |

Reports never travel over HTTP. `deliver_report(storage, agent_id, report_id, reason)` copies `DATA_DIR/reports/<id>/` into the agent's `workspace/reports/<id>/` (a host directory mounted into the sandbox) and records the delivery. The agent writes its own report into `workspace/reports/<type>-<agent id>/` next to them, so relative links between reports resolve the same way as in storage.

### Propose

```mermaid
flowchart TD
    call["POST /propose"] --> stored{"proposals stored?"}
    stored -->|no| add["store proposals<br/>status proposing"]
    stored -->|yes| pending
    add --> pending{"verdicts stored?"}
    pending -->|no| check["await the agent's check task<br/>(started if not running)"]
    check -->|checker raised| retry["503: propose again"]
    check --> outcome
    pending -->|yes| outcome["reply with the stored outcome"]
```

A proposal is made once: later calls ignore their directions and wait for, or return, the stored outcome, so a cut-off `etal propose` is simply repeated. A reproduction has no mechanism of its own: an agent whose type's instruction allows reproductions (by default Criticize) says in the direction which report it reproduces, and the checker, which is given that instruction and whose prompt states the rule, does not call that a duplicate. The check runs as its own task per agent, shielded from the request that started it. Its outcome is applied in this order, the verdicts last because their presence marks the outcome as stored:

- **A rank is accepted:** `accepted_direction` set; ranks before it get verdict `duplicate`, ranks after it stay unchecked.
- **None is accepted:** the agent's type becomes the `fallback_type` of the settings, and the closest reports named by the checker are delivered (reason `fallback`); `accepted_direction` stays empty. `etal status` then tells the agent its new type's instruction.
- Then the report folder `workspace/reports/<type>-<agent id>/{assets,code}/` is created, as the type is final only now, and the status becomes `researching`.

The API only moves an agent's status forward along the lifecycle (`proposing`, `researching`, `done`), so a status set meanwhile by the orchestrator (`wrapping_up`, `failed`) is kept.

### Submit

```mermaid
flowchart LR
    submit["POST /submit"] --> validate["validate_report<br/>+ every cited report was delivered"]
    validate -->|problems| agent["accepted: false, problems"]
    validate -->|ok| store["store_report (copy)<br/>write_citations<br/>status done"]
```

Submitting needs a decided proposal; after success it only reports that the report is already stored.

### Overview agent's rules

An agent of type `overview` uses the same API with these differences, all decided by its type:

| Operation | Researcher | Overview agent |
|---|---|---|
| report folder | created when the proposal is decided | created at launch (`can_write`) |
| `propose`, `reports` | as above | refused with what to do instead |
| `citations` | of a delivered report | of any research report |
| `fetch` | along citation links | any research report |
| `submit` | every cited report was delivered | may cite any report; citations are written one way |

For every agent, an overview report does not exist: it cannot be fetched and is left out of citation lists.

## Agent kit

`etal` (`agentkit/cli.py`) is a single standard-library file with no imports from the package. It reads `ETAL_URL` and `ETAL_TOKEN`, offers one subcommand per API operation (`status`, `reports`, `citations`, `fetch`, `propose`, `submit`) and renders the JSON replies as short plain text ending in the budget line, which is left out for an agent without a budget. Its `--help` texts are the agent's manual: the lifecycle, the GPU helper import, the report format. `propose` has no timeout. Exit codes: 0 done, 1 refused (reason and next step on stderr), 2 usage, 3 orchestrator unreachable.

`install_kit(directory)` copies the kit into a directory as the executable `etal` and the module `etal_gpu.py`. A sandbox puts that directory on `PATH` and `PYTHONPATH`.

## Fake agent

`harness/fake_agent.py` is a standard-library script that plays an agent's lifecycle through the `etal` command and its text output, so tests take the same path as LLM agents. It loads the `etal` found on `PATH` once and runs its `main()` in its own process for each call, which saves a Python start per step. It is started in the agent's workspace like a harness CLI:

```
fake_agent.py --model mocked|slow|crash|bad-report|linger|checker|overview [--resume <session id>] "<prompt or message>"
```

It prints one JSON object per line: `{"type": "session", "session_id"}`, then `{"type": "usage", "input_tokens", "output_tokens", "cost_usd"}` after each step (the run's running total, like the harness `Usage` event), finally `{"type": "result", "ok", "text"}`. `FakeHarness` (`harness/fake.py`) builds the command line, from the Python and the script path as its sandbox sees them, and parses these lines.

Its steps: look at the given reports and fetch one related report, propose three directions, run a pure-Python logistic regression that takes a GPU lease, write the report (stating its direction) with an SVG loss curve and typed citations of every report it has, submit. Each step is skipped or safely repeated when its result exists, which is what makes `--resume` work. `slow` sleeps after training (`ETAL_FAKE_SLOW_S`), `crash` exits non-zero after proposing, `bad-report` first submits an invalid report and fixes it, `linger` goes on printing usage lines after submitting.

The directions are questions drawn from a pool by the agent id. An agent that was given reports flocks: its first direction repeats the one stated in its first report, so the checker has something to reject. An agent whose type's instruction mentions reproducing, with an even id, proposes to reproduce that report instead and cites it as `reproduces`.

`--model checker` is the scripted duplicate checker, run in a checker workspace (see Duplicate checker): a direction is a duplicate of every report whose `report.md` contains its text; a direction starting with "Reproduce" and naming an indexed report is not, if the proposing type's instruction mentions reproducing.

`--model overview` is the scripted overview agent: it reads `index.json`, fetches the newest report for its figure, writes an overview that cites the five newest reports and reuses that figure by relative link, and submits.

## Settings

`Settings` is a frozen dataclass of everything the human can change during a run: `running`, the goal, the agent instructions, the `agent_types` (each a name, an instruction, a weight, its number of prior `reports` and the `min_reports` that must exist) and the `fallback_type`, which must be one of them, sampling parameters, the optional per-agent cost and time budgets and their wrap-up grace, the optional spend cap (all three empty, that is no limit, by default), the number of failed agents in a row that pauses the swarm, whether an agent can receive several assignments (`several_assignments`), GPU and report size limits, whether ended agents' workspaces are deleted (`delete_workspaces`), the `network_allowlist` of the Docker sandboxes' proxy, the weighted `models` regular agents are sampled from, the `billing` (subscription or API key), the duplicate checker's model, prompt and time limit, and the overview agent's model and prompt. Building one validates it and raises `SettingsError` with every problem as a message for the Settings page; it normalises where the intent is clear (stripped text, lower-case type names, allowlist entries as lower-case host names).

Each saved change is a new row in `settings_revisions`, holding `Settings.to_dict()`. `from_dict` ignores unknown keys and defaults missing ones.

A `ModelRef` selects a harness and model, with optional `effort`, `subagent_model` and `subagent_effort`. Empty values leave the CLI defaults in effect. The checker and overview each have one reference. A researcher's `ModelChoice` adds a sampling weight, so one model can appear at several effort levels. `harness.models.effort_levels` gives the available levels for each model. Sub-agents use the same CLI as their parent. Their model and effort are defaults that a particular sub-agent launch can override.

- `current_settings(storage)` → `(settings, revision id)`: the latest revision, or the defaults and `None` before the first save. The orchestrator calls it on every decision, so changes apply without a restart; an agent records the revision it was spawned under.
- `save_settings(storage, settings)` → revision id: a new revision unless the settings equal the current ones.
- `settings_at(storage, revision id)`: the settings in effect at that revision.

## Orchestrator

`Orchestrator(storage, base_url)` (`orchestrator/loop.py`) is the swarm of one data directory.

```mermaid
classDiagram
    class Orchestrator {
        router: the agent API
        pool: GpuPool
        checker: SessionChecker
        harnesses: fake, claude, codex
        active_agent_ids: hold a slot
        running_agent_ids: all tasks
        pause_reason
        idle_reason
        settings()
        wake()
        stop_agent(agent id)
        launch_overview(message)
        start()
        stop()
    }
    Orchestrator --> GpuPool : the node's GPUs, or one fake GPU of fake_gpu_mb
    Orchestrator --> SessionChecker
    Orchestrator --> Harness : by name
    Orchestrator --> Sandbox : one per agent and per check
    SessionChecker --> Harness
    SessionChecker --> Sandbox
```

It runs one spawner task and one task per active agent; these tasks are the concurrency slots. Duplicate checks run inside the propose request's check task and hold no slot. The kit is installed once into `DATA_DIR/kit`. `stop()` cancels all tasks: every sandbox is stopped and agents without a report are failed. `stop_agent()` cancels one agent's task the same way for the human; the agent fails as "stopped by the human". When an agent's task ends for any reason, a duplicate check still running for it is ended too (`SessionChecker.end`), and its workspace is cleared (`clear_workspace`, see Data directory).

### Spawning

The spawner looks at the current settings on every tick (1 s), when an agent ends and on `wake()`. It spawns while `running`, while fewer than `concurrency` agents are active, and while the swarm's total logged cost is below `spend_cap_usd`. Per agent (`sampling.py`, all with one random generator):

- **Type:** drawn by `weight` from the `agent_types` with a weight above 0 whose `min_reports` research reports exist. When there is none, nothing is spawned and `idle_reason` says why (shown in the swarm control and logged once); it is cleared at the next spawn.
- **Model.** Drawn by weight from the `models` whose harness is known. The selected row stays with the session through a resume. `logs/model.json` records this selection for researchers and the requested model for overviews. The checker selects its own settings at proposal time and records them in `logs/checker-model.json`.
- **Assignments** (`roll_assignments`): see below.
- **Reports:** from the research reports. First every seed with `give_to_all` (reason `seed`), for every type; then the selected reports of its assignments (reason `assignment`), also for every type; then a fill up to the type's `reports` (0 for none), the selected ones counted (reason `initial`): weighted sampling without replacement (the `k` largest of `u^(1/w)`) among the other reports, where `w` = the report's human boost × `new_report_boost` if it is among the `new_report_count` newest. A report with `w` = 0 is never sampled, and when fewer reports have `w` > 0 than the fill asks for, the agent gets fewer; seeds, assignments, the checker's closest reports and fetched citations still deliver it. A seed without `give_to_all` is sampled like any report.

**Failures in a row.** When `pause_after_failures` agents in a row end `failed`, with no agent `done` in between, the orchestrator pauses the swarm itself: it saves a settings revision with `running` off, like the human's pause, and sets `pause_reason` ("Paused after 3 failed agents in a row. Last failure: ..."), which the spawner clears once it sees the swarm `running` again. This stops a swarm whose agents all fail at once (harness not installed or logged in, usage limit reached) from spawning forever. Agents stopped on purpose, by cancelling their task (shutdown), are not counted.

**Assignments.** An assignment is active until `max_agents` agents have received it or the human stopped it. Each active one whose `agent_type` is empty or the new agent's type is rolled with its probability (an `agent_type` no longer among the types never matches). With `several_assignments` off, one of the hits is chosen at random; on, the agent receives all of them. They are recorded in `received_assignments` before the agent starts. Overview agents and duplicate checks never receive assignments.

```mermaid
flowchart LR
    active["active assignments<br/>(not stopped, under max_agents)"] --> match{"agent_type empty<br/>or the agent's type?"}
    match -->|yes| roll{"random() &lt; probability"}
    match -->|no| skip["not received"]
    roll -->|no| skip
    roll -->|yes| hits["hits"]
    hits --> several{"several_assignments"}
    several -->|on| all["all hits"]
    several -->|off| one["one hit at random"]
```

The agent row records the settings revision and budgets at launch. `agent_prompt` combines `agent_instructions`, the goal, the type's objective, seed reports, assignments and their selected reports, and any budget. The default instructions accommodate experiments and source reviews, and the `online` type's editable objective calls for actively searching online and synthesizing relevant findings with source links. It uses the same network access and report format as other researchers. With `encourage_delegation` on (the default), `agent_prompt` appends the editable `delegation_prompt` to each new researcher's prompt. The switch controls only this text. The harness handles sub-agent creation. The complete prompt is kept in `logs/prompt.md`.

### Agent run

```mermaid
stateDiagram-v2
    [*] --> queued: spawned, reports delivered
    queued --> starting: sandbox started, session started
    starting --> proposing: etal propose
    proposing --> researching: checker decided
    researching --> done: etal submit accepted
    researching --> wrapping_up: budget used up, session interrupted and resumed
    wrapping_up --> done: etal submit accepted
    wrapping_up --> failed: no report within the grace budgets
    starting --> failed: budget used up without a decided proposal
    proposing --> failed: budget used up without a decided proposal
    researching --> failed: crash, harness error, shutdown
    done --> [*]
    failed --> [*]
```

`proposing`, `researching` and `done` are set by the agent API, the others by the agent's task. The task runs the harness session in the agent's sandbox (`ETAL_URL`, `ETAL_TOKEN`, the kit) with `run_session` (`sessions.py`), which stores the session id when it appears, turns the harness's running usage totals into usage log increments, and interrupts the run when the agent's logged cost reaches the cost limit or the deadline passes. Without a cost or time budget there is no such limit, and the sandbox has no time limit either. Once the report is accepted (the API's `on_submitted` hook), the run gets `end_after_submit_s` (an `Orchestrator` option, 10 s) to end by itself and is then interrupted, so an agent that keeps talking or leaves a process running does not hold its slot; its usage up to then is logged and it stays `done`. A session is resumed at most once:

| The first run ends | Then |
|---|---|
| with the report submitted | `done` |
| by reaching the cost or time budget, proposal decided | `wrapping_up`; resumed with the wrap-up message under `grace_cost_usd` (if it has a cost budget) and `grace_time_s` (if it has a time budget) |
| by reaching the budget, proposal not decided | `failed` |
| by itself without a result line, or with a harness error | `failed` (exit status and log path, or the error text) |
| by itself, cleanly, without a report | resumed with a reminder to submit, on the rest of the budget plus the grace budgets, or without a limit |

After the resume the agent is `done` if its report is stored and `failed` otherwise. The sandbox is stopped in every case. Whether an agent succeeded is decided by its stored report alone, never by how the session ended.

### Overview agent

`launch_overview(message)` is called by the Reports page. It refuses (`LaunchError`) without research reports or without the harness of `overview_model`; otherwise it creates an agent of type `overview` with the normal budgets and starts its task at once. The task is the same as a researcher's (see Agent run) with three differences:

```mermaid
flowchart TD
    launch["launch_overview(message)"] --> row["agent row: type overview,<br/>overview_model, normal budgets"]
    row --> task["task outside the slots:<br/>no concurrency limit, runs while paused,<br/>not counted as a failure in a row"]
    task --> prepare["workspace: library of all research reports<br/>(detailed index), own report folder"]
    prepare --> session["session with overview_prompt + goal +<br/>message + report count + budget<br/>status researching, no proposal"]
    session -->|"etal fetch (any report), etal submit"| report["overview-&lt;id&gt; report"]
    session -->|budget used up| wrap["wrap-up resume, as for a researcher"] --> report
```

The library (`library.py`) is `index.json` and `reports/<id>/report.md` for every research report, in the same `reports/` folder that full report folders are fetched into and the overview is written in, so relative links to any report's figures are valid as written. The detailed index adds each report's type, creation time and citations in both directions.

### Duplicate checker

`SessionChecker.check(agent, directions)` is awaited by the propose route. Without any research report it accepts the first direction at once. Otherwise it runs a session of `checker_model` in its own sandbox on `agents/<id>/checker/`, which holds the library (`library.py`) of the research reports and the proposal:

```
index.json       every report: id, title, abstract, file
reports/<id>/report.md
proposal.json    the proposing agent's type, its instruction and its directions
verdict.json     written by the session
```

The prompt is the `checker_prompt` setting followed by the agent's type, its instruction and the ranked directions. The verdict is `{"accepted": rank or null, "notes": [a sentence per judged direction], "closest_reports": [ids]}`; `parse_verdict` requires known report ids, and at least one whenever a direction is called a duplicate, since they become the fallback's reports.

```mermaid
flowchart TD
    check["check()"] --> any{"any reports?"}
    any -->|no| first["accept rank 1"]
    any -->|yes| run["session in the checker workspace"]
    run -->|crashed, harness error, over checker_time_s| unchecked["accept rank 1,<br/>note: the check failed"]
    run --> valid{"verdict.json valid?"}
    valid -->|yes| result["CheckResult"]
    valid -->|no, first time| resume["resume with the problem"] --> valid
    valid -->|no, again| unchecked
```

The session's usage is logged to the agent whose proposal is checked, so it counts towards that agent's budget. When the check ends, its sandbox is stopped, `verdict.json` is kept in the agent's `logs/` and the checker workspace is deleted. `end(agent id)` cancels a check still running when its agent ends: `check` raises `CheckEnded`, the propose route answers 503 as for a failed check, and the proposal stays unchecked.

## GPU leases

`GpuPool` holds the VRAM of the node's devices. `detect_gpus()` reads them at startup from `nvidia-smi --query-gpu=index,memory.total`; a node without any gets a fake GPU, one device of the size in the settings, for the fake agent and the tests. Such a pool is `fake`: the Settings page leaves out the GPU settings, the Agents page the GPU summary, and agents are told to run on the CPU. A lease's device is the `nvidia-smi` index. Docker sandboxes get all GPUs and `CUDA_DEVICE_ORDER=PCI_BUS_ID`, which makes CUDA number them like `nvidia-smi` instead of fastest first, so the index is the same `cuda:N` inside. An agent asks for MB up to its per-agent limit, counting what it already holds or waits for; requests that can never be granted fail at once. Others are granted first-fit over the devices from one strict FIFO queue: the head is never overtaken, so large requests cannot starve. Every ended lease reports its MB-seconds through the `on_release` hook; `gpu_usage_logger(storage)` is the hook that appends them to the usage log.

A lease lives exactly as long as the HTTP connection of `POST /agent-api/gpu/lease`. The training process calls `request_gpu(mb)`, which keeps the socket open until the process exits; the kernel closes it on exit, crash or container death, and the server releases the lease when it sees the disconnect. Keep-alive newlines make a dead peer surface as a send error too.

`make check-gpu` runs a short PyTorch job in a Docker sandbox with a temporary data directory. It compares CUDA device UUIDs with the host's `nvidia-smi` order, checks that a 128 MiB lease permits a small computation and rejects a 256 MiB allocation, and verifies release and accounting at process exit.

```mermaid
sequenceDiagram
    participant T as training script<br/>request_gpu(mb)
    participant R as gpu_router
    participant P as GpuPool
    T->>R: POST /agent-api/gpu/lease {"mb"}
    R->>P: acquire(agent, mb, limit)
    Note over P: queued (FIFO) until it fits
    P-->>R: Lease(device)
    R-->>T: 200, {"device", "mb", "total_mb"}
    Note over T: torch memory fraction set,<br/>returns "cuda:N" or "cpu"
    loop every keepalive seconds
        R-->>T: "\n"
    end
    T--xR: process exits, socket closed
    R->>P: release(lease) → on_release(lease, MB-seconds)
```

## Sandbox and harness

An agent is one session of a coding-agent CLI (the harness) that runs inside a sandbox on the agent's workspace. Both are interfaces, so any harness runs in any sandbox.

```mermaid
classDiagram
    class Sandbox {
        start(workspace, env, time_limit)
        run(argv) Process
        stop()
    }
    class Process {
        lines() output lines
        wait() exit status
        interrupt()
    }
    class Harness {
        model_env(ref) env
        start_command(prompt, ref) argv
        resume_command(session_id, message, ref) argv
        parser() Parser
        logs(line) bool
        transcribe(line) entries
    }
    class Session {
        start(sandbox, harness, command, log_path)$
        events() parsed events
        interrupt()
        wait() SessionOutcome
    }
    Sandbox <|-- SubprocessSandbox
    Sandbox <|-- DockerSandbox
    Sandbox --> Process : run
    Session --> Process : reads
    Session --> Harness : parser
```

- **Sandbox** (`sandbox/base.py`): one per agent. `run` starts a command in the workspace and can be called repeatedly. `Process.interrupt` stops one command (terminate, then kill) and leaves the sandbox usable. `stop` kills everything that still runs in it. `time_limit` makes the sandbox stop by itself; None is no limit.
- **Harness** (`harness/base.py`): builds the command lines and creates a `Parser` per run, which turns one output line into events: `SessionStarted` (the harness's session id), `Usage` (the run's running token total, cost if reported) and `Result` (the harness finished by itself, with its error if any).
- **Session** (`harness/session.py`): one run of a start or resume command. A background task parses every output line, appends it to the log file if `Harness.logs(line)` says so (by default every line), queues the events for the caller and keeps the latest of each for the `SessionOutcome` (exit status, session id, usage, result).

One run and its resume, as the agent's task drives them (see Agent run for the outcomes):

```mermaid
sequenceDiagram
    participant L as Orchestrator loop
    participant S as Session
    participant X as Sandbox
    L->>X: start(workspace, env, time_limit)
    L->>S: Session.start(start_command(prompt, ref))
    S->>X: run(argv)
    loop while the harness runs
        X-->>S: output line
        S-->>L: log line appended, events (session id, usage)
    end
    alt harness finishes by itself
        S-->>L: wait(): outcome with a Result
    else budget runs out
        L->>S: interrupt()
        S-->>L: wait(): outcome with the session id
        L->>S: Session.start(resume_command(session id, message, ref))
        S->>X: run(argv)
        S-->>L: wait(): outcome
    end
    L->>X: stop()
```

### Session transcript

A session log is the harness CLI's raw output, plus one line of the orchestrator's own before a resume, `{"etal": "resume", "message", "time"}` (`orchestrator_line`), which shows the message the session was resumed with at that point of the transcript. `transcript.entries(line, transcribe)` reads the orchestrator's lines and hands the others to `Harness.transcribe(line)`, which turns one line into `Entry` items (`harness/transcript.py`) for the human: a `Kind` (`said`, `thinking`, `tool`, `result`, `error`, `usage`, `event`, `raw`, `orchestrator`), a text, a label such as the tool's name, the sub-agent that did it, and the line's time if it has one. It depends on that line alone, so any part of a log can be translated without the lines before it. Texts are shortened (a tool result to its first and last lines); the raw log keeps everything.

| Harness | Shown |
|---|---|
| Claude Code | text and thinking blocks, tool calls with their main argument, tool results, sub-agent lines (`parent_tool_use_id`, `task_*`; the `task_*` lines of Bash commands only for background ones, as commands), API errors, the usage of each `result` line; bookkeeping lines are dropped |
| Codex | messages, reasoning, commands with output and exit status, file changes, sub-agent activity, errors and the usage of each completed turn |
| fake | session, running usage, result |
| any other, and every line that is not understood | the line as it is |

### Subprocess sandbox

`sandbox/subprocess.py` runs commands as local processes; it isolates nothing and is for development and tests.

- Environment: only `PATH`, `HOME` and `LANG` of the orchestrator, the configured extra directories in front of `PATH`, the variables given to `start`, and a marker variable `ETAL_SANDBOX_ID` that is unique to the sandbox.
- Every command leads its own session and process group. `interrupt` signals the group: `SIGTERM`, then `SIGKILL` after a grace period.
- `stop` kills the group of every command that was run, then repeatedly scans `/proc/*/environ` for the marker and kills what carries it, until nothing does. The scan finds processes that left their group (`setsid`, daemons); it needs Linux.
- A command's output ends when the command exits, even if a background process it left behind keeps the pipe open: the pipe is drained once more after the exit and then closed.

### Docker sandbox

`sandbox/docker.py` drives the `docker` CLI. `backend.py` sets up what its containers talk to. The unit tests run against a fake `docker` that records its arguments and executes the containers' commands locally. `make check-docker` runs the real image with a temporary data directory and scripted agents, covering the report lifecycle, network, private home, process interruption and cleanup.

| Call | Command |
|---|---|
| `start` | `docker run --detach --rm --init --name etal-<random> --label etal.instance=<data dir> --network etal --user <workspace owner> --cap-drop ALL --security-opt no-new-privileges --shm-size 8g [--gpus all] --workdir <workspace> --volume ... --env ... <image> sleep <time limit or infinity>` |
| `run` | `docker exec --workdir <workspace> <name> setsid --wait sh -c 'echo $$ > "$0" && exec "$@" < /dev/null' <pid file> <argv>` |
| `interrupt` | `docker exec <name> sh -c 'kill -s "$1" -- -"$(cat "$0")"' <pid file> TERM`, after a grace period `KILL`, then the local `docker exec` client is killed |
| `stop` | `docker rm --force <name>` |

- **Time limit.** The container's main process is `sleep <time limit>` under Docker's init, so the container ends and removes itself (`--rm`) without the orchestrator. Without a time limit it is `sleep infinity`; the orchestrator removes it, or the next start's sweep of stale containers.
- **Process tree.** Killing a `docker exec` client leaves its command running. `setsid` makes every command the leader of a process group whose id it writes to a file in the container, and `interrupt` signals that group. The output of a command is the client's, read like a local process's; the Docker daemon ends it within 2 s of the command's exit even if a background process holds the pipe.
- **Mounts.** The workspace at its host path, so each agent has a working directory of its own name (the CLIs key their sessions and memory by it); the kit read-only at `/opt/etal/kit`, which the image has on `PATH` and the orchestrator puts on `PYTHONPATH` (its `kit_path` option); `fake_agent.py` at `/opt/etal/fake_agent.py`; with subscription billing, `DATA_DIR/home` at `/home/agent` (see Credentials). The backend's sandbox factory takes the billing of the agent's settings, so a change applies to the sandboxes created after it.
- **User.** The workspace's owner, who is the user running the orchestrator. `make image` builds the image with that uid as its `agent` user.
- **Stale containers.** Containers carry the label `etal.instance=<data dir>`; those found at startup were left by a crashed orchestrator and are removed.
- **Image** (`docker/Dockerfile`): a PyTorch + CUDA base, the research Python stack, uv, git and build tools, Node with the Claude Code and Codex CLIs from npm. `PYTHONUSERBASE` points into the container, so an agent's `pip install` does not land in the shared home.

#### Network

```mermaid
flowchart LR
    subgraph host [Host]
        ui["127.0.0.1:PORT<br/>human UI + agent API"]
        subgraph gw ["gateway address of the etal network"]
            api["agent API only<br/>second uvicorn listener"]
            proxy["AllowlistProxy"]
        end
    end
    subgraph net ["Docker network etal: --internal, enable_icc=false"]
        a["agent container"]
        b["agent container"]
    end
    a -->|"ETAL_URL"| api
    a -->|"HTTP(S)_PROXY"| proxy
    proxy -->|"allowlisted hosts"| internet(("internet"))
    a -.-x|"no route"| internet
    a -.-x|"not listening there"| ui
    a -.-x|"icc off"| b
```

`ensure_network()` creates the bridge network `etal` once and returns its gateway, which is the host's own address on the bridge. An internal network has no route to other networks, but its containers can reach that address, so what the orchestrator binds to it is all they can talk to: the proxy and a listener whose app holds nothing but the agent API router. Both get a port from the system; containers learn them through `ETAL_URL` and the proxy variables. The human's interface listens on `127.0.0.1` only, which no container can address. Other host services that listen on all addresses are reachable at the gateway.

`AllowlistProxy` (`sandbox/proxy.py`, asyncio streams) reads one request head per connection:

```mermaid
flowchart TD
    head["request head"] --> kind{"CONNECT host:port<br/>or GET http://host/..."}
    kind -->|neither| bad["400"]
    kind --> allowed{"host or a parent domain<br/>on network_allowlist?"}
    allowed -->|no| deny["403 with the reason<br/>on_denied(client, host), once per pair"]
    allowed -->|yes| local{"resolves to the host itself<br/>(loopback)?"}
    local -->|yes| refuse["502"]
    local -->|no| connect["connect"]
    connect -->|CONNECT| tunnel["200, then copy bytes both ways"]
    connect -->|plain HTTP| forward["send the head on in origin form<br/>with Connection: close, copy both ways"]
```

The allowlist is read from the settings on every request. TLS is not opened, so only the host name is checked. A sandbox registers its container's address with its workspace in the proxy's `clients`, and `denied_host_logger` turns a denial into a line in that agent's `logs/denied-hosts.log`.

Containers get `HTTP_PROXY`, `HTTPS_PROXY` (both also in lower case) and `NO_PROXY` for the gateway. What honours them:

| Tool | Proxy variables |
|---|---|
| Claude Code | yes, both cases (its network configuration docs) |
| Codex CLI | yes by its HTTP library's default (reqwest); not stated in its docs |
| pip, `requests`, `huggingface_hub`, `datasets` | yes (requests reads the environment) |
| `urllib` (`torch.hub`, torchvision downloads) | yes |
| uv | yes (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, `NO_PROXY`) |
| git over https, curl | yes; curl reads `http_proxy` only in lower case |
| `aiohttp`, Node's own `fetch` | not by default (`trust_env=True`, `NODE_USE_ENV_PROXY=1`) |

The LLM provider's server-side tools (eg. web search) do not pass the proxy.

### Credentials

- **Tokens and keys.** `credentials_env(harness, billing)` picks the harness's variables out of the orchestrator's environment, and they go into the sandboxes of that harness's agents and checks, with either backend. The CLIs prefer them to a login. With `subscription` billing (the default) only the subscription token (`CLAUDE_CODE_OAUTH_TOKEN`, from `claude setup-token`) is passed; with `api` only the API key (`ANTHROPIC_API_KEY`, `CODEX_API_KEY`), billed per token. A missing key with `api` billing raises `MissingApiKey`: the agent fails before its sandbox starts with that message as its reason, a duplicate check is given up, so that no agent falls back to a login in its home. The Settings page names the keys missing for the harnesses of its form (`missing_api_keys`).
- **Logins, subprocess backend.** The sandbox passes `HOME`, so the CLIs use the logins of the user running the orchestrator.
- **Logins, Docker backend.** API-key agents use a private home in the container, including during a resume. Removing the container discards it. Subscription containers share `DATA_DIR/home`, independent of the host CLI logins. `make login-claude` and `make login-codex` run the CLIs' interactive logins in the image on that directory. It holds the logins (`.claude/.credentials.json`, `.codex/auth.json`) and the sessions, so a resume finds its session and a refreshed token reaches every container. Claude Code coordinates token renewal between parallel sessions of one saved login. Codex renews under a lock file in `CODEX_HOME` and reads `auth.json` again first, so containers sharing the directory should coordinate as well (read from its source, unverified). Its documentation's warning against one `auth.json` for concurrent jobs is about separate copies of the file, which this is not.
- The subscription home is shared and writable, so it also carries the package and dataset caches from one agent to the next.

### Claude Code adapter

The adapter passes a selected parent effort as `--effort` on start and resume. Sub-agent defaults use `CLAUDE_CODE_SUBAGENT_MODEL` and `CLAUDE_CODE_SUBAGENT_EFFORT` in the session's sandbox environment.

`ClaudeHarness` runs `claude -p --model <model> --output-format stream-json --verbose --include-partial-messages --dangerously-skip-permissions --safe-mode -- <prompt>`, and `--resume <session id>` for a resume. `--safe-mode` keeps the login but leaves out the customisations of the home and the workspace (CLAUDE.md, skills, plugins, hooks, MCP servers, auto memory): the human's own with the subprocess sandbox, and what other agents wrote into the shared home with Docker. Sessions live under the CLI's `$HOME/.claude/projects/<cwd>/`, so a resume needs the same home and workspace (see Credentials).

The parser (one per run) reads the JSON lines:

- `session_id` from the first line (`system`/`init`, before any model call).
- `stream_event` lines (`--include-partial-messages`): the API's streaming events of the main session's responses (not the sub-agents'), with `api_message_id`. `message_start` carries the final input and cache counts, `message_delta` the final output count. Of these lines only `message_delta` goes into the session log; the many text and argument deltas are parsed and dropped.
- `assistant` lines, the main session's and the sub-agents' (`parent_tool_use_id` set): one line per content block, repeating the usage of the API response as known when the line was written: input and cache counts are final, the output count is not (thinking is in no line's content, and the count is taken at the response's start).
- `system`/`thinking_tokens` lines: the CLI's running estimate of the thinking tokens of the main session's response being generated.
- `result` lines, one per finished turn (more than one when a background sub-agent wakes the session again). `model_usage_since_last_result` holds the exact tokens and cost of the turn; `modelUsage` and `total_cost_usd` add up the whole session across resumes, so they are not used. `is_error` gives the `Result` error text.

Usage is kept per response (message id) and priced with `request_cost` (1-hour cache writes at their own rate). A response's output count is final once its `message_delta` arrived; until then it is the largest of the streamed count, and an estimate: its text and tool arguments at 2.5 characters per token plus 50 tokens per tool call, and its thinking from the CLI's `thinking_tokens` estimate or from the length of the thinking block's signature (the only trace of a sub-agent's thinking). The constants are fitted on recorded Haiku streams; just before the result line the streamed cost is within a few percent of the result's, exact for a main session without sub-agents.

The run's `Usage` = what the result lines reported + what was streamed since the last result line. An interrupted run has no result line, so its usage stays the streamed estimate.

### Codex adapter

Both start and resume pass any selected overrides as `-c` arguments for `model_reasoning_effort`, `agents.default_subagent_model` and `agents.default_subagent_reasoning_effort`. Codex reports usage at turn completion and omits sub-agent usage from the parent stream, so the budget prompt flags these limitations.

`CodexHarness` runs `codex exec --model <model> --json --dangerously-bypass-approvals-and-sandbox --skip-git-repo-check -- <prompt>`, and `codex exec ... resume <thread id> -- <message>` for a resume. Threads live under `$CODEX_HOME/sessions` (default `$HOME/.codex`) next to the login's `auth.json`. `CODEX_API_KEY` in the sandbox env takes precedence. `make check-codex` exercises the adapter with the real CLI.

- `thread.started` carries the thread id, on a resume too. Startup failures such as a missing login arrive as plain `Error:` lines before any thread exists.
- `collab_tool_call` and `sub_agent_activity` report sub-agent activity. The sub-agents' own turns and their token counts stay in their separate threads.
- `turn.completed` is the only line with usage, so a run's usage (and cost limit) is known only when it ends; the deadline still interrupts it. Its `input_tokens` include cached input and cache writes.
- `turn.failed` gives the `Result` error. An interrupted run writes neither line.
- A resumed thread's first `turn.completed` also counts the thread's earlier usage. The harness remembers per thread what it has reported and subtracts it, so the usage of an interrupted run is logged with its resume.

```mermaid
flowchart LR
    start["start run<br/>reports A"] -->|"resume"| resumed["resume run<br/>CLI reports A + B<br/>logged: B"]
    interrupted["start run, interrupted<br/>reports nothing"] -->|"resume"| resumed2["resume run<br/>CLI reports A + B<br/>logged: A + B"]
```

The stream has no model name and no cost, so the orchestrator prices the totals by the agent's model with `summed_cost` (normal rates, since a total spans many requests and the long-prompt tier is per request).

`pricing.PRICES` maps model ids (snapshot and `[1m]` suffixes ignored) to input, output, cache read and short / long-lived cache write prices, with a long-prompt tier where a model has one. An unknown model is priced at the most expensive rates and logged as a warning once.

## Human UI

`web.install(app)` mounts the interface: HTML rendered by Jinja templates, htmx for partial updates, hand-written CSS, no build step and nothing loaded from outside the app. `/` redirects to the first page of the navigation.

A page is one module in `web/pages/` that exposes `router` (its routes) and `NAV` (a `NavEntry` with label, link and order), with its templates in `templates/<page>/` extending `base.html` and its own styles and scripts in `static/<page>.css` and `.js`, linked from the template's `head` block. Pages are discovered, so adding one changes no shared file.

```mermaid
flowchart LR
    install["web.install(app)"] -->|"imports every module"| pages["pages/*.py<br/>router, NAV"]
    pages --> routes["app routes"]
    pages --> nav["nav in base.html<br/>sorted by NAV.order"]
    pages -->|"ui.render()"| templates["templates/&lt;page&gt;/"]
```

What every page gets from `ui.py`:

- `render(request, template, context)` adds a `Content-Security-Policy` that only allows the app's own scripts, styles, images and frames, so templates carry no inline script. htmx runs with `allowEval` and `allowScriptTags` off.
- `require_same_origin` guards every page router: a request that changes state is refused when the browser reports another origin (`Sec-Fetch-Site`, `Origin`). This stops other websites and agent-written figures from posting to the app.
- `form_values(request)` reads a urlencoded form post; a body that is not UTF-8 or holds a NUL character is a 400. Ids in paths and queries are `RowId` (out of SQLite's range is a 422), whole numbers in forms go through `whole_number`.
- htmx also swaps in replies with status 422, so a refused action can answer with its message in place (a form with its problems at the fields).
- `tip(label, text, key)`, a template global, is the one tooltip of the UI: a question mark button described by a `popover` text that follows it, with an id from `key` (or label and text) that stays the same when htmx refreshes the part. `static/popovers.js` opens it, and the Reports list's citation popovers, in the top layer on hover, focus or tap, places it inside the window and reopens it after a refresh. Every setting and every table column has one (`tests/test_web_tips.py`).

### Errors

`web/errors.py` answers every refused request (`HTTPException`, a path, query or body value of the wrong form) and every unexpected exception, by who asked:

| Request | Answer |
|---|---|
| htmx (`HX-Request`) | the message as text, marked `X-Etal-Error`; `app.js` does not swap it in but shows it in the bar under the top bar, as it does when the server cannot be reached |
| browser navigation (`Accept: text/html`) | `error.html`: the title by status, the message; without the swarm control, which reads the storage that may be what failed |
| anything else (the agent API, scripts) | JSON `{"detail": text}` |

An unexpected exception is a 500 whose message names its type and the server log; it still propagates after the answer, so uvicorn logs the traceback and the test client raises it. `tests/test_robustness.py` sends bad ids, queries and form fields (every `name` in the templates) to every route of the app's schema and fails on any 5xx.

### Swarm control

`base.html` includes `_swarm.html` in the top bar of every page: whether the swarm is running, paused (with the orchestrator's `pause_reason` if it paused the swarm itself) or stopped by its spend cap, why no agent can be spawned (`idle_reason`), the researchers at work (every regular agent not `done` or `failed`) of the concurrency limit, the total spend of the usage log against the cap, and the start/pause button. `swarm_status(request)` is a template global, so no page passes anything.

```mermaid
sequenceDiagram
    participant B as browser (#swarm)
    participant S as pages/settings.py
    loop every 5 s
        B->>S: GET /settings/swarm
        S-->>B: the control, swapped in
    end
    B->>S: GET /settings/swarm/start
    S-->>B: the saved settings and their revision in a confirmation dialog
    B->>S: POST /settings/swarm running=1, revision=N
    alt goal is set and revision matches
        S-->>B: close the dialog, update the control (a new settings revision)
    else settings changed or the goal is missing
        S-->>B: confirmation with the current settings
    end
```

The button's form carries `hx-preserve` and an id that names the state, so a poll keeps the very element while the state is unchanged and a click is never lost to a refresh. The start dialog is outside the polled control and fetches the saved settings when opened, including an API billing warning when applicable. Confirmation sends the reviewed revision id, so a change requires reviewing and confirming again. With no goal, the confirmation links to Settings. The same confirmation is a regular page without htmx. Pause takes effect immediately. `save_checked` is the one rule both ways of changing settings go through: a running swarm needs a goal. Both wake the orchestrator, so a start or a save takes effect without waiting for the spawner's tick.

### Settings page

| Route | Does |
|---|---|
| `GET /settings` | The form with the settings in effect; `?revision=N` fills it with an old revision. |
| `POST /settings` | Validates through `Settings`, and refuses a model under a harness its name says cannot run it (`Settings.model_mismatches`, not applied to stored revisions); problems re-render the form (422) with the entered values, a save redirects to `?saved=N`, a save without changes to `?unchanged=1`. |
| `GET /settings/revisions` | Every revision: when, how long in effect, what changed, agents spawned under it (linked to the Agents list filtered by revision). |
| `GET /settings/revisions/{id}` | One revision: its changes against the one before (the defaults for the first), and all its values. |
| `GET`, `POST /settings/swarm` | The swarm control, see above. |
| `GET /settings/swarm/start` | Confirm the saved settings before starting. |

The form is drawn from `settings_form.GROUPS`: groups of `Field`s, one per attribute of `Settings` except `running`. A field knows its widget (a macro in `settings/_widgets.html`), its label and unit (from `settings.LABELS`), its tooltip text (`hint`; a list field also has one per part), and three translations; the harness choices are the orchestrator's `harnesses`. A model control offers the `CURRENT_MODELS` of its harness and "other…" for any id; `settings.js` swaps the offered models when the harness changes:

```mermaid
flowchart LR
    settings["Settings"] -->|"to_form"| form["flat form fields<br/>goal, models.0.weight, ..."]
    form -->|"from_form(form, base)"| document["settings document"]
    document -->|"Settings.from_dict"| settings
    settings -->|"leaves"| leaves["displayed values<br/>label, text, long?"]
    leaves --> diff["settings_diff.changes<br/>line_diff for long texts"]
```

- **Exact round trip.** The form shows numbers rounded (probabilities as percentages), and carries the revision it was filled from as `base`. `from_form` takes a field's value from the post only if it differs from what `base` renders to; otherwise the stored value is kept, as for the `hidden_fields` the page does not show (the GPU settings without a real GPU, the fake GPU's size with one). So saving an untouched form changes nothing, and rounding never reaches storage. `running` always comes from the settings in effect.
- **Agent types.** `AgentTypes` is a list field (`agent_types.<n>.<part>`), drawn as one card per type across the group, under the group's title, which carries its tooltip (a `wide` field); `settings.js` adds and removes cards, renumbers nothing (the parser reads the rows in order), recolours a card's tag on renaming and keeps the `TypeChoice` of the fallback type in step with the names. Its problems ("Agent type 2: ...") are shown at their card. Its leaves are the list of names, a line per type and the instruction as a long text, so a revision shows an added, removed or changed type and an instruction's text diff.
- **Problems.** `SettingsError.problems` are plain sentences; each is attached to the field whose label or `mentions` phrases it contains, and shown both in the summary and at the field.
- **Revisions.** `leaves` turn a field's value into displayed values. Two revisions are compared leaf by leaf; short values show as old → new, long texts as a line diff with little context, where a replaced line marks its changed words.

### Reports page

| Route | Shows |
|---|---|
| `GET /reports` | The list. Filters (`q`, `type`, `model`), `sort`, `dir` and `abstracts` are query parameters; htmx swaps `#report-list` and pushes the URL. |
| `GET /reports/{id}` | The report: metadata, abstract, rendered body, relationship lists, files, boost. |
| `GET /reports/{id}/files/{path}` | A file inside the UI: text shown, images and HTML figures embedded. |
| `GET /reports/{id}/raw/{path}` | The file itself, for images, frames and downloads. |
| `POST /reports/{id}/boost` | Stores a boost of 0 or more (`boost` from the number field, `step` from the icon that cycles 0, 0.25, 1, 4), returns the control; anything else returns it with the problem (422). |
| `POST /reports/{id}/give-to-all` | Switches whether a seed is given to every agent, returns the visibility controls. |
| `GET`, `POST /reports/seed` | The form with the path of a folder on this machine; `import_seed`, then a redirect to the new report, or the form again (422) with the problems. |
| `GET`, `POST /reports/overview` | The form with an optional message and the overviews asked for so far; `Orchestrator.launch_overview`, then a redirect, or the form again (422) with the reason. |
| `GET /reports/actions` | The actions next to the filters (latest overview, write overview, add seed); also swapped out of band with the list, and polling while an overview is written. |
| `GET /reports/overview/runs` | The overviews alone: every overview agent with its status, cost and report. Replaces itself every 3 s while one is at work. |

The list is built from `list_report_summaries`, `list_citations` and `usage_by_agent`, then filtered and sorted in Python. It links to the newest overview. A nonzero *Cites* or *Cited by* count carries a `popover="manual"` element with the reports behind it and their citation types; `popovers.js` opens it like a tooltip, and a second tap follows the count's link. The fixed routes (`seed`, `overview`) are registered before `/{id}`; no report id equals them.

`_visibility.html` is the report view's control of who is given a report: the seed switch, the boost while the switch is off, and nothing but a note for an overview.

### Rendering reports safely

Reports are written by agents and may contain any markup, so everything that reaches a page goes through `web/markdown.py`:

```mermaid
flowchart LR
    md["report.md / abstract"] --> parse["markdown-it<br/>+ math rules<br/>+ .html image to iframe"]
    parse --> drop["drop title and<br/>Abstract section<br/>(report body only)"]
    drop --> clean["nh3 allowlist<br/>iframe sandbox forced<br/>ids prefixed"]
    clean --> urls["rewrite_url on<br/>every href and src"]
    urls --> page["page<br/>KaTeX renders .math"]
```

- **Math.** `$...$` and `$$...$$` are taken out before markdown sees them (pandoc's rules, so `$3 and $4` stays text) and emitted as `.math` elements holding the TeX source; KaTeX renders them in the browser.
- **Sanitising.** nh3 keeps an allowlist of tags and attributes: no scripts, event handlers, styles, forms or htmx attributes. Heading ids get the prefix `s-`, so they cannot collide with the page's ids.
- **URLs.** `rewrite_url` resolves a relative path like on disk, where report folders are siblings. Links to a `report.md` go to that report's view, other links to the file viewer, images and frames to the raw route. Links may also go to http(s) and mailto targets; every other URL is dropped, including external images and frames.
- **Interactive figures.** A markdown image whose target ends in `.html` becomes `<iframe sandbox="allow-scripts">`, without `allow-same-origin`.
- **Files.** `report_files.resolve` only returns paths that, after resolving symlinks, lie inside the folder of a report known to storage. Every raw response carries `Content-Security-Policy: sandbox allow-scripts` and `nosniff`, so agent-written HTML or SVG has an opaque origin even when opened directly: it cannot read the app's pages, and its posts are refused by `require_same_origin`.

### Assignments page

| Route | Does |
|---|---|
| `GET /assignments` | The form, the switch for several assignments per agent, and the list. `report` (repeatable) preselects reports, eg. from the report view's "Assign agents to this report" link. |
| `POST /assignments` | Validates the instruction, the probability (a percentage, 0 to 100), the maximum (empty or 1 or more), the type (one of `type_names`) and the picked reports; creates the assignment and redirects, or shows the form again (422) with the entered values and each problem in the summary and at its field, as on the Settings page. |
| `GET /assignments/list` | The list alone. While an assignment is active or one of its agents works, the list carries `hx-trigger="every 3s"` and replaces itself. `assignments.js` cancels a poll while a `details` element of the list is open (a change form, the earlier agents of an assignment), so it is not folded up. |
| `POST /assignments/{id}` | Changes the probability and the maximum of an assignment that is not stopped; a maximum below the agents that received it is refused. Returns the list, with the problems in the open change form (422). |
| `POST /assignments/{id}/stop` | No further agent receives it. |
| `POST /assignments/several` | Saves `several_assignments` as a new settings revision. |

`type_names(settings)` is the one place that lists the types an assignment can be limited to. The report picker holds every research report in the page and filters it in the browser (search, chips for the selection, abstracts on demand), which is enough for a few hundred reports. Each listed assignment shows the newest five agents that received it from `agents_by_assignment()`, the others folded.

### Agents page

| Route | Does |
|---|---|
| `GET /agents` | The GPU summary and the list, newest first, the newest 100 unless `all` is set. `status` (`active`, `done`, `failed`), `type` and `revision` (the settings revision spawned under) filter it. The list replaces itself every 3 s with its current filters, and brings the GPU summary along as an out-of-band swap. |
| `GET /agents/{id}` | The agent: facts with budget meters and the assignments it received, session log, checker log (not for an overview agent), prompts, proposals with verdicts, the reports it was given with the reason, and the hosts of `denied-hosts.log` with their counts if the file exists. |
| `GET /agents/{id}/log/{session\|checker}` | A part of a log as transcript entries (see below). |
| `GET /agents/{id}/raw/{file}` | One of the agent's log files as plain text: `session.log`, `checker.log`, `prompt.md`, `resume.md`, `checker-prompt.md`, `verdict.json`, `denied-hosts.log`. |
| `POST /agents/{id}/stop` | `Orchestrator.stop_agent`, then the page reloads. |

The list and the view are built from the agent rows, the usage totals and `GpuPool.snapshot()`. An agent counts as live while its status is not terminal, while it still holds a slot, and for a few seconds after it ended, so that the last log lines are fetched. While it is live, the view's header polls `GET /agents/{id}`, which answers with the header and, out of band, the side column and the prompts; an opened prompt is kept across these swaps (`hx-preserve`).

Everything an agent or the checker wrote (directions, notes, messages, log lines) is rendered as escaped text only.

#### Following a log

A log is never sent whole. `agent_logs.read` returns complete lines for a byte range, and each reply of the log route carries the htmx elements that fetch its neighbours:

```mermaid
sequenceDiagram
    participant B as browser (htmx)
    participant R as log route
    participant F as session.log
    B->>R: GET log
    R->>F: the last 256 kB, from a line start
    R-->>B: [Load earlier: before=start] entries [next: offset=end]
    loop every 2 s while the agent is live
        B->>R: GET log?offset=end
        R->>F: complete lines from the offset
        alt nothing new
            R-->>B: 204, the element asks again
        else
            R-->>B: entries [next: offset=new end]
        end
    end
    Note over B,R: once the agent has ended: the rest, an unterminated<br/>last line included, and no next element
    B->>R: GET log?before=start (Load earlier)
    R-->>B: [Load earlier: before=new start] entries
```

A line that is still being written is left for the next request. The route translates the lines with the agent's harness, the checker log with the harness of `checker_model` in the settings the agent was spawned under. In the browser, `agents.js` sizes the log to reach the bottom of the window, scrolls to the end after new entries unless the reader has scrolled up, and keeps the view in place when earlier entries are put above it.
