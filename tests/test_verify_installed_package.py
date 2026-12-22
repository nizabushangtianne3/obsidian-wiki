"""Tests for scripts/verify_installed_package.py.

The script exists because syncing only `obsidian_wiki/*.py` leaves the
force-included skills, hooks and bootstrap files a release behind. Its whole
value is that the mapping comes from pyproject.toml rather than a second
hand-written list, so that is what these tests pin.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_installed_package.py"


def _load():
    spec = importlib.util.spec_from_file_location("verify_installed_package", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _installed_package(tmp_path: Path) -> Path:
    """A one-module installed package plus its `_data` directory."""
    installed = tmp_path / "installed"
    (installed / "obsidian_wiki").mkdir(parents=True)
    (installed / "obsidian_wiki" / "server.py").write_text("x = 1\n", encoding="utf-8")
    (installed / "obsidian_wiki" / "_data").mkdir()
    return installed / "obsidian_wiki" / "_data"


def _with_mcp_listing(monkeypatch: pytest.MonkeyPatch, stdout: str) -> list:
    """Make the script's process listing return `stdout`.

    `_report_processes` reads the start time of every `obsidian_wiki.cli mcp`
    process through PowerShell. These tests feed it the three columns that
    command prints — pid, parent pid, start time — instead of depending on what
    happens to be running on the test machine. Returns the list each fake call
    appends its command to, for the tests that check what it asked for.
    """
    class Result:
        pass

    Result.stdout = stdout
    commands: list = []

    def fake_run(*args, **kwargs):
        commands.append(args[0])
        return Result()

    monkeypatch.setattr(subprocess, "run", fake_run)
    return commands


def _reported_pids(output: str) -> list[str]:
    """The PIDs the script printed one line for, in order."""
    return [line.split()[1] for line in output.splitlines() if line.lstrip().startswith("PID ")]


class TestVerifyInstalledPackage:
    def test_mapping_is_read_from_pyproject_not_duplicated(self) -> None:
        module = _load()
        mapping = module._force_includes()
        # Extract the same section independently, so the test does not just
        # restate the script's own parser.
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        section = re.search(
            r"^\[tool\.hatch\.build\.targets\.wheel\.force-include\]\s*$(.*?)(?=^\[|\Z)",
            text,
            re.MULTILINE | re.DOTALL,
        ).group(1)
        expected = dict(
            re.findall(r'^"([^"]+)"\s*=\s*"([^"]+)"\s*$', section, re.MULTILINE)
        )
        assert mapping == expected
        # The whole point: these are the files a .py-only sync would miss.
        assert mapping["skills"] == "obsidian_wiki/_data/skills"
        assert ".claude/hooks/wiki-session-recap.sh" in mapping
        # The script itself ships in _data/scripts, so it must be covered too.
        assert mapping["scripts"] == "obsidian_wiki/_data/scripts"

    def test_reports_a_stale_file_and_passes_when_synced(self, tmp_path: Path) -> None:
        module = _load()
        source = tmp_path / "src" / "skills"
        installed = tmp_path / "installed"
        (source / "alpha").mkdir(parents=True)
        (source / "alpha" / "SKILL.md").write_text("new\n", encoding="utf-8")
        stale = installed / "skills" / "alpha"
        stale.mkdir(parents=True)
        (stale / "SKILL.md").write_text("old\n", encoding="utf-8")

        original = module._force_includes
        module._force_includes = lambda: {"src/skills": "obsidian_wiki/_data/skills"}
        try:
            # The script resolves sources relative to its own repo root.
            module.REPO = tmp_path
            assert module.main(["--data-root", str(installed)]) == 1
            shutil.copyfile(source / "alpha" / "SKILL.md", stale / "SKILL.md")
            assert module.main(["--data-root", str(installed)]) == 0
        finally:
            module._force_includes = original

    def test_missing_installed_file_is_reported(self, tmp_path: Path) -> None:
        module = _load()
        source = tmp_path / "src" / "hooks"
        source.mkdir(parents=True)
        (source / "hook.sh").write_text("echo hi\n", encoding="utf-8")
        installed = tmp_path / "installed"
        installed.mkdir()

        original = module._force_includes
        module._force_includes = lambda: {"src/hooks": "obsidian_wiki/_data/hooks"}
        try:
            module.REPO = tmp_path
            assert module.main(["--data-root", str(installed)]) == 1
        finally:
            module._force_includes = original

    def test_refuses_without_an_installed_package(self, tmp_path: Path) -> None:
        module = _load()
        assert module.main(["--data-root", str(tmp_path / "absent")]) == 2

    def test_reports_processes_that_started_before_the_package_changed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A synced file is not a loaded file.

        `obsidian_wiki.cli mcp` imports its modules once at startup. A process
        started before the package changed keeps answering with the old code,
        and the hash check above it still says OK — so the check has to compare
        process start time against the newest module's mtime.
        """
        module = _load()
        data_root = _installed_package(tmp_path)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        # A second into the future: `st_mtime` is rounded up to the filesystem's
        # 100 ns tick on Windows, and a process started "now" can land one tick
        # before the module it imported.
        new = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        # pid, parent, started — two independent servers, no launcher pair.
        _with_mcp_listing(monkeypatch, f"111\t1\t{old}\n222\t1\t{new}\n")
        assert module._report_processes(data_root) == 1
        # The exit code is boolean, so the count lives in the printed lines —
        # that is the number the user reads.
        output = capsys.readouterr().out
        assert _reported_pids(output) == ["111", "222"]
        assert "STALE CODE" in output.split("PID 222")[0]
        assert "current" in output.split("PID 222")[1]
        assert "1 MCP process(es) started before the package changed" in output

    def test_counts_a_launcher_and_its_child_as_one_server(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A venv `python.exe` is a launcher that spawns the real interpreter.

        Both match `obsidian_wiki.cli mcp` on the command line, so a single
        stale server used to read as two — and the exit code said "2 processes"
        when the user had exactly one session to restart."""
        module = _load()
        data_root = _installed_package(tmp_path)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        # launcher 900 → child 901; one server, two rows, both stale.
        _with_mcp_listing(monkeypatch, f"900\t1\t{old}\n901\t900\t{old}\n")
        assert module._report_processes(data_root) == 1
        output = capsys.readouterr().out
        # The launcher (900) is skipped; only the child is reported.
        assert _reported_pids(output) == ["901"]
        assert "1 MCP process(es) started before the package changed" in output

    def test_counts_the_plugin_launcher_whose_command_line_never_names_cli(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The Codex plugin starts its server with `python ./scripts/mcp_server.py`,
        which runs `cli mcp` in-process: matching `obsidian_wiki.cli mcp` alone
        answered "no running MCP processes" beside one 159 commits stale."""
        module = _load()
        data_root = _installed_package(tmp_path)
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        commands = _with_mcp_listing(monkeypatch, f"17720\t17164\t{old}\n")
        assert module._report_processes(data_root) == 1
        command = " ".join(commands[0])
        assert "mcp_server" in command and "obsidian_wiki.cli mcp" in command


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
