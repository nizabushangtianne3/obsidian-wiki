"""Nothing the fork ships may send a user to the upstream repository to install it.

`Ar9av/obsidian-wiki` owns the PyPI project, the Claude Code marketplace and the
`io.github.Ar9av` registry namespace. A command, a prompt or a docs link that names
it installs upstream's build — none of this fork's fixes — under the same name. The
install commands were fixed first (test_update_check); this covers the other
install paths: the agent-driven setup prompt, `git clone`, every plugin marketplace,
and the README's navigation into docs that carry those instructions.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_UPSTREAM = r"[Aa]r9av/obsidian-wiki"
_INSTALL_COMMAND = re.compile(
    rf"(?i)(?:marketplace add|plugin install|plugin add|git clone|extensions install|set up my wiki)[^\n]*{_UPSTREAM}"
)
_UPSTREAM_DOCS_LINK = re.compile(rf"https://(?:github\.com|[\w.]*githubusercontent\.com)/{_UPSTREAM}/(?:blob|tree)/")


def _shipped_docs() -> list[Path]:
    return [*ROOT.glob("README*.md"), *ROOT.glob("docs/*.md"), ROOT / "SETUP.md", *ROOT.glob("skills/*/SKILL.md")]


def _shipped_code() -> list[Path]:
    found = [*ROOT.glob(".claude-plugin/*.json"), *ROOT.glob(".agents/**/*"), *ROOT.glob(".claude/**/*.md")]
    return [p for p in found if p.is_file()]


@pytest.mark.parametrize("path", _shipped_docs() + _shipped_code(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_no_install_command_or_prompt_names_the_upstream_repository(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert not _INSTALL_COMMAND.search(text), path


@pytest.mark.parametrize("path", sorted(ROOT.glob("README*.md")), ids=lambda p: p.name)
def test_readmes_navigate_within_this_repository(path: Path) -> None:
    """A README link into upstream's docs shows upstream's `pip install obsidian-wiki`
    on the very page a reader came from for this fork's install; images served from
    upstream would show upstream's UI. Everything navigates relatively now, and each
    relative target must exist here."""
    text = path.read_text(encoding="utf-8")
    assert not _UPSTREAM_DOCS_LINK.search(text), path
    targets = re.findall(r'\]\(([^)\s#]+)(?:#[^)]*)?\)', text) + re.findall(r'(?:src|srcset)="([^"]+)"', text)
    relative = [t.split()[0] for t in targets if not t.startswith(("http://", "https://", "mailto:", "#"))]
    assert relative, "expected relative links to check"
    missing = [t for t in relative if not (ROOT / t).exists()]
    assert not missing, missing
