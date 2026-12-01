"""Wrong Number brain: one server the phone, TV and knob all talk to.

    uv run uvicorn brain.server:app --host 0.0.0.0 --port 8000

Then open http://localhost:8000/sim (phone + knob simulator) and /tv (the CRT page).
"""

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import audio, config, store
from .session import Hub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("wrong-number")

hub: Hub


@asynccontextmanager
async def lifespan(app: FastAPI):
    global hub
    hub = Hub(store.connect())
    yield
    await hub.end_call()


app = FastAPI(title="Wrong Number", lifespan=lifespan)


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Make browsers (including the TV Pi's kiosk) re-check the sim/TV pages so updates show up."""
    response = await call_next(request)
    if request.url.path.startswith(("/sim", "/tv")):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def root():
    return RedirectResponse("/sim/")


@app.get("/health")
def health():
    return {"ok": True, "phone": hub.phone is not None, "tvs": len(hub.tvs), "knob": hub.knob,
            "in_call": hub.call is not None, "scene": hub.scene["scene"]}


# ---- phone -------------------------------------------------------------
@app.websocket("/ws/phone")
async def ws_phone(ws: WebSocket):
    await ws.accept()
    if hub.phone is not None:
        log.warning("a second phone connected; replacing the first")
        await hub.end_call()
    hub.phone = ws
    log.info("phone connected")
    try:
        while True:
            evt = await ws.receive_json()
            if evt.get("type") != "pulse":
                log.info("phone: %s", evt)
            await hub.on_phone_event(evt)
    except WebSocketDisconnect:
        pass
    finally:
        if hub.phone is ws:
            hub.phone = None
            log.info("phone disconnected")
            await hub.end_call()


ALLOWED_AUDIO = {".wav", ".webm", ".ogg", ".mp3", ".m4a"}


@app.post("/audio/{story_id}")
async def upload_audio(story_id: str, file: UploadFile, duration_s: float | None = None):
    """The phone uploads its recording here, then sends `recording_done`."""
    if not re.fullmatch(r"[0-9a-f]{12}", story_id):
        raise HTTPException(400, "bad id")
    if not hub.call or hub.call.story_id != story_id:
        raise HTTPException(409, "not recording this story")
    ext = Path(file.filename or "").suffix.lower() or ".wav"
    if ext not in ALLOWED_AUDIO:
        raise HTTPException(400, "unsupported audio type")
    raw = config.AUDIO_DIR / f"{story_id}.upload{ext}"
    raw.write_bytes(await file.read())
    try:
        wav = await asyncio.to_thread(audio.to_wav, raw)
    except Exception as err:
        raw.unlink(missing_ok=True)
        log.error("could not convert recording %s: %s", story_id, err)
        raise HTTPException(422, "could not read audio")
    wav = wav.rename(config.AUDIO_DIR / f"{story_id}.wav")
    seconds = audio.duration_s(wav)
    store.set_audio(hub.db, story_id, str(wav.relative_to(config.ROOT)), seconds)
    log.info("saved recording %s (%.1fs)", wav.name, seconds)
    return {"ok": True}


@app.get("/recordings/{story_id}.wav")
async def recording(story_id: str):  # async: the SQLite connection lives on the event-loop thread
    """A stranger's story, for the phone to play. Only shared + approved stories are served."""
    if not re.fullmatch(r"[0-9a-f]{12}", story_id) or not store.is_playable(hub.db, story_id):
        raise HTTPException(404)
    return FileResponse(config.AUDIO_DIR / f"{story_id}.wav", media_type="audio/wav")


# ---- TV ----------------------------------------------------------------
@app.websocket("/ws/tv")
async def ws_tv(ws: WebSocket):
    await ws.accept()
    await hub.add_tv(ws)
    try:
        while True:
            await ws.receive_text()  # TV page doesn't send anything yet
    except WebSocketDisconnect:
        hub.tvs.discard(ws)


@app.websocket("/ws/tv-knob")
async def ws_tv_knob(ws: WebSocket):
    """The TV Pi's knob agent (or the simulator) reports the channel knob position."""
    await ws.accept()
    log.info("knob connected")
    try:
        while True:
            evt = await ws.receive_json()
            if evt.get("type") == "knob":
                await hub.on_knob(int(evt["position"]))
    except WebSocketDisconnect:
        log.info("knob disconnected")


# ---- static ------------------------------------------------------------
app.mount("/sounds", StaticFiles(directory=config.SOUNDS_DIR), name="sounds")
app.mount("/sim", StaticFiles(directory=config.STATIC_DIR / "sim", html=True), name="sim")
app.mount("/tv", StaticFiles(directory=config.STATIC_DIR / "tv", html=True), name="tv")
