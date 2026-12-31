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


def test_importing_the_cli_does_not_load_importlib_metadata() -> None:
    """`cli` is the entry for `query`, which runs on every user prompt.

    `from obsidian_wiki import __version__` at module level defeated the lazy
    `__version__` in `__init__`: an import is an access, so it resolved the
    version — and paid for `importlib.metadata` — before `main()` ran.
    """
    assert _heavy_modules_loaded_by("import obsidian_wiki.cli") == []


def test_hook_events_do_not_load_the_runtime_probe_executor() -> None:
    """`codex_hooks` is the process behind every SessionStart, UserPromptSubmit
    and Stop event. Only `status` and the install-time trust step probe the
    running Codex through a `ThreadPoolExecutor`; at module level the import
    (which drags in `logging`) cost every hook event ~15 ms for nothing.
    """
    code = (
        "import sys\n"
        "import obsidian_wiki.codex_hooks\n"
        "print(sorted(m for m in sys.modules if m == 'concurrent.futures' or m.startswith('logging')))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "[]"


def test_staging_import_does_not_load_memory() -> None:
    """`staging` keeps its two uses of `memory` inside functions on purpose, and
    `resolve_in_vault` is reached by every staged write. Importing the device-name
    check from `page_names` (which needs `memory` for `parse_frontmatter`) put
    ~30 ms back on that path; the check lives in the `vault` leaf instead."""
    code = (
        "import sys\n"
        "import obsidian_wiki.staging\n"
        "print(sorted(m for m in sys.modules if m in ('obsidian_wiki.memory', 'obsidian_wiki.page_names')))\n"
    )
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "[]"


def test_importing_clock_does_not_load_zoneinfo() -> None:
    """`clock` is imported at startup by nine modules (`cli` through `memory`
    among them), but resolves a zone only when a vault names one or a stamp is
    converted. On the paths that reach `clock` first it cost 5-7 ms for nothing
    (`import page_writer` 63 → 58 ms, `staging` 48 → 41 ms); `cli` itself saw no
    change, since the stdlib modules zoneinfo needs were already on its plate.
    The two functions that need it import it on call."""
    code = (
        "import sys\n"
        "import obsidian_wiki.clock\n"
        "print('zoneinfo' in sys.modules)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "False"
    # And resolving a zone still works once something asks for one.
    code = (
        "from obsidian_wiki import clock\n"
        "import sys\n"
        "assert clock.parse_timezone('Asia/Shanghai') is not None\n"
        "assert 'zoneinfo' in sys.modules\n"
        "print('ok')\n"
    )
    proc = subprocess.run([sys.executable, "-c", code],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().splitlines()[-1] == "ok"


def test_building_the_parser_does_not_load_importlib_metadata() -> None:
    """`action="version"` formats its string when the parser is built, and the
    parser is built first thing in `main()` — so `-V` used to be paid for by
    every command. The custom `_PrintVersion` action defers it."""
    assert _heavy_modules_loaded_by("import obsidian_wiki.cli as c; c.build_parser()") == []


def test_version_flag_still_prints_the_version() -> None:
    proc = subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", "-V"],
                          capture_output=True, text=True, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("obsidian-wiki ") and len(proc.stdout.strip()) > len("obsidian-wiki 0")
