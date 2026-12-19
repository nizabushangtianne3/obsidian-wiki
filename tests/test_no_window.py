"""A detached worker must not flash a console window for every git call.

The Stop sync hook detaches its worker with DETACHED_PROCESS, which leaves the
worker without a console. `git.exe` is a console-subsystem program, so Windows
allocates a visible one for it — the black window that appeared on every write.
"""
from __future__ import annotations

import ast
import os
import pathlib
import subprocess

import pytest

from obsidian_wiki import _proc
from obsidian_wiki import sync as sync_mod


def test_no_window_flags_is_create_no_window_on_windows() -> None:
    if os.name == "nt":
        assert _proc.no_window_flags() == subprocess.CREATE_NO_WINDOW
    else:
        assert _proc.no_window_flags() == 0


def test_sync_git_helper_passes_the_no_window_flag(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    seen: list = []

    def fake_run(*args, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout="", stderr="")

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    sync_mod._git(tmp_path, "status", "--porcelain")
    assert seen, "_git did not reach subprocess.run"
    if os.name == "nt":
        assert seen[0].get("creationflags") == subprocess.CREATE_NO_WINDOW


def test_sync_clone_and_conflict_reads_are_quiet_too(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The clone path spawns git outside `_git`, so it needs the flag too."""
    seen: list = []

    def fake_run(*args, **kwargs):
        seen.append(kwargs)
        return subprocess.CompletedProcess(args[0], 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(sync_mod.subprocess, "run", fake_run)
    vault = tmp_path / "v"
    vault.mkdir()
    sync_mod.configure_sync(vault, "https://example.com/remote.git")
    clone_calls = [k for k in seen if "creationflags" in k]
    assert clone_calls, "no git call carried creationflags"
    if os.name == "nt":
        assert all(k["creationflags"] == subprocess.CREATE_NO_WINDOW for k in clone_calls)


def test_every_subprocess_call_in_the_package_passes_creationflags() -> None:
    """One `subprocess.run` without the flag is one black window on Windows.

    `519f245` fixed the six calls that were reachable from the Stop hook and
    left the rest: `batch.py`'s git probe, the three code-understanding
    backends, and the WebUI's `claude` CLI calls. None of them ran from a
    console-less parent then, so none of them flashed — until the WebUI's
    `start_job` thread, which has no console, called `_run_job`. This test
    reads every module's AST, so a call added next month is covered the day
    it is written, not the day someone notices a window.

    A call is compliant when it passes `creationflags=` as a keyword, or
    unpacks a dict (`**kwargs`) that the caller built. Anything else fails.
    """
    package = pathlib.Path(__file__).resolve().parents[1] / "obsidian_wiki"
    offenders: list[str] = []
    for path in sorted(package.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess" and func.attr in {
                        "run", "Popen", "check_output", "check_call", "call"}):
                continue
            keywords = {kw.arg for kw in node.keywords}
            has_starstar = any(kw.arg is None for kw in node.keywords)
            if "creationflags" not in keywords and not has_starstar:
                offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders, f"subprocess calls without creationflags: {offenders}"
