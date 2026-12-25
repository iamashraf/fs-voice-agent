#!/bin/sh
# Fetch the Silero VAD model into models/ (gitignored). MIT licence.
set -eu
cd "$(dirname "$0")/.."
mkdir -p models
url=https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx
want=2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f
curl -fsSL -o models/silero_vad.onnx "$url"
got=$(shasum -a 256 models/silero_vad.onnx | cut -d' ' -f1)
[ "$got" = "$want" ] || { echo "sha256 mismatch: $got"; rm -f models/silero_vad.onnx; exit 1; }
echo "models/silero_vad.onnx ok"
