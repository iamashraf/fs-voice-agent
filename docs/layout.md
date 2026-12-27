# Layout and development

## Providers

| | Default (no keys) | Opt-in |
|---|---|---|
| STT | scripted text | `faster-whisper` |
| LLM | scripted tokens | Ollama on the host |
| TTS | tone of known length | Kokoro (macOS `say` as a fallback) |

Set `COMPOSE_PROFILES=real` in `.env` for the local models. Setup: [real-call.md](real-call.md).

## Layout

| Path | Role |
|---|---|
| `src/fsva/transport` | CallAudio interface, fake transport, mod_earshot transport and simulator |
| `src/fsva/session` | per-call actor and heard-text trimming |
| `src/fsva/turn` | Silero VAD and end-of-turn rules |
| `src/fsva/providers`, `replies` | STT, LLM, TTS interfaces; plain and LangGraph reply engines |
| `src/fsva/dispatcher`, `worker` | placement, control channel, call intake, draining |
| `freeswitch/` | Containerfile, dialplan, Lua placement and error hook |
| `src/fsva/metrics` | JSON logs and Prometheus `/metrics` on the worker and dispatcher |
| `kamailio/` | optional SIP front, compose profile `kamailio` |
| `web/` | browser softphone for `make demo` |
| `compose.yaml` | freeswitch, dispatcher and worker, plus the `real` and `kamailio` profiles |

## Extension points

Add by registering a name, not by editing the core. A plugin module registers on import. List modules in `FSVA_PLUGINS=pkg.mod,other.mod`; the worker imports them at start and exits if one fails to import. Plugins are off unless the variable is set. Each entry must be a dotted module name (letters, digits, underscores). A plugin is arbitrary code and runs with the worker's rights, so list only modules you trust. Errors name the variable and the entry, never its value. Each registry rejects a duplicate name and lists the known names on an unknown one. Tests: `tests/unit/test_extension_points.py`, `test_plugins.py`, `test_targets.py`, `test_local_providers.py`.

| Point | How to add | Registry file | Select with |
|---|---|---|---|
| Agent type | `AGENTS.register(name, loader)`, loader returns an `Agent` | `src/fsva/agents/__init__.py` | `FSVA_AGENTS`, dialplan `fsva_agent` |
| Reply engine | `ENGINES.register(name, ctor)` | `src/fsva/worker/factory.py` | `Agent(engine=name)` |
| STT, LLM, TTS, VAD | `STT`, `LLM`, `TTS`, `VAD` `.register(name, env_to_factory)` | `src/fsva/worker/factory.py` | `FSVA_STT`, `FSVA_LLM`, `FSVA_TTS`, `FSVA_VAD` |
| Transport | `TRANSPORTS.register(name, factory)`, factory returns a `Transport` that declares its URL `path` | `src/fsva/worker/transports.py` | `FSVA_TRANSPORT` (default `earshot`, path `/earshot`) |
| Call action | `ACTIONS.register(name, ActionSpec(run, ...))`; an engine yields `CallAction(name, destination)`; `end_reason` must be an `EndReason` value, checked when the spec is built | `src/fsva/replies/actions.py` | `CallAction.kind` |
| Transfer and fallback target | set the variable (letters, digits, underscores; anything else stops startup) | `src/fsva/agents/definition.py` | `FSVA_TRANSFER_TARGET`, `FSVA_FALLBACK_TARGET` |

Notes:

- A provider entry takes the env mapping and returns a function that builds one instance per call. The worker still wraps the chosen STT and TTS with the deadlines.
- A transport builds the call object (`CallAudio`, `CallControl`, `ended`, `gap_frames`, `close`) and adds its own routes to the worker app. The worker's default public URL ends with the selected transport's `path`.
- Agent targets are read when the agent module is first imported, so set the variables before the worker starts.
- Call action kinds (`transfer`, `hangup`) are registered in `src/fsva/replies/actions.py` like any other. An unknown kind logs `call_action_failed` and hangs up, so a call is never left open.

## Development

```sh
make verify                          # everything except containers
uv run python -m pytest -m live      # local models and a FreeSWITCH container: ../freeswitch/README.md
```
