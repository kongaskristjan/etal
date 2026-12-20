.PHONY: run test test-min-python lint format schema check-claude check-codex image login-claude login-codex \
	agent-shell

DATA_DIR ?= data
DOCKER_IMAGE ?= etal-agent
SHARE_HOST_LOGINS ?= 1
CLAUDE_LOGIN := .claude/.credentials.json
HOST_CLAUDE_LOGIN := $(abspath $(or $(CLAUDE_CONFIG_DIR),$(HOME)/.claude)/.credentials.json)
# The host's Claude Code login over the agents' one, as the orchestrator mounts it.
SHARED_LOGIN = $(if $(filter-out 0 false no off,$(SHARE_HOST_LOGINS)),$(if \
	$(wildcard $(HOST_CLAUDE_LOGIN)),--volume $(HOST_CLAUDE_LOGIN):/home/agent/$(CLAUDE_LOGIN)))
# A container like the agents', but with open network access and a terminal.
AGENT_HOME = docker run --rm -it --user $$(id -u):$$(id -g) --env HOME=/home/agent \
	--volume $(abspath $(DATA_DIR))/home:/home/agent

run:
	uv run python -m etal

test:
	uv run pytest -q

# The test suite on the oldest supported Python, in an environment of its own.
test-min-python:
	UV_PROJECT_ENVIRONMENT=.venv-py3.12 uv run --python 3.12 pytest -q

lint:
	uv run ruff check
	uv run ruff format --check

format:
	uv run ruff check --fix
	uv run ruff format

# Record the tables and settings of the current data directory version (src/etal/storage/migrations.py).
schema:
	uv run python tests/schema_record.py

# Real Claude Code sessions (costs a few cents); not part of `make test`.
check-claude:
	uv run pytest -s -p no:cacheprovider checks/test_claude_real.py

# Real Codex sessions (costs a few cents); not part of `make test`. Streams go to codex-check/.
check-codex:
	uv run pytest -s -p no:cacheprovider checks/test_codex_real.py

# The image of the Docker sandboxes (SANDBOX=docker), for the user who runs the orchestrator.
# BASE=<image> picks another PyTorch base image.
image:
	docker build --build-arg AGENT_UID=$$(id -u) --build-arg AGENT_GID=$$(id -g) \
		$(if $(BASE),--build-arg BASE=$(BASE)) --tag $(DOCKER_IMAGE) docker

# Subscription logins for the Docker sandboxes, kept in the agents' home, $(DATA_DIR)/home.
# An empty file there is the mount point of a shared login, not a login.
login-claude:
	mkdir -p $(DATA_DIR)/home/.claude
	find $(DATA_DIR)/home/.claude -maxdepth 1 -name .credentials.json -empty -delete
	$(AGENT_HOME) $(DOCKER_IMAGE) claude auth login

login-codex:
	mkdir -p $(DATA_DIR)/home
	$(AGENT_HOME) $(DOCKER_IMAGE) codex login --device-auth

# A shell in the image with the agents' home and logins, eg. for `claude auth status`.
agent-shell:
	mkdir -p $(DATA_DIR)/home/.claude
	$(if $(SHARED_LOGIN),touch $(DATA_DIR)/home/$(CLAUDE_LOGIN))
	$(AGENT_HOME) $(SHARED_LOGIN) $(DOCKER_IMAGE) bash
