import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
AUDIO_DIR = DATA_DIR / "audio"
DB_PATH = DATA_DIR / "wrong-number.db"
SOUNDS_DIR = Path(__file__).resolve().parent / "sounds"
STATIC_DIR = Path(__file__).resolve().parent / "static"

load_dotenv(ROOT / ".env")

# Seed mode: stories recorded through the phone go straight into the archive as
# approved, shared seed stories. Use it to record friends before the exhibit.
#   SEED_MODE=1 uv run uvicorn brain.server:app ...
SEED_MODE = os.environ.get("SEED_MODE", "") not in ("", "0", "false")

# The number on the sign by the phone. Any number connects; this is just what we print.
LISTED_NUMBER = "555-0142"

# Dialing
NUMBER_LENGTH = 7          # a number is complete after this many digits...
INTERDIGIT_TIMEOUT_S = 4.0  # ...or after this long with no new digit
MIN_DIGITS = 3              # (but only once at least this many were dialed)
DIAL_TONE_TIMEOUT_S = 30.0  # off-hook with no dialing -> howler

# Recording
RECORD_MAX_S = 75
RECORD_SILENCE_STOP_S = 4
CONSENT_TIMEOUT_S = 20.0    # no answer to consent -> keep private (the safe default)

# Matching. Starts at consent; the "thanks" line plays meanwhile. Past this, play a random stranger.
MATCH_TIMEOUT_S = 30.0
STATIC_GIVE_UP_S = 20.0     # knob left between stations this long during playback -> end the call

# How the visitor picks a channel:
#   "dial": after consent the phone asks them to dial 1, 2 or 3; dialing again during playback switches (MVP)
#   "knob": the TV's channel knob (once the hardware is wired)
CHANNEL_SELECT = os.environ.get("CHANNEL_SELECT", "dial")
DEFAULT_CHANNEL = 2            # if they don't dial a channel in time
CHANNEL_CHOICE_TIMEOUT_S = 12.0

# TV knob. Physical positions are labeled like a VHF tuner, 2-13.
KNOB_POSITIONS = list(range(2, 14))
KNOB_TO_CHANNEL = {2: 1, 4: 2, 6: 3}   # every other position is static
DEFAULT_KNOB = 4                       # used until the TV agent reports a position

CHANNELS = {
    1: {"name": "A Stranger", "tagline": "Connection through listening."},
    2: {"name": "Someone Like You", "tagline": "Connection through similarity."},
    3: {"name": "The Other Side", "tagline": "Connection through difference."},
}
