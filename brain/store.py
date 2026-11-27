"""SQLite storage: stories and connections."""

import secrets
import sqlite3
import string
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS stories (
    id          TEXT PRIMARY KEY,
    created_at  TEXT NOT NULL,
    audio_path  TEXT,
    duration_s  REAL,
    transcript  TEXT,
    card_json   TEXT,
    consent     TEXT CHECK (consent IN ('public', 'private')),
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'approved', 'rejected', 'deleted')),
    delete_code TEXT UNIQUE,
    is_seed     INTEGER NOT NULL DEFAULT 0,
    dialed      TEXT
);

CREATE TABLE IF NOT EXISTS connections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    story_a     TEXT NOT NULL REFERENCES stories(id),
    story_b     TEXT NOT NULL REFERENCES stories(id),
    channel     INTEGER NOT NULL,
    rationale   TEXT,
    text        TEXT,
    created_at  TEXT NOT NULL
);
"""


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(config.DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    return db


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_delete_code() -> str:
    # No 0/O/1/I so it's easy to read off a receipt.
    alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "0O1I")
    return "WN-" + "".join(secrets.choice(alphabet) for _ in range(4))


def create_story(db, story_id: str, dialed: str) -> None:
    db.execute(
        "INSERT INTO stories (id, created_at, dialed, delete_code) VALUES (?, ?, ?, ?)",
        (story_id, now(), dialed, new_delete_code()),
    )
    db.commit()


def set_audio(db, story_id: str, audio_path: str, duration_s: float | None) -> None:
    db.execute(
        "UPDATE stories SET audio_path = ?, duration_s = ? WHERE id = ?",
        (audio_path, duration_s, story_id),
    )
    db.commit()


def set_consent(db, story_id: str, consent: str) -> None:
    db.execute("UPDATE stories SET consent = ? WHERE id = ?", (consent, story_id))
    db.commit()


def discard_story(db, story_id: str) -> None:
    """Hang-up before consent: remove the row and the audio file."""
    row = db.execute("SELECT audio_path FROM stories WHERE id = ?", (story_id,)).fetchone()
    if row and row["audio_path"]:
        (config.ROOT / row["audio_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM stories WHERE id = ?", (story_id,))
    db.commit()


def get_story(db, story_id: str):
    return db.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
