from __future__ import annotations

import io
import json
import re
import sys
import urllib.error
from pathlib import Path

import pytest

import obsidian_wiki.cli as cli
from obsidian_wiki import update_check

ROOT = Path(__file__).resolve().parents[1]
# `pip install -U obsidian-wiki`, `pipx upgrade obsidian-wiki`: upstream's PyPI package.
# Allowed only as `obsidian-wiki @ git+...` (a direct reference at the fork).
# Two branches, not an optional extra group: with `(?:\[...\])?(?! @ git\+)` the
# group is skipped on backtracking and `'obsidian-wiki[server] @ git+...'` matches.
_NAME = r"(?:obsidian-wiki\[[^\]]*\](?! @ git\+)|obsidian-wiki(?! @ git\+|\[))"
_UPGRADE = re.compile(
    rf"(?:pip3? install (?:-U|--upgrade)[^'\"\n]*?|pipx upgrade |uv tool upgrade )['\"]?{_NAME}"
)
# `pip install 'obsidian-wiki[server]'`: an extra is only ever asked for on an install
# that already runs this fork, so it is always a reinstall — of upstream, spelled so.
# In code the bare name is never right, extras or not.
_EXTRA = re.compile(
    r"(?:pip3? install|pipx install|uv tool install)(?: --[\w-]+)* ['\"]obsidian-wiki\[[^\]]*\](?! @ git\+)"
)
_BARE = re.compile(
    rf"(?:pip3? install|pipx install|uv tool install)(?: --[\w-]+)* ['\"]?{_NAME}"
)
# A quoted extra requirement on its own — `'obsidian-wiki[server]'` — in code is
# only ever an install requirement; the command around it may be assembled elsewhere.
_QUOTED_EXTRA = re.compile(r"['\"]obsidian-wiki\[[^\]]*\]['\"]")


@pytest.mark.parametrize(
    "latest,current,expected",
    [
        ("2026.11.4", "2026.11.3", True),
        ("2026.11.4", "2026.11.4.dev4+gfc5e714", True),  # release beats its own dev build
        ("2026.11.3", "2026.11.4.dev4+gfc5e714", False),  # dev build ahead of last release
        ("2026.11.4", "2026.11.4", False),
        ("2026.12.0", "2026.11.10", True),  # numeric, not string, comparison
        ("1.1.0", "1.0.9", True),  # 1.0.9 rolls into 1.1.0
        ("1.0.0", "2026.12.6.dev317+g1a2b3c4", True),  # built before the fork left the calendar line
        ("1.0.0", "2026.12.6", True),  # the calendar line is behind 1.x even without a dev marker
        ("2026.12.6", "1.0.0", False),  # and never the other way round
        ("", "2026.11.4", False),
    ],
)
def test_is_newer(latest: str, current: str, expected: bool) -> None:
    assert update_check.is_newer(latest, current) is expected


def test_an_install_from_before_the_version_line_switch_hears_of_the_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac that still reports `2026.12.6.dev317+g...` was built from the
    fork before it moved to `1.x`. 2026 sorts above 1 as numbers, so it was
    never told `1.0.0` is out; the notice is the source-build one, as for any
    `.dev` build."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: "1.0.0")
    line = update_check.notice("2026.12.6.dev317+g1a2b3c4", tmp_path / "c.json")
    assert "1.0.0 is released" in line and "source build (2026.12.6.dev317+g1a2b3c4)" in line, line
    assert "Upgrade:" not in line and "git+" not in line, line


def test_latest_version_caches_for_a_day_and_survives_offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = tmp_path / "update-check.json"
    calls = []

    def fetch() -> str:
        calls.append(1)
        return "2026.12.1"

    monkeypatch.setattr(update_check, "_fetch_latest", fetch)
    assert update_check.latest_version(cache, now=1000.0) == "2026.12.1"
    assert update_check.latest_version(cache, now=1000.0 + 3600) == "2026.12.1"
    assert len(calls) == 1  # second call served from cache

    def offline() -> str:
        raise OSError("no network")

    monkeypatch.setattr(update_check, "_fetch_latest", offline)
    later = 1000.0 + update_check.CHECK_INTERVAL + 1
    assert update_check.latest_version(cache, now=later) == "2026.12.1"  # keeps last known
    assert json.loads(cache.read_text())["checked_at"] == later  # attempt recorded, no retry storm


