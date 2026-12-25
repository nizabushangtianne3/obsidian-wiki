r"""No invalid escape sequences anywhere in the Python sources.

`"\T"` in a non-raw string is a SyntaxWarning today and an error in a future
Python. A developer's machine compiles each file once and then reads the
cached `.pyc`, so the warning is easy to miss; CI compiles fresh on every run
and printed one for a `%LOCALAPPDATA%\Temp` docstring. Every `.py` file in
the repository is compiled here with the warning turned into an error.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _python_sources() -> list[Path]:
    return sorted(
        path for folder in ("obsidian_wiki", "tests", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if "__pycache__" not in path.parts and path.is_file()
    )


@pytest.mark.parametrize("path", _python_sources(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_file_compiles_without_syntax_warnings(path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_the_gate_catches_an_invalid_escape(tmp_path: Path) -> None:
    r"""Positive control: a planted `"\T"` must be reported as a SyntaxWarning."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", SyntaxWarning)
        # compile() surfaces the escalated warning as a SyntaxError on 3.12.
        with pytest.raises((SyntaxWarning, SyntaxError)):
            compile('"""%LOCALAPPDATA%\\Temp"""\n', "<probe>", "exec")
