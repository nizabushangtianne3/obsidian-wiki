"""Tests for the Python client (`obsidian_wiki.Memory`).

The client exists so a vault can be used as agent memory by importing it,
rather than by shelling out to the CLI on every turn. These tests pin the
ergonomics that makes true: a short constructor, add/search that round-trip,
and per-user scoping that actually isolates.
"""

from __future__ import annotations

import random
import unicodedata
from pathlib import Path

import pytest

from obsidian_wiki import Memory
from obsidian_wiki import memory as mem
from obsidian_wiki.client import MemoryError_, _summary_from, _title_from


@pytest.fixture()
def memory(tmp_path: Path) -> Memory:
    return Memory(str(tmp_path / "brain"), create=True)


def _body_of(text: str) -> str:
    """The page below its frontmatter block: an update keeps the summary it
    was not asked about, so only the body shows what the write replaced."""
    return text.split("\n---\n", 1)[1] if text.startswith("---\n") else text


# --------------------------------------------------------------------------
# construction
# --------------------------------------------------------------------------


def test_create_scaffolds_a_usable_vault(tmp_path: Path) -> None:
    vault = tmp_path / "brain"
    client = Memory(str(vault), create=True)
    assert vault.is_dir()
    assert client.status()["migrated"] is True  # born adopted, so sync works


def test_a_missing_vault_says_how_to_fix_it(tmp_path: Path) -> None:
    with pytest.raises(MemoryError_) as excinfo:
        Memory(str(tmp_path / "nope"))
    assert "create=True" in str(excinfo.value)


def test_no_vault_configured_is_a_clear_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    with pytest.raises(MemoryError_) as excinfo:
        Memory()
    assert "obsidian-wiki setup" in str(excinfo.value)


def test_env_var_configures_the_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "brain"
    Memory(str(vault), create=True)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(vault))
    assert Memory().vault == vault.resolve()


def test_a_dot_env_up_the_tree_configures_the_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "brain"
    Memory(str(vault), create=True)
    project = tmp_path / "project" / "nested"
    project.mkdir(parents=True)
    (tmp_path / "project" / ".env").write_text(f"OBSIDIAN_VAULT_PATH={vault}\n", encoding="utf-8")
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(project)
    assert Memory().vault == vault.resolve()


def test_an_empty_dot_env_vault_blocks_the_global_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project that says "no vault here" must not have its writes land in the
    global one. The CLI already refused; the client used to walk past the line."""
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("OBSIDIAN_VAULT_PATH=\n", encoding="utf-8")
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(project)
    with pytest.raises(MemoryError_, match="sets OBSIDIAN_VAULT_PATH to empty"):
        Memory()


def test_a_named_vault_configures_the_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`@name` reads the same `config.<name>` file the CLI does, so
    `mcp --vault @work` and `Memory("@work")` are one vault. The client used to
    take it as a path."""
    from obsidian_wiki import cli

    vault = tmp_path / "work"
    Memory(str(vault), create=True)
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", config_dir)
    (config_dir / "config.work").write_text(f'OBSIDIAN_VAULT_PATH="{vault}"\n', encoding="utf-8")

    assert Memory("@work").vault == vault.resolve()
    with pytest.raises(MemoryError_, match="No vault is '@nobody'"):
        Memory("@nobody")
    with pytest.raises(MemoryError_, match="No vault is '@bad name!'"):
        Memory("@bad name!")


# --------------------------------------------------------------------------
# add / search — the round trip that has to work
# --------------------------------------------------------------------------


def test_add_then_search_finds_it(memory: Memory) -> None:
    """The contract a memory layer lives or dies on."""
    added = memory.add("Postgres was chosen over MySQL for partial index support.")
    hits = memory.search("postgres")
    assert hits, "a page added a moment ago must be findable"
    assert hits[0]["path"] == added["path"]
    assert hits[0]["path"].endswith(".md")


def test_search_returns_a_fetchable_path(memory: Memory) -> None:
    """graphrag calls the key `page`; reading it as `path` returned nothing."""
    memory.add("The parser uses recursive descent.", title="Parser design")
    hit = memory.search("parser")[0]
    assert memory.get(hit["path"]).startswith("---")


