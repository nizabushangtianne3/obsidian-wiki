"""A page never gets a name Windows opens as a device.

`concepts/con.md` is the console on Windows: a write reports success and the
page never lands, and a read blocks. The names are refused one way on every
platform, so a vault made on a Mac stays in step with its Windows copy.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from obsidian_wiki import page_names, page_writer
from obsidian_wiki.page_names import is_device_name, page_path, page_stem
from obsidian_wiki.staging import StagingError, resolve_in_vault

DEVICES = ["con", "prn", "aux", "nul", "com1", "com9", "lpt1", "lpt9", "com¹", "lpt²"]
LOOKALIKES = ["console", "con-1", "conx", "com0", "com10", "lpt0", "aux-tools", "nulled", "prune", "untitled"]


@pytest.mark.parametrize("name", DEVICES)
def test_a_device_name_gets_a_digest_suffix_whatever_its_case(name: str) -> None:
    for title in (name, name.upper(), name.capitalize()):
        stem = page_stem(title, name)
        assert stem == f"{name}-{stem.rsplit('-', 1)[1]}"
        assert len(stem) == len(name) + 1 + 8  # the digest is 8 hex characters
        assert not is_device_name(stem)
        assert page_stem(title, name) == stem  # the same title finds the same page again


@pytest.mark.parametrize("name", LOOKALIKES)
def test_a_lookalike_keeps_its_name(name: str) -> None:
    assert page_stem(name, name) == name
    assert not is_device_name(name)


def test_the_device_test_is_on_the_part_before_the_first_dot_as_windows_does_it() -> None:
    for name in ("con.md", "AUX.md", "com1.notes.md", "con.x.md", "con .md"):
        assert is_device_name(name), name
    for name in ("console.md", "con-abc12345.md", "con-", "com0.md", "conin$.md", ""):
        assert not is_device_name(name), name


def test_page_path_never_probes_a_device_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    probed: list[str] = []
    real = page_names._has_title
    (tmp_path / "concepts").mkdir()  # with the folder present, Windows really opens the device on a read

    def spy(page: Path, title: str) -> bool:
        probed.append(page.name)
        return False if is_device_name(page.name) else real(page, title)  # never the console

    monkeypatch.setattr(page_names, "_has_title", spy)
    for title in ("Con", "NUL", "Aux"):
        rel = page_path(tmp_path, "concepts", title, title.lower())
        assert not is_device_name(Path(rel).name)
        assert Path(rel).name.startswith(f"{title.lower()}-")
    assert not any(is_device_name(name) for name in probed), probed
    # The plain name of another title is still consulted when it is an ordinary name.
    (tmp_path / "concepts" / "console.md").write_text("---\ntitle: Console\n---\n", encoding="utf-8")
    assert page_path(tmp_path, "concepts", "Console", "console") == "concepts/console.md"
    assert "console.md" in probed


def test_a_page_titled_nul_lands_on_disk_and_reads_back(tmp_path: Path) -> None:
    """Before the rule the page was `nul.md`: on Windows the write went to the bit bucket."""
    (tmp_path / "concepts").mkdir()
    rel = page_path(tmp_path, "concepts", "NUL", "nul")
    page = tmp_path / rel
    page.write_text("kept", encoding="utf-8")
    assert page.read_text(encoding="utf-8") == "kept"
    assert page.name in {entry.name for entry in page.parent.iterdir()}
    assert rel == f"concepts/nul-{page_names._digest('NUL')}.md"


def test_a_category_never_becomes_a_device_folder() -> None:
    assert not is_device_name(page_writer._category_slug("con"))
    assert not is_device_name(page_writer._category_slug("AUX"))
    assert page_writer._category_slug("console") == "console"


@pytest.mark.parametrize("rel", [
    "con.md", "concepts/con.md", "concepts/AUX.md", "com1.md", "lpt³.md", "concepts/con/page.md", r"concepts\nul.md",
])
def test_resolve_in_vault_refuses_a_device_name_before_touching_the_file_system(tmp_path: Path, rel: str) -> None:
    with pytest.raises(StagingError, match="device"):
        resolve_in_vault(tmp_path, rel)


@pytest.mark.parametrize("rel", ["concepts/console.md", "concepts/con-abc12345.md", "com0.md"])
def test_resolve_in_vault_still_accepts_lookalikes(tmp_path: Path, rel: str) -> None:
    assert resolve_in_vault(tmp_path, rel) == (tmp_path / rel).resolve()


def test_an_explicit_device_path_is_a_write_rejection_not_a_lost_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(page_writer, "VAULT", tmp_path)
    with pytest.raises(page_writer.WriteRejected) as caught:
        page_writer._resolve("concepts/con.md")
    assert caught.value.status_code == 400
    assert "device" in caught.value.detail
