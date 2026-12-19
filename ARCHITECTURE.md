# Architecture

See `PLAN.md` for the target design. This file describes what exists.

## Process

One Python process: a FastAPI app served by uvicorn on `127.0.0.1:$PORT`. Its lifespan hook owns the process-wide resources; it currently only creates `DATA_DIR`.

```mermaid
flowchart LR
    main["__main__.py<br/>Config.from_env()"] --> app["app.py<br/>create_app(config)"]
    app --> healthz["GET /healthz"]
    app --> data[("DATA_DIR")]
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
        start_command(prompt, model) argv
        resume_command(session_id, message, model) argv
        parser() Parser
    }
    class Session {
        start(sandbox, harness, command, log_path)$
        events() parsed events
        interrupt()
        wait() SessionOutcome
    }
    Sandbox <|-- SubprocessSandbox
    Sandbox --> Process : run
    Session --> Process : reads
    Session --> Harness : parser
```

- **Sandbox** (`sandbox/base.py`): one per agent. `run` starts a command in the workspace and can be called repeatedly. `Process.interrupt` stops one command (terminate, then kill) and leaves the sandbox usable. `stop` kills everything that still runs in it. `time_limit` makes the sandbox stop by itself.
- **Harness** (`harness/base.py`): builds the command lines and creates a `Parser` per run, which turns one output line into events: `SessionStarted` (the harness's session id), `Usage` (the run's running token total, cost if reported) and `Result` (the harness finished by itself, with its error if any).
- **Session** (`harness/session.py`): one run of a start or resume command. A background task appends every output line to the log file, parses it, queues the events for the caller and keeps the latest of each for the `SessionOutcome` (exit status, session id, usage, result).

Session lifecycle as the orchestrator drives it, with the budget wrap-up:

```mermaid
sequenceDiagram
    participant L as Orchestrator loop
    participant S as Session
    participant X as Sandbox
    L->>X: start(workspace, env, time_limit)
    L->>S: Session.start(start_command(prompt, model))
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
        L->>S: Session.start(resume_command(session id, message, model))
        S->>X: run(argv)
        S-->>L: wait(): outcome
    end
    L->>X: stop()
```

### Subprocess sandbox

`sandbox/subprocess.py` runs commands as local processes; it isolates nothing and is for development and tests.

- Environment: only `PATH`, `HOME` and `LANG` of the orchestrator, the configured extra directories in front of `PATH`, the variables given to `start`, and a marker variable `ETAL_SANDBOX_ID` that is unique to the sandbox.
- Every command leads its own session and process group. `interrupt` signals the group: `SIGTERM`, then `SIGKILL` after a grace period.
- `stop` kills the group of every command that was run, then repeatedly scans `/proc/*/environ` for the marker and kills what carries it, until nothing does. The scan finds processes that left their group (`setsid`, daemons); it needs Linux.
- A command's output ends when the command exits, even if a background process it left behind keeps the pipe open: the pipe is drained once more after the exit and then closed.

## Directory structure

```
pyproject.toml   uv project, ruff and pytest config
Makefile         run, test, lint, format
src/etal/
  config.py      Config from env: PORT (default 8000), DATA_DIR (default ./data)
  app.py         create_app(config): FastAPI app with lifespan hook and /healthz
  __main__.py    runs the app with uvicorn on 127.0.0.1
  sandbox/
    base.py        Sandbox and Process interfaces
    subprocess.py  SubprocessSandbox: local processes with a small environment
  harness/
    base.py        Harness interface, the events SessionStarted/Usage/Result, Parser
    session.py     Session (runs one harness command, logs and parses its output), SessionOutcome
tests/           pytest suite
```
