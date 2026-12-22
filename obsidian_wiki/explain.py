"""What `query --explain` and `recall --explain` print, once the answer has recorded itself.

These functions only lay out what the ranking wrote down while it ran: the
terms, the scope, every page's points, the gate it met or failed. They never
score anything, so an explanation cannot drift from the answer beside it.
"""

from __future__ import annotations

from typing import Any

_FIELDS = {"exact": "exact title", "title": "title", "tags": "tags", "summary": "summary"}
# How many point-by-point hits a line spells out; the rest are counted.
_HIT_LIMIT = 6
# How many pages cut by the note limit the text names; the rest are counted.
_CUT_SHOWN = 6


def _number(value: float) -> str:
    return f"{value:g}"


def _count(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _query_hits(hits: list[dict[str, Any]]) -> str:
    parts = [
        f"{hit['term']}->{_FIELDS.get(hit['field'], hit['field'])} (+{_number(hit['points'])})"
        for hit in hits[:_HIT_LIMIT]
    ]
    if len(hits) > _HIT_LIMIT:
        parts.append(f"... {len(hits) - _HIT_LIMIT} more")
    return ", ".join(parts) or "no term matched"


def render_query_explain(explain: dict[str, Any]) -> str:
    """The text `query --explain` adds under the answer."""
    lines = ["explain:"]
    terms = explain.get("terms") or {}
    lines.append("  terms:    " + (", ".join(terms.get("used") or []) or "(none)"))
    dropped = terms.get("dropped") or []
    if dropped:
        lines.append("  dropped:  " + ", ".join(f"{item['word']} ({item['why']})" for item in dropped))
    if terms.get("note"):
        lines.append(f"  note:     {terms['note']}")

    scope = explain.get("scope") or {}
    scope_line = f"{scope.get('indexed', 0)} indexed, {scope.get('retrievable', 0)} retrievable"
    if scope.get("historical_excluded"):
        scope_line += (
            f" ({scope['historical_excluded']} historical excluded; --include-historical to see them)"
        )
    scope_line += f"; folder: {scope.get('path_prefix') or 'the whole vault'}"
    scope_line += "; raw notes included" if scope.get("raw_included") else "; raw notes left out (--skip-raw)"
    lines.append(f"  scope:    {scope_line}")

    ranking = explain.get("ranking") or {}
    rows = ranking.get("rows") or []
    lines.append(
        f"  ranking:  {_count(ranking.get('scored_pages', 0), 'page')} matched a term; "
        f"the top {ranking.get('top_n', 0)} are returned as candidates"
    )
    required = (explain.get("gates") or {}).get("terms_required", 0)
    for row in rows:
        lines.append(f"    {row['rank']}. {row['page']}  {_number(row['score'])}  -> {row['outcome']}: {row['outcome_detail']}")
        bonus = min(row["degree"] * 0.1, 2.0)
        score_line = (
            f"         (base {_number(row['base'])} + degree bonus {_number(bonus)}, from {row['degree']} links) "
            f"x tier {row['tier']} {_number(row['tier_weight'])}; matches {_count(len(row['matched']), 'term')}"
        )
        if row.get("demoted_from") is not None:
            score_line += f"; raw note demoted from {_number(row['demoted_from'])}"
        lines.append(score_line)
        lines.append(f"         hits: {_query_hits(row['hits'])}")
    hidden = ranking.get("scored_pages", 0) - len(rows)
    if hidden > 0:
        lines.append(f"    ... {_count(hidden, 'more ranked page')} not listed here")

    gates = explain.get("gates") or {}
    gate_line = (
        f"a candidate is opened only when it matches at least {required} distinct query terms "
        f"({_count(len(gates.get('strong_pages') or []), 'page')} qualify)"
    )
    if gates.get("why_index_only"):
        gate_line += f"; index_only: {gates['why_index_only']}"
    lines.append(f"  gates:    {gate_line}")

    reading = explain.get("reading") or {}
    reading_line = f"limit {reading.get('limit')}; listed: " + (", ".join(reading.get("list") or []) or "(none)")
    lines.append(f"  reading:  {reading_line}")
    for item in reading.get("skipped") or []:
        lines.append(f"    not read: {item['page']} ({item['reason']})")

    page = explain.get("page")
    if page:
        lines.append(_page_verdict(page))
    return "\n".join(lines)


def _page_verdict(page: dict[str, Any]) -> str:
    head = f"  page {page['page'] or page['ref']}: {page['verdict']}"
    if page.get("rank") is not None:
        head += f" (rank {page['rank']}, score {_number(page.get('score', 0))})"
    head += f". {page['detail']}."
    if page.get("hits"):
        head += f" Hits: {_query_hits(page['hits'])}."
    return head


def render_recall_explain(explain: dict[str, Any]) -> str:
    """The text `recall --explain` adds under the brief."""
    lines = ["explain:"]
    terms = explain.get("terms") or {}
    lines.append("  terms:    " + (", ".join(terms.get("used") or []) or "(none)"))
    dropped = terms.get("dropped") or []
    if dropped:
        lines.append("  dropped:  " + ", ".join(f"{item['term']} ({item['why']})" for item in dropped))
    if terms.get("note"):
        lines.append(f"  note:     {terms['note']}")
    gate = explain.get("gate") or {}
    lines.append(
        f"  gate:     a note needs min_score {_number(gate.get('min_score', 0))} from at least "
        f"{gate.get('min_terms', 2)} distinct prompt terms; at most {gate.get('max_notes', 0)} notes "
        f"within {gate.get('max_chars', 0)} characters"
    )
    rows = explain.get("pages") or []
    lines.append(
        f"  pages:    {_count(explain.get('scored_pages', 0), 'page')} matched a term; "
        f"{_count(len(explain.get('passed') or []), 'page')} pass the gate"
    )
    for position, row in enumerate(rows, start=1):
        outcome = "passes" if row["passes"] else "fails: " + "; ".join(row["reasons"])
        lines.append(f"    {position}. {row['page']}  {_number(row['score'])}  {outcome}")
        lines.append(f"         hits: {_recall_hits(row['hits'])}")
    lines.append("  listed:   " + (", ".join(explain.get("listed") or []) or "(nothing)"))
    cut = explain.get("cut") or []
    for item in cut[:_CUT_SHOWN]:
        lines.append(f"    not listed: {item['page']} ({item['reason']})")
    unseen = explain.get("cut_count", len(cut)) - len(cut[:_CUT_SHOWN])
    if unseen > 0:
        lines.append(f"    ... {_count(unseen, 'more page')} not listed for the same reason")
    return "\n".join(lines)


def _recall_hits(hits: list[dict[str, Any]]) -> str:
    parts = []
    for hit in hits[:_HIT_LIMIT]:
        where = [name for name in ("title", "tags", "summary") if hit.get(name)]
        if hit.get("cjk"):
            where.append("cjk bonus")
        parts.append(f"{hit['term']}->{' + '.join(where)} (+{_number(hit['points'])})")
    if len(hits) > _HIT_LIMIT:
        parts.append(f"... {len(hits) - _HIT_LIMIT} more")
    return ", ".join(parts)
