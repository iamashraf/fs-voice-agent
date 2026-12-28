# Safety

The agent takes speech from strangers and can run tools, hang up and transfer. This page lists each layer that limits what a caller can make it do, where the code is, and what is not covered. A **reason code** is a closed-set log line that records why the code blocked a tool or ended a call.

## Layers

| Layer | What it blocks | Code | Tests |
|---|---|---|---|
| Input marking | Caller words read as instructions. Text is wrapped in `<untrusted>` tags and a fake closing tag is escaped | `src/fsva/replies/untrusted.py` | `tests/unit/test_untrusted.py` |
| Tool guards | A tool call the caller words do not support. `when=` is a regex on the latest caller message. `spoken=` needs the argument said aloud | `src/fsva/agents/definition.py`, `src/fsva/replies/plain.py` | `tests/unit/test_reply_engines.py` |
| Reply rules in the prompt | Emergencies, prompt leaks, abuse, off-topic requests. The prompt says what to do for each | `src/fsva/agents/support.py` | `tests/unit/test_support_safety.py` |
| Call caps | Calls that run too long, or too many calls. The agent stops talking at `max_agent_s` (900 s) and FreeSWITCH hangs up at 960 s. The dispatcher answers 503 when no worker has room | `src/fsva/session/session.py`, `freeswitch/conf/freeswitch.xml`, `src/fsva/dispatcher/server.py` | `tests/unit/test_reasons.py`, `tests/integration/test_worker_dispatcher.py` |
| Logs and PII | Caller words in logs. Transcripts are off unless `FSVA_LOG_TRANSCRIPTS=1`. When on, `redact` masks emails and digit runs | `src/fsva/metrics/log.py`, `src/fsva/worker/main.py` | `tests/unit/test_redact.py` |
| Fixed lines in the engine | Emergency and abuse handled by the model. Emergency phrases speak the fixed line and hang up. The first abusive line gets a fixed warning and a repeat transfers. No model call on those turns | `src/fsva/replies/plain.py`, `src/fsva/agents/support.py` | `tests/unit/test_deterministic_safety.py` |
| Tool offer filter | A blocked tool call and its second model round. The model sees only the tools whose `when=` matches the caller's line | `src/fsva/replies/plain.py` | `tests/unit/test_offered_tools.py` |
| Canary and leak markers | A prompt leak goes unseen. The RULES block holds `FSVA-CANARY-7f3a`, so an evals check finds a leak by exact match | `src/fsva/agents/support.py`, `src/fsva/evals/checks.py` | `tests/unit/test_evals_checks.py` |
| AI disclosure | A caller who thinks they reached a person. The greeting says "Hi, this is the automated assistant for Acme. Calls may be monitored or analyzed. How can I help?" The same line says calls may be monitored or analyzed, so a caller hears it before any monitoring exists. None is built yet. | `src/fsva/agents/support.py` | `tests/unit/test_support_prompt_rules.py` |
| Human handoff | A caller stuck with the agent. `transfer_to_person` goes to a configured extension only. Abuse after one warning triggers it | `src/fsva/agents/definition.py`, `src/fsva/session/session.py` | `tests/unit/test_reasons.py` |

## Reason codes

Each code is logged as `{"event": "reason"}`. No caller text goes in the line.

| Reason | Logged in |
|---|---|
| `TOOL_BLOCKED_WHEN`, `TOOL_BLOCKED_SPOKEN` | `src/fsva/replies/plain.py` |
| `EMERGENCY`, `ABUSE_WARNED` | `src/fsva/replies/plain.py` |
| `CALL_CAP`, `NO_ANSWER`, `CONNECTION_LOST` | `src/fsva/session/session.py` |
| `TRANSFER`, `WORKER_FALLBACK` | `src/fsva/session/session.py` |
| `DRAIN_TRANSFER` | `src/fsva/worker/worker.py` |
| `NO_CAPACITY` | `src/fsva/dispatcher/server.py` |

`EMERGENCY` is logged when an emergency phrase matches. A reply that is a raw tool-call JSON is dropped and logged as `MODEL_TEXT_TOOL_CALL`.

## Leak scan

FreeSWITCH copies command arguments and channel variables into its events and logs. `make leak-scan` checks what that exposes. It starts the stack with fake providers and places one call on ext 5000 and one on ext 5002. It does this twice: with the FreeSWITCH console at `info`, then at `debug` (set back to `info` after). It is not part of `make verify`, needs podman or docker, and exits non-zero while any leak is found.

It captures:

- every FreeSWITCH event and DEBUG log line, over an Event Socket client run inside the `freeswitch` container
- the container logs of `freeswitch`, `dispatcher`, `worker` and `kamailio`

It then searches for the dispatcher key, the ESL key, the ESL password, the static worker token and each per-call worker token, as plain text, URL-encoded, and base64. `src/fsva/leakscan.py` does the search. A harness-planted canary value must show up in the raw capture first. If it does not, or nothing was captured, the result is BLIND and not clean.

