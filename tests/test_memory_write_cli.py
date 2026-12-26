"""`obsidian-wiki memory write` — the CLI door onto the MCP `memory_write` path.

The MCP server is the one entry that can be absent: Codex 0.147+ drops an
optional server still starting after a shared 1 s grace, and this server needs
~1.1 s, so a session can lose every `memory_write` to `Transport closed` while
the Stop hook still instructs the agent to save its findings. Until now the only
way back was a hand-written `python -c` against `server.write_page`.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def run_cli(vault: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(vault.parent / "home")
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        input=stdin, capture_output=True, text=True, encoding="utf-8",
        env=env, cwd=env["HOME"], timeout=60,
    )


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    proc = run_cli(vault, "setup", "--vault-only", "--vault", str(vault))
    assert proc.returncode == 0, proc.stderr
    return vault


def test_write_builds_the_same_frontmatter_the_mcp_tool_does(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    proc = run_cli(
        vault, "memory", "write", "--vault", str(vault),
        "--title", "Grace is shared", "--category", "concepts",
        "--content", "-", "--tag", "mcp", "--tag", "startup",
        "--from", "conversation:t", "--summary", "one deadline for every optional server",
        stdin="## Finding\n\nThe grace is shared, not per server.\n",
    )

    assert proc.returncode == 0, proc.stderr
    assert "wrote concepts/" in proc.stdout
    assert "index: rebuilt" in proc.stdout
    page = (vault / "concepts" / "grace-is-shared.md").read_text(encoding="utf-8")
    for field in (
        "title: >-\n  Grace is shared",
        "category: concepts",
        "tags: [mcp, startup]",
        "sources: [conversation:t]",
        "summary: >-\n  one deadline for every optional server",
        "## Finding",
    ):
        assert field in page, page


def test_write_makes_the_page_searchable_without_a_second_command(tmp_path: Path) -> None:
    """A page that `query` cannot see is a page that was never saved — the
    capture instruction is satisfied and the finding is gone."""
    vault = _vault(tmp_path)
    proc = run_cli(vault, "memory", "write", "--vault", str(vault),
                   "--title", "Shared deadline finding", "--category", "concepts", "--content", "body")
    assert proc.returncode == 0, proc.stderr

    found = run_cli(vault, "query", "Shared deadline finding", "--vault", str(vault))

    assert "concepts/shared-deadline-finding.md" in found.stdout, found.stdout


def test_write_at_path_keeps_a_complete_document_intact(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    document = (
        "---\ntitle: Hand-written frontmatter\ncategory: skills\ntags: [a]\n"
        "created: 2026-01-01\n---\n\n# Hand-written frontmatter\n\nBody.\n"
    )

    proc = run_cli(vault, "memory", "write", "--vault", str(vault),
                   "--title", "Hand-written frontmatter", "--category", "skills",
                   "--at", "skills/hand-written.md", "--content", "-", stdin=document)

    assert proc.returncode == 0, proc.stderr
    page = (vault / "skills" / "hand-written.md").read_text(encoding="utf-8")
    assert page.startswith("---\ntitle: Hand-written frontmatter")
    assert "created: 2026-01-01" in page  # the document's own stamps survive


def test_no_overwrite_refuses_an_existing_page(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    first = run_cli(vault, "memory", "write", "--vault", str(vault),
                    "--title", "Once", "--category", "concepts", "--content", "first")
    assert first.returncode == 0, first.stderr

    second = run_cli(vault, "memory", "write", "--vault", str(vault),
                     "--title", "Once", "--category", "concepts", "--content", "second",
                     "--no-overwrite")

    assert second.returncode == 1
    assert "already exists" in second.stderr
    assert "first" in (vault / "concepts" / "once.md").read_text(encoding="utf-8")


def test_upsert_keeps_omitted_tags_and_sources(tmp_path: Path) -> None:
    """Same contract as the tool: omit `--tag` on an update and the page keeps
    the tags it had. Passing the flag with no value is not possible on the CLI,
    so "replace with empty" is reached by `--tag ""`."""
    vault = _vault(tmp_path)
    run_cli(vault, "memory", "write", "--vault", str(vault), "--title", "Keep me",
            "--category", "concepts", "--content", "v1", "--tag", "durable", "--from", "src:a")
    run_cli(vault, "memory", "write", "--vault", str(vault), "--title", "Keep me",
            "--category", "concepts", "--content", "v2")

    page = (vault / "concepts" / "keep-me.md").read_text(encoding="utf-8")
    assert "tags: [durable]" in page
    assert "sources: [src:a]" in page
    assert "v2" in page and "v1" not in page


def test_no_sync_leaves_index_stale_and_says_so(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    proc = run_cli(vault, "memory", "write", "--vault", str(vault),
                   "--title", "Not indexed", "--category", "concepts", "--content", "x", "--no-sync")

    assert proc.returncode == 0, proc.stderr
    assert "NOT rebuilt" in proc.stdout
    assert "memory sync" in proc.stdout
    assert "not-indexed" not in (vault / "index.md").read_text(encoding="utf-8")


def test_write_json_emits_the_tool_result_shape(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    proc = run_cli(vault, "memory", "write", "--vault", str(vault), "--json",
                   "--title", "Json shape", "--category", "concepts", "--content", "x")

    assert proc.returncode == 0, proc.stderr
    import json

    payload = json.loads(proc.stdout)
    assert payload["path"] == "concepts/json-shape.md"
    assert {"created", "updated", "warnings"} <= set(payload)


def test_write_refuses_when_page_writer_is_bound_to_another_vault(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    """In-process: `page_writer.VAULT` is bound at first import.

    Every other test here runs the CLI in a subprocess, so the module is
    imported fresh each time and `--vault` always wins. A long-lived host that
    calls `cli.main()` twice for two vaults — or any test that imports
    `page_writer` first — would have every write land in the *first* vault
    while reporting success for the second. The CLI must refuse, not misplace.
    """
    from obsidian_wiki import cli, page_writer

    bound = tmp_path / "bound"
    second = tmp_path / "second"
    for vault in (bound, second):
        (vault / "concepts").mkdir(parents=True)
    monkeypatch.setattr(page_writer, "VAULT", bound)

    rc = cli.main(["memory", "write", "--vault", str(second),
                   "--title", "Misplaced", "--category", "concepts", "--content", "x"])

    assert rc == 1
    err = capsys.readouterr().err
    assert "refused" in err and str(bound) in err
    assert not (bound / "concepts" / "misplaced.md").exists()
    assert not (second / "concepts" / "misplaced.md").exists()


def test_two_titles_that_shorten_to_one_name_keep_their_own_page(tmp_path: Path) -> None:
    """`C++` and `C#` both slug to `c`; the CLI writer must give the second
    title its own digest-named page, like the client and server do."""
    vault = _vault(tmp_path)
    first = run_cli(vault, "memory", "write", "--vault", str(vault),
                    "--title", "C++", "--category", "concepts", "--content", "body one")
    second = run_cli(vault, "memory", "write", "--vault", str(vault),
                     "--title", "C#", "--category", "concepts", "--content", "body two")
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert "wrote concepts/c.md" in first.stdout, first.stdout
    wrote = second.stdout.split("wrote ")[1].split()[0]
    assert wrote.startswith("concepts/c-") and wrote != "concepts/c.md", second.stdout
    assert (vault / "concepts" / "c.md").read_text(encoding="utf-8").endswith("body one\n")
    assert (vault / wrote).read_text(encoding="utf-8").endswith("body two\n")