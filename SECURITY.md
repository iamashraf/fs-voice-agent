# Security policy

Report a vulnerability through GitHub private vulnerability reporting (Security tab, "Report a vulnerability"). Do not open a public issue for it.

Expect a first reply within 7 days.

## Scope notes

- The default stack binds to 127.0.0.1 and the guest SIP profile has no authentication. Exposing it to a network is not supported without the steps in docs/real-call.md.
- Keep the FreeSWITCH console log level at `info`: mod_curl logs request headers and bodies at DEBUG.
