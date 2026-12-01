"""Claude's three jobs: analyze a story, find its match on a channel, and write the connection.

Prompts live in brain/prompts/*.md so they're easy to tune without touching code.
"""

import json
import logging
import re
from pathlib import Path

import anthropic

log = logging.getLogger("wrong-number")

MODEL = "claude-opus-5-5"
PROMPTS = Path(__file__).resolve().parent / "prompts"

_client: anthropic.AsyncAnthropic | None = None


def client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(max_retries=1, timeout=40)
    return _client


def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text()


class ClaudeRefused(Exception):
    pass


async def _json_call(system: str, user_blocks: list[dict], schema: dict, *, effort: str,
                     max_tokens: int = 4000) -> dict:
    """One Messages call that must return JSON matching `schema`."""
    res = await client().beta.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user_blocks}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        # If a safety classifier declines (personal stories can be heavy), retry server-side
        # on the model Anthropic recommends instead of failing the call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if res.stop_reason == "refusal":
        raise ClaudeRefused(getattr(res.stop_details, "category", None))
    text = next((b.text for b in res.content if b.type == "text"), "")
    return json.loads(text)


# ---------------------------------------------------------------- analyze
CARD_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "themes": {"type": "array", "items": {"type": "string"}},
        "emotion": {"type": "string"},
        "tension": {"type": "string"},
        "desire": {"type": "string"},
        "fragments": {"type": "array", "items": {"type": "string"}},
        "safety": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "contains_pii": {"type": "boolean"},
                "flags": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["ok", "contains_pii", "flags"],
            "additionalProperties": False,
        },
    },
    "required": ["summary", "themes", "emotion", "tension", "desire", "fragments", "safety"],
    "additionalProperties": False,
}


async def analyze(transcript: str) -> dict:
    card = await _json_call(
        prompt("analyze"),
        [{"type": "text", "text": f"<story>\n{transcript}\n</story>"}],
        CARD_SCHEMA,
        effort="low",
    )
    card["fragments"] = [f for f in card["fragments"] if is_quote(f, transcript)]
    return card


# ---------------------------------------------------------------- match + connect
MATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "story_id": {"type": "string"},
        "why": {"type": "string"},
        "caller_fragment": {"type": "string"},
        "stranger_fragment": {"type": "string"},
        "connection": {"type": "string"},
    },
    "required": ["story_id", "why", "caller_fragment", "stranger_fragment", "connection"],
    "additionalProperties": False,
}

CHANNEL_BRIEFS = {
    2: "SOMEONE LIKE YOU: choose the stranger whose story resonates most with the caller's: a shared "
       "experience, feeling, or longing, even if the details differ.",
    3: "THE OTHER SIDE: choose the stranger whose story contrasts with the caller's on the surface "
       "(the opposite choice, the other role, the other side of the same situation) but shares an "
       "underlying emotion, dilemma, or desire.",
}


def archive_block(candidates: list[dict]) -> str:
    """The archive as one stable block of text (same order every call, so it caches)."""
    parts = []
    for c in candidates:
        card = c.get("card") or {}
        themes = ", ".join(card.get("themes", []))
        parts.append(f'<stranger id="{c["id"]}">\n'
                     + (f"themes: {themes}\n" if themes else "")
                     + f"{c['transcript']}\n</stranger>")
    return "<archive>\n" + "\n\n".join(parts) + "\n</archive>"


async def match(caller_transcript: str, channel: int, candidates: list[dict]) -> dict | None:
    """Pick the stranger for this channel and write the connection between the two stories."""
    if not candidates:
        return None
    result = await _json_call(
        prompt("match"),
        [
            # Archive first and cached: it's identical for both channels and across callers.
            {"type": "text", "text": archive_block(candidates), "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": f"<channel>\n{CHANNEL_BRIEFS[channel]}\n</channel>\n\n"
                                     f"<caller>\n{caller_transcript}\n</caller>"},
        ],
        MATCH_SCHEMA,
        effort="medium",
    )
    by_id = {c["id"]: c for c in candidates}
    stranger = by_id.get(result["story_id"].strip())
    if stranger is None:
        log.warning("Claude picked an unknown story id %r", result["story_id"])
        return None
    # Fragments must be things people actually said. Drop any that aren't verbatim.
    if not is_quote(result["caller_fragment"], caller_transcript):
        result["caller_fragment"] = ""
    if not is_quote(result["stranger_fragment"], stranger["transcript"]):
        result["stranger_fragment"] = ""
    result["story_id"] = stranger["id"]
    return result


# ---------------------------------------------------------------- helpers
def is_quote(fragment: str, source: str) -> bool:
    """True if `fragment` appears in `source`, ignoring case and punctuation."""
    words = re.findall(r"[a-z0-9']+", fragment.lower().replace("’", "'"))
    src = " " + " ".join(re.findall(r"[a-z0-9']+", source.lower().replace("’", "'"))) + " "
    return bool(words) and f" {' '.join(words)} " in src
