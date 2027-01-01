"""Fallback version for a source checkout without installed metadata, and the
repository this fork is.

Kept in lockstep with ``pyproject.toml`` by ``scripts/bump_version.py``. The
repository lives here because it is needed where importing
``update_check`` would be too expensive: ``cli.build_parser`` runs on every
command, and ``update_check`` pulls in ``urllib`` (measured 77 ms). This module
imports nothing.
"""

__version__ = "1.0.1"

REPO = "nizabushangtianne3/obsidian-wiki"
FORK_URL = f"https://github.com/{REPO}"
# What pip, pipx and uv must be given to install this fork; the bare name
# `obsidian-wiki` is upstream's project on PyPI.
FORK_GIT = f"git+{FORK_URL}"
