# FreeSWITCH side of the voice-agent prototype

FreeSWITCH 1.11.5 with mod_earshot, mod_lua and mod_curl, built from pinned commits with no SignalWire token. It answers a call, asks a dispatcher for a worker, streams the audio to that worker over a WebSocket, and falls back to a tone if no worker connects.

Status: built and run on a podman machine (macOS, libkrun, arm64). `make verify-live` passed 18 of 18 groups on 2026-12-26 on FreeSWITCH 1.11.5 from the shared base, fake providers (the compose stack, see ../docs/real-call.md). The 2026-12-25 run was on 1.11.4 with patch 3248. `uv run pytest -m live` (a standalone container, below) has not been re-run since the llama3.1:8b default change, so no pass count is claimed.

## Build and run

Whole stack, from the repo root:

```sh
scripts/init_env.sh && podman compose up -d --build     # builds fsva-freeswitch:1.11.5 (and the base, if missing: make up)
```

Image alone, for the live tests below:

```sh
freeswitch/base/build.sh --if-missing 3248   # shared base localhost/fs-base:1.11.5-3248, see base/README.md
podman build --network=host -t fsva-freeswitch:1.11.5 -f freeswitch/Containerfile freeswitch
```

`--network=host` on the build: on the test machine apt ran at a few KB/s over the build bridge network and at full speed with host networking.

## Live tests (`pytest -m live`)

The tests run a worker in-process on the host and make FreeSWITCH call itself: leg A (ext 9000) plays a WAV as the caller, leg B (ext 5001 or 5000) is the agent. FreeSWITCH reaches the host worker and dispatcher at `host.containers.internal`, which a podman machine on macOS provides. On Docker or Linux podman, add `--add-host host.containers.internal:host-gateway` to `podman run`.

1. Make the root `.env` and start a standalone container. It publishes no ports.

   ```sh
   scripts/init_env.sh
   podman run -d -t --name fsva-c1-freeswitch --env-file .env -e FSVA_EXT_IP=auto fsva-freeswitch:1.11.5
   ```

2. Run the tests with the root `.env` plus host paths. `.env` points Ollama and Silero at compose locations that do not exist on the host.

   ```sh
   set -a; . ./.env; set +a
   export FSVA_OLLAMA_URL=http://localhost:11434 FSVA_SILERO_MODEL=$PWD/models/silero_vad.onnx
   uv run pytest -m live
   ```

- **`FSVA_EXT_IP=auto`.** A self-call arrives from the container's own IP. `freeswitch.xml` treats that IP as outside (a podman machine delivers published ports from it), so FreeSWITCH puts `ext-rtp-ip` and `ext-sip-ip` in SDP and Contact. With the default 127.0.0.1 the ACK and RTP go to an address nothing listens on and the worker hears nothing. `auto` sets both to the container IP. The ACL and port bindings do not change. The tests fail fast when it is unset.
- **WAVs.** The tests make `question.wav`, `person.wav` and `barge.wav` with macOS `say` and copy them into the container. Without `say` they skip.
- **Other container name.** Set `FSVA_LIVE_CONTAINER`.
- **Needs:** Ollama with `llama3.2` at localhost:11434, Whisper `base.en` and `models/silero_vad.onnx` (`scripts/fetch_models.sh`). Without Kokoro files the worker speaks with `say`.

A call by hand, with the tests' WAVs in the container. Use ext 5001 to skip the dispatcher.

```sh
IP=$(podman exec fsva-c1-freeswitch sh -c 'fs_cli -p "$FSVA_ESL_PASSWORD" -x "global_getvar local_ip_v4"')
podman exec fsva-c1-freeswitch sh -c "fs_cli -p \"\$FSVA_ESL_PASSWORD\" -x 'originate {origination_caller_id_number=9000}sofia/fsva/5000@$IP:5080 9000 XML fsva_test'"
```

- Another WAV: add `,fsva_test_wav=/usr/local/freeswitch/sounds/fsva/other.wav` inside the braces.
- Watch with `podman logs -f fsva-c1-freeswitch`. Check a stream with `fs_cli -x "earshot <uuid> status"`.

## Files

