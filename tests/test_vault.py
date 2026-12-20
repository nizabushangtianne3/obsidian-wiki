"""Every vault walker and frontmatter reader agrees (#238).

Before obsidian_wiki/vault.py each module had its own walker and regex, and
context-pack/memory ignored .okignore. These pin that they now see the same
vault.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from obsidian_wiki.context_pack import load_pages
from obsidian_wiki.graph_analysis import iter_pages
from obsidian_wiki.lint import lint_vault
from obsidian_wiki.memory import scan_pages
from obsidian_wiki.trust import iter_trust_pages
import obsidian_wiki.vault as vault_mod
from obsidian_wiki.vault import SKIP_DIRS, _walk_md, body_fingerprint, iter_md, split_frontmatter

PAGE = (
    "---\ntitle: T\ncategory: concepts\ntags: [a]\nsources: []\n"
    "created: 2026-01-01\nupdated: 2026-01-01\nsummary: s\n---\n\nbody\n"
)


def _write(vault: Path, rel: str, text: str = PAGE) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def test_split_frontmatter_handles_crlf() -> None:
    assert split_frontmatter(PAGE.replace("\n", "\r\n"))[0].startswith("title: T")
    assert split_frontmatter("no frontmatter") == ("", "no frontmatter")


def test_body_fingerprint_ignores_frontmatter_nested_metadata_and_whitespace() -> None:
    first = "---\ntitle: First\nupdated: 2026-01-01\n---\n# Shared\n\nA   body.\n"
    second = (
        "---\r\ntitle: Second\r\ntags: [other]\r\n---\r\n"
        "---\r\ntitle: Nested metadata\r\n---\r\n"
        "# Shared\r\nA body.\r\n"
    )

    assert body_fingerprint(first) == body_fingerprint(second) == "# Shared A body."


def test_every_walker_honors_okignore_and_hidden_dirs(tmp_path: Path) -> None:
    _write(tmp_path, "concepts/kept.md")
    _write(tmp_path, "_excluded/secret.md")
    _write(tmp_path, ".trash/old.md")
    _write(tmp_path, "venv/lib/readme.md")
    (tmp_path / ".okignore").write_text("_excluded/\n", encoding="utf-8")

    want = ["concepts/kept.md"]
    rel = lambda paths: sorted(p.relative_to(tmp_path).as_posix() for p in paths)  # noqa: E731
    assert rel(iter_pages(tmp_path)) == want
    assert rel(iter_trust_pages(tmp_path)) == want
    assert sorted(p.path for p in load_pages(tmp_path)) == want
    assert sorted(p.path for p in scan_pages(tmp_path)) == want
    assert lint_vault(tmp_path)["stats"]["pages"] == 1


def _symlink_dir(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")


def test_every_walker_follows_symlinked_dirs(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _write(vault, "concepts/local.md")
    _write(tmp_path / "elsewhere", "notes/linked.md")
    _symlink_dir(vault / "projects" / "mounted", tmp_path / "elsewhere")

    want = ["concepts/local.md", "projects/mounted/notes/linked.md"]
    rel = lambda paths: sorted(p.relative_to(vault).as_posix() for p in paths)  # noqa: E731
    assert rel(iter_pages(vault)) == want
    assert rel(iter_trust_pages(vault)) == want
    assert sorted(p.path for p in load_pages(vault)) == want
    assert sorted(p.path for p in scan_pages(vault)) == want
    assert lint_vault(vault)["stats"]["pages"] == 2


def test_symlink_loop_is_walked_once(tmp_path: Path) -> None:
    _write(tmp_path, "concepts/page.md")
    _symlink_dir(tmp_path / "concepts" / "loop", tmp_path / "concepts")

    assert [p.relative_to(tmp_path).as_posix() for p in iter_md(tmp_path)] == [
        "concepts/page.md"
    ]


def test_iter_md_prunes_skipped_dirs_before_walking_into_them(tmp_path: Path) -> None:
    """`iter_md` must not enter a skipped directory, not just filter its files.

    Filtering after the walk is semantically identical and was the old
    behaviour — but it cost one `relative_to` per file per filter, three
    filters per file, on every page in the vault, on every `query`. A vault
    with 240 notes under `_raw/` paid ~120 ms per call for files it was about
    to throw away. This pins the pruning itself: the walk yields nothing from
    a skipped directory even when a nested page would otherwise survive.
    """
    _write(tmp_path, "concepts/page.md")
    _write(tmp_path, "_raw/note.md")
    _write(tmp_path, "_raw/nested/deeper.md")
    _write(tmp_path, ".hidden/secret.md")
    _write(tmp_path, "concepts/.hidden/nested.md")

    walked = [p.relative_to(tmp_path).as_posix() for p in _walk_md(tmp_path, lambda name: name in SKIP_DIRS or name.startswith("."))]
    assert walked == ["concepts/page.md"]

    # And `iter_md` must actually pass a pruner, or the saving is gone while
    # every result-set test above still passes.
    seen: list = []
    real_walk = vault_mod._walk_md

    def spy(root, prune=None):
        seen.append(prune)
        return real_walk(root, prune)

    vault_mod._walk_md = spy
    try:
        assert [p.relative_to(tmp_path).as_posix() for p in iter_md(tmp_path)] == ["concepts/page.md"]
    finally:
        vault_mod._walk_md = real_walk
    assert seen and seen[0] is not None, "iter_md walked without pruning"
    assert seen[0]("_raw") and seen[0](".hidden") and not seen[0]("concepts")


def test_walk_md_without_prune_still_descends_everywhere(tmp_path: Path) -> None:
    """`memory`'s timezone scan calls `_walk_md` directly and filters itself."""
    _write(tmp_path, "_raw/note.md")
    _write(tmp_path, ".hidden/secret.md")
    assert sorted(p.relative_to(tmp_path).as_posix() for p in _walk_md(tmp_path)) == [
        ".hidden/secret.md", "_raw/note.md"
    ]
