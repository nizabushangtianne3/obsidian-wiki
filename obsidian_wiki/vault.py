"""Shared vault primitives: frontmatter splitting, skip dirs, and the page walker.

Every module that reads pages out of a vault goes through these, so a vault
parses and walks the same way no matter which command touches it (#238).
Modules layer their own extra skip dirs / reserved files on top.
"""

from __future__ import annotations

import fnmatch
import os
import re
from pathlib import Path
from typing import Iterable, Callable

#: Staging, archive, and tool-owned directories that never hold knowledge pages.
#: Dot-prefixed paths (`.venv`, `.git`, `.obsidian`) are skipped wholesale by
#: `iter_md`; this list adds the non-hidden equivalents.
#:
#: This is the single source of truth. Six modules used to keep their own copy
#: and add a directory here or there, which is how `context_pack` ended up
#: packaging the todo table as page content while `memory` and `lint` skipped
#: it. A directory that is tool state belongs in this set, not in a caller's
#: private addition.
SKIP_DIRS = frozenset({
    "_raw", "_archived", "_staging", "_archives",
    # A folder's split index files (memory.INDEX_SPLIT_DIR): catalogs, not pages.
    "_index",
    # `memory`'s own state: owner profile, todo table, facts, trust ledger.
    # Written by `memory todo` / `memory profile`, never by an author.
    "_meta",
    # Voice and fact-check output (`voice check _readouts/post.md`): drafts
    # produced from pages, not knowledge in their own right.
    "_readouts",
    ".obsidian", ".git", "venv", "node_modules", "__pycache__",
})

#: Folders the page-health rules leave alone: the tool state above plus
#: `_bootstrap`, which holds installed copies of skills and instructions —
#: graph pages (`duplicate_stems` reads them) but not authored knowledge. lint
#: skips them, and so do the write doors' warnings, so neither reports a page
#: the other does not.
PAGE_HEALTH_SKIP_DIRS = SKIP_DIRS | {"_bootstrap"}

def is_vault_root(folder: Path) -> bool:
    """True if `folder` is itself a wiki vault, by the two files setup always writes.

    A rebuild archive (`_archives/<timestamp>/`) keeps copies of both, so it is
    ruled out: from inside one, the vault is the folder that holds `_archives`.
    """
    return (
        folder.parent.name != "_archives"
        and (folder / ".manifest.json").is_file()
        and (folder / "index.md").is_file()
    )


#: CRLF-tolerant so a vault edited on Windows parses the same as one from Unix.
FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---(?:\r?\n|$)", re.DOTALL)


#: The keys every page header carries. `missing_frontmatter_fields` is the one
#: rule for which of them a header lacks: lint's `missing_frontmatter` finding
#: and the write doors' warnings both read it, so a page the writer lets through
#: is reported in the same words lint uses. It lives here, below both, so that
#: writing a page never imports `lint` for it.
REQUIRED_FRONTMATTER = ("title", "category", "tags", "sources", "created", "updated")
FIELD_RE = re.compile(r"^([A-Za-z_][\w-]*):", re.MULTILINE)


def missing_frontmatter_fields(frontmatter: str) -> list[str]:
    """The required keys a frontmatter block does not name, in REQUIRED_FRONTMATTER order."""
    present = set(FIELD_RE.findall(frontmatter))
    return [field for field in REQUIRED_FRONTMATTER if field not in present]
# A bare `>`, `>-`, `>+`, `|`, `|-`, `|+` (optionally followed by an indent
# indicator digit) marks a YAML block scalar — the real value lives on the
# following indented lines, not on this line.
BLOCK_SCALAR_RE = re.compile(r"^[>|][+-]?\d*$")

#: Chinese characters, Japanese kana and Korean syllables, for use inside a regex class.
CJK_CHARS = r"\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
CJK_RE = re.compile(f"[{CJK_CHARS}]+")
# Question wording that says nothing about the topic. Longest first.
_CJK_QUESTION_RE = re.compile(
    "為什麼|为什么|是什麼|是什么|什麼是|什么是|怎麼做|怎么做|怎麼樣|怎么样|是多少"
    "|什麼|什么|如何|怎麼|怎么|怎樣|怎样|多少|哪些|是否"
    "|とは|ですか|ますか|なぜ|どうやって"
)


