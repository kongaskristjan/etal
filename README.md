# et al.

A harness for autonomous swarm research on a single node. The human sets the primary goal and steers the swarm, while each agent produces a report of its work that can be continued by other agents.

## Getting started

Requires [uv](https://docs.astral.sh/uv/).

```sh
make run    # serve on http://127.0.0.1:8000
make test   # run the test suite
make lint   # ruff check and format check
```

Environment variables:

- `PORT` - server port (default `8000`); the server only listens on localhost.
- `DATA_DIR` - where the swarm's database, reports and agent workspaces live (default `./data`). One data directory per swarm.
