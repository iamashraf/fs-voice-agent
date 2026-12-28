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
- A reconnect inside the 7.5 s hold is tested against the simulator, not on a live call. The 16-minute FreeSWITCH hangup (`sched_hangup +960`) staying cancelled after a transfer is not tested on a live call. The 15-minute agent cap after a transfer is covered by unit tests.
- The event socket server reads up to 16 MB from a client before it checks the password. Keep it on loopback.
- The mod_earshot reconnect token travels over plain `ws://`. Use TLS before it leaves one host.
- The dispatcher counts nothing for refused (401) requests, so a guessing attack leaves no metric.
- CI runs on push to main only, and its eval gate uses the fake runner, so it does not test a real model.
- The first start after the Whisper pin needs the network once, to download the pinned model again. A failed hash check says to delete that directory and restart.
- Calls parked at the support extension count against `max-sessions` (50). On a LAN one peer can fill it. Add a per-source limit: a Kamailio front, or an ACL of known phones.
- The abuse warning counts when the agent emits it, not when the caller hears it. A caller who talks over it still gets the transfer on the next insult.
- The greeting says calls may be monitored or analyzed. No monitoring exists yet, and no legal review was done: jurisdiction rules and workplace emotion-recognition rules are not assessed.
- There is no per-source call limit. FreeSWITCH needs mod_limit for one, and the image does not build it. On a LAN, one peer can still use up `max-sessions`.
- The contexts limit SIP callers only. A worker can still name `fsva_internal` or `fsva_test` in a transfer. Calls parked at `dest_support` have no time limit.
- The worker roster is a breaking change. Rerun `scripts/init_env.sh`, restart the dispatcher and recreate every service. An old worker image gets 401 in a loop; only a counter shows it.
- A worker key is a worker identity. A thief who holds one can take over that worker's id, and the real worker backs off 2.5 to 30 s each time. There is no flap guard. Rotate the key (new value in `.env`, rerun `init_env.sh`, restart).
- Not tested on a live stack: the context split (agent transfer through the stub, no route for fresh INVITEs to internal names, a source outside `fsva_in` refused), a takeover with a real worker restart, and the 7.5 s hold on a real link cut. They pass on the host only. CI runs `make verify-live` with the generated roster keys, and it passes.
