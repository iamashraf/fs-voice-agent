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

## Development

```sh
make verify                          # everything except containers
uv run python -m pytest -m live      # local models and a FreeSWITCH container: ../freeswitch/README.md
```
