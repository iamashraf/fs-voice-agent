# Feature map

What the agent does, how a caller reaches it, and what proves it. Paths are checked by `tests/unit/test_features_doc.py`.

| Feature | How a caller reaches it | Proof | Doc |
|---|---|---|---|
| Talk to the agent | Dial `sip:5000@127.0.0.1:5080` or open the browser page (`make demo`) | `make verify-live` runs real SIP calls: `tools/verify_live.py` | [real-call](real-call.md) |
| Interrupt the agent | Speak over it. Playout stops and only the heard text stays in the history | `tests/unit/test_session_scenarios.py`, `tests/unit/test_history.py` | [flows](flows.md) |
| A pause stays one turn | Pause mid-sentence | `tests/unit/test_endpoint.py`, `tests/unit/test_session_scenarios.py` | [flows](flows.md) |
| Fallback when the worker stops or dies | Nothing to do. The caller hears a tone and FreeSWITCH moves the call | `make verify-live` kills the worker mid-call. `tests/unit/test_resilience_worker.py` covers drain and crashes | [flows](flows.md) |
| Hand off to a person | Ask for a person. The call goes to a fixed SIP extension | `tests/unit/test_action_destinations.py` | [safety](safety.md) |
| Place a call by Lua or by ESL | Dial ext 5000 (Lua) or ext 5002 (ESL) | `tests/unit/test_esl_server.py`, `make verify-live` on both | [flows](flows.md) |
| Refuse injections and fake tool requests | Say it to the agent. Caller text is marked untrusted and tools need a matching phrase | `tests/unit/test_untrusted.py`, `tests/unit/test_deterministic_safety.py`, `tests/unit/test_support_safety.py` | [safety](safety.md) |
| Keep secrets and transcripts out of logs | Nothing to do. Transcripts are off unless `FSVA_LOG_TRANSCRIPTS=1` | `tests/unit/test_leakscan.py`, `tests/unit/test_redact.py` | [safety](safety.md) |
| Swap speech, language model or reply engine | Set `COMPOSE_PROFILES=real` or add a provider | `tests/unit/test_extension_points.py`, `tests/unit/test_reply_engines.py` | [layout](layout.md) |
| Check the agent with rules and a judge model | `make eval-safety` | `tests/unit/test_evals_judge.py`, `tests/unit/test_evals_checks.py` | [evals](evals.md) |
| Follow one call across the hops | `tools/trace_call.py <call id>` or `make trace-last` | `tests/unit/test_trace_call.py`, `tests/unit/test_langfuse_tracing.py` | [real-call](real-call.md) |
