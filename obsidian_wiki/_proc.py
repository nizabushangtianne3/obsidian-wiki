"""One place for "do not flash a console window" on Windows.

`git.exe` is a console-subsystem program. When a process that owns no console
starts it, Windows allocates one — a black window that appears on the desktop
for as long as the command runs. That is exactly what the Stop sync hook does:
the worker is detached with `DETACHED_PROCESS | CREATE_NO_WINDOW`, so every
`git` it spawns would pop its own window.

`CREATE_NO_WINDOW` gives the child a console that no user can see, which is the
documented fix. Every subprocess that can run from a detached worker (sync,
merge, hooks, the server) must pass these flags; the ones that are only ever
run from an interactive terminal do not need to, but nothing breaks if they do.
"""

from __future__ import annotations

import os
import subprocess


def no_window_flags() -> int:
    """`creationflags` that stop a child from getting a visible console."""
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def popen_kwargs(**overrides) -> dict:
    """Keyword arguments for `subprocess.run`/`Popen` with the flags applied.

    A caller that already passes `creationflags` keeps its own value; this only
    fills the flag in when the caller said nothing.
    """
    kwargs = {"creationflags": no_window_flags()} if os.name == "nt" else {}
    kwargs.update(overrides)
    return kwargs
