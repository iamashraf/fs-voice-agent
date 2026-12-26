"""Make pause test WAVs: split a caller WAV at its longest quiet gap near the middle, insert silence.

    uv run python tools/make_pause_wavs.py IN_DIR OUT_DIR [name ...]

Writes OUT_DIR/<name>_p<N>.wav for N in 350, 500, 700 ms. Names default to q1 q2 q6 s4.
"""

import sys
import wave
from pathlib import Path

import numpy as np

PAUSES_MS = (350, 500, 700)
NAMES = ("q1", "q2", "q6", "s4")
FRAME_MS = 20
QUIET = 0.1  # a frame is quiet below this share of the loud (90th percentile) frame level


def split_point(x: np.ndarray, rate: int) -> int:
    """Sample index at the centre of the longest quiet run in the middle half, else the middle."""
    n = rate * FRAME_MS // 1000
    frames = len(x) // n
    if frames == 0:
        return len(x) // 2
    rms = np.sqrt((x[: frames * n].astype(np.float64).reshape(frames, n) ** 2).mean(axis=1))
    quiet = rms < QUIET * np.percentile(rms, 90)
    best: tuple[int, int] | None = None  # (start, end) in frames
    start = None
    for i in range(frames + 1):
        if i < frames and quiet[i]:
            start = i if start is None else start
        elif start is not None:
            centre = (start + i) // 2
            if frames // 4 <= centre <= 3 * frames // 4 and (best is None or i - start > best[1] - best[0]):
                best = (start, i)
            start = None
    return len(x) // 2 if best is None else (best[0] + best[1]) // 2 * n


def insert_pause(path: Path, out: Path, pause_ms: int) -> None:
    with wave.open(str(path)) as w:
        params, raw = w.getparams(), w.readframes(w.getnframes())
    if params.nchannels != 1 or params.sampwidth != 2:
        raise SystemExit(f"{path}: need mono 16-bit")
    x = np.frombuffer(raw, dtype="<i2")
    at = split_point(x, params.framerate)
    gap = np.zeros(params.framerate * pause_ms // 1000, dtype="<i2")
    with wave.open(str(out), "wb") as w:
        w.setparams(params)
        w.writeframes(np.concatenate([x[:at], gap, x[at:]]).tobytes())


def main(argv: list[str]) -> None:
    if len(argv) < 2:
        raise SystemExit(__doc__)
    src, dst = Path(argv[0]), Path(argv[1])
    dst.mkdir(parents=True, exist_ok=True)
    for name in argv[2:] or NAMES:
        for ms in PAUSES_MS:
            insert_pause(src / f"{name}.wav", dst / f"{name}_p{ms}.wav", ms)


if __name__ == "__main__":
    main(sys.argv[1:])
