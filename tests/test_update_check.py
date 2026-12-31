from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

import obsidian_wiki.cli as cli
from obsidian_wiki import update_check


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
    assert not hasattr(update_check, "PYPI_URL")
    assert "pypi.org" not in update_check.LATEST_RELEASE_URL

    line = update_check.notice("1.0.0", tmp_path / "c.json")

    assert "1.0.1 is available (you have 1.0.0)" in line, line
    assert "pipx upgrade obsidian-wiki" not in line and "pypi" not in line.lower(), line
    assert "git+https://github.com/nizabushangtianne3/obsidian-wiki@v1.0.1" in line, line


def test_fetch_latest_reads_the_latest_github_release_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """The feed is the repository's latest release; its tag carries the version."""
    seen: list[str] = []

    class _Response:
        def __enter__(self) -> "_Response":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps({"tag_name": "v1.0.1", "draft": False, "prerelease": False}).encode()

    def urlopen(request, timeout):
        seen.append(request.full_url)
        assert timeout == update_check.TIMEOUT
        return _Response()

    monkeypatch.setattr(update_check.urllib.request, "urlopen", urlopen)

    assert update_check._fetch_latest() == "1.0.1"
    assert seen == [update_check.LATEST_RELEASE_URL]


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
