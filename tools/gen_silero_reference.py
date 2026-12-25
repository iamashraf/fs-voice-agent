"""Generate tests/fixtures/silero_ref.json with the OFFICIAL torch wrapper (silero-vad 5.1.2, MIT).

Version 5.1.2 bundles the same model scripts/fetch_models.sh pins (sha256 in that script). Other
versions ship different weights and give different probabilities.
Run: uv run --no-project --with silero-vad==5.1.2 --with torch python tools/gen_silero_reference.py
Input is tests/fixtures/speech_8k.raw (16-bit mono 8 kHz, 5.75 s cut from a public-domain LibriVox recording, see THIRD_PARTY_NOTICES.md).
Output: window probabilities from the reference OnnxWrapper, compared in tests/unit/test_vad.py.
"""

import json
from pathlib import Path

import numpy as np
import torch
from silero_vad import load_silero_vad

root = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
pcm = np.frombuffer((root / "speech_8k.raw").read_bytes(), dtype="<i2").astype(np.float32) / 32768.0
model = load_silero_vad(onnx=True)
probs = []
for i in range(0, len(pcm) - 255, 256):
    probs.append(float(model(torch.from_numpy(pcm[i : i + 256]), 8000)))
(root / "silero_ref.json").write_text(json.dumps({"window": 256, "probs": probs}))
print(len(probs), "windows")
