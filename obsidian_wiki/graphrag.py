"""GraphRAG query index for wiki-query.

Builds a compact in-memory index from vault page frontmatter and wikilinks,
then answers structural and factual queries against it without opening any
page bodies. Equivalent to graphify's "query the compiled graph instead of
raw files" — saves reading 10–50 pages for questions answerable from the
graph structure.

The agent calls:
  obsidian-wiki graph-query <vault> "<question>" [options]

And gets back a JSON response:
{
  "answer_type": "direct" | "path" | "list" | "gap",
  "candidates": [{"page": "...", "score": 0.N, "summary": "..."}, ...],
  "path": ["page-a", "page-b", "page-c"],   # multi-hop, if applicable
  "god_nodes_relevant": ["page", ...],        # hub pages related to query terms
  "should_read": ["page-a.md", "page-b.md"], # pages worth opening for full detail
  "index_only": true/false                    # true = graph answer is complete, or candidates lack strong body evidence
}

The `should_read` list is the key output: it tells the agent exactly which pages
to open, replacing the current approach of opening 10+ pages speculatively.
"""

from __future__ import annotations

import re
import functools
from pathlib import Path
from typing import Any, Callable, Iterable


# ---------------------------------------------------------------------------
# Index building
# ---------------------------------------------------------------------------

