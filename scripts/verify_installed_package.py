"""Verify that the installed obsidian-wiki matches this checkout.

The package is more than ``obsidian_wiki/*.py``: ``pyproject.toml`` force-includes
skills, hooks, bootstrap files and the browser extension into
``obsidian_wiki/_data/``. Syncing only the ``.py`` modules leaves those copies a
release behind — which is how ``skills/wiki-digest/SKILL.md`` kept telling agents
to count the ``_raw/`` folder long after that was replaced by ``memory raw``, and
how the installed session-recap hook kept a 350-word budget after the code
settled on 500.

This reads the mapping from ``pyproject.toml`` instead of duplicating it, so a
new force-include entry is covered without touching this script.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import re
import site
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]


def _force_includes() -> dict[str, str]:
    """Read ``[tool.hatch.build.targets.wheel.force-include]`` out of pyproject.toml.

    Parsed with a regex rather than ``tomllib`` so the script runs on Python 3.9,
    where the package still installs. The section is a flat ``"src" = "dst"``
    table, which is all this needs.
    """
    text = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(
        r"^\[tool\.hatch\.build\.targets\.wheel\.force-include\]\s*$(.*?)(?=^\[|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    )
    if match is None:
        raise SystemExit("pyproject.toml has no [tool.hatch.build.targets.wheel.force-include] section")
    mapping: dict[str, str] = {}
    for source, destination in re.findall(r'^"([^"]+)"\s*=\s*"([^"]+)"\s*$', match.group(1), re.MULTILINE):
        mapping[source] = destination
    if not mapping:
        raise SystemExit("force-include section is empty")
    return mapping


def _installed_data_root() -> Path | None:
    """Locate an installed ``obsidian_wiki/_data``.

    ``find_spec`` alone is not enough: with ``PYTHONPATH`` pointing at a
    checkout it resolves to the source tree, which has no ``_data`` (that
    directory only exists once the wheel is built). Fall back to scanning
    ``site-packages`` for a copy that does have it.
    """
    spec = importlib.util.find_spec("obsidian_wiki")
    if spec is not None and spec.submodule_search_locations:
        candidate = Path(next(iter(spec.submodule_search_locations))) / "_data"
        if candidate.is_dir():
            return candidate
    for entry in site.getsitepackages() + [site.getusersitepackages()]:
        candidate = Path(entry) / "obsidian_wiki" / "_data"
        if candidate.is_dir():
            return candidate
    return None


def _files_under(root: Path) -> list[Path]:
    return [
        path
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
        and "node_modules" not in path.parts
    ]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--data-root",
        type=Path,
        help="installed obsidian_wiki/_data (default: the importable package's)",
    )
    args = parser.parse_args(argv)

    data_root = args.data_root or _installed_data_root()
    if data_root is None or not data_root.is_dir():
        print("obsidian_wiki/_data not found; pass --data-root", file=sys.stderr)
        return 2

    problems: list[str] = []
    checked = 0
    for source, destination in sorted(_force_includes().items()):
        src = REPO / source
        dst = data_root / Path(destination).relative_to("obsidian_wiki/_data")
        if not src.exists():
            problems.append(f"source missing in repo: {source}")
            continue
        for path in _files_under(src):
            relative = path.relative_to(src)
            target = dst / relative
            checked += 1
            if not target.is_file():
                problems.append(f"not installed: {destination}/{relative.as_posix()}")
            elif _digest(path) != _digest(target):
                problems.append(f"stale: {destination}/{relative.as_posix()}")

    if problems:
        print(f"{len(problems)} file(s) out of sync with {data_root}:")
        for problem in problems:
            print(f"  {problem}")
        return 1
    print(f"OK: {checked} force-included file(s) match {data_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
