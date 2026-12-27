"""Vault lint checks for wiki structure and metadata hygiene."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection
from pathlib import Path
from typing import Any, Optional

from obsidian_wiki.cache import _iter_entries, _load_manifest, check_sources
from obsidian_wiki.graph_analysis import _page_slug as graph_page_slug
from obsidian_wiki.graph_analysis import iter_raw_pages as iter_graph_raw_pages
from obsidian_wiki.graph_analysis import iter_pages as iter_graph_pages
from obsidian_wiki.links import PageIndex, strip_code
from obsidian_wiki.provenance import (
    archive_wikilink_relpath,
    archived_names,
    citation_issues,
    clip_url_index,
    expected_snapshots_for_page,
    invert_pages,
    parse_snapshots_field,
)
from obsidian_wiki.vault import SKIP_DIRS as VAULT_SKIP_DIRS
from obsidian_wiki.vault import (
    _NESTED_FRONTMATTER_RE,
    iter_instruction_files,
    iter_md,
    iter_md_with_rel,
    okignore_patterns,
    okignored,
    rel_posix,
    split_frontmatter,
)
from obsidian_wiki.temporal import (
    SUPERSEDED_FIELD,
    YAML_NULLS,
    superseded_target,
    validity_window,
)
from obsidian_wiki.trust import (
    ALLOWED_LIFECYCLES,
    TRUST_LEDGER_RELATIVE_PATH,
    check_lifecycle_transitions,
    check_trust_ledger,
    validate_trust_metadata,
)

#: Tool state (`_meta`, `_readouts`) lives in `vault.SKIP_DIRS`, shared with
#: every other reader. `_bootstrap` is different: those are installed copies of
#: skills and instructions, so they *are* graph pages — `duplicate_stems` reads
#: them through `iter_graph_pages` and must keep doing so — but they are not
#: authored knowledge, so the page-health rules leave them alone.
SKIP_DIRS = VAULT_SKIP_DIRS | {"_bootstrap"}
REQUIRED_FRONTMATTER = (
    "title",
    "category",
    "tags",
    "sources",
    "created",
    "updated",
)
# Introduced by the trust-ledger rollout (#28, #132). Legacy pages that predate
# the schema are missing these by construction; enforcement is staged behind
# lint_vault's strict_trust switch so upgrading obsidian-wiki doesn't fail-close
# every pre-existing page until a vault owner explicitly opts into strict mode
# after a backfill/review pass.
TRUST_REQUIRED_FRONTMATTER = (
    "base_confidence",
    "lifecycle",
)
RESERVED_PAGE_STEMS = frozenset({"index", "log", "hot", "_insights"})
# Obsidian's renderer runs out of heap opening a Markdown file of roughly 1-2 MB
# and the window goes blank (#311: ~900 KB opened, ~2 MB crashed). No wiki page
# should come near this; it catches raw conversions written as one page.
OVERSIZED_PAGE_BYTES = 1_000_000
ALLOWED_RELATIONSHIP_TYPES = frozenset(
    {"extends", "implements", "contradicts", "derived_from", "uses", "replaces", "related_to"}
)

_FIELD_RE = re.compile(r"^([A-Za-z_][\w-]*):", re.MULTILINE)


def missing_frontmatter_fields(frontmatter: str) -> list[str]:
    """The required keys a frontmatter block does not name, in REQUIRED_FRONTMATTER order.

    The one rule for "which keys must a page's header carry": this lint's
    `missing_frontmatter` finding and the write tools' warning both read it, so
    a page the writer lets through is reported in the same words lint uses.
    """
    present = set(_FIELD_RE.findall(frontmatter))
    return [field for field in REQUIRED_FRONTMATTER if field not in present]


_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+?)(?:[|#][^\]]*?)?\]\]")
# `[[page#Heading]]` / `[[page#^block-id]]`: the page target and the anchor after the first `#`.
_ANCHOR_LINK_RE = re.compile(r"\[\[([^\]|#]*?)#([^\]|]+?)(?:\|[^\]]*)?\]\]")
_HEADING_TEXT_RE = re.compile(r"^ {0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)
_BLOCK_ID_RE = re.compile(r"\s\^([\w-]+)[ \t]*$", re.MULTILINE)


def _norm_anchor(text: str) -> str:
    """Obsidian matches headings ignoring case, spacing and punctuation."""
    return " ".join(re.sub(r"[^\w\s-]", "", text).lower().split())
# Local `.md` targets only: skip URLs (any `scheme:`) and require `.md` to end
# the path, before an optional `#anchor` or `"title"`.
_MD_LINK_RE = re.compile(
    r"\[.*?\]\((?![A-Za-z][A-Za-z0-9+.-]*:)([^)#\s]+\.md)(?:[#\s][^)]*)?\)"
)
_RELATIONSHIP_LIST_FIELD_RE = re.compile(
    r"^\s*-\s*(type|target):\s*(.*?)\s*$"
)
_RELATIONSHIP_ITEM_START_RE = re.compile(r"^\s*-\s*(?:#.*)?$")
_RELATIONSHIP_FIELD_RE = re.compile(r"^\s+(type|target):\s*(.*?)\s*$")
_WINDOWS_ABS_RE = re.compile(r"^[A-Za-z]:[\\/]")
# Freshness: a count or amount with no date beside it reads as true forever
# and silently rots ("23 stars", "the pipeline has 13 deals"). Every such fact
# should be stamped `(as of YYYY-MM-DD)`, live in a dated note or under a
# dated heading, or point at where the truth lives.
# ponytail: fixed noun list tuned for precision; widen it if real vaults miss claims.
_UNDATED_CLAIM_RE = re.compile(
    r"\b\d+(?:[.,]\d+)*\s*[km]?\+?\s*(?:★|\s(?:open\s+|active\s+|paying\s+)?"
    r"(?:users|customers|clients|deals|stars|subscribers|downloads|members|employees|"
    r"tickets|PRs|pull requests|followers|signups|installs)\b)",
    re.IGNORECASE,
)
_UNDATED_MONEY_RE = re.compile(
    r"\b(?:MRR|ARR|revenue|balance|runway)\b[^.\n]{0,20}?\b(?:is|of|at)\s+[$€£]?\s?\d",
    re.IGNORECASE,
)
_DATE_HINT_RE = re.compile(r"\b(?:19|20)\d{2}\b|\bas of\b", re.IGNORECASE)
_HEADING_RE = re.compile(r"^(#{1,6})\s")
_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")
_INLINE_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
# The parameter-tag names an agent's pasted tool call leaves in a page body.
# Matched only in the first 500 characters of the body, after `strip_code`, so
# a concept page that *teaches* the shape in a code span or a fence stays clean.
_PASTED_TOOL_CALL_RE = re.compile(r"</arg_key>|<arg_value>")
_DATED_STEM_RE = re.compile(r"^(?:19|20)\d{2}-\d{2}")


def _frontmatter_field_block(frontmatter: str, field: str) -> str:
    """The raw value of a frontmatter *field*, including a following block list.

    Returns the inline value plus any subsequent ``- item`` lines indented under
    it; an empty string when the field is absent.
    """
    lines = frontmatter.splitlines()
    for index, line in enumerate(lines):
        match = re.match(rf"^{re.escape(field)}\s*:(.*)$", line)
        if not match:
            continue
        block = [match.group(1)]
        for following in lines[index + 1:]:
            if re.match(r"^\s+-\s", following) or not following.strip():
                block.append(following)
                continue
            break
        return "\n".join(block)
    return ""


def _absolute_source_entries(frontmatter: str) -> list[str]:
    """`sources:` entries that are machine absolute paths (contract violation).

    The source key contract bans a stored absolute path in page frontmatter just
    as it does in the manifest; ``~``-relative and vault-relative entries are
    fine. Only the ``sources:`` field is inspected — a path in prose may be a
    legitimate citation.
    """
    raw = _frontmatter_field_block(frontmatter, "sources")
    if not raw.strip():
        return []
    lines = raw.splitlines()
    inline = lines[0].strip()
    entries: list[str] = []
    if inline.startswith("["):
        entries.extend(inline.strip("[]").split(","))
    elif inline:
        # A scalar `sources: <value>` is a single entry — not a block list, and
        # not a flow list, but still a stored source key.
        entries.append(inline)
    entries.extend(
        line.strip()[1:] for line in lines[1:] if line.strip().startswith("-")
    )
    bad: list[str] = []
    for entry in entries:
        value = entry.strip().strip("'\"").strip()
        if not value:
            continue
        if value.startswith("/") or _WINDOWS_ABS_RE.match(value):
            bad.append(value)
    return bad


def _slug(text: str) -> str:
    return text.strip().lower().replace(" ", "-")


def _parse_frontmatter_values(frontmatter: str) -> dict[str, str]:
    values: dict[str, str] = {}
    lines = frontmatter.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line or ":" not in line or line.startswith((" ", "\t")):
            i += 1
            continue
        key, raw = line.split(":", 1)
        key = key.strip()
        value = raw.strip()
        if value in {">", ">-", "|", "|-"}:
            block: list[str] = []
            i += 1
            while i < len(lines):
                child = lines[i]
                if child.startswith(" ") or child.startswith("\t"):
                    block.append(child.strip())
                    i += 1
                    continue
                break
            values[key] = " ".join(part for part in block if part).strip()
            continue
        values[key] = value.strip("'\"")
        i += 1
    return values


def _relationship_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1].strip()
    return value.split(" #", 1)[0].strip()


def _parse_relationships(frontmatter: str) -> list[dict[str, str]]:
    relationships: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    in_relationships = False
    for line in frontmatter.splitlines():
        if line.startswith("relationships:") and not line.startswith((" ", "\t")):
            in_relationships = True
            inline = line.split(":", 1)[1].strip()
            if inline in {"[]", "null", "~"}:
                return []
            if inline:
                relationships.append({"parse_error": "inline_relationships_not_supported"})
                return relationships
            continue
        if in_relationships and line and not line.startswith((" ", "\t")):
            break
        if not in_relationships:
            continue
        item_match = _RELATIONSHIP_LIST_FIELD_RE.match(line)
        if item_match:
            if current is not None:
                relationships.append(current)
            current = {item_match.group(1): _relationship_scalar(item_match.group(2))}
            continue
        if _RELATIONSHIP_ITEM_START_RE.match(line):
            if current is not None:
                relationships.append(current)
            current = {}
            continue
        field_match = _RELATIONSHIP_FIELD_RE.match(line)
        if field_match and current is not None:
            key = field_match.group(1)
            if key in current:
                current["parse_error"] = f"duplicate_relationship_{key}"
            else:
                current[key] = _relationship_scalar(field_match.group(2))
            continue
        if line.strip() and not line.lstrip().startswith("#"):
            if current is None:
                current = {"parse_error": "malformed_relationship_entry"}
            else:
                current.setdefault("parse_error", "malformed_relationship_entry")
    if current is not None:
        relationships.append(current)
    return relationships


def _display_target(raw: str) -> str:
    """How a broken link is reported: the slugged last segment, sans `.md`."""
    name = raw.rstrip("\\").split("/")[-1]
    return _slug(name[:-3] if name.lower().endswith(".md") else name)


def _relationship_link(raw: str) -> str:
    """A `relationships:` target as a bare link target (no brackets, alias, anchor)."""
    target = raw.strip().strip("\"'").removeprefix("[[").removesuffix("]]")
    return target.split("|", 1)[0].split("#", 1)[0].strip()


def _normalise_node_id(raw: str) -> str:
    target = raw.strip().removeprefix("[[").removesuffix("]]")
    target = target.split("|", 1)[0].split("#", 1)[0].strip()
    if target.lower().endswith(".md"):
        target = target[:-3]
    return "/".join(_slug(part) for part in target.strip("/").split("/") if part)


# Extensions Obsidian embeds as attachments. Anything else after a dot is part
# of the page name ("Node.js", "v1.2 release notes"), not a file extension.
_ATTACHMENT_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".svg", ".webp", ".avif",
    ".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".mov", ".ogv",
    ".pdf", ".canvas", ".base",
})


def _wikilink_page_target(raw: str) -> str | None:
    """Normalise a `_WIKILINK_RE` capture to a page name, or None for an
    attachment embed `by_slug` (`.md`-only) can never hold. Also strips an
    explicit `.md` suffix and a table-escaped pipe's trailing backslash.
    """
    name = raw.rstrip("\\").split("/")[-1]
    suffix = Path(name).suffix.lower()
    if suffix == ".md":
        return name[: -len(suffix)]
    if suffix in _ATTACHMENT_SUFFIXES:
        return None
    return name


def _undated_claims(body: str, first_line: int) -> list[dict[str, Any]]:
    """Lines claiming a current count or amount with no date to anchor it."""
    claims: list[dict[str, Any]] = []
    in_fence = False
    dated_level: int | None = None
    for offset, line in enumerate(body.splitlines()):
        if _FENCE_LINE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence or line.lstrip().startswith(">"):
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            if _DATE_HINT_RE.search(line):
                dated_level = level if dated_level is None else min(dated_level, level)
            elif dated_level is not None and level <= dated_level:
                dated_level = None
            continue
        if dated_level is not None:
            continue
        prose = _INLINE_CODE_SPAN_RE.sub("", line) if "`" in line else line
        if _DATE_HINT_RE.search(prose):
            continue
        if _UNDATED_CLAIM_RE.search(prose) or _UNDATED_MONEY_RE.search(prose):
            claims.append({"line": first_line + offset, "text": line.strip()[:160]})
    return claims


def _parse_page(path: Path, vault: Path, archived: dict[str, list[str]] | None = None, rel: str | None = None) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    frontmatter, body = split_frontmatter(text)
    # A second `---` block right after the first means a writer prepended a
    # header instead of replacing the page's own. Every reader stops at the
    # first block, so the second one's fields are invisible to search, context
    # packs and this lint. Record where it starts and what it hides.
    nested_match = _NESTED_FRONTMATTER_RE.match(body) if frontmatter else None
    if nested_match:
        # The body starts right after the first block's closing `---`, so its
        # first line is the line after that one; add the blank lines the match
        # skipped before the second `---`.
        nested_line = (
            text[: len(text) - len(body)].count("\n")
            + 1
            + nested_match.group(0)[: nested_match.group(0).index("---")].count("\n")
        )
        nested_hidden = sorted(set(_FIELD_RE.findall(nested_match.group(0))))
    else:
        nested_line, nested_hidden = 0, []
    # A serialized page instead of a page: the second block's `---` is followed
    # by the two characters `\` and `n` rather than a newline, so the nested
    # check above cannot see it. Three real pages were written this way (an agent
    # pasted a tool call's arguments into `content`); their real metadata sat
    # in the body as literal text and only `unsearchable_raw_notes` hinted at
    # it. Report the shape directly, with the reason, so the fix is "decode the
    # string" rather than "guess why summary is empty".
    escaped_reason = ""
    if frontmatter:
        body_head = body.lstrip("\n")
        if body_head.startswith("---\\n") or body_head.startswith("---\\"):
            escaped_reason = "escaped frontmatter"
        elif body_head.startswith('{"content"'):
            escaped_reason = "serialized tool call"
        elif _PASTED_TOOL_CALL_RE.search(strip_code(body_head[:500])):
            escaped_reason = "serialized tool call"
    if rel is not None:
        relative = rel
    else:
        relative = rel_posix(path, vault)
        if relative is None:
            relative = path.relative_to(vault).as_posix()
    relative_parts = relative.split("/")
    dated_page = relative_parts[0] == "journal" or bool(_DATED_STEM_RE.match(path.stem))
    first_line = text[: len(text) - len(body)].count("\n") + 1
    undated = (
        []
        if dated_page
        else _undated_claims(body, first_line)
    )
    fields = set(_FIELD_RE.findall(frontmatter))
    values = _parse_frontmatter_values(frontmatter)

    # Raw targets, resolved per page in `lint_vault` against the whole vault
    # (`PageIndex`), so a project-relative link resolves like Obsidian does.
    links: list[str] = []
    broken_archive_links: list[dict[str, str]] = []
    text = strip_code(text)
    for raw in _WIKILINK_RE.findall(text):
        archive_rel = archive_wikilink_relpath(vault, raw)
        if archive_rel is not None:
            if not (vault / archive_rel).is_file():
                broken_archive_links.append(
                    {"page": relative, "target": archive_rel}
                )
            continue
        if _wikilink_page_target(raw) and raw.strip():
            links.append(raw.strip().rstrip("\\"))
    for href in _MD_LINK_RE.findall(text):
        archive_rel = archive_wikilink_relpath(vault, href)
        if archive_rel is not None:
            if not (vault / archive_rel).is_file():
                broken_archive_links.append(
                    {"page": relative, "target": archive_rel}
                )
            continue
        links.append(href)

    anchors = [
        # A table cell escapes the alias pipe (`[[p#^id\|alias]]`), so drop that backslash.
        # An empty page part (`[[#Section]]`) points at this same page.
        (raw.strip().rstrip("\\"), anchor.strip().rstrip("\\"))
        for raw, anchor in _ANCHOR_LINK_RE.findall(text)
        if not raw.strip() or (_wikilink_page_target(raw) and archive_wikilink_relpath(vault, raw) is None)
    ]
    stripped_body = strip_code(body)

    return {
        "anchors": anchors,
        "nested_frontmatter_line": nested_line,
        "nested_frontmatter_hidden": nested_hidden,
        "escaped_frontmatter_reason": escaped_reason,
        "headings": {_norm_anchor(h) for h in _HEADING_TEXT_RE.findall(stripped_body)},
        "block_ids": set(_BLOCK_ID_RE.findall(stripped_body)),
        "path": relative,
        "node_id": _normalise_node_id(relative.removesuffix(".md")),
        "slug": _slug(path.stem),
        "title": values.get("title", "").strip() or path.stem,
        "summary": values.get("summary", "").strip(),
        "redirects_to": values.get("redirects_to", "").strip(),
        "fields": fields,
        "frontmatter": frontmatter,
        "links": links,
        "relationships": _parse_relationships(frontmatter),
        "absolute_sources": _absolute_source_entries(frontmatter),
        "snapshots": parse_snapshots_field(_frontmatter_field_block(frontmatter, "snapshots")),
        "values": values,
        "archive_broken": broken_archive_links,
        "undated_claims": undated,
        "citation_issues": citation_issues(vault, stripped_body, archived or {}),
    }


# Manifest fields that list the pages a source produced (provenance.py reads
# the first two; pages_updated is the same list for an update run).
_COVERAGE_PAGE_KEYS = ("pages_produced", "pages_created", "pages_updated")


def _resolve_link(
    page_index: PageIndex, raw_index: PageIndex, target: str, source: str
) -> Optional[str]:
    """Resolve a wikilink against the linted pages, then against `_raw/` notes.

    The distilled index wins when both hold a page of that name, and a raw
    target comes back as the note's vault path rather than its id: raw notes
    are not linted pages, so their ids must not mix into the orphan count.
    """
    resolved = page_index.resolve(target, source)
    if resolved is None:
        raw = raw_index.resolve(target, source)
        if raw is not None:
            return raw_index.path_for(raw) or raw
    return resolved


def lint_vault(
    vault: Path,
    *,
    require_trust_ledger: bool = True,
    strict_trust: bool = False,
    allowed_relationship_types: Collection[str] | None = None,
    allowed_lifecycles: Collection[str] | None = None,
    required_trust_fields: Collection[str] | None = None,
    schema_source: str = "framework-defaults",
) -> dict[str, Any]:
    relationship_types = frozenset(
        ALLOWED_RELATIONSHIP_TYPES
        if allowed_relationship_types is None
        else allowed_relationship_types
    )
    lifecycles = frozenset(
        ALLOWED_LIFECYCLES if allowed_lifecycles is None else allowed_lifecycles
    )
    trust_fields = (
        tuple(required_trust_fields)
        if required_trust_fields is not None
        else TRUST_REQUIRED_FRONTMATTER
    )
    archived = archived_names(vault)
    pages = [_parse_page(path, vault, archived, rel) for path, rel in iter_md_with_rel(vault, SKIP_DIRS)]
    # A large folder index is split into `<folder>/_index/` files, which no page
    # scan visits: they are link targets, and their links count as incoming.
    splits = [_parse_page(path, vault) for path in sorted(vault.glob("*/_index/*.md"))]
    page_index = PageIndex(
        [page["path"] for page in pages + splits]
        + [rel for _path, rel in iter_instruction_files(vault, SKIP_DIRS)]
    )
    # `_raw/` notes are not linted — a rough capture by design — but `query`
    # returns them and agents read them as evidence, so a distilled page citing
    # one is a real link that Obsidian resolves. They go through a second
    # index so a raw note sharing a stem with a distilled page cannot change
    # that page's id, and the target is reported as the raw page's path so it
    # never collides with a distilled id in the orphan count. The enumeration
    # is the one `query` uses, so the two cannot drift.
    raw_rels = []
    for path in iter_graph_raw_pages(vault):
        rel = rel_posix(path, vault)
        raw_rels.append(rel if rel is not None else path.relative_to(vault).as_posix())
    raw_index = PageIndex(raw_rels)
    for page in pages:
        page["id"] = page_index.id_for(page["path"])
        page["resolved"] = [
            (raw, _resolve_link(page_index, raw_index, raw, page["path"])) for raw in page["links"]
        ]
    incoming: dict[str, int] = defaultdict(int)

    broken_links: list[dict[str, str]] = []
    for page in pages:
        for raw, target in page["resolved"]:
            if target is None:
                broken_links.append({"page": page["path"], "target": _display_target(raw)})
            elif target != page["id"]:
                incoming[target] += 1
        broken_links.extend(page.get("archive_broken", []))
    for split in splits:
        for raw in split["links"]:
            target = _resolve_link(page_index, raw_index, raw, split["path"])
            if target:
                incoming[target] += 1

    # A link to an existing page whose `#Heading` / `#^block` is gone opens the page
    # at the top, silently. Only checked once the page itself resolves.
    by_id = {page["id"]: page for page in pages}
    broken_heading_anchors: list[dict[str, str]] = []
    for page in pages:
        for raw, anchor in page["anchors"]:
            target = page if not raw else by_id.get(page_index.resolve(raw, page["path"]) or "")
            if target is None:
                continue
            if anchor.startswith("^"):
                found = anchor[1:] in target["block_ids"]
            else:  # `#H1#H2` nests; the last segment is the heading that must exist
                found = _norm_anchor(anchor.split("#")[-1]) in target["headings"]
            if not found:
                broken_heading_anchors.append(
                    {"page": page["path"], "target": _display_target(raw) if raw else page["path"], "anchor": anchor}
                )

    missing_frontmatter = []
    nested_frontmatter = []
    escaped_frontmatter = []
    confidence_missing_fields = []
    trust_metadata_errors = []
    for page in pages:
        if page["slug"] in RESERVED_PAGE_STEMS:
            continue
        if page["nested_frontmatter_line"]:
            nested_frontmatter.append(
                {
                    "page": page["path"],
                    "line": page["nested_frontmatter_line"],
                    "hidden": page["nested_frontmatter_hidden"],
                }
            )
        if page["escaped_frontmatter_reason"]:
            escaped_frontmatter.append(
                {"page": page["path"], "reason": page["escaped_frontmatter_reason"]}
            )
        missing = missing_frontmatter_fields(page["frontmatter"])
        if missing:
            missing_frontmatter.append({"page": page["path"], "missing": missing})
        missing_trust = [field for field in trust_fields if field not in page["fields"]]
        if missing_trust:
            confidence_missing_fields.append({"page": page["path"], "missing": missing_trust})
        try:
            validate_trust_metadata(
                vault / page["path"],
                allowed_lifecycles=lifecycles,
                required_trust_keys=(),
            )
        except ValueError as exc:
            trust_metadata_errors.append({"page": page["path"], "issue": str(exc)})

    # Two pages with the same slugged stem make a bare `[[stem]]` link mean
    # whichever is nearer to the linking page (`links.PageIndex`), which is
    # easy to get wrong. Pages in different folders stay separate graph nodes;
    # `Vector Search.md` beside `vector-search.md` still share one, since
    # nothing distinguishes them. Key this check with the graph's own page
    # selection so it reports exactly the pages the graph sees.
    # Redirect stubs (wiki-dedup): a merged page keeps the secondary page's
    # title and filename so old links stay usable, but it is not a content
    # page. Stub paths are excluded from the duplicate checks below, and the
    # pointers themselves are validated further down instead.
    stub_paths = {page["path"] for page in pages if page["redirects_to"]}

    stem_index: dict[str, list[str]] = defaultdict(list)
    for graph_page in iter_graph_pages(vault):
        graph_rel = graph_page.relative_to(vault).as_posix()
        if graph_rel in stub_paths:
            continue
        slug = graph_page_slug(graph_page, vault)
        if slug in RESERVED_PAGE_STEMS:
            continue  # folder hubs (`journal/index.md`) are linked by path, never by bare stem
        stem_index[slug].append(graph_rel)
    duplicate_stems = [
        {"stem": stem, "pages": sorted(paths)}
        for stem, paths in sorted(stem_index.items())
        if len(paths) > 1
    ]

    title_index: dict[str, list[str]] = defaultdict(list)
    for page in pages:
        if page["path"] in stub_paths:
            continue
        title_index[page["title"].strip().lower()].append(page["path"])
    duplicate_titles = [
        {"title": title, "pages": paths}
        for title, paths in title_index.items()
        if title and len(paths) > 1
    ]
    duplicate_titles.sort(key=lambda item: (item["title"], item["pages"]))

    missing_summaries = [
        page["path"]
        for page in pages
        if page["slug"] not in RESERVED_PAGE_STEMS
        and ("summary" not in page["fields"] or not page["summary"])
    ]

    # `_raw/` is not linted as knowledge (no link or orphan rules), but search
    # indexes it by default, so a raw note with no summary is invisible to every
    # metadata query while still being counted as searchable. Report just that,
    # using the same enumeration `query` uses, so the two cannot drift.
    unsearchable_raw_notes = sorted(
        path.relative_to(vault).as_posix()
        for path in iter_graph_raw_pages(vault)
        # Only a note that carries frontmatter at all: a bare `_raw/` dump is a
        # rough capture by design, but a note whose metadata is otherwise filled
        # in and still has no summary is the one that looks indexed and is not.
        if (front := split_frontmatter(path.read_text(encoding="utf-8", errors="replace"))[0])
        and not _parse_frontmatter_values(front).get("summary", "").strip()
    )

    # Legacy provenance: a `sources:` entry holding a machine absolute path cannot
    # resolve on another machine, so a synced vault loses the trail. Read-only —
    # migration of page frontmatter is a separate, deliberate pass (see
    # docs/cli.md → Source keys and legacy migration).
    machine_path_sources = [
        {"page": page["path"], "sources": page["absolute_sources"]}
        for page in pages
        if page["slug"] not in RESERVED_PAGE_STEMS and page["absolute_sources"]
    ]

    # Every Markdown file Obsidian loads, so `_raw/` drafts and archived
    # snapshots count too: they crash the app the same way a page does.
    oversized_pages = []
    for path in iter_md(vault, ()):
        size = path.stat().st_size
        if size > OVERSIZED_PAGE_BYTES:
            oversized_pages.append({"page": path.relative_to(vault).as_posix(), "bytes": size})

    undated_claims = [
        {"page": page["path"], **claim}
        for page in pages
        if page["slug"] not in RESERVED_PAGE_STEMS
        for claim in page["undated_claims"]
    ]

    broken_citations = [
        {"page": page["path"], **issue} for page in pages for issue in page["citation_issues"]
    ]

    orphan_pages = []
    for page in pages:
        if page["slug"] in RESERVED_PAGE_STEMS:
            continue
        outgoing = sum(1 for _, target in page["resolved"] if target and target != page["id"])
        if outgoing == 0 and incoming.get(page["id"], 0) == 0:
            orphan_pages.append(page["path"])

    manifest_sources = _load_manifest(vault)
    inverted = invert_pages(manifest_sources)
    need_urls = any(
        (key or "").startswith("url:") for key, _ in _iter_entries(manifest_sources)
    )
    url_index = clip_url_index(vault) if need_urls else None
    okignore = okignore_patterns(vault)
    snapshot_mismatch = []
    for page in pages:
        if page["slug"] in RESERVED_PAGE_STEMS:
            continue
        # An ignored archive neither appears in the report nor counts as a mismatch,
        # whether the manifest or the page is the side still naming it.
        expected = [
            rel
            for rel in expected_snapshots_for_page(
                vault,
                page["path"],
                manifest_sources,
                inverted=inverted,
                url_index=url_index,
            )
            if not okignored(Path(rel), okignore)
        ]
        if not expected:
            continue
        actual = [rel for rel in page["snapshots"] if not okignored(Path(rel), okignore)]
        if set(expected) != set(actual):
            snapshot_mismatch.append(
                {
                    "page": page["path"],
                    "expected": sorted(expected),
                    "actual": sorted(actual),
                }
            )
    snapshot_mismatch.sort(key=lambda item: item["page"])

    # Source coverage: every ingested source should still map to a page that
    # exists. A source whose page list is empty or points only at missing
    # files was dropped somewhere between ingest and now (a failed write, a
    # rename, a dedup), and nothing else would surface it. Entries with no
    # page list at all (older count-only shapes) are skipped, not guessed at.
    uncovered_sources: list[dict[str, Any]] = []
    for key, entry in _iter_entries(manifest_sources):
        listed = [
            str(raw).strip().strip("[]")
            for field in _COVERAGE_PAGE_KEYS
            if isinstance(entry.get(field), list)
            for raw in entry[field]
            if raw
        ]
        if not any(isinstance(entry.get(field), list) for field in _COVERAGE_PAGE_KEYS):
            continue
        missing = sorted(
            {
                page
                for page in listed
                if not (vault / page).is_file() and not (vault / f"{page}.md").is_file()
            }
        )
        if not listed or len(missing) == len(set(listed)):
            uncovered_sources.append(
                {
                    "source": key or "",
                    "issue": "no_pages" if not listed else "pages_missing",
                    "missing": missing,
                }
            )
    uncovered_sources.sort(key=lambda item: item["source"])

    # The other direction: pages still here, but the file they were built from is not,
    # so nothing they say can be checked any more. A key without a folder is often a
    # label for pasted text rather than a file, and a promoted `_raw/` file has only moved.
    gone = {
        key for key in check_sources(vault, [])["missing"]
        if "/" in key and not (vault / "_raw" / "_archived" / Path(key).name).is_file()
    }
    missing_sources = []
    for key, entry in _iter_entries(manifest_sources):
        if key not in gone:
            continue
        names = {
            str(raw).strip().strip("[]").removesuffix(".md") + ".md"
            for field in _COVERAGE_PAGE_KEYS
            if isinstance(entry.get(field), list)
            for raw in entry[field]
            if raw
        }
        if live := sorted(name for name in names if (vault / name).is_file()):
            missing_sources.append({"source": key, "pages": live})
    missing_sources.sort(key=lambda item: item["source"])

    typed_relationship_issues: list[dict[str, Any]] = []
    for page in pages:
        for index, relationship in enumerate(page["relationships"]):
            if "parse_error" in relationship:
                typed_relationship_issues.append(
                    {
                        "page": page["path"],
                        "index": index,
                        "issue": relationship["parse_error"],
                    }
                )
                continue
            relation_type = relationship.get("type", "")
            target_raw = relationship.get("target", "")
            if relation_type not in relationship_types:
                typed_relationship_issues.append(
                    {
                        "page": page["path"],
                        "index": index,
                        "issue": "invalid_type",
                        "type": relation_type,
                    }
                )
                continue
            target = _normalise_node_id(target_raw)
            link = _relationship_link(target_raw)
            if page_index.is_ambiguous(link, page["path"]):
                typed_relationship_issues.append(
                    {
                        "page": page["path"],
                        "index": index,
                        "issue": "ambiguous_target",
                        "target": target,
                    }
                )
                continue
            resolved = page_index.resolve(link, page["path"]) if link else None
            if resolved is None:
                typed_relationship_issues.append(
                    {
                        "page": page["path"],
                        "index": index,
                        "issue": "missing_target",
                        "target": target,
                    }
                )
            elif resolved == page["id"]:
                typed_relationship_issues.append(
                    {
                        "page": page["path"],
                        "index": index,
                        "issue": "self_reference",
                        "target": target,
                    }
                )

    # Event-time validity (obsidian_wiki.temporal). Malformed dates fail: a
    # page whose window can't be parsed is silently treated as current by
    # retrieval, so an unreported typo means a stale claim answers as fact.
    # A dangling `superseded_by` only warns — the pointer is advisory, and the
    # broken_links check already covers the wikilink if the body carries one.
    temporal_errors: list[dict[str, str]] = []
    superseded_dangling: list[dict[str, str]] = []
    for page in pages:
        try:
            validity_window(page["values"])
        except ValueError as exc:
            temporal_errors.append({"page": page["path"], "issue": str(exc)})
        raw_successor = page["values"].get(SUPERSEDED_FIELD, "")
        if not raw_successor or str(raw_successor).strip().lower() in YAML_NULLS:
            continue
        successor = _slug(superseded_target(raw_successor))
        resolved_successor = page_index.resolve(successor, page["path"]) if successor else None
        if not successor:
            temporal_errors.append(
                {"page": page["path"], "issue": f"empty {SUPERSEDED_FIELD} value"}
            )
        elif resolved_successor == page["id"]:
            superseded_dangling.append(
                {"page": page["path"], "target": successor, "issue": "self_reference"}
            )
        elif resolved_successor is None:
            superseded_dangling.append(
                {"page": page["path"], "target": successor, "issue": "missing_target"}
            )

    # Redirect pointers get the same treatment as `superseded_by`: a stub
    # whose target is gone strands every old link that relied on it, and a
    # stub pointing at another stub (or itself) never reaches content.
    redirect_issues: list[dict[str, str]] = []
    pages_by_id = {page["id"]: page for page in pages}
    for page in pages:
        if page["path"] not in stub_paths:
            continue
        target = _relationship_link(page["redirects_to"])
        resolved_redirect = page_index.resolve(target, page["path"]) if target else None
        if resolved_redirect is None:
            redirect_issues.append(
                {"page": page["path"], "target": target, "issue": "missing_target"}
            )
        elif resolved_redirect == page["id"]:
            redirect_issues.append(
                {"page": page["path"], "target": target, "issue": "self_reference"}
            )
        elif pages_by_id[resolved_redirect]["path"] in stub_paths:
            redirect_issues.append(
                {"page": page["path"], "target": target, "issue": "redirect_chain"}
            )

    ledger_path = vault / TRUST_LEDGER_RELATIVE_PATH
    trust_report = (
        check_trust_ledger(
            vault,
            ledger_path,
            allowed_lifecycles=lifecycles,
            required_trust_keys=trust_fields,
            schema_source=schema_source,
        )
        if ledger_path.is_file() or require_trust_ledger
        else None
    )
    illegal_lifecycle_transitions = (
        check_lifecycle_transitions(
            vault,
            ledger_path,
            allowed_lifecycles=lifecycles,
            required_trust_keys=trust_fields,
        )
        if ledger_path.is_file()
        else []
    )

    findings = {
        "broken_links": broken_links,
        "broken_heading_anchors": broken_heading_anchors,
        "missing_frontmatter": missing_frontmatter,
        "nested_frontmatter": sorted(nested_frontmatter, key=lambda item: item["page"]),
        "escaped_frontmatter": sorted(escaped_frontmatter, key=lambda item: item["page"]),
        "duplicate_titles": duplicate_titles,
        "duplicate_stems": duplicate_stems,
        "missing_summaries": sorted(missing_summaries),
        "unsearchable_raw_notes": unsearchable_raw_notes,
        "machine_path_sources": machine_path_sources,
        "snapshot_mismatch": snapshot_mismatch,
        "uncovered_sources": uncovered_sources,
        "missing_sources": missing_sources,
        "orphan_pages": sorted(orphan_pages),
        "oversized_pages": oversized_pages,
        "undated_claims": undated_claims,
        "broken_citations": broken_citations,
        "typed_relationship_issues": typed_relationship_issues,
        # Sorted by page: these findings get diffed between CI runs.
        "temporal_errors": sorted(temporal_errors, key=lambda item: item["page"]),
        "superseded_dangling": sorted(superseded_dangling, key=lambda item: item["page"]),
        "redirect_issues": sorted(redirect_issues, key=lambda item: item["page"]),
        "confidence_missing_fields": confidence_missing_fields,
        "trust_metadata_errors": trust_metadata_errors,
        "confidence_review_stale": trust_report["stale"] if trust_report else [],
        "confidence_unreviewed": trust_report["unreviewed"] if trust_report else [],
        "confidence_mismatches": trust_report["score_mismatches"] if trust_report else [],
        "confidence_ledger_errors": trust_report["errors"] if trust_report else [],
        "illegal_lifecycle_transitions": illegal_lifecycle_transitions,
    }
    counts = {name: len(items) for name, items in findings.items()}

    # Staged migration (#28, #146): a missing trust ledger or trust frontmatter
    # on legacy pages only fails the vault when the owner has explicitly opted
    # into strict_trust. Ledger presence alone never silently enables strict
    # enforcement; core structural findings (broken links, missing core
    # frontmatter) always fail regardless of trust mode.
    trust_finding_names = (
        "confidence_missing_fields",
        "confidence_mismatches",
        "confidence_ledger_errors",
        "confidence_review_stale",
        "confidence_unreviewed",
        "illegal_lifecycle_transitions",
    )
    strict_trust_failing = (
        "confidence_missing_fields",
        "confidence_mismatches",
        "confidence_ledger_errors",
        "confidence_review_stale",
        "illegal_lifecycle_transitions",
    )
    structural_failures = (
        "broken_links",
        "missing_frontmatter",
        "nested_frontmatter",
        "escaped_frontmatter",
        "trust_metadata_errors",
        "temporal_errors",
    )
    warnings = (
        "duplicate_titles",
        "duplicate_stems",
        "missing_summaries",
        "unsearchable_raw_notes",
        "machine_path_sources",
        "snapshot_mismatch",
        "uncovered_sources",
        "missing_sources",
        "orphan_pages",
        "oversized_pages",
        "broken_heading_anchors",
        "undated_claims",
        "broken_citations",
        "typed_relationship_issues",
        "superseded_dangling",
        "redirect_issues",
    )
    # The same lists decide the status and name it. A reader who sees 117
    # `confidence_ledger_errors` under `fail` cannot tell those are advisory
    # and that two broken links are the reason — which is how an agent reading
    # this output spent a turn chasing the wrong finding.
    failing = [name for name in structural_failures if counts[name]]
    if strict_trust:
        failing += [name for name in strict_trust_failing if counts[name]]
    warning = [name for name in (*warnings, *trust_finding_names) if counts[name] and name not in failing]

    if failing:
        status = "fail"
    elif warning:
        status = "warn"
    else:
        status = "pass"

    return {
        "status": status,
        "schema": {
            "source": schema_source,
            "allowed_lifecycles": sorted(lifecycles),
            "allowed_relationship_types": sorted(relationship_types),
            "required_trust_fields": list(trust_fields),
        },
        "stats": {
            "pages": len(pages),
            "link_count": sum(len(page["links"]) for page in pages),
            "findings": counts,
            "failing": failing,
            "warning": warning,
            "trust": trust_report["counts"] if trust_report else {"ledger": "not_configured"},
        },
        "findings": findings,
    }