def test_search_keeps_body_evidence_for_a_multi_term_direct_query(memory: Memory) -> None:
    memory.add(
        "PostgreSQL backups run nightly at 02:00 and are retained for thirty days.",
        title="PostgreSQL backup schedule and retention policy",
    )

    hit = memory.search("What is the PostgreSQL backup schedule and retention policy?")[0]

    assert hit["should_read"] is True


def test_search_does_not_claim_a_weak_candidate_needs_no_body_read(memory: Memory) -> None:
    memory.add("Partial indexes are a PostgreSQL feature.", title="PostgreSQL partial indexes")

    hit = memory.search("postgres nonexistent")[0]

    assert hit["should_read"] is False


def test_search_includes_raw_notes_by_default(memory: Memory) -> None:
    raw = memory.vault / "_raw" / "private-repository-sync.md"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(
        "---\n"
        "title: 知识库私有仓库同步\n"
        "summary: 知识库从仅本地改成私有仓库自动备份的完整落地步骤\n"
        "---\n"
        "知识库从仅本地改成私有仓库自动备份的完整落地步骤。\n",
        encoding="utf-8",
    )

    hits = memory.search("知识库私有仓库同步的完整落地步骤是什么")

    assert hits[0]["path"] == "_raw/private-repository-sync.md"


def test_add_accepts_openai_shaped_messages(memory: Memory) -> None:
    result = memory.add(
        [{"role": "user", "content": "we use pytest"},
         {"role": "assistant", "content": "noted, with fixtures"}],
        title="Testing setup",
    )
    body = memory.get(result["path"])
    assert "**user:** we use pytest" in body
    assert "**assistant:** noted, with fixtures" in body


def test_add_derives_a_short_filename_safe_title(memory: Memory) -> None:
    result = memory.add(
        "Postgres was chosen over MySQL because partial indexes matter here, "
        "and the predicate cannot be expressed otherwise."
    )
    assert len(Path(result["path"]).stem) <= 60
    assert "..." not in result["path"]


def test_an_explicit_title_wins(memory: Memory) -> None:
    result = memory.add("Some long rambling body text about databases.", title="DB choice")
    assert result["path"] == "references/db-choice.md"
    assert result["title"] == "DB choice"


def test_rewriting_a_title_updates_and_preserves_created(memory: Memory) -> None:
    first = memory.add("Version one.", title="Note")
    memory.add("Version two.", title="Note")
    body = memory.get(first["path"])
    assert "Version two." in _body_of(body) and "Version one." not in _body_of(body)
    assert f"created: {first['created']}" in body


@pytest.mark.parametrize("first, second, paths", [
    ("데이터베이스 선택", "로그인 정책", ["데이터베이스-선택", "로그인-정책"]),
    ("資料庫選擇", "登入政策", ["資料庫選擇", "登入政策"]),
    ("JWT 만료 정책", "JWT 저장 위치", ["jwt-만료-정책", "jwt-저장-위치"]),
    ("की", "का", ["की", "का"]),  # differ only in a combining vowel sign
    ("Café", "Cafè", ["café", "cafè"]),
])
def test_non_ascii_titles_get_their_own_page(memory: Memory, first: str, second: str, paths: list) -> None:
    """Each pair used to share one name (`note.md`, `jwt.md`, `caf.md`), so the second silently replaced the first."""
    one = memory.add("Page one.", title=first)
    two = memory.add("Page two.", title=second)
    assert [one["path"], two["path"]] == [f"references/{stem}.md" for stem in paths]
    assert "Page one." in memory.get(one["path"])
    assert "Page two." in memory.get(two["path"])


def test_titles_without_a_letter_or_digit_get_their_own_page(memory: Memory) -> None:
    rocket, party = memory.add("Page one.", title="🚀"), memory.add("Page two.", title="🎉")
    assert rocket["path"] != party["path"]
    assert "Page one." in memory.get(rocket["path"])
    assert memory.add("Page three.", title="🚀")["path"] == rocket["path"]


