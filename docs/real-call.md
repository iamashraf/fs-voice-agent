# Place a real call

Dial the agent from a SIP softphone or a command-line caller. The default stack uses fake providers, so you hear beeps instead of speech and the agent answers a fixed script. This page covers local calls first, then how to expose the stack safely.

## Start the stack

```sh
make up                        # scripts/init_env.sh, then podman compose up -d --build
podman compose ps              # wait until freeswitch, dispatcher and worker are healthy
```

- SIP listens on `127.0.0.1:5080/udp`. RTP uses `127.0.0.1:16384-16484/udp`.
- Extension `5000` is the agent. It needs no login.
- The first build compiles FreeSWITCH and takes a few minutes. Later starts take seconds.
- Docker works too: replace `podman compose` with `docker compose`.

## A. Softphone on the same machine

Works with Linphone, Zoiper or MicroSIP. Call this address:

```
sip:5000@127.0.0.1:5080
```

Settings that matter:

| Setting | Value |
|---|---|
| Transport | UDP (not TLS, not TCP) |
| Codecs | enable PCMU (G.711 u-law) or PCMA, disable the rest |
| Encryption | off (no SRTP, no ZRTP) |
| STUN, ICE | off |
| Registration | none. Do not register; FreeSWITCH has no accounts |

- Linphone: type the full SIP address in the dialer. No account is needed for a direct call.
- Zoiper and MicroSIP: if the app insists on an account, make one with any user name, domain `127.0.0.1:5080` and registration off. In MicroSIP you can also dial the full address once "allow IP calls" is on.
- These apps were not run for this guide. The same port and settings were exercised with `tools/sip_call.py` from the host (see below).

## B. Command line

No install needed. This caller speaks SIP and RTP itself and prints PASS or FAIL per check:

```sh
uv run python tools/sip_call.py --target 127.0.0.1:5080
```

From inside the compose network (what `make verify-live` does):

```sh
podman compose --profile test run --rm caller
```

