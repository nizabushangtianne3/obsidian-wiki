"""Keep rough evidence visible without outranking a clearly better answer."""

from __future__ import annotations


RAW_CANONICAL_RATIO = 0.5


def term_sets(candidates: list[dict]) -> list[tuple[dict, frozenset[str]]]:
    """Each candidate paired with its matched-term set, built once per batch."""
    return [(item, frozenset(item.get("matched_terms") or ())) for item in candidates]


def demote_raw_candidate(candidate: dict, distilled: list[dict]) -> dict:
    """Tuck a raw note under a related distilled page at least twice as strong."""
    return demote_raw_candidate_against(candidate, term_sets(distilled))


def demote_raw_candidate_against(
    candidate: dict, rivals: list[tuple[dict, frozenset[str]]]
) -> dict:
    """`demote_raw_candidate` with the rivals' term sets already built.

    `rank_pages` demotes every raw candidate against the same distilled pages;
    rebuilding those sets per candidate made the demotion quadratic in the batch.
    """
    note_terms = candidate.get("matched_terms") or ()
    if not note_terms:
        return candidate
    note_terms = frozenset(note_terms)
    needed = max(2, (len(note_terms) + 1) // 2)
    rival = None
    rival_score = -1.0
    for item, terms in rivals:
        if len(note_terms & terms) >= needed and item["score"] > rival_score:
            rival, rival_score = item, item["score"]
    if rival is None:
        return candidate
    if candidate["score"] >= rival_score / RAW_CANONICAL_RATIO:
        return candidate
    return {**candidate, "score": min(candidate["score"], rival_score * 0.98)}
