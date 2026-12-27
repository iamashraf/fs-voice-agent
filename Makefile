# make verify       no containers, no keys: lint, types, unit + contract + integration tests
# make verify-live  podman or docker: build, start the stack, place real SIP calls, check, stop
# make demo         start the stack and serve the browser softphone on http://localhost:8088
.PHONY: base verify size verify-live leak-scan check-real up down env demo demo-down eval eval-offline eval-safety trace-last
UV ?= uv

verify:
	$(UV) sync --extra langgraph
	scripts/fetch_models.sh
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run mypy
	$(MAKE) size
	$(UV) run python -m pytest -q
	$(MAKE) eval-offline

# Module cap of 500 lines (one named waiver); see CONTRIBUTING.md.
size:
	$(UV) run python tools/check_size.py

# Framework check with a rule-based test double: no server, no model. Not a model evaluation.
eval-offline:
	$(UV) run python -m fsva.evals --runner fake --no-judge
	$(UV) run python -m fsva.evals --runner fake --no-judge --cases evals/safety.toml --out evals/out/safety.jsonl

# Live: needs Ollama with llama3.1:8b and qwen2.5:7b. Not part of verify.
eval:
	$(UV) run python -m fsva.evals --runner text --model llama3.1:8b --judge-model qwen2.5:7b --unload-agent --langfuse

# Live safety cases (spoken attacks, emergency): same needs as eval. Not part of verify.
eval-safety:
	$(UV) run python -m fsva.evals --runner text --cases evals/safety.toml --repeat 3 --out evals/out/safety.jsonl --model llama3.1:8b --judge-model qwen2.5:7b --unload-agent --langfuse

# Post one call as a Langfuse trace. CALL=<sip call id or uuid>, default the newest call in the worker log. verify-live does not run it.
trace-last:
	$(UV) run python tools/trace_call.py "$${CALL:-$$(podman logs fsva-worker-1 2>/dev/null | grep -o '"call_\(uuid\|id\)": *"[^"]*"' | tail -1 | cut -d'"' -f4)}" --langfuse

verify-live:
	$(UV) run python tools/verify_live.py

# Live: build the stack, call on ext 5000 and 5002, scan FreeSWITCH events and logs for the secrets. Exits non-zero while any leak is found. Not part of verify.
leak-scan:
	$(UV) run python tools/leak_scan.py

check-real:
	scripts/check_real.sh

env:
	scripts/init_env.sh

# Shared FreeSWITCH base (vendored in freeswitch/base). Builds only when localhost/fs-base:1.11.5-3248 is absent.
base:
	freeswitch/base/build.sh --if-missing 3248

up: env base
	podman compose up -d --build

down:
	podman compose down

demo: up
	@echo "Open http://localhost:8088 and press Call, or dial sip:5000@127.0.0.1:5080 from a softphone (docs/real-call.md)."
	@echo "Ctrl-C stops the page. make demo-down stops the stack."
	$(UV) run --no-project python -m http.server -b 127.0.0.1 8088 -d web

demo-down: down
