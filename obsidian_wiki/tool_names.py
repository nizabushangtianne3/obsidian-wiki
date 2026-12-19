"""The names of the MCP memory tools, with no third-party imports.

``server._TOOLS`` binds each name to a handler, and handlers need the
``[server]`` extra (``fastapi``, ``mcp``). Skills and the WebUI instructions
promise these names to agents, so a contract test has to check them against
what the server registers — but that test must also run on a core-only install,
where ``server`` cannot be imported at all. This module is that importable
source of truth; ``server`` asserts its own table agrees with it.
"""

from __future__ import annotations

# (name, read-only?) — read-only tools are the ones a read-only key may call.
MEMORY_TOOLS: tuple[tuple[str, bool], ...] = (
    ("memory_search", True),
    ("memory_read", True),
    ("memory_write", False),
    ("memory_write_many", False),
    ("memory_forget", False),
    ("memory_supersede", False),
    ("memory_context_pack", True),
    ("memory_recap", True),
    ("memory_profile", False),
    ("memory_todo", False),
    ("memory_sync", False),
)

MEMORY_TOOL_NAMES: frozenset[str] = frozenset(name for name, _ in MEMORY_TOOLS)

__all__ = ["MEMORY_TOOLS", "MEMORY_TOOL_NAMES"]
