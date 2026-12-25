"""Every SKILL.md must open with frontmatter an agent can actually load.

A skill is chosen by its ``description`` — the agents index skills by name and
match the description against the user's request — so a malformed header does
not degrade the skill, it hides it: a ``name`` that drifted from the folder
name, an uppercase character a stricter loader rejects, or an empty
description leaves the skill undiscoverable while everything else still
installs. This reads every bundled ``SKILL.md`` the same way the installers
copy it and checks the three things every consumer relies on.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from obsidian_wiki.cli import skills_dir
from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.vault import split_frontmatter

# The folder name doubles as the skill's identifier in links and docs; the
# pattern is the one Claude-style skill loaders document (lowercase letters,
# digits and hyphens, 1–64 characters).
_FOLDER = re.compile(r"^[a-z0-9-]{1,64}$")


def _skill_files() -> list[Path]:
    directory = skills_dir()
    assert directory is not None, "skills_dir() must resolve for the gate to run"
    return sorted(directory.glob("*/SKILL.md"))


def _frontmatter(path: Path) -> dict:
    return parse_frontmatter(split_frontmatter(path.read_text(encoding="utf-8"))[0])


def test_every_skill_folder_has_a_readable_manifest() -> None:
    directories = skills_dir()
    folders = sorted(p.name for p in directories.iterdir() if p.is_dir())
    manifests = {path.parent.name for path in _skill_files()}
    assert set(folders) == manifests, "every skill folder must ship a SKILL.md"


@pytest.mark.parametrize("path", _skill_files(), ids=lambda p: p.parent.name)
def test_skill_header_matches_the_loader_contract(path: Path) -> None:
    folder = path.parent.name
    header = _frontmatter(path)
    assert folder == header.get("name"), f"{folder}/SKILL.md: name {header.get('name')!r} != folder"
    assert _FOLDER.match(folder), f"{folder} is not a valid skill name"
    description = header.get("description")
    assert isinstance(description, str) and description.strip(), f"{folder} has no description"
    assert len(description) <= 1024, f"{folder}'s description is {len(description)} chars (limit 1024)"


def test_the_gate_catches_a_header_that_hides_the_skill(tmp_path: Path) -> None:
    """Positive control: a drifted name and an empty description must fail."""
    skill = tmp_path / "Other" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("---\nname: wrong-name\ndescription: \n---\n", encoding="utf-8")
    header = _frontmatter(skill)
    assert skill.parent.name != header["name"]
    assert not header["description"].strip()
