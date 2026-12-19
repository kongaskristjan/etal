# Architecture

See `PLAN.md` for the target design. This file describes what exists.

## Process

One Python process: a FastAPI app served by uvicorn on `127.0.0.1:$PORT`. Its lifespan hook owns the process-wide resources: it opens the `Storage` on `DATA_DIR`, publishes it as `app.state.storage`, marks agents interrupted by the previous shutdown as failed, and closes the storage on shutdown.

```mermaid
flowchart LR
    main["__main__.py<br/>Config.from_env()"] --> app["app.py<br/>create_app(config)"]
    app --> healthz["GET /healthz"]
    app --> storage["storage.Storage<br/>app.state.storage"]
    storage --> db[("DATA_DIR/etal.db")]
    storage --> files[("DATA_DIR/reports, agents")]
```

## Directory structure

```
pyproject.toml   uv project, ruff and pytest config
Makefile         run, test, lint, format
src/etal/
  config.py      Config from env: PORT (default 8000), DATA_DIR (default ./data)
  app.py         create_app(config): FastAPI app with lifespan hook and /healthz
  __main__.py    runs the app with uvicorn on 127.0.0.1
  storage/       persistence behind one client; re-exports Storage and the row types
    client.py              Storage: opens the connection, creates the schema, composes the areas
    base.py                StoreBase (connection + data dir shared by the areas), utc_now()
    agents.py              AgentsStore: agents table, agent folders; AgentType, AgentStatus
    reports.py             ReportsStore: reports + citations tables, reports/ folders; CitationType
    proposals.py           ProposalsStore: ranked directions and checker verdicts; Verdict
    deliveries.py          DeliveriesStore: reports given to agents; DeliveryReason
    usage.py               UsageStore: append-only usage log and its totals
    assignments.py         AssignmentsStore: human-queued work
    settings_revisions.py  SettingsRevisionsStore: opaque JSON revisions
  orchestrator/
    api.py       agent_api_router: the agent-facing HTTP API; deliver_report, gpu_usage_logger
    checker.py   Checker protocol and CheckResult awaited by propose; AcceptFirstChecker
    gpu.py       GpuPool (VRAM leases, FIFO queue) and gpu_router (the lease endpoint)
  agentkit/      stdlib-only files shipped into the sandbox; install_kit(directory)
    cli.py       the `etal` command: the agent's only way to the agent API
    gpu.py       request_gpu(mb): holds a lease for the process's life, limits torch
  harness/
    fake_agent.py  scripted agent without an LLM, driving the real `etal` command
  reports/
    ingest.py    validate_report, write_citations: report folder validation and citations.json
tests/           pytest suite
```

## Storage

`Storage(data_dir)` is the only way to the persisted state. It holds one SQLite connection (WAL, foreign keys on, plain SQL) and the folder tree below. Its calls are short, synchronous and commit before returning; they are made from the event loop thread.

Each area module owns its `SCHEMA` (`CREATE TABLE IF NOT EXISTS`, run on every open), its row dataclasses and a mixin class with its queries. `Storage` inherits all the mixins, so the client has one flat method namespace and a new query is added in its area's module only.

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

Rows are returned as frozen dataclasses; timestamps are ISO 8601 UTC text; closed value sets (`AgentStatus`, `AgentType`, `CitationType`, `DeliveryReason`, `Verdict`) are `StrEnum`s stored as their text.

### Tables

```mermaid
erDiagram
    settings_revisions ||--o{ agents : "spawned under"
    assignments ||--o{ agents : "spawned for"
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
        int assignment_id FK
        text human_message
        text accepted_direction
        text session_id "harness session, for resuming"
        text api_token UK
        float cost_budget_usd
        real time_budget_s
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
        text agent_type
        int count
        int remaining "still to be spawned"
        text message
        text report_ids "JSON list"
        text created_at
    }
    settings_revisions {
        int id PK
        text created_at
        text document "opaque JSON"
    }
```

A report is delivered to an agent at most once; the first reason is kept. Usage rows are increments, and a report's usage is the total of its author agent.

### Data directory

```
DATA_DIR/
  etal.db                     the SQLite index (plus its -wal and -shm files)
  reports/<report id>/        a stored report folder: report.md, assets/, code/, citations.json
  agents/<agent id>/
    workspace/                the agent's working directory
    logs/
```

`store_report` indexes a report and copies or moves its folder into `reports/` as one step: the rows are only committed once the folder is in place. `create_agent` creates the agent's `workspace/` and `logs/`.

## Report ingestion

`reports/ingest.py` is pure filesystem code; the citation types are storage's `CitationType`. `validate_report(folder, reports_root, max_bytes)` checks a submitted `<type>-<id>/` folder (its name is the report id) and returns title, abstract, typed citations and a list of problems, each phrased so the submitting agent can fix it. The caller copies an accepted folder into storage and then calls `write_citations`.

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

