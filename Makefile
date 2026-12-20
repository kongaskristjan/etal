.PHONY: run test lint format check-claude check-codex image login-claude login-codex \
	agent-shell

DATA_DIR ?= data
DOCKER_IMAGE ?= etal-agent
# A container like the agents', but with open network access and a terminal.
AGENT_HOME = docker run --rm -it --user $$(id -u):$$(id -g) --env HOME=/home/agent \
	--volume $(abspath $(DATA_DIR))/home:/home/agent $(DOCKER_IMAGE)

run:
	uv run python -m etal

test:
	uv run pytest -q

lint:
	uv run ruff check
	uv run ruff format --check

format:
	uv run ruff check --fix
	uv run ruff format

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
login-claude:
	mkdir -p $(DATA_DIR)/home
	$(AGENT_HOME) claude auth login

login-codex:
	mkdir -p $(DATA_DIR)/home
	$(AGENT_HOME) codex login --device-auth

# A shell in the image with the agents' home, eg. for `claude auth status`.
agent-shell:
	mkdir -p $(DATA_DIR)/home
	$(AGENT_HOME) bash
