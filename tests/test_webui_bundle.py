"""The committed web viewer bundle must agree with itself.

`obsidian_wiki/webui/` is a build output committed by hand (`cd ui && npm run
build`), and Vite puts a content hash in every asset name. A commit that
carries the new `index.html` but not the new chunk — or leaves the old chunk
behind — opens a blank page with a 404 on the script, and nothing in the
Python suite would notice: the server only reads `index.html` and mounts
`assets/`. This reads what the server would serve and checks the references
both ways, without a browser.
"""

from __future__ import annotations

import re
from pathlib import Path

import obsidian_wiki

WEBUI = Path(obsidian_wiki.__file__).with_name("webui")
_REFERENCE = re.compile(r'/ui/(?:assets/)?[^"\'\s)]+')


def _index() -> str:
    return (WEBUI / "index.html").read_text(encoding="utf-8")


def _scripts() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in sorted((WEBUI / "assets").glob("*.js")))


def test_index_html_points_only_at_files_that_are_shipped() -> None:
    referenced = sorted(set(_REFERENCE.findall(_index())))
    assert referenced, "index.html references nothing under /ui/"
    for reference in referenced:
        relative = reference.removeprefix("/ui/")
        assert (WEBUI / relative).is_file(), f"index.html points at {reference}, which is not in obsidian_wiki/webui"


def test_every_shipped_asset_is_still_referenced() -> None:
    """A chunk or image nobody references is the old one a half-applied rebuild left behind."""
    served = _index() + _scripts()
    for path in sorted((WEBUI / "assets").iterdir()):
        assert path.name in served, f"{path.name} is shipped but neither index.html nor a script references it"
