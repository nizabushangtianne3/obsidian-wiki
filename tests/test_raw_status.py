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


def _raw(vault: Path, name: str, body: str = "Rough notes.", *, links: list[str] | None = None,
         project: str = "") -> Path:
    path = vault / "_raw" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f"---\ntitle: {path.stem}\ncategory: _raw\nsummary: {path.stem} summary.\n---\n"
    if project:
        front = front.replace("\n---\n", f"\nproject: {project}\n---\n")
    body_lines = [body] + [f"[[{target}]]" for target in links or []]
    path.write_text(front + "\n".join(body_lines) + "\n", encoding="utf-8")
    return path


def _paths(items) -> list[str]:
    return [item["path"] if isinstance(item, dict) else item for item in items]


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
    assert _paths(report["orphan"]) == ["_raw/alone.md"]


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

    assert _paths(report["orphan"]) == ["_raw/gateway.md", "_raw/tip.md"]
    assert report["counts"]["covered"] == 0


def test_a_cjk_stem_in_running_prose_counts_as_a_citation(tmp_path: Path) -> None:
    """Chinese has no spaces between words, so the stem's boundaries must be ASCII.

    With Python's default Unicode word-character class, every CJK character is a
    word character: in 「提到弹窗排查两次」 the stem has word characters on both
    sides and never matches, so `_raw/弹窗排查.md` could never be cited from
    prose at all. This vault is mostly Chinese, so that is not a corner case.
    """
    vault = tmp_path / "vault"
    _raw(vault, "弹窗排查.md")
    _page(vault, "concepts/x.md", "正文提到弹窗排查两次，结论一致。")

    report = raw_status(vault)

    assert _paths(report["covered"]) == ["_raw/弹窗排查.md"]
    assert report["orphan"] == []


def test_ascii_boundaries_still_hold_for_latin_stems(tmp_path: Path) -> None:
    """Positive control for the CJK fix: loosening the boundary to ASCII must not
    let a Latin stem match inside a longer Latin word."""
    vault = tmp_path / "vault"
    _raw(vault, "gateway.md")
    _page(vault, "concepts/x.md", "Several gateways sit behind the balancer.")

    report = raw_status(vault)

    assert _paths(report["orphan"]) == ["_raw/gateway.md"]
    assert report["counts"]["covered"] == 0


def test_raw_status_a_stem_inside_code_is_not_a_citation(tmp_path: Path) -> None:
    """A fenced block that happens to contain the stem is not a page citing its evidence."""
    vault = tmp_path / "vault"
    _raw(vault, "retry-on-class.md")
    _page(vault, "concepts/x.md", "```yaml\nnote: retry-on-class\n```")
    _page(vault, "concepts/y.md", "The `retry-on-class` config name appears in inline code too.")

    report = raw_status(vault)

    assert _paths(report["orphan"]) == ["_raw/retry-on-class.md"]


