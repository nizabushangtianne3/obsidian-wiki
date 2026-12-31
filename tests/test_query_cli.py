"""Tests for the high-level query CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _page(vault: Path, name: str, *, title: str, summary: str, links: list[str] | None = None) -> None:
    path = vault / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"title: {title}",
        "category: concepts",
        "tags: [test]",
        "sources: [manual]",
        "created: 2026-07-01",
        "updated: 2026-07-01",
        f"summary: {summary}",
        "---",
        f"# {title}",
    ]
    for link in links or []:
        lines.append(f"[[{link}]]")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _private_page(vault: Path, name: str, *, title: str, summary: str, tag: str) -> None:
    path = vault / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"title: {title}\n"
        "category: concepts\n"
        f"tags: [{tag}]\n"
        "sources: [manual]\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-01\n"
        f"summary: {summary}\n"
        "---\n"
        f"# {title}\n",
        encoding="utf-8",
    )


def _run(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    # Run in the fake HOME: a developer's own `.env` at the repo root would win.
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=home,
    )


def test_query_cli_uses_configured_vault(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "transformer", title="Transformer Architecture", summary="Self-attention model.")
    _page(vault, "attention", title="Attention Mechanism", summary="Weighted lookup.", links=["transformer"])

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    proc = _run(home, "query", "transformer", "--json")

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert any(item["page"] == "transformer.md" for item in data["candidates"])


def test_query_cli_requires_vault_when_unconfigured(tmp_path: Path) -> None:
    home = tmp_path / "home"

    proc = _run(home, "query", "anything", "--json")

    assert proc.returncode == 1
    assert "vault not configured" in proc.stderr


def test_query_cli_searches_raw_notes_by_default_and_can_skip_them(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/canonical", title="Transformer Architecture",
          summary="Self-attention model.")
    raw = vault / "_raw" / "notes.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("---\ntitle: Transformer notes\n---\n# Transformer notes\n"
                   "Transformer architecture experiments.\n", encoding="utf-8")

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    by_default = json.loads(_run(home, "query", "transformer architecture", "--json").stdout)
    pages = [c["page"] for c in by_default["candidates"]]
    assert "_raw/notes.md" in pages

    raw_hit_default = next(c for c in by_default["candidates"] if c["page"] == "_raw/notes.md")
    assert raw_hit_default["raw"] is True

    skipped = json.loads(_run(home, "query", "transformer architecture", "--json", "--skip-raw").stdout)
    pages_skipped = [c["page"] for c in skipped["candidates"]]
    assert "_raw/notes.md" not in pages_skipped

    with_raw = json.loads(_run(home, "query", "transformer architecture", "--json").stdout)
    raw_pages = [c["page"] for c in with_raw["candidates"]]
    assert "_raw/notes.md" in raw_pages
    raw_hit = next(c for c in with_raw["candidates"] if c["page"] == "_raw/notes.md")
    assert raw_hit["raw"] is True


def test_query_cli_public_only_excludes_internal_and_pii(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "public", title="Transformer Architecture", summary="Self-attention model.")
    _private_page(vault, "internal", title="Internal launch", summary="Internal launch plan.",
                  tag="visibility/internal")
    _private_page(vault, "pii", title="Customer record", summary="Customer record details.",
                  tag="visibility/pii")

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    by_default = json.loads(_run(home, "query", "launch customer transformer", "--json").stdout)
    assert {c["page"] for c in by_default["candidates"]} >= {
        "public.md", "internal.md", "pii.md"
    }

    public = json.loads(_run(home, "query", "launch customer transformer", "--json", "--public-only").stdout)
    pages = {c["page"] for c in public["candidates"]}
    assert "public.md" in pages
    assert "internal.md" not in pages
    assert "pii.md" not in pages
    assert public["scope"]["public_only"] is True


def test_recall_cli_searches_raw_notes_by_default_and_can_skip_them(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/canonical", title="Transformer Architecture",
          summary="Self-attention model.")
    raw = vault / "_raw" / "notes.md"
    raw.parent.mkdir(parents=True)
    raw.write_text("---\ntitle: Transformer notes\n---\n# Transformer notes\n"
                   "Transformer architecture experiments.\n", encoding="utf-8")

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    by_default = _run(home, "recall", "transformer architecture")
    assert by_default.returncode == 0
    assert "[[_raw/notes]]" in by_default.stdout
    assert "[[concepts/canonical]]" in by_default.stdout

    skipped = _run(home, "recall", "transformer architecture", "--skip-raw")
    assert skipped.returncode == 0
    assert "[[_raw/notes]]" not in skipped.stdout
    assert "[[concepts/canonical]]" in skipped.stdout


def test_recall_cli_public_only_excludes_internal_notes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/canonical", title="Transformer Architecture",
          summary="Self-attention model.")
    _private_page(vault, "concepts/internal", title="Internal launch", summary="Internal launch plan.",
                  tag="visibility/internal")

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    by_default = _run(home, "recall", "internal launch")
    assert by_default.returncode == 0
    assert "[[concepts/internal]]" in by_default.stdout

    public = _run(home, "recall", "internal launch", "--public-only")
    assert public.returncode == 0
    assert "[[concepts/internal]]" not in public.stdout