def test_notice_respects_opt_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", raising=False)  # off for the whole suite
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: "2099.1.1")
    cache = tmp_path / "c.json"
    assert "2099.1.1" in update_check.notice("2026.11.3", cache)
    monkeypatch.setenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", "1")
    assert update_check.notice("2026.11.3", cache) == ""


def test_notice_never_sends_a_source_build_to_pypi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A `.dev`/`+g` version was built from a checkout. A release install would
    put the release over it — and over whatever the checkout carries that the
    release does not — so the notice names the checkout, not the install command.
    The release is on the fork's `1.x` line, the only line its releases have."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", raising=False)  # off for the whole suite
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: "1.99.1")
    monkeypatch.setattr(update_check, "install_kind", lambda: "installed")  # CI's own checkout is editable
    cache = tmp_path / "c.json"
    for current in ("2099.1.0.dev7+g0abc123", "2099.1.0+g0abc123", "0.1.dev477+gc583f0833", "1.0.0+dev"):
        line = update_check.notice(current, cache)
        assert "1.99.1 is released" in line and "source build" in line, line
        assert "Upgrade:" not in line and "git+" not in line, line
    release = update_check.notice("1.99.0", cache)
    assert "Upgrade: pipx install --force git+" in release and "@v1.99.1" in release, release


def test_a_fork_release_is_never_pointed_at_pypi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wheel on PyPI is upstream's. Its calendar versions sort above the
    fork's `1.x` line, so comparing with PyPI told every `1.0.0` install to run
    `pipx upgrade obsidian-wiki` — which installs upstream over the fork."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", raising=False)
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: "1.0.1")
    monkeypatch.setattr(update_check, "install_kind", lambda: "installed")  # CI's own checkout is editable
    assert not hasattr(update_check, "PYPI_URL")
    assert "pypi.org" not in update_check.LATEST_RELEASE_URL

    line = update_check.notice("1.0.0", tmp_path / "c.json")

    assert "1.0.1 is available (you have 1.0.0)" in line, line
    assert "pipx upgrade obsidian-wiki" not in line and "pypi" not in line.lower(), line
    assert "git+https://github.com/nizabushangtianne3/obsidian-wiki@v1.0.1" in line, line


