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
