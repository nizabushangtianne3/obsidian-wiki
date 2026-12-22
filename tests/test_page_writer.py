"""The generated header's carry-over: what an update keeps, byte for byte."""

from obsidian_wiki.page_writer import _unmanaged_blocks


def test_unmanaged_blocks_keep_nested_text_and_drop_what_the_writer_emits() -> None:
    """Every entry this module does not write survives verbatim — a nested
    mapping, a block list, a person's comment — while its own seven keys and
    their continuation lines are dropped, because the generated block writes
    them again."""
    front = "\n".join([
        "title: x",
        "tags:",
        "  - a",
        "  - b",
        "summary: >-",
        "  folded",
        "",
        "lifecycle: draft",
        "provenance:",
        "  extracted: 0.9",
        "  scores:",
        "    - 1",
        "# note",
        "aliases: [a, b]",
        "",
        "",
    ])

    assert _unmanaged_blocks(front) == [
        ("lifecycle", "lifecycle: draft"),
        ("provenance", "provenance:\n  extracted: 0.9\n  scores:\n    - 1"),
        ("", "# note"),
        ("aliases", "aliases: [a, b]"),
    ]


def test_unmanaged_blocks_handle_crlf_and_an_empty_block() -> None:
    assert _unmanaged_blocks("tier: supporting\r\nrelated:\r\n  - \"[[a]]\"\r\n") == [
        ("tier", "tier: supporting"),
        ("related", 'related:\n  - "[[a]]"'),
    ]
    assert _unmanaged_blocks("") == []
