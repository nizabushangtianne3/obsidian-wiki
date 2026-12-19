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
REQUIRED = {
    "wiki-capture": {"memory_write", "memory_write_many", "memory_sync"},
    "wiki-context-pack": {"memory_context_pack"},
    "wiki-query": {"memory_read"},
}


def _registered_tools() -> set[str]:
    import os

    previous = os.environ.get("WIKI_ALLOW_ANONYMOUS")
    os.environ["WIKI_ALLOW_ANONYMOUS"] = "1"
    try:
        from obsidian_wiki import server
    finally:
        if previous is None:
            os.environ.pop("WIKI_ALLOW_ANONYMOUS", None)
        else:
            os.environ["WIKI_ALLOW_ANONYMOUS"] = previous
    return {spec[0] for spec in server._TOOLS}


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
