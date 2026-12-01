"""The call: one visitor's journey from lifting the handset to hanging up.

The phone, TV and knob are I/O only. Everything here is driven by events they send.
A call is a single coroutine that reads like the script of the experience; hanging up
cancels it at whatever line it's on.
"""

import asyncio
import itertools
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

    def spawn(self, coro) -> asyncio.Task:
        """Run work that must outlive the call (e.g. transcription after hang-up)."""
        task = asyncio.create_task(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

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
        """The channel the TV should show. With the dial, it's whatever this call dialed."""
        if config.CHANNEL_SELECT == "dial":
            position, channel = None, (self.call.channel if self.call else None)
        else:
            position, channel = self.knob, config.KNOB_TO_CHANNEL.get(self.knob)
        return {
            "type": "knob",
            "position": position,
            "channel": channel,
            "channel_info": config.CHANNELS.get(channel),
        }

    async def broadcast_channel(self) -> None:
        await self._broadcast_tv(self.knob_msg())

    async def add_tv(self, ws: WebSocket) -> None:
        self.tvs.add(ws)
        await ws.send_json({"type": "hello", "channels": config.CHANNELS,
                            "knob_to_channel": config.KNOB_TO_CHANNEL,
                            "channel_select": config.CHANNEL_SELECT})
        await ws.send_json(self.knob_msg())
        await ws.send_json(self.scene)

    # ---- inputs --------------------------------------------------------
    async def on_knob(self, position: int) -> None:
        if position not in config.KNOB_POSITIONS:
            return
        if config.CHANNEL_SELECT != "knob":
            self.knob = position  # remembered, but channels come from the rotary dial for now
            return
        changed = config.KNOB_TO_CHANNEL.get(self.knob) != config.KNOB_TO_CHANNEL.get(position)
        self.knob = position
        log.info("knob -> %s (channel %s)", position, config.KNOB_TO_CHANNEL.get(position))
        await self._broadcast_tv(self.knob_msg())
        if self.call and changed:  # only a change of station matters to the call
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
        had_call = self.call is not None
        self.call = None
        self.call_task = None
        if had_call:
            await self.send_phone({"type": "stop_audio"})
            await self.send_phone({"type": "record_stop"})
            await self.set_scene("idle")
            await self.broadcast_channel()


class Call:
    _play_ids = itertools.count(1)

    def __init__(self, hub: Hub):
        self.hub = hub
        self.events: asyncio.Queue[dict] = asyncio.Queue()
        self.story_id: str | None = None
        self.consented = False
        self.channel: int | None = None  # dialed channel (CHANNEL_SELECT == "dial")

    def current_channel(self) -> int | None:
        """The channel to play: dialed on the phone, or tuned on the TV knob (None = static)."""
        if config.CHANNEL_SELECT == "dial":
            return self.channel
        return config.KNOB_TO_CHANNEL.get(self.hub.knob)

    async def set_channel(self, channel: int) -> None:
        self.channel = channel
        log.info("channel -> %s (dialed)", channel)
        await self.hub.broadcast_channel()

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

    async def play_url(self, url: str, *, loop: bool = False, interrupt_on: set[str] = frozenset(),
                       interrupt_if=lambda evt: True) -> dict | None:
        """Play audio in the handset. Waits until it finishes unless `loop`.
        Returns the interrupting event if one of `interrupt_on` (that passes `interrupt_if`) arrived first."""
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
            if not interrupt_if(evt):
                continue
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
        self.consented = True
        log.info("story %s saved as %s%s", self.story_id, consent, " (seed)" if config.SEED_MODE else "")

        # Only after consent does the audio leave this machine. Transcribe, analyze, and match
        # every channel at once; it's spawned so it still finishes (and saves) if they hang up.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + config.MATCH_TIMEOUT_S
        prep = self.hub.spawn(pipeline.prepare_matches(self.hub.db, self.story_id))
        await self.hub.set_scene("thinking")
        await self.play("thanks")
        if config.CHANNEL_SELECT == "dial":
            await self.choose_channel()  # Claude keeps matching while they decide
        if not prep.done():
            await self.play("line_static", loop=True)  # the line stays open while Claude listens
        try:
            results = await asyncio.wait_for(asyncio.shield(prep), max(0.5, deadline - loop.time()))
        except (TimeoutError, Exception) as err:
            log.warning("matching didn't finish in time (%r); playing a random stranger", err)
            stranger = store.random_playable(self.hub.db, exclude=self.story_id)
            results = {ch: pipeline._channel1({"id": stranger["id"], "card": None}) | {"fallback": True}
                       for ch in (1, 2, 3)} if stranger else {}
        await self.hub.send_phone({"type": "stop_audio"})

        if not results:
            await self.hub.set_scene("playback", channel=self.current_channel(), empty=True)
            await self.play("quiet_line")
            await self.goodbye(None, None)
            return

        channel = await self.playback(results)
        await self.goodbye(channel, results.get(channel))

    async def choose_channel(self) -> None:
        """Dial mode: the phone says three lines are open and which number reaches each one."""
        valid = lambda evt: evt.get("d") in config.CHANNELS  # noqa: E731
        # Audio only: the TV stays on the "thinking" static while the phone lists the open lines.
        evt = await self.play("choose_channel", interrupt_on={"digit"}, interrupt_if=valid)
        deadline = asyncio.get_running_loop().time() + config.CHANNEL_CHOICE_TIMEOUT_S
        while evt is None or not valid(evt):
            remaining = deadline - asyncio.get_running_loop().time()
            evt = await self.next_event({"digit"}, remaining) if remaining > 0 else None
            if evt is None:
                break
        await self.set_channel(evt["d"] if evt else config.DEFAULT_CHANNEL)

    async def playback(self, results: dict[int, dict]) -> int:
        """Play the stranger for the current channel. Changing channel (dialing 1-3 on the phone,
        or turning the TV knob) switches strangers instantly, since they're all ready; with the
        knob, landing between stations plays line static. Returns the channel the visitor ended on."""
        last_channel = self.current_channel() or config.DEFAULT_CHANNEL
        while True:
            channel = self.current_channel()
            if channel is None:
                # Between stations: static until they tune back in (or give up).
                await self.hub.set_scene("playback", channel=None, static=True)
                await self.play("line_static", loop=True)
                evt = await self.next_event({"knob"}, config.STATIC_GIVE_UP_S)
                await self.hub.send_phone({"type": "stop_audio"})
                if evt is None:
                    return last_channel
                continue

            last_channel = channel
            r = results[channel]
            log.info("playing %s on channel %s%s", r["story_id"], channel, " (fallback)" if r.get("fallback") else "")
            await self.hub.set_scene("playback", channel=channel,
                                     story=pipeline.story_payload(self.hub.db, r["story_id"]),
                                     caller_fragment=r.get("caller_fragment") or "")
            if config.CHANNEL_SELECT == "dial":
                evt = await self.play_url(
                    f"/recordings/{r['story_id']}.wav", interrupt_on={"digit"},
                    interrupt_if=lambda e, ch=channel: e.get("d") in config.CHANNELS and e["d"] != ch)
                if evt is not None:
                    await self.set_channel(evt["d"])
            else:
                evt = await self.play_url(f"/recordings/{r['story_id']}.wav", interrupt_on={"knob"})
            if evt is None:
                return channel  # the story played to the end
            # Channel changed: loop round and play the new channel's stranger.

    async def goodbye(self, channel: int | None, result: dict | None) -> None:
        story = store.get_story(self.hub.db, self.story_id)
        number = None
        if result:
            number = store.add_connection(self.hub.db, self.story_id, result["story_id"], channel,
                                          result.get("why"), result.get("connection"))
        await self.hub.set_scene(
            "connection",
            channel=channel,
            number=number,
            text=(result or {}).get("connection"),
            caller_fragment=(result or {}).get("caller_fragment") or "",
            stranger_fragment=(result or {}).get("stranger_fragment") or "",
            delete_code=story["delete_code"],
        )
        await self.play("goodbye")
        await asyncio.sleep(30)
        await self.off_hook_forever()

    def cleanup(self) -> None:
        """Runs however the call ends. A story without consent is deleted."""
        if self.story_id and not self.consented:
            store.discard_story(self.hub.db, self.story_id)
            log.info("discarded unconsented story %s", self.story_id)
