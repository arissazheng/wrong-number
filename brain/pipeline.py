"""What happens to a story after the call: transcription now; Claude analysis next."""

import logging

from . import config, store, stt

log = logging.getLogger("wrong-number")


async def process_story(db, story_id: str) -> bool:
    """Transcribe a story. Returns True if it now has a transcript."""
    row = store.get_story(db, story_id)
    if row is None or not row["audio_path"]:
        return False
    try:
        result = await stt.transcribe(config.ROOT / row["audio_path"])
    except Exception as err:
        log.warning("transcription failed for %s: %s", story_id, err)
        return False
    store.set_transcript(db, story_id, result["text"], result["words"])
    log.info("transcribed %s: %r", story_id, result["text"][:80])
    # TODO(milestone 4): Claude analyze -> card_json (themes, emotion, fragments, safety).
    return bool(result["text"])