| File | Purpose |
|---|---|
| `Containerfile` | From the shared base (FreeSWITCH v1.11.5, unpatched), adds libwebsockets and mod_earshot. Runs as uid 10001. |
| `base/` | Vendored copy of the shared FreeSWITCH base recipe (check with `base/verify-vendor.sh base`). |
| `conf/freeswitch.xml` | Modules, event socket, ACL, sofia profile `fsva` on UDP 5080, Lua hook, dialplan. |
| `scripts/fsva_place.lua` | Ext 5000: ask the dispatcher, start the stream, check it, retry once, fall back. |
| `scripts/fsva_direct.lua` | Ext 5001: start the stream on `FSVA_WORKER_URL` with `FSVA_WORKER_TOKEN`, no dispatcher. |
| `scripts/fsva_on_error.lua` | On `earshot::error` with reason `gave_up` for a connected call: transfer to fallback. |
| `patches/` | The FreeSWITCH #3248 patch and its origin. The base build applies its own copy (target `fs-base-3248`, the default here). This copy is for reference. |

## Call flow

- **5000:** `fsva_state=placing`, POST to the dispatcher (1 s timeout), `earshot start`, poll status every 50 ms for 2 s, then `connected` and park.
- **Not connected:** stop the stream and ask again with the first worker id excluded. A busy answer, no answer or a second failure goes to `fsva_to_fallback`.
- **5001:** `fsva_direct.lua`: same stream options, fixed worker URL and token, no dispatcher. Falls back if the URL or token is unset.
- **`fsva_to_support` and `fsva_to_fallback`:** the only place the agent is detached. They set `fsva_state=handed_off`, stop the stream, cancel the 16 minute hangup and transfer to `dest_support` (tone, park) or `dest_fallback` (tone, hangup). The agent triggers the first with a `transfer` command whose `to` is `fsva_to_support`.

## Security notes

- **No token in the dialplan.** The dialplan executor logs each app with its expanded data at INFO and copies it into CHANNEL_EXECUTE events. Both ext 5000 and 5001 therefore set `EARSHOT_AUTH` from Lua (`fsva_place.lua`, `fsva_direct.lua`), which does not go through the executor.
- **Keep the console log level at `info`.** mod_curl logs the POST body and request headers (the dispatcher key) at DEBUG (`mod_curl.c:246`, `262`). Do not run `console loglevel debug` or add debug to `console.conf` on a real deployment.
- **Exposure.** The event socket listens on 127.0.0.1 inside the container and is not published. SIP and RTP are published on the host loopback only. The sofia profile rejects INVITEs from outside 127/8, 10/8, 172.16/12 and 192.168/16.
- **No passwords in the repo.** The ESL password comes from `FSVA_ESL_PASSWORD`. If it is unset, FreeSWITCH picks a random one and the event socket is unusable.

## Verified facts

mod_earshot at d1f2748 (`src/` unless noted):

- API is `earshot <uuid> start|stop|status ...` and the dialplan app is `earshot start|stop|status ...` on the current call. `mod_earshot.c:1811-1836` (API), `1845-1869` (app prepends the uuid), `64-89` (syntax).
- Options exist with these names: `proto` `529`, `vad` `534`, `dtmf` `562`, `commands` `566-577` (a comma list limits the actions), `connect_timeout` `liveness` `ping` `reconnect_deadline` `594-603`. Timer values are seconds, `es_timer_ms` `495-510`. The twilio adapter is `es_proto.c:54`.
- Timer limits: connect timeout 1 to 120 s, liveness at least 2 s, ping at least 1 s and at most half the liveness. `es_ws.h:94-100`, `es_ws.c:905-912`. The values used (2, 5, 1, 3) are inside them.
- `status` returns one JSON line with `"ws_connected":1` when connected. `mod_earshot.c:1635-1642`. With no stream it returns `-ERR no active earshot stream 'default'` (`1603`).
- Giving up sets `earshot_failed=true` and fires `earshot::error` with header `reason=gave_up`. `mod_earshot.c:1055-1060`. The event also carries `Unique-ID`, `stream-id` and `proto` (`294-304`).
- Giving up only happens while no connection attempt is in flight, and the clock runs from the loss or from the start. `es_ws.h:81-87`, `es_ws.c:668-677`.
- `EARSHOT_AUTH` is read at start and removed from the channel after every start, so the retry sets it again. `mod_earshot.c:1389-1390`, `1295-1300`, `1345`.
- An agent `transfer` command runs `uuid_transfer <uuid> <to>`, and `hangup` runs `uuid_kill`. `es_proto.c:650-669`.
- Build: option `EARSHOT_TESTS` (`CMakeLists.txt:18`). The module is found through pkg-config `freeswitch` and installs to its `modulesdir` (`180-192`). If FreeSWITCH is not found, cmake only prints a status line and builds nothing (`224-226`), so the Containerfile checks the .so exists. libopus is optional (`31-40`). libsoxr is not used by the code or CMake. It appears only in the upstream Dockerfile (`Dockerfile:24`), so it is not installed.

