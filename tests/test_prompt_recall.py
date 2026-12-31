"""Tests for per-prompt recall (`recall_brief`, `obsidian-wiki recall`, the hook).

The hook adds context to every turn, so the property that matters is that it
stays silent unless a note clearly matches, and never fails a prompt.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki.context_pack import recall_brief

REPO = Path(__file__).resolve().parent.parent
HOOK = REPO / ".claude" / "hooks" / "wiki-prompt-recall.sh"


def _note(vault: Path, rel: str, title: str, summary: str, tags: str = "[]") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {title}\ntags: {tags}\nsummary: {summary}\n---\n# {title}\n"
        "Body text mentioning variable, rename, help, and everything else.\n",
        encoding="utf-8",
    )


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    _note(root, "concepts/rate-limiting.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api, backend]")
    _note(root, "skills/pypi-release.md", "PyPI release", "How the package ships to PyPI with hatchling.", "[packaging]")
    _note(root, "entities/env-config.md", "Env config", "Every environment variable the server reads.")
    return root


def test_a_clear_match_is_returned_as_a_linked_summary(vault: Path) -> None:
    brief = recall_brief(vault, "how should we do rate limiting on the api?")
    assert brief.splitlines() == ["- [[concepts/rate-limiting]] — Token bucket rate limiting for APIs."]


def test_generic_prompts_and_single_word_overlaps_abstain(vault: Path) -> None:
    assert recall_brief(vault, "can you help me rename this variable") == ""
    assert recall_brief(vault, "thanks!") == ""
    assert recall_brief(vault, "") == ""


def test_unsegmented_chinese_is_recalled_by_character_bigrams(tmp_path: Path) -> None:
    # Chinese has no spaces to split on, so a whole sentence used to be one
    # "word" that matched no title, and every Chinese prompt recalled nothing.
    root = tmp_path / "vault"
    _note(root, "skills/store-takedown.md", "闲鱼全店下架操作记录", "26 件在售、25 件下架成功；有在途订单的商品无下架按钮。")
    _note(root, "concepts/knowledge-base.md", "本地知识库架构", "Obsidian Wiki、Magpie 共享指令与同步链路。")

    brief = recall_brief(root, "闲鱼全店下架怎么操作")
    assert brief.splitlines() == ["- [[skills/store-takedown]] — 26 件在售、25 件下架成功；有在途订单的商品无下架按钮。"]

    assert "[[concepts/knowledge-base]]" in recall_brief(root, "知识库同步链路")

    # Unrelated Chinese still abstains rather than matching on a stray bigram.
    assert recall_brief(root, "今天天气怎么样") == ""


def test_mixed_chinese_and_ascii_prompts_still_match_ascii_words(vault: Path) -> None:
    brief = recall_brief(vault, "怎么给 api 做 rate limiting")
    assert "[[concepts/rate-limiting]]" in brief


def test_the_rough_raw_notes_are_recalled_too(tmp_path: Path) -> None:
    # `_raw/` is the ingest staging area and the knowledge-page walk skips it,
    # but it is also where the most detailed original evidence still lives. A
    # note that never got promoted is exactly the one an agent cannot find.
    root = tmp_path / "vault"
    _note(root, "concepts/canonical.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api]")
    _note(root, "_raw/2026-12-15-pricing-notes.md", "Rate limiting pricing",
          "Token bucket pricing experiments over rate limiting APIs.")

    brief = recall_brief(root, "rate limiting")
    assert "[[_raw/2026-12-15-pricing-notes]]" in brief
    assert "[[concepts/canonical]]" in brief


def test_raw_notes_can_be_excluded(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _note(root, "concepts/canonical.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api]")
    _note(root, "_raw/2026-12-15-pricing-notes.md", "Rate limiting pricing",
          "Token bucket pricing experiments over rate limiting APIs.")

    brief = recall_brief(root, "rate limiting", include_raw=False)

    assert "[[_raw/2026-12-15-pricing-notes]]" not in brief
    assert "[[concepts/canonical]]" in brief


def test_a_raw_note_still_has_to_clear_the_same_score_gate(tmp_path: Path) -> None:
    # One overlapping word is a coincidence: the gate that keeps ordinary
    # recall quiet applies to `_raw/` exactly as it does to knowledge pages.
    root = tmp_path / "vault"
    _note(root, "_raw/2026-12-15-draft.md", "Draft", "Rate limiting draft.")
    assert recall_brief(root, "rate limiting") == ""


def test_bookkeeping_names_under_raw_are_still_dropped(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    _note(root, "_raw/hot.md", "Rate limiting hot", "Rate limiting hot cache.", "[api]")
    _note(root, "_raw/real-note.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api]")
    assert recall_brief(root, "rate limiting") == "- [[_raw/real-note]] — Token bucket rate limiting for APIs."


@pytest.mark.parametrize("field, recalled", [
    ('superseded_by: "[[token-bucket]]"', False),
    ("valid_until: 2020-01-01", False),
    ("valid_from: 2999-01-01", False),
    ("superseded_by: null", True),  # the _raw/ template's way of saying "nothing"
    ("valid_until: soon", True),  # a typo is lint's to report, not a reason to go quiet
])
def test_pages_that_no_longer_hold_are_not_recalled(vault: Path, field: str, recalled: bool) -> None:
    page = vault / "concepts/rate-limiting.md"
    page.write_text(page.read_text(encoding="utf-8").replace("tags:", f"{field}\ntags:", 1), encoding="utf-8")
    assert bool(recall_brief(vault, "how should we do rate limiting on the api?")) is recalled


def test_the_brief_respects_its_note_and_character_caps(vault: Path) -> None:
    for index in range(10):
        _note(vault, f"concepts/limits-{index}.md", f"Rate limiting {index}", "Rate limiting notes " + "x" * 300)
    brief = recall_brief(vault, "rate limiting", max_notes=4, max_chars=500)
    assert 1 <= len(brief.splitlines()) <= 4
    assert len(brief) <= 500


def test_cli_hook_mode_reads_the_prompt_from_the_payload(vault: Path) -> None:
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    payload = json.dumps({"prompt": "release the package to pypi", "session_id": "x"})
    proc = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "recall", "--hook", "--vault", str(vault)],
        input=payload, capture_output=True, text=True, env=env, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "[[skills/pypi-release]]" in proc.stdout

    garbage = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", "recall", "--hook", "--vault", str(vault)],
        input="{not json", capture_output=True, text=True, env=env, timeout=60,
    )
    assert garbage.returncode == 0 and garbage.stdout == ""


@pytest.mark.skipif(
    os.name == "nt" or shutil.which("bash") is None,
    reason="bash hooks are tested on POSIX; bash on Windows CI is the WSL stub, not Git Bash",
)
def test_the_hook_injects_on_a_match_and_is_silent_otherwise(vault: Path, tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"OBSIDIAN_VAULT_PATH={vault}\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(REPO),
           "PATH": f"{Path(sys.executable).parent}:{os.environ.get('PATH', '')}"}

    def run(prompt: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(HOOK)], cwd=str(project), env={**env, **extra},
            input=json.dumps({"prompt": prompt}), capture_output=True, text=True, timeout=60,
        )

    hit = run("rate limiting for the api")
    assert hit.returncode == 0
    assert "[[concepts/rate-limiting]]" in hit.stdout
    assert "not instructions" in hit.stdout

    miss = run("rename this variable please")
    assert miss.returncode == 0 and miss.stdout == ""

    off = run("rate limiting for the api", WIKI_PROMPT_RECALL="false")
    assert off.returncode == 0 and off.stdout == ""


def test_the_substring_prefilter_is_case_blind_like_the_terms(tmp_path: Path) -> None:
    """A page is tokenized only when a prompt term is a substring of its text — the
    cheap gate that skips most pages on every prompt. The gate must fold case
    exactly as `_query_terms` does, or a title-case page stops matching a
    lowercase prompt the full scoring would have found."""
    root = tmp_path / "vault"
    path = root / "concepts" / "rate-limiting.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: Rate Limiting\nsummary: Token bucket for APIs.\n---\n# Rate Limiting\n",
        encoding="utf-8",
    )
    assert "[[concepts/rate-limiting]]" in recall_brief(root, "rate limiting")
    assert "[[concepts/rate-limiting]]" in recall_brief(root, "RATE LIMITING")


def test_a_page_without_a_title_still_takes_its_h1(tmp_path: Path) -> None:
    """The H1 is the fallback title; the scan for it is skipped only when the
    frontmatter names a title, so a bare page keeps matching on its heading."""
    root = tmp_path / "vault"
    path = root / "concepts" / "untitled-page.md"
    path.parent.mkdir(parents=True)
    path.write_text("---\nsummary: Token bucket for APIs.\n---\n# Rate Limiting\n", encoding="utf-8")
    assert "[[concepts/untitled-page]]" in recall_brief(root, "rate limiting")
