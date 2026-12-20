"""Tests for scripts/backfill_raw_project.py.

`memory raw` groups the backlog by the `project:` a note declares. A note
written without that field lands in "(no project)" however obvious its project
is, so the grouping silently stops being useful. These tests pin what the
script may infer, what it must leave alone, and that it does not rewrite the
file's line endings while doing so.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backfill_raw_project.py"


def _load():
    spec = importlib.util.spec_from_file_location("backfill_raw_project", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _vault(tmp_path: Path) -> Path:
    (tmp_path / "projects").mkdir(parents=True)
    (tmp_path / "_raw").mkdir()
    return tmp_path


def _project_page(vault: Path, name: str) -> None:
    (vault / "projects" / f"{name}.md").write_text(
        f"---\ntitle: {name}\n---\n{name}\n", encoding="utf-8"
    )


def _note(vault: Path, name: str, *, project: str = "", first_tag: str = "") -> Path:
    path = vault / "_raw" / f"{name}.md"
    front = "---\ntitle: t\ncategory: _raw\n"
    if first_tag:
        front += f"tags: [{first_tag}]\n"
    front += "summary: s.\n"
    if project:
        front += f"project: {project}\n"
    path.write_text(front + "---\n\nbody\n", encoding="utf-8")
    return path


class TestBackfillRawProject:
    def test_infers_from_filename_and_from_first_tag(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        _project_page(vault, "smart-retry")
        by_name = _note(vault, "smart-retry-round-40")
        by_tag = _note(vault, "round-40", first_tag="smart-retry")

        changed = _load().backfill(vault, write=True)

        assert dict(changed) == {
            "_raw/smart-retry-round-40.md": "smart-retry",
            "_raw/round-40.md": "smart-retry",
        }
        assert "project: smart-retry" in by_name.read_text(encoding="utf-8")
        assert "project: smart-retry" in by_tag.read_text(encoding="utf-8")

    def test_leaves_a_note_alone_when_no_project_page_matches(self, tmp_path: Path) -> None:
        """A wrong `project:` is worse than a missing one: it files the note
        under someone else's backlog. So no page, no inference."""
        vault = _vault(tmp_path)
        note = _note(vault, "smart-retry-round-40")  # no projects/smart-retry.md

        assert _load().backfill(vault, write=True) == []
        assert "project:" not in note.read_text(encoding="utf-8")

    def test_does_not_overwrite_an_existing_project(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        _project_page(vault, "smart-retry")
        _project_page(vault, "other")
        note = _note(vault, "smart-retry-round-40", project="other")

        assert _load().backfill(vault, write=True) == []
        assert "project: other" in note.read_text(encoding="utf-8")
        assert "project: smart-retry" not in note.read_text(encoding="utf-8")

    @pytest.mark.parametrize("eol", ["\r\n", "\n"], ids=["crlf", "lf"])
    def test_preserves_the_files_line_endings(self, tmp_path: Path, eol: str) -> None:
        vault = _vault(tmp_path)
        _project_page(vault, "smart-retry")
        path = vault / "_raw" / "smart-retry-round-40.md"
        path.write_bytes(
            f"---{eol}title: t{eol}category: _raw{eol}summary: s.{eol}---{eol}{eol}body{eol}".encode("utf-8")
        )
        before = path.read_bytes()
        crlf_before, lf_before = before.count(b"\r\n"), before.count(b"\n") - before.count(b"\r\n")

        _load().backfill(vault, write=True)

        after = path.read_bytes()
        crlf_after, lf_after = after.count(b"\r\n"), after.count(b"\n") - after.count(b"\r\n")
        assert b"project: smart-retry" in after
        if eol == "\r\n":
            assert (crlf_after, lf_after) == (crlf_before + 1, lf_before)
        else:
            assert (crlf_after, lf_after) == (crlf_before, lf_before + 1)

    def test_is_idempotent(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        _project_page(vault, "smart-retry")
        _note(vault, "smart-retry-round-40")
        module = _load()

        assert len(module.backfill(vault, write=True)) == 1
        assert module.backfill(vault, write=True) == []

    def test_dry_run_changes_nothing(self, tmp_path: Path) -> None:
        vault = _vault(tmp_path)
        _project_page(vault, "smart-retry")
        note = _note(vault, "smart-retry-round-40")
        before = note.read_bytes()

        assert len(_load().backfill(vault)) == 1
        assert note.read_bytes() == before

