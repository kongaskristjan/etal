.PHONY: run test lint format check-claude check-codex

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
