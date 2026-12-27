"""`page_writer` must import on a core-only install — nothing else matters if it can't.

`pyproject.toml` has `dependencies = []`; pydantic, fastapi and mcp arrive only with the
`[server]` extra. The CLI's `memory write` is the fallback for an MCP server that Codex
dropped at startup, and a core-only install is exactly the one that cannot have that server.
A single `from pydantic import ...` at the top of `page_writer` made four CI jobs red while
every local run (which has the extra) stayed green.
"""
from __future__ import annotations

import ast
import pathlib
import subprocess
import sys


PACKAGE = pathlib.Path(__file__).resolve().parents[1] / "obsidian_wiki"
FORBIDDEN = {"fastapi", "starlette", "uvicorn", "mcp", "pydantic"}


def _imported_roots(tree: ast.AST) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            roots.add(node.module.split(".")[0])
    return roots


def test_page_writer_imports_nothing_from_the_server_extra() -> None:
    tree = ast.parse((PACKAGE / "page_writer.py").read_text(encoding="utf-8"))
    assert not _imported_roots(tree) & FORBIDDEN, (
        "page_writer is the core-only fallback door; these belong to [server]: "
        f"{sorted(_imported_roots(tree) & FORBIDDEN)}"
    )


def test_page_writer_imports_with_the_server_extra_blocked() -> None:
    """Import it for real with every extra-only package made unimportable.

    The AST check above names a direct import; this one catches a helper that
    drags one back in, and it is the same shape as the CI failure: on the runner
    the package is simply not there.
    """
    probe = (
        "import sys\n"
        f"FORBIDDEN = {FORBIDDEN!r}\n"
        "class Blocker:\n"
        "    def find_module(self, name, path=None):\n"
        "        if name.split('.')[0] in FORBIDDEN:\n"
        "            raise ImportError('BLOCKED: ' + name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, Blocker())\n"
        "from obsidian_wiki import page_writer\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] in FORBIDDEN)\n"
        "assert not loaded, loaded\n"
        "print('OK', page_writer.write_page.__module__)\n"
    )
    import os

    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                          cwd=str(PACKAGE.parent),
                          env={**os.environ, "OBSIDIAN_VAULT_PATH": os.environ.get("OBSIDIAN_VAULT_PATH") or os.devnull},
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith("obsidian_wiki.page_writer")


def test_a_plain_write_imports_neither_lint_nor_raw_status() -> None:
    """The write doors' warnings read lint's rules from `vault`, and the project
    warning imports `raw_status` only for a page that names a project. Each
    stands alone at about 60 ms of import time, but most of that is shared
    with what a write already loads: end to end, a CLI `memory write` went
    from about 155 ms to about 145 ms when they left the path (2026-12-27).
    This keeps them out of it."""
    import os

    probe = (
        "import pathlib, sys, tempfile\n"
        "from obsidian_wiki import page_writer\n"
        "with tempfile.TemporaryDirectory() as d:\n"
        "    page_writer.VAULT = pathlib.Path(d)\n"
        "    page_writer.write_page(title='T', category='concepts', content='Body.', summary='s')\n"
        "loaded = sorted(m for m in sys.modules if m in ('obsidian_wiki.lint', 'obsidian_wiki.raw_status'))\n"
        "assert not loaded, loaded\n"
        "print('OK')\n"
    )
    proc = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                          cwd=str(PACKAGE.parent),
                          env={**os.environ, "OBSIDIAN_VAULT_PATH": os.devnull},
                          timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith("OK")
