r"""No invalid escape sequences anywhere in the Python sources.

`"\T"` in a non-raw string is a SyntaxWarning since Python 3.12, a
DeprecationWarning before that, and an error in a future Python. A developer's
machine compiles each file once and then reads the
cached `.pyc`, so the warning is easy to miss; CI compiles fresh on every run
and printed one for a `%LOCALAPPDATA%\Temp` docstring. Every `.py` file in
the repository is compiled here with both warnings turned into an error.
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# 3.12+ reports an invalid escape as SyntaxWarning, 3.9–3.11 as DeprecationWarning.
ESCAPE_WARNINGS = (SyntaxWarning, DeprecationWarning)


def _python_sources() -> list[Path]:
    return sorted(
        path for folder in ("obsidian_wiki", "tests", "scripts")
        for path in (ROOT / folder).rglob("*.py")
        if "__pycache__" not in path.parts and path.is_file()
    )


@pytest.mark.parametrize("path", _python_sources(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_file_compiles_without_syntax_warnings(path: Path) -> None:
    with warnings.catch_warnings():
        for category in ESCAPE_WARNINGS:
            warnings.simplefilter("error", category)
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


def test_the_gate_catches_an_invalid_escape(tmp_path: Path) -> None:
    r"""Positive control: a planted `"\T"` must be reported as a SyntaxWarning."""
    with warnings.catch_warnings():
        for category in ESCAPE_WARNINGS:
            warnings.simplefilter("error", category)
        # 3.12's compile() surfaces the escalated warning as a SyntaxError.
        with pytest.raises((*ESCAPE_WARNINGS, SyntaxError)):
            compile('"""%LOCALAPPDATA%\\Temp"""\n', "<probe>", "exec")
