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
        int token_budget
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