def test_fetch_latest_reads_the_latest_github_release_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The feed is the repository's latest release page: GitHub answers `/releases/latest`
    with a 302 whose Location names the tag. Not the REST API — its anonymous quota
    is 60 an hour per address, and the shared proxy this was measured behind had
    spent it, so the check went silent exactly when a release went out."""
    seen: list[str] = []

    def opener_with(status: int, location: str | None):
        class _Opener:
            def open(self, request, timeout):
                seen.append(request.full_url)
                assert timeout == update_check.TIMEOUT
                assert request.get_header("User-agent") == "obsidian-wiki-update-check"
                if status == 200:
                    return io.BytesIO(b"<html>no redirect</html>")
                raise urllib.error.HTTPError(
                    request.full_url, status, "Found", {"Location": location} if location else {}, None,
                )

        return _Opener()

    def build_opener(*handlers):
        assert any(h is update_check._NoRedirect or isinstance(h, update_check._NoRedirect) for h in handlers)
        return current[0]

    current = [opener_with(302, "https://github.com/nizabushangtianne3/obsidian-wiki/releases/tag/v1.0.1")]
    monkeypatch.setattr(update_check.urllib.request, "build_opener", build_opener)

    assert update_check._fetch_latest() == "1.0.1"
    assert seen == [update_check.LATEST_RELEASE_URL]

    # No release yet is a 404, and a page that does not redirect names no tag: both raise,
    # which `latest_version` turns into "" — silence, never a broken command.
    current[0] = opener_with(404, None)
    with pytest.raises(urllib.error.HTTPError):
        update_check._fetch_latest()
    current[0] = opener_with(200, None)
    with pytest.raises(ValueError):
        update_check._fetch_latest()
    assert "api.github.com" not in update_check.LATEST_RELEASE_URL


def _skill(root: Path, name: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n", encoding="utf-8")


def test_upgrade_refreshes_only_agents_setup_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    src = tmp_path / "bundled"
    _skill(src, "wiki-old")
    _skill(src, "wiki-new")  # shipped in the upgrade
    home = tmp_path / "home"
    claude = home / ".claude" / "skills"
    claude.mkdir(parents=True)
    (claude / "wiki-old").symlink_to(src / "wiki-old", target_is_directory=True)
    (claude / "my-own-skill").mkdir()  # user's, must survive
    codex = home / ".codex" / "skills"
    codex.mkdir(parents=True)  # exists but never set up: must stay empty

    config = tmp_path / "config"
    config.write_text('OBSIDIAN_VAULT_PATH="/v"\nOBSIDIAN_WIKI_VERSION="2026.11.2"\nEXTRA="keep"\n', encoding="utf-8")
    monkeypatch.setattr(cli, "skills_dir", lambda: src)
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", config)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "_version", lambda: "2026.11.3")
    monkeypatch.setattr(cli, "_SYMLINK_FALLBACK", False)

    cli._check_stale()

    assert (claude / "wiki-new").is_symlink()
    assert (claude / "my-own-skill").is_dir()
    assert list(codex.iterdir()) == []
    text = config.read_text()
    assert 'OBSIDIAN_WIKI_VERSION="2026.11.3"' in text and 'EXTRA="keep"' in text
    out = capsys.readouterr()
    assert out.out == ""  # stdout stays clean for --json callers
    assert "refreshed skills in 1 agent dir(s)" in out.err


def test_unchanged_version_refreshes_when_bundled_skills_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """An editable install keeps one version while its skills change daily.

    Keying the refresh on the version string alone left every agent copy a
    release behind the running code — the copy said "fully provisioned" and
    described behaviour the CLI no longer had.
    """
    src = tmp_path / "bundled"
    _skill(src, "wiki-old")
    home = tmp_path / "home"
    claude = home / ".claude" / "skills"
    claude.mkdir(parents=True)
    # A copy-mode install (what the user actually gets), holding old content.
    (claude / "wiki-old").mkdir()
    (claude / "wiki-old" / "SKILL.md").write_text("---\nname: wiki-old\n---\nold body\n", encoding="utf-8")

    config = tmp_path / "config"
    config.write_text(
        f'OBSIDIAN_VAULT_PATH="/v"\nOBSIDIAN_WIKI_VERSION="{cli._version()}"\n'
        f'OBSIDIAN_WIKI_SKILLS_SHA="{"f" * 32}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "skills_dir", lambda: src)
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", config)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "_SYMLINK_FALLBACK", False)

    cli._check_stale()

    assert (claude / "wiki-old" / "SKILL.md").read_text(encoding="utf-8") != "old body"
    assert cli._read_config_value("OBSIDIAN_WIKI_SKILLS_SHA") == cli.bundled_skills_digest()
    out = capsys.readouterr()
    assert out.out == ""
    assert "bundled skills changed" in out.err


def test_config_without_a_skills_digest_does_not_force_a_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A config written before this key existed must not refresh on every run."""
    src = tmp_path / "bundled"
    _skill(src, "wiki-old")
    home = tmp_path / "home"
    claude = home / ".claude" / "skills"
    claude.mkdir(parents=True)
    (claude / "wiki-old").mkdir()
    (claude / "wiki-old" / "SKILL.md").write_text("untouched\n", encoding="utf-8")
    config = tmp_path / "config"
    config.write_text(
        f'OBSIDIAN_VAULT_PATH="/v"\nOBSIDIAN_WIKI_VERSION="{cli._version()}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(cli, "skills_dir", lambda: src)
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", config)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path)

    cli._check_stale()

    assert (claude / "wiki-old" / "SKILL.md").read_text(encoding="utf-8") == "untouched\n"
    assert "refreshed" not in capsys.readouterr().err


def _track_startup_checks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the two startup nags with recorders and stub the subcommand body."""
    calls: list[str] = []

    def record(name: str, result):
        def stub():
            calls.append(name)
            return result
        return stub

    monkeypatch.setattr(cli, "_check_stale", record("stale", None))
    monkeypatch.setattr(cli, "_update_notice", record("update", "⬆️  obsidian-wiki 2099.1.1 is available"))
    monkeypatch.setattr(cli, "cmd_mcp", lambda args: calls.append("mcp-ran") or 0)
    monkeypatch.setattr(cli, "cmd_query", lambda args: calls.append("query-ran") or 0)
    return calls


def test_mcp_startup_skips_stale_and_update_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """`mcp` is a stdio server: nothing may run before the handshake or touch stderr.

    The update check hits PyPI with a 2s timeout whenever the day-old cache has
    expired, and prints an upgrade banner on stderr — the channel Codex records
    as "MCP server stderr" for every launch. Both happened on every `mcp` start
    because the exemption list in `main()` named every other hook-facing
    command but this one.
    """
    calls = _track_startup_checks(monkeypatch)
    assert cli.main(["mcp", "--vault", str(tmp_path)]) == 0

    assert calls == ["mcp-ran"]
    assert capsys.readouterr().err == ""


def test_ordinary_commands_still_run_the_startup_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The exemption is for `mcp` only; a plain command must keep nagging.

    Without this the test above would pass even if the exemption logic were
    deleted, because nothing else asserts the checks ever run.
    """
    calls = _track_startup_checks(monkeypatch)
    assert cli.main(["query", "anything", "--vault", str(tmp_path)]) == 0

    assert calls == ["stale", "update", "query-ran"]
    assert "2099.1.1" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv", [["recall", "--hook"], ["sync", "--hook", "--vault", "{vault}"]]
)
def test_hook_runs_skip_the_startup_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, argv: list[str]
) -> None:
    """The hooks' own invocations send stderr to /dev/null, so neither nag
    could be read there; they only added 25 ms to every prompt and, once a
    day, a PyPI round trip in front of it. `recall --hook` reads an empty
    payload from stdin; `sync --hook` is pointed at a vault without a remote."""
    calls = _track_startup_checks(monkeypatch)
    monkeypatch.setattr(cli, "cmd_recall", lambda args: calls.append("recall-ran") or 0)
    monkeypatch.setattr(cli, "cmd_sync", lambda args: calls.append("sync-ran") or 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))

    assert cli.main([part.format(vault=str(tmp_path)) for part in argv]) == 0

    assert calls == [argv[0] + "-ran"]
    assert capsys.readouterr().err == ""


