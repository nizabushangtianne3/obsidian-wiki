"""The release version policy and the files that carry it."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki.versioning import next_version, parse_version

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "current,expected",
    [
        ("1.0.0", "1.0.1"),
        ("1.0.8", "1.0.9"),
        ("1.0.9", "1.1.0"),
        ("1.9.8", "1.9.9"),
        ("1.9.9", "2.0.0"),
        ("9.9.9", "10.0.0"),
    ],
)
def test_next_version_carries_at_nine(current: str, expected: str) -> None:
    assert next_version(current) == expected


def test_parse_version_rejects_non_release_shapes() -> None:
    assert parse_version("1.0.0") == (1, 0, 0)
    with pytest.raises(ValueError):
        parse_version("1.0")
    with pytest.raises(ValueError):
        parse_version("1.0.0.dev1")


def test_release_versions_agree() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    packages = {package["registryType"]: package for package in server["packages"]}
    source = (ROOT / "obsidian_wiki" / "_version.py").read_text(encoding="utf-8")

    assert plugin["version"] == version
    assert server["version"] == version
    assert packages["pypi"]["version"] == version
    assert packages["oci"]["identifier"].endswith(f":v{version}")
    assert re.search(rf'^__version__ = "{re.escape(version)}"$', source, re.MULTILINE)


def test_bump_script_check_and_dry_run() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)

    checked = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bump_version.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr
    assert version in checked.stdout

    dry = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bump_version.py"), "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.strip() == f"{version} -> {next_version(version)}"
