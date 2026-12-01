"""Add pre-recorded, consented stories to the archive as approved seed stories.

    uv run python scripts/ingest_seed.py seed/            # every audio file in seed/
    uv run python scripts/ingest_seed.py --retry          # redo stories missing a transcript or analysis

Only add recordings from people who agreed that strangers may hear them.
Audio files stay out of git (seed/ is ignored).
"""

import argparse
import asyncio
import shutil
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain import audio, config, pipeline, store  # noqa: E402

AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".webm", ".ogg", ".aiff", ".aif", ".flac"}


async def ingest(folder: Path) -> None:
    db = store.connect()
    known = {r["dialed"] for r in db.execute("SELECT dialed FROM stories WHERE is_seed = 1")}
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXTS)
    if not files:
        print(f"no audio files in {folder}")
        return
    for src in files:
        # For seed stories, `dialed` records the source filename so re-running skips duplicates.
        if f"seed:{src.name}" in known:
            print(f"skip   {src.name} (already ingested)")
            continue
        story_id = uuid.uuid4().hex[:12]
        tmp = config.AUDIO_DIR / f"{story_id}.upload{src.suffix.lower()}"
        shutil.copyfile(src, tmp)
        wav = audio.to_wav(tmp).rename(config.AUDIO_DIR / f"{story_id}.wav")
        store.create_story(db, story_id, f"seed:{src.name}", is_seed=True)
        store.set_audio(db, story_id, str(wav.relative_to(config.ROOT)), audio.duration_s(wav))
        store.set_consent(db, story_id, "public")
        store.set_status(db, story_id, "approved")
        ok = await pipeline.process_story(db, story_id)
        row = store.get_story(db, story_id)
        note = "" if row["status"] == "approved" else f"  [{row['status']}: held for review]"
        print(f"{'added ' if ok else 'NO TEXT'} {src.name} -> {story_id}  {(row['transcript'] or '')[:70]!r}{note}")


async def retry() -> None:
    db = store.connect()
    rows = db.execute("SELECT id FROM stories WHERE audio_path IS NOT NULL AND consent IS NOT NULL "
                      "AND (transcript IS NULL OR transcript = '' OR card_json IS NULL)").fetchall()
    for row in rows:
        ok = await pipeline.process_story(db, row["id"])
        print(f"{'ok  ' if ok else 'FAIL'} {row['id']}")
    print(f"{len(rows)} stories retried")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path)
    ap.add_argument("--retry", action="store_true")
    args = ap.parse_args()
    if args.retry:
        asyncio.run(retry())
    elif args.folder:
        asyncio.run(ingest(args.folder))
    else:
        ap.print_help()
