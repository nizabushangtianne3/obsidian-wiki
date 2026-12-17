"""Keep rough evidence visible without outranking a clearly better answer."""

from __future__ import annotations


RAW_CANONICAL_RATIO = 0.5


def demote_raw_candidate(candidate: dict, distilled: list[dict]) -> dict:
    """Tuck a raw note under a related distilled page at least twice as strong."""
    note_terms = set(candidate.get("matched_terms") or ())
    if not note_terms:
        return candidate
    needed = max(2, (len(note_terms) + 1) // 2)
    rivals = [
        item for item in distilled
        if len(note_terms & set(item.get("matched_terms") or ())) >= needed
    ]
    if not rivals:
        return candidate
    rival = max(rivals, key=lambda item: item["score"])
    if candidate["score"] >= rival["score"] / RAW_CANONICAL_RATIO:
        return candidate
    return {**candidate, "score": min(candidate["score"], rival["score"] * 0.98)}
