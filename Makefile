# make verify       no containers, no keys: lint, types, unit + contract + integration tests
# make verify-live  podman or docker: build, start the stack, place real SIP calls, check, stop
# make demo         start the stack and serve the browser softphone on http://localhost:8088
.PHONY: verify verify-live check-real up down env demo demo-down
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

check-real:
	scripts/check_real.sh

env:
	scripts/init_env.sh

up: env
	podman compose up -d --build

down:
	podman compose down

demo: up
	@echo "Open http://localhost:8088 and press Call, or dial sip:5000@127.0.0.1:5080 from a softphone (docs/real-call.md)."
	@echo "Ctrl-C stops the page. make demo-down stops the stack."
	$(UV) run --no-project python -m http.server -b 127.0.0.1 8088 -d web

demo-down: down
