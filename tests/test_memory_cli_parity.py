"""Every MCP write tool needs a CLI door.

The MCP server is the entrance that can be absent: Codex drops an optional
server that is still starting after its grace period, and when that happens
the CLI is the only way to write. Twice in one day a write tool had no CLI
equivalent and the workaround was worse than the gap — `memory_todo` ids were
closed through the wrong file, and an obsolete page was "retired" with a
summary note that retrieval does not read.

This reads the tool table from `server._TOOLS` rather than listing the tools
here, so a tool added next month fails this test the day it is written.
"""

from __future__ import annotations

import re
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

#: MCP tool name -> the `obsidian_wiki.cli` substring that proves a door exists.
#: `memory_write` -> `memory write`; `memory_write_many` has no door yet (see
#: `test_memory_write_many_has_no_cli_door_yet`).
DOOR = {
    "memory_write": 'if action == "write":',
    "memory_forget": 'if action == "forget":',
    "memory_supersede": 'if action == "supersede":',
    "memory_profile": 'if action == "profile":',
    "memory_todo": 'if action == "todo":',
    "memory_sync": 'if action == "sync":',
}


def _write_tools() -> list[str]:
    src = (REPO_ROOT / "obsidian_wiki" / "server.py").read_text(encoding="utf-8")
    block = re.search(r"_TOOLS = \((.*?)\n\)\n", src, re.S).group(1)
    rows = re.findall(r'\("([a-z_]+)",\s+\w+,\s+".*?",\s+\w+,\s+(True|False)\)', block, re.S)
    return [name for name, read_only in rows if read_only == "False"]


def test_every_mcp_write_tool_has_a_cli_door() -> None:
    cli = (REPO_ROOT / "obsidian_wiki" / "cli.py").read_text(encoding="utf-8")
    missing = [tool for tool in _write_tools() if tool in DOOR and DOOR[tool] not in cli]
    assert not missing, f"MCP write tools without their CLI branch: {missing}"


def test_the_door_map_covers_every_write_tool_except_the_known_gap() -> None:
    """A new MCP write tool must be added to DOOR (or to the known-gap list)."""
    known_gap = {"memory_write_many"}  # batch semantics (all-or-nothing) need a file format decision
    unlisted = set(_write_tools()) - set(DOOR) - known_gap
    assert not unlisted, f"new MCP write tool(s) {sorted(unlisted)}: give them a CLI door and add to DOOR"


def test_memory_write_many_has_no_cli_door_yet() -> None:
    """Explicit, so the gap is a decision rather than an oversight.

    `memory_write_many` validates every page before writing any of them. A CLI
    door needs an input format (a JSON array on stdin is the natural one) and
    the same validate-all-then-write order; loop `memory write` is not
    equivalent, because a failure halfway leaves the earlier pages written.
    """
    cli = (REPO_ROOT / "obsidian_wiki" / "cli.py").read_text(encoding="utf-8")
    assert 'if action == "write-many":' not in cli  # when it lands, move it into DOOR
