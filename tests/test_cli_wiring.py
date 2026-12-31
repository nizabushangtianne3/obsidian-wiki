"""Every command argparse registers is wired to a handler and can print its help.

Only the commands a test, a doc or a skill names are ever parsed; the rest
(`undo`, `update-check` had no reference at all) could lose their
`set_defaults(func=...)` or carry a broken `help=` and nothing would notice
until an agent ran them. This walks the real parser tree instead of a list.

Runtime is the standard: a leaf's handler is its own `func` default or the
nearest ancestor's — `decide status` is handled by `cmd_decide`, which reads
`decide_func` — so the walk carries the inherited default down, exactly as
argparse fills the namespace. A group (`sources`, which requires a subcommand)
is not a leaf and is not asked for a handler.
"""

from __future__ import annotations

from argparse import ArgumentParser
from collections.abc import Iterator

import pytest

from obsidian_wiki import cli


def _has_subcommands(parser: ArgumentParser) -> bool:
    return any(isinstance(getattr(action, "choices", None), dict) for action in parser._actions)


def _commands(
    parser: ArgumentParser, inherited: object = None, prefix: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], ArgumentParser, object]]:
    func = parser.get_default("func") or inherited
    yield prefix, parser, func
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict):
            for name, nested in choices.items():
                yield from _commands(nested, func, (*prefix, name))


NODES = list(_commands(cli.build_parser()))[1:]  # groups and leaves below the root, in registration order
LEAVES = [(path, func) for path, parser, func in NODES if not _has_subcommands(parser)]


def test_every_registered_command_has_a_callable_handler() -> None:
    unwired = [" ".join(path) for path, func in LEAVES if not callable(func)]
    assert unwired == [], f"registered without set_defaults(func=...): {unwired}"
    assert len(LEAVES) >= 50  # the walk reached the leaves, not just groups


@pytest.mark.parametrize("path,parser", [pytest.param(path, parser, id=" ".join(path)) for path, parser, _ in NODES])
def test_every_registered_command_prints_its_help(path: tuple[str, ...], parser: ArgumentParser, capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(["--help"])
    assert stopped.value.code == 0
    assert " ".join(path) in capsys.readouterr().out