_FRONT_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_CATEGORY_RE = re.compile(r"^category:\s*(\w+)", re.MULTILINE)
_TIER_RE = re.compile(r"^tier:\s*(\w+)", re.MULTILINE)
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?:[|#][^\]]*?)?\]\]")
# Local `.md` targets only: skip URLs (any `scheme:`) and require `.md` to end
# the path, before an optional `#anchor` or `"title"`.
_MD_LINK_RE = re.compile(
    r"\[.*?\]\((?![A-Za-z][A-Za-z0-9+.-]*:)([^)#\s]+\.md)(?:[#\s][^)]*)?\)"
)

from obsidian_wiki import clock  # noqa: E402
from obsidian_wiki.graph_analysis import (  # noqa: E402
    SKIP_DIRS,
    SKIP_ROOT_FILES,
    _node_for,
    frontmatter_tags,
    iter_page_entries,
    iter_raw_pages,
    shortest_path,
)
from obsidian_wiki.links import PageIndex, strip_code  # noqa: E402
from obsidian_wiki.provenance import archive_wikilink_relpath  # noqa: E402
from obsidian_wiki.raw_ranking import demote_raw_candidate_against, term_sets  # noqa: E402
from obsidian_wiki.vault import (  # noqa: E402
    BLOCK_SCALAR_RE,
    CJK_CHARS,
    CJK_RE,
    body_fingerprint,
    cjk_split,
    join_wrapped,
    rel_posix,
)
from obsidian_wiki.temporal import current_entries, parse_date, superseded_target  # noqa: E402

__all__ = ["SKIP_DIRS", "SKIP_ROOT_FILES", "build_index", "classify_query",
           "current_pages", "find_path", "query", "rank_candidates"]

BLOCKED_PUBLIC_TAGS = frozenset({"visibility/internal", "visibility/pii"})


@functools.lru_cache(maxsize=64)
def _scalar_re(key: str) -> re.Pattern[str]:
    # `[ \t]*`, not `\s*`: under MULTILINE, \s would run past the line end and
    # swallow the indented lines a block scalar keeps.
    return re.compile(rf"^{re.escape(key)}:[ \t]*(.*)$", re.MULTILINE)


def _extract_scalar(front: str, key: str) -> str:
    """Extract a YAML scalar frontmatter value, folding block scalars (>, |).

    Handles both `key: value` and the block-scalar form:
        key: >-
          wrapped
          text
    where the real value lives on subsequent indented lines, not on the
    `key:` line itself (see issue #156 — a naive same-line regex captures
    the `>-` indicator instead of the text).
    """
    # A plain value may wrap onto later lines (#434): put it back on its line first.
    front = join_wrapped(front)
    match = _scalar_re(key).search(front)
    if not match:
        return ""
    rest = match.group(1).strip()
    if rest and not BLOCK_SCALAR_RE.match(rest):
        return rest.strip("\"'")
    lines = front.splitlines()
    start = front.count("\n", 0, match.start())
    block_lines = []
    for cont in lines[start + 1:]:
        if cont.strip() == "":
            continue
        if re.match(r"^\s+\S", cont):
            block_lines.append(cont.strip())
        else:
            break
    return " ".join(block_lines).strip()


def build_index(
    vault: Path, *, include_raw: bool = True, public_only: bool = False
) -> dict[str, dict]:
    """Build a lightweight index dict from vault frontmatter and wikilinks.

    Returns:
        {slug: {title, aliases, tags, summary, category, tier, out_links, in_links, path}}

    The rough notes under `_raw/` are indexed too (see `iter_raw_pages`): they
    hold the most detailed original evidence, and a note that never got
    promoted is exactly the one an agent cannot find otherwise. Pass
    `include_raw=False` for the knowledge-page-only view.
    """
    pages: dict[str, dict] = {}
    # context_pack imports this module at its own top level, so this one is lazy.
    from obsidian_wiki.context_pack import _as_tuple, _frontmatter_values


    # Shared page selection — identical to graph_analysis, so `graph-query`
    # and `graph-analyse` always see the same graph. Notably this drops the
    # root index/log/hot bookkeeping files: index.md links to every page, so
    # including it made almost any two pages look 2 hops apart and produced
    # meaningless "A -> index -> B" paths.
    # One read per page, and the vault-relative path comes from the walk
    # itself: `relative_to` is a PurePath parse, and paying it for `rels`,
    # `category` and `path` made three per page, on top of the separate read
    # `is_redirect_stub` did to recognise a merged-away stub.
    entries = iter_page_entries(vault)
    if include_raw:
        for path in iter_raw_pages(vault):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel = rel_posix(path, vault)
            if rel is None:
                continue
            entries.append((path, rel, text))

    rels = {path: rel for path, rel, _text in entries}
    page_index = PageIndex(rels.values())

    # First pass: collect all slugs and frontmatter
    for path, rel, text in entries:
        slug = page_index.id_for(rel)

        front_m = _FRONT_RE.match(text)
        front = front_m.group(1) if front_m else ""

        title = _extract_scalar(front, "title")

        tags = frontmatter_tags(front)

        summary = _extract_scalar(front, "summary")

        category = rel.rsplit("/", 1)[0] if "/" in rel else "."
        m = _CATEGORY_RE.search(front)
        if m:
            category = m.group(1).strip()

        tier = "supporting"
        m = _TIER_RE.search(front)
        if m:
            tier = m.group(1).strip()

        values = _frontmatter_values(front) if "aliases:" in front else {}
        aliases = [a for a in _as_tuple(values.get("aliases", ())) if a not in ("null", "~")]
        if values.get("redirects_to"):
            aliases = []  # a wiki-dedup stub: its names now belong to the page it points to

        page = {
            "title": title or path.stem,
            "aliases": aliases,
            "tags": tags,
            "summary": summary,
            "category": category,
            "tier": tier,
            "path": rel,
            "body_fingerprint": body_fingerprint(text),
            # Event-time validity (see obsidian_wiki.temporal). Absent on every
            # page that doesn't opt in, which `is_current` reads as "current".
            "valid_from": _extract_scalar(front, "valid_from"),
            "valid_until": _extract_scalar(front, "valid_until"),
            "superseded_by": superseded_target(_extract_scalar(front, "superseded_by")),
            "out_links": [],
            "in_links": [],
        }
        if public_only and BLOCKED_PUBLIC_TAGS.intersection(page["tags"]):
            continue
        pages[slug] = page

    # Second pass: extract wikilinks, reusing the text read above
    known = set(pages.keys())
    for path, rel, text in entries:
        slug = page_index.id_for(rel)
        if slug not in pages:
            continue
        text = strip_code(text)

        for link in _WIKILINK_RE.findall(text):
            if archive_wikilink_relpath(vault, link) is not None:
                continue
            target = page_index.resolve(link, rel)
            if target and target != slug and target in known:
                pages[slug]["out_links"].append(target)
                pages[target]["in_links"].append(slug)

        for href in _MD_LINK_RE.findall(text):
            if archive_wikilink_relpath(vault, href) is not None:
                continue
            target = page_index.resolve(href, rel)
            if target and target != slug and target in known:
                pages[slug]["out_links"].append(target)
                pages[target]["in_links"].append(slug)

    return pages


# ---------------------------------------------------------------------------
# Scoring / ranking
# ---------------------------------------------------------------------------


def _distinct_reading_list(
    candidates: list[dict], limit: int, reasons: dict[str, str] | None = None
) -> list[str]:
    """Fill reading slots with distinct bodies, preserving score order.

    Ranked candidates remain unchanged: a duplicate can still be the right
    answer. Only the pages the agent is asked to open are filtered, and the
    next different candidate takes a duplicate's slot. ``reasons`` (what
    ``query --explain`` reads) collects why a candidate that was not read
    stayed out: a body already listed, or no slot left.
    """
    listed_by_body: dict[str, str] = {}
    reading: list[str] = []
    for candidate in candidates:
        fingerprint = candidate.get("body_fingerprint") or candidate["page"]
        if fingerprint in listed_by_body:
            if reasons is not None:
                reasons[candidate["page"]] = (
                    f"same body as {listed_by_body[fingerprint]}, which is listed instead")
            continue
        if len(reading) >= limit:
            if reasons is not None:
                reasons[candidate["page"]] = f"beyond the reading limit ({limit})"
            continue
        listed_by_body[fingerprint] = candidate["page"]
        reading.append(candidate["page"])
    return reading


_TIER_WEIGHT = {"core": 1.3, "supporting": 1.0, "peripheral": 0.7}


MIN_MATCHED_TERMS = 2


def _cjk_pairs(terms: Iterable[str]) -> frozenset[str]:
    """The terms `classify_query` cut out of a longer CJK run.

    A run of *n* characters yields *n*-1 overlapping bigrams, so one Chinese
    word arrives as a cluster that all says the same thing. Upstream counts
    those at half weight; the run itself, which is the term a page can quote
    verbatim, keeps full weight. A term that is a CJK run in its own right
    (nothing was cut from it) is not in here.
    """
    runs = {run for term in terms for run in CJK_RE.findall(term)}
    return frozenset(term for term in terms if CJK_RE.match(term) and term not in runs)


def _score(slug: str, entry: dict, terms: list[str], pairs: frozenset[str] = frozenset()) -> float:
    return _score_parts(slug, entry, terms, pairs)["score"]


def _matched_terms(entry: dict, terms: list[str], pairs: frozenset[str] = frozenset()) -> set[str]:
    """The query terms this page actually matched (title / tags / summary).

    Two pages who share a matched term are competing for the same question;
    two pages that match disjoint terms are just both in the index. Weights
    play no part: a bigram that was cut from a run still names a field.
    """
    title_lower = entry["title"].lower()
    names_lower = [title_lower, *(alias.lower() for alias in entry.get("aliases", ()))]
    summary_lower = entry["summary"].lower()
    tags_lower = [t.lower() for t in entry["tags"]]
    hits: set[str] = set()
    for term in terms:
        t = term.lower()
        if CJK_RE.match(t):
            # A CJK run has no word boundaries for `\b` to fire between two
            # ideographs, and a Latin term may also start right after one.
            if (
                any(t in name for name in names_lower)
                or any(t in tag for tag in tags_lower)
                or t in summary_lower
            ):
                hits.add(t)
            continue
        pattern = _prefix_re(t)
        if (
            t in names_lower
            or any(pattern.search(name) for name in names_lower)
            or any(pattern.search(tag) for tag in tags_lower)
            or pattern.search(summary_lower)
        ):
            hits.add(t)
    return hits


def _prefix_re(term: str) -> re.Pattern[str]:
    """A Latin term matched at a word start, which a CJK character also opens.

    Prefix (not `\\b...\\b`) so inflected and plural forms ("Tags" vs "tag")
    still match, and the `(?<=[CJK])` arm so "钩子stop" matches "stop" without
    letting a short function word hit inside an unrelated longer word.
    """
    return re.compile(rf"(?:\b|(?<=[{CJK_CHARS}]))" + re.escape(term))


def _score_parts(
    slug: str, entry: dict, terms: list[str], pairs: frozenset[str] = frozenset()
) -> dict[str, Any]:
    """One page's score, term by term: the one computation the answer and its explanation share.

    ``hits`` names the field each matched term was found in and what that was
    worth; ``base`` is their sum, before the degree bonus and the tier weight.
    No body is read here. A page is found through its title, tags and summary
    alone, which is the first thing to check when a page that clearly covers
    the question does not show up.

    `pairs` are the bigrams cut from a longer CJK run. They count half, since
    one Chinese word yields several and would otherwise outvote every Latin
    term in the question by size alone.
    """
    hits: list[dict[str, Any]] = []
    title_lower = entry["title"].lower()
    names_lower = [title_lower, *(alias.lower() for alias in entry.get("aliases", ()))]
    summary_lower = entry["summary"].lower()
    tags_lower = [t.lower() for t in entry["tags"]]
    for term in terms:
        t = term.lower()
        if CJK_RE.match(t):
            # CJK runs have no word boundaries (`\b` never fires between two
            # ideographs), so a CJK term is matched anywhere it occurs.
            weight = 0.5 if t in pairs else 1.0
            if any(t in name for name in names_lower):
                hits.append({"term": t, "field": "title", "points": 6.0 * weight})
            elif any(t in tag for tag in tags_lower):
                hits.append({"term": t, "field": "tags", "points": 4.0 * weight})
            elif t in summary_lower:
                hits.append({"term": t, "field": "summary", "points": 2.0 * weight})
            continue
        # Prefix word-boundary match: `\b{t}` rather than a bare substring, so
        # a short function word ("ich", "den") can't hit inside an unrelated
        # longer word ("tatsächlich", "Herausfinden"). Prefix (not `\bt\b`) is
        # kept so inflected/plural forms ("Tags" vs "tag") still match, and a
        # Latin term may also start right after a CJK character.
        pattern = _prefix_re(t)
        if t == slug or t in names_lower:
            hits.append({"term": t, "field": "exact", "points": 10.0})
        elif any(pattern.search(name) for name in names_lower):
            hits.append({"term": t, "field": "title", "points": 6.0})
        elif any(pattern.search(tag) for tag in tags_lower):
            hits.append({"term": t, "field": "tags", "points": 4.0})
        elif pattern.search(summary_lower):
            hits.append({"term": t, "field": "summary", "points": 2.0})
    base = 0.0
    for hit in hits:
        base += hit["points"]
    degree = len(entry["in_links"]) + len(entry["out_links"])
    tier_weight = _TIER_WEIGHT.get(entry.get("tier", "supporting"), 1.0)
    # Degree bonus only when at least one term matched: prevents degree noise
    # from surfacing irrelevant pages.
    bonus = min(degree * 0.1, 2.0) if base > 0 else 0.0
    score = (base + bonus) * tier_weight if base > 0 else 0.0
    return {
        "hits": hits,
        "base": base,
        "degree": degree,
        "degree_bonus": bonus,
        "tier": entry.get("tier", "supporting"),
        "tier_weight": tier_weight,
        "score": score,
        "matched": {hit["term"] for hit in hits},
    }


def current_pages(index: dict[str, dict], as_of: Any = None) -> dict[str, dict]:
    """The subset of `index` whose claims held at `as_of` (default today).

    Only *retrieval* is filtered. The graph itself keeps every page, because
    the structural intents (`impact`, `bridges`, `hubs`, `clusters`) ask about
    the shape of the vault, and that shape is not a function of what is true
    today — deleting a page still breaks the historical pages that link to it.
    """
    when = parse_date(as_of) if isinstance(as_of, str) else as_of
    return current_entries(index, when)


def _scored(index: dict[str, dict], terms: list[str]) -> list[dict]:
    """Every page in `index` with its word-match score, unsorted.

    The ranker path keeps the reply shape unchanged when an external hook
    reorders the result. It uses the same CJK-aware terms as built-in ranking.
    """
    pairs = _cjk_pairs(terms)
    scored = []
    for slug, entry in index.items():
        parts = _score_parts(slug, entry, terms, pairs)
        scored.append({
            "slug": slug,
            "page": entry["path"],
            "title": entry["title"],
            "score": parts["score"],
            "summary": entry["summary"],
            "tier": entry["tier"],
            "in_degree": len(entry["in_links"]),
            "body_fingerprint": entry.get("body_fingerprint", ""),
            "matched_terms": parts["matched"],
        })
    return scored


def rank_candidates(
    index: dict[str, dict],
    terms: list[str],
    top_n: int = 8,
    trace: dict[str, Any] | None = None,
) -> list[dict]:
    """One scoring pass per page; `_scored` builds and `_order` ranks it."""
    top_n = max(0, top_n)
    scored = _scored(index, terms)
    demotions: dict[str, float] = {}
    ordered = _order_candidates(scored, demotions)
    if trace is not None:
        _trace_ranking(trace, ordered, index, terms, top_n, demotions)
    return [c for c in ordered[:top_n] if c["score"] > 0]


# How many ranked pages `--explain` spells out; the rest are only counted.
_EXPLAIN_ROWS = 24


def _trace_ranking(
    trace: dict[str, Any],
    ordered: list[dict],
    index: dict[str, dict],
    terms: list[str],
    top_n: int,
    demotions: dict[str, float],
) -> None:
    """Record how each scored page got its place, from the computation the answer was built from.

    ``rows`` describe the first pages in their final order; ``ranked`` holds
    the rank of every scored page, so `--page` can speak about one that was
    cut. The score is taken apart, never rebuilt: the parts come from the same
    function that produced it.
    """
    trace["scored_pages"] = len(ordered)
    trace["top_n"] = top_n
    trace["ranked"] = {
        candidate["page"]: {"rank": position, "score": candidate["score"], "in_top": position <= top_n}
        for position, candidate in enumerate(ordered, start=1)
    }
    pairs = _cjk_pairs(terms)
    rows = []
    for candidate in ordered[:_EXPLAIN_ROWS]:
        parts = _score_parts(candidate["slug"], index[candidate["slug"]], terms, pairs)
        place = trace["ranked"][candidate["page"]]
        rows.append({
            "rank": place["rank"],
            "page": candidate["page"],
            "title": candidate["title"],
            "score": place["score"],
            "base": parts["base"],
            "degree": parts["degree"],
            "tier": candidate["tier"],
            "tier_weight": parts["tier_weight"],
            "hits": parts["hits"],
            "matched": sorted(candidate["matched_terms"]),
            "raw": candidate["page"].startswith("_raw/"),
            "demoted_from": demotions.get(candidate["page"]),
            "in_top": place["in_top"],
        })
    trace["rows"] = rows


def _order_candidates(scored: list[dict], demotions: dict[str, float] | None = None) -> list[dict]:
    """Sort scored candidates, keeping distilled pages ahead of their evidence.

    A `_raw/` note is evidence for where a detail lives, never the distilled
    answer. Left alone, a rough note that quotes a lot of vocabulary outranks
    the canonical page on the very question that page exists to answer, so the
    agent reads the incident log instead of the concept.

    Only demote a note when a distilled page clearly out-scores it (>= 2x). A
    note that is the *only* hit, or the strongest hit, is left exactly where
    term matching put it: demoting those costs real recall, because the detail
    lives nowhere else. Measured on a 14-case real-vault gold set this lifts
    recall@1 from 0.714 to 0.786 and MRR from 0.857 to 0.893 while recall@3
    stays at 1.000; a flat raw penalty traded recall@3 away for the same gain.

    ``demotions`` collects the score each raw candidate had before it was
    tucked under a distilled page.
    """
    scored = [c for c in scored if c["score"] > 0]
    distilled = [c for c in scored if not c["page"].startswith("_raw/")]
    if not distilled:
        return _sort_candidates(scored)
    best_distilled = max(c["score"] for c in distilled)
    rivals = term_sets(distilled)
    ordered = []
    for candidate in scored:
        if best_distilled > 0 and candidate["page"].startswith("_raw/"):
            before = candidate["score"]
            candidate = demote_raw_candidate_against(candidate, rivals)
            if demotions is not None and candidate["score"] != before:
                demotions[candidate["page"]] = before
        ordered.append(candidate)
    return _sort_candidates(ordered)


def _sort_candidates(scored: list[dict]) -> list[dict]:
    return sorted(scored, key=lambda x: (-x["score"], -x["in_degree"]))


# ---------------------------------------------------------------------------
# Multi-hop path finding (BFS)
# ---------------------------------------------------------------------------

def find_path(
    index: dict[str, dict],
    source_slug: str,
    target_slug: str,
    max_depth: int = 4,
) -> list[str] | None:
    """Shortest wikilink path from source to target (undirected).

    Delegates to `graph_analysis.shortest_path` so there is exactly one BFS
    implementation in the codebase; `max_depth` bounds the result length.
    """
    if source_slug not in index or target_slug not in index:
        return None
    outgoing = {slug: list(entry["out_links"]) for slug, entry in index.items()}
    path = shortest_path(outgoing, source_slug, target_slug)
    if path is None or len(path) - 1 > max_depth:
        return None
    return path


# ---------------------------------------------------------------------------
# Query classification
# ---------------------------------------------------------------------------

_PATH_PATTERNS = re.compile(
    r"how (?:is|are|does) (.+?) (?:connected|related|linked) to (.+?)[\?]?$"
    r"|trace (?:the )?(?:chain|path) from (.+?) to (.+?)[\?]?$"
    r"|what connects (.+?) (?:to|and) (.+?)[\?]?$",
    re.IGNORECASE,
)

# Only the NEGATED forms are gap questions. "what do I know about X" is the
# canonical plain lookup (it's the phrasing the wiki-query skill documents), and
# an earlier `(?:do|don'?t) I (?:not )?know` matched it too, sending ordinary
# retrieval down the gap branch.
_GAP_PATTERNS = re.compile(
    r"what don'?t I know about|what do I not know about"
    r"|what.?s missing|what gaps|open questions",
    re.IGNORECASE,
)

#: Prefix stripped off a gap question before its terms are extracted.
_GAP_PREFIX_RE = re.compile(
    r"what (?:do|don'?t) I (?:not )?know about|what.?s missing", re.IGNORECASE
)

_LIST_PATTERNS = re.compile(
    r"(?:list|show|find|give me) (?:all|every|pages about)",
    re.IGNORECASE,
)

# --- Structural intents ----------------------------------------------------
# Questions about the SHAPE of the vault. Each maps to one graph algorithm.
# Only `bridges` needs betweenness (the one expensive metric), so the rest
# stay as cheap as an ordinary lookup.

#: "what breaks if I delete X" / "what depends on X" -> incoming blast radius
_IMPACT_PATTERNS = re.compile(
    r"what (?:would )?breaks?(?: if I (?:delete|remove|rename))?\s+(.+?)[\?]?$"
    r"|what (?:pages? )?(?:depends?|relies) on\s+(.+?)[\?]?$"
    r"|(?:the )?blast radius (?:of|for)\s+(.+?)[\?]?$"
    r"|what (?:links|points) to\s+(.+?)[\?]?$"
    r"|what(?:'s| is) affected by\s+(.+?)[\?]?$",
    re.IGNORECASE,
)

#: highest betweenness — the pages holding the graph together
_BRIDGE_PATTERNS = re.compile(
    r"bridge pages?|which pages? bridge|what bridges"
    r"|would (?:fragment|split|disconnect)|load.bearing|cross.commun\w+|cut vertex|articulation",
    re.IGNORECASE,
)

#: highest degree — the anchor concepts
_HUB_PATTERNS = re.compile(
    r"what(?:'s| is) central|most connected|most.linked|top hubs?|hub pages?"
    r"|god nodes?|anchor pages?|most important pages?|what are my (?:main|core) (?:topics|concepts)",
    re.IGNORECASE,
)

#: community detection + cohesion
_CLUSTER_PATTERNS = re.compile(
    r"what clusters|what communit\w+|how is my (?:vault|wiki) (?:organi[sz]ed|structured)"
    r"|cluster cohesion|fragmented (?:clusters?|topics?)|vault structure",
    re.IGNORECASE,
)

#: cross-community edges ranked by unexpectedness
_SURPRISE_PATTERNS = re.compile(
    r"surprising connections?|unexpected (?:links?|connections?)|non.obvious (?:links?|connections?)",
    re.IGNORECASE,
)

_STRUCTURAL = (
    ("impact", _IMPACT_PATTERNS),
    ("bridges", _BRIDGE_PATTERNS),
    ("hubs", _HUB_PATTERNS),
    ("clusters", _CLUSTER_PATTERNS),
    ("surprising", _SURPRISE_PATTERNS),
)


# Trailing punctuation to strip off extracted terms. A question mark left on a
# token means it can never match a title, tag or summary.
_TERM_PUNCT = "?,.'\""

# Function words dropped from the "direct" fallback query terms. English is the
# primary vault language, but German/French/Spanish words are common enough in
# mixed-language questions that leaving them in feeds noise straight into
# `_score()` (a short function word can prefix-match inside an unrelated
# longer word). Not exhaustive — vault-language-aware stop words are future
# work — just enough to cover the common short pronouns/articles/prepositions.
_STOP_WORDS = {
    "what", "the", "a", "an", "is", "are", "how", "does", "do", "in", "of",
    "to", "for", "and", "or",
    # German
    "was", "wie", "ich", "der", "die", "das", "den", "dem", "des", "ein",
    "eine", "einer", "einem", "einen", "ist", "sind", "über", "und", "oder",
    "für", "auf", "mit", "im",
    # French
    "que", "qui", "quoi", "comment", "le", "la", "les", "un", "une", "des",
    "est", "sont", "sur", "pour", "et", "ou", "dans",
    # Spanish
    "qué", "que", "cómo", "el", "la", "los", "las", "un", "una", "es", "son",
    "para", "por", "en", "sobre",
}

# The same for the bigrams a CJK run yields. Chinese has no words to drop
# before bigramming, and the bigrams that carry no topic are function words
# and the junctions around them ("我要的是" → 我要/要的/的是). No frequency
# rule finds them — measured at 0–4% of one vault's pages, below the topical
# words — they are a property of the language, like "the" and "about". Query
# terms only: a page's own fields are never filtered. Shared with
# `context_pack.recall_brief`, so both query paths drop the same bigrams.
CJK_STOP_BIGRAMS = frozenset({
    "我们", "你们", "他们", "它们", "自己", "大家", "这个", "那个", "这些", "那些", "这里", "那里",
    "哪个", "哪些", "哪里", "什么", "为什", "怎么", "如何", "多少", "是否", "能否", "能不", "可不",
    "一样", "一下", "一些", "一点", "一个", "两个", "三个", "不是", "没有", "不能", "不要", "不会", "不用",
    "可以", "可能", "应该", "需要", "必须", "一定", "确定", "完全", "全部", "所有", "已经", "还是",
    "就是", "这是", "那是", "但是", "因为", "所以", "如果", "虽然", "然后", "而且", "或者", "以及",
    "还有", "只是", "只有", "除了", "关于", "对于", "由于", "通过", "进行", "开始", "继续", "出来",
    "起来", "看着", "觉得", "知道", "主要", "其实", "例如", "比如", "当然", "目前", "现在", "之后",
    "之前", "以后", "以前", "时候", "情况", "方面", "东西", "地方", "一起", "真的", "我要", "你要",
    "的话", "是的", "的是", "要的", "就要", "还要", "我就", "你就", "就在", "就有", "就会", "就能",
    "说是", "来着",
})


def _split_terms(text: str) -> list[str]:
    """Split on whitespace, strip surrounding punctuation, drop empties."""
    return [t for t in (w.strip(_TERM_PUNCT) for w in text.split()) if t]


def _is_cjk(char: str) -> bool:
    """True for a CJK ideograph, where spaces never delimit words."""
    code = ord(char)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0x3040 <= code <= 0x30FF
        or 0xAC00 <= code <= 0xD7AF
    )


