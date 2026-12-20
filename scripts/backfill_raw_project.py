"""Fill in a missing ``project:`` on ``_raw/`` notes that clearly belong to one.

``memory raw`` groups the backlog by ``project:`` so it can be worked project by
project. A note written without that field lands in "(no project)" no matter how
obvious its project is, and the grouping silently stops being useful — on this
vault 97 of 178 notes had no ``project:`` while 88 of them named their project
in the filename.

Only a name that appears in the filename or in the first tag is used, and only
when a page for it exists under ``projects/``. Anything else is left alone: a
wrong ``project:`` is worse than a missing one, because it moves the note into
someone else's backlog.

Idempotent: re-running on an already-filled vault changes nothing.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


def registered_projects(vault: Path) -> set[str]:
    root = vault / "projects"
    if not root.is_dir():
        return set()
    names = {p.stem for p in root.glob("*.md")}
    names |= {p.parent.name for p in root.glob("*/*.md") if p.parent.name == p.stem}
    return names


def _first_tag(frontmatter: str) -> str:
    match = re.search(r"(?m)^tags:\s*\[(.*?)\]", frontmatter)
    if not match or not match.group(1).strip():
        return ""
    return match.group(1).split(",")[0].strip().strip("\"'")


def _declared_project(frontmatter: str) -> str | None:
    match = re.search(r"(?m)^project:\s*(.*)$", frontmatter)
    if not match:
        return None
    value = match.group(1).strip().strip("\"'")
    return value or None


def _split(text: str) -> tuple[str, str, str] | None:
    """Return (frontmatter with fences, frontmatter body, rest) or None."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    body = text[3:end]
    return text[: end + 4], body, text[end + 4 :]


def infer_project(path: Path, frontmatter: str, registered: set[str]) -> str:
    """The project this note clearly belongs to, or "" when unclear."""
    folded_registered = {name.casefold(): name for name in registered}
    haystacks = [path.stem.casefold(), _first_tag(frontmatter).casefold()]
    # Longest first, so "smart-retry-ci" wins over "smart-retry" when both match.
    for name in sorted(folded_registered, key=len, reverse=True):
        if any(name in haystack for haystack in haystacks if haystack):
            return folded_registered[name]
    return ""


def backfill(vault: Path, *, write: bool = False) -> list[tuple[str, str]]:
    registered = registered_projects(vault)
    raw = vault / "_raw"
    if not raw.is_dir():
        return []
    changed: list[tuple[str, str]] = []
    for path in sorted(raw.glob("*.md")):
        # newline="" keeps the file's own line endings: reading in text mode and
        # writing back would rewrite every CRLF as LF and turn a one-field
        # change into a whole-file diff.
        with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            text = handle.read()
        parts = _split(text)
        if parts is None:
            continue
        _whole, frontmatter, _rest = parts
        if _declared_project(frontmatter) is not None:
            continue
        project = infer_project(path, frontmatter, registered)
        if not project:
            continue
        changed.append((path.relative_to(vault).as_posix(), project))
        if write:
            # Append after the fences' last field. Keep the trailing run of newlines
            # exactly as it was (it may be "\r\n" or "\n\n"), so the only change to
            # the file is the inserted field — not a whole-file line-ending rewrite.
            trailing = frontmatter[len(frontmatter.rstrip("\r\n")) :]
            newline = "\r\n" if "\r\n" in frontmatter else "\n"
            new_frontmatter = (
                frontmatter.rstrip("\r\n") + newline + f"project: {project}" + trailing
            )
            with path.open("w", encoding="utf-8", newline="") as handle:
                handle.write(text[:3] + new_frontmatter + text[3 + len(frontmatter) :])
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("vault", type=Path)
    parser.add_argument("--write", action="store_true", help="apply; default is a dry run")
    args = parser.parse_args(argv)
    changed = backfill(args.vault, write=args.write)
    for relative, project in changed:
        print(f"{relative}  <-  {project}")
    print(f"{len(changed)} note(s) {'updated' if args.write else 'would be updated'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
