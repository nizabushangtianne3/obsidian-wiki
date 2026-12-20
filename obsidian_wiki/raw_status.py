"""What is still unpromoted under ``_raw/``, by relation to the distilled pages.

Every note under ``_raw/`` is a rough capture, but "rough" is not "unprocessed":
most of them are already cited by a concept, skill or project page, and an agent
that re-ingests them produces duplicates. Counting files in the folder — what
``wiki-digest`` used to do — told the agent 153 were pending when 104 were done.

The split is deterministic and lexical, so it is cheap and reproducible:

- ``covered``: a distilled page cites the note (wikilink, path, or stem).
- ``linked``: only the note points out, at a distilled page.
- ``orphan``: no relation either way — the real backlog. Each carries the
  ``project:`` its frontmatter declares, so the list can be worked project by
  project (``by_project`` counts them).
- ``unregistered``: declared ``project:`` values with no page under
  ``projects/`` — grouped, with the nearest registered name as a rename hint.

Whether an orphan should be promoted, merged into a project page, or archived
is a judgement the caller makes; this module only says which notes need one.
It deliberately does not suggest "similar pages": the lexical search ranks by
shared terms, and two rounds of one project share most of their vocabulary, so
the top hit was regularly about something else entirely.
"""

from __future__ import annotations

import re
from typing import Any

from obsidian_wiki.graph_analysis import iter_pages, iter_raw_pages
from obsidian_wiki.links import strip_code
from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.vault import split_frontmatter

#: Stems shorter than this match only as a whole path or wikilink target: a
#: two-character stem like `tip` occurs inside ordinary words far too often.
MIN_STEM_LENGTH = 4
_WIKILINK_RE = re.compile(r"\[\[([^\]|#]+)")


def _citations(text: str, prose: str, rel: str, stem: str) -> bool:
    """Does a page cite the note? Paths and wikilinks are looked up in the raw
    text (a page names its evidence as `` `_raw/x.md` ``, and `strip_code` would
    delete exactly that); a bare stem is looked up only in prose, so a variable
    in a code block cannot count as a citation.

    The stem's boundaries are ASCII-only on purpose. With Python's default
    Unicode word-character class, every CJK character counts as a word
    character, so a Chinese stem inside running text has word characters on
    both sides and never matches:
    「提到弹窗排查两次」 would not cite `_raw/弹窗排查.md`. Chinese does not
    separate words with spaces, so a space-or-punctuation boundary is the only
    one that can work for it.
    """
    if rel in text or f"[[{rel}" in text or f"[[{stem}]]" in text or f"[[{stem}|" in text:
        return True
    if len(stem) >= MIN_STEM_LENGTH:
        return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(stem)}(?![A-Za-z0-9_-])", prose) is not None
    return False


def registered_projects(vault) -> set[str]:
    """Names a ``project:`` value can legitimately take: a page under ``projects/``.

    Both layouts wiki-ingest has described count: the flat ``projects/<name>.md``
    and the nested ``projects/<name>/<name>.md`` overview. Dates and ad-hoc
    notes under ``projects/`` register too — a value naming them is at least
    resolvable, and the owner may well treat a dated page as a project.

     A page's *own* ``project:`` counts as well. The overview of a project need
     not be named after it (``queqiao-fork-v1-release.md`` is the Queqiao index
     and says so in its frontmatter), and without this the value it declares
     would be reported as unregistered on the very pages it organises.
    """
    from pathlib import Path

    root = Path(vault) / "projects"
    if not root.is_dir():
        return set()
    names = {p.stem for p in root.glob("*.md")}
    names |= {p.parent.name for p in root.glob("*/*.md") if p.parent.name == p.stem}
    for page in root.rglob("*.md"):
        try:
            text = page.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        declared = str(parse_frontmatter(split_frontmatter(text)[0]).get("project") or "").strip()
        if declared and declared.lower() != "null":
            names.add(declared)
    return names


def _nearest(declared: str, registered: set[str]) -> str:
    folded = declared.casefold()
    for name in sorted(registered):
        candidate = name.casefold()
        if folded.startswith(candidate) or candidate.startswith(folded):
            return name
        # A short token inside a longer name is too weak to call "nearest".
        if len(folded) >= 5 and folded in candidate:
            return name
    return ""


def raw_status(vault) -> dict[str, Any]:
    """Classify every ``_raw/`` note by its relation to the distilled pages."""
    from pathlib import Path

    vault = Path(vault)
    pages = []
    for page in iter_pages(vault):
        text = page.read_text(encoding="utf-8", errors="replace")
        pages.append((page.relative_to(vault).as_posix(), text, strip_code(text)))
    notes = iter_raw_pages(vault)
    raw_stems = {note.stem.casefold() for note in notes}
    covered: list[dict[str, Any]] = []
    linked: list[dict[str, Any]] = []
    orphan: list[dict[str, str]] = []
    for note in notes:
        rel = note.relative_to(vault).as_posix()
        text = note.read_text(encoding="utf-8", errors="replace")
        front = split_frontmatter(text)[0]
        patrons = sorted(pre for pre, body, prose in pages if _citations(body, prose, rel, note.stem))
        if patrons:
            covered.append({"path": rel, "cited_by": patrons})
            continue
        # Frontmatter included: `related: ["[[concepts/x]]"]` is a pointer out
        # even when the body never links anything.
        body = strip_code(split_frontmatter(text)[1])
        # A link to another `_raw/` note (by path or bare stem: round logs chain
        # to the previous round) is not a link out to a distilled page.
        targets = sorted(
            {t.strip() for t in _WIKILINK_RE.findall(body) + _WIKILINK_RE.findall(front)
             if not t.strip().startswith("_raw/") and t.strip().split("/")[-1].casefold() not in raw_stems}
        )
        if targets:
            linked.append({"path": rel, "targets": targets})
        else:
            project = str(parse_frontmatter(front).get("project") or "").strip()
            orphan.append({"path": rel, "project": "" if project.lower() == "null" else project})
    registered = registered_projects(vault)
    unregistered: dict[str, dict[str, Any]] = {}
    by_project: dict[str, int] = {}
    for item in orphan:
        by_project[item["project"]] = by_project.get(item["project"], 0) + 1
        declared = item["project"]
        if declared and declared not in registered and declared.casefold() not in {n.casefold() for n in registered}:
            entry = unregistered.setdefault(declared, {"declared": declared, "nearest": _nearest(declared, registered), "count": 0})
            entry["count"] += 1
    return {
        "counts": {
            "raw": len(covered) + len(linked) + len(orphan),
            "covered": len(covered),
            "linked": len(linked),
            "orphan": len(orphan),
        },
        "covered": covered,
        "linked": linked,
        "orphan": orphan,
        "by_project": dict(sorted(by_project.items(), key=lambda kv: (-kv[1], kv[0]))),
        "unregistered": sorted(unregistered.values(), key=lambda e: (-e["count"], e["declared"])),
    }