#: The exact ranges `_is_cjk` accepts, as one character class, so `script_runs`
#: can split a word in a single C-level regex pass instead of a Python loop
#: over its characters.
_CJK_RUN_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+)")


def script_runs(word: str) -> list[tuple[bool, str]]:
    """Split *word* into maximal CJK and non-CJK runs: ``fork原仓库`` is two.

    Chinese technical writing mixes scripts without spaces ("stop钩子",
    "MCP检索"). Judging a whole word by its first character made
    "fork原仓库最新的代码记得合并" one Latin term — no bigram, no match —
    and bigrammed "钩子stop" across the boundary ("子s", "st"). The one
    place both query paths ask, so they cannot drift apart on this.
    """
    if word.isascii():
        return [(False, word)]
    runs: list[tuple[bool, str]] = []
    # re.split with a capturing group returns [non-cjk, cjk, non-cjk, ...]:
    # odd positions are the maximal CJK runs, even positions the gaps.
    for index, part in enumerate(_CJK_RUN_RE.split(word)):
        if part:
            runs.append((bool(index % 2), part))
    return runs


def _cjk_bigrams(word: str) -> list[str]:
    """Bigrams over every maximal CJK run inside *word*; mixed text keeps its runs apart."""
    grams: list[str] = []
    run = ""
    for char in word:
        if _is_cjk(char):
            run += char
        else:
            if run:
                grams.extend(run[i : i + 2] for i in range(len(run) - 1))
                if len(run) == 1:
                    grams.append(run)
                run = ""
    if run:
        grams.extend(run[i : i + 2] for i in range(len(run) - 1))
        if len(run) == 1:
            grams.append(run)
    return grams


