# Known limits

What this prototype does not do or has not been tested on. The README lists the five that matter most.

- The clone-and-run checks use fake providers. They prove the audio path, barge-in and failover, not speech quality.
- Calls with real local models ran on macOS with podman only. Linux, plain Docker and a GUI softphone are untested.
- CI runs on GitHub for every push that touches code: lint, types, tests, and `make verify-live` against the compose stack with fake providers. The real-model numbers come from local runs only.
- Secrets pass through FreeSWITCH. The dispatcher key sits on a `mod_curl` command line, the worker token in a channel variable and the ESL key in another. FreeSWITCH copies command arguments and channel variables into its events and logs, so anyone who can subscribe to those events or read those logs can read the secrets. The stack binds to 127.0.0.1 and the event socket needs a password, so today only a local user can. Do not run it on a shared or public host until this is fixed.
- SIP is unauthenticated on localhost. Do not expose it as is: see [docs/real-call.md](real-call.md#beyond-localhost).
- The browser softphone (`ws://127.0.0.1:5066`) has no Origin check. While the stack runs, any web page in your browser may start calls.
- Kamailio is a test front, not an SBC. It does no authentication and supports host callers only.
- The default model (llama3.1:8b) needs about 7 GB of RAM. It may evict other loaded Ollama models: stop them first.
- 8B models over-call tools. `end_call` and `transfer_to_person` carry a `when=` regex on the caller words, and `account_status` carries `spoken=`. These guards are English only.
- One sentence is synthesised at a time, the acknowledgement list is English only, and audio is 8 kHz mu-law.
- The final goodbye cannot be interrupted, so a barge-in never cancels the hangup or transfer.
- A reconnect inside the 9 s hold is tested against the simulator, not on a live call. The 16-minute FreeSWITCH hangup (`sched_hangup +960`) staying cancelled after a transfer is not tested on a live call. The 15-minute agent cap after a transfer is covered by unit tests.