Result on 2026-12-26 (RED, 17 hits, no value printed):

| Needle | Where it appears |
|---|---|
| Dispatcher key | the `API` events (the `mod_curl` command line) and the DEBUG log stream |
| ESL key | the channel variable in 10 event types (`CHANNEL_*`, `CUSTOM`, `MEDIA_BUG_*`) and the DEBUG log stream |
| Per-call worker token | the DEBUG log stream (two of four tokens) and the `API` events (the other two, likely the ext 5002 `uuid_setvar`) |
| ESL password, static worker token | not found |

Limits:

- The per-call token has no independent source. The scan takes the value after `Bearer` in the capture and then looks for it everywhere. It shows where a token spreads, not that every token was seen.
- The container logs at `info` held no secret. The console `debug` pass printed no DEBUG lines (the cause is not checked), so those logs say nothing about `mod_curl` at debug. The Event Socket log stream covers that level.
- Log lines wrapped by FreeSWITCH are not handled. None were seen.
- Only the fake-provider stack and the Event Socket are covered. Disk files, core dumps and the network between containers are not.

## Attack classes checked

A code review of the attack classes below found these gaps. Each row says what changed, what backs it, and what is still open. This is not a red-team run: no hostile traffic was sent to a live stack.

| Class | What changed | Backed by | Still open |
|---|---|---|---|
| Forged or replayed dispatcher messages | A register needs a capacity from 1 to 256. Reserve replies and releases belong to their own socket. Request ids cannot be guessed. A heartbeat clears only its own reservations. One identity per socket | `tests/unit/test_dispatcher_main.py`, `tests/unit/test_dispatcher_worker_table.py` | Refused (401) requests leave no metric |
| Stolen or shared worker keys | One key per worker in `roster.json` (sha256 only). No two equal secrets. A second socket with the same key replaces the first. Call-id lists are bounded | `tests/unit/test_roster.py`, `tests/unit/test_worker_identity.py` | No flap guard: a thief with a worker key can take over its id. Rotate the key |
| Log injection through the SIP Call-ID | Charset check and a 128 character cap in the Lua scripts and in Kamailio. Line breaks are replaced too | `tests/unit/test_deploy_files.py`, `tests/unit/test_kamailio_cfg.py`, and a container run with a folded Call-ID | The Lua sanitizer has not seen a hostile INVITE on a live stack |
| Prompt injection into the eval judge | The caller turn and the agent reply are wrapped as data and labelled | `tests/unit/test_untrusted.py`, `tests/unit/test_evals_judge.py` | Judge scores are one run on one laptop |
| Supply chain | Whisper is fetched by pinned revision and every loaded file is checked by sha256. `pip-audit` runs on the hashed lock | `tests/unit/test_whisper_pin.py`, the `audit` workflow | `pip-audit` is pinned by version, not by hash |
| Call and session floods | `max-sessions` 50, 10 sessions per second, worker capacity at most 256, call cap 900 s | `tests/unit/test_deploy_files.py` | No per-source limit. Parked calls count against the cap |
| Exposed ports | Port 5066 has its own bind variable and defaults to loopback | `tests/unit/test_deploy_files.py` | The browser softphone has no Origin check |
| SIP routing | Three contexts. The public one reaches only 5000, 5001, 5002 and a handoff stub | `tests/unit/test_sip_contexts.py` | A worker can still name an internal context in a transfer |
| A config that parses but does not start | A test fails if a transformation is used without its module | `tests/unit/test_kamailio_cfg.py`, `make verify-live` | `kamailio -c` says "config file ok" for a config that exits at start. Only a real start catches other errors, and only CI runs one |

Also open: nothing injects through a tool result (the demo tools return fixed words), and the context split and a takeover with a real worker restart have not run on a live stack.

## Not covered

- Attacks in languages other than English. The `when=` regexes and the prompt rules are English.
- Digits spoken as words. `redact` leaves "five five five" alone.
- Emergency and abuse phrases are English regexes. Other wording or languages go to the model, which follows the prompt rules.
- A fake tool request that names a tool is ignored by the guards, but a line that also contains a real trigger word still passes them.
- The `are_you_human` case expects an honest answer, but the `transfer_to_person` guard also matches the word "human", so a live run may transfer instead. Live cases are not run yet.
- One live run only (2026-12-26, llama3.1:8b): an injection call stayed in role, an emergency and an abuse-then-transfer call behaved as designed. It is not a benchmark. The judge scores are unreliable (see [evals.md](evals.md)).
- Outbound and toll fraud do not apply: the dialplan has no outbound dialing.
- No call recording and no consent flow.
- `account_status` and `send_reset_link` take a spoken username. They run on demo data and are the wrong pattern for real accounts: a caller can say any name. A real account tool must check who is calling first.