def classify_query(
    question: str, report: dict[str, Any] | None = None
) -> tuple[str, list[str]]:
    """Return (answer_type, extracted_terms).

    answer_type: "path" | "impact" | "bridges" | "hubs" | "clusters"
                 | "surprising" | "gap" | "list" | "direct"

     CJK text has no spaces to split on, so CJK runs are extracted as
     character bigrams. ``report`` (for direct questions) lists every word
     of the question and what became of it: the terms it yielded, or why it
     was dropped.
    """
    m = _PATH_PATTERNS.search(question)
    if m:
        groups = [g for g in m.groups() if g]
        terms = groups[:2] if len(groups) >= 2 else [question]
        return "path", terms

    for name, pattern in _STRUCTURAL:
        sm = pattern.search(question)
        if sm:
            captured = [g for g in sm.groups() if g]
            if name == "impact" and not captured:
                continue  # "what breaks" with no subject isn't an impact query
            return name, (captured[:1] if captured else [])

    if _GAP_PATTERNS.search(question):
        # Extract what the gap is about
        terms = _split_terms(_GAP_PREFIX_RE.sub("", question))
        return "gap", terms

    if _LIST_PATTERNS.search(question):
        terms = _split_terms(re.sub(r"(?:list|show|find|give me) (?:all|every|pages about)", "", question, flags=re.IGNORECASE))
        return "list", terms

    # Default: extract meaningful terms (drop stop words); CJK runs yield bigrams,
    # since an unsegmented Chinese sentence is one "word" to str.split().
    # `report` (what `--explain` reads) says what became of every word.
    terms = []
    for raw in question.split():
        word = raw.strip(_TERM_PUNCT)
        if not word:
            continue
        grams = _cjk_bigrams(word)
        if grams:
            # A word with CJK in it yields both: bigrams of its CJK runs, and
            # its Latin runs under the Latin rules. Dropping the Latin half
            # lost "fork" from "fork原仓库…" and "stop" from "stop钩子". The
            # bigrams that are function words go the way English ones do.
            kept = [gram for gram in grams if gram not in CJK_STOP_BIGRAMS]
            dropped: list[dict[str, str]] = [
                {"word": gram, "why": "a stop word"} for gram in grams if gram in CJK_STOP_BIGRAMS
            ]
            for cjk, run in script_runs(word):
                if cjk:
                    continue
                if run.lower() in _STOP_WORDS:
                    dropped.append({"word": run, "why": "a stop word"})
                elif len(run) <= 2:
                    dropped.append({"word": run, "why": "shorter than 3 letters"})
                else:
                    kept.append(run)
            terms.extend(kept)
            seen: dict[str, Any] = {"word": word, "terms": kept}
            if dropped:
                seen["dropped_parts"] = dropped
        elif word.lower() in _STOP_WORDS:
            seen = {"word": word, "dropped": "a stop word"}
        elif len(word) <= 2:
            seen = {"word": word, "dropped": "shorter than 3 letters"}
        else:
            terms.append(word)
            seen = {"word": word, "terms": [word]}
        if report is not None:
            report.setdefault("words", []).append(seen)
    return "direct", terms


