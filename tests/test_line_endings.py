"""Shell scripts must keep LF line endings in every checkout.

The hooks ship in the wheel straight from the working tree (pyproject's
force-include). A wheel built from a Windows checkout with
`core.autocrlf=true` and no `.gitattributes` carried five hooks whose every
line ended in `\r\n`; on POSIX bash `set -uo pipefail\r` is an invalid option
and nothing runs. `.gitattributes` pins every text file to LF (the skills
digest recorded at setup must not depend on the platform a wheel was built
on) and `*.sh` in particular; this test is the tripwire.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _shell_scripts() -> list[Path]:
    return sorted(
        p for pattern in (".claude/hooks/*.sh", "scripts/*.sh", "skills/**/*.sh", "extensions/**/*.sh")
        for p in ROOT.glob(pattern) if p.is_file()
    ) + [ROOT / "setup.sh"]


@pytest.mark.parametrize("path", _shell_scripts(), ids=lambda p: p.relative_to(ROOT).as_posix())
def test_shell_scripts_have_unix_line_endings(path: Path) -> None:
    assert b"\r" not in path.read_bytes(), f"{path.relative_to(ROOT).as_posix()} has CR bytes"


def test_gitattributes_pins_shell_scripts_to_lf() -> None:
    """The test above reads the working tree; without this rule a fresh
    Windows checkout would rewrite every script with CRLF and the wheel
    built from it would ship them that way. The global rule is what keeps a
    Windows-built and a Linux-built wheel of one commit byte-identical."""
    rules = [line.split() for line in (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    assert ["*", "text=auto", "eol=lf"] in rules
    assert ["*.sh", "text", "eol=lf"] in rules
