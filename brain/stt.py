"""Speech-to-text. Deepgram for now; returns the transcript plus word timings
(used to reveal words on the TV in sync with the voice)."""

import logging
import os
from pathlib import Path

import httpx

log = logging.getLogger("wrong-number")

DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
CONTENT_TYPES = {".wav": "audio/wav", ".webm": "audio/webm", ".ogg": "audio/ogg",
                 ".mp3": "audio/mpeg", ".m4a": "audio/mp4"}


class STTUnavailable(Exception):
    pass


async def transcribe(path: Path) -> dict:
    """Returns {"text": str, "words": [{"w": str, "start": float, "end": float}, ...]}."""
    key = os.environ.get("DEEPGRAM_API_KEY")
    if not key:
        raise STTUnavailable("DEEPGRAM_API_KEY is not set")
    async with httpx.AsyncClient(timeout=30) as client:
        res = await client.post(
            DEEPGRAM_URL,
            params={"model": "nova-3", "smart_format": "true"},
            headers={"Authorization": f"Token {key}",
                     "Content-Type": CONTENT_TYPES.get(path.suffix.lower(), "audio/wav")},
            content=path.read_bytes(),
        )
    res.raise_for_status()
    alt = res.json()["results"]["channels"][0]["alternatives"][0]
    return {
        "text": alt.get("transcript", "").strip(),
        "words": [{"w": w.get("punctuated_word", w["word"]), "start": w["start"], "end": w["end"]}
                  for w in alt.get("words", [])],
    }
