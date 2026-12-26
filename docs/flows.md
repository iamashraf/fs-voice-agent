# Execution flows

Three sequence diagrams of the code paths that matter most. Each one follows the code, not the ideal design, and names the real files and messages.

## Place a call

FreeSWITCH asks the dispatcher for a worker, then starts `mod_earshot` against it. With no free worker, the call goes to the fallback extension.

![Place a call: Caller, Kamailio, FreeSWITCH, Dispatcher, Worker and mod_earshot](flows/place-call.svg)

- `mod_earshot` runs inside FreeSWITCH. The diagram draws it as its own box to show the WebSocket.
- If the first worker fails to connect, `fsva_place.lua` asks the dispatcher again with that worker excluded (up to 2 attempts) before the fallback. The second attempt is not drawn.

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
- The `ack_wait` and `long_barge` timers are not drawn.
