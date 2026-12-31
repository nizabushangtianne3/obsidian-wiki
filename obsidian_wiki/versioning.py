"""Release version policy: start at 1.0.0 and carry at 9.

The project uses three single-digit components. A patch of 9 rolls into the
minor (``1.0.9 -> 1.1.0``), and a minor of 9 rolls into the major
(``1.9.9 -> 2.0.0``). There is no ``1.0.10``: the next version after
``1.0.9`` is ``1.1.0``.
"""

from __future__ import annotations

import re

VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def parse_version(version: str) -> tuple[int, int, int]:
    """Return ``(major, minor, patch)`` for a release version."""
    match = VERSION_RE.match(version.strip())
    if not match:
        raise ValueError(f"version must be MAJOR.MINOR.PATCH: {version!r}")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def next_version(version: str) -> str:
    """The next release after *version*, carrying at 9.

    ``1.0.8 -> 1.0.9``, ``1.0.9 -> 1.1.0``, ``1.9.9 -> 2.0.0``.
    """
    major, minor, patch = parse_version(version)
    patch += 1
    if patch > 9:
        patch = 0
        minor += 1
    if minor > 9:
        minor = 0
        major += 1
    return f"{major}.{minor}.{patch}"