def cjk_split(words: Iterable[str]) -> list[str]:
    """Replace each word holding Chinese, Japanese or Korean text with searchable parts.

    Those scripts are written without spaces (or, in Korean, with particles attached),
    so a whole question arrives as one "word" that no page contains. Each run is kept
    whole, for exact hits, and also cut into overlapping two-character pairs. Match the
    parts as plain substrings: there is no word boundary inside a run. Other words
    pass through unchanged.
    """
    # ponytail: pairs, not real word segmentation; a pair straddling two words is noise. Use a segmenter if precision needs it.
    words = list(words)
    if not any(CJK_RE.search(word) for word in words):
        return words
    out: list[str] = []
    for word in words:
        if not CJK_RE.search(word):
            out.append(word)
            continue
        out.extend(re.findall(r"[\w./+#-]*\w", CJK_RE.sub(" ", word)))
        for run in CJK_RE.findall(word):
            out.append(run)
            for piece in _CJK_QUESTION_RE.split(run):
                out.extend(piece[i:i + 2] for i in range(max(len(piece) - 1, 1)) if piece)
    return list(dict.fromkeys(out))


def split_frontmatter(text: str) -> tuple[str, str]:
    """(frontmatter, body); frontmatter is "" when the page has none."""
    match = FRONTMATTER_RE.match(text)
    return (match.group(1), text[match.end():]) if match else ("", text)


def join_wrapped(frontmatter: str) -> str:
    """Put each value that wraps onto later lines back on its `key:` line.

    YAML writers wrap long plain text, quoted text and `[a, b]` lists. The
    frontmatter readers work line by line, so without this they keep only the
    first line. Block scalars and block lists are left as they are.
    """
    out: list[str] = []
    joining = False
    for line in frontmatter.splitlines():
        if joining and not line.strip():
            continue
        if joining and line.startswith((" ", "\t", "]")):
            part = line.strip()
            if out[-1].endswith("\\"):  # PyYAML's break inside double quotes: `\` ends the line, `\ ` opens the next
                out[-1] = out[-1][:-1] + part.removeprefix("\\")
            else:
                out[-1] += " " + part
            continue
        key, colon, value = line.partition(":")
        value = value.strip()
        joining = bool(
            colon and value and not key.startswith((" ", "\t", "-", "#"))
            and not value.startswith("#") and not BLOCK_SCALAR_RE.match(value.split(" #")[0].strip())
        )
        out.append(line.rstrip() if joining else line)
    return "\n".join(out)


_NESTED_FRONTMATTER_RE = re.compile(r"\A\s*---\r?\n.*?\r?\n---\r?\n", re.DOTALL)


def body_fingerprint(text: str) -> str:
    """Canonical body text used to detect the same knowledge under two paths.

    Only the body participates: dates and tags in frontmatter must not make two
    identical bodies look different. Some ingests left a second frontmatter
    block in the body; strip that metadata too before normalizing whitespace.
    """
    body = split_frontmatter(text)[1]
    body = _NESTED_FRONTMATTER_RE.sub("", body)
    return " ".join(body.split())


def okignore_patterns(vault: Path) -> list[str]:
    """Patterns from the vault-root `.okignore` (gitignore syntax, subset)."""
    try:
        lines = (vault / ".okignore").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    # ponytail: no `!` negation or `**`-specific semantics; add if a vault needs them.
    return [
        line.strip().rstrip("/") for line in lines
        if line.strip() and not line.strip().startswith(("#", "!"))
    ]


