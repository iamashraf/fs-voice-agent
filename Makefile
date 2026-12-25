# make verify       no containers, no keys: lint, types, unit + contract + integration tests
# make verify-live  podman or docker: build, start the stack, place real SIP calls, check, stop
.PHONY: verify verify-live up down env
UV ?= uv

verify:
	$(UV) sync --extra langgraph
	scripts/fetch_models.sh
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run mypy
	$(UV) run python -m pytest -q

verify-live:
	$(UV) run python tools/verify_live.py

env:
	scripts/init_env.sh

up: env
	podman compose up -d --build

down:
	podman compose down
