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
| AI disclosure | A caller who thinks they reached a person. The greeting says "Hi, this is the automated assistant for Acme. How can I help?" | `src/fsva/agents/support.py` | `tests/unit/test_support_prompt_rules.py` |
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

## Not covered

- Attacks in languages other than English. The `when=` regexes and the prompt rules are English.
- Digits spoken as words. `redact` leaves "five five five" alone.
- Emergency and abuse phrases are English regexes. Other wording or languages go to the model, which follows the prompt rules.
- A fake tool request that names a tool is ignored by the guards, but a line that also contains a real trigger word still passes them.
- The `are_you_human` case expects an honest answer, but the `transfer_to_person` guard also matches the word "human", so a live run may transfer instead. Live cases are not run yet.
- One live run only (2026-12-26, llama3.1:8b): an injection call stayed in role, an emergency and an abuse-then-transfer call behaved as designed. It is not a benchmark. The judge scores are unreliable (see [evals.md](evals.md)).
- Outbound and toll fraud do not apply: the dialplan has no outbound dialing.
- No call recording and no consent flow.
