"""Relative links in the docs, the skills and the READMEs must resolve.

Pages get renamed and folders reorganised; a `[text](old/path.md)` left behind
is found only by whoever clicks it. This reads every English Markdown file
that ships or documents the package, drops code (examples such as
`[text](path.md)` are syntax, not links) and checks each relative target
exists. Translations are advisory like everywhere else and not scanned.
"""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_HTML = re.compile(r'<(?:a|img)\b[^>]*?(?:href|src)="([^"]+)"')
_FENCED = re.compile(r"(?ms)^```.*?^```[^\n]*")
_INLINE = re.compile(r"``[^`\n]*``|`[^`\n]*`")
_EXTERNAL = ("http://", "https://", "mailto:", "tel:", "data:", "codex://", "obsidian://",
             "chrome-extension://", "javascript:", "…")
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def broken_links(text: str, base: Path) -> list[str]:
    """Targets in *text* that are relative, outside code, and do not exist under *base*."""
    text = _INLINE.sub("", _FENCED.sub("", text))
    missing = []
    for match in [*_LINK.finditer(text), *_HTML.finditer(text)]:
        target = match.group(1).strip()
        if not target or target.startswith("#") or target.startswith(_EXTERNAL) or _SCHEME.match(target):
            continue
        path = urllib.parse.unquote(target.split("#")[0].split("?")[0])
        if path and not (base / path).resolve().exists():
            missing.append(target)
    return missing


def _documents() -> list[Path]:
    files = [
        *ROOT.glob("docs/*.md"), *ROOT.glob("skills/**/*.md"), *ROOT.glob(".claude/**/*.md"),
        *ROOT.glob("README*.md"), *(ROOT / name for name in ("AGENTS.md", "SETUP.md", "CONTEXT.md")),
    ]
    return sorted(p for p in files if p.is_file() and ".zh-" not in p.name)


def test_every_relative_link_resolves() -> None:
    broken = {
        path.relative_to(ROOT).as_posix(): broken_links(path.read_text(encoding="utf-8"), path.parent)
        for path in _documents()
    }
    broken = {path: targets for path, targets in broken.items() if targets}
    assert not broken, "\n".join(f"{path}: {targets}" for path, targets in broken.items())


def test_the_scanner_skips_code_and_flags_a_real_broken_link(tmp_path: Path) -> None:
    (tmp_path / "real.md").write_text("ok\n", encoding="utf-8")
    text = (
        "A [good](real.md#anchor) one and a [bad](missing.md) one.\n"
        "```md\n[example](path.md)\n```\n"
        "Inline `[text](path.md)` and `` [x](path.md) `` count as code.\n"
        "External [site](https://example.com/x) and [anchor](#only) are not files.\n"
    )
    assert broken_links(text, tmp_path) == ["missing.md"]


# A page nobody links to cannot be found; `memory.md` and `python-api.md` were
# reachable only from the README's tables, and `code-understand` had no row in
# the skills reference at all.
_INDEX_LINK = re.compile(r"\(([^)#\s]+\.md)(?:#[^)]*)?\)")
_SKILL_ROW = re.compile(r"^\|\s*`([a-z0-9-]+)`\s*\|", re.M)


def unindexed_pages(docs_dir: Path) -> list[str]:
    """English pages under *docs_dir* that `README.md` there does not link."""
    index_path = docs_dir / "README.md"
    linked = set(_INDEX_LINK.findall(index_path.read_text(encoding="utf-8"))) if index_path.is_file() else set()
    pages = sorted(p.name for p in docs_dir.glob("*.md") if ".zh-" not in p.name and p.name != "README.md")
    return [page for page in pages if page not in linked]


def unlisted_skills(skills_dir: Path, reference: str) -> list[str]:
    """Skill folders under *skills_dir* without a `| `name` |` row in *reference*.

    Rows that name skills from elsewhere (the companion Obsidian skills) are
    fine: the reference may document more than this repository ships.
    """
    listed = set(_SKILL_ROW.findall(reference))
    return sorted(path.parent.name for path in skills_dir.glob("*/SKILL.md") if path.parent.name not in listed)


def test_docs_index_lists_every_page() -> None:
    assert unindexed_pages(ROOT / "docs") == []


def test_skills_reference_lists_every_skill() -> None:
    assert unlisted_skills(ROOT / "skills", (ROOT / "docs" / "skills.md").read_text(encoding="utf-8")) == []


def test_index_and_skill_scanners_report_what_is_missing(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("| [a](a.md) |\n", encoding="utf-8")
    (tmp_path / "a.md").write_text("a\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("b\n", encoding="utf-8")
    (tmp_path / "b.zh-CN.md").write_text("b\n", encoding="utf-8")
    assert unindexed_pages(tmp_path) == ["b.md"], "translations are advisory and not indexed"

    skills = tmp_path / "skills"
    (skills / "x").mkdir(parents=True)
    (skills / "x" / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
    reference = "| Skill |\n|---|\n| `y` | documented elsewhere |\n"
    assert unlisted_skills(skills, reference) == ["x"]
