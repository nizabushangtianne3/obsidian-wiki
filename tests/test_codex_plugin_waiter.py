"""The detached waiter that activates a render once Codex has completely quit."""

from __future__ import annotations

import itertools
import json
import os
from pathlib import Path

from obsidian_wiki import codex_plugin_waiter as waiter


def _record(home: Path, **overrides) -> dict:
    return {"state": "waiting", "pid": 0, "version": "1+render.new", "codex_home": str(home),
            "vault": "/tmp/vault", "replace_loose": False, "trust_hooks": True,
            "started": "2026-12-23T00:00:00+00:00", "deadline": 1000, **overrides}


class World:
    """What the waiter sees on each poll: one frame per poll, the last one repeats."""

    def __init__(self, frames) -> None:
        self.frames = list(frames)
        self.seen = ([], {})

    def processes(self):
        if len(self.frames) > 1:
            self.seen = self.frames.pop(0)
        else:
            self.seen = self.frames[0]
        return self.seen[0]

    def pinned(self, _home):
        return self.seen[1]


def _clock(step: float = 1.0):
    counter = itertools.count(step=step)
    return lambda: next(counter)


def _outcome(status: str, **extra) -> dict:
    return {"version": "1+render.new", "trusted": ["SessionStart"] if status == "ok" else [],
            "registered": {"status": status, "detail": "fine" if status == "ok" else "pinned again",
                           "commands": [], **extra}}


def test_waiter_activates_once_no_codex_process_and_no_pinned_entry_remain(tmp_path: Path) -> None:
    """The app-server goes first, the MCP server it started lets go of the
    cache entry a moment later; only two quiet polls in a row mean Codex is
    gone. The install gets the flags the schedule was made with."""
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")
    world = World([([17164], {}), ([17164], {"0.1+render.old": 32}), ([], {"0.1+render.old": 32}),
                  ([], {}), ([], {})])
    calls, lines = [], []

    def install(home, **kwargs):
        calls.append((home, kwargs))
        return _outcome("ok")

    code = waiter.run(state, processes=world.processes, pinned=world.pinned, sleep=lambda _seconds: None,
                      clock=_clock(), install=install, log=lines.append)
    assert code == 0 and calls == [(tmp_path, {"vault": "/tmp/vault", "replace_loose": False,
                                               "trust_hooks": True, "when_codex_exits": False})]
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["state"] == "done" and record["pid"] == os.getpid()
    assert record["installed_version"] == "1+render.new" and record["trusted"] == 1
    assert record["waiting_for"] == "nothing"
    assert any("activated v1+render.new; 1 hook(s) trusted" in line for line in lines)


def test_waiter_waits_again_when_codex_is_relaunched_before_the_install_lands(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")
    world = World([([], {})])
    results = iter([_outcome("manual", blocked=True, hint="quit Codex"), _outcome("ok")])
    calls = []

    def install(home, **kwargs):
        calls.append(home)
        return next(results)

    code = waiter.run(state, processes=world.processes, pinned=world.pinned, sleep=lambda _seconds: None,
                      clock=_clock(), install=install, log=lambda _line: None)
    assert code == 0 and len(calls) == 2
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["state"] == "done" and record["attempt"] == 2


def test_waiter_blocks_on_the_running_processes_and_keeps_the_quiet_gap_short(tmp_path: Path) -> None:
    """While Codex runs the waiter waits on the processes themselves — Windows
    signals a handle the moment one exits — instead of ticking, and the quiet
    polls are a second apart: a desktop app reopened within seconds must not
    come back on the old copy because the activation was still sleeping."""
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")
    world = World([([17164], {}), ([17164], {}), ([], {}), ([], {})])
    slept, blocked = [], []
    code = waiter.run(state, processes=world.processes, pinned=world.pinned, sleep=slept.append,
                      clock=_clock(), install=lambda *_args, **_kwargs: _outcome("ok"),
                      log=lambda _line: None, block=lambda pids, seconds: blocked.append((pids, seconds)))
    assert code == 0
    assert blocked == [([17164], waiter.POLL_SECONDS)] * 2
    assert slept == [waiter.QUIET_POLL_SECONDS]  # the second quiet poll returns before sleeping


def test_waiter_gives_up_at_the_deadline_without_touching_the_plugin(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path, deadline=5)), encoding="utf-8")
    world = World([([17164], {})])
    calls = []
    code = waiter.run(state, processes=world.processes, pinned=world.pinned, sleep=lambda _seconds: None,
                      clock=_clock(2.0), install=lambda *_args, **_kwargs: calls.append(1), log=lambda _line: None)
    assert code == 1 and calls == []
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["state"] == "expired" and "5 s" in record["detail"]