With a softphone program you already have (not run here, commands from each tool's documented options):

```sh
pjsua --null-audio --no-tcp sip:5000@127.0.0.1:5080
baresip -e "/dial sip:5000@127.0.0.1:5080"
```

## What to expect

Fake mode ignores what you say. Any speech counts as an utterance, and utterance 1, 2 and 3 get fixed lines:

| You do | The agent does |
|---|---|
| Call connects | a 1 second beep (the greeting "Hi, how can I help?") |
| Speak for a second | a 3 second beep: "We are open on Saturdays from nine to five..." |
| Speak while it beeps | the beep stops within about 0.3 s, then a shorter beep answers "closed on Sundays" |
| Speak a third time | a short beep, then you land on a 440 Hz tone and silence (the transfer to a person) |
| Stop the worker mid-call | within about 3 s a two-tone fallback beep, then FreeSWITCH hangs up |

Worker log lines (`podman compose logs -f worker`), one JSON object each:

```
{"event":"call_started","call_uuid":"...","agent":"support"}
{"event":"turn","turn_id":1,"outcome":"completed","fixed":true}              # greeting
{"event":"turn_committed","turn_id":3}                                        # your speech became a turn
{"event":"interruption","turn_id":3,"since_agent_ms":1250,"caller_dbfs":-17.8} # barge-in
{"event":"turn",...,"audio_heard_ms":...}                                     # reply timings, when audio was played
{"event":"call_finished","reason":"hangup","turns":2,"interruptions":1}
```

FreeSWITCH log (`podman compose logs -f freeswitch`): `New Channel sofia/fsva/...`, `Processing ... ->5000`, `earshot ws connected: established`. A line starting `fsva_place` with `fallback:` means the call went to the fallback and says why.

## Real models

The `real` profile runs Whisper and Kokoro in the worker container and Ollama on the host (`ollama pull llama3.2`, port 11434). The container reaches Ollama at `host.containers.internal`. Put the two Kokoro files in the `models` volume before the first start, or the worker exits with `no TTS` and restarts:

```sh
COMPOSE_PROFILES=real podman compose create models-init
podman cp kokoro-v1.0.onnx fsva-models-init-1:/models/
podman cp voices-v1.0.bin fsva-models-init-1:/models/
COMPOSE_PROFILES=real podman compose up -d --build   # or set COMPOSE_PROFILES=real in .env
```

- models-init adds `silero_vad.onnx` to the same volume. Whisper `base.en` downloads into the `hf-cache` volume when the worker starts.
- The worker logs `providers stt=whisper:base.en llm=ollama:llama3.2 tts=kokoro vad=silero` when all models loaded.
- Stop it with `COMPOSE_PROFILES=real podman compose down`.

Call it with recorded speech instead of the tone. The WAVs must be 8 kHz mono 16-bit; `--save` keeps what the agent said:

```sh
say --data-format=LEI16@8000 -o q.wav "What time do you open on Saturday?"
uv run python tools/sip_call.py --scenario ask --wav q.wav --save agent.wav --reply-timeout 25
```

`--scenario conversation --wav question.wav --wav barge.wav` plays the second file over the reply as a barge-in.

### Measured on real models

Compose `real` profile on an Apple M5 Pro Mac, CPU only, podman VM with 8 CPUs and 20 GiB. Models: Whisper base.en, Ollama llama3.2 (3B, Q4_K_M), Kokoro v1.0. Three calls from `tools/sip_call.py` on 2026-12-24.

| Turn | stt final | LLM first token | TTS first audio | audio heard |
|---|---|---|---|---|
| first turn after start | 0.72 s | 2.28 s | 4.20 s | 4.22 s |
| 5 later turns, median | 0.68 s | 0.97 s | 1.47 s | 1.48 s |
| 5 later turns, range | 0.64 to 0.82 s | 0.89 to 1.11 s | 1.34 to 2.14 s | 1.34 to 2.14 s |

- All times run from the end of caller speech. `speech_end` is set back by the endpointing silence, so the wait for end of turn is inside every column. Every measured turn ran one tool call before the reply text, and the LLM column includes it.
- Whisper transcribed every caller line exactly. Whisper on the saved agent audio heard sensible answers, such as "Our Acme Store hours on Saturdays are from 9 a.m. to 6 p.m."
- Barge-in: the caller spoke 1.6 s into a long answer. Playout stopped 0.28 s later, the turn logged `interruption` and `outcome: cancelled`, and the agent answered the new question. The `[interrupted]` history mark is checked by `pytest -m live`, not by these logs.
## Beyond localhost

The defaults accept calls from this machine only. Opening the stack up makes extension 5000 callable by anyone who can reach the port.

> **Warning.** The SIP profile has `auth-calls=false`: a caller needs no password. The only gates are the published address and the inbound ACL (`fsva_in` in `freeswitch/conf/freeswitch.xml`), which allows 127/8, 10/8, 172.16/12 and 192.168/16. Never publish this on a public address and never widen the ACL to `0.0.0.0/0`. Callers could then start unlimited agent calls on your CPU, your models and your API bills. The dialplan has no outbound dialing, so it cannot place paid calls, but it can still be exhausted.

For a phone on your LAN:

1. In `.env` set `FSVA_BIND_IP` to the host's LAN address (not `0.0.0.0`) and `FSVA_EXT_IP` to the same address.
2. `podman compose up -d` to recreate the containers.
3. Point the phone at `sip:5000@<that address>:5080`.

`FSVA_EXT_IP` is the address FreeSWITCH writes into its audio offer. If it is wrong you get a call that connects with no sound, which is the failure to look for first.

For the internet (not tested):

- Put a SIP provider trunk or a session border controller in front, and let only its addresses through the firewall (UDP 5080 and 16384-16484).
- Set `FSVA_EXT_IP` to the public address and forward the same ports through NAT.
- Add SIP digest authentication before opening anything: set `auth-calls` to true and add a user directory. The repo ships none.
- Keep the console log level at `info`; debug logs print the dispatcher key.
