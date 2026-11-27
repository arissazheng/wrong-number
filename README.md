# Wrong Number

A rotary telephone that connects you to a stranger you never knew you needed to hear from. See [SCOPE.md](SCOPE.md) for the full plan.

## Run it

```bash
uv sync
uv run uvicorn brain.server:app --host 0.0.0.0 --port 8000 --reload
```

- **http://localhost:8000/sim/**: phone + TV knob simulator (with the TV embedded)
- **http://localhost:8000/tv/**: the TV page by itself (what the CRT's Pi shows in kiosk mode)
- **http://localhost:8000/health**: what's connected and the current scene

Simulator keys: `space` lift/hang up · `0`–`9` dial · `[` `]` turn the TV knob · `enter` done talking. The simulator needs microphone permission to record; without it, it uploads a second of silence so the flow still runs.

## Regenerate sounds

```bash
uv run python scripts/make_sounds.py
```

Phone tones are synthesized. Voice lines are placeholders from macOS `say` until real TTS is wired up.

## Smoke test

With the server running, this drives a whole call with no audio:

```bash
uv run python tests/fake_phone.py        # consent: share
uv run python tests/fake_phone.py 2      # consent: keep private
uv run python tests/fake_phone.py 1 --hangup   # hang up mid-recording: story is discarded
```

## Layout

| Path | What |
|---|---|
| `brain/server.py` | HTTP + WebSocket endpoints for the phone, TV and knob |
| `brain/session.py` | The call, as one script: dial tone → dialing → ringing → greeting → record → consent → (match) → playback |
| `brain/store.py` | SQLite (`data/wrong-number.db`) and recordings (`data/audio/`) |
| `brain/config.py` | Number length, timeouts, knob-position → channel map |
| `brain/static/sim/` | Browser simulator: speaks the same protocol as the Pi agents |
| `brain/static/tv/` | The 720×480 CRT page |