def test_raw_status_a_distilled_page_linking_back_counts_as_covered(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _raw(vault, "both.md", links=["concepts/y"])
    _page(vault, "concepts/y.md", "Back to [[both]].")

    report = raw_status(vault)

    assert report["counts"]["covered"] == 1 and report["counts"]["linked"] == 0


def test_raw_status_reads_related_and_wikilinks_in_frontmatter_too(tmp_path: Path) -> None:
    """A note's `related:` list is as much a pointer out as a body wikilink.

    Claude-session captures put their target in `related: ["_raw/x.md"]` or a
    frontmatter wikilink and leave the body clean; a body-only scan filed those
    as orphans when the distilled page did cite them back only by name.
    """
    vault = tmp_path / "vault"
    note = vault / "_raw" / "pointing.md"
    note.parent.mkdir(parents=True)
    note.write_text(
        "---\ntitle: Pointing\nrelated: [\"[[concepts/target]]\"]\nsummary: Points out.\n---\n\nBody.\n",
        encoding="utf-8",
    )
    _page(vault, "concepts/target.md", "Target.")

    report = raw_status(vault)

    assert report["linked"] == [{"path": "_raw/pointing.md", "targets": ["concepts/target"]}]
    assert report["orphan"] == []


def test_raw_status_a_raw_note_pointing_at_another_raw_note_is_still_an_orphan(tmp_path: Path) -> None:
    """Round logs link to the previous round: `[[smart-retry-第三十轮-...]]` is a
    bare stem that resolves under `_raw/`, not a distilled page.

    The first cut only filtered links literally starting with `_raw/`, so the
    30th-39th round pages — chained to each other and cited by no project page —
    filed as `linked` and never showed up in the backlog.
    """
    vault = tmp_path / "vault"
    _raw(vault, "round-30.md")
    _raw(vault, "round-31.md", links=["round-30"])
    _raw(vault, "round-31b.md", links=["_raw/round-30"])
    _page(vault, "projects/p.md", "Project.")
    _raw(vault, "round-32.md", links=["projects/p"])

    report = raw_status(vault)

    assert report["linked"] == [{"path": "_raw/round-32.md", "targets": ["projects/p"]}]
    assert _paths(report["orphan"]) == ["_raw/round-30.md", "_raw/round-31.md", "_raw/round-31b.md"]


def test_raw_status_groups_orphans_by_the_project_they_declare(tmp_path: Path) -> None:
    """An orphan carries its `project:` so the backlog can be worked project by project.

    Lexical "which page is this like?" suggestions were tried and removed: two
    notes from different rounds of one project share most of their vocabulary,
    so the top hit was regularly a page about something else (a Queqiao gesture
    fix ranked an obsidian-wiki frontmatter page first). The note's own
    declaration is the signal that does not guess.
    """
    vault = tmp_path / "vault"
    _raw(vault, "a.md", project="smart-retry-standalone")
    _raw(vault, "b.md", project="Queqiao")
    _raw(vault, "c.md")
    _raw(vault, "d.md", project="null")

    report = raw_status(vault)

    assert report["orphan"] == [
        {"path": "_raw/a.md", "project": "smart-retry-standalone"},
        {"path": "_raw/b.md", "project": "Queqiao"},
        {"path": "_raw/c.md", "project": ""},
        {"path": "_raw/d.md", "project": ""},
    ]
    assert report["by_project"] == {"smart-retry-standalone": 1, "Queqiao": 1, "": 2}


def test_raw_status_flags_a_declared_project_that_has_no_project_page(tmp_path: Path) -> None:
    """`project:` is only useful if it names something under `projects/`.

    The value's meaning is "the project page this belongs to" — the name of
    `projects/<name>.md` (or `projects/<name>/<name>.md`, the layout wiki-ingest
    Step 3 describes). Nobody wrote that down, so writers used the GitHub repo
    name (`smart-retry-standalone`, 21 pages) while the page is `smart-retry.md`.
    A value with no page is reported with the nearest registered name, so the
    fix is a rename, not a hunt. Case is folded: `Queqiao` and `queqiao` are one
    project to a reader, and both resolve to `projects/queqiao*.md` here only
    through the nearest-name hint — the page itself is `queqiao-fork-v1-release`.
    """
    vault = tmp_path / "vault"
    _raw(vault, "a.md", project="smart-retry-standalone")
    _raw(vault, "b.md", project="smart-retry")
    _raw(vault, "c.md", project="hf-uncensored-top10")
    _page(vault, "projects/smart-retry.md", "The smart-retry project.")
    (vault / "projects" / "other").mkdir(parents=True)
    (vault / "projects" / "other" / "other.md").write_text(
        "---\ntitle: Other\n---\nNested overview.\n", encoding="utf-8"
    )
    _raw(vault, "d.md", project="other")
    _raw(vault, "e.md", project="Smart-Retry")  # same project, different case: registered
    _raw(vault, "f.md", project="art")  # short token that is a substring of "smart-retry": no nearest

    report = raw_status(vault)

    assert report["unregistered"] == [
        {"declared": "art", "nearest": "", "count": 1},
        {"declared": "hf-uncensored-top10", "nearest": "", "count": 1},
        {"declared": "smart-retry-standalone", "nearest": "smart-retry", "count": 1},
    ]
    assert report["by_project"] == {"Smart-Retry": 1, "art": 1, "smart-retry": 1, "smart-retry-standalone": 1,
                                    "hf-uncensored-top10": 1, "other": 1}


def test_a_project_page_registers_the_name_it_declares(tmp_path: Path) -> None:
    """A project's overview need not be named after the project.

    `queqiao-fork-v1-release.md` is the Queqiao index and says `project:
    Queqiao` in its own frontmatter. Matching only on filenames reported that
    value as unregistered — on the very pages the index organises — and sent
    the reader hunting for a page that already existed under another name.
    """
    vault = tmp_path / "vault"
    overview = _page(vault, "projects/queqiao-fork-v1-release.md", "The Queqiao index.")
    text = overview.read_text(encoding="utf-8").replace("\n---\n", "\nproject: Queqiao\n---\n", 1)
    overview.write_text(text, encoding="utf-8")
    _raw(vault, "a.md", project="Queqiao")
    _raw(vault, "b.md", project="queqiao")  # case folded, same project

    report = raw_status(vault)

    assert report["unregistered"] == []
    assert report["by_project"] == {"Queqiao": 1, "queqiao": 1}


def test_a_null_project_on_a_project_page_registers_nothing(tmp_path: Path) -> None:
    """Positive control: `project: null` is the literal string "null", not a name."""
    vault = tmp_path / "vault"
    overview = _page(vault, "projects/index.md", "An index that belongs to nothing.")
    overview.write_text(
        overview.read_text(encoding="utf-8").replace("\n---\n", "\nproject: null\n---\n", 1),
        encoding="utf-8",
    )
    _raw(vault, "a.md", project="null")

    report = raw_status(vault)

    assert report["unregistered"] == []
    assert report["by_project"] == {"": 1}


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
    assert _paths(payload["orphan"]) == ["_raw/todo-one.md", "_raw/todo-two.md"]
