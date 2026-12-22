"""Activate a plugin render once Codex has completely quit.

The one safe moment to activate a plugin is after Codex has completely quit,
which is usually the moment nobody is at the keyboard to run a command.

So ``codex-plugin install`` starts this process detached and without a
window whenever Codex is running; it waits for that moment and then runs the
same install again. It keeps no plugin directory as its own working directory,
writes what it is doing into the JSON record it was started with
(``codex-plugin status`` reads that), and never acts on a schedule that was
cancelled or already finished while it waited.

Why nothing activates under a running Codex: it judges the plugin's hooks by
the trust it loaded at its own start, so a copy installed later fails every
hook there with "plugin contents changed; hook approval required" until it
restarts (measured on codex-cli 0.179, with an unchanged and with a changed
hook declaration). The rename of an entry a process holds as its working
directory, which Windows refuses, is the older reason.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from obsidian_wiki import codex_plugin as plugin

# How long one blocking wait on the running processes may last before the
# waiter looks again for a Codex that started meanwhile.
POLL_SECONDS = 5.0
# The gap between the polls that must all be quiet. Short on purpose: a desktop
# app reopened within a few seconds would otherwise come back on the old copy.
QUIET_POLL_SECONDS = 1.0
# Polls in a row with no Codex process and no pinned entry before acting: the
# app-server goes first and the desktop app a moment later, and a cache entry
# is released only once the process holding it is gone.
QUIET_POLLS = 2
# Codex may be relaunched in the seconds between quitting and the install
# reaching `plugin add`; each round then simply waits for the next quit.
ATTEMPTS = 5


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, record: dict) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _describe(running: list, held: dict) -> str:
    parts = []
    if running:
        parts.append("codex pid " + ", ".join(str(pid) for pid in running))
    for name, error in sorted(held.items()):
        parts.append(f"cache entry {name} held (error {error})")
    return "; ".join(parts) or "nothing"


def wait_for_codex_to_quit(record: dict, *, processes: Callable[[], list],
                           pinned: Callable[[Path], dict],
                           sleep: Callable[[float], None], clock: Callable[[], float],
                           report: Callable[[str], None] = lambda _text: None,
                           still_scheduled: Callable[[], bool] = lambda: True,
                           block: Optional[Callable[[list, float], None]] = None,
                           quiet_polls: int = QUIET_POLLS) -> str:
    """Block until no Codex process is left and no installed entry is pinned.

    Returns ``"quit"`` when that moment came, ``"expired"`` at the record's
    deadline, or ``"cancelled"`` when the schedule was withdrawn meanwhile.
    ``block`` waits on the running processes themselves, so their exit is seen
    at once; without it the loop sleeps ``POLL_SECONDS`` per round.
    """
    deadline_at = clock() + float(record.get("deadline") or plugin.WAITER_TIMEOUT)
    quiet, last = 0, None
    while True:
        if not still_scheduled():
            return "cancelled"
        running, held = sorted(processes()), pinned(Path(record["codex_home"]))
        if running or held:
            quiet = 0
        else:
            quiet += 1
            if quiet >= quiet_polls:
                return "quit"
        text = _describe(running, held)
        if text != last:
            last = text
            report(text)
        if clock() >= deadline_at:
            return "expired"
        if running and block is not None:
            block(running, POLL_SECONDS)
        else:
            sleep(POLL_SECONDS if running else QUIET_POLL_SECONDS)


def run(state_path: Path, *, processes: Callable[[], list] = plugin.codex_processes,
        pinned: Callable[[Path], dict] = plugin.pinned_entries,
        sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
        install: Callable[..., dict] = plugin.install, log: Callable[[str], None] = print,
        block: Optional[Callable[[list, float], None]] = None) -> int:
    """Wait out the running Codex, then install; say how it went in the record."""
    try:
        record = _load(state_path)
    except (OSError, ValueError):
        return 0  # withdrawn (`uninstall` deleted it) before this process got going
    if record.get("state") != "waiting":
        log(f"{_stamp()} nothing to do: the schedule is {record.get('state')}")
        return 0
    record["pid"] = os.getpid()
    _save(state_path, record)

    def mine() -> bool:
        """Whether the schedule on disk is still this process's to finish.

        A later install overwrites the record and starts its own waiter. One
        that kept waiting would run `plugin add` beside it the moment Codex
        quits, and write its stale version back over the newer record.
        """
        try:
            current = _load(state_path)
        except (OSError, ValueError):
            return False
        return current.get("state") == "waiting" and current.get("pid") == record["pid"]

    def report(text: str) -> None:
        if not mine():
            return
        record["waiting_for"], record["checked"] = text, _stamp()
        _save(state_path, record)
        log(f"{_stamp()} {text}")

    version = record.get("version", "")
    log(f"{_stamp()} waiting for Codex to quit before activating v{version}")
    for attempt in range(1, ATTEMPTS + 1):
        reason = wait_for_codex_to_quit(record, processes=processes, pinned=pinned, sleep=sleep,
                                        clock=clock, report=report, still_scheduled=mine,
                                        block=block)
        if reason != "quit":
            if reason == "expired":
                record.update(state="expired", finished=_stamp(),
                              detail=f"no Codex-free moment within {int(record.get('deadline') or 0)} s")
                _save(state_path, record)
                log(f"{_stamp()} gave up waiting: {record['detail']}")
            else:
                log(f"{_stamp()} schedule withdrawn; nothing activated")
            return 1 if reason == "expired" else 0
        record.update(state="installing", installing_at=_stamp(), attempt=attempt)
        _save(state_path, record)
        log(f"{_stamp()} Codex is gone; installing v{version}")
        try:
            outcome = install(Path(record["codex_home"]), vault=record.get("vault", ""),
                              replace_loose=record.get("replace_loose", True),
                              trust_hooks=record.get("trust_hooks", False),
                              when_codex_exits=False)
        except Exception as exc:  # the record is the only place this process can say anything
            record.update(state="failed", finished=_stamp(), detail=f"{type(exc).__name__}: {exc}"[:400])
            _save(state_path, record)
            log(f"{_stamp()} activation failed: {record['detail']}")
            return 1
        registered = outcome["registered"]
        if registered.get("status") == "ok":
            trusted = len(outcome.get("trusted", []))
            record.update(state="done", finished=_stamp(), detail=registered.get("detail", ""),
                          installed_version=outcome["version"], trusted=trusted)
            _save(state_path, record)
            log(f"{_stamp()} activated v{outcome['version']}; {trusted} hook(s) trusted")
            return 0
        if not registered.get("blocked") or attempt == ATTEMPTS:
            record.update(state="failed", finished=_stamp(),
                          detail=registered.get("detail", ""), hint=registered.get("hint", ""))
            _save(state_path, record)
            log(f"{_stamp()} activation failed: {record['detail']}")
            return 1
        log(f"{_stamp()} Codex came back before the install reached `plugin add`; waiting again")
        record.update(state="waiting", waiting_for="")
        _save(state_path, record)
    return 1


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=f"python -m {plugin.WAITER_MODULE}",
        description="Activate the rendered Obsidian Wiki plugin once Codex has completely quit.")
    parser.add_argument("state", help="the activation record `codex-plugin install --when-codex-exits` wrote")
    arguments = parser.parse_args(argv)
    # Never hold a plugin directory as the cwd: that is the pin this process waits out.
    os.chdir(tempfile.gettempdir())
    try:
        return run(Path(arguments.state), log=lambda text: print(text, flush=True),
                   block=plugin.wait_for_processes)
    except Exception as exc:
        print(f"{_stamp()} activation crashed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
