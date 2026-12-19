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

## Directory structure

```
pyproject.toml   uv project, ruff and pytest config
Makefile         run, test, lint, format
src/etal/
  config.py      Config from env: PORT (default 8000), DATA_DIR (default ./data)
  app.py         create_app(config): FastAPI app with lifespan hook and /healthz
  __main__.py    runs the app with uvicorn on 127.0.0.1
tests/           pytest suite
```
