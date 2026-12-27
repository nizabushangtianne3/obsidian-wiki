"""Tests for vault linting."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from obsidian_wiki.lint import _parse_page, lint_vault
from obsidian_wiki.trust import build_trust_ledger, write_trust_ledger


def _page(
    vault: Path,
    relpath: str,
    *,
    title: str | None = None,
    summary: str | None = "Short summary.",
    tags: str = "[test]",
    sources: str = "[manual]",
    created: str = "2026-07-01",
    updated: str = "2026-07-01",
    links: list[str] | None = None,
    include_frontmatter: bool = True,
    include_trust_fields: bool = True,
    snapshots: str | None = None,
) -> Path:
    path = vault / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if include_frontmatter:
        lines.extend(
            [
                "---",
                f"title: {title or path.stem}",
                "category: concepts",
                f"tags: {tags}",
                f"sources: {sources}",
                f"created: {created}",
                f"updated: {updated}",
            ]
        )
        if include_trust_fields:
            lines.extend(["base_confidence: 0.80", "lifecycle: reviewed"])
        if summary is not None:
            lines.append(f"summary: {summary}")
        if snapshots is not None:
            lines.append(f"snapshots: {snapshots}")
        lines.append("---")
    lines.append(f"# {title or path.stem}")
    for link in links or []:
        lines.append(f"[[{link}]]")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _run(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    # Run from the fake HOME, not the repo: config resolution walks up from cwd
    # looking for a `.env`, and a developer's own .env at the repo root would
    # otherwise override the fixture config and point at their real vault.
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=home,
    )


def _run_at(home: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(Path(__file__).parents[1])
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=cwd,
    )


def test_lint_vault_passes_clean_graph(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "index.md", links=["alpha"])
    _page(vault, "log.md", links=["alpha"])
    _page(vault, "hot.md", links=["alpha"])
    _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)

    report = lint_vault(vault)

    assert report["status"] == "pass"
    assert report["findings"]["broken_links"] == []
    assert report["findings"]["missing_frontmatter"] == []


def _clean_pair(vault: Path, *, alpha_snapshots: str | None = None) -> None:
    """Write a two-page graph and trust ledger from the **final** page bytes.

    Never rewrite a page after `write_trust_ledger`: that marks reviewed
    pages stale (`confidence_review_stale`) and pollutes `status`.
    """
    _page(
        vault,
        "concepts/alpha.md",
        links=["beta"],
        snapshots=alpha_snapshots,
    )
    _page(vault, "concepts/beta.md", links=["alpha"])
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)


def _write_archive_and_manifest(vault: Path, page: str = "concepts/alpha.md") -> None:
    archived = vault / "_raw" / "_archived" / "a.md"
    archived.parent.mkdir(parents=True, exist_ok=True)
    archived.write_text("# clip\n", encoding="utf-8")
    (vault / ".manifest.json").write_text(
        json.dumps(
            {
                "sources": {
                    "_raw/_archived/a.md": {"pages_produced": [page]},
                }
            }
        ),
        encoding="utf-8",
    )


def test_snapshot_mismatch_warns_when_field_missing(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault)
    _write_archive_and_manifest(vault)

    report = lint_vault(vault)

    assert report["status"] == "warn"
    assert report["findings"]["snapshot_mismatch"] == [
        {
            "page": "concepts/alpha.md",
            "expected": ["_raw/_archived/a.md"],
            "actual": [],
        }
    ]
    assert "sources: [manual]" in (vault / "concepts" / "alpha.md").read_text(
        encoding="utf-8"
    )


def _write_ignored_archive(vault: Path) -> None:
    """`_write_archive_and_manifest`, plus a second archive `.okignore` covers."""
    _write_archive_and_manifest(vault)
    hidden = vault / "_raw" / "_archived" / "private" / "hidden.md"
    hidden.parent.mkdir(parents=True, exist_ok=True)
    hidden.write_text("# clip\n", encoding="utf-8")
    manifest = json.loads((vault / ".manifest.json").read_text(encoding="utf-8"))
    manifest["sources"]["_raw/_archived/private/hidden.md"] = {"pages_produced": ["concepts/alpha.md"]}
    (vault / ".manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (vault / ".okignore").write_text("_raw/_archived/private\n", encoding="utf-8")


def test_snapshot_mismatch_does_not_name_an_ignored_archive(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault)
    _write_ignored_archive(vault)

    rows = lint_vault(vault)["findings"]["snapshot_mismatch"]

    assert [row["expected"] for row in rows] == [["_raw/_archived/a.md"]]


def test_a_page_citing_an_ignored_archive_is_not_a_mismatch(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault, alpha_snapshots="[_raw/_archived/a.md, _raw/_archived/private/hidden.md]")
    _write_ignored_archive(vault)

    assert lint_vault(vault)["findings"]["snapshot_mismatch"] == []


def test_snapshot_mismatch_empty_when_field_matches(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault, alpha_snapshots="[_raw/_archived/a.md]")
    _write_archive_and_manifest(vault)

    report = lint_vault(vault)

    assert report["findings"]["snapshot_mismatch"] == []
    assert report["status"] == "pass"


def test_snapshot_mismatch_when_field_disagrees(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault, alpha_snapshots="[_raw/_archived/wrong.md]")
    _write_archive_and_manifest(vault)

    report = lint_vault(vault)

    assert report["findings"]["snapshot_mismatch"] == [
        {
            "page": "concepts/alpha.md",
            "expected": ["_raw/_archived/a.md"],
            "actual": ["_raw/_archived/wrong.md"],
        }
    ]


def test_snapshot_mismatch_absent_when_invert_empty(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault)

    report = lint_vault(vault)

    assert report["findings"]["snapshot_mismatch"] == []


def test_lint_vault_honors_okignore(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    _page(vault, "_chatwithgpt/export.md", include_frontmatter=False, links=["ghost"])
    _page(vault, "notes/old/stale.md", include_frontmatter=False)
    _page(vault, "notes/keep.md", title="Keep", links=["alpha"])
    (vault / ".okignore").write_text("# inboxes\n_chatwithgpt/\n/notes/old\n", encoding="utf-8")

    report = lint_vault(vault)
    flagged = json.dumps(report["findings"])

    assert "_chatwithgpt" not in flagged
    assert "notes/old" not in flagged
    assert report["findings"]["broken_links"] == []


def test_lint_vault_fails_on_broken_links_and_missing_frontmatter(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["ghost"])
    _page(vault, "concepts/beta.md", include_frontmatter=False)

    report = lint_vault(vault)

    assert report["status"] == "fail"
    assert report["findings"]["broken_links"] == [{"page": "concepts/alpha.md", "target": "ghost"}]
    assert any(item["page"] == "concepts/beta.md" for item in report["findings"]["missing_frontmatter"])


def test_missing_frontmatter_names_the_absent_keys_in_schema_order() -> None:
    """The write tools read the same rule to warn at write time, so a folded
    title counts as present and the keys come out in the schema's order."""
    from obsidian_wiki.lint import missing_frontmatter_fields

    assert missing_frontmatter_fields("") == ["title", "category", "tags", "sources", "created", "updated"]
    assert missing_frontmatter_fields("updated: 2026-12-27\ntitle: >-\n  Hook health\n  records\nsummary: s\n") == [
        "category", "tags", "sources", "created",
    ]