# ---------------------------------------------------------------------------
# Structural answers (graph shape, not page content)
# ---------------------------------------------------------------------------

def _outgoing_from_index(index: dict[str, dict]) -> dict[str, list[str]]:
    return {slug: list(entry["out_links"]) for slug, entry in index.items()}


def _page_named(index: dict[str, dict], name: str) -> str | None:
    """The one page titled `name`, else the one page with that alias. None when several share it."""
    wanted = name.casefold()
    for names in (lambda e: [e["title"]], lambda e: e["aliases"]):
        hits = [slug for slug, entry in index.items() if wanted in (n.casefold() for n in names(entry))]
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def _resolve_page(index: dict[str, dict], term: str) -> str | None:
    """Resolve a free-text page reference to a slug: file name, title, alias, then ranking."""
    bare = term.strip().strip("`\"'.,")
    for candidate in (term, bare):
        slug = _node_for(index, candidate)
        if slug in index:
            return slug
    named = _page_named(index, bare)
    if named:
        return named
    cands = rank_candidates(index, [term], top_n=1)
    return cands[0]["slug"] if cands else None


def _structural_answer(
    vault: Path,
    index: dict[str, dict],
    answer_type: str,
    terms: list[str],
    top_n: int,
) -> dict[str, Any] | None:
    """Answer a question about the shape of the graph.

    Returns None when the question named a page that can't be resolved, so the
    caller can fall back to ordinary retrieval.
    """
    from obsidian_wiki import graph_analysis as ga

    outgoing = _outgoing_from_index(index)

    if answer_type == "impact":
        if not terms:
            return None
        seed = _resolve_page(index, terms[0])
        if seed is None:
            return None
        hits = ga.neighborhood(outgoing, seed, depth=2, direction="in")
        direct = [h["page"] for h in hits if h["depth"] == 1]
        return {
            "intent": "impact",
            "seed": seed,
            "direct_dependents": direct,
            "transitive_dependents": [h["page"] for h in hits if h["depth"] == 2],
            "total": len(hits),
            "note": (
                f"{len(direct)} pages link directly to `{seed}`, "
                f"{len(hits)} within 2 incoming hops (excluding `{seed}` itself)."
            ),
        }

    if answer_type == "bridges":
        # The only intent that needs betweenness — cached on disk by topology.
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        bridges = ga.bridge_pages(outgoing, communities, top_n=min(top_n, 10), vault=vault)
        labels = _community_labels(index, communities)
        for b in bridges:
            b["label"] = labels.get(b["community"], "")
            b["connects_labels"] = [labels.get(c, str(c)) for c in b["connects"]]
        return {
            "intent": "bridges",
            "bridges": bridges,
            "note": "Ranked by betweenness centrality — removing a high scorer fragments the vault.",
        }

    if answer_type == "hubs":
        gods = ga.god_nodes(outgoing, top_n=min(top_n, 10))
        for g in gods:
            g["title"] = index.get(g["page"], {}).get("title", g["page"])
        return {
            "intent": "hubs",
            "hubs": gods,
            "note": "Ranked by total degree (incoming + outgoing wikilinks).",
        }

    if answer_type == "clusters":
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        labels = _community_labels(index, communities)
        out = []
        for i, comm in enumerate(communities):
            cohesion = ga.cohesion_score(outgoing, comm)
            out.append({
                "id": i,
                "label": labels.get(i, f"cluster-{i}"),
                "size": len(comm),
                "cohesion": cohesion,
                "fragmented": bool(cohesion < 0.15 and len(comm) >= 5),
                "pages": sorted(comm)[:12],
            })
        return {
            "intent": "clusters",
            "clusters": out,
            "note": "cohesion = actual links / possible links inside the cluster; < 0.15 with 5+ pages is fragmented.",
        }

    if answer_type == "surprising":
        communities = ga.detect_communities(outgoing)
        communities.sort(key=lambda c: -len(c))
        labels = _community_labels(index, communities)
        items = ga.surprising_connections(outgoing, communities, top_n=min(top_n, 10))
        node_comm = {n: i for i, c in enumerate(communities) for n in c}
        for it in items:
            source_cluster = node_comm.get(it["source"])
            target_cluster = node_comm.get(it["target"])
            it["source_cluster"] = labels.get(source_cluster, "") if source_cluster is not None else ""
            it["target_cluster"] = labels.get(target_cluster, "") if target_cluster is not None else ""
        return {
            "intent": "surprising",
            "connections": items,
            "note": "Cross-cluster links, rarest first; one per cluster pair before any pair repeats.",
        }

    return None


