.PHONY: install run test test-min-python lint format schema check-claude check-codex check-docker check-gpu \
	image login-claude login-codex agent-shell

DATA_DIR ?= data
DOCKER_IMAGE ?= etal-agent

# A container like the agents', but with open network access and a terminal.
AGENT_HOME = docker run --rm -it --user $$(id -u):$$(id -g) --env HOME=/home/agent \
	--volume "$$(realpath "$(DATA_DIR)/home"):/home/agent"

run:
	uv run python -m etal

install:
	bash scripts/install.sh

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

# A scripted agent in the real Docker sandbox. Requires make image and access to PyPI.
check-docker:
	uv run pytest -s -p no:cacheprovider checks/test_docker_real.py

# Test torch leases with the node's GPUs in Docker.
check-gpu:
	uv run pytest -s -p no:cacheprovider checks/test_gpu_real.py

# Real Codex sessions (costs a few cents); not part of `make test`. Streams go to codex-check/.
check-codex:
	uv run pytest -s -p no:cacheprovider checks/test_codex_real.py

# The image of the Docker sandboxes (SANDBOX=docker), for the user who runs the orchestrator.
# BASE=<image> picks another PyTorch base image.
image:
	docker build --build-arg AGENT_UID=$$(id -u) --build-arg AGENT_GID=$$(id -g) \
		$(if $(BASE),--build-arg BASE=$(BASE)) --tag $(DOCKER_IMAGE) docker

# Subscription logins for the Docker sandboxes, kept away from the host's own logins.
login-claude login-codex agent-shell: | agent-home

.PHONY: agent-home
agent-home:
	mkdir -p -m 700 "$(DATA_DIR)/home"

login-claude:
	$(AGENT_HOME) $(DOCKER_IMAGE) claude auth login

login-codex:
	$(AGENT_HOME) $(DOCKER_IMAGE) codex login --device-auth

agent-shell:
	$(AGENT_HOME) $(DOCKER_IMAGE) bash
