"""`memory raw`: what is actually still unpromoted under `_raw/`.

`wiki-digest` used to count every file under `_raw/` as "unstaged". On the real
vault that reported 153 when 104 of them were already cited by a distilled page,
and sent the agent off to re-ingest pages that were done. These tests pin the
three-way split: covered (a distilled page cites it), linked (only the raw note
points out), orphan (no relation either way).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from obsidian_wiki.raw_status import raw_status


def _raw(vault: Path, name: str, body: str = "Rough notes.", *, links: list[str] | None = None) -> Path:
    path = vault / "_raw" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f"---\ntitle: {path.stem}\ncategory: _raw\nsummary: {path.stem} summary.\n---\n"
    body_lines = [body] + [f"[[{target}]]" for target in links or []]
    path.write_text(front + "\n".join(body_lines) + "\n", encoding="utf-8")
    return path


def _page(vault: Path, rel: str, body: str) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {path.stem}\ncategory: {path.parent.name}\ntags: [t]\nsources: [manual]\n"
        f"created: 2026-12-01\nupdated: 2026-12-01\nsummary: {path.stem}.\n---\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def test_raw_status_splits_notes_by_relation_to_distilled_pages(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _raw(vault, "cited-by-link.md")
    _raw(vault, "cited-by-path.md")
    _raw(vault, "cited-by-stem.md")
    _raw(vault, "points-out.md", links=["concepts/target"])
    _raw(vault, "alone.md")
    _page(vault, "concepts/a.md", "See [[cited-by-link]] for detail.")
    _page(vault, "concepts/b.md", "Evidence in `_raw/cited-by-path.md`.")
    _page(vault, "concepts/c.md", "Rough note cited-by-stem has the numbers.")
    _page(vault, "concepts/target.md", "Target.")

    report = raw_status(vault)

    assert report["counts"] == {"raw": 5, "covered": 3, "linked": 1, "orphan": 1}
    assert [n["path"] for n in report["covered"]] == [
        "_raw/cited-by-link.md", "_raw/cited-by-path.md", "_raw/cited-by-stem.md",
    ]
    assert report["covered"][0]["cited_by"] == ["concepts/a.md"]
    assert report["linked"] == [{"path": "_raw/points-out.md", "targets": ["concepts/target"]}]
    assert report["orphan"] == ["_raw/alone.md"]


def test_raw_status_ignores_archived_raw_and_empty_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    assert raw_status(vault)["counts"] == {"raw": 0, "covered": 0, "linked": 0, "orphan": 0}
    archived = vault / "_raw" / "_archived" / "old.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("---\ntitle: old\n---\n", encoding="utf-8")
    assert raw_status(vault)["counts"]["raw"] == 0, "_raw/_archived is citation storage, not backlog"


def test_raw_status_stem_match_requires_a_word_boundary(tmp_path: Path) -> None:
    """A short stem matches only as a whole path or link; a longer one needs word boundaries.

    `tip` (under MIN_STEM_LENGTH) must not be cited by "multiple tips"; `gateway`
    (long enough for a prose match) must not be cited by "gateways".
    """
    vault = tmp_path / "vault"
    _raw(vault, "tip.md")
    _raw(vault, "gateway.md")
    _page(vault, "concepts/x.md", "multiple tips here")
    _page(vault, "concepts/y.md", "Several gateways sit behind the balancer.")

    report = raw_status(vault)

    assert report["orphan"] == ["_raw/gateway.md", "_raw/tip.md"]
    assert report["counts"]["covered"] == 0


def test_raw_status_a_stem_inside_code_is_not_a_citation(tmp_path: Path) -> None:
    """A fenced block that happens to contain the stem is not a page citing its evidence."""
    vault = tmp_path / "vault"
    _raw(vault, "retry-on-class.md")
    _page(vault, "concepts/x.md", "```yaml\nnote: retry-on-class\n```")
    _page(vault, "concepts/y.md", "The `retry-on-class` config name appears in inline code too.")

    report = raw_status(vault)

    assert report["orphan"] == ["_raw/retry-on-class.md"]


def test_raw_status_a_distilled_page_linking_back_counts_as_covered(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _raw(vault, "both.md", links=["concepts/y"])
    _page(vault, "concepts/y.md", "Back to [[both]].")

    report = raw_status(vault)

    assert report["counts"]["covered"] == 1 and report["counts"]["linked"] == 0


def test_memory_raw_cli_reports_the_split(tmp_path: Path) -> None:
    """The agent-facing door: default text lists the backlog, --json the whole split."""
    vault = tmp_path / "vault"
    _raw(vault, "done.md")
    _raw(vault, "todo-one.md")
    _raw(vault, "todo-two.md")
    _page(vault, "concepts/p.md", "Cites [[done]].")

    text = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "memory", "raw", "--vault", str(vault)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout
    payload = json.loads(subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "memory", "raw", "--vault", str(vault), "--json"],
        capture_output=True, text=True, encoding="utf-8", check=True,
    ).stdout)

    assert "covered:  1" in text and "orphan:   2" in text
    assert "_raw/todo-one.md" in text and "_raw/todo-two.md" in text and "_raw/done.md" not in text
    assert payload["counts"] == {"raw": 3, "covered": 1, "linked": 0, "orphan": 2}
    assert payload["orphan"] == ["_raw/todo-one.md", "_raw/todo-two.md"]
