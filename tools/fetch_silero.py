"""Download the Silero VAD model into a directory (default /models), sha256 checked. Same file as scripts/fetch_models.sh."""

import hashlib
import sys
import urllib.request
from pathlib import Path

URL = "https://raw.githubusercontent.com/snakers4/silero-vad/v5.1.2/src/silero_vad/data/silero_vad.onnx"
SHA256 = "2623a2953f6ff3d2c1e61740c6cdb7168133479b267dfef114a4a3cc5bdd788f"

out = Path(sys.argv[1] if len(sys.argv) > 1 else "/models") / "silero_vad.onnx"
if not out.exists():
    data = urllib.request.urlopen(URL, timeout=60).read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        sys.exit("silero_vad.onnx: sha256 mismatch")
    tmp = out.with_suffix(".tmp")  # a torn write must not leave a file the exists() check trusts
    tmp.write_bytes(data)
    tmp.replace(out)
print(f"{out} ok")
