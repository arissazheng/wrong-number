"""What happens to a story after consent: transcribe, analyze, and match it on every channel."""

import asyncio
import json
import logging
import random

from . import claude, config, store, stt

log = logging.getLogger("wrong-number")


async def transcribe_story(db, story_id: str) -> str | None:
    """Transcribe and store. Returns the transcript ('' if nothing was said), or None on failure."""
    row = store.get_story(db, story_id)
    if row is None or not row["audio_path"]:
        return None
    if row["transcript"] is not None:
        return row["transcript"]
    try:
        result = await stt.transcribe(config.ROOT / row["audio_path"])
    except Exception as err:
        log.warning("transcription failed for %s: %s", story_id, err)
        return None
    store.set_transcript(db, story_id, result["text"], result["words"])
    log.info("transcribed %s: %r", story_id, result["text"][:80])
    return result["text"]


async def analyze_story(db, story_id: str, transcript: str) -> dict | None:
    """Claude's read of the story: themes, fragments, and the safety check that gates playback."""
    try:
        card = await claude.analyze(transcript)
    except Exception as err:
        log.warning("analyze failed for %s: %s", story_id, err)
        return None
    store.set_card(db, story_id, card)
    safety = card["safety"]
    row = store.get_story(db, story_id)
    if not safety["ok"] or safety["contains_pii"]:
        if row["status"] == "approved":
            store.set_status(db, story_id, "pending")  # needs a human look before strangers hear it
        log.warning("story %s held for review: %s", story_id, safety["flags"] or "contains identifying details")
    elif config.SEED_MODE and row["consent"] == "public" and row["status"] == "pending":
        store.set_status(db, story_id, "approved")
    log.info("analyzed %s: %s / %s", story_id, card["emotion"], ", ".join(card["themes"]))
    return card


async def process_story(db, story_id: str) -> bool:
    """Transcribe + analyze (for seed ingest and retries). True if the story has a transcript."""
    transcript = await transcribe_story(db, story_id)
    if not transcript:
        return False
    await analyze_story(db, story_id, transcript)
    return True


def _channel1(stranger: dict) -> dict:
    fragments = (stranger.get("card") or {}).get("fragments") or []
    return {"story_id": stranger["id"], "stranger_fragment": fragments[0] if fragments else "",
            "caller_fragment": "", "connection": None, "why": None, "fallback": False}


async def prepare_matches(db, story_id: str) -> dict[int, dict]:
    """Find a stranger for every channel. Channel 1 is a random story; 2 and 3 ask Claude.
    A channel whose match fails falls back to the channel-1 stranger, so playback never waits."""
    transcript = await transcribe_story(db, story_id)
    candidates = store.match_candidates(db, exclude=story_id)
    if not candidates:
        if transcript:
            await analyze_story(db, story_id, transcript)
        return {}

    results = {1: _channel1(random.choice(candidates))}
    jobs = {}
    if transcript:
        jobs["analyze"] = analyze_story(db, story_id, transcript)
        for ch in (2, 3):
            jobs[ch] = claude.match(transcript, ch, candidates)
    outcomes = dict(zip(jobs, await asyncio.gather(*jobs.values(), return_exceptions=True)))

    for ch in (2, 3):
        out = outcomes.get(ch)
        if isinstance(out, dict):
            results[ch] = {**out, "fallback": False}
            log.info("channel %s match for %s -> %s: %s", ch, story_id, out["story_id"], out["why"])
        else:
            if isinstance(out, Exception):
                log.warning("channel %s match failed for %s: %r", ch, story_id, out)
            results[ch] = {**results[1], "fallback": True}
    return results


def story_payload(db, story_id: str) -> dict:
    """What the TV needs to reveal a stranger's words in time with their voice."""
    row = store.get_story(db, story_id)
    return {"id": story_id, "words": json.loads(row["words_json"] or "[]"), "duration_s": row["duration_s"]}
