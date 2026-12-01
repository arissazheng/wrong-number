"""The call: one visitor's journey from lifting the handset to hanging up.

The phone, TV and knob are I/O only. Everything here is driven by events they send.
A call is a single coroutine that reads like the script of the experience; hanging up
cancels it at whatever line it's on.
"""

import asyncio
import itertools
import json
import logging
import uuid

from fastapi import WebSocket

from . import config, pipeline, store

log = logging.getLogger("wrong-number")


class Hub:
    """Holds the connected devices and the current call."""

    def __init__(self, db):
        self.db = db
        self.phone: WebSocket | None = None
        self.tvs: set[WebSocket] = set()
        self.knob: int = config.DEFAULT_KNOB
        self.scene: dict = {"type": "scene", "scene": "idle", "data": {}}
        self.call: Call | None = None
        self.call_task: asyncio.Task | None = None
        self.background: set[asyncio.Task] = set()

    def spawn(self, coro) -> None:
        """Run work that must outlive the call (e.g. transcription after hang-up)."""
        task = asyncio.create_task(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    # ---- outputs -------------------------------------------------------
    async def send_phone(self, msg: dict) -> None:
        if self.phone is not None:
            try:
                await self.phone.send_json(msg)
            except Exception:
                log.warning("phone send failed: %s", msg.get("type"))

    async def _broadcast_tv(self, msg: dict) -> None:
        for ws in list(self.tvs):
            try:
                await ws.send_json(msg)
            except Exception:
                self.tvs.discard(ws)

    async def set_scene(self, scene: str, **data) -> None:
        self.scene = {"type": "scene", "scene": scene, "data": data}
        log.info("scene -> %s %s", scene, data or "")
        await self._broadcast_tv(self.scene)

    def knob_msg(self) -> dict:
        channel = config.KNOB_TO_CHANNEL.get(self.knob)
        return {
            "type": "knob",
            "position": self.knob,
            "channel": channel,
            "channel_info": config.CHANNELS.get(channel),
        }

    async def add_tv(self, ws: WebSocket) -> None:
        self.tvs.add(ws)
        await ws.send_json({"type": "hello", "channels": config.CHANNELS,
                            "knob_to_channel": config.KNOB_TO_CHANNEL})
        await ws.send_json(self.knob_msg())
        await ws.send_json(self.scene)

    # ---- inputs --------------------------------------------------------
    async def on_knob(self, position: int) -> None:
        if position not in config.KNOB_POSITIONS:
            return
        self.knob = position
        log.info("knob -> %s (channel %s)", position, config.KNOB_TO_CHANNEL.get(position))
        await self._broadcast_tv(self.knob_msg())
        if self.call:
            self.call.events.put_nowait({"type": "knob", "position": position})

    async def on_phone_event(self, evt: dict) -> None:
        kind = evt.get("type")
        if kind == "offhook":
            await self.start_call()
        elif kind == "onhook":
            await self.end_call()
        elif self.call:
            self.call.events.put_nowait(evt)

    async def start_call(self) -> None:
        await self.end_call()
        self.call = Call(self)
        self.call_task = asyncio.create_task(self._run(self.call))

    async def _run(self, call: "Call") -> None:
        try:
            await call.run()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("call crashed")
            await self.send_phone({"type": "stop_audio"})
        finally:
            call.cleanup()

    async def end_call(self) -> None:
        if self.call_task and not self.call_task.done():
            self.call_task.cancel()
            try:
                await self.call_task
            except asyncio.CancelledError:
                pass
        if self.call:
            await self.send_phone({"type": "stop_audio"})
            await self.send_phone({"type": "record_stop"})
            await self.set_scene("idle")
        self.call = None
        self.call_task = None


class Call:
    _play_ids = itertools.count(1)

    def __init__(self, hub: Hub):
        self.hub = hub
        self.events: asyncio.Queue[dict] = asyncio.Queue()
        self.story_id: str | None = None
        self.consented = False

    # ---- helpers -------------------------------------------------------
    async def next_event(self, types: set[str], timeout: float | None) -> dict | None:
        """Wait for the next event of one of `types`; others are dropped. None on timeout."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout
        while True:
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                return None
            try:
                evt = await asyncio.wait_for(self.events.get(), remaining)
            except TimeoutError:
                return None
            if evt.get("type") in types:
                return evt

    async def play(self, sound: str, **kwargs) -> dict | None:
        """Play one of the bundled sounds (brain/sounds/<sound>.wav) in the handset."""
        return await self.play_url(f"/sounds/{sound}.wav", **kwargs)

    async def play_url(self, url: str, *, loop: bool = False,
                       interrupt_on: set[str] = frozenset()) -> dict | None:
        """Play audio in the handset. Waits until it finishes unless `loop`.
        Returns the interrupting event if one of `interrupt_on` arrived first."""
        play_id = f"p{next(self._play_ids)}"
        await self.hub.send_phone({"type": "play", "id": play_id, "url": url, "loop": loop})
        if loop:
            return None
        while True:
            evt = await self.next_event({"play_done"} | set(interrupt_on), timeout=120)
            if evt is None:
                return None
            if evt["type"] == "play_done":
                if evt.get("id") == play_id:
                    return None
                continue  # stale play_done from an earlier sound
            await self.hub.send_phone({"type": "stop_audio"})
            return evt

    async def collect_number(self) -> str | None:
        """Dial tone until the first digit, then gather digits until the number is complete."""
        await self.play("dial_tone", loop=True)
        await self.hub.set_scene("dial_tone")
        first = await self.next_event({"digit"}, config.DIAL_TONE_TIMEOUT_S)
        await self.hub.send_phone({"type": "stop_audio"})
        if first is None:
            return None
        digits = str(first["d"])
        await self.hub.set_scene("dialing", digits=digits)
        while len(digits) < config.NUMBER_LENGTH:
            evt = await self.next_event({"digit"}, config.INTERDIGIT_TIMEOUT_S)
            if evt is None:
                if len(digits) >= config.MIN_DIGITS:
                    break
                continue  # keep waiting; too few digits to count as a number
            digits += str(evt["d"])
            await self.hub.set_scene("dialing", digits=digits)
        return digits

    async def off_hook_forever(self) -> None:
        """Visitor left the handset off the hook: howl until they hang up."""
        await self.hub.set_scene("off_hook")
        await self.play("howler", loop=True)
        await asyncio.Event().wait()  # until cancelled by onhook

    # ---- the script ----------------------------------------------------
    async def run(self) -> None:
        number = await self.collect_number()
        if number is None:
            return await self.off_hook_forever()
        log.info("dialed %s", number)

        await self.hub.set_scene("ringing", digits=number)
        await self.play("ringback")
        await self.play("pickup")

        await self.hub.set_scene("greeting")
        await self.play("greeting")
        await self.play("prompt")
        await self.play("beep")

        # Record.
        self.story_id = uuid.uuid4().hex[:12]
        store.create_story(self.hub.db, self.story_id, number, is_seed=config.SEED_MODE)
        await self.hub.set_scene("listening")
        await self.hub.send_phone({
            "type": "record_start",
            "id": self.story_id,
            "max_s": config.RECORD_MAX_S,
            "silence_stop_s": config.RECORD_SILENCE_STOP_S,
        })
        done = await self.next_event({"recording_done"}, config.RECORD_MAX_S + 20)
        story = store.get_story(self.hub.db, self.story_id)
        if done is None or story is None or not story["audio_path"]:
            log.warning("no recording arrived for %s", self.story_id)
            await self.play("goodbye")
            return await self.off_hook_forever()

        # Consent. Digits during the prompt count (barge-in).
        await self.hub.set_scene("consent")
        evt = await self.play("consent", interrupt_on={"digit"})
        while evt is None or evt.get("d") not in (1, 2):
            evt = await self.next_event({"digit"}, config.CONSENT_TIMEOUT_S)
            if evt is None:
                break
        consent = "public" if evt and evt.get("d") == 1 else "private"
        store.set_consent(self.hub.db, self.story_id, consent)
        if config.SEED_MODE and consent == "public":
            store.set_status(self.hub.db, self.story_id, "approved")
        self.consented = True
        log.info("story %s saved as %s%s", self.story_id, consent, " (seed)" if config.SEED_MODE else "")

        # Only after consent does the audio leave this machine for transcription.
        # It runs in the background so hanging up doesn't stop it.
        self.hub.spawn(pipeline.process_story(self.hub.db, self.story_id))

        # TODO(milestone 4): Claude analyze + match Channels 2 and 3 in parallel here.
        await self.hub.set_scene("thinking")
        await self.play("thanks")

        # Channel 1 for every channel until matching exists.
        # TODO(milestone 4): play the matched stranger for the knob's channel; switch on knob turns.
        channel = config.KNOB_TO_CHANNEL.get(self.hub.knob)
        stranger = store.random_playable(self.hub.db, exclude=self.story_id)
        if stranger is None:
            await self.hub.set_scene("playback", channel=channel, empty=True)
            await self.play("quiet_line")
        else:
            log.info("playing stranger %s on channel %s", stranger["id"], channel)
            await self.hub.set_scene("playback", channel=channel, story={
                "id": stranger["id"],
                "words": json.loads(stranger["words_json"] or "[]"),
                "duration_s": stranger["duration_s"],
            })
            await self.play_url(f"/recordings/{stranger['id']}.wav")

        await self.hub.set_scene("connection", channel=channel, placeholder=True,
                                 delete_code=store.get_story(self.hub.db, self.story_id)["delete_code"])
        await self.play("goodbye")
        await asyncio.sleep(20)
        await self.off_hook_forever()

    def cleanup(self) -> None:
        """Runs however the call ends. A story without consent is deleted."""
        if self.story_id and not self.consented:
            store.discard_story(self.hub.db, self.story_id)
            log.info("discarded unconsented story %s", self.story_id)
