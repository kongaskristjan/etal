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
  orchestrator/
    gpu.py       GpuPool (VRAM leases, FIFO queue) and gpu_router (the lease endpoint)
  agentkit/      stdlib-only files shipped into the sandbox
    gpu.py       request_gpu(mb): holds a lease for the process's life, limits torch
tests/           pytest suite
```

## GPU leases

`GpuPool` holds the VRAM of the node's devices (a fake GPU is one device of a configured size). An agent asks for MB up to its per-agent limit, counting what it already holds or waits for; requests that can never be granted fail at once. Others are granted first-fit over the devices from one strict FIFO queue: the head is never overtaken, so large requests cannot starve. Every ended lease reports its MB-seconds through the `on_release` hook.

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