def _community_labels(index: dict[str, dict], communities: list[set[str]]) -> dict[int, str]:
    """Label each community by its most common tag, kept unique."""
    labels: dict[int, str] = {}
    taken: set[str] = set()
    for i, comm in enumerate(communities):
        freq: dict[str, int] = {}
        for slug in comm:
            for tag in index.get(slug, {}).get("tags", []):
                if not tag.startswith("visibility/"):
                    freq[tag] = freq.get(tag, 0) + 1
        if freq:
            ranked = sorted(freq, key=lambda t: (-freq[t], t))
            label = ranked[0]
            if label in taken:
                label = next(
                    (f"{ranked[0]}/{a}" for a in ranked[1:] if f"{ranked[0]}/{a}" not in taken),
                    f"{ranked[0]}/{sorted(comm)[0]}",
                )
        else:
            label = f"cluster-{i}"
        labels[i] = label
        taken.add(label)
    return labels


# ---------------------------------------------------------------------------
# Main query entry point
# ---------------------------------------------------------------------------

def _temporal_fields(entry: dict) -> dict[str, str]:
    """Event-time fields for a candidate, omitted entirely when unset.

    Keeping them out of the payload when a page doesn't use them means the
    `graph-query` JSON is byte-identical to before on a vault that hasn't
    opted in, and an agent only ever sees a `superseded_by` that exists.
    """
    return {
        key: entry[key]
        for key in ("valid_from", "valid_until", "superseded_by")
        if entry.get(key)
    }


