#!/bin/sh
# Check what the "real" compose profile needs (docs/setup.md). Changes nothing.
# Prints one line per item and the command that fixes each miss. Exit 1 if anything is missing.
set -u
cd "$(dirname "$0")/.."

bad=0
ok() { echo "ok    $1"; }
miss() { echo "MISS  $1"; echo "      fix: $2"; bad=1; }

if command -v podman >/dev/null 2>&1 || command -v docker >/dev/null 2>&1; then
  ok "podman or docker"
else
  miss "podman or docker" "install podman (brew install podman; podman machine init --cpus 8 --memory 16384; podman machine start)"
fi
command -v uv >/dev/null 2>&1 && ok "uv" || miss "uv" "curl -LsSf https://astral.sh/uv/install.sh | sh"
command -v ollama >/dev/null 2>&1 && ok "ollama" || miss "ollama" "install from https://ollama.com/download"

model="${FSVA_OLLAMA_MODEL:-}"
[ -z "$model" ] && [ -f .env ] && model=$(sed -n 's/^FSVA_OLLAMA_MODEL=//p' .env | tail -1)
model="${model:-llama3.1:8b}"
host="${OLLAMA_HOST:-http://localhost:11434}"
case "$host" in http*) ;; *) host="http://$host" ;; esac

if tags=$(curl -fsS --max-time 3 "$host/api/tags" 2>/dev/null); then
  ok "ollama server at $host"
  case "$tags" in
    *"\"$model\""* | *"\"$model:latest\""*) ok "ollama model $model" ;;
    *) miss "ollama model $model" "ollama pull $model" ;;
  esac
else
  miss "ollama server at $host" "ollama serve   (or open the Ollama app)"
fi

[ -s models/silero_vad.onnx ] && ok "models/silero_vad.onnx" || miss "models/silero_vad.onnx" "scripts/fetch_models.sh"
if [ -s models/kokoro-v1.0.onnx ] && [ -s models/voices-v1.0.bin ]; then
  ok "models/kokoro-v1.0.onnx and voices-v1.0.bin"
else
  miss "Kokoro files in models/" "scripts/fetch_models.sh kokoro"
fi

[ "$bad" -eq 0 ] && echo "all set: COMPOSE_PROFILES=real podman compose up -d --build" || echo "fix the MISS lines above, then run this again"
exit "$bad"