def test_waiter_stops_when_uninstall_withdraws_the_schedule(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")
    calls, polls = [], []

    def processes():
        polls.append(1)
        if len(polls) == 2:  # `uninstall` runs while the waiter sleeps
            record = json.loads(state.read_text(encoding="utf-8"))
            record.update(state="cancelled", detail="uninstall withdrew the schedule")
            state.write_text(json.dumps(record), encoding="utf-8")
        return [17164]

    code = waiter.run(state, processes=processes, pinned=lambda _home: {}, sleep=lambda _seconds: None,
                      clock=_clock(), install=lambda *_args, **_kwargs: calls.append(1), log=lambda _line: None)
    assert code == 0 and calls == [] and len(polls) == 2
    # The canceller's record stands; the waiter adds nothing to it.
    assert json.loads(state.read_text(encoding="utf-8"))["detail"] == "uninstall withdrew the schedule"


def test_waiter_stops_when_a_later_install_replaces_its_schedule(tmp_path: Path) -> None:
    """Two renders staged under one open Codex: the newer install overwrites the
    record and starts its own waiter. The older one must stop at its next poll
    — two `plugin add` at the same moment is a race — even on the poll where
    Codex seems gone, and must not write its stale record back over the new one."""
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path, version="1+render.old")), encoding="utf-8")
    calls, polls = [], []

    def processes():
        polls.append(1)
        if len(polls) == 2:  # the newer install runs, and Codex quits, while the waiter sleeps
            state.write_text(json.dumps(_record(tmp_path, version="1+render.new", pid=4242)), encoding="utf-8")
            return []
        return [17164]

    code = waiter.run(state, processes=processes, pinned=lambda _home: {}, sleep=lambda _seconds: None,
                      clock=_clock(), install=lambda *_args, **_kwargs: calls.append(1), log=lambda _line: None)
    assert code == 0 and calls == []
    record = json.loads(state.read_text(encoding="utf-8"))
    assert (record["version"], record["pid"], record["state"]) == ("1+render.new", 4242, "waiting")
    assert "waiting_for" not in record  # the replaced waiter reported nothing into the newer record


def test_waiter_leaves_a_finished_schedule_alone(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path, state="done")), encoding="utf-8")
    before = state.read_text(encoding="utf-8")
    calls, lines = [], []
    code = waiter.run(state, processes=lambda: [], pinned=lambda _home: {}, sleep=lambda _seconds: None,
                      clock=_clock(), install=lambda *_args, **_kwargs: calls.append(1), log=lines.append)
    assert code == 0 and calls == [] and state.read_text(encoding="utf-8") == before
    assert any("nothing to do" in line for line in lines)


def test_waiter_starts_cleanly_when_the_record_is_already_gone(tmp_path: Path) -> None:
    assert waiter.run(tmp_path / "missing.json", install=lambda *_args, **_kwargs: None) == 0


def test_waiter_records_a_failed_activation(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")

    def install(*_args, **_kwargs):
        raise RuntimeError("render exploded")

    lines = []
    code = waiter.run(state, processes=lambda: [], pinned=lambda _home: {}, sleep=lambda _seconds: None,
                      clock=_clock(), install=install, log=lines.append)
    assert code == 1
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["state"] == "failed" and "render exploded" in record["detail"]
    assert any("activation failed" in line for line in lines)


def test_waiter_reports_the_plugin_add_failure_it_could_not_outwait(tmp_path: Path) -> None:
    state = tmp_path / "activation.json"
    state.write_text(json.dumps(_record(tmp_path)), encoding="utf-8")
    code = waiter.run(state, processes=lambda: [], pinned=lambda _home: {}, sleep=lambda _seconds: None,
                      clock=_clock(), install=lambda *_args, **_kwargs: _outcome("manual", hint="quit Codex"),
                      log=lambda _line: None)
    assert code == 1
    record = json.loads(state.read_text(encoding="utf-8"))
    assert record["state"] == "failed" and record["detail"] == "pinned again" and record["hint"] == "quit Codex"