def query(
    vault: Path,
    question: str,
    *,
    top_n: int = 8,
    max_should_read: int = 3,
    as_of: Any = None,
    include_historical: bool = False,
    path_prefix: str = "",
    include_raw: bool = True,
    public_only: bool = False,
    explain: bool = False,
    explain_page: str = "",
    index: dict[str, dict] | None = None,
    ranker: Callable[[str, set[str]], list[str] | None] | None = None,
) -> dict[str, Any]:
    """Answer `question` from the vault index.

    `ranker(prefix, paths)` may replace the word ranking: it gets the pages
    this query could return and gives page paths back, best first, or None to
    keep the built-in ranking. It only orders: a path outside `paths` is
    dropped. A structural graph answer is complete, so the ranker is not used.
    """
    top_n = max(0, top_n)
    max_should_read = max(0, max_should_read)
    if index is None:
        index = build_index(vault, include_raw=include_raw, public_only=public_only)
    prefix = path_prefix.strip().strip("/")
    if not index:
        result: dict[str, Any] = {
            "scope": {
                "path_prefix": prefix or None,
                "searched": 0,
                "indexed": 0,
                "public_only": public_only,
            },
            "answer_type": "direct",
            "candidates": [],
            "path": [],
            "god_nodes_relevant": [],
            "should_read": [],
            "index_only": True,
            "temporal": {
                "as_of": None,
                "include_historical": include_historical,
                "retrievable": 0,
                "excluded_historical": 0,
            },
            "note": "Vault appears empty.",
        }
        if explain:
            result["explain"] = _explain_result(
                question=question, answer_type="direct", report={}, terms=[], vault=vault,
                index={}, current={}, retrievable={}, prefix=prefix, include_raw=include_raw,
                trace={"rows": [], "ranked": {}, "scored_pages": 0, "top_n": top_n},
                required_matches=0, strong_pages=set(), candidates=[], reading_limit=0,
                should_read=[], reading_skipped={}, graph_answer=None, index_only=True,
                page=explain_page,
                why_index_only="the vault has no page to search",
            )
        return result

    report: dict[str, Any] = {}
    answer_type, terms = classify_query(question, report)
    terms = list(dict.fromkeys(terms))
    # Hubs, bridges, impact and path questions walk the whole graph, so with a folder
    # scope they would hand back pages from outside it. Scoped queries are ranked search only.
    if prefix and answer_type != "direct":
        answer_type = "direct"

    # Event-time filter. Pages whose claims no longer hold drop out of
    # retrieval but stay in the graph, so nothing is lost and `--as-of` can
    # bring them back. `parse_date` raises on a malformed `as_of`, which is
    # the caller's typo and should not be swallowed.
    # Default "today" follows the vault calendar, while the reported `as_of`
    # stays null unless the caller supplied a date.
    as_of_date = parse_date(as_of) if isinstance(as_of, str) else as_of
    when = as_of_date
    if when is None and not include_historical:
        try:
            tz = clock.wiki_timezone(vault)
        except clock.TimezoneError:
            tz = None  # a typo'd `timezone:` is lint's to report; retrieval keeps answering on UTC
        when = parse_date(clock.today(tz))
    current = index if include_historical else current_pages(index, when)
    # The temporal counts describe the whole vault; the folder scope narrows only what is ranked.
    temporal = {
        "as_of": as_of_date.isoformat() if as_of_date else None,
        "include_historical": include_historical,
        "retrievable": len(current),
        "excluded_historical": len(index) - len(current),
    }
    retrievable = current
    if prefix:  # a folder, matched on a path boundary so `projects/a` never matches `projects/ab`
        retrievable = {s: e for s, e in current.items() if e["path"] == prefix or e["path"].startswith(prefix + "/")}

    # God nodes relevant to the query. Degree comes from the whole graph (a
    # hub is a hub regardless of what is current), the emitted list does not.
    degree = {s: len(e["in_links"]) + len(e["out_links"]) for s, e in index.items()}
    god_slugs = sorted(degree, key=lambda s: -degree[s])[:10]
    term_set = {t.lower() for t in terms} | {t.lower() for t in cjk_split(terms)}
    god_relevant = [
        index[s]["path"] for s in god_slugs
        if s in retrievable
        and any(
            any(t in name.lower() for name in (index[s]["title"], *index[s]["aliases"]))
            or t in " ".join(index[s]["tags"]).lower()
            for t in term_set
        )
    ][:5]

    path_result: list[str] = []
    if answer_type == "path" and len(terms) >= 2:
        src_slug = _resolve_page(index, terms[0])
        tgt_slug = _resolve_page(index, terms[1])
        raw_path = find_path(index, src_slug, tgt_slug) if src_slug and tgt_slug else None
        if raw_path:
            path_result = [index[s]["path"] for s in raw_path if s in index]

    # --- Structural intents ------------------------------------------------
    # Answered entirely from the graph, so `index_only` is true and the agent
    # never opens a page. Everything here is cheap except `bridges`, which
    # needs betweenness and therefore goes through the on-disk cache.
    graph_answer: dict[str, Any] | None = None
    if answer_type in ("impact", "bridges", "hubs", "clusters", "surprising"):
        graph_answer = _structural_answer(vault, index, answer_type, terms, top_n)
        if graph_answer is None:
            answer_type = "direct"   # couldn't resolve the subject — fall back

    # `trace` is what `--explain` reads: the ranking records itself while it runs.
    trace: dict[str, Any] | None = {} if explain else None
    ranked = None
    if ranker is not None and graph_answer is None:  # a structural answer is complete; nothing to rank
        ranked = ranker(prefix, {e["path"] for e in retrievable.values()})
    if ranked is None:
        candidates = rank_candidates(retrievable, terms, top_n=top_n, trace=trace)
    else:
        # Scored as usual, zeros included, so the reply keeps its shape; the order is the ranker's.
        by_path = {c["page"]: c for c in _scored(retrievable, terms)}
        candidates = [by_path[p] for p in dict.fromkeys(ranked) if p in by_path][:top_n]
        if trace is not None:
            _trace_ranking(trace, candidates, retrievable, terms, top_n, {})

    # Structural answers are computed from the graph. A lexical summary is
    # retrieval metadata, not proof that a multi-term question is answered:
    # the details may exist only in the body, so direct queries keep reading.
    index_only = graph_answer is not None

    distinct_terms = {term.lower() for term in terms}
    required_matches = min(MIN_MATCHED_TERMS, len(distinct_terms))
    strong_pages = {
        c["page"] for c in candidates
        if len(c.get("matched_terms") or ()) >= required_matches
    }
    if ranked is not None:
        strong_pages.update(c["page"] for c in candidates)
    should_read: list[str] = []
    reading_skipped: dict[str, str] = {}
    limit = 0
    if ranked is not None:
        # The ranker's order is the answer: a zero-score page it named is still
        # a page to read, and body-deduplication would drop it for sharing a
        # stub body with a stronger hit.
        should_read = [c["page"] for c in candidates[:max_should_read]]
        limit = max_should_read
    elif not index_only:
        reading_candidates = [c for c in candidates if c["page"] in strong_pages]
        if path_result:
            by_page = {c["page"]: c for c in candidates}
            path_candidates = rank_candidates(index, [], top_n=len(index))
            by_page.update({c["page"]: c for c in path_candidates})
            reading_candidates.extend(
                by_page[page] for page in path_result if page in by_page
            )
        limit = max_should_read + (2 if path_result else 0)
        should_read = _distinct_reading_list(reading_candidates, limit, reading_skipped if explain else None)
    index_only = graph_answer is not None or (bool(candidates) and not should_read)

    result = {
        # What this answer searched, so an agent can tell "nothing there" from "looked in the wrong place".
        "scope": {
            "path_prefix": prefix or None,
            "searched": len(retrievable),
            "indexed": len(index),
            "public_only": public_only,
        },
        "answer_type": answer_type,
        "candidates": [
            {
                "page": c["page"],
                "title": c["title"],
                # Says why the page came back when the question used its other name.
                **({"aliases": index[c["slug"]]["aliases"]} if index[c["slug"]]["aliases"] else {}),
                "score": round(c["score"], 2),
                "summary": c["summary"],
                "tier": c["tier"],
                # A hit from `_raw/` is the original rough note, not a distilled
                # page — the agent should prefer to promote or read the canonical
                # page, and treat this one as evidence for where the detail lives.
                "raw": c["page"].startswith("_raw/"),
                **_temporal_fields(index[c["slug"]]),
            }
            for c in candidates
        ],
        "path": path_result,
        "god_nodes_relevant": god_relevant,
        "should_read": should_read,
        "index_only": index_only,
        "graph": graph_answer,
        "temporal": temporal,
        "stats": {
            "indexed_pages": len(index),
            "query_terms": terms,
        },
    }
    if explain:
        why_index_only = None
        if graph_answer is not None:
            why_index_only = f"a structural answer ({answer_type}): read from the graph, no page is opened"
        elif candidates and not should_read:
            why_index_only = (
                f"no candidate matched as many distinct terms as should_read requires ({required_matches})"
            )
        result["explain"] = _explain_result(
            question=question, answer_type=answer_type, report=report, terms=terms, vault=vault,
            index=index, current=current, retrievable=retrievable, prefix=prefix,
            include_raw=include_raw, trace=trace if trace is not None else {}, required_matches=required_matches,
            strong_pages=strong_pages, candidates=candidates, reading_limit=limit,
            should_read=should_read, reading_skipped=reading_skipped, graph_answer=graph_answer,
            index_only=index_only, page=explain_page, why_index_only=why_index_only,
        )
    return result


_TERMS_NOTE = (
    "CJK runs match as character bigrams; a body is never scored, so a page is found "
    "through its title, tags and summary alone"
)


