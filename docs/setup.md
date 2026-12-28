# Setup

What to install for each level, and one command that checks it.

| Level | You get | You need |
|---|---|---|
| 1. Fake providers | Scripted text, a tone for speech. Verifies the whole call path | uv, podman or docker with compose |
| 2. Real models | The agent hears and speaks with local models | Level 1 plus Ollama and the model files below |
| 3. Real calls from a phone or browser | You talk to it | Level 2 plus a softphone or Chrome: [real-call.md](real-call.md) |

## Tools

| Tool | Why | Install | Check |
|---|---|---|---|
| [uv](https://docs.astral.sh/uv/) | Python 3.12 and the dependencies | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `uv --version` |
| podman (or docker) with compose | Runs FreeSWITCH, the dispatcher, the worker | macOS: `brew install podman`, then `podman machine init --cpus 8 --memory 16384` and `podman machine start` | `podman compose version` |
| [Ollama](https://ollama.com/download) | Runs the language model on the host (level 2) | Download the app or package | `ollama --version` |

## Models (level 2)

| Model | Does | Size | Get it |
|---|---|---|---|
| llama3.1:8b | Replies | 4.9 GB on disk, about 7 GB in memory | `ollama pull llama3.1:8b` |
| Whisper base.en | Speech to text | 142 MB | Downloads by itself when the worker first starts |
| Kokoro v1.0 | Text to speech | 354 MB (two files) | `scripts/fetch_models.sh kokoro` |
| Silero VAD v5.1.2 | Finds speech in the audio | 2 MB | `scripts/fetch_models.sh` |

The fetch script checks a sha256 for each file. Licences are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

Total download is about 5.4 GB. The measured calls ran on an Apple M5 Pro, CPU only, with a podman VM of 8 CPUs and 20 GiB. A smaller Ollama model (for example llama3.2) runs, but it calls tools when it should just answer. See Known limits in the README.

## Check, then start

```sh
make check-real      # one line per item, and the command that fixes each MISS
```

The Kokoro files must be inside the `models` volume before the worker starts. The copy commands are in [real-call.md](real-call.md#real-models). Then:

```sh
COMPOSE_PROFILES=real podman compose up -d --build
podman compose logs worker-real | grep providers    # stt=whisper:base.en llm=ollama:llama3.1:8b tts=kokoro vad=silero
```

## Keys and the roster

`make env` (scripts/init_env.sh) gives the FreeSWITCH, each worker service and the dispatcher their own secrets. FreeSWITCH holds `FSVA_DISPATCHER_KEY` and can only place calls. Each worker has its own key and can only open the control socket. `roster.json` lists the workers with the sha256 of each key, never the key.

- Upgrading an older `.env`: run `scripts/init_env.sh` again. It adds the two worker keys and writes `roster.json`. Then recreate every service. An old worker image against a new dispatcher gets 401 in a loop, and the only sign is `fsva_dispatcher_worker_auth_refused_total` and one log line per 10 s.
- The dispatcher reads the roster once at start. After a rerun, restart the dispatcher.
- No two secrets may be equal, and each may hold only letters, digits and `- _ . ~`. The script refuses anything else and names the variable.
- One worker process per roster entry. A second process with the same key takes the id over and the first is closed (code 4001). The closed worker waits 2.5 to 30 s before it tries again (5 to 30 s, halved at worst by jitter), so two processes with one key slow down instead of fighting.
- The id is owned by a socket, not by the epoch number. The epoch only counts the registers and shows up in logs. A stolen worker key is a stolen worker identity: whoever holds it can take the id over. The fix is to rotate: put a new key in `.env`, run `scripts/init_env.sh`, restart the dispatcher and that worker.
- Lowering `max_capacity` in the roster while calls run: that worker is closed with 1008 on its next register or heartbeat, until its calls end.
- A call placed at the moment a worker restarts, on a one-worker setup, fails once and goes to the fallback. The next call works.
- If `init_env.sh` refuses a run, it may already have added missing worker keys to `.env`. It says so.

## If it does not start

| You see | Cause | Fix |
|---|---|---|
| Worker exits with `no TTS` and restarts | The Kokoro files are not in the `models` volume | `scripts/fetch_models.sh kokoro`, then the copy commands in real-call.md |
| `make check-real` says the model is missing | Not pulled, or `.env` names another model | `ollama pull llama3.1:8b`. Check `FSVA_OLLAMA_MODEL` in `.env`: it overrides the default |
| Slow or swapping | The 8B model needs about 7 GB free | `ollama ps`, then `ollama stop <other model>` |
| Dispatcher exits with `roster is not a file` | `roster.json` is missing, or the engine made a directory in its place | `rm -rf roster.json` if it is a directory, then `scripts/init_env.sh` |
| Worker loops on 401 | Its key is not in `roster.json` (old image or old `.env`) | Rerun `scripts/init_env.sh`, restart the dispatcher, recreate the worker |
| First `make verify-live` is slow | It builds FreeSWITCH from source | Wait a few minutes. Later runs use the cache |