def test_lint_reports_a_second_frontmatter_block_and_fails(tmp_path: Path) -> None:
    """Two frontmatter blocks means every field in the second one is invisible.

    A writer that prepends a generated header instead of replacing the existing
    one leaves the real `tier`, `lifecycle`, `related` and `provenance` behind a
    shell. Every reader takes the first block only, so search, context packs and
    this lint itself never see those fields — which is why it reported nothing
    wrong on 13 real pages. The finding carries the hidden block's line and keys
    so the fix is a merge, not a guess.
    """
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/stacked.md", tags="[test]")
    # The shell is complete on its own (every REQUIRED_FRONTMATTER key), so the
    # only thing wrong with this page is the block hidden behind it.
    shell = (
        "---\ntitle: Stacked\ncategory: concepts\ntags: []\nsources: [manual]\nsummary: Shell.\n"
        "created: 2026-07-01\nupdated: 2026-07-02\n---\n\n"
    )
    page.write_text(shell + page.read_text(encoding="utf-8"), encoding="utf-8")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "fail"
    assert report["findings"]["nested_frontmatter"] == [
        {
            "page": "concepts/stacked.md",
            "line": 11,  # 9 shell lines, the blank line after them, then the hidden block's `---`
            "hidden": ["base_confidence", "category", "created", "lifecycle", "sources", "summary", "tags", "title", "updated"],
        }
    ]
    failing = {name for name, count in report["stats"]["findings"].items() if count and name in (
        "broken_links", "missing_frontmatter", "nested_frontmatter", "trust_metadata_errors", "temporal_errors",
    )}
    assert failing == {"nested_frontmatter"}, "the hidden block alone must be what fails the vault"