def test_the_same_commands_typed_by_hand_still_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """The switch is the flag, not the command name: without `--hook`, `recall`
    and `sync` nag like any other command."""
    calls = _track_startup_checks(monkeypatch)
    monkeypatch.setattr(cli, "cmd_recall", lambda args: calls.append("recall-ran") or 0)
    monkeypatch.setattr(cli, "cmd_sync", lambda args: calls.append("sync-ran") or 0)

    assert cli.main(["recall", "anything", "--vault", str(tmp_path)]) == 0
    assert cli.main(["sync", "--vault", str(tmp_path)]) == 0

    assert calls == ["stale", "update", "recall-ran", "stale", "update", "sync-ran"]


@pytest.mark.parametrize("owner, taken_over", [("another live install", False), ("deleted install", True)])
def test_a_second_copy_does_not_take_over_the_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, owner: str, taken_over: bool
) -> None:
    """A PR checkout running a read-only command once repointed every skill link at itself."""
    installed, checkout = tmp_path / "installed", tmp_path / "checkout"
    for root in (installed, checkout):
        _skill(root / "skills", "wiki-query")
    claude = tmp_path / "home" / ".claude" / "skills"
    claude.mkdir(parents=True)
    recorded = installed if owner == "another live install" else tmp_path / "gone"
    (claude / "wiki-query").symlink_to(installed / "skills" / "wiki-query", target_is_directory=True)
    config = tmp_path / "config"
    before = f'OBSIDIAN_VAULT_PATH="/v"\nOBSIDIAN_WIKI_REPO="{recorded}"\nOBSIDIAN_WIKI_VERSION="1.0"\n'
    config.write_text(before, encoding="utf-8")
    monkeypatch.setattr(cli, "skills_dir", lambda: checkout / "skills")
    monkeypatch.setattr(cli, "HOME", tmp_path / "home")
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", config)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cli, "_version", lambda: "2.0")
    monkeypatch.setattr(cli, "_SYMLINK_FALLBACK", False)

    cli._check_stale()

    serving = checkout if taken_over else installed
    assert (claude / "wiki-query").resolve() == (serving / "skills" / "wiki-query").resolve()
    assert (config.read_text(encoding="utf-8") == before) is not taken_over
    out = capsys.readouterr()
    assert out.out == ""
    assert (str(installed) in out.err) is not taken_over


