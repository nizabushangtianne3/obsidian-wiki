"""`session_viz.vis_library`: inline the graph library when it can be trusted.

The suite pre-seeds the cache (`conftest.seed_vis_cache`) so no build talks to
unpkg, which leaves the download and its two fallbacks covered only here.
"""

from __future__ import annotations

import io

import pytest

from obsidian_wiki import session_viz


def _body(head: bytes = b"") -> bytes:
    """A download that clears the size floor, optionally starting with *head*."""
    return head + b" " * session_viz.VIS_MIN_BYTES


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


CDN_TAG = f'<script src="{session_viz.VIS_URL}"></script>'


def test_a_cached_library_is_inlined_without_asking_the_network(tmp_path, monkeypatch):
    (tmp_path / session_viz.VIS_CACHE).write_bytes(_body())
    asked = _network(monkeypatch, None)
    assert session_viz.vis_library(tmp_path) == f"<script>{_body().decode()}</script>"
    assert asked == []


def test_a_fetched_library_is_inlined_escaped_and_cached(tmp_path, monkeypatch):
    body = _body(b"var vis = 1;</script>")
    asked = _network(monkeypatch, body)
    html = session_viz.vis_library(tmp_path)
    # The library's own text must not be able to close our script element.
    assert html.startswith("<script>var vis = 1;<\\/script>") and html.endswith("</script>")
    assert asked == [session_viz.VIS_URL]
    assert (tmp_path / session_viz.VIS_CACHE).read_bytes() == body
    assert session_viz.vis_library(tmp_path) == html
    assert asked == [session_viz.VIS_URL], "the second call is served from the cache"


def test_offline_falls_back_to_the_cdn_tag_and_caches_nothing(tmp_path, monkeypatch):
    asked = _network(monkeypatch, None)
    assert session_viz.vis_library(tmp_path) == CDN_TAG
    assert asked == [session_viz.VIS_URL]
    assert not (tmp_path / session_viz.VIS_CACHE).exists()


def test_a_truncated_download_is_not_kept(tmp_path, monkeypatch):
    """Under the size floor the body may be half a file. The cache is only
    refetched when it is missing, so keeping it would serve a broken library
    for good."""
    asked = _network(monkeypatch, b"var vis = " * 1000)
    assert session_viz.vis_library(tmp_path) == CDN_TAG
    assert not (tmp_path / session_viz.VIS_CACHE).exists()
    assert asked == [session_viz.VIS_URL]


def test_no_output_dir_means_no_download(tmp_path, monkeypatch):
    asked = _network(monkeypatch, _body())
    assert session_viz.vis_library(None) == CDN_TAG
    assert asked == []
    assert list(tmp_path.iterdir()) == []
