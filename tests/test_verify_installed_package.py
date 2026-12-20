"""Tests for scripts/verify_installed_package.py.

The script exists because syncing only `obsidian_wiki/*.py` leaves the
force-included skills, hooks and bootstrap files a release behind. Its whole
value is that the mapping comes from pyproject.toml rather than a second
hand-written list, so that is what these tests pin.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import shutil
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_installed_package.py"


def _load():
    spec = importlib.util.spec_from_file_location("verify_installed_package", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestVerifyInstalledPackage:
    def test_mapping_is_read_from_pyproject_not_duplicated(self) -> None:
        module = _load()
        mapping = module._force_includes()
        # Extract the same section independently, so the test does not just
        # restate the script's own parser.
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        section = re.search(
            r"^\[tool\.hatch\.build\.targets\.wheel\.force-include\]\s*$(.*?)(?=^\[|\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        ).group(1)
        expected = dict(
            re.findall(r'^"([^"]+)"\s*=\s*"([^"]+)"\s*$', section, re.MULTILINE)
        )
        assert mapping == expected
        # The whole point: these are the files a .py-only sync would miss.
        assert mapping["skills"] == "obsidian_wiki/_data/skills"
        assert ".claude/hooks/wiki-session-recap.sh" in mapping
        # The script itself ships in _data/scripts, so it must be covered too.
        assert mapping["scripts"] == "obsidian_wiki/_data/scripts"

    def test_reports_a_stale_file_and_passes_when_synced(self, tmp_path: Path) -> None:
        module = _load()
        source = tmp_path / "src" / "skills"
        installed = tmp_path / "installed"
        (source / "alpha").mkdir(parents=True)
        (source / "alpha" / "SKILL.md").write_text("new\n", encoding="utf-8")
        stale = installed / "skills" / "alpha"
        stale.mkdir(parents=True)
        (stale / "SKILL.md").write_text("old\n", encoding="utf-8")

        original = module._force_includes
        module._force_includes = lambda: {"src/skills": "obsidian_wiki/_data/skills"}
        try:
            # The script resolves sources relative to its own repo root.
            module.REPO = tmp_path
            assert module.main(["--data-root", str(installed)]) == 1
            shutil.copyfile(source / "alpha" / "SKILL.md", stale / "SKILL.md")
            assert module.main(["--data-root", str(installed)]) == 0
        finally:
            module._force_includes = original

    def test_missing_installed_file_is_reported(self, tmp_path: Path) -> None:
        module = _load()
        source = tmp_path / "src" / "hooks"
        source.mkdir(parents=True)
        (source / "hook.sh").write_text("echo hi\n", encoding="utf-8")
        installed = tmp_path / "installed"
        installed.mkdir()

        original = module._force_includes
        module._force_includes = lambda: {"src/hooks": "obsidian_wiki/_data/hooks"}
        try:
            module.REPO = tmp_path
            assert module.main(["--data-root", str(installed)]) == 1
        finally:
            module._force_includes = original

    def test_refuses_without_an_installed_package(self, tmp_path: Path) -> None:
        module = _load()
        assert module.main(["--data-root", str(tmp_path / "absent")]) == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
