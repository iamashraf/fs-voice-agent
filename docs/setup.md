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

## If it does not start

| You see | Cause | Fix |
|---|---|---|
| Worker exits with `no TTS` and restarts | The Kokoro files are not in the `models` volume | `scripts/fetch_models.sh kokoro`, then the copy commands in real-call.md |
| `make check-real` says the model is missing | Not pulled, or `.env` names another model | `ollama pull llama3.1:8b`. Check `FSVA_OLLAMA_MODEL` in `.env`: it overrides the default |
| Slow or swapping | The 8B model needs about 7 GB free | `ollama ps`, then `ollama stop <other model>` |
| First `make verify-live` is slow | It builds FreeSWITCH from source | Wait a few minutes. Later runs use the cache |
