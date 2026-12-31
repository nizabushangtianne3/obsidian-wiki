"""Every `obsidian-wiki …` invocation in the docs, the skills and the hooks must parse.

The skills are the contract agents read. A subcommand or flag the CLI does not
have turns into "unrecognized arguments" mid-task, in an agent that trusted the
document. This reads the English docs, the skills and the hook scripts, finds
each invocation and checks it against the real argparse tree — the same
comparison that found `llm-wiki` naming a top-level `supersede` command that
only exists as `memory supersede`.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from obsidian_wiki import cli

ROOT = Path(__file__).resolve().parents[1]

# Mentions in backticks that are not commands. `obsidian-wiki server` is the
# git author name the Docker image commits under (docs/deployment.md).
PROSE = {"server"}

_HEAD = r"(?:obsidian-wiki|python3? -m obsidian_wiki\.cli)"
_INLINE = re.compile(r"`" + _HEAD + r"\s+([^\n`]*)")
_LINE_START = re.compile(r"^\s*(?:\$ )?" + _HEAD + r"\s+([^\n]*)", re.M)
_RUNNER = re.compile(r'"\$\{runner\[@\]\}"\s+([^\n]*)')
_TRAILING_PUNCTUATION = ")],;.\"':"


def _option_table() -> tuple[dict[str, set[str]], set[str]]:
    """(command path -> option strings, top-level option strings)."""
    parser = cli.build_parser()
    table: dict[str, set[str]] = {}

    def walk(sub, prefix: str) -> None:
        table[prefix] = {opt for action in sub._actions for opt in action.option_strings}
        for action in sub._actions:
            if hasattr(action, "choices") and isinstance(action.choices, dict):
                for name, nested in action.choices.items():
                    walk(nested, f"{prefix} {name}".strip())

    walk(parser, "")
    return table, table[""]


def _command_for(tokens: list[str], table: dict[str, set[str]]) -> tuple[str, set[str], int] | tuple[None, None, int]:
    for depth in (3, 2, 1):
        key = " ".join(tokens[:depth])
        if key in table:
            return key, table[key], depth
    return None, None, 0


def drift(text: str) -> list[str]:
    """Each offending invocation as `line N: <command> -> <flag or UNKNOWN COMMAND>`."""
    table, top = _option_table()
    found: set[str] = set()
    lines = text.split("\n")
    number = 0
    while number < len(lines):
        first_line = number + 1
        line = lines[number]
        while line.rstrip().endswith("\\") and number + 1 < len(lines):  # shell continuation
            number += 1
            line = line.rstrip()[:-1] + " " + lines[number]
        for pattern, shell in ((_INLINE, False), (_LINE_START, True), (_RUNNER, True)):
            for match in pattern.finditer(line):
                body = match.group(1)
                if shell:
                    body = re.split(r"\s(?:\|\||&&|;|#|\|)\s?|\s2?>|(?<!\d)>\s*/", body)[0]
                try:
                    tokens = shlex.split(body, posix=False)
                except ValueError:
                    tokens = body.split()
                tokens = [t.rstrip(_TRAILING_PUNCTUATION) for t in tokens]
                tokens = [t for t in tokens if t and not t.startswith("$")]
                if not tokens:
                    continue
                if tokens[0].startswith("-"):
                    options, depth, key = top, 0, "(top level)"
                else:
                    key, options, depth = _command_for(tokens, table)
                    if key is None:
                        if tokens[0] not in PROSE:
                            found.add(f"line {first_line}: {' '.join(tokens[:2])} -> UNKNOWN COMMAND")
                        continue
                for token in tokens[depth:]:
                    if token.startswith("--") and token.split("=")[0] not in options:
                        found.add(f"line {first_line}: {key} -> {token.split('=')[0]}")
        number += 1
    return sorted(found)


def _sources() -> list[Path]:
    roots = [
        *ROOT.glob("skills/**/*.md"), *ROOT.glob("skills/**/*.sh"),
        *ROOT.glob("docs/*.md"), *ROOT.glob(".claude/hooks/*.sh"),
        *(ROOT / name for name in ("README.md", "AGENTS.md", "SETUP.md", "CONTEXT.md")),
    ]
    # Translations are advisory (docs/contributing.md); they lag the English
    # page by design and must not fail the suite for it.
    return sorted(p for p in roots if p.is_file() and ".zh-" not in p.name)


def test_every_documented_invocation_matches_the_cli() -> None:
    offenders = {path.relative_to(ROOT).as_posix(): drift(path.read_text(encoding="utf-8"))
                 for path in _sources()}
    offenders = {path: items for path, items in offenders.items() if items}
    assert not offenders, "\n".join(f"{path}: {item}" for path, items in offenders.items() for item in items)


def test_the_scanner_catches_a_command_and_a_flag_that_do_not_exist(tmp_path: Path) -> None:
    """Without this the test above would pass with an empty scanner."""
    bad = (
        "Run `obsidian-wiki memory supersede old.md new.md --vault v` fine.\n"
        "```bash\nobsidian-wiki query x --explain --no-such-flag\n```\n"
        "obsidian-wiki memory write --at p --json\n"
        "obsidian-wiki not-a-command x\n"
    )
    assert drift(bad) == [
        "line 3: query -> --no-such-flag",
        "line 6: not-a-command x -> UNKNOWN COMMAND",
    ]


def test_prose_and_root_flags_are_not_commands() -> None:
    assert drift("Commits are authored as `obsidian-wiki server`; see `obsidian-wiki --version`.") == []


def test_every_subcommand_is_in_the_cli_reference() -> None:
    """The reverse of the test above: the README calls docs/cli.md the reference
    for "Every `obsidian-wiki` subcommand", and `raw-expire` was not in it (only
    configuration.md had it). A command counts as documented under a heading, as
    an `obsidian-wiki <name>` invocation, or as the first cell of a table row."""
    parser = cli.build_parser()
    names = [name for action in parser._actions if isinstance(getattr(action, "choices", None), dict) for name in action.choices]
    assert len(names) >= 50, names
    doc = (ROOT / "docs" / "cli.md").read_text(encoding="utf-8")

    def documented(name: str) -> bool:
        escaped = re.escape(name)
        return bool(
            re.search(rf"^#+\s.*\b{escaped}\b", doc, re.MULTILINE)
            or re.search(rf"obsidian-wiki {escaped}\b(?![-\w])", doc)
            or re.search(rf"^\| `{escaped}\b", doc, re.MULTILINE)
        )

    missing = [name for name in names if not documented(name)]
    assert missing == [], f"registered but not in docs/cli.md: {missing}"
