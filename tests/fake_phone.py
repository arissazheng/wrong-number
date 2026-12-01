"""Drive a whole call against a running brain with no audio: a fast smoke test.

    uv run python tests/fake_phone.py            # brain must be running on :8000
    uv run python tests/fake_phone.py 1 --audio=story.wav   # tell a real (16 kHz mono WAV) story
"""

import asyncio
import io
import json
import sys
import time
import urllib.request
import uuid
import wave

import websockets

BASE = "localhost:8000"


def silent_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    return buf.getvalue()


def upload(story_id: str, audio: bytes | None = None) -> None:
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{story_id}.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + (audio or silent_wav()) + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"http://{BASE}/audio/{story_id}?duration_s=1.0", data=body, method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    urllib.request.urlopen(req).read()


async def main(consent_digit: int, hang_up_early: bool, audio: bytes | None = None) -> None:
    seen = []
    async with websockets.connect(f"ws://{BASE}/ws/phone") as ws, \
               websockets.connect(f"ws://{BASE}/ws/tv") as tv:
        async def send(m):
            await ws.send(json.dumps(m))

        await send({"type": "offhook"})
        story_id = None
        dialed = False
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 45))
            seen.append(msg.get("url", msg["type"]))
            if msg.get("url", "").startswith("/recordings/"):
                seen[-1] = f"{msg['url']} (+{time.monotonic() - consent_at:.1f}s after consent)"
            if msg["type"] == "play" and msg["url"].endswith("dial_tone.wav") and not dialed:
                dialed = True
                for d in "5550142":
                    await send({"type": "digit", "d": int(d)})
            elif msg["type"] == "play" and not msg.get("loop"):
                await send({"type": "play_done", "id": msg["id"]})
                if msg["url"].endswith("consent.wav"):
                    await send({"type": "digit", "d": consent_digit})
                    consent_at = time.monotonic()
                if msg["url"].endswith("goodbye.wav") and story_id:
                    break
            elif msg["type"] == "record_start":
                story_id = msg["id"]
                if hang_up_early:
                    break
                upload(story_id, audio)
                await send({"type": "recording_done", "id": story_id, "duration_s": 1.0})
        await send({"type": "onhook"})
        await asyncio.sleep(0.3)
    print(" → ".join(s.split("/")[-1].replace(".wav", "") for s in seen))
    print("story", story_id)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    audio_arg = next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--audio=")), None)
    asyncio.run(main(consent_digit=int(args[0]) if args else 1,
                     hang_up_early="--hangup" in sys.argv,
                     audio=open(audio_arg, "rb").read() if audio_arg else None))