@pytest.mark.parametrize("titles", [
    ("C++", "C#"),
    ("C#", "C++"),
    ("C", "C++", "C#"),
    ("C#", "C", "C++"),
    ("로그인++", "로그인#", "로그인"),
    ("資料+", "資料#"),
    ("x" * 60 + " one", "x" * 60 + " two"),  # the a-z0-9 slug cuts an ASCII name at 60
])
def test_titles_that_shorten_to_one_name_keep_their_own_page(memory: Memory, titles: tuple) -> None:
    """The second one used to replace the first, and the call still reported success."""
    paths = {title: memory.add(f"First {n}.", title=title)["path"] for n, title in enumerate(titles)}
    assert len({path.lower() for path in paths.values()}) == len(titles)
    for n, title in enumerate(titles):
        assert f"First {n}." in memory.get(paths[title])
    for n, title in enumerate(titles):  # an update stays on the page of that title
        assert memory.add(f"Second {n}.", title=title)["path"] == paths[title]
    for n, title in enumerate(titles):
        assert f"Second {n}." in memory.get(paths[title])
    assert len(list((memory.vault / "references").glob("*.md"))) == len(titles)


def test_a_page_keeps_its_name_after_the_other_one_is_gone(memory: Memory) -> None:
    first, second = memory.add("Page one.", title="C++"), memory.add("Page two.", title="C#")
    assert (first["path"], second["path"]) == ("references/c.md", "references/c-951a4d36.md")
    (memory.vault / first["path"]).unlink()
    assert memory.add("Page two again.", title="C#")["path"] == second["path"]
    assert memory.add("Page one again.", title="C++")["path"] == first["path"]


def test_a_title_that_reads_like_another_titles_digest_name_keeps_its_own_page(memory: Memory) -> None:
    """`c-951a4d36` is a plain name for the title that spells it, and `C#`'s
    digest name. Neither may land on the other's page."""
    plus = memory.add("C plus plus page.", title="C++")
    literal = memory.add("Page about a file named c-951a4d36.", title="c-951a4d36")
    sharp = memory.add("C sharp page.", title="C#")
    assert (plus["path"], literal["path"], sharp["path"]) == (
        "references/c.md", "references/c-951a4d36.md", "references/c-951a4d36-2.md",
    )
    assert memory.add("C sharp page again.", title="C#")["path"] == sharp["path"]
    for result, text in ((plus, "C plus plus"), (literal, "named c-951a4d36"), (sharp, "C sharp page again")):
        assert text in memory.get(result["path"])
    # The other order: `C#` takes the plain `c.md`, the literal title takes
    # its own plain name, and neither is ever sent to the other's page.
    other = Memory(str(memory.vault.parent / "other"), create=True)
    sharp, literal = other.add("C sharp page.", title="C#"), other.add("Named c-951a4d36.", title="c-951a4d36")
    assert (sharp["path"], literal["path"]) == ("references/c.md", "references/c-951a4d36.md")