def okignored(rel: Path | str, patterns: list[str]) -> bool:
    """True if vault-relative `rel` is excluded by any `.okignore` pattern.

    A pattern without a slash matches any path component (`_inbox`, `*.draft.md`);
    one with a slash is anchored to the vault root and matches that path or
    anything beneath it (`/drafts`, `notes/old`).
    """
    if not patterns:
        return False
    parts = rel.split("/") if isinstance(rel, str) else rel.parts
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    for pattern in patterns:
        if "/" in pattern:
            anchored = pattern.lstrip("/")
            if any(fnmatch.fnmatchcase(prefix, anchored) for prefix in prefixes):
                return True
        elif any(fnmatch.fnmatchcase(part, pattern) for part in parts):
            return True
    return False


#: Instructions for coding agents, not knowledge, wherever they sit: a vault
#: built from per-project sub-wikis carries one per project. A `README.md` is
#: only excluded at the vault root, where it describes the vault itself.
AGENT_INSTRUCTION_FILES = frozenset({"AGENTS.md", "CLAUDE.md", "GEMINI.md"})


def is_instruction_file(rel: Path | str) -> bool:
    """True if vault-relative `rel` is an agent-instruction file, not a page."""
    if isinstance(rel, str):
        name = rel.rsplit("/", 1)[-1]
        return name in AGENT_INSTRUCTION_FILES or ("/" not in rel and name == "README.md")
    return rel.name in AGENT_INSTRUCTION_FILES or (len(rel.parts) == 1 and rel.name == "README.md")


def skipped_dir(rel: Path | str, skip_dirs: Iterable[str] = SKIP_DIRS) -> bool:
    """True if any component of vault-relative `rel` is hidden or in `skip_dirs`."""
    parts = rel.split("/") if isinstance(rel, str) else rel.parts
    return any(part in skip_dirs or part.startswith(".") for part in parts)


def _walk_md(vault: Path, prune: Callable[[str], bool] | None = None) -> Iterable[Path]:
    """Every `.md` under `vault`, descending into symlinked directories.

    Obsidian follows a symlinked folder as part of the vault, but `Path.rglob`
    does not descend into one before Python 3.13, so a vault that mounts its
    project folders by symlink looked empty and `memory index` dropped their
    entries. A directory whose real path was already visited is pruned, which
    breaks symlink loops.

    `prune(name)` is asked about every directory *before* the walk enters it.
    A skipped subtree is never listed, so a vault with 240 notes under `_raw/`
    does not pay for 240 `relative_to` calls every time `iter_md` runs — the
    per-file filters in `iter_md` still see only the files that survived.
    Nothing that depends on entering a directory (symlink loop detection,
    `.okignore` on nested paths) is affected: pruning is by name only.
    """
    seen: set[str] = set()
    for root, dirs, files in os.walk(vault, followlinks=True):
        real = os.path.realpath(root)
        if real in seen:
            dirs[:] = []
            continue
        seen.add(real)
        if prune is not None:
            # In place: os.walk reads `dirs` to decide where to descend next.
            dirs[:] = [name for name in dirs if not prune(name)]
        for name in files:
            if name.endswith(".md"):
                yield Path(root) / name


def iter_instruction_files(vault: Path, skip_dirs: Iterable[str] = SKIP_DIRS) -> list[tuple[Path, str]]:
    """The agent-instruction files `iter_md` leaves out. Not pages, but real
    files a `[[CLAUDE]]` link opens, so link checks must still find them."""
    kept = []
    for path in _walk_md(vault):
        rel = rel_posix(path, vault)
        if rel is None:
            continue
        if is_instruction_file(rel) and not skipped_dir(rel, skip_dirs):
            kept.append((path, rel))
    return sorted(kept)


def iter_md_under(vault: Path, root: Path) -> list[Path]:
    """Every `.md` under `root` (a directory in `vault`), sorted, minus `.okignore`.

    For the tool-owned subtrees `iter_md` skips, such as `_staging/` and `_raw/`.
    `rglob` rather than `_walk_md`: a symlinked folder here isn't part of the vault
    the way a mounted project folder is, and it could lead out of the vault.
    """
    patterns = okignore_patterns(vault)
    kept = []
    for path in root.rglob("*.md"):
        rel = rel_posix(path, vault)
        if rel is None:
            rel = path.relative_to(vault).as_posix()
        if not okignored(rel, patterns):
            kept.append(path)
    return sorted(kept)