FreeSWITCH v1.11.4 (`signalwire/freeswitch@v1.11.4`):

- Lua search order is luajit, lua5.3, lua5.2, lua5.1 (`configure.ac:599-607`). Only `liblua5.3-dev` is installed. mod_lua handles Lua 5.2 and later (`mod_lua_wrap.cpp:885-888`).
- A bare script name runs from `script_dir` (`mod_lua.cpp:189-190`), which is `/usr/local/freeswitch/scripts` (`switch_core.c:772-777`). `script-directory` only feeds Lua's path (`mod_lua.cpp:335-341`).
- Hook syntax is `<hook event="CUSTOM" subclass="..." script="..."/>` inside `<settings>`, bound when mod_lua loads (`mod_lua.cpp:344-361`). The script gets the event as global `event` (`450-465`). Load order against mod_earshot does not matter (`switch_event.c:496-499`).
- mod_curl API: `curl <url> [content-type <t>] [connect-timeout <s>] [timeout <s>] [append_headers <H:V>] post <data>`, `mod_curl.c:53`, `1028-1090`. It splits on spaces and URL-decodes the post body (`1028`, `1049`), so the script percent-encodes the JSON. Timeouts are whole seconds. Without `json` it returns only the body (`1105`), so the script decides on the body text. The limit is 30 arguments (`61`).
- `exec-set` runs the command with popen (`switch_xml.c:110-144`, `switch_core.c:3558`). Empty output leaves the variable unset (`130`), which is why defaults come from the shell. Only `$${...}` is expanded in the file, and an unset one becomes empty (`1321-1336`).
- RTP ports are `switch.conf` settings `rtp-start-port` and `rtp-end-port` (`switch_core.c:2318-2320`). `acl.conf` is read by the core (`switch_core.c:1451`, `1571`).
- `sip-ip=0.0.0.0` is replaced by the guessed IP (`sofia.c:5244-5249`), so the profile binds one address. With `auth-calls` false, an IP outside the inbound ACL gets 403 (`sofia.c:10749-10752`).
- `sched_hangup` schedules with the call uuid as task group (`mod_dptools.c:1250-1285`, `switch_ivr_async.c:5534-5545`). `sched_del <group>` deletes by group (`mod_commands.c:5205-5225`).
- A channel variable lookup falls back to the global variables (`switch_channel.c:974-1006`), so the default `fsva_test_wav` is overridden by an originate variable of the same name.
- The dialplan executor logs the expanded app data at INFO (`switch_core_session.c:2904-2909`) and adds it to the CHANNEL_EXECUTE event (`2946-2954`).
- Lua binding names and argument counts used by the scripts exist in `mod_lua_wrap.cpp` (`API::executeString` 3664, `CoreSession::transfer` 7674, `sleep` 7924, `ready` 8055, `execute` 8182, `getGlobalVariable` 3262).
- Debian 12 (the base) has `liblua5.3-dev`, `liblua5.3-0`, `libopus-dev` and `libopus0`; the base build installs them.

## Not verified

- Patch 3248 comes from the shared base. The base build checks the patch sha256, and the patched core library differs from the unpatched one (sha256 of `libfreeswitch.so`, measured by another repo's build). The flush fix itself is not tested in this repo: its attach canary runs there. Drop the patch once upstream ships the fix.
- A SIP phone from the host or LAN (needs published ports and `ext-sip-ip`/`ext-rtp-ip`).
- `uuid_getvar` of an unset variable returns `_undef_` (`mod_commands.c:6263-6306`), so the hook treats anything but `connected` as not connected. Read in source, not seen live.