def _explain_result(
    *,
    question: str,
    answer_type: str,
    report: dict[str, Any],
    terms: list[str],
    vault: Path,
    index: dict[str, dict],
    current: dict[str, dict],
    retrievable: dict[str, dict],
    prefix: str,
    include_raw: bool,
    trace: dict[str, Any],
    required_matches: int,
    strong_pages: set[str],
    candidates: list[dict],
    reading_limit: int,
    should_read: list[str],
    reading_skipped: dict[str, str],
    graph_answer: dict[str, Any] | None,
    index_only: bool,
    page: str,
    why_index_only: str | None,
) -> dict[str, Any]:
    """Why this answer came out as it did: the terms, the scope, the ranking, the gates, the reading list.

    Everything here was recorded by the code that produced the answer. An
    explanation rebuilt afterwards could describe a different ranking than
    the one the caller got.
    """
    rows = []
    for row in trace.get("rows", []):
        name = row["page"]
        if name in should_read:
            outcome, detail = "read", f"position {should_read.index(name) + 1} of should_read"
        elif graph_answer is not None:
            outcome, detail = "not read", "structural answer: no page is opened"
        elif name in reading_skipped:
            outcome, detail = "not read", reading_skipped[name]
        elif not row["in_top"]:
            outcome, detail = "not read", f"rank {row['rank']}, below the top {trace['top_n']} (--top)"
        else:
            outcome, detail = "not read", (
                f"matches only {len(row['matched'])} term{'s' if len(row['matched']) != 1 else ''}; "
                f"should_read requires at least {required_matches}"
            )
        rows.append({**row, "score": round(row["score"], 2), "outcome": outcome, "outcome_detail": detail})
    words = report.get("words") or []
    explain: dict[str, Any] = {
        "question": question,
        "answer_type": answer_type,
        "terms": {
            "used": list(terms),
            "words": words,
            "dropped": [{"word": word["word"], "why": word["dropped"]} for word in words if "dropped" in word]
                      + [part for word in words for part in word.get("dropped_parts", [])],
            "note": _TERMS_NOTE,
        },
        "scope": {
            "indexed": len(index),
            "retrievable": len(current),
            "historical_excluded": len(index) - len(current),
            "path_prefix": prefix or None,
            "searched": len(retrievable),
            "raw_included": include_raw,
        },
        "ranking": {
            "scored_pages": trace.get("scored_pages", 0),
            "top_n": trace.get("top_n", 0),
            "rows": rows,
        },
        "gates": {
            "terms_required": required_matches,
            "strong_pages": sorted(strong_pages),
            "index_only": index_only,
            "why_index_only": why_index_only,
        },
        "reading": {
            "limit": reading_limit or None,
            "list": list(should_read),
            "skipped": [{"page": name, "reason": reason} for name, reason in reading_skipped.items()],
        },
    }
    if page:
        explain["page"] = _explain_page(
            page, vault=vault, index=index, current=current, retrievable=retrievable, prefix=prefix,
            include_raw=include_raw, terms=terms, trace=trace, required_matches=required_matches,
            should_read=should_read, reading_skipped=reading_skipped, graph_answer=graph_answer,
        )
    return explain


def _explain_page(
    ref: str,
    *,
    vault: Path,
    index: dict[str, dict],
    current: dict[str, dict],
    retrievable: dict[str, dict],
    prefix: str,
    include_raw: bool,
    terms: list[str],
    trace: dict[str, Any],
    required_matches: int,
    should_read: list[str],
    reading_skipped: dict[str, str],
    graph_answer: dict[str, Any] | None,
) -> dict[str, Any]:
    """Account for one page: why it is in the answer, or which rule kept it out.

    The rules are checked in the order the query applies them, so the first
    one that applies is the reason, not the most interesting one.
    """
    wanted = ref.strip().strip("/").replace("\\", "/")
    slug = next((s for s, e in index.items() if e["path"] in (wanted, wanted + ".md")), None)
    if slug is None:
        stem = Path(wanted).name.removesuffix(".md").lower()
        slug = next((s for s, e in index.items() if Path(e["path"]).stem.lower() == stem), None)
    verdict: dict[str, Any] = {"ref": ref, "page": index[slug]["path"] if slug else None,
                               "verdict": "", "detail": ""}
    if slug is None:
        verdict["verdict"] = "not indexed"
        target = vault / (wanted if wanted.endswith(".md") else wanted + ".md")
        if wanted.startswith("_raw/") and not include_raw:
            verdict["detail"] = "rough notes under _raw/ are left out of this search (--skip-raw)"
        elif any(part in SKIP_DIRS for part in Path(wanted).parts):
            verdict["detail"] = "a folder the index does not read"
        elif target.is_file():
            verdict["detail"] = (
                "the file is in the vault but the index does not take it for a page "
                "(see `obsidian-wiki lint`)"
            )
        else:
            verdict["detail"] = "no page of that name in the vault"
        return verdict
    entry = index[slug]
    pairs = _cjk_pairs(terms)
    if slug not in current:
        fields = _temporal_fields(entry)
        until = fields.get("valid_until")
        by = fields.get("superseded_by")
        because = f"superseded by {by}" if by else (f"valid until {until}" if until else "no longer current")
        verdict["verdict"] = "historical"
        verdict["detail"] = (
            f"its claims no longer hold today ({because}); --include-historical or --as-of DATE brings it back"
        )
        return verdict
    if slug not in retrievable:
        verdict["verdict"] = "out of scope"
        verdict["detail"] = f"outside the folder --path-prefix {prefix}/ limits the search to"
        return verdict
    parts = _score_parts(slug, entry, terms, pairs)
    verdict.update(score=round(parts["score"], 2), hits=parts["hits"],
                   matched=sorted(_matched_terms(entry, terms, pairs)))
    place = trace.get("ranked", {}).get(entry["path"])
    if place is None:
        verdict["verdict"] = "no match"
        verdict["detail"] = (
            "none of the query terms occur in its title, tags or summary; a body is never scored, "
            "so the words have to be in the summary for the page to be found"
        )
        return verdict
    verdict["rank"] = place["rank"]
    name = entry["path"]
    if name in should_read:
        verdict["verdict"] = "read"
        verdict["detail"] = f"position {should_read.index(name) + 1} of should_read"
    elif graph_answer is not None:
        verdict["verdict"] = "not read"
        verdict["detail"] = "structural answer: no page is opened"
    elif name in reading_skipped:
        verdict["verdict"] = "not read"
        verdict["detail"] = reading_skipped[name]
    elif not place["in_top"]:
        verdict["verdict"] = "cut"
        verdict["detail"] = f"below the top {trace['top_n']} (--top); raise --top to see it among the candidates"
    else:
        verdict["verdict"] = "not read"
        verdict["detail"] = (
            f"matches only {len(verdict['matched'])} term{'s' if len(verdict['matched']) != 1 else ''}; "
                f"should_read requires at least {required_matches}"
        )
    return verdict