`agent_api_router(storage, pool, checker, settings)` builds the router an agent talks to, with its bearer token (`agents.api_token`) on every request. `settings` is a callable returning the current settings; `max_report_mb` and `gpu_limit_mb` are read per request. Replies are JSON: a success carries `budget` (cost left in list-price dollars from the usage log, time left since `started_at`), a refusal is `{"detail": text}` whose text names the `etal` command to run next. All routes run on the event loop.

| Route under `/agent-api` | Operation |
|---|---|
| `GET /status` | type, proposal state (`not_proposed`, `checking`, `accepted`, `compound_fallback`), direction, report folder, GPU limit |
| `GET /reports` | the reports delivered to the agent: id, type, title, abstract |
| `GET /reports/{id}/citations` | live from the database: what a delivered report cites and what cites it, each with type, title and whether the agent has it |
| `POST /reports/{id}/fetch` | deliver a report that cites, or is cited by, a delivered one (reason `citation`) |
| `POST /propose` | `{"directions": [3 to 5], "reproduce": report id or null}`; stays open until the outcome is stored |
| `POST /submit` | validate the agent's report folder; problems go back to the agent, a valid report is stored |
| `POST /gpu/lease` | see GPU leases |

Reports never travel over HTTP. `deliver_report(storage, agent_id, report_id, reason)` copies `DATA_DIR/reports/<id>/` into the agent's `workspace/reports/<id>/` (a host directory mounted into the sandbox) and records the delivery. The agent writes its own report into `workspace/reports/<type>-<agent id>/` next to them, so relative links between reports resolve the same way as in storage.

### Propose

```mermaid
flowchart TD
    call["POST /propose"] --> stored{"proposals stored?"}
    stored -->|no, reproduce| repro["Criticize agent, report delivered:<br/>verdict reproduction, no check"]
    stored -->|no| add["store proposals<br/>status proposing"]
    stored -->|yes| pending
    add --> pending{"verdicts stored?"}
    pending -->|no| check["await the agent's check task<br/>(started if not running)"]
    check -->|checker raised| retry["503: propose again"]
    check --> outcome
    repro --> outcome
    pending -->|yes| outcome["reply with the stored outcome"]
```

A proposal is made once: later calls ignore their directions and wait for, or return, the stored outcome, so a cut-off `etal propose` is simply repeated. The check runs as its own task per agent, shielded from the request that started it. Its outcome is applied in this order, the verdicts last because their presence marks the outcome as stored:

- **A rank is accepted:** `accepted_direction` set; ranks before it get verdict `duplicate`, ranks after it stay unchecked.
- **None is accepted:** the agent's type becomes `compound`, and the closest reports named by the checker are delivered (reason `compound_fallback`); `accepted_direction` stays empty.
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

## Agent kit

`etal` (`agentkit/cli.py`) is a single standard-library file with no imports from the package. It reads `ETAL_URL` and `ETAL_TOKEN`, offers one subcommand per API operation (`status`, `reports`, `citations`, `fetch`, `propose`, `submit`) and renders the JSON replies as short plain text ending in the budget line. Its `--help` texts are the agent's manual: the lifecycle, the GPU helper import, the report format. `propose` has no timeout. Exit codes: 0 done, 1 refused (reason and next step on stderr), 2 usage, 3 orchestrator unreachable.

`install_kit(directory)` copies the kit into a directory as the executable `etal` and the module `etal_gpu.py`. A sandbox puts that directory on `PATH` and `PYTHONPATH`.

## Fake agent

`harness/fake_agent.py` is a standard-library script that plays an agent's lifecycle by running `etal` as a subprocess and reading its text output, so tests take the same path as LLM agents. It is started in the agent's workspace like a harness CLI:

```
fake_agent.py --model ok|slow|crash|bad-report [--resume <session id>] "<prompt or message>"
```

It prints one JSON object per line: `{"type": "session", "session_id"}`, then `{"type": "usage", "input_tokens", "output_tokens", "cost_usd"}` increments, finally `{"type": "result", "ok", "text"}`. Its steps: look at the given reports and fetch one related report, propose three directions derived from its agent id (a Criticize agent with an even id proposes a reproduction), run a pure-Python logistic regression that takes a GPU lease, write the report with an SVG loss curve and typed citations of every report it has, submit. Each step is skipped or safely repeated when its result exists, which is what makes `--resume` work. `slow` sleeps after training, `crash` exits non-zero after proposing, `bad-report` first submits an invalid report and fixes it.

## GPU leases

`GpuPool` holds the VRAM of the node's devices (a fake GPU is one device of a configured size). An agent asks for MB up to its per-agent limit, counting what it already holds or waits for; requests that can never be granted fail at once. Others are granted first-fit over the devices from one strict FIFO queue: the head is never overtaken, so large requests cannot starve. Every ended lease reports its MB-seconds through the `on_release` hook; `gpu_usage_logger(storage)` is the hook that appends them to the usage log.

A lease lives exactly as long as the HTTP connection of `POST /agent-api/gpu/lease`. The training process calls `request_gpu(mb)`, which keeps the socket open until the process exits; the kernel closes it on exit, crash or container death, and the server releases the lease when it sees the disconnect. Keep-alive newlines make a dead peer surface as a send error too.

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
