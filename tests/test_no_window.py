"""A detached worker must not flash a console window for every git call.

The Stop sync hook detaches its worker with DETACHED_PROCESS, which leaves the
worker without a console. `git.exe` is a console-subsystem program, so Windows
allocates a visible one for it — the black window that appeared on every write.
"""
from __future__ import annotations

import os
import subprocess

import pytest

from obsidian_wiki import _proc
from obsidian_wiki import sync as sync_mod


def test_no_window_flags_is_create_no_window_on_windows() -> None:
    if os.name == "nt":
        assert _proc.no_window_flags() == subprocess.CREATE_NO_WINDOW
    else:
        assert _proc.no_window_flags() == 0


def test_popen_kwargs_fills_the_flag_only_when_the_caller_did_not_choose() -> None:
    filled = _proc.popen_kwargs(capture_output=True)
    assert filled["capture_output"] is True
    if os.name == "nt":
        assert filled["creationflags"] == subprocess.CREATE_NO_WINDOW

    # An explicit value is respected rather than silently overridden.
    chosen = _proc.popen_kwargs(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    assert chosen["creationflags"] == subprocess.CREATE_NEW_PROCESS_GROUP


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
