"""Importing the package must not pay for what only the CLI entry points need.

`obsidian_wiki.__init__` used to call `importlib.metadata.version()` at import
time: ~87 ms cold, because it drags in `email.message` and `zipfile`. Every
core module (`page_writer`, `memory`, `clock`) imports the package first, so
the core-only `memory write` fallback — the door that exists for when the MCP
server is gone — paid for a version string it never prints.

This pins the structure, not the milliseconds: a timing assertion flakes on a
loaded runner, but "which modules got imported" is deterministic.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
PROBE = (
    "import sys\n"
    "{code}\n"
    "heavy = ('importlib.metadata', 'email', 'zipfile')\n"
    "print(sorted(m for m in sys.modules if m.startswith(heavy)))\n"
)


def _heavy_modules_loaded_by(code: str) -> list[str]:
    """Run `code` in a fresh interpreter and report the heavy modules it pulled in."""
    proc = subprocess.run(
        [sys.executable, "-c", PROBE.format(code=code)],
        capture_output=True, text=True, check=True, cwd=REPO_ROOT,
    )
    return eval(proc.stdout.strip().splitlines()[-1])


def test_importing_the_package_does_not_load_importlib_metadata() -> None:
    assert _heavy_modules_loaded_by("import obsidian_wiki") == []


def test_core_only_write_path_does_not_load_importlib_metadata() -> None:
    assert _heavy_modules_loaded_by("import obsidian_wiki.page_writer") == []


def test_version_is_resolved_on_access_and_cached() -> None:
    """The cost moves to where it belongs; it does not disappear."""
    code = (
        "import sys\n"
        "import obsidian_wiki as o\n"
        "assert 'importlib.metadata' not in sys.modules, 'paid before access'\n"
        "first = o.__version__\n"
        "assert 'importlib.metadata' in sys.modules, 'not resolved on access'\n"
        "assert o.__version__ == first and o.__version__ is first, 'not cached'\n"
        "assert first and first != ''\n"
        "print('ok')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"
