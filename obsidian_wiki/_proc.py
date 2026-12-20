"""One place for "do not flash a console window" on Windows.

`git.exe` is a console-subsystem program. When a process that owns no console
starts it, Windows allocates one — a black window that appears on the desktop
for as long as the command runs. That is exactly what the Stop sync hook does:
the worker is started with `CREATE_NO_WINDOW`, so it owns a hidden console of
its own and every `git` it spawns would otherwise pop a visible one.

`CREATE_NO_WINDOW` gives the child a console that no user can see, which is the
documented fix. Every subprocess that can run from a detached worker (sync,
merge, hooks, the server) must pass these flags; the ones that are only ever
run from an interactive terminal do not need to, but nothing breaks if they do.

Never combine it with `DETACHED_PROCESS`: that flag says "do not inherit the
parent's console", and for a console-subsystem child Windows answers by
allocating a *visible* one — it overrides `CREATE_NO_WINDOW`, so the flag that
was supposed to prevent the window never takes effect. See
`codex_hooks._auto_sync` for the worker launch that got this wrong once.
"""

from __future__ import annotations

import os
import subprocess


def no_window_flags() -> int:
    """`creationflags` that stop a child from getting a visible console."""
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
