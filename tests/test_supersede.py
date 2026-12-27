"""`memory_supersede`: mark a page replaced in place, and refuse broken links.

Retrieval already honoured `superseded_by` (`temporal.current_entries`), but no
tool could write it, so an agent had to rewrite the whole page by hand to retire
a claim. These tests pin the write side: the pointer lands in the old page's own
frontmatter as a single quoted line the frontmatter reader understands, every
other field survives, and the four relationships retrieval would ignore — a
missing replacement, a self-replacement, a cycle, a page with no frontmatter —
are refused before anything is written.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.sources import supersede_page
from obsidian_wiki.staging import StagingError
from obsidian_wiki.vault import split_frontmatter


def _page(vault: Path, rel: str, title: str, *, extra: str = "", body: str = "") -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    front = [
        "---",
        "title: >-",
        f"  {title}",
        "category: concepts",
        "tags: [gateway]",
        'sources: ["conversation:2026-12-19"]',
        "summary: >-",
        f"  {title} summary.",
        "created: 2026-12-01",
        "updated: 2026-12-01",
        *(extra.splitlines() if extra else []),
        "---",
        "",
    ]
    path.write_text("\n".join(front) + (body or f"# {title}\n\n{title} body.\n"), encoding="utf-8")
    return path


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    (root / "AGENTS.md").write_text("# vault\n", encoding="utf-8")
    _page(root, "references/old.md", "Old gateway", extra="lifecycle: draft")
    _page(root, "references/new.md", "New gateway")
    return root


def test_supersede_writes_pointer_lifecycle_and_date_in_place(vault: Path) -> None:
    before = (vault / "references/old.md").read_text(encoding="utf-8")

    done = supersede_page(vault, "references/old.md", "references/new.md")

    assert done["superseded"] == "references/old.md"
    assert done["by"] == "references/new.md"
    assert done["previous_target"] == ""
    assert done["lifecycle"] == "superseded"
    text = (vault / "references/old.md").read_text(encoding="utf-8")
    front, body = split_frontmatter(text)
    values = parse_frontmatter(front)
    assert values["superseded_by"] == "[[new]]", "the pointer must be a single quoted wikilink the reader folds to one scalar"
    assert values["lifecycle"] == "superseded"
    assert values["updated"] == done["updated"]
    assert values["tags"] == ["gateway"], "tags survive: search ranks on them"
    assert values["sources"] == ["conversation:2026-12-19"]
    assert values["created"] == "2026-12-01"
    assert values["title"] == "Old gateway"
    assert body == split_frontmatter(before)[1], "the body is untouched"
    assert text.count("superseded_by:") == 1
    assert text.count("lifecycle:") == 1, "lifecycle: draft is replaced, not duplicated"
    assert text.count("updated:") == 1
    assert f'updated: {done["updated"]}' in text, "date keys stay bare: lint matches them unquoted"
    assert "lifecycle: superseded" in text
    assert 'superseded_by: "[[new]]"' in text, "the wikilink brackets are YAML punctuation, so they are quoted"


def test_supersede_adds_fields_to_a_page_that_had_none(vault: Path) -> None:
    (vault / "references/plain.md").write_text(
        "---\ntitle: Plain\nsummary: >-\n  Plain summary.\n---\n\nPlain body.\n", encoding="utf-8"
    )

    done = supersede_page(vault, "references/plain.md", "references/new.md")

    values = parse_frontmatter(split_frontmatter((vault / "references/plain.md").read_text(encoding="utf-8"))[0])
    assert values["superseded_by"] == "[[new]]"
    assert values["lifecycle"] == "superseded"
    assert values["updated"] == done["updated"]
    assert values["title"] == "Plain"
    assert done["previous_target"] == ""


def test_supersede_reports_the_previous_target(vault: Path) -> None:
    _page(vault, "references/latest.md", "Latest gateway")
    supersede_page(vault, "references/old.md", "references/new.md")

    done = supersede_page(vault, "references/old.md", "references/latest.md")

    assert done["previous_target"] == "new"
    values = parse_frontmatter(split_frontmatter((vault / "references/old.md").read_text(encoding="utf-8"))[0])
    assert values["superseded_by"] == "[[latest]]"


def test_supersede_treats_a_serialised_null_pointer_as_no_pointer(vault: Path) -> None:
    """44 real `_raw/` pages carried `superseded_by: null` from a dict dump.

    Reported literally, `previous_target` would tell the agent the page had
    been replaced by something called "null" — and the real pointer it is
    about to write would look like a redirect away from a real predecessor.
    """
    (vault / "references/old.md").write_text(
        (vault / "references/old.md").read_text(encoding="utf-8").replace(
            "lifecycle: draft", "lifecycle: draft\nsuperseded_by: null"
        ),
        encoding="utf-8",
    )

    done = supersede_page(vault, "references/old.md", "references/new.md")

    assert done["previous_target"] == ""
    text = (vault / "references/old.md").read_text(encoding="utf-8")
    assert "superseded_by: null" not in text and text.count("superseded_by:") == 1


def test_supersede_keeps_a_folded_summary_and_multibyte_names(vault: Path) -> None:
    _page(vault, "references/网关.md", "网关")

    done = supersede_page(vault, "references/old.md", "references/网关.md")

    assert done["by"] == "references/网关.md"
    text = (vault / "references/old.md").read_text(encoding="utf-8")
    values = parse_frontmatter(split_frontmatter(text)[0])
    assert values["superseded_by"] == "[[网关]]"
    assert "[[网关]]" in text, "non-ASCII is written literally, not escaped"
    assert values["summary"] == "Old gateway summary."


def test_supersede_refuses_a_missing_replacement_and_writes_nothing(vault: Path) -> None:
    before = (vault / "references/old.md").read_text(encoding="utf-8")

    with pytest.raises(StagingError, match="replacement page does not exist"):
        supersede_page(vault, "references/old.md", "references/missing.md")

    assert (vault / "references/old.md").read_text(encoding="utf-8") == before


def test_supersede_refuses_a_self_replacement(vault: Path) -> None:
    with pytest.raises(StagingError, match="cannot supersede itself"):
        supersede_page(vault, "references/old.md", "references/old.md")


def test_supersede_refuses_a_cycle_through_an_existing_pointer(vault: Path) -> None:
    supersede_page(vault, "references/new.md", "references/old.md")  # new -> old
    before = (vault / "references/old.md").read_text(encoding="utf-8")

    with pytest.raises(StagingError, match="would close a cycle"):
        supersede_page(vault, "references/old.md", "references/new.md")  # old -> new: loop

    assert (vault / "references/old.md").read_text(encoding="utf-8") == before


def test_supersede_refuses_a_cycle_three_pages_long(vault: Path) -> None:
    _page(vault, "references/middle.md", "Middle gateway")
    supersede_page(vault, "references/old.md", "references/middle.md")
    supersede_page(vault, "references/middle.md", "references/new.md")

    with pytest.raises(StagingError, match="cycle through references/new.md"):
        # Closing new -> old makes old -> middle -> new -> old: walking from new
        # reaches new again, and the error names the page that closed the loop.
        supersede_page(vault, "references/new.md", "references/old.md")


def test_supersede_refuses_a_page_without_frontmatter(vault: Path) -> None:
    (vault / "references/bare.md").write_text("# Bare\n\nNo frontmatter.\n", encoding="utf-8")

    with pytest.raises(StagingError, match="no frontmatter"):
        supersede_page(vault, "references/bare.md", "references/new.md")


def test_supersede_refuses_a_missing_page(vault: Path) -> None:
    with pytest.raises(FileNotFoundError):
        supersede_page(vault, "references/missing.md", "references/new.md")


def test_supersede_refuses_pages_outside_the_wiki(vault: Path) -> None:
    (vault / "_raw").mkdir()
    (vault / "_raw/note.md").write_text("---\ntitle: note\n---\n\nraw\n", encoding="utf-8")
    with pytest.raises(StagingError, match="not a wiki page"):
        supersede_page(vault, "_raw/note.md", "references/new.md")


def test_supersede_accepts_a_replacement_that_is_itself_superseded(vault: Path) -> None:
    """A replacement that is itself superseded just lengthens the chain; that is allowed, and the chain stays live."""
    _page(vault, "references/latest.md", "Latest gateway")
    supersede_page(vault, "references/new.md", "references/latest.md")

    done = supersede_page(vault, "references/old.md", "references/new.md")

    assert done["by"] == "references/new.md"


def test_superseded_page_leaves_current_search_but_stays_readable(vault: Path) -> None:
    """The point of the tool: the old claim stops answering, the page itself remains."""
    from obsidian_wiki.graphrag import query

    supersede_page(vault, "references/old.md", "references/new.md")

    result = query(vault, "gateway")
    pages = [candidate["page"] for candidate in result["candidates"]]
    assert "references/old.md" not in pages, "a superseded page must not answer as current"
    assert "references/new.md" in pages
    assert (vault / "references/old.md").is_file(), "the page stays where it was"
    historical = query(vault, "gateway", include_historical=True)
    assert "references/old.md" in [candidate["page"] for candidate in historical["candidates"]]


def test_supersede_output_is_a_lifecycle_the_trust_check_accepts(vault: Path) -> None:
    """The write door and the lint door must agree on what `superseded` is.

    `supersede_page` writes `lifecycle: superseded`; the trust validator kept
    its own list of lifecycles and had no `superseded` in it, so one supersede
    put the vault at `fail` with `invalid lifecycle: superseded` — on a page
    the tool itself had just written correctly. Nothing checked the two
    against each other, which is why it lasted.
    """
    from obsidian_wiki import sources, trust
    from obsidian_wiki.lint import lint_vault

    _page(vault, "references/trusted-old.md", "Trusted old",
          extra="base_confidence: 0.80\nlifecycle: reviewed")
    _page(vault, "references/trusted-new.md", "Trusted new",
          extra="base_confidence: 0.90\nlifecycle: reviewed")

    supersede_page(vault, "references/trusted-old.md", "references/trusted-new.md")

    assert sources.SUPERSEDED_LIFECYCLE in trust.ALLOWED_LIFECYCLES
    from obsidian_wiki import page_writer

    assert page_writer.DRAFT_LIFECYCLE in trust.ALLOWED_LIFECYCLES
    report = lint_vault(vault)
    assert report["findings"]["trust_metadata_errors"] == []
    assert report["findings"]["illegal_lifecycle_transitions"] == []
    # The gate is not vacuous: a lifecycle outside the list is still refused.
    _page(vault, "references/odd.md", "Odd", extra="base_confidence: 0.50\nlifecycle: retired")
    report = lint_vault(vault)
    assert {"page": "references/odd.md", "issue": "invalid lifecycle: retired"} in (
        report["findings"]["trust_metadata_errors"]
    )
