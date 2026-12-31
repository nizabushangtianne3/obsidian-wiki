"""Where a page goes when the API is given a title instead of a path.

Shared by the server and the Python client. A name keeps the letters of every
script, as `links.slug` does, so `[[JWT 만료 정책]]` resolves to the page saved
for that title and two such titles do not end up in one file.
"""

from __future__ import annotations

import hashlib
import unicodedata
from pathlib import Path

from obsidian_wiki.links import GLYPH_SELECTORS
from obsidian_wiki.memory import parse_frontmatter
from obsidian_wiki.vault import split_frontmatter

# File systems cap a name at 255 bytes, and one Hangul or Han letter takes 3.
# 180 leaves room for `.md` and the temp-file and conflict-copy affixes.
MAX_STEM_BYTES = 180

# Symbols a name drops that still tell titles apart (`C++` and `C#`); the rest
# of the punctuation a sentence may gain or lose does not.
_KEY_SYMBOLS = "#%&*@"

# Windows opens a device, not a file, for these names in any folder: a write to
# `con.md` goes to the console and one to `nul.md` to the bit bucket — both
# report success and no page lands; `aux.md` fails with "no such file"; and a
# read of `con.md` blocks. Refused in one spelling on every platform, so a vault
# made on a Mac stays in step with its Windows copy. `com0` is a port nobody
# has, not a device; `¹²³` are too.
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"{kind}{digit}" for kind in ("com", "lpt") for digit in "123456789¹²³"}
)


def _in_name(char: str) -> bool:
    # Combining marks spell vowels in Hindi, Thai and others. U+FE0E and U+FE0F are
    # marks too, but belong to the emoji before them, which isn't kept either.
    return char.isalnum() or (unicodedata.category(char) in ("Mn", "Mc") and char not in "\ufe0e\ufe0f")


def is_device_name(name: str) -> bool:
    """True for `con`, `aux.md`, `COM1`, `lpt¹.txt`: a segment Windows turns into a device.

    The test is on the part before the first dot, as Windows does it, so
    `con.notes.md` is the console too and `console.md` is a page.
    """
    return name.split(".", 1)[0].rstrip(" ").lower() in _DEVICE_NAMES


def page_stem(title: str, ascii_stem: str) -> str:
    """File name (no `.md`) for `title`; `ascii_stem` is the caller's a-z0-9 slug of it.

    That slug is returned whenever nothing but a-z0-9 is left to keep, so ASCII
    titles keep their names. A digest stands in for what the name can't hold: the
    tail of a long title, a title with no letter or digit (an emoji), or a title
    that spells a Windows device.
    """
    text = unicodedata.normalize("NFC", GLYPH_SELECTORS.sub("", title.lower()))
    stem = "-".join("".join(c if _in_name(c) else " " for c in text).split())
    digest = hashlib.sha256((stem or " ".join(text.split())).encode("utf-8")).hexdigest()[:8]
    if is_device_name(stem) or is_device_name(ascii_stem):
        return f"{stem or ascii_stem}-{digest}"
    if stem.isascii() and (stem or title.isascii()):
        return ascii_stem
    if not stem:
        return f"{ascii_stem}-{digest}"
    raw = stem.encode("utf-8")
    if len(raw) <= MAX_STEM_BYTES:
        return stem
    head = raw[:MAX_STEM_BYTES - len(digest) - 1].decode("utf-8", errors="ignore")
    return f"{head.rstrip('-')}-{digest}"


def page_path(vault: Path, folder: str, title: str, ascii_stem: str) -> str:
    """Vault-relative path to write `title` to.

    Pages used to be named by `ascii_stem` alone. One still there under the same
    title stays the page for that title, so an update doesn't fork it — even
    once another title has taken the plain name.

    A name leaves symbols out, so `C++` and `C#` are both `c`. The first page
    keeps that name; the other title gets a digest of its own after the stem,
    instead of replacing the first page and reporting success. A page that
    already has a name keeps it, whichever of the two it is — but no page is
    ever looked for under a Windows device name, where a read blocks.
    """
    stem = page_stem(title, ascii_stem)
    path, old = f"{folder}/{stem}.md", f"{folder}/{ascii_stem}.md"
    own = f"{folder}/{stem}-{_digest(title)}.md"
    for page in (own, path) if path == old else (own, path, old):
        if not is_device_name(Path(page).name) and _has_title(vault / page, title):
            return page
    if not (vault / path).exists():
        return path
    # The plain name is another title's. The digest name would be taken only
    # by a title that literally reads like `<stem>-<digest>`; number on until
    # a name is free or is this title's own.
    candidate, number = own, 1
    while (vault / candidate).exists() and not _has_title(vault / candidate, title):
        number += 1
        candidate = f"{folder}/{stem}-{_digest(title)}-{number}.md"
    return candidate


def _digest(title: str) -> str:
    return hashlib.sha256(_title_key(title).encode("utf-8")).hexdigest()[:8]


def _has_title(page: Path, title: str) -> bool:
    try:
        text = page.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    found = str(parse_frontmatter(split_frontmatter(text)[0]).get("title") or "")
    return _title_key(found or page.stem) == _title_key(title)


def _title_key(title: str) -> str:
    """What makes two titles different pages: letters, digits, and the symbols
    a name drops that carry meaning.

    Case, spacing, emoji and the punctuation of a sentence don't, so an update
    that writes ``What's new`` for ``What's new?`` still finds its page.
    """
    text = unicodedata.normalize("NFC", GLYPH_SELECTORS.sub("", title.lower()))
    kept = "".join(
        c if _in_name(c) or c in _KEY_SYMBOLS or unicodedata.category(c) in ("Sm", "Sc") else " "
        for c in text
    )
    return " ".join(kept.split()) or " ".join(text.split())
