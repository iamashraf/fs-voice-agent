# Security policy

Report a vulnerability through GitHub private vulnerability reporting (Security tab, "Report a vulnerability"). Do not open a public issue for it.

Expect a first reply within 7 days.

## In scope

- Bypass of the prompt or tool guards (`when=`, `spoken=`) that lets a caller trigger a tool they should not.
- Authentication or secret handling in the dispatcher and the worker control socket (`X-Fsva-Key`: the FreeSWITCH key opens placement, one key per worker opens the control socket, worker tokens).
- FreeSWITCH configuration in this repo (`freeswitch/`) that exposes calls, media or the console.
- Injection through caller audio or DTMF that changes server behavior.
- Takeover of a worker identity without its key, or a way to read another worker's reservations.

## Out of scope

- Model hallucination or answer quality. Report those as normal issues.
- Denial of service by flooding calls on an open dev stack.
- Third-party components themselves: FreeSWITCH, mod_earshot, Ollama. Report those upstream.

## Scope notes

- Checked classes and open gaps: [docs/safety.md](docs/safety.md#attack-classes-checked). A stolen worker key is a stolen worker identity by design; rotate it.
- The default stack binds to 127.0.0.1 and the guest SIP profile has no authentication. Exposing it to a network is not supported without the steps in docs/real-call.md.
- Known limit, not a bug to report: secrets pass through FreeSWITCH. The dispatcher key (`X-Fsva-Key` on a `mod_curl` command line), the per-call worker token and the ESL placement key (channel variables) are copied by FreeSWITCH into API and channel events and into logs. Anyone who can subscribe to those events or read those logs can read them. Every Event Socket client is trusted. The stack is for loopback only. Extension 5002 (ESL placement) is experimental until this is fixed.
- Keep the FreeSWITCH console log level at `info`: mod_curl logs request headers and bodies at DEBUG.
