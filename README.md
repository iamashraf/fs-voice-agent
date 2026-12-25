# fs-voice-agent: a self-hosted voice agent for FreeSWITCH

Python asyncio. Own turn-taking and barge-in. Local speech models by default. No Pipecat or LiveKit.

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

[Quick start](#quick-start) · [Architecture](#architecture) · [Place a real call](docs/real-call.md) · [Known limits](#known-limits) · [Security](#security)

A caller dials in. FreeSWITCH answers and keeps control of the call. [mod_earshot](https://github.com/wiringai/mod_earshot) streams the audio over one WebSocket to a Python worker. The worker listens, thinks, speaks, can be interrupted, and can hand the caller to a person.

## Why

Most FreeSWITCH voice-AI projects are Go, Rust or Node platforms, or C++ modules with no agent layer. The Python voice frameworks are not FreeSWITCH-native. This repo is a small, readable Python runtime for the gap: the session, turn-taking, interruption and call placement are written here, and it runs with no API keys.

## What it does

- **Barge-in that remembers only what was heard.** When the caller talks over the agent, playout stops. The history keeps the heard part of the reply and marks it `[interrupted]`.
- **Turn-taking.** Silero VAD plus silence and text rules decide when the caller has finished. A pause mid-sentence stays one turn.
- **Failover.** A dispatcher places each call on a worker. If no worker answers, or one dies mid-call, FreeSWITCH moves the caller to a fallback extension.
- **Handoff.** The agent can transfer to a person. It says the line, waits until it has played, then transfers.
- **Swappable parts.** Providers (STT, LLM, TTS), the reply engine (plain loop or LangGraph) and the audio transport sit behind small interfaces.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and podman or docker with compose. No keys, no models, no Mac.

```sh
git clone https://github.com/iamashraf/fs-voice-agent && cd fs-voice-agent
make verify        # lint, types, unit, contract and socket tests. No containers.
make verify-live   # builds the stack, places real SIP calls, prints PASS/FAIL, tears down
make up            # keep the stack running, then dial it: docs/real-call.md
```

`make verify-live` dials extension 5000 and checks that the agent answered, a barge-in cut the answer, and the caller reached the fallback when the worker was stopped or killed. The first run builds FreeSWITCH, which takes a few minutes. The default stack uses fake providers: scripted words in, a tone out.

## Architecture

![Component diagram: caller, FreeSWITCH with mod_earshot, the worker, and the dispatcher](docs/architecture.png)

1. FreeSWITCH answers and the dialplan runs `fsva_place.lua`. It asks the dispatcher for a worker (`POST /v1/calls`) and gets a URL and a one-call token.
2. `mod_earshot` opens one WebSocket to that worker and streams 8 kHz mu-law audio both ways.
3. The worker's session actor owns the call. It feeds frames to turn-taking, sends committed turns to the reply engine, and plays the sentences back.
4. Audio never passes through the dispatcher. If the worker or dispatcher fails, FreeSWITCH transfers the caller to the fallback.

Source for the diagram: [docs/architecture.archify.json](docs/architecture.archify.json).

## Providers

| | Default (no keys) | Opt-in |
|---|---|---|
| STT | scripted text | `faster-whisper` |
| LLM | scripted tokens | Ollama on the host |
| TTS | tone of known length | Kokoro (macOS `say` as a fallback) |

Set `COMPOSE_PROFILES=real` in `.env` for the local models. Setup and model files: [docs/real-call.md](docs/real-call.md).

## Measured results

| Check | Result |
|---|---|
| `make verify` | 110 tests pass, `ruff` and `mypy --strict` clean |
| `make verify-live` | 16 of 16 checks pass on fake providers |
| `pytest -m live` | 6 of 6 pass with local models (Whisper base.en, Ollama llama3.2, Kokoro or macOS `say`) |
| Real SIP call, compose `real` profile | 3 calls with recorded speech: answers and barge-in work (Whisper base.en, llama3.2, Kokoro) |
| Latency, speech end to first mark echo | median 1.48 s over 5 warm turns (1.34 to 2.14 s), 4.22 s on the first turn after start. Apple M5 Pro Mac, CPU only |
| Fallback after worker killed mid-call | about 3 s |
| Fallback with no dispatcher | under 1 s |

The latency figures are one machine and six turns. Stage times: [docs/real-call.md](docs/real-call.md#measured-on-real-models).

## Known limits

- The clone-and-run checks use fake providers. They prove the audio path, barge-in and failover, not speech quality.
- Calls with the real local models were run on macOS with podman only, in containers and on the host. Linux, plain Docker and a GUI softphone are untested.
- SIP is unauthenticated on localhost. Do not expose it as is: see [docs/real-call.md](docs/real-call.md).
- The small default model (llama3.2, 3B) sometimes calls `end_call`, `transfer_to_person` or `account_status` when it should just answer. A larger model or a stricter prompt avoids this.
- One sentence is synthesised at a time, the acknowledgement list is English only, and audio is 8 kHz mu-law.
- The final goodbye cannot be interrupted, so a barge-in never cancels the hangup or transfer.
- A reconnect inside the 9 s hold is tested against the simulator, not on a live call. The 16-minute cap staying cancelled after a transfer is not tested.

## Security

- Each call gets a fresh 32-byte token. The worker accepts a socket only when the token and `X-Channel-UUID` match a reservation.
- Every container on a podman machine can reach a worker bound to `127.0.0.1` through `host.containers.internal`. The per-call token is the gate.
- The dispatcher API needs the `X-Fsva-Key` header. Keep it on a private network and use `wss://` across hosts.
- Logs hold no transcripts, audio or numbers unless `FSVA_LOG_TRANSCRIPTS=1`, which logs a warning at start.
- Keep the FreeSWITCH log level at `info`: `mod_curl` logs request headers at DEBUG.
- Secrets come from the environment. `scripts/init_env.sh` writes an untracked `.env`. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Layout

| Path | Role |
|---|---|
| `src/fsva/transport` | CallAudio interface, fake transport, mod_earshot transport and simulator |
| `src/fsva/session` | per-call actor and heard-text trimming |
| `src/fsva/turn` | Silero VAD and end-of-turn rules |
| `src/fsva/providers`, `replies` | STT, LLM, TTS interfaces; plain and LangGraph reply engines |
| `src/fsva/dispatcher`, `worker` | placement, control channel, call intake, draining |
| `freeswitch/` | Containerfile, dialplan, Lua placement and error hook |
| `compose.yaml` | freeswitch, dispatcher and worker |

## Development

```sh
make verify                          # everything except containers
uv run python -m pytest -m live      # local models and a FreeSWITCH container: freeswitch/README.md
```

## License

[Apache-2.0](LICENSE). Third-party software and models are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
