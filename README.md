# fs-voice-agent

> [!NOTE]
> **Prototype, not production.** This is a bare-minimum version of the pattern. It runs on local models on one laptop with no GPU, so a reply takes about 1 to 3 seconds. Hosted speech and language models would be faster. It has no load test, SIP and the softphone are unauthenticated, and the evals are a small sample. See [Known limits](#known-limits).

A voice AI agent for FreeSWITCH. It runs on local models, handles interruptions and hands the caller to a person.

A caller dials in. FreeSWITCH answers and keeps control of the call. [mod_earshot](https://github.com/wiringai/mod_earshot) streams the audio over one WebSocket to a Python worker, which listens, replies and can be interrupted. This repo writes the session, turn-taking, interruption and call placement itself.


**Barge-in** keeps only the heard text · **Turn-taking** keeps a mid-sentence pause as one turn · **Failover** to a fallback extension · **Handoff** after the line has played · **Swappable** STT, LLM, TTS and reply engine

[![CI](https://github.com/iamashraf/fs-voice-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/iamashraf/fs-voice-agent/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

![Three recorded scenes: a 7-turn call, safety cases (injection, emergency, abuse then transfer) and a transfer with a barge-in. Transcript on the left, latency per turn on the right](docs/demo.gif)

| 633 tests | 18 of 18 live checks | 7-turn real call | 1.3 s median | about 3 s fallback |
|---|---|---|---|---|
| `make verify` | `make verify-live`, fake providers | llama3.1:8b, Whisper base.en, Kokoro | speech end to first audio, warm turns | to a person when the worker dies |

Real-call numbers come from one Apple M5 Pro Mac, CPU only. Details: [Measured](#measured).

## See it work

The first 4 of 7 turns of a recorded call on 2026-12-26 (llama3.1:8b, Whisper base.en, Kokoro, through Kamailio). The caller text is the line the test caller played. The agent text is a Whisper caption of the recorded audio. The number is milliseconds from the end of caller speech to the first agent audio heard.

```text
caller  What time do you open on Saturday?
agent   [1305 ms] We open at 9 a.m. on Saturday.
caller  And are you open on Sunday too?
agent   [1308 ms] No, we're closed on Sundays.
caller  Where is your store located?
agent   [1925 ms] Our store is located at 12 example street in Springfield.
caller  What is your return policy?
agent   [1492 ms] You can return items within 30 days with a receipt.
```

### Follow one call across the hops

![One call traced across Kamailio, FreeSWITCH, the dispatcher and the worker](docs/trace.gif)

Every hop logs the same call. Kamailio logs the SIP Call-ID, FreeSWITCH logs the Call-ID with its call uuid, and the dispatcher and worker log the uuid. `tools/trace_call.py <call-id or uuid>` reads the four container logs and prints this timeline. It can also post the call as one OTLP trace. The GIF below shows that trace in Langfuse: one span per hop and one per turn, with timings and event names only.

![The call as a Langfuse trace: the trace list, the span tree, one turn's timings and the Kamailio span](docs/trace-langfuse.gif)

### Check the agent with a judge model

![A live safety run: the judge passes calibration, then flags replies the rule checks miss](docs/judge.gif)

Rule checks score each reply for facts, tools and safety. A second model, the judge, grades what rules cannot: style and whether the agent refused. The judge must first pass a calibration set of 16 replies with known verdicts. `qwen2.5:7b` failed it, so its scores were not counted. `gpt-oss:20b` passed, and it flagged three over-long replies that no rule covers. Details and the command: [docs/evals.md](docs/evals.md#second-live-run-a-judge-that-passes-calibration-2026-12-28).

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and podman or docker with compose. No API keys, no models.

```sh
git clone https://github.com/iamashraf/fs-voice-agent && cd fs-voice-agent
make verify        # lint, types, 633 tests, no containers
make verify-live   # builds the stack, places real SIP calls, prints PASS or FAIL, tears down
```

The first `make verify-live` builds FreeSWITCH and takes a few minutes. For real models (Ollama, Whisper, Kokoro) see [docs/setup.md](docs/setup.md); `make check-real` checks what is missing. End of the `verify-live` output:

```text
PASS  worker killed mid-call [ext 5000]  3 checks
PASS  worker killed mid-call [ext 5002]  3 checks
PASS  dispatcher stopped [ext 5000]      3 checks
PASS  dispatcher stopped [ext 5002]      3 checks
PASS  no key or token in any service log 5 values
======================================================================
18/18 passed
```

Fake providers (scripted text, a tone for speech) run by default. For local models set `COMPOSE_PROFILES=real`: see [docs/real-call.md](docs/real-call.md).

Contributing and the code size limits: [CONTRIBUTING.md](CONTRIBUTING.md).

## What you can do

| Scenario | Command | What was observed |
|---|---|---|
| Call from a phone or softphone | `make up`, then dial `sip:5000@127.0.0.1:5080` | 7-turn call with real models: every fact in the FACTS answered right, and an unlisted question gets "I do not have that information". [Setup](docs/real-call.md). baresip 1.1.0 was run, GUI softphones were not |
| Call from a browser | `make demo`, open http://localhost:8088 | Chrome received 842 RTP packets from the agent in 16 s |
| Interrupt the agent | speak over the agent on any call; `make verify-live` checks it | Playout stops in about 0.3 s (294 and 297 ms in two fake-provider calls, measured by the test caller). The history keeps the heard part marked `[interrupted]` |
| Lose the worker | `make verify-live` | Stopped or killed worker: the caller hears a fallback tone and FreeSWITCH ends the call. About 3 s after a kill |
| Hand off to a person | ask for a person on a call | `transfer_to_person` ran in a separate real call. The call ended as `transferred` |
| Test with no keys | `make verify` | 633 tests pass. No containers, no network |
| Put Kamailio in front | `COMPOSE_PROFILES=fake,kamailio podman compose up -d --build` | `make verify-live` builds this profile too and runs one call through it |

## Start the stream from Lua or from ESL

FreeSWITCH can hand a call to a worker in two ways. Both end the same: the call is parked and `mod_earshot` streams to the worker. Dial an extension to pick one. `make verify-live` runs every call scenario on both.

Ext 5002 is experimental: it adds one more secret (the ESL key) that FreeSWITCH copies into its events. See [Known limits](#known-limits).

| | Ext 5000: Lua script | Ext 5002: ESL service (experimental) |
|---|---|---|
| Where the logic runs | `fsva_place.lua` inside FreeSWITCH, asks the dispatcher over HTTP | `src/fsva/placement/` inside the dispatcher, FreeSWITCH opens an Event Socket connection to it |
| When it dies | Dispatcher down: fallback tone after a 1 s timeout | Dispatcher down or port closed: connection refused, fallback tone |
| How it is tested | 6 live scenarios plus unit tests of the shared steps | Same 6 live scenarios, plus wrong key, missing key and closed port |
| Extra setting | none | `FSVA_ESL_PORT` and `FSVA_ESL_KEY` (`scripts/init_env.sh` makes the key) |

```sh
make up
uv run python tools/sip_call.py --target 127.0.0.1:5080 --ext 5000 --scenario conversation   # Lua
uv run python tools/sip_call.py --target 127.0.0.1:5080 --ext 5002 --scenario conversation   # ESL
```

A softphone dials `sip:5000@127.0.0.1:5080` (Lua) or `sip:5002@127.0.0.1:5080` (ESL). The listener drops a peer that sends no key or a wrong one, before it reserves a worker. An older `.env` needs a line `FSVA_ESL_KEY=<random letters and digits>`. Details: [docs/flows.md](docs/flows.md#two-ways-to-place-a-call).

## How it works

Diagrams of the components, session states and main paths are in [docs/flows.md](docs/flows.md).

![Component diagram: caller, FreeSWITCH with mod_earshot, the worker, and the dispatcher](docs/architecture.png)

1. FreeSWITCH answers. The dialplan asks the dispatcher for a worker (`POST /v1/calls`) and gets a URL and a one-call token.
2. `mod_earshot` opens one WebSocket to that worker and streams 8 kHz mu-law audio both ways.
3. The worker's session actor owns the call. It feeds frames to turn-taking, sends each finished turn to the reply engine and plays the sentences back.
4. Audio never passes through the dispatcher. If the worker or dispatcher fails, FreeSWITCH transfers the caller to the fallback.

## Built here vs reused

| Written in this repo | Used as is |
|---|---|
| Session actor that owns each call | FreeSWITCH 1.11.5 |
| Turn-taking and end-of-turn rules | mod_earshot v0.4.5 (audio over WebSocket) |
| Interruption and heard-text history | Silero VAD |
| Dispatcher and call placement | faster-whisper |
| Tool guards (`when=`, `spoken=`) | Ollama |
| | Kokoro |

Licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Measured

| Check | Result |
|---|---|
| `make verify` | 633 tests pass, `ruff` and `mypy --strict` clean |
| `make verify-live` | 18 of 18 checks pass on fake providers, each call scenario on both ext 5000 and 5002 |
| Real SIP calls | A 7-turn call, 14 single-question calls (facts, an unknown question, an injection, abuse, an emergency, a transfer, a barge-in) and 5 safety re-runs on 2026-12-26, all through Kamailio. A hangup on goodbye |
| Speech end to first audio | Median 1.3 s, max 2.7 s over 7 turns of one call. 14 single-question calls: 1.0 to 2.4 s, median 1.5 s. An earlier build measured 2.04 s with a shorter prompt |
| Fallback, worker killed mid-call | About 3 s |

Conditions: Apple M5 Pro Mac, CPU only, podman VM with 8 CPUs and 20 GiB. Whisper base.en, llama3.1:8b, Kokoro v1.0, model already loaded. Two calls on one machine. Stage times: [docs/real-call.md](docs/real-call.md#measured-on-real-models).

## Known limits

- The clone-and-run checks use fake providers. They prove the audio path, barge-in and failover, not speech quality.
- Calls with real local models ran on macOS with podman only. Linux, plain Docker and a GUI softphone are untested.
- CI runs on GitHub for every push that touches code: lint, types, tests, and `make verify-live` against the compose stack with fake providers. The real-model numbers come from local runs only.
- Secrets pass through FreeSWITCH. The dispatcher key sits on a `mod_curl` command line, the worker token in a channel variable and the ESL key in another. FreeSWITCH copies command arguments and channel variables into its events and logs, so anyone who can subscribe to those events or read those logs can read the secrets. The stack binds to 127.0.0.1 and the event socket needs a password, so today only a local user can. Do not run it on a shared or public host until this is fixed.
- SIP is unauthenticated on localhost. Do not expose it as is: see [docs/real-call.md](docs/real-call.md#beyond-localhost).
- The browser softphone (`ws://127.0.0.1:5066`) has no Origin check. While the stack runs, any web page in your browser may start calls.
- Kamailio is a test front, not an SBC. It does no authentication and supports host callers only.
- The default model (llama3.1:8b) needs about 7 GB of RAM. It may evict other loaded Ollama models: stop them first.
- 8B models over-call tools. `end_call` and `transfer_to_person` carry a `when=` regex on the caller words, and `account_status` carries `spoken=`. These guards are English only.
- One sentence is synthesised at a time, the acknowledgement list is English only, and audio is 8 kHz mu-law.
- The final goodbye cannot be interrupted, so a barge-in never cancels the hangup or transfer.
- A reconnect inside the 9 s hold is tested against the simulator, not on a live call. The 16-minute FreeSWITCH hangup (`sched_hangup +960`) staying cancelled after a transfer is not tested on a live call. The 15-minute agent cap after a transfer is covered by unit tests.

## Safety and evals

- Caller speech is wrapped in `<untrusted>` tags. `end_call` and `transfer_to_person` need a matching caller phrase (`when=`). `account_status` needs a username the caller said (`spoken=`).
- Reason codes in the logs say why a tool was blocked or a call ended. Transcripts are off by default and redacted when on.
- Eval cases score facts, tools and safety with rule checks and a `qwen2.5:7b` judge that must quote the instructions.
- `make eval-offline` runs in `make verify` and tests the framework only. `make eval` and `make eval-safety` need Ollama. `make eval-safety` ran twice. The default `qwen2.5:7b` judge failed its calibration set, so its scores were not counted. `gpt-oss:20b` passed it, and then flagged replies the rule checks miss ([details](docs/evals.md#second-live-run-a-judge-that-passes-calibration-2026-12-28)). `make eval` has not run live.- Details: [docs/safety.md](docs/safety.md), [docs/evals.md](docs/evals.md).

## Future work

None of this is built.

- **Framework worker:** run a Pipecat or LiveKit Agents pipeline behind the `CallAudio` transport. FreeSWITCH, the dispatcher and the fallback path stay unchanged.
- **Compare turn-taking:** run the same calls through a framework pipeline and the built-in VAD and end-of-turn rules, then compare latency and barge-in.
- **Provider adapters:** wrap framework STT, LLM and TTS plugins in the `SpeechToText`, `LanguageModel` and `TextToSpeech` interfaces.

## Security

- Each call gets a fresh 32-byte token. The worker accepts a socket only when the token and `X-Channel-UUID` match a reservation.
- The dispatcher API needs the `X-Fsva-Key` header. Keep it on a private network and use `wss://` across hosts.
- Logs hold no transcripts, audio or numbers unless `FSVA_LOG_TRANSCRIPTS=1`.
- Secrets come from the environment. `scripts/init_env.sh` writes an untracked `.env`.
- More notes and how to report a vulnerability: [SECURITY.md](SECURITY.md).

More docs: [layout and development](docs/layout.md), [real calls](docs/real-call.md).

## License

[Apache-2.0](LICENSE).