def test_lint_does_not_mistake_rules_or_code_for_a_second_block(tmp_path: Path) -> None:
    """A page with no frontmatter may start with a `---` rule; code may hold `---`."""
    vault = tmp_path / "vault"
    rule_only = vault / "concepts/rule-only.md"
    rule_only.parent.mkdir(parents=True, exist_ok=True)
    rule_only.write_text(
        "---\nnot a closed block, so this is not frontmatter\n\n# Rule only\n\nBody.\n\n---\n\nMore.\n",
        encoding="utf-8",
    )
    rule_first = vault / "concepts/rule.md"
    rule_first.parent.mkdir(parents=True, exist_ok=True)
    rule_first.write_text(
        "---\ntitle: Rule\ncategory: concepts\ntags: [test]\nsources: [manual]\n"
        "created: 2026-07-01\nupdated: 2026-07-01\nbase_confidence: 0.8\nlifecycle: reviewed\nsummary: Rule.\n"
        "---\n\nIntro.\n\n---\n\nMore.\n",
        encoding="utf-8",
    )
    code_block = vault / "concepts/code.md"
    code_block.write_text(
        "---\ntitle: Code\ncategory: concepts\ntags: [test]\nsources: [manual]\n"
        "created: 2026-07-01\nupdated: 2026-07-01\nbase_confidence: 0.8\nlifecycle: reviewed\nsummary: Code.\n"
        "---\n\n```yaml\n---\ntitle: inner\n---\n```\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["nested_frontmatter"] == []
    assert any(item["page"] == "concepts/rule-only.md" for item in report["findings"]["missing_frontmatter"]), \
        "the rule-only page is reported for what it is: no frontmatter"


def test_lint_reports_a_serialized_page_hidden_in_the_body_and_fails(tmp_path: Path) -> None:
    """A page whose second frontmatter block carries literal `\\n` is invisible
    to the nested-block check.

    Three real pages were written by an agent that pasted a tool call's
    arguments into `content`: a complete shell header, then the real page as a
    JSON string whose every newline was the two characters `\\` and `n`. The
    nested check needs a real newline after `---`, so it matched nothing; the
    only trace was `unsearchable_raw_notes`, which says "summary is empty", not
    "this page is corrupt". Report the shape and the reason.
    """
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/buried.md", tags="[test]")
    shell = (
        "---\ntitle: Buried\ncategory: concepts\ntags: []\nsources: []\nsummary:\n"
        "created: 2026-12-20\nupdated: 2026-12-20\n---\n\n"
    )
    page.write_text(
        shell + '---\\ntitle: Buried\\ncategory: concepts\\n---\\n\\nReal body.\\n',
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "fail"
    assert report["findings"]["nested_frontmatter"] == [], \
        "the nested check must stay silent: this block has no real newline to match"
    assert report["findings"]["escaped_frontmatter"] == [
        {"page": "concepts/buried.md", "reason": "escaped frontmatter"}
    ]


def test_lint_reports_a_pasted_tool_call_body_and_fails(tmp_path: Path) -> None:
    """The other two shapes from the same incident: a JSON body, and XML tags."""
    vault = tmp_path / "vault"
    json_page = _page(vault, "concepts/as-json.md", tags="[test]")
    json_page.write_text(
        "---\ntitle: As JSON\ncategory: concepts\ntags: []\nsources: []\nsummary:\n"
        "created: 2026-12-20\nupdated: 2026-12-20\n---\n\n"
        '{"content":"body","path":"concepts/as-json.md","upsert":true}\n',
        encoding="utf-8",
    )
    tagged = _page(vault, "concepts/as-xml.md", tags="[test]")
    tagged.write_text(
        "---\ntitle: As XML\ncategory: concepts\ntags: []\nsources: []\nsummary:\n"
        "created: 2026-12-20\nupdated: 2026-12-20\n---\n\n"
        '"path":"concepts/as-xml.md","summary</arg_key><arg_value>Body.</arg_value>\n',
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["escaped_frontmatter"] == [
        {"page": "concepts/as-json.md", "reason": "serialized tool call"},
        {"page": "concepts/as-xml.md", "reason": "serialized tool call"},
    ]


def test_lint_leaves_prose_that_quotes_the_escape_sequence_alone(tmp_path: Path) -> None:
    """A page that *teaches* `---\\n` (it quotes the frontmatter regex) is prose.

    The guard looks at the start of the body and at the two XML tag names, not
    at every occurrence of the two characters, so a concept page that explains
    the regex in a code span or a fenced block stays clean.
    """
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/regex-lesson.md", tags="[test]")
    page.write_text(
        "---\ntitle: Regex lesson\ncategory: concepts\ntags: [test]\nsources: [manual]\n"
        "created: 2026-12-20\nupdated: 2026-12-20\nbase_confidence: 0.8\nlifecycle: reviewed\n"
        "summary: How to read the frontmatter regex.\n---\n\n"
        "The regex is `---\\n(.*?)\\n---`; `group(1)` is the frontmatter.\n\n"
        "```python\nFM = re.compile(r\"^---\\r?\\n(.*?)\\r?\\n---(?:\\r?\\n|$)\", re.DOTALL)\n```\n",
        encoding="utf-8",
    )
    # The same page also names the two parameter tags, in a code span, because
    # it documents the pasted-tool-call shape. That must stay clean too.
    page.write_text(
        page.read_text(encoding="utf-8")
        + "\nThe tag names are `</arg_key>` and `<arg_value>`.\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["escaped_frontmatter"] == []
    assert report["findings"]["nested_frontmatter"] == []


def test_lint_vault_broken_links_ignores_embeds_and_normalises_md_and_escaped_pipe(
    tmp_path: Path,
) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")
    _page(vault, "concepts/beta.md")
    (vault / "diagram.png").write_text("not a real png\n", encoding="utf-8")
    _page(
        vault,
        "concepts/index.md",
        links=["alpha.md", "diagram.png", "ghost"],
    )
    # A Markdown-table cell escapes a literal pipe, which _WIKILINK_RE's own
    # alternation consumes into the alias group it does not capture.
    index = vault / "concepts" / "index.md"
    index.write_text(index.read_text(encoding="utf-8") + "| [[beta\\|B]] | note |\n", encoding="utf-8")

    report = lint_vault(vault)

    assert report["findings"]["broken_links"] == [{"page": "concepts/index.md", "target": "ghost"}]


def test_lint_vault_keeps_links_to_pages_whose_name_contains_a_dot(tmp_path: Path) -> None:
    """A dot in a page name ("Node.js", "v1.2 notes") is not a file extension —
    dropping those links would report the target as an orphan."""
    vault = tmp_path / "vault"
    for name in ("Node.js", "v1.2 release notes"):
        _page(vault, f"entities/{name}.md")
    _page(vault, "concepts/index.md", links=["Node.js", "v1.2 release notes"])

    report = lint_vault(vault)

    assert report["findings"]["broken_links"] == []
    assert report["findings"]["orphan_pages"] == []
    assert report["stats"]["link_count"] == 2


def test_lint_vault_warns_on_duplicates_missing_summaries_and_orphans(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", title="Same Title", summary=None)
    _page(vault, "references/beta.md", title="Same Title")
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)

    report = lint_vault(vault)

    assert report["status"] == "warn"
    assert report["findings"]["duplicate_titles"]
    assert "concepts/alpha.md" in report["findings"]["missing_summaries"]
    assert "references/beta.md" in report["findings"]["orphan_pages"]


def test_lint_vault_ignores_tool_owned_directories(tmp_path: Path) -> None:
    """A `.venv` (or any dot-dir / dependency tree) inside the vault must not
    enter the findings — one `uv sync` in a project-vault would otherwise
    sweep thousands of dependency READMEs into the CI baseline."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "references/beta.md")
    junk = [
        ".venv/lib/python3.12/site-packages/somepkg/README.md",
        ".trash/draft.md",
        "node_modules/pkg/README.md",
        "venv/readme.md",
        "__pycache__/x.md",
    ]
    for rel in junk:
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# dependency readme\nno frontmatter\n", encoding="utf-8")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "pass"
    assert report["stats"]["pages"] == 2
    assert report["findings"]["missing_frontmatter"] == []
    assert report["findings"]["orphan_pages"] == []
    assert report["findings"]["missing_summaries"] == []


def test_lint_reports_raw_notes_that_search_cannot_see(tmp_path: Path) -> None:
    """`_raw/` is indexed by `query` by default but is not linted as knowledge.

    A raw note with no summary is therefore counted as searchable while no
    metadata query can ever return it. Lint names exactly those, and nothing
    else about `_raw/`: rough notes keep their exemption from the other rules.
    """
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary="Searchable.")
    _page(vault, "_raw/has-summary.md", summary="Raw evidence with a summary.")
    (vault / "_raw").mkdir(exist_ok=True)
    (vault / "_raw" / "no-summary.md").write_text(
        "---\ntitle: Unsearchable raw note\nsummary:\n---\nA detail only this note holds.\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "warn"
    assert report["findings"]["unsearchable_raw_notes"] == ["_raw/no-summary.md"]
    # Still exempt from the knowledge-page rules.
    assert report["findings"]["missing_summaries"] == []
    assert not any(page.startswith("_raw/") for page in report["findings"]["orphan_pages"])


def test_lint_resolves_links_to_raw_notes(tmp_path: Path) -> None:
    """A distilled page citing a `_raw/` note is a link Obsidian resolves.

    Lint shared its link index with the set of pages it lints, and `_raw/` is
    not linted, so every such link was reported broken — seven in a real vault,
    which kept that vault at `fail` for good while nothing in it was wrong.
    A raw note that does not exist is still broken.
    """
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["2026-12-21-evidence"])
    _page(vault, "concepts/beta.md", links=["no-such-raw-note"])
    (vault / "_raw").mkdir(exist_ok=True)
    (vault / "_raw" / "2026-12-21-evidence.md").write_text(
        "---\ntitle: Evidence\nsummary: Raw evidence.\n---\nA detail only this note holds.\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["broken_links"] == [
        {"page": "concepts/beta.md", "target": "no-such-raw-note"}
    ]
    assert report["stats"]["pages"] == 2, "a raw note is a link target, not a linted page"


def test_raw_note_sharing_a_stem_with_a_page_does_not_change_the_pages_id(tmp_path: Path) -> None:
    """Raw targets are resolved through their own index: a `_raw/` note with
    the same stem as a distilled page must not turn that page's id into a
    path, and a link to the stem still counts as incoming for the page."""
    vault = tmp_path / "vault"
    _page(vault, "index.md", links=["holder"])
    _page(vault, "concepts/holder.md", links=["same-name"])
    _page(vault, "concepts/same-name.md")
    (vault / "_raw").mkdir(exist_ok=True)
    (vault / "_raw" / "same-name.md").write_text(
        "---\ntitle: Same name\nsummary: Raw note with the same stem.\n---\nDetail.\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["broken_links"] == []
    assert report["findings"]["orphan_pages"] == []


def test_lint_names_the_findings_that_set_the_status(tmp_path: Path) -> None:
    """The summary lists every finding with a count, so a reader cannot tell
    117 advisory trust rows from the two broken links that failed the vault.
    The report and the text both name the deciding findings."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["missing"], include_trust_fields=False)
    (vault / "_raw").mkdir(exist_ok=True)
    (vault / "_raw" / "no-summary.md").write_text("---\ntitle: T\nsummary:\n---\nBody.\n", encoding="utf-8")

    report = lint_vault(vault, require_trust_ledger=True)

    assert report["status"] == "fail"
    assert report["stats"]["failing"] == ["broken_links"]
    assert "confidence_missing_fields" in report["stats"]["warning"]
    assert "unsearchable_raw_notes" in report["stats"]["warning"]

    home = tmp_path / "home"
    text = _run(home, "lint", str(vault))
    assert "obsidian-wiki lint: fail" in text.stdout
    assert "failing: broken_links (1)" in text.stdout
    assert "warning: " not in text.stdout, "a failed run names the failures, not the noise"

    as_json = json.loads(_run(home, "lint", str(vault), "--json").stdout)
    assert as_json["stats"]["failing"] == ["broken_links"]

    clean = tmp_path / "clean"
    _page(clean, "index.md", links=["alpha"])
    _page(clean, "concepts/alpha.md", links=["beta"])
    _page(clean, "concepts/beta.md", links=["alpha"])
    write_trust_ledger(
        clean / "_meta" / "trust-ledger.json",
        build_trust_ledger(clean, reviewed_at="2026-07-12T17:38:39+07:00"),
        vault=clean,
    )
    passed = _run(tmp_path / "home2", "lint", str(clean))
    assert "obsidian-wiki lint: pass" in passed.stdout
    assert "failing:" not in passed.stdout and "warning:" not in passed.stdout
    assert report["stats"]["pages"] == 1


def test_lint_ignores_the_memory_modules_own_state_files(tmp_path: Path) -> None:
    """`_meta/` is written by `memory todo` / `memory profile`, not by an author.

    `memory.SKIP_DIRS` already excluded it, so the files were written and read
    without ever being treated as pages. Lint used its own list and forgot the
    directory, so a freshly generated todo table was reported as a page with no
    summary and no inbound links — the tool flagging its own output.
    """
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary="Searchable.")
    (vault / "_meta").mkdir(exist_ok=True)
    (vault / "_meta" / "todos.default.md").write_text(
        "---\ntitle: Todo Index\ncategory: _meta\n---\n\n# Todo Index\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["missing_summaries"] == []
    # The one real page is an orphan (nothing links to it), which is correct;
    # the point is that the generated todo table is not reported alongside it.
    assert report["findings"]["orphan_pages"] == ["concepts/alpha.md"]
    assert report["stats"]["pages"] == 1


def test_lint_leaves_bare_raw_dumps_alone(tmp_path: Path) -> None:
    """A `_raw/` file with no frontmatter is a rough capture, not a blind spot:
    only a note whose metadata is otherwise present and lacks a summary looks
    indexed while being invisible to metadata search."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary="Searchable.")
    (vault / "_raw").mkdir()
    (vault / "_raw" / "dump.md").write_text("y" * 5000, encoding="utf-8")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["unsearchable_raw_notes"] == []


def test_lint_passes_when_every_raw_note_has_a_summary(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary="Searchable.")
    _page(vault, "_raw/note.md", summary="Raw evidence.")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["unsearchable_raw_notes"] == []
    assert "unsearchable_raw_notes" not in {
        name for name, count in report["stats"]["findings"].items() if count
    }


def test_lint_cli_uses_configured_vault_and_strict_mode(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary=None)

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger)

    proc = _run(home, "lint", "--json", "--strict")

    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["status"] == "warn"
    assert "concepts/alpha.md" in data["findings"]["missing_summaries"]


def test_lint_cli_strict_ignores_snapshot_mismatch_alone(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _clean_pair(vault)
    _write_archive_and_manifest(vault)
    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")
    proc = _run(home, "lint", "--json", "--strict")
    data = json.loads(proc.stdout)
    assert data["status"] == "warn"
    assert data["findings"]["snapshot_mismatch"]
    assert proc.returncode == 0


def test_lint_cli_strict_still_fails_other_warnings(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", summary=None)
    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger)
    proc = _run(home, "lint", "--json", "--strict")
    assert proc.returncode == 1
    assert json.loads(proc.stdout)["findings"]["missing_summaries"]


def test_lint_vault_legacy_pages_without_trust_schema_warn_by_default(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", include_trust_fields=False)

    report = lint_vault(vault)

    assert report["status"] == "warn"
    assert report["findings"]["missing_frontmatter"] == []
    assert report["findings"]["confidence_missing_fields"] == [
        {"page": "concepts/alpha.md", "missing": ["base_confidence", "lifecycle"]}
    ]
    assert any(item["issue"] == "ledger_missing" for item in report["findings"]["confidence_ledger_errors"])


def test_lint_vault_missing_ledger_is_warning_not_failure_by_default(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")

    report = lint_vault(vault)

    assert report["status"] == "warn"
    assert report["findings"]["confidence_ledger_errors"]


def test_lint_vault_strict_trust_fails_on_missing_fields_and_ledger(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", include_trust_fields=False)

    report = lint_vault(vault, strict_trust=True)

    assert report["status"] == "fail"


def test_lint_vault_strict_trust_still_passes_clean_reviewed_vault(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)

    report = lint_vault(vault, strict_trust=True)

    assert report["status"] == "pass"


def test_lint_cli_strict_trust_flag_fails_legacy_vault(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", include_trust_fields=False)

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    default_proc = _run(home, "lint", "--json")
    assert default_proc.returncode == 0
    assert json.loads(default_proc.stdout)["status"] == "warn"

    strict_proc = _run(home, "lint", "--json", "--strict-trust")
    assert strict_proc.returncode == 1
    assert json.loads(strict_proc.stdout)["status"] == "fail"


def test_owner_schema_accepts_extensions_optional_trust_and_reports_source(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    extensions = [
        ("active", "synthesizes"),
        ("confirmed", "builds_on"),
        ("stub", "complements"),
        ("active", "refines"),
        ("confirmed", "contrasts_with"),
    ]
    names = [f"page-{index}" for index in range(len(extensions))]
    for index, ((lifecycle, relationship), name) in enumerate(zip(extensions, names)):
        target = names[(index + 1) % len(names)]
        page = _page(vault, f"concepts/{name}.md", links=[target])
        text = page.read_text()
        text = text.replace("base_confidence: 0.80\n", "")
        text = text.replace(
            "lifecycle: reviewed",
            f'lifecycle: {lifecycle}\nrelationships:\n  - type: {relationship}\n    target: "[[concepts/{target}]]"',
        )
        page.write_text(text)

    report = lint_vault(
        vault,
        require_trust_ledger=False,
        allowed_lifecycles={"active", "confirmed", "stub"},
        allowed_relationship_types={item[1] for item in extensions},
        required_trust_fields=("updated",),
        schema_source="wiki/AGENTS.md",
    )

    assert report["findings"]["confidence_missing_fields"] == []
    assert report["findings"]["typed_relationship_issues"] == []
    assert report["schema"] == {
        "source": "wiki/AGENTS.md",
        "allowed_lifecycles": ["active", "confirmed", "stub"],
        "allowed_relationship_types": sorted(item[1] for item in extensions),
        "required_trust_fields": ["updated"],
    }


def test_invalid_configured_required_trust_field_fails_closed_for_all_cli_paths(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    project = tmp_path / "project"
    vault = tmp_path / "vault"
    project.mkdir()
    _page(vault, "concepts/alpha.md")
    (project / ".env").write_text(
        f'OBSIDIAN_VAULT_PATH="{vault}"\n'
        "OBSIDIAN_REQUIRED_TRUST_FIELDS=updated,base_confidnce\n",
        encoding="utf-8",
    )
    expected = (
        "error: invalid OBSIDIAN_REQUIRED_TRUST_FIELDS value(s): base_confidnce; "
        "allowed values: base_confidence, lifecycle, lifecycle_changed, updated"
    )
    commands = (
        ("lint", "--json"),
        (
            "trust-record",
            "--all",
            "--reviewed-at",
            "2026-08-05T12:00:00+09:00",
            "--approved",
            "--json",
        ),
        ("trust-check", "--json"),
    )

    for command in commands:
        proc = _run_at(home, project, *command)
        assert proc.returncode == 1, (command, proc.stdout, proc.stderr)
        assert proc.stdout == ""
        assert expected in proc.stderr
        assert "Traceback" not in proc.stderr

    assert not (vault / "_meta" / "trust-ledger.json").exists()


def test_empty_relationship_cli_extension_cannot_hide_missing_relation_type(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    alpha = _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    alpha.write_text(
        alpha.read_text().replace(
            "summary: Short summary.",
            'summary: Short summary.\nrelationships:\n  - type:\n    target: "[[concepts/beta]]"',
        )
    )

    baseline = _run(home, "lint", str(vault), "--json")
    assert baseline.returncode == 0
    assert json.loads(baseline.stdout)["findings"]["typed_relationship_issues"] == [
        {"page": "concepts/alpha.md", "index": 0, "issue": "invalid_type", "type": ""}
    ]

    for value in ("", "   "):
        invalid = _run(
            home,
            "lint",
            str(vault),
            "--json",
            "--allow-relationship-type",
            value,
        )
        assert invalid.returncode == 1
        assert invalid.stdout == ""
        assert "error: invalid --allow-relationship-type value: must not be empty" in invalid.stderr
        assert "Traceback" not in invalid.stderr


def test_empty_cli_lifecycle_and_required_field_overrides_fail_closed(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")

    for value in ("", "   "):
        lifecycle = _run(
            home,
            "lint",
            str(vault),
            "--json",
            "--allow-lifecycle",
            value,
        )
        assert lifecycle.returncode == 1
        assert lifecycle.stdout == ""
        assert "error: invalid --allow-lifecycle value: must not be empty" in lifecycle.stderr
        assert "Traceback" not in lifecycle.stderr

    required = _run(
        home,
        "lint",
        str(vault),
        "--json",
        "--required-trust-field",
        "",
    )
    assert required.returncode == 2
    assert required.stdout == ""
    assert "invalid choice" in required.stderr
    assert "Traceback" not in required.stderr

    for value in ("", "   "):
        source = _run(
            home,
            "lint",
            str(vault),
            "--json",
            "--schema-source",
            value,
        )
        assert source.returncode == 1
        assert source.stdout == ""
        assert "error: invalid --schema-source value: must not be empty" in source.stderr
        assert "Traceback" not in source.stderr


def test_empty_configured_schema_values_fail_closed_for_all_cli_paths(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")
    commands = (
        ("lint", "--json"),
        (
            "trust-record",
            "--all",
            "--reviewed-at",
            "2026-08-05T12:00:00+09:00",
            "--approved",
            "--json",
        ),
        ("trust-check", "--json"),
    )

    for key in (
        "OBSIDIAN_ALLOWED_LIFECYCLES",
        "OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES",
        "OBSIDIAN_REQUIRED_TRUST_FIELDS",
        "OBSIDIAN_SCHEMA_SOURCE",
    ):
        project = tmp_path / key.lower()
        project.mkdir()
        (project / ".env").write_text(
            f'OBSIDIAN_VAULT_PATH="{vault}"\n{key}=   \n',
            encoding="utf-8",
        )
        for command in commands:
            invalid = _run_at(home, project, *command)
            assert invalid.returncode == 1, (key, command, invalid.stdout, invalid.stderr)
            assert invalid.stdout == ""
            detail = (
                "must not be empty"
                if key == "OBSIDIAN_SCHEMA_SOURCE"
                else "entries must not be empty"
            )
            assert f"error: invalid {key} value: {detail}" in invalid.stderr
            assert "Traceback" not in invalid.stderr

    assert not (vault / "_meta" / "trust-ledger.json").exists()


def test_blank_config_schema_source_cannot_be_masked_by_valid_cli_source(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        f'OBSIDIAN_VAULT_PATH="{vault}"\nOBSIDIAN_SCHEMA_SOURCE=   \n',
        encoding="utf-8",
    )
    ledger = vault / "_meta" / "trust-ledger.json"
    before = {
        path.relative_to(vault): path.read_bytes()
        for path in vault.rglob("*")
        if path.is_file()
    }
    commands = (
        ("lint", "--json", "--schema-source", "owner/AGENTS.md"),
        (
            "trust-record",
            "--all",
            "--reviewed-at",
            "2026-08-05T12:00:00+09:00",
            "--approved",
            "--json",
            "--schema-source",
            "owner/AGENTS.md",
        ),
        ("trust-check", "--json", "--schema-source", "owner/AGENTS.md"),
    )

    for command in commands:
        invalid = _run_at(home, project, *command)
        assert invalid.returncode == 1, (command, invalid.stdout, invalid.stderr)
        assert invalid.stdout == ""
        assert "error: invalid OBSIDIAN_SCHEMA_SOURCE value: must not be empty" in invalid.stderr
        assert "Traceback" not in invalid.stderr
        after = {
            path.relative_to(vault): path.read_bytes()
            for path in vault.rglob("*")
            if path.is_file()
        }
        assert after == before
        assert not ledger.exists()


def test_distributed_schema_config_contract_names_all_four_variables(tmp_path: Path) -> None:
    assert tmp_path.is_dir()
    root = Path(__file__).parents[1]
    variables = (
        "OBSIDIAN_ALLOWED_LIFECYCLES",
        "OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES",
        "OBSIDIAN_REQUIRED_TRUST_FIELDS",
        "OBSIDIAN_SCHEMA_SOURCE",
    )
    env_example = (root / ".env.example").read_text(encoding="utf-8")
    configuration = (root / "docs" / "configuration.md").read_text(encoding="utf-8")
    lint_skill = (root / "skills" / "wiki-lint" / "SKILL.md").read_text(encoding="utf-8")
    llm_skill = (root / "skills" / "llm-wiki" / "SKILL.md").read_text(encoding="utf-8")
    capture_skill = (root / "skills" / "wiki-capture" / "SKILL.md").read_text(encoding="utf-8")

    for variable in variables:
        assert variable in env_example
        assert variable in configuration
        assert variable in lint_skill
        assert variable in llm_skill
        assert variable in capture_skill
    assert "CLI flags > these environment/config values >" in env_example
    assert "CLI flags > resolved environment/config values > framework defaults" in lint_skill
    assert "Empty or whitespace-only values fail closed" in env_example
    assert "fails closed" in lint_skill


def test_owner_schema_still_rejects_unknown_typos(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    page.write_text(
        page.read_text()
        .replace("lifecycle: reviewed", "lifecycle: activ")
        .replace(
            "---\n# alpha",
            'relationships:\n  - type: synthesizez\n    target: "[[concepts/beta]]"\n---\n# alpha',
        )
    )

    report = lint_vault(
        vault,
        require_trust_ledger=False,
        allowed_lifecycles={"active", "confirmed", "stub"},
        allowed_relationship_types={"synthesizes"},
        required_trust_fields=("updated",),
        schema_source="wiki/AGENTS.md",
    )

    assert report["findings"]["typed_relationship_issues"][0]["issue"] == "invalid_type"


def test_default_schema_remains_framework_compatible(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["schema"]["source"] == "framework-defaults"
    assert report["schema"]["required_trust_fields"] == ["base_confidence", "lifecycle"]
    assert "related_to" in report["schema"]["allowed_relationship_types"]


def test_lifecycle_typo_fails_without_ledger_when_ledger_is_not_required(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/alpha.md")
    page.write_text(page.read_text().replace("lifecycle: reviewed", "lifecycle: reveiwed"))

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "fail"
    assert report["findings"]["trust_metadata_errors"] == [
        {"page": "concepts/alpha.md", "issue": "invalid lifecycle: reveiwed"}
    ]


def test_present_invalid_confidence_fails_without_ledger_when_not_required(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    page = _page(vault, "concepts/alpha.md")
    page.write_text(page.read_text().replace("base_confidence: 0.80", "base_confidence: 1.4"))

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "fail"
    assert report["findings"]["trust_metadata_errors"] == [
        {"page": "concepts/alpha.md", "issue": "base_confidence is outside [0.0, 1.0]"}
    ]


def test_schema_config_is_scoped_to_explicit_cwd_and_named_vaults(tmp_path: Path) -> None:
    home = tmp_path / "home"
    global_vault = tmp_path / "global-vault"
    local_vault = tmp_path / "local-vault"
    explicit_vault = tmp_path / "explicit-vault"
    for vault in (global_vault, local_vault, explicit_vault):
        page = _page(vault, "concepts/alpha.md")
        page.write_text(page.read_text().replace("lifecycle: reviewed", "lifecycle: active"))

    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True)
    (config_dir / "config").write_text(
        f'OBSIDIAN_VAULT_PATH="{global_vault}"\nOBSIDIAN_ALLOWED_LIFECYCLES=active\n',
        encoding="utf-8",
    )
    (config_dir / "config.owner").write_text(
        f'OBSIDIAN_VAULT_PATH="{local_vault}"\nOBSIDIAN_ALLOWED_LIFECYCLES=active\n',
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        f'OBSIDIAN_VAULT_PATH="{local_vault}"\nOBSIDIAN_ALLOWED_LIFECYCLES=active\n',
        encoding="utf-8",
    )

    explicit = _run_at(home, project, "lint", str(explicit_vault), "--json")
    assert explicit.returncode == 1
    assert json.loads(explicit.stdout)["findings"]["trust_metadata_errors"][0]["issue"] == "invalid lifecycle: active"

    local = _run_at(home, project, "lint", "--json")
    assert local.returncode == 0, local.stderr
    local_source = json.loads(local.stdout)["schema"]["source"]
    assert Path(local_source.removeprefix("config:")).resolve() == (project / ".env").resolve()

    named = _run_at(home, tmp_path, "lint", "@owner", "--json")
    assert named.returncode == 0, named.stderr
    named_source = json.loads(named.stdout)["schema"]["source"]
    assert Path(named_source.removeprefix("config:")).resolve() == (config_dir / "config.owner").resolve()


def test_correction_contract_requires_temporal_authority_and_immutable_hash_check(tmp_path: Path) -> None:
    skill = (Path(__file__).parents[1] / "skills" / "wiki-capture" / "SKILL.md").read_text(encoding="utf-8")
    for field in (
        "authority_class:",
        "verification_state:",
        "asserted_at:",
        "effective_at:",
        "as_of:",
        "consumer_propagation:",
        "source_pre_sha256",
        "source_post_sha256",
    ):
        assert field in skill

    source = tmp_path / "immutable.jsonl"
    source.write_text('{"role":"user","content":"tool result"}\n', encoding="utf-8")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    correction = {
        "source_text_sha256": before,
        "speaker_type": "tool_result",
        "authority_class": "runtime",
        "verification_state": "verified",
        "asserted_at": "2026-08-05T10:00:00+09:00",
        "effective_at": "2026-08-05T10:00:00+09:00",
        "as_of": "2026-08-05T11:00:00+09:00",
        "consumer_propagation": {"ob": "complete", "kw": "open"},
    }
    assert correction["speaker_type"] != "user"
    after = hashlib.sha256(source.read_bytes()).hexdigest()
    assert before == after == correction["source_text_sha256"]


# ---------------------------------------------------------------------------
# Lifecycle transition validation (state machine enforcement)
# ---------------------------------------------------------------------------

def _vault_with_ledger(tmp_path: Path, lifecycle: str = "reviewed") -> Path:
    """A clean two-page vault whose ledger records *lifecycle* for alpha."""
    vault = tmp_path / "vault"
    _page(vault, "index.md", links=["alpha"])
    _page(vault, "concepts/alpha.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    if lifecycle != "reviewed":
        _set_lifecycle(vault / "concepts" / "alpha.md", lifecycle)
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)
    return vault


def _set_lifecycle(page: Path, lifecycle: str) -> None:
    text = page.read_text(encoding="utf-8")
    for existing in ("draft", "reviewed", "verified", "disputed", "archived"):
        if f"lifecycle: {existing}" in text:
            page.write_text(
                text.replace(f"lifecycle: {existing}", f"lifecycle: {lifecycle}"),
                encoding="utf-8",
            )
            return
    raise AssertionError("page has no lifecycle field")


def test_ledger_records_lifecycle(tmp_path: Path) -> None:
    vault = _vault_with_ledger(tmp_path)
    ledger = json.loads(
        (vault / "_meta" / "trust-ledger.json").read_text(encoding="utf-8")
    )
    assert ledger["pages"]["concepts/alpha.md"]["lifecycle"] == "reviewed"


def test_demotion_to_draft_is_flagged(tmp_path: Path) -> None:
    vault = _vault_with_ledger(tmp_path, lifecycle="verified")
    _set_lifecycle(vault / "concepts" / "alpha.md", "draft")

    report = lint_vault(vault)

    findings = report["findings"]["illegal_lifecycle_transitions"]
    assert findings == [{"page": "concepts/alpha.md", "from": "verified", "to": "draft"}]
    assert report["status"] == "warn"


def test_exit_from_archived_is_flagged(tmp_path: Path) -> None:
    vault = _vault_with_ledger(tmp_path, lifecycle="archived")
    _set_lifecycle(vault / "concepts" / "alpha.md", "reviewed")

    report = lint_vault(vault)

    assert report["findings"]["illegal_lifecycle_transitions"] == [
        {"page": "concepts/alpha.md", "from": "archived", "to": "reviewed"}
    ]


def test_draft_to_verified_is_not_flagged(tmp_path: Path) -> None:
    """Sparse ledger snapshots may hide a legitimate intermediate `reviewed`."""
    vault = _vault_with_ledger(tmp_path, lifecycle="draft")
    _set_lifecycle(vault / "concepts" / "alpha.md", "verified")

    report = lint_vault(vault)

    assert report["findings"]["illegal_lifecycle_transitions"] == []


def test_illegal_transition_fails_under_strict_trust(tmp_path: Path) -> None:
    vault = _vault_with_ledger(tmp_path, lifecycle="verified")
    _set_lifecycle(vault / "concepts" / "alpha.md", "draft")

    assert lint_vault(vault, strict_trust=True)["status"] == "fail"


def test_legacy_ledger_without_lifecycle_is_skipped(tmp_path: Path) -> None:
    """Old ledgers carry no baseline — the check stays silent, not noisy."""
    vault = _vault_with_ledger(tmp_path, lifecycle="verified")
    ledger_path = vault / "_meta" / "trust-ledger.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    for entry in ledger["pages"].values():
        entry.pop("lifecycle", None)
    ledger_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")
    _set_lifecycle(vault / "concepts" / "alpha.md", "draft")

    report = lint_vault(vault)

    assert report["findings"]["illegal_lifecycle_transitions"] == []


def test_no_ledger_means_no_transition_findings(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "index.md", links=["alpha"])
    _page(vault, "concepts/alpha.md", links=["index"])

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["illegal_lifecycle_transitions"] == []


def test_lint_vault_warns_on_pages_sharing_a_stem(tmp_path: Path) -> None:
    """`graph_analysis` keys a page by its bare stem, so these two are one node.

    Nothing in the vault references the stem: the collision is the defect, not
    the reference to it.
    """
    vault = tmp_path / "vault"
    _page(vault, "concepts/mercury.md", title="Mercury the concept", links=["alpha"])
    _page(vault, "entities/mercury.md", title="Mercury the planet", links=["beta"])
    _page(vault, "concepts/alpha.md", title="Alpha")
    _page(vault, "concepts/beta.md", title="Beta")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["status"] == "warn"
    assert report["findings"]["duplicate_stems"] == [
        {"stem": "mercury", "pages": ["concepts/mercury.md", "entities/mercury.md"]}
    ]


def test_duplicate_stems_ignores_how_the_link_was_written(tmp_path: Path) -> None:
    """Both documented link formats carry a folder; neither creates a collision."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/vector-search.md", title="Vector Search")
    _page(
        vault,
        "projects/renewal.md",
        title="Renewal",
        links=["concepts/vector-search|Vector Search"],
    )
    _page(vault, "projects/rollout.md", title="Rollout")
    (vault / "projects/rollout.md").write_text(
        (vault / "projects/rollout.md").read_text(encoding="utf-8")
        + "\n[Vector Search](../concepts/vector-search.md)\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_stems"] == []
    assert report["status"] == "pass"


def test_external_urls_containing_md_are_not_broken_links(tmp_path: Path) -> None:
    """Issue #263: `.md` inside a URL (`www.mdpi.com`, `README.md`) is not a page."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/vector-search.md", title="Vector Search")
    _page(vault, "projects/rollout.md", title="Rollout")
    (vault / "projects/rollout.md").write_text(
        (vault / "projects/rollout.md").read_text(encoding="utf-8")
        + "\n[Study](https://www.mdpi.com/2304-8158/13/11/1691)"
        + "\n[Readme](https://github.com/owner/repo/blob/main/README.md)"
        + "\n[Vector Search](../concepts/vector-search.md#intro)\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["broken_links"] == []


def test_duplicate_stems_follows_the_graph_page_selection(tmp_path: Path) -> None:
    """Root `index.md` is not a graph page; `_bootstrap/` is."""
    vault = tmp_path / "vault"
    _page(vault, "index.md", title="Index")
    _page(vault, "concepts/index.md", title="Concepts index")
    _page(vault, "_bootstrap/vector-search.md", title="Bootstrap copy")
    _page(vault, "concepts/vector-search.md", title="Vector Search")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_stems"] == [
        {
            "stem": "vector-search",
            "pages": ["_bootstrap/vector-search.md", "concepts/vector-search.md"],
        }
    ]


def test_duplicate_stems_rows_and_pages_are_sorted(tmp_path: Path) -> None:
    """Neither ordering follows the page walk: `concepts/` precedes `concepts-x/`
    by path but not by string, and `zebra` is walked before `dup`."""
    vault = tmp_path / "vault"
    _page(vault, "a-dir/zebra.md", title="Zebra one")
    _page(vault, "b-dir/zebra.md", title="Zebra two")
    _page(vault, "concepts/dup.md", title="Dup one")
    _page(vault, "concepts-x/dup.md", title="Dup two")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_stems"] == [
        {"stem": "dup", "pages": ["concepts-x/dup.md", "concepts/dup.md"]},
        {"stem": "zebra", "pages": ["a-dir/zebra.md", "b-dir/zebra.md"]},
    ]


def test_duplicate_stems_slugs_the_filename(tmp_path: Path) -> None:
    """`Vector Search.md` and `vector-search.md` are the same node; a raw
    `Path.stem` would not see it."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/Vector Search.md", title="Vector Search")
    _page(vault, "entities/vector-search.md", title="The Pinecone product")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_stems"] == [
        {
            "stem": "vector-search",
            "pages": ["concepts/Vector Search.md", "entities/vector-search.md"],
        }
    ]


def test_duplicate_stems_reports_a_collision_inside_one_folder(tmp_path: Path) -> None:
    """A hand-named page beside a tool-written one: same folder, same node."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/Vector Search.md", title="Vector Search")
    _page(vault, "concepts/vector-search.md", title="Vector search notes")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_stems"] == [
        {
            "stem": "vector-search",
            "pages": ["concepts/Vector Search.md", "concepts/vector-search.md"],
        }
    ]


def test_machine_path_in_sources_is_reported(tmp_path: Path) -> None:
    """A `sources:` entry holding a machine absolute path cannot resolve on
    another machine — read-only report, the page is not modified."""
    vault = tmp_path / "vault"
    _page(
        vault, "references/alpha.md",
        sources='["/DATA/disk1/me/wiki/Raw/a.pdf"]', links=["beta"],
    )
    _page(vault, "references/beta.md", sources='["~/docs/b.pdf"]', links=["alpha"])

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["machine_path_sources"] == [
        {"page": "references/alpha.md", "sources": ["/DATA/disk1/me/wiki/Raw/a.pdf"]}
    ]
    # The only thing wrong with this vault is the machine path, and it warns.
    assert report["findings"]["orphan_pages"] == []
    assert report["findings"]["missing_summaries"] == []
    assert report["status"] == "warn"


def test_machine_path_in_block_style_sources_is_reported(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    path = vault / "references" / "alpha.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\n"
        "title: alpha\n"
        "category: references\n"
        "tags: [test]\n"
        "sources:\n"
        "  - /home/other/notes/wiki/Raw/a.pdf\n"
        "  - Raw/local.pdf\n"
        "created: 2026-07-01\n"
        "updated: 2026-07-01\n"
        "---\n# alpha\n",
        encoding="utf-8",
    )

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["machine_path_sources"] == [
        {"page": "references/alpha.md", "sources": ["/home/other/notes/wiki/Raw/a.pdf"]}
    ]


def test_machine_path_in_scalar_sources_is_reported(tmp_path: Path) -> None:
    """`sources:` may be written as a scalar; that is still a stored source key."""
    vault = tmp_path / "vault"
    _page(vault, "references/alpha.md", sources="/abs/only.md")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["machine_path_sources"] == [
        {"page": "references/alpha.md", "sources": ["/abs/only.md"]}
    ]


def test_lint_archive_wikilink_does_not_attach_to_concept_slug(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/attention.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["attention"])
    archived = vault / "_raw" / "_archived" / "attention.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("# clip\n", encoding="utf-8")
    _page(
        vault,
        "concepts/alpha.md",
        links=["beta"],
        snapshots="\n  - [[_raw/_archived/attention]]",
    )
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)
    parsed = _parse_page(vault / "concepts/alpha.md", vault)
    assert "attention" not in parsed["links"]
    assert "beta" in parsed["links"]
    report = lint_vault(vault)
    assert report["findings"]["broken_links"] == []
    assert not any(
        item.get("target") == "attention" and item.get("page") == "concepts/alpha.md"
        for item in report["findings"]["broken_links"]
    )


def test_lint_archive_markdown_snapshot_does_not_attach_to_concept_slug(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/attention.md", links=["beta"])
    _page(vault, "concepts/beta.md", links=["attention"])
    archived = vault / "_raw" / "_archived" / "attention.md"
    archived.parent.mkdir(parents=True)
    archived.write_text("# clip\n", encoding="utf-8")
    _page(
        vault,
        "concepts/alpha.md",
        links=["beta"],
        snapshots='\n  - "[attention](_raw/_archived/attention.md)"',
    )
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)
    parsed = _parse_page(vault / "concepts/alpha.md", vault)
    assert "attention" not in parsed["links"]
    assert "beta" in parsed["links"]
    report = lint_vault(vault)
    assert report["findings"]["broken_links"] == []


def test_lint_missing_archive_markdown_snapshot_is_broken_path(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(
        vault,
        "concepts/alpha.md",
        links=["beta"],
        snapshots='\n  - "[ghost](_raw/_archived/ghost.md)"',
    )
    _page(vault, "concepts/beta.md", links=["alpha"])
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)
    report = lint_vault(vault)
    assert {
        "page": "concepts/alpha.md",
        "target": "_raw/_archived/ghost.md",
    } in report["findings"]["broken_links"]


def test_lint_missing_archive_wikilink_is_broken_path(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(
        vault,
        "concepts/alpha.md",
        links=["beta"],
        snapshots="\n  - [[_raw/_archived/ghost]]",
    )
    _page(vault, "concepts/beta.md", links=["alpha"])
    ledger = build_trust_ledger(vault, reviewed_at="2026-07-12T17:38:39+07:00")
    write_trust_ledger(vault / "_meta" / "trust-ledger.json", ledger, vault=vault)
    report = lint_vault(vault)
    assert {
        "page": "concepts/alpha.md",
        "target": "_raw/_archived/ghost.md",
    } in report["findings"]["broken_links"]



def test_lint_vault_warns_on_undated_counts_and_skips_dated_ones(tmp_path: Path) -> None:
    page = _page(tmp_path, "projects/alpha.md", links=["journal/today"])
    page.write_text(
        page.read_text(encoding="utf-8")
        + "\n".join(
            [
                "The repo has 23 stars, Apache-2.0.",
                "Chrome Web Store: 69 users.",
                "Traction: 291★ and 55+ customers.",
                "MRR is $4,000.",
                "GitHub: 1,754 stars (as of 2026-07-13).",
                "3. Installs global skills.",
                "> Quoted: 10 users.",
                "Run `seed --users 5 users` once.",
                "```",
                "40 stars",
                "```",
                "## 2026-07-01 snapshot",
                "12 open deals.",
                "## Later",
                "8 subscribers.",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    journal = _page(tmp_path, "journal/today.md", links=["projects/alpha"])
    journal.write_text(journal.read_text(encoding="utf-8") + "500 downloads.\n", encoding="utf-8")

    report = lint_vault(tmp_path, require_trust_ledger=False)
    claims = report["findings"]["undated_claims"]

    assert [claim["text"] for claim in claims] == [
        "The repo has 23 stars, Apache-2.0.",
        "Chrome Web Store: 69 users.",
        "Traction: 291★ and 55+ customers.",
        "MRR is $4,000.",
        "8 subscribers.",
    ]
    assert all(claim["page"] == "projects/alpha.md" for claim in claims)
    lines = page.read_text(encoding="utf-8").splitlines()
    assert all(lines[claim["line"] - 1].strip() == claim["text"] for claim in claims)
    assert report["status"] == "warn"


def test_uncovered_sources_reports_sources_with_no_surviving_page(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault)
    (vault / ".manifest.json").write_text(
        json.dumps(
            {
                "sources": [
                    {"path": "docs/kept.md", "pages_produced": ["concepts/alpha.md"]},
                    {"path": "docs/partly.md", "pages_produced": ["concepts/beta", "concepts/gone.md"]},
                    {"path": "docs/empty.md", "pages_produced": []},
                    {"path": "docs/lost.md", "pages_created": ["concepts/gone.md"]},
                    {"path": "docs/counts-only.md", "pages_created": 3},
                ]
            }
        ),
        encoding="utf-8",
    )

    report = lint_vault(vault)

    assert report["findings"]["uncovered_sources"] == [
        {"source": "docs/empty.md", "issue": "no_pages", "missing": []},
        {"source": "docs/lost.md", "issue": "pages_missing", "missing": ["concepts/gone.md"]},
    ]
    assert report["status"] == "warn"


def test_missing_sources_reports_pages_whose_source_file_is_gone(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _clean_pair(vault)
    (vault / "_raw" / "_archived").mkdir(parents=True)
    (vault / "_raw" / "kept.md").write_text("x", encoding="utf-8")
    (vault / "_raw" / "_archived" / "moved.md").write_text("x", encoding="utf-8")
    pages = ["concepts/alpha.md"]
    (vault / ".manifest.json").write_text(
        json.dumps(
            {
                "sources": {
                    "_raw/kept.md": {"pages_produced": pages},
                    "_raw/moved.md": {"pages_produced": pages},
                    "_raw/deleted.md": {"pages_created": ["concepts/alpha"], "pages_updated": ["concepts/gone.md"]},
                    "_raw/deleted-without-pages.md": {"pages_produced": ["concepts/gone.md"]},
                    "pasted-notes": {"pages_produced": pages},
                    "~/another-machine/notes.md": {"pages_produced": pages},
                    "https://example.com/post": {"pages_produced": pages},
                }
            }
        ),
        encoding="utf-8",
    )

    report = lint_vault(vault)

    assert report["findings"]["missing_sources"] == [{"source": "_raw/deleted.md", "pages": pages}]
    assert report["status"] == "warn"


def _redirect_stub(vault: Path, relpath: str, target: str, *, title: str | None = None) -> Path:
    """A wiki-dedup merge leftover: same title/stem as the canonical page,
    with a `redirects_to:` pointer in its frontmatter."""
    path = _page(vault, relpath, title=title)
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace("\n---\n", f'\nredirects_to: "[[{target}]]"\n---\n', 1),
        encoding="utf-8",
    )
    return path


def test_lint_redirect_stub_is_not_a_duplicate(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/example.md", title="Example")
    _redirect_stub(vault, "entities/example.md", "concepts/example", title="Example")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_titles"] == []
    assert report["findings"]["duplicate_stems"] == []
    assert report["findings"]["redirect_issues"] == []


def test_lint_redirect_stub_with_missing_target_is_reported(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/example.md", title="Example")
    _redirect_stub(vault, "entities/example.md", "concepts/gone", title="Example")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["redirect_issues"] == [
        {"page": "entities/example.md", "target": "concepts/gone", "issue": "missing_target"}
    ]
    # A broken stub still stays out of the duplicate checks.
    assert report["findings"]["duplicate_titles"] == []
    assert report["findings"]["duplicate_stems"] == []


def test_lint_redirect_chain_is_reported(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/example.md", title="Example")
    _redirect_stub(vault, "entities/example.md", "concepts/example", title="Example")
    _redirect_stub(vault, "references/example.md", "entities/example", title="Example")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["redirect_issues"] == [
        {"page": "references/example.md", "target": "entities/example", "issue": "redirect_chain"}
    ]


def test_lint_two_real_pages_with_same_title_still_duplicate(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/example.md", title="Example")
    _page(vault, "entities/example.md", title="Example")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["duplicate_titles"] == [
        {"title": "example", "pages": ["concepts/example.md", "entities/example.md"]}
    ]
    assert report["findings"]["duplicate_stems"] == [
        {"stem": "example", "pages": ["concepts/example.md", "entities/example.md"]}
    ]


def test_oversized_pages_reports_markdown_obsidian_cannot_open(tmp_path: Path) -> None:
    from obsidian_wiki.lint import OVERSIZED_PAGE_BYTES

    vault = tmp_path / "vault"
    big = _page(vault, "references/report.md", links=["concepts/alpha"])
    big.write_text(
        big.read_text(encoding="utf-8") + "x" * OVERSIZED_PAGE_BYTES, encoding="utf-8"
    )
    _clean_pair(vault)
    # Obsidian loads `_raw/` too; hidden folders it ignores.
    (vault / "_raw" / "_archived").mkdir(parents=True)
    (vault / "_raw" / "_archived" / "dump.md").write_text("y" * (OVERSIZED_PAGE_BYTES + 1))
    (vault / ".trash").mkdir()
    (vault / ".trash" / "old.md").write_text("z" * (OVERSIZED_PAGE_BYTES + 1))
    (vault / "_raw" / "at-limit.md").write_text("w" * OVERSIZED_PAGE_BYTES)

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["oversized_pages"] == [
        {"page": "_raw/_archived/dump.md", "bytes": OVERSIZED_PAGE_BYTES + 1},
        {"page": "references/report.md", "bytes": big.stat().st_size},
    ]
    assert [name for name, count in report["stats"]["findings"].items() if count] == [
        "oversized_pages"
    ]
    assert report["status"] == "warn"


def test_broken_heading_and_block_anchors_are_warned(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=[
        "beta#BETA", "beta#Details|see more", "beta#^kept", "beta#Missing", "beta#^gone", "beta#Beta#Nope",
        "ghost#Anything",
    ])
    beta = _page(vault, "concepts/beta.md", links=["alpha"])
    beta.write_text(beta.read_text() + "## Details\nA claim. ^kept\n```\n## Fake\n```\n", encoding="utf-8")

    report = lint_vault(vault, require_trust_ledger=False)

    assert report["findings"]["broken_heading_anchors"] == [
        {"page": "concepts/alpha.md", "target": "beta", "anchor": "Missing"},
        {"page": "concepts/alpha.md", "target": "beta", "anchor": "^gone"},
        {"page": "concepts/alpha.md", "target": "beta", "anchor": "Beta#Nope"},
    ]
    # An unresolved page is a broken link, not also a broken anchor.
    assert [b["target"] for b in report["findings"]["broken_links"]] == ["ghost"]
    assert report["findings"]["broken_links"] and report["status"] == "fail"


def test_valid_anchors_alone_only_pass(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", links=["beta#beta"])
    _page(vault, "concepts/beta.md", links=["alpha"])
    assert lint_vault(vault, require_trust_ledger=False)["findings"]["broken_heading_anchors"] == []


def test_anchor_checks_table_escaped_pipes_and_same_page_links(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    alpha = _page(vault, "concepts/alpha.md", links=["beta#^kept\\|alias", "beta#^gone\\|alias"])
    alpha.write_text(alpha.read_text() + "[[#Alpha]] [[#Missing Section]]\n", encoding="utf-8")
    beta = _page(vault, "concepts/beta.md", links=["alpha"])
    beta.write_text(beta.read_text() + "A claim. ^kept\n", encoding="utf-8")

    found = lint_vault(vault, require_trust_ledger=False)["findings"]["broken_heading_anchors"]

    assert [(f["target"], f["anchor"]) for f in found] == [("beta", "^gone"), ("concepts/alpha.md", "Missing Section")]
