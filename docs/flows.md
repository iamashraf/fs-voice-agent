# Execution flows

Diagrams of the code paths that matter most. Each one follows the code, not the ideal design, and names the real files and messages.

- [Components](#components)
- [Session states](#session-states)
- [Place a call](#place-a-call) ([two ways](#two-ways-to-place-a-call)), [One turn](#one-turn), [Barge-in](#barge-in)
- [Control socket](#control-socket)
- [Safety path](#safety-path)
- [Transfer and teardown](#transfer-and-teardown)

## Components

The worker is a set of parts behind small Protocols. The orange boxes are the extension points: swap the transport, the reply engine, or any speech, language or voice-activity provider without touching the session.

![Worker components and extension points](flows/components.svg)

- Provider implementations (fake and local) are named inside their Protocol boxes, not drawn as separate nodes.
- The arrows from `Session` to `Vad`, `SpeechTracker` and `EndOfTurn` show the call order. `Session` calls each one in turn.

## Session states

One actor task owns the call state. Timers and the audio and text events it receives move it between five states.

![Session state machine](flows/state-machine.svg)

- The call starts in SPEAKING, because the greeting plays first.
- Hangup, connection loss and the 900 s cap can end the call from any state. Each is drawn from one state only.
- Connection loss is a flag in the code, not a state. The session waits 7.5 s for the socket to return (derived in `fsva/hold.py` from the earshot link options).

## Place a call

FreeSWITCH asks the dispatcher for a worker, then starts `mod_earshot` against it. With no free worker, the call goes to the fallback extension.

![Place a call: Caller, Kamailio, FreeSWITCH, Dispatcher, Worker and mod_earshot](flows/place-call.svg)

- `mod_earshot` runs inside FreeSWITCH. The diagram draws it as its own box to show the WebSocket.
- If the first worker fails to connect, `fsva_place.lua` (or `placer.py` on ext 5002) asks the dispatcher again with that worker excluded (up to 2 attempts) before the fallback. The second attempt is not drawn.

### Two ways to place a call

Dial an extension to choose. Both end in the same state: the call parked with `mod_earshot` streaming to a worker.

| | Ext 5000 | Ext 5002 |
|---|---|---|
| Who places the call | `fsva_place.lua` in FreeSWITCH, asks the dispatcher over HTTP | `src/fsva/placement/` in the dispatcher process, FreeSWITCH opens an Event Socket connection to it |
| Needs | `mod_lua`, `mod_curl` | dispatcher with `FSVA_ESL_PORT` and `FSVA_ESL_KEY` set (compose sets both) |
| Port | none | `FSVA_ESL_PORT`, inside the compose network only, never published |
| Steps | same: up to 2 workers, `earshot_failed` and `ws_connected` polled up to 2 s, `stop` on failure | same |

`FSVA_ESL_BIND` sets the listen address (default `127.0.0.1`; compose sets `0.0.0.0`). Outbound Event Socket has no login, so the dialplan sends `FSVA_ESL_KEY` (set from `fsva_esl_key.lua`, never logged) and the listener checks it before it reserves a worker. The dispatcher refuses to start the listener without a key. Keep the port off any shared network anyway. The ESL path still relies on `fsva_on_error.lua` for a worker that gives up mid-call.

| What happens | 5000 | 5002 |
|---|---|---|
| No free worker | fallback | fallback |
| First worker does not connect in 2 s | second worker, then fallback | same |
| Dispatcher process down | fallback after the 1 s HTTP timeout | connection refused: dialplan runs its next action, the fallback |
| ESL listener off or port closed | not used | same as above |
| Missing or wrong `FSVA_ESL_KEY` | not used | socket closed, nothing sent, reason `ESL_KEY_REJECTED` logged, fallback |
| Connection drops mid-placement | not used | the dialplan runs its next action: fallback |
| Caller hangs up while placing | script ends | placer sees it, stops nothing, closes |
| Bad uuid or agent name from FreeSWITCH | not applicable | fallback, no command sent |

An older `.env` needs a line `FSVA_ESL_KEY=<random letters and digits>` for ext 5002. `scripts/init_env.sh` makes one for a new `.env`.

Both paths share the option string in `src/fsva/placement/placer.py`; a test checks it equals `START_OPTS` in the Lua file.

## One turn

Caller audio goes through VAD, speech-to-text and the end-of-turn check. The reply engine streams the LLM, and each sentence goes to TTS and back to the caller. The notes mark where `stt_final_ms`, `llm_first_token_ms`, `tts_first_audio_ms` and `audio_heard_ms` are taken.

![One turn: audio in, VAD, STT, end of turn, reply engine, LLM, TTS, playout](flows/one-turn.svg)

- The VAD, speech tracker and end-of-turn judge share one box.
- Barge-in, DTMF, reconnect and error retries are not drawn.

## Barge-in

The session clears the audio as soon as the caller has spoken long enough. It cancels the reply only if the transcript is not a backchannel such as "yeah". The history then keeps only the text the caller heard.

![Barge-in: clear, backchannel guard, real interrupt and the next turn](flows/barge-in.svg)

- `audio.clear()` runs before the reply task is cancelled.
- FreeSWITCH does not return a heard position on clear. `EarshotCall` estimates it from the last echoed mark.
- The `ack_wait` and `long_barge` timers are not drawn. [Session states](#session-states) shows them.

## Control socket

Each worker keeps one WebSocket to the dispatcher. It registers, sends a heartbeat every 2 s, and answers reserve requests. After a drop it reconnects with a jittered backoff from 1 s to 15 s and registers again with its running calls.

![Control socket: register, heartbeat, reserve, call end, drain, reconnect](flows/control-socket.svg)

- A worker that is silent for 6 s counts as unhealthy.
- The dispatcher skips draining workers and picks the one with the most free slots. A reservation expires after 5 s.
- The 503 to fallback path and `fsva_on_error.lua` are not drawn. See [Transfer and teardown](#transfer-and-teardown).

## Safety path

The checks one reply passes through in `PlainReplyEngine`. Emergency and abuse lines are fixed and never call the model. Tool calls the model writes as text are held, parsed and checked before anything is spoken.

![Safety path of one reply](flows/safety-path.svg)

- Native tool calls from the model reach the same guard. That edge is not drawn.
- `MODEL_TEXT_TOOL_CALL` is logged by `plain.py` when the model writes a tool call as text for an unknown tool.
- The transfer reason is logged by the session when the transfer action runs.

## Transfer and teardown

How a call ends: a transfer to a person, a hangup, a failure with the fallback line, a time cap, or a lost connection.

![Transfer and teardown](flows/transfer-teardown.svg)

- The goodbye and apology lines are forced: the caller cannot barge in. The line before a tool-driven transfer is not forced.
- Direct mode (`fsva_direct.lua`, extension 5001) uses the same handoff extension and is not drawn separately.
- `stop, stream detached` is the module's `stop` event, which `EarshotCall` turns into `CallEnded`.
