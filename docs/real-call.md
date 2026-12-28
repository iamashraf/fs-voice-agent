# Place a real call

Dial the agent from a browser page, a SIP softphone or a command-line caller. The default stack uses fake providers: you hear beeps and the agent answers a fixed script.

## Talk to the agent in your browser

```sh
make demo        # starts the stack, then serves the page on http://localhost:8088
make demo-down   # stops the stack (Ctrl-C first stops the page)
```

1. Open http://localhost:8088 in Chrome on the same machine as the stack.
2. Press Call and allow the microphone.
3. Speak. The agent answers with beeps ([What to expect](#what-to-expect)). Two meters show your microphone and the agent's audio.

How it works:

- `web/index.html` uses JsSIP to send SIP over a plain WebSocket to FreeSWITCH on `127.0.0.1:5066`. Audio runs over WebRTC (DTLS-SRTP, PCMU).
- FreeSWITCH makes a self-signed DTLS certificate at each start, in a tmpfs. No certificate is in the repo.
- Chrome offers its LAN address as the ICE candidate. FreeSWITCH accepts private addresses only (`apply-candidate-acl` is `rfc1918.auto`). With no private address, for example offline, the call should fail with "Incompatible SDP" (not tested): use a softphone instead.
- The first `make demo` builds FreeSWITCH, which takes a few minutes. If the page cannot reach FreeSWITCH, wait: JsSIP reconnects by itself.

Verified on 2026-12-25 (macOS, podman) with headless Chrome and a fake microphone file: the call connected over PCMU, Chrome received 842 RTP packets from the agent in 16 s with audioLevel up to 0.09, and the worker logged two committed caller turns. Firefox and Safari were not tested.

> **Security.** Every port, including the page server's, binds to 127.0.0.1. SIP has no authentication (`auth-calls=false`) and the WebSocket is plain `ws`, not `wss`. Never publish 5066 on a LAN or public address (its own variable, `FSVA_WS_BIND_IP`, stays on loopback), and never publish 5080 on a public address: anyone who reaches them can start agent calls. FreeSWITCH does not check the WebSocket Origin, so while the stack runs any web page open in your browser may be able to start calls through `ws://127.0.0.1:5066`. It cannot dial out or register, but it can use your CPU and models. Run `make demo-down` when you finish.

## Start the stack

```sh
make up                        # scripts/init_env.sh, then podman compose up -d --build
podman compose ps              # wait until freeswitch, dispatcher and worker are healthy
```

- SIP listens on `127.0.0.1:5080/udp`, and SIP over WebSocket on `127.0.0.1:5066/tcp`. RTP uses `127.0.0.1:16384-16484/udp`.
- Extension `5000` is the agent. It needs no login. Extension `5002` is the same agent placed by the dispatcher over an Event Socket instead of Lua ([two ways](flows.md#two-ways-to-place-a-call)).
- The first build compiles FreeSWITCH and takes a few minutes.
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
- Linphone, Zoiper and MicroSIP were not run. baresip 1.1.0 was ([below](#b-command-line)).

## B. Command line

`tools/sip_call.py` speaks SIP and RTP itself and prints PASS or FAIL per check:

```sh
uv run python tools/sip_call.py --target 127.0.0.1:5080
```

From inside the compose network (what `make verify-live` does):

```sh
podman compose --profile test run --rm caller
```

baresip needs a local account line, even with no registration. Without it, it says `could not find UA`:

```sh
mkdir -p ~/.baresip && echo '<sip:demo@127.0.0.1>;regint=0;audio_codecs=PCMU,PCMA' >> ~/.baresip/accounts
baresip -e "/dial sip:5000@127.0.0.1:5080"
```

- Tested on 2026-12-25: baresip 1.1.0 (Debian trixie) in a container on the compose network, dialing `freeswitch:5080` with a WAV file as the microphone. The call was answered over PCMU, the worker committed two caller turns, and baresip recorded the agent tones.
- pjsua was not run: `pjsua --null-audio --no-tcp sip:5000@127.0.0.1:5080`.

## What to expect

Fake mode ignores what you say. Any speech counts as an utterance, and utterance 1, 2 and 3 get fixed lines:

| You do | The agent does |
|---|---|
| Call connects | a 1 second beep (the greeting "Hi, this is the automated assistant for Acme. Calls may be monitored or analyzed. How can I help?") |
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

## A recorded call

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

## What was observed

Each row is a scenario, how to run it, and what the runs showed.

| Scenario | Command | What was observed |
|---|---|---|
| Call from a phone or softphone | `make up`, then dial `sip:5000@127.0.0.1:5080` | 7-turn call with real models: every fact in the FACTS answered right, and an unlisted question gets "I do not have that information". [Setup](real-call.md). baresip 1.1.0 was run, GUI softphones were not |
| Call from a browser | `make demo`, open http://localhost:8088 | Chrome received 842 RTP packets from the agent in 16 s |
| Interrupt the agent | speak over the agent on any call; `make verify-live` checks it | Playout stops in about 0.3 s (294 and 297 ms in two fake-provider calls, measured by the test caller). The history keeps the heard part marked `[interrupted]` |
| Lose the worker | `make verify-live` | Stopped or killed worker: the caller hears a fallback tone and FreeSWITCH ends the call. About 3 s after a kill |
| Hand off to a person | ask for a person on a call | `transfer_to_person` ran in a separate real call. The call ended as `transferred` |
| Test with no keys | `make verify` | 652 tests pass. No containers, no network |
| Put Kamailio in front | `COMPOSE_PROFILES=fake,kamailio podman compose up -d --build` | `make verify-live` builds this profile too and runs one call through it |

## Real models

The `real` profile runs Whisper and Kokoro in the worker container and Ollama on the host (`ollama pull llama3.1:8b`, port 11434). The container reaches Ollama at `host.containers.internal`. The default model needs about 7 GB of RAM: on a 16 GB class machine, stop other loaded models first (`ollama ps`, `ollama stop <name>`).

Download the two Kokoro files (`scripts/fetch_models.sh kokoro`, checks sha256) and put them in the `models` volume before the first start, or the worker exits with `no TTS` and restarts. [docs/setup.md](setup.md) lists every tool and model, and `make check-real` checks them:

```sh
scripts/fetch_models.sh kokoro
COMPOSE_PROFILES=real podman compose create models-init
podman cp models/kokoro-v1.0.onnx fsva-models-init-1:/models/
podman cp models/voices-v1.0.bin fsva-models-init-1:/models/
COMPOSE_PROFILES=real podman compose up -d --build   # or set COMPOSE_PROFILES=real in .env
```

- models-init adds `silero_vad.onnx` to the same volume. Whisper `base.en` downloads into the `hf-cache` volume when the worker starts.
- The worker logs `providers stt=whisper:base.en llm=ollama:llama3.1:8b tts=kokoro vad=silero` when all models loaded.
- Stop it with `COMPOSE_PROFILES=real podman compose down`.

Call it with recorded speech. The WAVs must be 8 kHz mono 16-bit. `--save` keeps what the agent said:

```sh
say --data-format=LEI16@8000 -o q.wav "What time do you open on Saturday?"
uv run python tools/sip_call.py --scenario ask --wav q.wav --save agent.wav --reply-timeout 25
```

`--scenario conversation --wav question.wav --wav barge.wav` plays the second file over the reply as a barge-in.

### Measured on real models

**2026-12-26, current build.** One 7-turn `ask` call through Kamailio, same hardware and models. Median speech end to first audio 1.31 s, max 2.70 s. Stage medians: speech to text 0.65 s, LLM first token 0.76 s. The engine offers the model only the tools whose `when=` matches the caller's line, so no blocked tool call costs a second model round. Before that change the same kind of call measured a median of 2.41 s (max 3.35 s). Raw numbers: `turn` events in the worker log.

**2026-12-24, earlier build with a shorter prompt.**

Compose `real` profile on an Apple M5 Pro Mac, CPU only, podman VM with 8 CPUs and 20 GiB. Models: Whisper base.en, Ollama llama3.1:8b, Kokoro v1.0, model already loaded. Two 8-turn `ask` calls from `tools/sip_call.py` on 2026-12-24.

| Turn | stt final | LLM first token | TTS first audio | audio heard |
|---|---|---|---|---|
| first turn, run 1 / run 2 | 0.68 / 0.67 s | 1.05 / 1.04 s | 2.34 / 1.66 s | 2.36 / 1.68 s |
| 7 later turns, median, run 1 / run 2 | 0.65 / 0.64 s | 1.34 / 1.33 s | 2.04 / 2.04 s | 2.04 / 2.04 s |
| 7 later turns, max, run 1 / run 2 | 0.67 / 0.91 s | 1.38 / 1.60 s | 2.50 / 2.42 s | 2.50 / 2.42 s |

- All times run from the end of caller speech. `speech_end` is set back by the endpointing silence, so the wait for end of turn is inside every column. Only the final goodbye turn ran a tool call (`end_call`); the caller asking for a person ran `transfer_to_person`. No other turn called a tool.
- Whisper heard each caller line correctly, with two small wording changes ("What about Saturday? What time do you close?", "And what was the address again?"). Both runs answered every fact right: closed Sunday, 6 p.m. Saturday, 12 Example Street, 30 days with a receipt, US shipping only, no answer on gift cards, the address again from history, then `end_call` and a hangup. The transfer call logged `transfer_to_person`. A barge-in call logged one interruption and the follow-up answer ran no tool.
- Barge-in: the caller spoke 1.6 s into a long answer. Playout stopped 0.28 s later, the turn logged `interruption` and `outcome: cancelled`, and the agent answered the new question. `pytest -m live` checks the `[interrupted]` history mark, not these logs.

## Through Kamailio (optional)

The `kamailio` compose profile puts Kamailio in front of FreeSWITCH: caller, Kamailio, FreeSWITCH, worker. It is a test front, not an SBC. It relays INVITE, ACK, BYE and CANCEL, answers OPTIONS, and does no authentication.

```sh
make env
COMPOSE_PROFILES=fake,kamailio podman compose up -d --build
uv run python tools/sip_call.py --target 127.0.0.1:5060 --scenario conversation
```

- Dial `sip:5000@127.0.0.1:5060` from a softphone. The host port is `127.0.0.1:5060/udp`. Audio still uses `127.0.0.1:16384-16484/udp`.
- FreeSWITCH sees Kamailio's fixed address `172.29.77.250` as the source. `freeswitch.xml` lists it as outside the local network, so FreeSWITCH offers `FSVA_EXT_IP` for audio, the same as for a call straight to 5080. Without that entry the offer holds a container address and the call has no sound.
- Only host callers are supported. A caller container on the compose network would be told `FSVA_EXT_IP` too. Call 5080 directly from there.
- Kamailio puts `127.0.0.1:5060` in Record-Route. `FSVA_BIND_IP` must stay on loopback for this profile. A BYE that FreeSWITCH starts reaches the caller only when the caller can be reached from Kamailio.
- `make verify-live` runs one call through Kamailio.

## Tracing

![One call traced across Kamailio, FreeSWITCH, the dispatcher and the worker](trace.gif)

Every hop logs the same call. Kamailio logs the SIP Call-ID, FreeSWITCH logs the Call-ID with its call uuid, and the dispatcher and worker log the uuid. `tools/trace_call.py <call-id or uuid>` reads the four container logs and prints this timeline. It can also post the call as one OTLP trace. The GIF below shows that trace in Langfuse: one span per hop and one per turn, with timings and event names only.

![The call as a Langfuse trace: the trace list, the span tree, one turn's timings and the Kamailio span](trace-langfuse.gif)

Langfuse can trace real calls, live eval cases and live checks. Tracing is off unless key files exist.

| Setting | Default |
|---|---|
| `FSVA_LANGFUSE_DIR` | `~/.config/fs-voice-agent-langfuse`, holding `ca.crt`, `public_key`, `secret_key` |
| `FSVA_LANGFUSE_URL` | `https://127.0.0.1:3000` |

Keys are read from those files at run time. They never go in the repo, `.env`, compose or logs. TLS checks stay on and trust `ca.crt`.

- In a span: ids, case ids, agent, model, prompt version, pass or fail check names, tool names and ok flags, timings.
- Never in a span: caller or agent text, phone numbers, prompts, keys.

Commands:

- `make eval` and `make eval-safety` post one trace per case (`eval case <id>`, one child span per tool call) and attach the deterministic scores to it. Judge scores stay in the JSONL file. `make eval-offline` and `make verify` post nothing.
- `make trace-last` posts the newest call from the worker log. `make trace-last CALL=<id>` posts a chosen call. `tools/trace_call.py <id> --langfuse` does the same. `make verify-live` never posts.

## Beyond localhost

The defaults accept calls from this machine only. Opening the stack up lets anyone who can reach the port call extension 5000.

> **Warning.** The SIP profile has `auth-calls=false`: a caller needs no password. The only gates are the published address and the inbound ACL (`fsva_in` in `freeswitch/conf/freeswitch.xml`), which allows 127/8, 10/8, 172.16/12 and 192.168/16. Never publish this on a public address and never widen the ACL to `0.0.0.0/0`: callers could start agent calls that use your CPU, models and API credit. The dialplan has no outbound dialing, so it cannot place paid calls, but it can be exhausted.

For a phone on your LAN:

1. In `.env` set `FSVA_BIND_IP` to the host's LAN address (not `0.0.0.0`) and `FSVA_EXT_IP` to the same address. Leave `FSVA_WS_BIND_IP` on loopback (127.0.0.1): it publishes only the browser softphone port 5066, which has no login, and a LAN phone does not use it.
2. `podman compose up -d` to recreate the containers.
3. Point the phone at `sip:5000@<that address>:5080`.

`FSVA_EXT_IP` is the address FreeSWITCH writes into its audio offer. A wrong value gives a call that connects with no sound.

For the internet (not tested):

- Put a SIP provider trunk or a session border controller in front, and let only its addresses through the firewall (UDP 5080 and 16384-16484).
- Set `FSVA_EXT_IP` to the public address and forward the same ports through NAT.
- Add SIP digest authentication before opening anything: set `auth-calls` to true and add a user directory. The repo ships none.
- Keep the console log level at `info`; debug logs print the dispatcher key.
