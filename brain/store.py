"""SQLite storage: stories and connections."""

import json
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
    words_json  TEXT,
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
    _migrate(db)
    return db


def _migrate(db) -> None:
    """Add columns that newer code expects to databases created by older code."""
    cols = {r["name"] for r in db.execute("PRAGMA table_info(stories)")}
    if "words_json" not in cols:
        db.execute("ALTER TABLE stories ADD COLUMN words_json TEXT")
    db.commit()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_delete_code() -> str:
    # No 0/O/1/I so it's easy to read off a receipt.
    alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "0O1I")
    return "WN-" + "".join(secrets.choice(alphabet) for _ in range(4))


def create_story(db, story_id: str, dialed: str | None, *, is_seed: bool = False) -> None:
    db.execute(
        "INSERT INTO stories (id, created_at, dialed, delete_code, is_seed) VALUES (?, ?, ?, ?, ?)",
        (story_id, now(), dialed, new_delete_code(), int(is_seed)),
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


def set_status(db, story_id: str, status: str) -> None:
    db.execute("UPDATE stories SET status = ? WHERE id = ?", (status, story_id))
    db.commit()


def set_transcript(db, story_id: str, text: str, words: list[dict]) -> None:
    db.execute("UPDATE stories SET transcript = ?, words_json = ? WHERE id = ?",
               (text, json.dumps(words), story_id))
    db.commit()


# A story strangers may hear: shared, approved, with audio and a transcript.
PLAYABLE = ("consent = 'public' AND status = 'approved' "
            "AND audio_path IS NOT NULL AND transcript IS NOT NULL AND transcript != ''")


def is_playable(db, story_id: str) -> bool:
    return db.execute(f"SELECT 1 FROM stories WHERE id = ? AND {PLAYABLE}", (story_id,)).fetchone() is not None


def random_playable(db, *, exclude: str | None = None, recent_minutes: int = 10):
    """A random story to play, skipping the caller's own and (for non-seed stories) very
    recent ones, so friends visiting together don't just hear each other."""
    return db.execute(
        f"""SELECT * FROM stories WHERE {PLAYABLE} AND id != ?
            AND (is_seed = 1 OR datetime(created_at) < datetime('now', ?))
            ORDER BY random() LIMIT 1""",
        (exclude or "", f"-{recent_minutes} minutes"),
    ).fetchone()


def set_card(db, story_id: str, card: dict) -> None:
    db.execute("UPDATE stories SET card_json = ? WHERE id = ?", (json.dumps(card), story_id))
    db.commit()


def match_candidates(db, *, exclude: str | None = None, recent_minutes: int = 10, limit: int = 400) -> list[dict]:
    """Every story a caller may be matched with, oldest first (a stable order keeps the prompt cacheable)."""
    rows = db.execute(
        f"""SELECT id, transcript, card_json FROM stories WHERE {PLAYABLE} AND id != ?
            AND (is_seed = 1 OR datetime(created_at) < datetime('now', ?))
            ORDER BY created_at, id LIMIT ?""",
        (exclude or "", f"-{recent_minutes} minutes", limit),
    ).fetchall()
    return [{"id": r["id"], "transcript": r["transcript"],
             "card": json.loads(r["card_json"]) if r["card_json"] else None} for r in rows]


def add_connection(db, story_a: str, story_b: str, channel: int, rationale: str | None, text: str | None) -> int:
    """Record a connection; its id is the 'CONNECTION NO.' printed on the receipt."""
    cur = db.execute(
        "INSERT INTO connections (story_a, story_b, channel, rationale, text, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (story_a, story_b, channel, rationale, text, now()),
    )
    db.commit()
    return cur.lastrowid


def discard_story(db, story_id: str) -> None:
    """Hang-up before consent: remove the row and the audio file."""
    row = db.execute("SELECT audio_path FROM stories WHERE id = ?", (story_id,)).fetchone()
    if row and row["audio_path"]:
        (config.ROOT / row["audio_path"]).unlink(missing_ok=True)
    db.execute("DELETE FROM stories WHERE id = ?", (story_id,))
    db.commit()


def get_story(db, story_id: str):
    return db.execute("SELECT * FROM stories WHERE id = ?", (story_id,)).fetchone()