def iter_md(vault: Path, skip_dirs: Iterable[str] = SKIP_DIRS) -> list[Path]:
    """Every `.md` page under `vault`, sorted, minus hidden/skipped dirs,
    agent-instruction files, and `.okignore`.

    Directories named in `skip_dirs` (and hidden ones) are pruned before the
    walk enters them, and the relative path comes from the walk as a string,
    so no `PurePath` parsing runs per file at all.
    """
    skip = frozenset(skip_dirs)
    patterns = okignore_patterns(vault)

    def prune(name: str) -> bool:
        return name in skip or name.startswith(".")

    kept = []
    for path in _walk_md(vault, prune):
        rel = rel_posix(path, vault)
        if rel is None:
            continue
        if not is_instruction_file(rel) and not okignored(rel, patterns):
            kept.append(path)
    return sorted(kept)


def rel_posix(path: Path, vault: Path) -> str | None:
    """Vault-relative POSIX path as a string, without paying for PurePath parsing.

    `os.walk` hands back paths built from `str(vault)`, so a plain prefix slice is
    normally enough; anything unexpected falls back to `relative_to`.
    """
    base = str(vault)
    text = str(path)
    prefix = base if base.endswith(os.sep) else base + os.sep
    if text.startswith(prefix):
        return text[len(prefix):].replace(os.sep, "/")
    try:
        return path.relative_to(vault).as_posix()
    except ValueError:
        return None


def iter_md_with_rel(vault: Path, skip_dirs: Iterable[str] = SKIP_DIRS) -> list[tuple[Path, str]]:
    """Every `.md` page under `vault`, sorted, paired with its vault-relative POSIX path.

    Same selection as `iter_md` but hands the relative path back too, so a caller
    that needs both does not pay for `relative_to` a second time.
    """
    skip = frozenset(skip_dirs)
    patterns = okignore_patterns(vault)

    def prune(name: str) -> bool:
        return name in skip or name.startswith(".")

    kept = []
    for path in _walk_md(vault, prune):
        rel = rel_posix(path, vault)
        if rel is None:
            continue
        if not is_instruction_file(rel) and not okignored(rel, patterns):
            kept.append((path, rel))
    kept.sort(key=lambda item: item[1])
    return kept


#: Frontmatter key that marks a merged-away page as a pointer to its canonical
#: replacement. `wiki-dedup` writes such a stub; it carries no content of its
#: own, so every reader must skip it instead of indexing the same page twice.
REDIRECTS_TO_RE = re.compile(r"^redirects_to\s*:.*$", re.MULTILINE)


def is_redirect_stub(path: Path) -> bool:
    """True if `path` is a `redirects_to:` stub rather than a content page."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    frontmatter = split_frontmatter(text)[0]
    return bool(REDIRECTS_TO_RE.search(frontmatter))


# Windows opens a device, not a file, for these names in any folder: a write to
# `con.md` goes to the console and one to `nul.md` to the bit bucket — both
# report success and no page lands; `aux.md` fails with "no such file"; and a
# read of `con.md` blocks. Refused in one spelling on every platform, so a vault
# made on a Mac stays in step with its Windows copy. `com0` is a port nobody
# has, not a device; `¹²³` are too. Lives here, a leaf, so that `staging` can
# refuse such a path without importing `page_names` (and through it `memory`).
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{kind}{digit}" for kind in ("com", "lpt") for digit in "123456789¹²³"}
)


def is_device_name(name: str) -> bool:
    """True for `con`, `aux.md`, `COM1`, `lpt¹.txt`: a segment Windows turns into a device.

    The test is on the part before the first dot, as Windows does it, so
    `con.notes.md` is the console too and `console.md` is a page.
    """
    return name.split(".", 1)[0].rstrip(" ").lower() in _DEVICE_NAMES
