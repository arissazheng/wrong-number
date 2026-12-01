"""Generate the phone-line sounds and placeholder voice lines.

Tones are synthesized (North American precise-tone plan). Voice lines use the
macOS `say` command as a placeholder until real TTS (Cartesia) is wired up.

    uv run python scripts/make_sounds.py
"""

import math
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

RATE = 16000
OUT = Path(__file__).resolve().parent.parent / "brain" / "sounds"

VOICE_LINES = {
    "greeting": "You've reached the wrong number. But perhaps there's someone you need to hear from.",
    "prompt": (
        "Tell me something you've never told anyone. A memory you can't forget, "
        "or something you wish you could say. Take your time. I'm listening."
    ),
    "consent": (
        "Thank you. Dial one to let a stranger hear this someday. "
        "Dial two to keep it just between us."
    ),
    "thanks": "Thank you. Someone has left a story for you, too.",
    "choose_channel": (
        "There are three lines open for you. "
        "Dial one for a stranger. "
        "Dial two for someone like you. "
        "Dial three for someone on the other side. "
        "You can dial again at any time to switch lines."
    ),
    "quiet_line": "The line is quiet tonight. No one else has left a story yet. But someone will hear yours.",
    "goodbye": "Thank you for calling. You can hang up now.",
}


def tone(freqs, seconds, volume=0.25):
    n = int(RATE * seconds)
    return [
        volume * sum(math.sin(2 * math.pi * f * i / RATE) for f in freqs) / len(freqs)
        for i in range(n)
    ]


def silence(seconds):
    return [0.0] * int(RATE * seconds)


def click(seconds=0.04, volume=0.5):
    n = int(RATE * seconds)
    return [volume * math.exp(-i / (RATE * 0.004)) * (1 if i % 7 < 3 else -1) for i in range(n)]


def write_wav(name, samples):
    path = OUT / f"{name}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", int(max(-1, min(1, s)) * 32767)) for s in samples))
    print("wrote", path.relative_to(OUT.parent.parent))


def make_voice(name, text):
    if not shutil.which("say"):
        print(f"skip {name}: `say` not available (macOS only)", file=sys.stderr)
        return
    with tempfile.TemporaryDirectory() as tmp:
        aiff = Path(tmp) / "v.aiff"
        subprocess.run(["say", "-r", "165", "-o", str(aiff), text], check=True)
        subprocess.run(
            ["afconvert", "-f", "WAVE", "-d", f"LEI16@{RATE}", "-c", "1", str(aiff), str(OUT / f"{name}.wav")],
            check=True,
        )
    print("wrote", f"brain/sounds/{name}.wav")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    # Dial tone: 350 + 440 Hz continuous. 4 s, looped by the player.
    write_wav("dial_tone", tone([350, 440], 4.0))
    # Ringback: 440 + 480 Hz, 2 s on / 4 s off. Three rings, ending on a ring.
    ring = tone([440, 480], 2.0)
    write_wav("ringback", ring + silence(4) + ring + silence(4) + ring + silence(1.0))
    # Off-hook howler (handset left off too long): 1400+2060+2450+2600 Hz, pulsed.
    howl = tone([1400, 2060, 2450, 2600], 0.1, 0.35) + silence(0.1)
    write_wav("howler", howl * 20)
    write_wav("pickup", click() + silence(0.25))
    write_wav("hangup", click() + silence(0.05) + click())
    write_wav("beep", tone([1000], 0.35, 0.3))
    # Line static (between TV stations): soft filtered noise with a little crackle. Looped.
    rng = random.Random(7)
    noise, prev = [], 0.0
    for i in range(RATE * 3):
        prev = 0.92 * prev + 0.08 * rng.uniform(-1, 1)
        crackle = rng.uniform(-0.6, 0.6) if rng.random() < 0.0015 else 0.0
        noise.append(0.9 * prev + crackle)
    write_wav("line_static", noise)
    for name, text in VOICE_LINES.items():
        make_voice(name, text)


if __name__ == "__main__":
    main()
