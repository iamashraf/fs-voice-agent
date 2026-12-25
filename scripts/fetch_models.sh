#!/bin/sh
# Fetch model files into models/ (gitignored).
#   scripts/fetch_models.sh          Silero VAD v5.1.2 (MIT), 2 MB. Needed by make verify.
#   scripts/fetch_models.sh kokoro   Kokoro v1.0 speech model and voices (Apache-2.0), 354 MB. Needed by the real profile.
set -eu
cd "$(dirname "$0")/.."
mkdir -p models

get() { # name url sha256
  curl -fsSL -o "models/$1" "$2"
  got=$(shasum -a 256 "models/$1" | cut -d' ' -f1)
  [ "$got" = "$3" ] || { echo "sha256 mismatch for $1: $got"; rm -f "models/$1"; exit 1; }
  echo "models/$1 ok"
}

get silero_vad.onnx https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx \
  2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f

if [ "${1:-}" = "kokoro" ]; then
  base=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
  get kokoro-v1.0.onnx "$base/kokoro-v1.0.onnx" 7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5
  get voices-v1.0.bin "$base/voices-v1.0.bin" bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d
fi
