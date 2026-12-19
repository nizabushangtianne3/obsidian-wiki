"""Skill text must name MCP tools that exist, and must name the ones it needs.

Two failure modes, both silent:

1. A skill mentions `memory_write_all` — a typo, or a tool that was renamed.
   The agent reads the instruction, calls a name the server does not have, and
   the call fails at a point where the agent has already done the work.
2. A skill has every reason to use a tool and never mentions it. The tool is
   registered and well described, and the agent still never reaches for it
   because nothing it reads told it to.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
#: Only a name a skill presents as a call, in backticks. Plain `memory_*` words
#: are usually JSON field names ("memory_files_ingested": 3) or status keys,
#: which are not tools and must not fail this check.
TOOL_RE = re.compile(r"`(memory_[a-z_]+)`")

#: Tools a skill must name, because its job cannot be done without them.
#: `test_required_tools_are_all_registered` checks every name here against the
#: server: a hand-written list is exactly where a rename or a dropped tool hides.
REQUIRED = {
    "wiki-capture": {"memory_write", "memory_write_many", "memory_sync"},
    "wiki-context-pack": {"memory_context_pack"},
    "wiki-query": {"memory_read"},
}


def _registered_tools() -> set[str]:
    # Not `server._TOOLS`: importing server needs the [server] extra, and this
    # is a documentation contract that has to be checked on a core-only install
    # too (which is exactly what CI is). `server` asserts its own table matches.
    from obsidian_wiki.tool_names import MEMORY_TOOL_NAMES

    return set(MEMORY_TOOL_NAMES)


def _skill_text(name: str) -> str:
    return (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")


def test_every_memory_tool_a_skill_names_is_registered() -> None:
    registered = _registered_tools()
    unknown: dict[str, list[str]] = {}
    for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
        for name in sorted(set(TOOL_RE.findall(path.read_text(encoding="utf-8")))):
            if name not in registered:
                unknown.setdefault(path.parent.name, []).append(name)
    assert not unknown, f"skills name tools the server does not register: {unknown}"


def test_skills_name_the_tools_their_job_requires() -> None:
    missing = {
        skill: sorted(tools - set(TOOL_RE.findall(_skill_text(skill))))
        for skill, tools in REQUIRED.items()
    }
    missing = {skill: names for skill, names in missing.items() if names}
    assert not missing, f"skills do not name the tools they need: {missing}"


def test_required_tools_are_all_registered() -> None:
    """The requirement list is hand-written, so it can name a tool that is gone.

    Without this check, renaming a tool turns its requirement into a permanent
    failure that nobody can fix without also editing this file.
    """
    registered = _registered_tools()
    unknown = {
        skill: sorted(tools - registered)
        for skill, tools in REQUIRED.items()
        if tools - registered
    }
    assert not unknown, f"REQUIRED names tools the server does not register: {unknown}"


def test_webui_instructions_name_every_tool_the_server_registers() -> None:
    """The WebUI's copyable agent instructions are a third surface, not a skill.

    Its own Node test checks a hand-written list of names, which is how
    `memory_forget` came to be missing from both the instructions and that list
    at once. Reading `_TOOLS` here is the check that cannot drift.
    """
    source = ROOT / "ui" / "src" / "lib.js"
    text = source.read_text(encoding="utf-8")
    start = text.index("AGENT_INSTRUCTIONS")
    # The value is a template literal, so it is full of escaped backticks. Cut
    # at the next top-level `export` instead of trying to find the closing one.
    following = text.find("\nexport ", start + 1)
    block = text[start:] if following == -1 else text[start:following]
    # Inside the template literal every backtick is escaped, so unescape before
    # looking for the `tool` form the agent actually reads.
    block = block.replace("\\`", "`")
    missing = sorted(name for name in _registered_tools() if f"`{name}`" not in block)
    assert not missing, f"WebUI instructions never mention: {missing}"


def test_tool_names_match_the_servers_tool_table() -> None:
    """`MEMORY_TOOL_NAMES` is the dependency-free copy of `server._TOOLS`.

    The `assert` in server.py only runs when server is imported, which a
    core-only install never does — so this reads the table out of the source
    instead. A tool added to one and not the other must fail here.
    """
    import ast

    from obsidian_wiki.tool_names import MEMORY_TOOLS

    source = (ROOT / "obsidian_wiki" / "server.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    table = None
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_TOOLS" for target in node.targets
        ):
            table = node.value
            break
    assert table is not None, "server._TOOLS not found"

    declared: list[tuple[str, bool]] = []
    for entry in table.elts:  # (name, function, description, annotations, read-only?)
        name = entry.elts[0].value
        reads = entry.elts[4].value
        declared.append((name, reads))

    assert declared == list(MEMORY_TOOLS), (
        f"server._TOOLS and tool_names.MEMORY_TOOLS disagree: {declared}"
    )