def test_install_spec_is_a_direct_reference_at_the_fork() -> None:
    """`obsidian-wiki[server]` on its own is upstream's PyPI project. Every install
    hint spells `install_spec`, so it must be a PEP 508 direct reference at this
    repository — the form pipx, pip and uv all accept with an extra (verified on
    pipx 1.7.12 and uv 0.14.0) — and never a bare name or index."""
    url = f"git+https://github.com/{update_check.REPO}"
    assert update_check.install_spec() == f"obsidian-wiki @ {url}@main"
    assert update_check.install_spec("server") == f"obsidian-wiki[server] @ {url}@main"
    assert url in update_check.UPGRADE_HINT and "pypi" not in update_check.UPGRADE_HINT.lower()


def test_install_kind_reads_what_pip_recorded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An editable install is known from `direct_url.json`, not the version: since the
    move off hatch-vcs it reports the plain static `1.0.0` (measured on a real
    `pip install -e`). uv's install from a local directory records `dir_info` without
    an `editable` key; an index install records nothing; malformed or missing files
    all read as a built copy, and no distribution at all as a checkout run in place."""
    import importlib.metadata as metadata

    record = tmp_path / "direct_url.json"

    class _Dist:
        files = [metadata.PackagePath("obsidian_wiki-1.0.0.dist-info/direct_url.json")]

        def locate_file(self, path) -> Path:
            return record

    class _FromAnIndex(_Dist):
        files = []

    def install(recorded: str | None) -> None:
        if recorded is not None:
            record.write_text(recorded, encoding="utf-8")

        def distribution(name: str):
            assert name == "obsidian-wiki"
            if recorded is None:
                raise metadata.PackageNotFoundError(name)
            return _FromAnIndex() if recorded == "<index>" else _Dist()

        monkeypatch.setattr(metadata, "distribution", distribution)

    install('{"url": "file:///x/repo", "dir_info": {"editable": true}}')
    assert update_check.install_kind() == "editable"
    install('{"url": "file:///x/repo", "dir_info": {}}')
    assert update_check.install_kind() == "installed"
    install('{"url": "file:///x/repo", "dir_info": {"editable": false}}')
    assert update_check.install_kind() == "installed"
    install("not json")
    assert update_check.install_kind() == "installed"
    install('{"url": "x", "dir_info": []}')
    assert update_check.install_kind() == "installed"
    install("<index>")
    assert update_check.install_kind() == "installed"
    install(None)
    assert update_check.install_kind() == "uninstalled"


def test_an_editable_install_is_not_sent_to_a_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The protection the `.dev` marker gave a checkout was lost with the static version:
    an editable install reports `1.0.0`, so once `1.99.1` is released it would be told to
    `pipx install` the release over the checkout being worked in. The recorded metadata
    is consulted only when the version looks like a release; a `.dev` build reads as before."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", raising=False)  # off for the whole suite
    monkeypatch.setattr(update_check, "_fetch_latest", lambda: "1.99.1")
    cache = tmp_path / "c.json"

    monkeypatch.setattr(update_check, "install_kind", lambda: "installed")
    assert "Upgrade: pipx install --force git+" in update_check.notice("1.0.0", cache)

    monkeypatch.setattr(update_check, "install_kind", lambda: "editable")
    line = update_check.notice("1.0.0", cache)
    assert "1.99.1 is released" in line and "editable install (1.0.0)" in line, line
    assert "Upgrade:" not in line and "git+" not in line, line
    assert "pip" not in line.replace("pip or pipx", ""), line

    line = update_check.notice("2099.1.0.dev7+g0abc123", cache)
    assert "source build (2099.1.0.dev7+g0abc123)" in line, line


def _shipped_texts():
    """(path, text, is_code) for everything that can tell a user what to run."""
    docs = [*ROOT.glob("*.md"), *ROOT.glob("docs/*.md"), *ROOT.glob("docs/releases/*.md"),
            *ROOT.glob("skills/*/SKILL.md")]
    code = [
        *(p for p in (ROOT / "obsidian_wiki").rglob("*.py") if p.name != "update_check.py"),
        *(ROOT / "obsidian_wiki/webui/assets").glob("*.js"),  # the committed bundle
        *(ROOT / "extensions").rglob("*.py"),
        *(p for p in (ROOT / "ui/src").rglob("*") if p.suffix in {".js", ".jsx"} and ".test." not in p.name),
    ]
    for path in docs:
        yield path, path.read_text(encoding="utf-8"), False
    for path in code:
        yield path, path.read_text(encoding="utf-8"), True


def test_no_shipped_command_resolves_the_upstream_pypi_name() -> None:
    """`pip install obsidian-wiki` is upstream's PyPI project: following such a command
    installs upstream over the fork, whatever the user was told they were getting —
    an upgrade, the server extra, the litellm extra, a repair. Found in the CLI's
    server-extra hint, the skills-dir error, the context-pack skill, two docs, the
    brain host and the web UI after update_check and SECURITY.md were fixed; the
    bare first install in README and docs (the PyPI badge with it) was the last
    of it, kept as upstream's identity until the owner chose the fork's address.
    No exemption is left: every install or upgrade command the fork ships must
    name the fork. `update_check.py` is not scanned: its docstring names the hazard."""
    offenders = []
    for path, text, is_code in _shipped_texts():
        for line_no, line in enumerate(text.splitlines(), 1):
            if (_UPGRADE.search(line) or _EXTRA.search(line) or _BARE.search(line)
                    or (is_code and _QUOTED_EXTRA.search(line))):
                offenders.append(f"{path.relative_to(ROOT)}:{line_no}: {line.strip()[:120]}")
    assert offenders == [], "\n".join(offenders)


def test_readme_install_commands_are_the_fork_requirement() -> None:
    """README's "60 seconds" block, its uv/pipx sentence and the viewer's server
    extra, in all three languages, plus the install docs, name the fork's address:
    the requirement `install_spec` spells, so the CLI's own hints and the docs cannot
    drift apart. The PyPI badge went with the PyPI install: it showed upstream's version."""
    requirement = update_check.install_spec()
    for name in ("README.md", "README_CN.md", "README_TW.md"):
        readme = (ROOT / name).read_text(encoding="utf-8")
        assert f"pip install '{requirement}'" in readme, name
        assert f"pip install '{update_check.install_spec('server')}'" in readme, name
        assert "img.shields.io/pypi/v/obsidian-wiki" not in readme, name
        assert "img.shields.io/github/v/release/nizabushangtianne3/obsidian-wiki" in readme, name
    for name in ("docs/installation.md", "docs/installation.zh-CN.md", "docs/python-api.md", "docs/cli.md"):
        assert f"pip install '{requirement}'" in (ROOT / name).read_text(encoding="utf-8"), name