def test_random_titles_get_one_page_per_title_key_and_keep_it(memory: Memory) -> None:
    """The hand-written cases above sample this invariant; a seeded sweep
    covers the names in between. One page per title key, every update lands
    on it, and no page ever carries another key's text."""
    from obsidian_wiki.page_names import _title_key

    rng = random.Random(20261225)
    alphabet = "cC+xX# .-_/{}한글漢字" + "9" * 8
    titles = []
    while len(titles) < 300:
        title = " ".join("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 14))).split())
        if title and title not in titles:
            titles.append(title)
    paths = {title: memory.add(f"first {n}.", title=title, sync=False)["path"] for n, title in enumerate(titles)}
    by_key: dict[str, list[int]] = {}
    for n, title in enumerate(titles):
        by_key.setdefault(_title_key(title), []).append(n)
    assert len(set(paths.values())) == len(by_key), "two title keys share one page"
    for members in by_key.values():
        assert len({paths[titles[n]] for n in members}) == 1, "one title key, two pages"
    for n, title in enumerate(titles):
        assert memory.add(f"second {n}.", title=title, sync=False)["path"] == paths[title], "an update moved"
    for members in by_key.values():
        body = _body_of(memory.get(paths[titles[members[0]]]))
        assert f"second {members[-1]}." in body and "first" not in body


@pytest.mark.parametrize("title, stem", [
    ("DB choice", "db-choice"),
    ("C++ / Rust: a_b", "c-rust-a-b"),
    ("???", "note"),
    ("x" * 70, "x" * 60),
    ("Kafka — “offsets”…", "kafka-offsets"),  # typographic punctuation only
    ("❤️ Launch 1️⃣", "launch-1"),  # emoji carry a combining variation selector
])
def test_names_that_were_already_ascii_do_not_change(memory: Memory, title: str, stem: str) -> None:
    assert memory.add("Body.", title=title)["path"] == f"references/{stem}.md"


@pytest.mark.parametrize("title, stem", [
    ("葛\U000e0100城", "葛城"),        # ideographic variation sequence
    ("ᠠ\u180bᠨ\u180f", "ᠠᠨ"),        # Mongolian free variation selectors
    ("漢\ufe00字", "漢字"),
])
def test_variation_selectors_are_left_out_of_the_name(memory: Memory, title: str, stem: str) -> None:
    """They are invisible and only choose a glyph, so both spellings are one page."""
    assert memory.add("Body.", title=title)["path"] == f"references/{stem}.md"
    assert memory.add("Body.", title=stem)["path"] == f"references/{stem}.md"


def test_composed_and_decomposed_titles_are_one_page(memory: Memory) -> None:
    """macOS hands out file names, and so titles, in decomposed form (NFD)."""
    title = "로그인 Café"
    first = memory.add("Version one.", title=unicodedata.normalize("NFD", title))
    second = memory.add("Version two.", title=unicodedata.normalize("NFC", title))
    assert first["path"] == second["path"] == "references/로그인-café.md"


@pytest.mark.parametrize("char", ["가", "𠀀"])  # 3 and 4 bytes in UTF-8
def test_long_non_ascii_titles_fit_a_file_name_and_stay_apart(memory: Memory, char: str) -> None:
    one = memory.add("Page one.", title=char * 200 + " 하나")
    two = memory.add("Page two.", title=char * 200 + " 둘")
    assert one["path"] != two["path"]
    for page, body in ((one, "Page one."), (two, "Page two.")):
        name = Path(page["path"]).name
        assert len(name.encode("utf-8")) <= 200 and name.startswith(char * 40)
        assert body in memory.get(page["path"])


def test_a_non_ascii_title_cannot_leave_its_folder(memory: Memory) -> None:
    path = memory.add("Body.", title='../../가\\나:*?"<>|\x00\n\u202e..／다')["path"]
    assert path == "references/가-나-다.md"


def test_a_page_saved_under_its_old_ascii_name_is_still_updated(memory: Memory) -> None:
    """Before non-ASCII letters were kept, this title was written to `jwt.md`."""
    old = memory.vault / "references" / "jwt.md"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("---\ntitle: JWT 저장 위치\ncreated: 2020-01-02\n---\n\nOld body.\n", encoding="utf-8")

    other = memory.add("Expiry.", title="JWT 만료 정책")  # another title: leaves jwt.md alone
    assert other["path"] == "references/jwt-만료-정책.md"
    assert "Old body." in old.read_text(encoding="utf-8")

    same = memory.add("New body.", title="JWT 저장 위치")
    assert (same["path"], same["created"]) == ("references/jwt.md", "2020-01-02")
    assert "New body." in old.read_text(encoding="utf-8")


def test_an_old_ascii_name_is_still_updated_when_another_title_has_the_plain_name(memory: Memory) -> None:
    """The plain name is taken by another title, so the page under it stays the
    one it always was: an update to the title it was written for lands there
    instead of forking a new page beside it."""
    old = memory.vault / "references" / "note.md"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("---\ntitle: 로그인#\n---\n\nOld body.\n", encoding="utf-8")
    plain = memory.add("Plain.", title="로그인")["path"]
    assert memory.add("New body.", title="로그인#")["path"] == "references/note.md"
    assert "New body." in old.read_text(encoding="utf-8")
    assert "Plain." in memory.get(plain)


@pytest.mark.parametrize("first, second", [
    ("What's new?", "What’s New"),
    ("Kafka: offsets", "Kafka - Offsets."),
    ("🚀 Launch", "Launch"),
    ("\"Quoted\" title", "Quoted title"),
    ("[Draft] plan", "Draft plan"),
    ("Line one\nline two", "Line one line two"),
])
def test_case_and_punctuation_still_do_not_make_a_new_page(memory: Memory, first: str, second: str) -> None:
    path = memory.add("Version one.", title=first)["path"]
    assert memory.add("Version two.", title=second)["path"] == path
    assert memory.add("Version three.", title=first)["path"] == path


@pytest.mark.parametrize("name, text", [
    ("c.md", "---\ntitle: C\n---\n\nBy hand.\n"),
    ("C.md", "By hand.\n"),  # no title; on macOS and Windows `c.md` is this same file
    ("c-951a4d36.md", "By hand.\n"),  # the name `C#` gets when `c.md` is taken
])
def test_a_page_made_by_hand_is_not_replaced_by_another_title(memory: Memory, name: str, text: str) -> None:
    page = memory.vault / "references" / name
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(text, encoding="utf-8")
    memory.add("Plus.", title="C++")
    written = memory.add("Sharp.", title="C#")["path"]
    assert page.read_text(encoding="utf-8") == text
    assert "Sharp." in memory.get(written)


def test_a_page_without_a_title_is_still_updated_by_its_file_name(memory: Memory) -> None:
    page = memory.vault / "references" / "db-choice.md"
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("Old body.\n", encoding="utf-8")
    assert memory.add("New body.", title="DB choice")["path"] == "references/db-choice.md"


def test_add_refuses_empty_content(memory: Memory) -> None:
    for empty in ("", "   ", []):
        with pytest.raises(MemoryError_):
            memory.add(empty)


def test_add_reconciles_the_index(memory: Memory) -> None:
    memory.add("A fact.", title="Fact one")
    assert "fact-one" in (memory.vault / "index.md").read_text(encoding="utf-8")


def test_categories_are_honoured_and_validated(memory: Memory) -> None:
    assert memory.add("x", title="C", category="concepts")["path"] == "concepts/c.md"
    with pytest.raises(mem.MemoryError_):
        memory.add("x", title="C", category="../escape")


def test_get_refuses_to_escape_the_vault(memory: Memory) -> None:
    with pytest.raises(MemoryError_) as excinfo:
        memory.get("../../etc/passwd")
    assert "escapes the vault" in str(excinfo.value)


def test_context_returns_a_bounded_pack(memory: Memory) -> None:
    memory.add("Postgres supports partial indexes.", title="Postgres")
    pack = memory.context("postgres", budget=2000)
    assert "Postgres" in pack


def test_context_supports_temporal_filtering(memory: Memory) -> None:
    pages = memory.vault / "concepts"
    pages.mkdir(exist_ok=True)
    (pages / "old-postgres.md").write_text("""---
title: Postgres legacy
summary: The old Postgres policy.
valid_until: 2026-03-31
---
Legacy policy.
""", encoding="utf-8")
    (pages / "current-postgres.md").write_text("""---
title: Postgres current
summary: The current Postgres policy.
valid_from: 2026-04-01
---
Current policy.
""", encoding="utf-8")

    current = memory.context("postgres", as_of="2026-06-01")
    then = memory.context("postgres", as_of="2026-01-15")
    historical = memory.context("postgres", as_of="2026-06-01", include_historical=True)

    assert "Postgres current" in current and "Postgres legacy" not in current
    assert "Postgres legacy" in then and "Postgres current" not in then
    assert "Postgres current" in historical and "Postgres legacy" in historical


def test_context_can_include_or_exclude_raw_evidence(memory: Memory) -> None:
    raw = memory.vault / "_raw"
    raw.mkdir(exist_ok=True)
    (raw / "postgres-incident.md").write_text("""---
title: Postgres incident
summary: Postgres index rollout original evidence.
---
Original evidence.
""", encoding="utf-8")

    included = memory.context("postgres", include_raw=True)
    excluded = memory.context("postgres", include_raw=False)

    assert "Postgres incident" in included
    assert "Evidence: raw" in included
    assert "Postgres incident" not in excluded


# --------------------------------------------------------------------------
# person-shaped memory
# --------------------------------------------------------------------------


def test_remember_and_forget(memory: Memory) -> None:
    fact = memory.remember("stack", "Python, FastAPI", confidence=0.9)
    assert fact["value"] == "Python, FastAPI"
    assert memory.profile()[0]["key"] == "stack"
    assert memory.forget("stack") is True
    assert memory.profile() == []


def test_remember_replaces_rather_than_duplicating(memory: Memory) -> None:
    memory.remember("editor", "vim")
    memory.remember("editor", "neovim", confidence=0.95)
    assert [f["value"] for f in memory.profile()] == ["neovim"]


def test_todo_lifecycle(memory: Memory) -> None:
    todo = memory.todo("Ship the parser", origin="projects/p.md")
    assert memory.todos()[0]["id"] == todo["id"]
    memory.close_todo(todo["id"])
    assert memory.todos() == []
    assert memory.todos(include_closed=True)[0]["status"] == "done"


def test_recap_gathers_everything_a_new_session_needs(memory: Memory) -> None:
    memory.remember("stack", "Python")
    memory.todo("Ship the parser")
    memory.add("A page.", title="Page")
    recap = memory.recap()
    assert "stack" in recap and "Ship the parser" in recap and "MEMORY_ADD" in recap


# --------------------------------------------------------------------------
# scoping — the multi-tenancy the vector stores put in every call
# --------------------------------------------------------------------------


def test_user_id_isolates_profiles(tmp_path: Path) -> None:
    owner = Memory(str(tmp_path / "brain"), create=True)
    alice = Memory(str(tmp_path / "brain"), user_id="alice")
    bob = Memory(str(tmp_path / "brain"), user_id="bob")

    owner.remember("stack", "Python")
    alice.remember("stack", "Go")
    bob.remember("stack", "Rust")

    assert owner.profile()[0]["value"] == "Python"
    assert alice.profile()[0]["value"] == "Go"
    assert bob.profile()[0]["value"] == "Rust"
    assert sorted(owner.scopes()) == ["alice", "bob"]


def test_user_id_isolates_todos_and_recap(tmp_path: Path) -> None:
    alice = Memory(str(tmp_path / "brain"), create=True, user_id="alice")
    bob = Memory(str(tmp_path / "brain"), user_id="bob")
    alice.todo("Alice's thread")
    bob.todo("Bob's thread")
    assert [t["text"] for t in alice.todos()] == ["Alice's thread"]
    assert "Bob's thread" not in alice.recap()
    assert "Alice's thread" not in bob.recap()


def test_pages_are_shared_across_scopes(tmp_path: Path) -> None:
    """Knowledge is a shared brain; only memory *about a person* is scoped."""
    alice = Memory(str(tmp_path / "brain"), create=True, user_id="alice")
    bob = Memory(str(tmp_path / "brain"), user_id="bob")
    alice.add("Partial indexes are a Postgres feature.", title="Partial indexes")
    assert bob.search("partial indexes")[0]["title"] == "Partial indexes"


def test_a_per_call_user_id_overrides_the_default(tmp_path: Path) -> None:
    client = Memory(str(tmp_path / "brain"), create=True, user_id="alice")
    client.remember("stack", "Go")
    client.remember("stack", "Rust", user_id="bob")
    assert client.profile()[0]["value"] == "Go"
    assert client.profile(user_id="bob")[0]["value"] == "Rust"


def test_a_scope_can_never_escape_the_meta_directory(tmp_path: Path) -> None:
    """A user_id arrives from a request in a server deployment."""
    for hostile in ("../../etc/passwd", "a/b", "..", "x" * 100):
        with pytest.raises(mem.MemoryError_) as excinfo:
            Memory(str(tmp_path / "brain"), create=True, user_id=hostile)
        assert excinfo.value.code == "bad_scope"


def test_scoped_files_are_readable_markdown(tmp_path: Path) -> None:
    """The differentiator: a human opens this in Obsidian and edits it."""
    alice = Memory(str(tmp_path / "brain"), create=True, user_id="alice")
    alice.remember("stack", "Go")
    path = tmp_path / "brain" / "_meta" / "profile.alice.md"
    assert path.is_file()
    assert "| stack | Go |" in path.read_text(encoding="utf-8")


# --------------------------------------------------------------------------
# sync
# --------------------------------------------------------------------------


def test_sync_degrades_on_an_unmigrated_vault(tmp_path: Path) -> None:
    vault = tmp_path / "brain"
    client = Memory(str(vault), create=True)
    (vault / "index.md").write_text("# Hand written\n", encoding="utf-8")
    (vault / mem.ADOPTED_REL).unlink()
    result = client.sync("INGEST", source="x.md")
    assert result["log_line"], "the append-only log write must still land"
    assert "migrate" in result["skipped"]
    assert (vault / "index.md").read_text(encoding="utf-8") == "# Hand written\n"


def test_sync_scans_pages_once(tmp_path: Path) -> None:
    """The batched `add(sync=False)` path rebuilds index and hot under one lock.

    That operation must not pay for the same page scan twice.
    """
    memory = Memory(str(tmp_path / "brain"), create=True)
    memory.add("First.", title="First", sync=False)
    original_scan = mem.scan_pages
    calls = []

    def scan_once(vault: Path):
        calls.append(vault)
        return original_scan(vault)

    mem.scan_pages = scan_once
    try:
        result = memory.sync("BULK")
    finally:
        mem.scan_pages = original_scan

    assert calls == [memory.vault], "client.sync used duplicate page scans"
    assert result["pages"] == 1


def test_title_helper_stays_short_and_marks_truncation() -> None:
    assert _title_from("Short one.") == "Short one"
    long = _title_from("one two three four five six seven eight nine ten eleven")
    assert long.endswith("...") and len(long) <= 51


def test_summary_derivation_skips_headings_and_ends_a_chinese_sentence() -> None:
    """A note that opened with `## 结论` used to be summarised as exactly that,
    and a Chinese body as its first 180 characters; search ranks on the summary."""
    assert _summary_from("## 结论\n\n- 用 cargo clippy 审计：unwrap 45。其余略。") == "用 cargo clippy 审计：unwrap 45。"
    assert _summary_from("First sentence. Second sentence.") == "First sentence."
    assert _summary_from("3.14 is not the end. This is.") == "3.14 is not the end."
    assert _summary_from("## 只有标题\n") == ""
    long = _summary_from("word " * 100)
    assert long.endswith("...") and len(long) <= 183


def test_a_new_page_is_born_a_draft_and_a_later_update_never_demotes_it(memory: Memory) -> None:
    """Creation is the only moment the state machine sets `draft`, so the write
    door stamps it on a header that names none; before, every page it wrote
    lacked a key lint asks for. The author's own value wins, on a new page and
    on an update, and a person's `reviewed` survives a body-only update."""
    from obsidian_wiki.lint import lint_vault
    from obsidian_wiki.memory import parse_frontmatter
    from obsidian_wiki.vault import split_frontmatter

    header = lambda text: parse_frontmatter(split_frontmatter(text)[0])

    born = memory.add("First body.", title="Raft", category="concepts",
                      tags=["distributed"], sources=["paper:raft"], summary="Consensus.")["path"]
    front = header(memory.get(born))
    assert (front["lifecycle"], front["lifecycle_changed"]) == ("draft", front["updated"])
    # An update that names none of tags, sources and summary keeps all three:
    # this door used to rewrite the whole header and wipe them.
    memory.add("Second body.", title="Raft", category="concepts")
    front = header(memory.get(born))
    assert (front["tags"], front["sources"], front["summary"]) == (["distributed"], ["paper:raft"], "Consensus.")
    assert "Second body." in _body_of(memory.get(born)) and "First body." not in _body_of(memory.get(born))
    # `base_confidence` is the author's estimate to send; lifecycle is no longer what lint misses.
    missing = {item["page"]: item["missing"] for item in lint_vault(memory.vault)["findings"]["confidence_missing_fields"]}
    assert missing == {born: ["base_confidence"]}

    own = memory.add("---\ntitle: Paxos\nlifecycle: reviewed\n---\nBody.", title="Paxos", category="concepts")["path"]
    assert header(memory.get(own))["lifecycle"] == "reviewed" and "lifecycle_changed" not in header(memory.get(own))

    (memory.vault / "concepts" / "two-phase.md").write_text(
        "---\ntitle: Two-phase\nlifecycle: reviewed\nlifecycle_changed: 2026-12-20\n---\n\nOld.\n", encoding="utf-8")
    assert memory.add("New body.", title="Two-phase", category="concepts")["path"] == "concepts/two-phase.md"
    front = header(memory.get("concepts/two-phase.md"))
    assert (front["lifecycle"], front["lifecycle_changed"]) == ("reviewed", "2026-12-20")
    report = lint_vault(memory.vault)["findings"]
    assert report["trust_metadata_errors"] == [] and report["illegal_lifecycle_transitions"] == []
