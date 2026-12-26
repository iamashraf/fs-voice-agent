# Security policy

Report a vulnerability through GitHub private vulnerability reporting (Security tab, "Report a vulnerability"). Do not open a public issue for it.

Expect a first reply within 7 days.

## In scope

- Bypass of the prompt or tool guards (`when=`, `spoken=`) that lets a caller trigger a tool they should not.
- Authentication or secret handling in the dispatcher and the worker control socket (`X-Fsva-Key`, worker tokens).
- FreeSWITCH configuration in this repo (`freeswitch/`) that exposes calls, media or the console.
- Injection through caller audio or DTMF that changes server behavior.

## Out of scope

- Model hallucination or answer quality. Report those as normal issues.
- Denial of service by flooding calls on an open dev stack.
- Third-party components themselves: FreeSWITCH, mod_earshot, Ollama. Report those upstream.

## Scope notes

- The default stack binds to 127.0.0.1 and the guest SIP profile has no authentication. Exposing it to a network is not supported without the steps in docs/real-call.md.
- Keep the FreeSWITCH console log level at `info`: mod_curl logs request headers and bodies at DEBUG.
