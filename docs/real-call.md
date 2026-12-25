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

Set `COMPOSE_PROFILES=real` in `.env`, then `podman compose up -d --build`. This runs Whisper in the container and needs Ollama on the host (`ollama pull llama3.2`, listening on port 11434) and the two Kokoro files in the `models` volume:

```sh
podman compose create models-init
podman cp kokoro-v1.0.onnx fsva-models-init-1:/models/
podman cp voices-v1.0.bin fsva-models-init-1:/models/
```

Without the Kokoro files the worker exits with `no TTS` and restarts. The real profile builds and starts the models-init step; a full call on real models was not run for this guide.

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
