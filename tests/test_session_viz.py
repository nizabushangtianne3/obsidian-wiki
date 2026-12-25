"""`session_viz.vis_library`: inline the graph library only when it is the pinned bytes.

The suite pre-seeds a cache (`conftest.seed_vis_cache`) so no build talks to
unpkg, which leaves the download, its verification and its fallbacks covered
only here.
"""

from __future__ import annotations

import hashlib
import io
import re

import pytest

from obsidian_wiki import session_viz


class _Response(io.BytesIO):
    """The slice of urlopen's return value that vis_library uses."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _network(monkeypatch: pytest.MonkeyPatch, body: bytes | None) -> list[str]:
    """Serve *body* from urlopen, or fail when it is None; return the URLs asked for."""
    asked: list[str] = []

    def urlopen(url, timeout):
        asked.append(url)
        if body is None:
            raise OSError("offline")
        return _Response(body)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return asked


def _pin(monkeypatch: pytest.MonkeyPatch, payload: bytes) -> bytes:
    """Make *payload* the reviewed library as far as this test is concerned."""
    monkeypatch.setattr(session_viz, "VIS_SHA256", hashlib.sha256(payload).hexdigest())
    return payload


LIBRARY = b"var vis = {/*" + b"x" * 700_000 + b"}"
CDN_TAG = f'<script src="{session_viz.VIS_URL}"></script>'


def test_the_library_url_is_pinned_to_a_release():
    """An unqualified unpkg path follows every new release: a fresh cache would
    be whatever shipped that week, and the digest below could not be fixed."""
    assert re.fullmatch(
        r"https://unpkg\.com/vis-network@" + re.escape(session_viz.VIS_VERSION)
        + r"/standalone/umd/vis-network\.min\.js",
        session_viz.VIS_URL,
    )
    assert re.fullmatch(r"[0-9a-f]{64}", session_viz.VIS_SHA256)


def test_a_cached_library_is_inlined_without_asking_the_network(tmp_path, monkeypatch):
    (tmp_path / session_viz.VIS_CACHE).write_bytes(_pin(monkeypatch, LIBRARY))
    asked = _network(monkeypatch, None)
    assert session_viz.vis_library(tmp_path) == f"<script>{LIBRARY.decode()}</script>"
    assert asked == []


def test_a_fetched_library_is_inlined_escaped_and_cached(tmp_path, monkeypatch):
    body = _pin(monkeypatch, b"var vis = 1;</script>" + LIBRARY)
    asked = _network(monkeypatch, body)
    html = session_viz.vis_library(tmp_path)
    # The library's own text must not be able to close our script element.
    assert html.startswith("<script>var vis = 1;<\\/script>") and html.endswith("</script>")
    assert asked == [session_viz.VIS_URL]
    assert (tmp_path / session_viz.VIS_CACHE).read_bytes() == body
    assert session_viz.vis_library(tmp_path) == html
    assert asked == [session_viz.VIS_URL], "the second call is served from the cache"


def test_offline_falls_back_to_the_pinned_cdn_tag_and_caches_nothing(tmp_path, monkeypatch):
    asked = _network(monkeypatch, None)
    assert session_viz.vis_library(tmp_path) == CDN_TAG
    assert asked == [session_viz.VIS_URL]
    assert not (tmp_path / session_viz.VIS_CACHE).exists()


@pytest.mark.parametrize("body", [b"var vis = " * 1000, b"x" * 700_000])
def test_a_body_that_is_not_the_pinned_bytes_is_never_kept(tmp_path, monkeypatch, body):
    """Truncated, or the right size with the wrong bytes — a tampered response
    is the case the digest exists for. The cache is only refetched when it is
    missing, so keeping either would serve it for good."""
    _pin(monkeypatch, LIBRARY)
    asked = _network(monkeypatch, body)
    assert session_viz.vis_library(tmp_path) == CDN_TAG
    assert not (tmp_path / session_viz.VIS_CACHE).exists()
    assert asked == [session_viz.VIS_URL]


def test_a_cache_left_by_an_older_release_is_replaced_by_the_pinned_one(tmp_path, monkeypatch):
    """Before the pin, the cache held whatever unpkg served that day. It does
    not match the digest, so the build fetches once and keeps the reviewed
    bytes from then on."""
    cache = tmp_path / session_viz.VIS_CACHE
    cache.write_bytes(b"// vis-network 9.1.2\n" + b" " * 700_000)
    asked = _network(monkeypatch, _pin(monkeypatch, LIBRARY))
    assert session_viz.vis_library(tmp_path) == f"<script>{LIBRARY.decode()}</script>"
    assert asked == [session_viz.VIS_URL]
    assert cache.read_bytes() == LIBRARY


def test_no_output_dir_means_no_download(tmp_path, monkeypatch):
    asked = _network(monkeypatch, _pin(monkeypatch, LIBRARY))
    assert session_viz.vis_library(None) == CDN_TAG
    assert asked == []
    assert list(tmp_path.iterdir()) == []