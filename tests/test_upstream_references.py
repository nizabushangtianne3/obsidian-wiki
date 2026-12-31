"""Nothing the fork ships may send a user to the upstream repository to install it.

`Ar9av/obsidian-wiki` owns the PyPI project, the Claude Code marketplace and the
`io.github.Ar9av` registry namespace. A command, a prompt or a docs link that names
it installs upstream's build — none of this fork's fixes — under the same name. The
install commands were fixed first (test_update_check); this covers the other
install paths: the agent-driven setup prompt, `git clone`, every plugin marketplace,
and the README's navigation into docs that carry those instructions.
"""

from __future__ import annotations

import json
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

_UPSTREAM_REPO = re.compile(r"[Aa]r9av/obsidian-wiki(?!/pull)")
_SKIP_PARTS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv", "venv", "tests", "ui"}
_SHIPPED_SUFFIXES = {".md", ".py", ".json", ".toml", ".yml", ".yaml", ".sh", ".ps1", ".txt", ".jsx", ".js", ".html"}


def _shipped_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if any(part in _SKIP_PARTS for part in rel.parts[:-1]) or path.name.endswith(".egg-info"):
            continue
        if rel.parts[:1] == ("ui",) and not rel.as_posix().startswith("ui/src/"):
            continue
        if path.is_file() and path.suffix in _SHIPPED_SUFFIXES:
            files.append(path)
    return sorted(files)


def test_nothing_shipped_names_the_upstream_repository() -> None:
    """Every remaining mention of `Ar9av/obsidian-wiki` was an executable artifact
    or a pointer: `install-hermes --source` defaulted to it (Hermes then fetched all
    42 skills from upstream and tracked upstream for updates), the setup skill's
    fallback curl'd the Stop hook from upstream, SECURITY.md sent vulnerability
    reports upstream, the Codex plugin manifest and pyproject pointed home there.
    Attribution stays (author fields, the PRs badge, the PR a benchmark cites)."""
    offenders = []
    for path in _shipped_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), 1):
            if _UPSTREAM_REPO.search(line):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{line_no}: {line.strip()[:100]}")
    assert not offenders, "\n".join(offenders)


def test_fork_pointers_are_bound_to_the_one_constant(tmp_path, capsys) -> None:
    from obsidian_wiki import codex_plugin, cli, hermes_install, update_check

    assert update_check.REPO == "nizabushangtianne3/obsidian-wiki"
    (tmp_path / "profile").mkdir()
    args = cli.build_parser().parse_args(
        ["install-hermes", "--hermes-home", str(tmp_path / "profile"), "--dry-run", "--skill", "wiki-query"])
    assert args.source == update_check.REPO
    assert hermes_install.install(args, ["wiki-query"]) == 0
    assert f"raw.githubusercontent.com/{update_check.REPO}/HEAD/skills/wiki-query/SKILL.md" in capsys.readouterr().out

    manifest = codex_plugin.manifest(["wiki-query"])
    assert manifest["homepage"] == update_check.FORK_URL and manifest["repository"] == update_check.FORK_URL
    assert manifest["author"] == {"name": "Ar9av", "url": "https://github.com/Ar9av"}  # attribution stays

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for key in ("Homepage", "Repository", "Issues"):
        assert f'{key} = "{update_check.FORK_URL}' in pyproject, key
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["homepage"] == update_check.FORK_URL and plugin["repository"] == update_check.FORK_URL
    assert plugin["author"]["name"] == "Ar9av"
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert marketplace["plugins"][0]["homepage"] == update_check.FORK_URL
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert f"{update_check.FORK_URL}/security/advisories/new" in security
