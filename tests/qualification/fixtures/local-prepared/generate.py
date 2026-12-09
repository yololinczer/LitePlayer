"""Reproducible owned, non-silent AAC fixtures. No provider or user media."""

from pathlib import Path
import hashlib
import math
import struct
import subprocess
import tempfile
import shutil


def generate():
    root = Path(__file__).resolve().parent
    rows = []
    for rate in (48000, 44100):
        for kind, seconds, seed in (("a", 1.2, 7), ("b", 0.4, 13), ("tiny", 0.005, 19)):
            count = round(rate * seconds)
            name = f"{kind}-{rate}.m4a"
            with tempfile.TemporaryDirectory(prefix="rcg01-encode-") as temp:
                raw = Path(temp) / "signal.f32"
                with raw.open("wb") as f:
                    for n in range(count):
                        t = n / rate
                        left = 0.08 * math.sin(2 * math.pi * (311 + seed) * t + 71 * t * t)
                        right = 0.06 * math.sin(2 * math.pi * (593 + seed) * t + 113 * t * t)
                        f.write(struct.pack("<ff", left, right))
                subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-f",
                        "f32le",
                        "-ar",
                        str(rate),
                        "-ac",
                        "2",
                        "-i",
                        str(raw),
                        "-c:a",
                        "aac",
                        "-profile:a",
                        "aac_low",
                        "-b:a",
                        "128k",
                        "-fflags",
                        "+bitexact",
                        "-flags:a",
                        "+bitexact",
                        "-map_metadata",
                        "-1",
                        "-movflags",
                        "+faststart",
                        "-y",
                        str(root / name),
                    ],
                    check=True,
                )
            rows.append(
                f"{name}\t{hashlib.sha256((root / name).read_bytes()).hexdigest()}\t{rate}\t{count}"
            )
    # Closed, valid container/layout with deliberately invalid AAC payload. The
    # actual decoder, not the inspector/capability, must reject this candidate.
    corrupt = bytearray((root / "b-48000.m4a").read_bytes())
    pos = 0
    while pos < len(corrupt):
        size = int.from_bytes(corrupt[pos : pos + 4], "big")
        if corrupt[pos + 4 : pos + 8] == b"mdat":
            corrupt[pos + 8 : pos + size] = b"\xff" * (size - 8)
            break
        pos += size
    else:
        raise AssertionError("mdat")
    (root / "corrupt-48000.m4a").write_bytes(corrupt)
    rows.append(f"corrupt-48000.m4a\t{hashlib.sha256(corrupt).hexdigest()}\t48000\t19200")
    # Existing owned synthetic corpus, copied unchanged. Avoid re-encoding hours
    # of silence merely to exercise a real inspection-certificate budget refusal.
    old = (
        root.parents[3] / "tests/artifacts/audio_engine_v3/ae3.0-r1/fixtures/silence441-96-7500.m4a"
    )
    shutil.copy2(old, root / "budget-44100.m4a")
    rows.append(
        f"budget-44100.m4a\t{hashlib.sha256(old.read_bytes()).hexdigest()}\t44100\t330750000"
    )
    (root / "manifest.tsv").write_text("\n".join(rows) + "\n")


if __name__ == "__main__":
    generate()
