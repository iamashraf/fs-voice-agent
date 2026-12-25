# fs-voice-agent: a self-hosted voice agent for FreeSWITCH

Python asyncio. Own turn-taking and barge-in. Local speech models by default.

[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

[Quick start](#quick-start) · [Architecture](#architecture) · [Place a real call](docs/real-call.md) · [Known limits](#known-limits) · [Security](#security)

A caller dials in. FreeSWITCH answers and keeps control of the call. [mod_earshot](https://github.com/wiringai/mod_earshot) streams the audio over one WebSocket to a Python worker. The worker listens, thinks, speaks, can be interrupted, and can hand the caller to a person.

This repo writes the session, turn-taking, interruption and call placement itself. It runs with no API keys.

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
make demo          # same, plus a browser softphone on http://localhost:8088
# optional SIP front (Kamailio) on 127.0.0.1:5060: docs/real-call.md#through-kamailio-optional
```

`make verify-live` dials extension 5000 and checks that the agent answered, a barge-in cut the answer, and the caller reached the fallback when the worker was stopped or killed. The first run builds FreeSWITCH, which takes a few minutes.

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
| Real SIP call, compose `real` profile | 5 calls with recorded speech (Whisper base.en, llama3.1:8b, Kokoro): two 8-turn Q&A calls with every fact right, a transfer, a barge-in, a hangup on goodbye |
| Latency, speech end to first mark echo | median 2.04 s over 7 warm turns in each of two calls (max 2.50 s), 1.68 to 2.36 s on the first turn with the model loaded. Apple M5 Pro Mac, CPU only |
| Fallback after worker killed mid-call | about 3 s |
| Fallback with no dispatcher | under 1 s |

The latency figures are one machine and two calls. Stage times: [docs/real-call.md](docs/real-call.md#measured-on-real-models).

## Known limits

- The clone-and-run checks use fake providers. They prove the audio path, barge-in and failover, not speech quality.
- Calls with the real local models were run on macOS with podman only, in containers and on the host. Linux, plain Docker and a GUI softphone are untested.
- SIP is unauthenticated on localhost. Do not expose it as is: see [docs/real-call.md](docs/real-call.md).
- The default model (llama3.1:8b) needs about 7 GB of RAM. On a 16 GB class machine, stop other loaded Ollama models first.
- 8B models over-call tools, so `end_call` and `transfer_to_person` carry a `when=` regex on the caller words and `account_status` carries `spoken=`. The keyword guard is English only.
- One sentence is synthesised at a time, the acknowledgement list is English only, and audio is 8 kHz mu-law.
- The final goodbye cannot be interrupted, so a barge-in never cancels the hangup or transfer.
- A reconnect inside the 9 s hold is tested against the simulator, not on a live call. The 16-minute cap staying cancelled after a transfer is not tested.

## Future work

None of this is built.

- **Framework worker:** run a Pipecat or LiveKit Agents pipeline behind the `CallAudio` transport. FreeSWITCH, the dispatcher and the fallback path stay unchanged.
- **Compare turn-taking:** run the same calls through a framework pipeline and the built-in VAD and end-of-turn rules, then compare latency and barge-in.
- **Provider adapters:** wrap framework STT, LLM and TTS plugins in the `SpeechToText`, `LanguageModel` and `TextToSpeech` interfaces.

## Security

- Each call gets a fresh 32-byte token. The worker accepts a socket only when the token and `X-Channel-UUID` match a reservation.
- Every container on a podman machine can reach a worker bound to `127.0.0.1` through `host.containers.internal`. The per-call token is the gate.
- The dispatcher API needs the `X-Fsva-Key` header. Keep it on a private network and use `wss://` across hosts.
- Logs hold no transcripts, audio or numbers unless `FSVA_LOG_TRANSCRIPTS=1`, which logs a warning at start.
- The browser softphone (`ws://127.0.0.1:5066`) has no Origin check: see [docs/real-call.md](docs/real-call.md#talk-to-the-agent-in-your-browser). Keep the FreeSWITCH log level at `info`: `mod_curl` logs request headers at DEBUG.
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
