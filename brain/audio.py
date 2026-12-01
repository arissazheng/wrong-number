"""Audio file handling: everything is normalized to 16 kHz mono WAV, which the Pi
can play with plain `aplay` and which transcribes well."""

import shutil
import subprocess
import wave
from pathlib import Path


def to_wav(src: Path) -> Path:
    """Convert any recording to 16 kHz mono WAV next to it. Removes the original."""
    if src.suffix.lower() == ".wav" and _is_target_format(src):
        return src
    if not shutil.which("ffmpeg"):
        raise RuntimeError("ffmpeg is required to convert recordings (brew install ffmpeg)")
    dst = src.with_suffix(".tmp.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000", "-sample_fmt", "s16", str(dst)],
        check=True,
    )
    final = src.with_suffix(".wav")
    src.unlink(missing_ok=True)
    dst.replace(final)
    return final


def duration_s(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def _is_target_format(path: Path) -> bool:
    try:
        with wave.open(str(path)) as w:
            return w.getnchannels() == 1 and w.getframerate() == 16000 and w.getsampwidth() == 2
    except wave.Error:
        return False
