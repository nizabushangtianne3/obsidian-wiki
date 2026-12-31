"""Tell the user when a newer release of this repository is out.

Checks the GitHub Releases of this repository at most once a day and caches
the answer next to the global config — through the web redirect of
``/releases/latest``, not the REST API (see ``_fetch_latest``). Every failure is silent: no network, a
slow GitHub or an unreadable cache only mean no notice, never a broken
command. Set
``OBSIDIAN_WIKI_NO_UPDATE_CHECK=1`` to switch the check off; CI runs skip it too.

Not PyPI. The ``obsidian-wiki`` project there belongs to the upstream
repository: its calendar versions (``2026.12.x``) always sort above this
fork's ``1.x`` line, and ``pipx upgrade obsidian-wiki`` would install upstream
over the fork — every local fix gone. A fork release is compared with the
fork's releases only, and the hint reinstalls from the fork.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = "nizabushangtianne3/obsidian-wiki"
FORK_URL = f"https://github.com/{REPO}"
# What pip, pipx and uv must be given to get this fork. The bare name
# `obsidian-wiki` is upstream's project on PyPI: a command that spells it installs
# upstream over the fork. Verified against pipx 1.7.12, pip and uv 0.14.0: all
# three accept a PEP 508 direct reference with an extra, and `--force` keeps the
# existing tool venv instead of adding a second install.
FORK_GIT = f"git+{FORK_URL}"
LATEST_RELEASE_URL = f"https://github.com/{REPO}/releases/latest"
CHECK_INTERVAL = 24 * 60 * 60
TIMEOUT = 2.0
# `.dev4`, `.dev4+gabc1234`, `+gabc1234`, `+dev`: built from a source checkout
# at a commit no release names.
SOURCE_BUILD = re.compile(r"\.dev\d+|\+g[0-9a-f]{7,}|\+dev")
# Upstream's calendar line, which this fork left for `1.x`. An install built
# before the switch still reports one (`2026.12.6.dev317+g...`), and as plain
# numbers 2026 beats 1 — so it would never hear of a fork release.
CALENDAR_LINE = re.compile(r"^20\d\d\.\d")
# The wheel on PyPI is upstream's; the fork's wheel is the tag's source.
UPGRADE_HINT = (
    f"pipx install --force {FORK_GIT}@v{{latest}}  "
    f"(or: pip install --force-reinstall {FORK_GIT}@v{{latest}})"
)


def install_spec(extra: str | None = None) -> str:
    """Requirement that installs this fork — with *extra* — into whatever runs it.

    ``obsidian-wiki[server]`` on its own names upstream's PyPI project, so a hint
    spelled that way replaces every local fix with upstream's release. ``main``
    rather than a tag: the running version does not imply one exists (the static
    ``1.0.0`` predates the first tag, and a checkout has none), and a tag that is
    missing fails the command the user was told to run.
    """
    name = "obsidian-wiki" + (f"[{extra}]" if extra else "")
    return f"{name} @ {FORK_GIT}@main"


def _key(version: str) -> tuple:
    """Order release versions; a dev/pre build sorts below its release, and the
    calendar line this fork left sorts below every `1.x` version.

    ``2026.11.4.dev4+gabc`` -> (0, (2026, 11, 4), 0), ``2026.11.4`` -> (0, (2026, 11, 4), 1),
    ``1.0.0`` -> (1, (1, 0, 0), 1).
    """
    m = re.match(r"(\d+(?:\.\d+)*)(.*)", version.strip())
    if not m:
        return (1, (), 0)
    release = tuple(int(p) for p in m.group(1).split("."))
    line = 0 if CALENDAR_LINE.match(version.strip()) else 1
    return (line, release, 0 if m.group(2).lstrip(".+") else 1)


def is_newer(latest: str, current: str) -> bool:
    return bool(latest) and _key(latest) > _key(current)


def install_kind() -> str:
    """``editable`` for ``pip install -e``, ``installed`` for a built copy, ``uninstalled``
    when the package has no metadata at all (a checkout run through ``python -m``).

    The version string can no longer tell: since the move off hatch-vcs an editable
    install reports the static ``1.0.0``, with none of the markers ``SOURCE_BUILD`` looks
    for. What pip recorded at install time still does.
    """
    from importlib.metadata import PackageNotFoundError, distribution

    try:
        dist = distribution("obsidian-wiki")
    except PackageNotFoundError:
        return "uninstalled"
    # Located through RECORD and read as the UTF-8 PEP 610 says it is; pip records
    # it for a git URL, a local directory and an editable install, never for an index.
    recorded = next((f for f in dist.files or () if f.name == "direct_url.json"), None)
    if recorded is None:
        return "installed"
    try:
        info = json.loads(Path(dist.locate_file(recorded)).read_text(encoding="utf-8"))
        return "editable" if info["dir_info"].get("editable") else "installed"
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "installed"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """``/releases/latest`` answers 302 to the release's page; the tag is in the Location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _fetch_latest() -> str:
    """The tag of the release GitHub marks as this repository's latest.

    Read from the redirect of ``/releases/latest``, not the REST API: the API's
    anonymous quota is 60 requests an hour per source address, and one shared
    proxy address exhausts it — measured as a 403 through a local proxy at the
    moment this fork's first release went out, while the web endpoint answered
    the same question in half a second. No releases yet is a 404, like before.
    """
    request = urllib.request.Request(LATEST_RELEASE_URL, headers={"User-Agent": "obsidian-wiki-update-check"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        if exc.code != 302 or not exc.headers.get("Location"):
            raise
        return str(exc.headers["Location"]).rsplit("/", 1)[-1].lstrip("v")
    raise ValueError(f"{LATEST_RELEASE_URL} did not redirect to a release")


def latest_version(cache_file: Path, now: float | None = None) -> str:
    """The newest release tag, from a cache younger than a day or a fresh fetch."""
    now = time.time() if now is None else now
    cached: dict = {}
    try:
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    if "checked_at" in cached and now - float(cached["checked_at"]) < CHECK_INTERVAL:
        return str(cached.get("latest", ""))
    try:
        latest = _fetch_latest()
    except Exception:
        latest = str(cached.get("latest", ""))
    # Record the attempt even when it failed, so an offline machine pays the
    # timeout once a day rather than on every command.
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps({"checked_at": now, "latest": latest}), encoding="utf-8")
    except OSError:
        pass
    return latest


def notice(current: str, cache_file: Path) -> str:
    """One line to print when an upgrade exists, else ``""``."""
    if os.environ.get("OBSIDIAN_WIKI_NO_UPDATE_CHECK", "").strip() not in ("", "0", "false") or os.environ.get("CI"):
        return ""
    latest = latest_version(cache_file)
    if not is_newer(latest, current):
        return ""
    if SOURCE_BUILD.search(current):
        kind = "a source build"
    elif install_kind() == "editable":
        kind = "an editable install"
    else:
        return f"⬆️  obsidian-wiki {latest} is available (you have {current}). Upgrade: {UPGRADE_HINT.format(latest=latest)}"
    # A release install would replace the checkout — a `.dev` build or an editable
    # install — and whatever the checkout carries that the release does not.
    return (f"⬆️  obsidian-wiki {latest} is released; this is {kind} ({current}). "
            "Update it from the checkout it was built from, not with pip or pipx.")

