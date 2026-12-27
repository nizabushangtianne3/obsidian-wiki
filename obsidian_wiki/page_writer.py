"""Write a page into the vault — the one implementation behind every door.

`server.py` is HTTP + MCP and needs the `[server]` extra (fastapi, mcp). This
module needs neither, so `obsidian-wiki memory write` on a core-only install
writes exactly what the MCP `memory_write` tool writes: same frontmatter
normalisation, same write lock, same omitted-field resolution against disk.

A core-only install is precisely the one that can lose the MCP server — Codex
0.147+ drops an optional server still starting after a shared 1 s grace, and
this package needs ~1.1 s — so the fallback door must not depend on the thing
it is a fallback for.

Refusals are `WriteRejected(status_code, detail)`. `server.py` turns them into
`HTTPException` at its two HTTP routes and into `ToolError` in the MCP wrapper;
the CLI prints `detail` and exits 1.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Any

from obsidian_wiki import clock
from obsidian_wiki.memory import atomic_write, parse_frontmatter
from obsidian_wiki.page_names import page_path, page_stem
from obsidian_wiki.staging import StagingError, resolve_in_vault
from obsidian_wiki.vault import (
    FRONTMATTER_RE,
    PAGE_HEALTH_SKIP_DIRS,
    missing_frontmatter_fields,
    skipped_dir,
    split_frontmatter,
)


class WriteRejected(Exception):
    """A page write refused with an HTTP-shaped status and a human-readable reason."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


VAULT = Path(os.environ.get("OBSIDIAN_VAULT_PATH", "/vault")).expanduser()


# Held by every page write and by the working-tree half of a git sync, so a
# rebase never lands on top of a half-written page. Memory files have their own
# file lock (memory.memory_lock); sync takes that one too.
_VAULT_WRITE_LOCK = threading.Lock()


def _resolve(rel: str) -> Path:
    """Resolve a caller-supplied path inside the vault, or refuse."""
    try:
        return resolve_in_vault(VAULT, rel)
    except StagingError as exc:
        raise WriteRejected(400, str(exc)) from exc


