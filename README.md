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

**Picking a channel.** By default (`CHANNEL_SELECT=dial`, the MVP), the phone lists three open lines after the caller shares their story: dial 1, 2 or 3, and dial again during playback to switch. Once the TV knob is wired, run with `CHANNEL_SELECT=knob` to switch channels with the knob instead.

Simulator keys: `space` lift/hang up · `0`–`9` dial · `[` `]` turn the TV knob · `enter` done talking. The simulator needs microphone permission to record; without it, it uploads a second of silence so the flow still runs.

## Keys

Put API keys in `.env` (ignored by git):

```
DEEPGRAM_API_KEY=...
ANTHROPIC_API_KEY=...
```

Without an Anthropic key, calls still work: every channel plays a random stranger.

Recordings are only sent for transcription **after** the caller consents.

## Seed stories

Two ways to fill the archive before the exhibit (only with people's consent for strangers to hear them):

```bash
uv run python scripts/ingest_seed.py seed/      # import a folder of audio files (seed/ is ignored by git)
SEED_MODE=1 uv run uvicorn brain.server:app --port 8000   # stories recorded through the phone/sim are auto-approved
uv run python scripts/ingest_seed.py --retry    # re-transcribe anything that failed
```

Strangers only ever hear stories that are shared, approved and transcribed. New visitor stories stay `pending` until approved (the admin page comes later).

## Tuning Claude's matches

The prompts are in `brain/prompts/` (`analyze.md`, `match.md`). To see how they do against the archive:

```bash
uv run python scripts/review_matches.py --limit 5   # writes data/reviews/review-<time>.md
```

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

No server needed for this one: it runs a call in-process with Claude stubbed, in both modes (dialing lines, and turning the knob between channels and static):

```bash
uv run python tests/test_playback.py
```

## Layout

| Path | What |
|---|---|
| `brain/server.py` | HTTP + WebSocket endpoints for the phone, TV and knob |
| `brain/session.py` | The call, as one script: dial tone → dialing → ringing → greeting → record → consent → (match) → playback |
| `brain/stt.py` | Transcription (Deepgram) with word timings |
| `brain/claude.py`, `brain/prompts/` | Claude: analyze a story (themes, quotes, safety), match it per channel, write the connection |
| `brain/pipeline.py` | After consent: transcribe, then analyze + match channels 2 and 3 in parallel; channel 1 is random |
| `brain/audio.py` | Converts every recording to 16 kHz mono WAV (needs `ffmpeg`) |
| `brain/store.py` | SQLite (`data/wrong-number.db`) and recordings (`data/audio/`) |
| `brain/config.py` | Number length, timeouts, knob-position → channel map |
| `brain/static/sim/` | Browser simulator: speaks the same protocol as the Pi agents |
| `brain/static/tv/` | The 720×480 CRT page |
