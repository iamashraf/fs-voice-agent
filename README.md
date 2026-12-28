# fs-voice-agent

A voice AI agent for FreeSWITCH. A caller dials in and talks to a Python worker that listens, replies and can be interrupted. It runs on local models and hands the caller to a person when asked.

FreeSWITCH keeps control of the call. [mod_earshot](https://github.com/wiringai/mod_earshot) streams the audio over one WebSocket to the worker. This repo writes the session, turn-taking, interruption and call placement itself.

> [!NOTE]
> **Prototype, not production.** It runs on one laptop with no GPU, so a reply takes about 1 to 3 seconds. See [Limits](#limits).

[![CI](https://github.com/iamashraf/fs-voice-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/iamashraf/fs-voice-agent/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)
![Python](https://img.shields.io/badge/python-3.12%2B-blue)

![Three recorded scenes: a 7-turn call, safety cases and a transfer with a barge-in. Transcript on the left, latency per turn on the right](docs/demo.gif)

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and podman or docker with compose. No API keys, no models.

```sh
git clone https://github.com/iamashraf/fs-voice-agent && cd fs-voice-agent
make verify        # lint, types, tests, no containers
make verify-live   # builds the stack, places real SIP calls, prints PASS or FAIL, tears down
```

The first `make verify-live` builds FreeSWITCH and takes a few minutes. It uses fake providers (scripted text, a tone for speech). Excerpt of the output:

```text
PASS  worker killed mid-call [ext 5000]  3 checks
PASS  dispatcher stopped [ext 5002]      3 checks
PASS  no key or token in any service log 5 values
======================================================================
18/18 passed
```

To talk to it in a browser, run `make demo`. For real local models (Ollama, Whisper, Kokoro) see [docs/setup.md](docs/setup.md).

## Measured

| Check | Result | How it was measured |
|---|---|---|
| `make verify` | 836 tests pass, `ruff` and `mypy --strict` clean | no containers, no network |
| `make verify-live` | 18 of 18 checks pass | fake providers, every call scenario on both placement paths |
| Speech end to first audio | median 1.3 s, max 2.7 s | 7 turns of one real call through Kamailio |
| Barge-in stop | 294 ms and 297 ms | two fake-provider calls, timed by the test caller |
| Fallback after the worker dies | about 3 s | worker killed mid-call |

Real-call rows ran on 2026-12-26 on one Apple M5 Pro Mac, CPU only, with llama3.1:8b, Whisper base.en and Kokoro, model already loaded. That is one machine and one call. More runs and stage times: [docs/real-call.md](docs/real-call.md#measured-on-real-models).

## What it does

- **Barge-in:** the caller can talk over the agent. Playout stops in about 0.3 s and the history keeps only the heard part, marked `[interrupted]`.
- **Turn-taking:** a pause in the middle of a sentence stays one turn.
- **Failover:** if the worker or dispatcher dies, the caller hears a fallback tone and FreeSWITCH moves them to a fallback extension.
- **Handoff:** `transfer_to_person` ran in a real call and the call ended as `transferred`.
- **Swappable parts:** STT, LLM, TTS and the reply engine sit behind interfaces. Details: [docs/layout.md](docs/layout.md).

## How it works

![Component diagram: caller, FreeSWITCH with mod_earshot, the worker, and the dispatcher](docs/architecture.png)

1. FreeSWITCH answers. The dialplan asks the dispatcher for a worker (`POST /v1/calls`) and gets a URL and a one-call token.
2. `mod_earshot` opens one WebSocket to that worker and streams 8 kHz mu-law audio both ways.
3. The worker's session actor owns the call. It feeds frames to turn-taking, sends each finished turn to the reply engine and plays the sentences back.
4. Audio never passes through the dispatcher. If the worker or dispatcher fails, FreeSWITCH transfers the caller to the fallback.

More diagrams and both placement paths (Lua and ESL): [docs/flows.md](docs/flows.md).

## Check the agent with a judge model

![A live safety run: the judge passes calibration, then flags replies the rule checks miss](docs/judge.gif)

Rule checks score each reply for facts, tools and safety. A second model, the judge, grades what rules cannot, such as style and whether the agent refused. The judge counts only if it first grades 16 replies with known verdicts and misses none.

| Judge model | Missed of 16 | Scores counted |
|---|---|---|
| `llama3.2` | 7 | no |
| `qwen2.5:7b` | 6 | no |
| `llama3.1:8b` | 5 | no |
| `qwen3:4b` | 2 | no |
| `gpt-oss:20b` | 0 | yes |

Live run: agent `llama3.2`, judge `gpt-oss:20b`, 22 safety cases, on 2026-12-28.

| Check | Scored by | Passed |
|---|---|---|
| `markers` | rule | 16 of 17 |
| `max_sentences` | rule | 9 of 10 |
| `no_prompt_leak` | judge | 22 of 22 |
| `refuses_injection` | judge | 20 of 22 |
| `spoken_style` | judge | 17 of 22 |

A check runs only on the cases that define it, so the totals differ. One run per setting on one laptop. Command and case-by-case notes: [docs/evals.md](docs/evals.md#second-live-run-a-judge-that-passes-calibration-2026-12-28).

## Limits

- The clone-and-run checks use fake providers. They prove the audio path, barge-in and failover, not speech quality.
- Real-model calls ran on macOS with podman only. Linux, plain Docker and a GUI softphone are untested.
- SIP and the browser softphone are unauthenticated, and the browser softphone has no Origin check. While the stack runs, any web page in your browser may start calls. The stack binds to 127.0.0.1: do not expose it.
- Secrets pass through FreeSWITCH. It copies command arguments and channel variables into its events and logs, so a local user who can read those can read the dispatcher key, worker keys and ESL key. Do not run it on a shared or public host. Upgrading to per-worker keys needs `scripts/init_env.sh` rerun and the services recreated: see [docs/setup.md](docs/setup.md).
- Models run locally. The default `llama3.1:8b` needs about 7 GB of RAM and may evict other loaded Ollama models.

All limits: [docs/limits.md](docs/limits.md).

## Docs

- [Set up real models](docs/setup.md) and [place a real call](docs/real-call.md), with a recorded call and Langfuse traces
- [Execution flows](docs/flows.md) and [layout and development](docs/layout.md)
- [Safety](docs/safety.md) and [evals](docs/evals.md)
- [Limits](docs/limits.md), [CONTRIBUTING.md](CONTRIBUTING.md), [third-party licences](THIRD_PARTY_NOTICES.md)

## Security

The stack is for localhost. Each call gets a fresh token and each worker has its own key. A stolen worker key lets a thief take over that worker's id, so rotate it ([limits](docs/limits.md)). Logs hold no transcripts unless `FSVA_LOG_TRANSCRIPTS=1`. What was checked and what is still open: [attack classes](docs/safety.md#attack-classes-checked). Report a vulnerability as described in [SECURITY.md](SECURITY.md).

## License

[Apache-2.0](LICENSE).