def _ascii_slug(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "untitled"


def _category_slug(category: str) -> str:
    """Slugify a category, preserving a reserved leading underscore."""
    slug = page_stem(category, _ascii_slug(category))
    return f"_{slug}" if category.lower().startswith("_") else slug


def _page_rel(title: str, category: str) -> str:
    return page_path(VAULT, _category_slug(category), title, _ascii_slug(title))


def _write_target(title: str, category: str, path: str = "") -> str:
    if not path.strip():
        return _page_rel(title, category)
    rel = _resolve(path).relative_to(VAULT.resolve()).as_posix()
    parts = Path(rel).parts
    reserved = rel in {"index.md", "log.md", "hot.md", "_insights.md"}
    protected = any(part in {"_archives", "_index", "_staging"} for part in parts)
    if (not rel.lower().endswith(".md") or any(part.startswith(".") for part in parts)
            or reserved or protected):
        raise WriteRejected(400, f"not a wiki page: {path}")
    return rel


def _write_hook_for_page(page: "PageWrite") -> "PageWrite":
    rel = _write_target(page.title, page.category, page.path)
    target = _resolve(rel)
    if not (page.path and FRONTMATTER_RE.match(page.content)):
        supplied = None
        if not page.path and FRONTMATTER_RE.match(page.content):
            # A body-only write whose content is a whole document. The body
            # after its header stays byte-for-byte (that is the body-only
            # contract), and an agent that sent a document clearly meant its
            # tags, sources and summary to describe the page: reuse them for
            # the generated block that takes the header's place, instead of
            # writing an empty one that hides the page from search.
            supplied = parse_frontmatter(split_frontmatter(page.content)[0])
        tags = page.tags if page.tags is not None else _listed(supplied, "tags")
        sources = page.sources if page.sources is not None else _listed(supplied, "sources")
        summary = page.summary if page.summary is not None else (
            str(supplied.get("summary") or "") if supplied is not None else None)
        page = replace(page, **dict(zip(("tags", "sources", "summary"),
                                       _carry_over_metadata(target, tags, sources, summary))))
    content = _write_hook(rel, page.title, page.category, page.content,
                          page.tags or [], page.sources or [], page.summary or "")
    return replace(page, content=content)


def _listed(frontmatter: dict | None, key: str) -> list[str] | None:
    if frontmatter is None:
        return None
    value = frontmatter.get(key)
    return [str(item) for item in (value or [])] if isinstance(value, list) else ([] if not value else [str(value)])


def _folded(key: str, value: str) -> str:
    """Emit a free-text scalar as a YAML folded block (`key: >-`).

    A bare scalar containing ": ", "#", or a quote breaks YAML parsing, and
    Obsidian then reports "Invalid properties". A folded block needs no
    escaping, so it stays readable on disk for any value — including
    non-ASCII — and the vault's own frontmatter readers already understand it.
    """
    return f"{key}: >-\n  " + " ".join(str(value).split())


WRITE_HOOK_TIMEOUT = 10


def _write_hook(rel: str, title: str, category: str, content: str,
                tags: list[str] | None, sources: list[str] | None, summary: str | None) -> str:
    """Run the operator's `WIKI_WRITE_HOOK` on a page about to be written.

    The command (no shell) gets the page as JSON on stdin. Exit 0 accepts it; a
    stdout JSON object with a `content` key replaces the body (redaction, cleanup).
    Any other exit — or a crash, timeout or missing command — rejects the write,
    so a broken hook fails closed. Returns the content to write.
    """
    command = os.environ.get("WIKI_WRITE_HOOK", "").strip()
    if not command:
        return content
    payload = json.dumps({"op": "write", "path": rel, "title": title, "category": category,
                          "content": content, "tags": tags, "sources": sources, "summary": summary})
    try:
        # POSIX shlex would eat the backslashes in `C:\tools\hook.exe`; Windows parses the string itself.
        argv = command if os.name == "nt" else shlex.split(command)
        # Bytes in and out: `text=True` would use the locale codec (cp1252 on Windows), which garbles
        # a UTF-8 hook's output or, on bytes it can't map, leaves stdout None.
        from obsidian_wiki._proc import no_window_flags

        proc = subprocess.run(argv, input=payload.encode("utf-8"), capture_output=True,
                              timeout=WRITE_HOOK_TIMEOUT, cwd=VAULT, creationflags=no_window_flags())
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise WriteRejected(502, f"write hook failed ({type(exc).__name__}); nothing written") from exc
    if proc.returncode != 0:
        reason = (proc.stderr or proc.stdout).decode("utf-8", errors="replace")
        raise WriteRejected(422, f"write hook rejected {rel}: {reason.strip()[:300]}")
    if proc.stdout.strip():
        try:
            replaced = json.loads(proc.stdout.decode("utf-8"))["content"]
        except (ValueError, TypeError, KeyError):
            replaced = None
        # Anything printed must be {"content": "<string>"}: a typo'd key or a null
        # would otherwise silently write the unredacted page.
        if not isinstance(replaced, str):
            raise WriteRejected(502, 'write hook output must be {"content": "<text>"}, or nothing; nothing written')
        return replaced
    return content


@dataclass(frozen=True)
class WriteResult:
    path: str
    created: str
    updated: str
    warnings: list[str]


def write_page(
    title: str,
    category: str,
    content: str,
    *,
    tags: list[str] | None = None,
    sources: list[str] | None = None,
    summary: str | None = None,
    upsert: bool = True,
    path: str = "",
) -> WriteResult:
    page = PageWrite(title=title, category=category, content=content,
                     tags=tags, sources=sources, summary=summary,
                     upsert=upsert, path=path)
    requested = _requested_metadata(page)
    page = _write_hook_for_page(page)
    with _VAULT_WRITE_LOCK:
        # Again under the lock: the path depends on what is on disk, and the hook may take seconds.
        rel = _write_target(page.title, page.category, page.path)
        written = _write_page_locked(rel, _resolve(rel), page.title, page.category, page.content,
                                     tags=requested.tags, sources=requested.sources, summary=requested.summary,
                                     upsert=page.upsert, path=page.path)
    return WriteResult(**written)


#: Upper bound on one `write_pages` call. Matches the MCP tool's contract.
MAX_BULK_PAGES = 50


def write_pages(pages: "list[PageWrite]") -> list[WriteResult]:
    """Write several pages, all-or-nothing: every check runs before the first byte.

    A bad path, a duplicate in the batch, or an `upsert=False` page that already
    exists raises `WriteRejected` with nothing written. Hooks run first and
    outside the lock, like `write_page`; the path checks and the writes share
    one lock so no in-process writer can slip a page in between the check and
    the write and abort the batch halfway. (An editor outside this process still
    can; that one is unavoidable.)

    Lives here, not in `server`, for the same reason `write_page` does: the CLI
    `memory write-many` is the fallback for when the MCP server is absent, and
    that fallback must import on a core-only install — which is exactly the
    install that cannot have the `[server]` extra.
    """
    if not pages or len(pages) > MAX_BULK_PAGES:
        raise WriteRejected(400, f"send 1 to {MAX_BULK_PAGES} pages per call")
    # The caller's intent per page, captured before the hooks run: the hooks
    # resolve omitted fields against disk outside the lock, and a batch of 50
    # makes that window much longer than a single write.
    requested = [_requested_metadata(page) for page in pages]
    hooked = []
    for page in pages:
        hooked.append(_write_hook_for_page(page))
    pages = hooked
    plan, seen = [], set()
    with _VAULT_WRITE_LOCK:
        for page in pages:
            rel = _write_target(page.title, page.category, page.path)
            target = _resolve(rel)
            if rel in seen:
                raise WriteRejected(400, f"two pages in this batch write {rel}")
            seen.add(rel)
            if target.exists() and not page.upsert:
                raise WriteRejected(409, f"page already exists: {rel}")
            plan.append((rel, target, page))
        if len(plan) != len(requested):
            raise WriteRejected(500, "internal: batch plan and request order diverged")
        return [
            WriteResult(**_write_page_locked(rel, target, page.title, page.category, page.content,
                                            tags=want.tags, sources=want.sources, summary=want.summary,
                                            upsert=page.upsert, path=page.path))
            for (rel, target, page), want in zip(plan, requested)
        ]


def _requested_metadata(page: "PageWrite") -> "PageWrite":
    """What the caller asked for, with omitted fields left as `None`.

    `_write_hook_for_page` resolves an omitted field against what is on disk
    *now*, but it runs outside the write lock (the hook may take seconds), so by
    the time the lock is held another write may have changed the page. Handing
    the resolved values to the locked write rolls that concurrent update back to
    what was read a moment ago. Handing the caller's own intent instead lets
    `_carry_over_metadata` resolve it again under the lock.

    A body-only write whose body carries its own frontmatter is a third source:
    those tags/sources/summary describe the document the caller sent, so they are
    part of the request and must survive the re-resolution.
    """
    supplied = None
    if not page.path and FRONTMATTER_RE.match(page.content):
        supplied = parse_frontmatter(split_frontmatter(page.content)[0])
    if supplied is None:
        return page
    return replace(
        page,
        tags=page.tags if page.tags is not None else _listed(supplied, "tags"),
        sources=page.sources if page.sources is not None else _listed(supplied, "sources"),
        summary=page.summary if page.summary is not None else (
            str(supplied["summary"]) if supplied.get("summary") is not None else None),
    )


def _write_page_locked(rel, target, title, category, content, *, tags, sources, summary, upsert,
                       path: str = ""):
    if target.exists() and not upsert:
        raise WriteRejected(409, f"page already exists: {rel}")
    if path:
        _refuse_escaped_document(content, path)
    if path and FRONTMATTER_RE.match(content):
        metadata = parse_frontmatter(split_frontmatter(content)[0])
        return _store_page(rel, target, title, content,
                           created=str(metadata.get("created") or ""),
                           updated=str(metadata.get("updated") or ""))
    document, created, updated = compose_page(title, category, content, tags=tags, sources=sources,
                                               summary=summary, target=target)
    return _store_page(rel, target, title, document, created=created, updated=updated)


def compose_page(title, category, content, *, tags, sources, summary, target: Path,
                 today: str = "") -> tuple[str, str, str]:
    """The page a body-only write becomes: ``(document, created, updated)``.

    Shared by every write door — the MCP tool, the CLI's `memory write` and the
    Python client — so one contract holds wherever a page is written: omitted
    tags, sources and summary keep the page's, every other key on the page
    stays, and a header that names no lifecycle is stamped `draft`. `target` is
    the page's path; `today` is the vault's date, taken from the bound vault
    when omitted (a client with a vault of its own passes its own).
    """
    supplied_front = ""
    if FRONTMATTER_RE.match(content):
        # A whole document sent without `path`. Its header is not body text:
        # kept verbatim it becomes a second frontmatter block under the
        # generated one, hiding the page's fields from every reader (lint's
        # `nested_frontmatter`). Lift it instead — the keys the generated block
        # does not write are carried into it — and write the body that follows.
        supplied_front, content = split_frontmatter(content)
        content = content.lstrip("\r\n")
    tags, sources, summary = _carry_over_metadata(target, tags, sources, summary)
    return _generated_page(title, category, content, tags, sources, summary, target, supplied_front, today)


def _refuse_escaped_document(content: str, path: str) -> None:
    """Refuse a `path` write whose content is a serialized page, not a page.

    An agent that pastes a tool call's arguments, or a JSON-decoded string that
    still carries its escapes, sends `---\\ntitle: ...` (a backslash and an `n`,
    four characters) where a document has a newline. `FRONTMATTER_RE` does not
    match it, so the write used to fall through to `_generated_page`, which
    treats it as body text under a fresh header — the page on disk then has an
    empty shell frontmatter and the real one buried in the body as literal
    text, invisible to search, context packs and lint. Catch the shapes that
    can only mean "this is a serialization, not a page" and refuse with a
    message that says what to send instead.
    """
    head = content.lstrip()
    if head.startswith('{"content"') or "</arg_key>" in content or "<arg_value>" in content:
        raise WriteRejected(
            422,
            f"content for {path} looks like a serialized tool call, not a Markdown document; "
            "send the page itself (starting with `---` and a real newline) in `content`",
        )
    if "---\\n" in content[:200] or content[:200].startswith("---\\"):
        raise WriteRejected(
            422,
            f"content for {path} carries escaped newlines (literal `\\\\n`) where a document "
            "needs real ones; decode the string before sending, or send the body with `path` empty",
        )


def _carry_over_metadata(target: Path, tags, sources, summary) -> tuple[list[str], list[str], str]:
    """Keep an existing page's frontmatter the caller did not mention.

    `None` means the field was omitted from the request; `""` or `[]` means the
    caller asked for it to be emptied. Resolving that distinction here, at the
    write, is what stops a body-only update from wiping the tags, sources and
    summary that retrieval ranks on — a page silently drops out of search.
    """
    if target.exists():
        front = split_frontmatter(target.read_text(encoding="utf-8"))[0]
        existing = parse_frontmatter(front)
        if tags is None:
            tags = [str(tag) for tag in existing.get("tags") or [] if str(tag)]
        if sources is None:
            sources = [str(source) for source in existing.get("sources") or [] if str(source)]
        if summary is None:
            summary = str(existing.get("summary") or "")
    return list(tags or []), list(sources or []), summary or ""


#: The keys this module writes itself on every generated page. Anything else in
#: a header — lifecycle, base_confidence, superseded_by, aliases, a nested
#: provenance map — was put there by the tools and people that own it, and an
#: update that does not name it must leave it on the page.
_MANAGED_KEYS = frozenset({"title", "category", "tags", "sources", "summary", "created", "updated"})

#: What a page is until a person moves it. The state machine lets only creation
#: set `draft` (trust.ILLEGAL_TRANSITIONS), so the write door stamps it on a
#: header that names no lifecycle, rather than leave the page outside the
#: lifecycle ledger until someone remembers. A literal, like
#: sources.SUPERSEDED_LIFECYCLE: this is the core-only fallback door and must
#: not import `trust`; a test pins that both are in trust.ALLOWED_LIFECYCLES.
DRAFT_LIFECYCLE = "draft"


def _unmanaged_blocks(front: str) -> list[tuple[str, str]]:
    """``(key, text)`` for every entry of a frontmatter block this module does
    not write, its text verbatim.

    A top-level line starts an entry; indented and blank lines below it belong
    to it, so a nested mapping or a block list survives byte-for-byte. A
    top-level line with no key (a comment) is an entry of its own.
    """
    blocks: list[tuple[str, list[str]]] = []
    for line in front.splitlines():
        if line.strip() and line[:1] not in (" ", "\t"):
            key = line.split(":", 1)[0].strip() if ":" in line else ""
            blocks.append((key, [line]))
        elif blocks:
            blocks[-1][1].append(line)
    kept = []
    for key, lines in blocks:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines and key not in _MANAGED_KEYS:
            kept.append((key, "\n".join(lines)))
    return kept


def _generated_page(title, category, content, tags, sources, summary, target,
                    supplied_front: str = "", today: str = "") -> tuple[str, str, str]:
    """The page as written: this module's header, then what the caller's
    document carried that the header does not cover, then what the existing
    page had. The caller's keys win over the page's; a key named nowhere else
    keeps its place and its text. A header that names no lifecycle anywhere
    is stamped `draft`, dated today: the author's own value, sent in a
    document or already on the page, always wins."""
    today = today or clock.today(clock.wiki_timezone(VAULT))
    created = str(parse_frontmatter(supplied_front).get("created") or "") if supplied_front else ""
    kept = _unmanaged_blocks(supplied_front)
    if target.exists():
        front = split_frontmatter(target.read_text(encoding="utf-8"))[0]
        if not created:
            created = str(parse_frontmatter(front).get("created") or "")
        named = {key for key, _ in kept}
        kept += [block for block in _unmanaged_blocks(front) if block[0] not in named]
    created = created or today
    stamped = []
    if not any(key == "lifecycle" for key, _ in kept):
        stamped.append(f"lifecycle: {DRAFT_LIFECYCLE}")
        if not any(key == "lifecycle_changed" for key, _ in kept):
            stamped.append(f"lifecycle_changed: {today}")
    front = "\n".join([
        "---", _folded("title", title), f"category: {_category_slug(category)}",
        "tags: [" + ", ".join(tags or []) + "]",
        "sources: [" + ", ".join(sources or []) + "]",
        _folded("summary", summary) if summary else "summary:",
        f"created: {created}", f"updated: {today}",
        *stamped,
        *(text for _, text in kept),
        "---", "", "",
    ])
    return front + content.rstrip() + "\n", created, today


def _store_page(rel: str, target: Path, title: str, document: str,
                *, created: str = "", updated: str = "") -> dict[str, Any]:
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(target, document)
    from obsidian_wiki import memory as mem

    mem.append_log(VAULT, "API_WRITE", {"page": rel, "title": title})
    return {"path": rel, "created": created, "updated": updated,
            "warnings": page_warnings(rel, document)}


def page_warnings(rel: str, document: str, vault: Path | None = None) -> list[str]:
    """What `lint` will say about the page as written, in lint's own words.

    Every write door returns these with the page, so the author sees the
    problem while still holding the document. `vault` is the page's vault when
    it is not the one this module is bound to (the Python client's).
    """
    return _project_warnings(document, vault) + _frontmatter_warnings(rel, document) + _summary_warning(rel, document)


def _project_warnings(document: str, vault: Path | None = None) -> list[str]:
    """Warn when the page's `project:` names no page under `projects/`.

    Checked on the document as written, not on a parameter: `project:` travels
    inside a complete-document `content`, and `_generated_page` never emits it.
    A warning rather than a refusal — the first page of a new project arrives
    before its project page, and refusing it would make the normal order
    impossible. `memory raw` reports the same fact for pages already on disk.
    """
    project = str(parse_frontmatter(split_frontmatter(document)[0]).get("project") or "").strip()
    if not project or project.lower() == "null":
        return []
    # Imported only for the page that names a project: most name none, and a
    # write does not otherwise load the module.
    from obsidian_wiki.raw_status import _nearest, registered_projects

    registered = registered_projects(vault or VAULT)
    if project in registered or project.casefold() in {name.casefold() for name in registered}:
        return []
    nearest = _nearest(project, registered)
    hint = f"; nearest registered name is '{nearest}'" if nearest else "; no project page like it"
    return [f"project '{project}' has no page under projects/{hint}"]


def _frontmatter_warnings(rel: str, document: str) -> list[str]:
    """Name the frontmatter keys `lint` will report missing on the page as written.

    A `path` write stores the document as sent, so a header without `category`,
    `tags`, `sources` or `created` lands as written, and only a later `lint`
    says so. Checked with lint's own rule, on the document as stored. A page in
    a folder lint skips (`_raw/` is a rough capture by design) warns nothing.
    """
    if skipped_dir(rel, PAGE_HEALTH_SKIP_DIRS) or not FRONTMATTER_RE.match(document):
        return []
    missing = missing_frontmatter_fields(split_frontmatter(document)[0])
    if not missing:
        return []
    return [f"frontmatter names no {', '.join(missing)}; lint will report this page, add them to the header"]


def _summary_warning(rel: str, document: str) -> list[str]:
    """Say when the page can be found by its title words alone.

    Search scores a page's title and summary, never its body, so a page with
    no summary is invisible to every query that does not use its title. `lint`
    reports it as `missing_summaries`, or as `unsearchable_raw_notes` for a
    `_raw/` note that carries frontmatter; said here while the author still
    holds the document. A note with no frontmatter at all is a rough capture by
    design and warns nothing, as in lint.
    """
    front = split_frontmatter(document)[0]
    if not front:
        return []
    in_raw = rel.split("/", 1)[0] == "_raw"
    if not in_raw and skipped_dir(rel, PAGE_HEALTH_SKIP_DIRS):
        return []
    if str(parse_frontmatter(front).get("summary") or "").strip():
        return []
    finding = "unsearchable_raw_notes" if in_raw else "missing_summaries"
    return [f"summary is empty: search scores a page's title and summary, never its body, so this page is found "
            f"by its title words alone (lint reports {finding}); send a summary"]


@dataclass
class PageWrite:
    title: str
    # No default: `memory_write` requires it, and a bulk page that quietly lands
    # in `concepts/` because the caller forgot the field is misplaced in a way
    # nothing reports — the write succeeds, the page is just in the wrong folder.
    category: str
    content: str
    tags: list[str] | None = None
    sources: list[str] | None = None
    summary: str | None = None
    upsert: bool = True
    path: str = ""
