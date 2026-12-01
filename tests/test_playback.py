"""In-process test of the call's playback, in both channel modes, with Claude stubbed out:
- dial: pick a channel on the rotary dial after consent, dial again to switch strangers
- knob: turn the TV knob between matched strangers and static between stations

    uv run python tests/test_playback.py
"""

import asyncio
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain import config, pipeline, store  # noqa: E402
from brain.session import Hub  # noqa: E402


class FakeWS:
    def __init__(self):
        self.out: asyncio.Queue = asyncio.Queue()

    async def send_json(self, msg):
        await self.out.put(msg)


def seed(db, sid, text):
    store.create_story(db, sid, f"seed:{sid}", is_seed=True)
    store.set_audio(db, sid, f"data/audio/{sid}.wav", 3.0)
    store.set_consent(db, sid, "public")
    store.set_status(db, sid, "approved")
    store.set_transcript(db, sid, text, [{"w": w, "start": i * 0.3, "end": i * 0.3 + 0.25}
                                          for i, w in enumerate(text.split())])


async def run(mode: str):
    config.CHANNEL_SELECT = mode
    tmp = Path(tempfile.mkdtemp())
    config.DB_PATH = tmp / "test.db"
    config.DATA_DIR = tmp
    config.AUDIO_DIR = tmp / "audio"
    db = store.connect()
    for sid, text in [("aaaaaaaaaaaa", "I left home"), ("bbbbbbbbbbbb", "I never left"), ("cccccccccccc", "my grandmother")]:
        seed(db, sid, text)

    async def fake_prepare(db, story_id):
        await asyncio.sleep(0.05)
        return {
            1: {"story_id": "cccccccccccc", "connection": None, "caller_fragment": "", "stranger_fragment": "", "why": None},
            2: {"story_id": "aaaaaaaaaaaa", "connection": "One left.\nOne also left.", "caller_fragment": "x",
                "stranger_fragment": "I left home", "why": "similar"},
            3: {"story_id": "bbbbbbbbbbbb", "connection": "One left.\nOne stayed.", "caller_fragment": "x",
                "stranger_fragment": "I never left", "why": "contrast"},
        }
    pipeline.prepare_matches = fake_prepare
    config.STATIC_GIVE_UP_S = 0.5

    hub = Hub(db)
    phone, tv = FakeWS(), FakeWS()
    hub.phone = phone
    hub.tvs.add(tv)
    hub.knob = 4  # channel 2

    played = []

    async def drive():
        """Act like the phone: finish every sound instantly; change channel during playback."""
        knob_script = [6, 5, 2]  # -> channel 3, -> static, -> channel 1
        # dial: on each stranger, dial these digits. Same channel or not 1-3 must be ignored.
        dial_script = [[3, 9, 1], [2]]  # on ch3: ignore 3 and 9, switch to 1; on ch1: switch to 2
        await hub.on_phone_event({"type": "offhook"})
        while True:
            msg = await asyncio.wait_for(phone.out.get(), 5)
            if msg["type"] != "play":
                continue
            url = msg["url"]
            played.append(url.split("/")[-1])
            if url.endswith("dial_tone.wav"):
                for d in "5550142":
                    await hub.on_phone_event({"type": "digit", "d": int(d)})
            elif url.endswith("beep.wav"):
                await hub.on_phone_event({"type": "play_done", "id": msg["id"]})
                rec = await asyncio.wait_for(phone.out.get(), 5)
                assert rec["type"] == "record_start", rec
                store.set_audio(db, rec["id"], f"data/audio/{rec['id']}.wav", 2.0)
                await hub.on_phone_event({"type": "recording_done", "id": rec["id"]})
            elif url.endswith("consent.wav"):
                await hub.on_phone_event({"type": "digit", "d": 1})
            elif url.endswith("choose_channel.wav"):
                await hub.on_phone_event({"type": "digit", "d": 7})  # not a channel: ignored
                await hub.on_phone_event({"type": "digit", "d": 3})
            elif mode == "dial" and url.startswith("/recordings/"):
                if dial_script:
                    for d in dial_script.pop(0):
                        await hub.on_phone_event({"type": "digit", "d": d})
                else:
                    await hub.on_phone_event({"type": "play_done", "id": msg["id"]})
            elif url.startswith("/recordings/") or (url.endswith("line_static.wav") and any(p.endswith(".wav") and len(p) == 16 for p in played)):
                if knob_script:
                    await hub.on_knob(knob_script.pop(0))
                else:
                    await hub.on_phone_event({"type": "play_done", "id": msg["id"]})
            elif url.endswith("goodbye.wav"):
                return
            else:
                await hub.on_phone_event({"type": "play_done", "id": msg["id"]})

    await drive()
    scenes = []
    while not tv.out.empty():
        m = tv.out.get_nowait()
        if m["type"] == "scene":
            scenes.append(m)
    conn = db.execute("SELECT * FROM connections").fetchall()
    await hub.end_call()

    is_stranger = lambda p: p.endswith(".wav") and len(p) == 16  # noqa: E731
    first = next(i for i, p in enumerate(played) if is_stranger(p))  # skip the static while Claude matches
    plays = [p for p in played[first:] if is_stranger(p) or p == "line_static.wav"]
    print(f"[{mode}] handset played:", " → ".join(plays))
    final = scenes[-1]
    if mode == "dial":
        assert "choose_channel.wav" in played
        # chose 3 -> dialed 1 -> dialed 2, which played to the end
        assert plays == ["bbbbbbbbbbbb.wav", "cccccccccccc.wav", "aaaaaaaaaaaa.wav"], plays
        expected_channel, expected_story = 2, "aaaaaaaaaaaa"
    else:
        assert "choose_channel.wav" not in played
        # ch2 -> ch3 -> between stations -> ch1
        assert plays == ["aaaaaaaaaaaa.wav", "bbbbbbbbbbbb.wav", "line_static.wav", "cccccccccccc.wav"], plays
        expected_channel, expected_story = 1, "cccccccccccc"
    assert final["scene"] == "connection" and final["data"]["channel"] == expected_channel, final
    assert len(conn) == 1 and conn[0]["story_b"] == expected_story and conn[0]["channel"] == expected_channel
    print(f"[{mode}] connection scene:", {k: final["data"][k] for k in ("channel", "number", "text")})


async def main():
    await run("dial")
    await run("knob")
    print("ok")


asyncio.run(main())
