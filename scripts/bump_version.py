#!/usr/bin/env python3
"""Bump every release version source together.

Usage:
  python scripts/bump_version.py --dry-run
  python scripts/bump_version.py             # 1.0.0 -> 1.0.1
  python scripts/bump_version.py --version 1.2.3
  python scripts/bump_version.py --check     # exit 1 if any source disagrees

The rule is in ``obsidian_wiki.versioning``: a component at 9 carries into the
next one (``1.0.9 -> 1.1.0``, ``1.9.9 -> 2.0.0``).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from obsidian_wiki.versioning import next_version, parse_version  # noqa: E402

PYPROJECT = ROOT / "pyproject.toml"
PLUGIN = ROOT / ".claude-plugin" / "plugin.json"
SERVER = ROOT / "server.json"
VERSION_PY = ROOT / "obsidian_wiki" / "_version.py"
# `uv sync --frozen` refuses a lock whose root package is not at this version;
# the move off hatch-vcs left it reading `dynamic`, and only `uv lock` mended it.
UV_LOCK = ROOT / "uv.lock"
LOCK_ROOT = re.compile(r'(^name = "obsidian-wiki"\r?\nversion = ")([^"]+)(")', re.MULTILINE)
# What docker.yml pushes to on this repository: `ghcr.io/${{ github.repository }}`.
# The templates (docker-compose, fly, render) and server.json all name this image,
# so a deployment of this checkout runs this checkout's build, not upstream's.
OCI_IMAGE = "ghcr.io/nizabushangtianne3/obsidian-wiki"


def _pyproject_version() -> str:
    match = re.search(
        r'^version = "([^"]+)"$', PYPROJECT.read_text(encoding="utf-8"), re.MULTILINE
    )
    if not match:
        raise SystemExit(f"no static version in {PYPROJECT}")
    return match.group(1)


def _rewrite(
    path: Path, pattern: str, replacement: Callable[[re.Match[str]], str], expected: int, what: str
) -> None:
    """Replace exactly `expected` matches, in place, as bytes.

    Nothing else in the file changes — not a byte, not a line ending. The
    setters used to `json.dumps` plugin.json and server.json whole: every
    compact object exploded onto its own lines, 35 changed lines for three
    version strings. They wrote in text mode too, which on Windows turned
    every LF into CRLF — and `_version.py` ships in the wheel.
    """
    text = path.read_bytes().decode("utf-8")
    text, count = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if count != expected:
        raise SystemExit(f"expected {expected} {what} in {path.name}, found {count}")
    path.write_bytes(text.encode("utf-8"))


def _set_pyproject(version: str) -> None:
    _rewrite(PYPROJECT, r'^version = "[^"]+"', lambda _: f'version = "{version}"', 1, "version")


def _plugin_version() -> str:
    return json.loads(PLUGIN.read_text(encoding="utf-8"))["version"]


def _set_plugin(version: str) -> None:
    _rewrite(PLUGIN, r'^  "version": "[^"]+"', lambda _: f'  "version": "{version}"', 1, "version")


def _server_versions() -> dict[str, str]:
    """server.json's version and each listed package's, keyed for `check`.

    Only the OCI package is listed: `obsidian-wiki` on PyPI is the upstream
    repository's build, so a PyPI entry here would name a package this fork
    does not publish. A `pypi` entry is still read if one is ever added back.
    """
    data = json.loads(SERVER.read_text(encoding="utf-8"))
    versions = {"server.json": data["version"]}
    for package in data["packages"]:
        if package["registryType"] == "pypi":
            versions["server.json pypi"] = package["version"]
        elif package["registryType"] == "oci":
            versions["server.json oci"] = package["identifier"].rsplit(":v", 1)[-1]
    return versions


def _set_server(version: str) -> None:
    data = json.loads(SERVER.read_text(encoding="utf-8"))
    _rewrite(SERVER, r'^  "version": "[^"]+"', lambda _: f'  "version": "{version}"', 1, "version")
    for package in data["packages"]:
        if package["registryType"] == "pypi":
            # The top-level line above is already at the new version, so an
            # occurrence of the package's own version is its line.
            old = re.escape(package["version"])
            _rewrite(SERVER, f'"version": "{old}"', lambda _: f'"version": "{version}"', 1, "pypi package version")
        elif package["registryType"] == "oci":
            identifier = re.escape(package["identifier"])
            _rewrite(SERVER, identifier, lambda _: f"{OCI_IMAGE}:v{version}", 1, "oci package identifier")


def _source_version() -> str:
    match = re.search(
        r'^__version__ = "([^"]+)"$',
        VERSION_PY.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    if not match:
        raise SystemExit(f"no __version__ in {VERSION_PY}")
    return match.group(1)


def _set_source(version: str) -> None:
    _rewrite(VERSION_PY, r'^__version__ = "[^"]+"', lambda _: f'__version__ = "{version}"', 1, "__version__")


def _lock_version() -> str:
    match = LOCK_ROOT.search(UV_LOCK.read_text(encoding="utf-8"))
    if not match:
        raise SystemExit(f"no obsidian-wiki root entry in {UV_LOCK}")
    return match.group(2)


def _set_lock(version: str) -> None:
    _rewrite(UV_LOCK, LOCK_ROOT.pattern, lambda m: f"{m.group(1)}{version}{m.group(3)}", 1, "root package version")


def check(expected: str | None = None) -> int:
    expected = expected or _pyproject_version()
    try:
        parse_version(expected)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    sources = {
        "pyproject.toml": _pyproject_version(),
        ".claude-plugin/plugin.json": _plugin_version(),
        "obsidian_wiki/_version.py": _source_version(),
    }
    sources.update(_server_versions())
    if UV_LOCK.is_file():  # a source tree built without uv has no lock to agree with
        sources["uv.lock"] = _lock_version()
    wrong = {name: value for name, value in sources.items() if value != expected}
    if wrong:
        for name, value in wrong.items():
            print(f"{name}: {value} != {expected}", file=sys.stderr)
        return 1
    print(f"release versions agree: {expected}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="print the bump, change nothing")
    parser.add_argument("--version", help="set this exact version instead of computing the next")
    parser.add_argument("--check", action="store_true", help="verify every source agrees")
    args = parser.parse_args(argv)
    if args.check:
        return check(args.version)

    old = _pyproject_version()
    new = args.version or next_version(old)
    try:
        parse_version(new)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{old} -> {new}")
    if args.dry_run:
        return 0
    _set_pyproject(new)
    _set_plugin(new)
    _set_server(new)
    _set_source(new)
    if UV_LOCK.is_file():
        _set_lock(new)
    return check(new)


if __name__ == "__main__":
    raise SystemExit(main())
