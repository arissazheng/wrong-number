"""Prompt tuning: pretend each archived story is a new caller and see who Claude matches it with.

    uv run python scripts/review_matches.py              # every playable story, channels 2 and 3
    uv run python scripts/review_matches.py --limit 5    # just the first 5 callers

Writes a readable report to data/reviews/ so you can compare runs as you edit brain/prompts/.
Each caller costs two Claude calls.
"""

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain import claude, config, store  # noqa: E402


async def review(limit: int | None) -> None:
    db = store.connect()
    everyone = store.match_candidates(db, recent_minutes=0)
    callers = everyone[:limit] if limit else everyone
    if len(everyone) < 2:
        print("need at least 2 playable stories in the archive")
        return
    print(f"{len(callers)} callers × 2 channels = {len(callers) * 2} Claude calls")

    lines = [f"# Match review {datetime.now():%Y-%m-%d %H:%M}", ""]
    for caller in callers:
        others = [c for c in everyone if c["id"] != caller["id"]]
        results = await asyncio.gather(*(claude.match(caller["transcript"], ch, others) for ch in (2, 3)),
                                       return_exceptions=True)
        lines += [f"## Caller {caller['id']}", "", f"> {caller['transcript']}", ""]
        for ch, r in zip((2, 3), results):
            lines.append(f"### Channel {ch}: {config.CHANNELS[ch]['name']}")
            if isinstance(r, Exception) or r is None:
                lines += [f"**failed:** {r!r}", ""]
                continue
            stranger = next(c for c in others if c["id"] == r["story_id"])
            lines += [
                f"**Stranger {r['story_id']}:** {stranger['transcript']}", "",
                f"*why:* {r['why']}", "",
                f"*caller line:* “{r['caller_fragment'] or '(not verbatim; dropped)'}”  ",
                f"*stranger line:* “{r['stranger_fragment'] or '(not verbatim; dropped)'}”", "",
                "```", r["connection"], "```", "",
            ]
        print(f"done {caller['id']}")

    out = config.DATA_DIR / "reviews" / f"review-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    print(f"wrote {out.relative_to(config.ROOT)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int)
    asyncio.run(review(ap.parse_args().limit))
