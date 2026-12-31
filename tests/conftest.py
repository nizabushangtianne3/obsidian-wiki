"""Shared pytest test fixtures for the obsidian-wiki test suite.

These are plain module-level helper functions (not @pytest.fixture) so their
signatures are explicit and tests call them directly:

    from conftest import make_project, _run_cli

They support the issue #167 code-graph backend tests: building throwaway git
projects, a fake codegraph CLI binary, and .codegraph index state.
"""

from __future__ import annotations

import json
import ntpath
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True, scope="session")
def _pin_subprocess_imports_to_this_checkout() -> None:
    """Make CLI subprocesses import this working tree, not an installed copy.

    Every test helper here spawns ``python -m obsidian_wiki.cli`` with a copy
    of ``os.environ``. Without this, ``sys.path[0]`` is the subprocess cwd, so a
    test that runs from a temp dir silently exercises whatever ``obsidian_wiki``
    happens to be pip-installed — which passes or fails for reasons unrelated to
    the code under test. Setting PYTHONPATH once here covers every helper.
    """
    os.environ["PYTHONPATH"] = os.pathsep.join(
        [str(REPO_ROOT), *([p] if (p := os.environ.get("PYTHONPATH")) else [])]
    )


@pytest.fixture(autouse=True)
def _no_pypi_update_check_in_subprocesses(monkeypatch) -> None:
    """Keep the PyPI update check out of every CLI subprocess.

    `cli.main` asks `update_check.notice` for a newer release before it runs
    most commands, and the answer is cached for a day under the config dir.
    `_home_outside_tmp_path` hands every test a fresh config dir, so in this
    suite that cache is always cold: each `python -m obsidian_wiki.cli` run
    made a real round trip to PyPI (up to its 2 s timeout, longer on a slow
    link) before doing the work under test, and the suite's timing depended on
    a third party being up. The check has its own opt-out and its own tests,
    which opt back in.
    """
    monkeypatch.setenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", "1")


def seed_vis_cache(monkeypatch, out_dir: Path) -> Path:
    """Pre-place a vis-network cache the build trusts, and pin the digest to it.

    `sessions-build` inlines vis-network into graph.html only when the bytes
    hash to the pinned `VIS_SHA256`, fetching them from unpkg into the output
    directory otherwise. A fresh tmp_path per test would turn every build into
    a real download. The stub stands in for the library — nothing in a build
    reads it — so the test pins the digest to the stub's.
    """
    import hashlib

    from obsidian_wiki import session_viz

    payload = b"// vis-network test stub\n" + b" " * 200_000
    monkeypatch.setattr(session_viz, "VIS_SHA256", hashlib.sha256(payload).hexdigest())
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / session_viz.VIS_CACHE).write_bytes(payload)
    return out_dir


def _utf8_text_kwargs(kwargs: dict) -> dict:
    """Pin UTF-8 on both ends of a text-mode pipe.

    `cli._configure_console_output` writes UTF-8 whenever stdout/stderr is not a
    tty, so the CLI's bytes are UTF-8 in every test that captures its output.
    `subprocess.run(text=True)` decodes with the *locale* unless told otherwise,
    and on a CI runner whose locale is cp1252 that decode raises inside
    `Popen._readerthread`. The thread dies, the buffer stays empty, and
    `communicate` then returns `stdout=None`/`stderr=None` — which surfaces as
    `TypeError: argument of type 'NoneType' is not iterable` in the test, far
    from the cause. (Local runs pass because UTF-8 mode is on, so the parent
    happens to decode with the same encoding the child wrote.)

    Setting it here covers every call site at once, including future ones,
    instead of annotating each `subprocess.run(text=True)` by hand.
    """
    if not kwargs.get("text") and not kwargs.get("universal_newlines"):
        return kwargs
    if kwargs.get("encoding"):
        return kwargs
    return {**kwargs, "encoding": "utf-8"}


_real_popen_init = subprocess.Popen.__init__


def _windows_systemroot_kwargs(kwargs: dict) -> dict:
    """A Windows child needs SYSTEMROOT even in a hand-built minimal env.

    Without it CryptGenRandom fails, and a python-build-standalone interpreter
    (the kind uv and conda install) dies at startup with
    `_Py_HashRandomization_Init: failed to get random numbers`. python.org
    builds survive, so the suite only showed this under uv's Python, in the
    tests that pass `env={"HOME": ..., "PATH": "/usr/bin:/bin", ...}` on purpose.
    Everything else they chose is kept.
    """
    env = kwargs.get("env")
    if os.name != "nt" or not isinstance(env, dict) or not os.environ.get("SYSTEMROOT"):
        return kwargs
    if any(key.upper() == "SYSTEMROOT" for key in env):
        return kwargs
    return {**kwargs, "env": {**env, "SYSTEMROOT": os.environ["SYSTEMROOT"]}}


def _utf8_popen_init(self, *args, **kwargs):
    _real_popen_init(self, *args, **_windows_systemroot_kwargs(_utf8_text_kwargs(kwargs)))


subprocess.Popen.__init__ = _utf8_popen_init


if os.name == "nt":
    # Tests fake the home directory through $HOME, the POSIX convention. Windows
    # Python reads USERPROFILE instead, so honour HOME here: in this process
    # through expanduser (which Path.home() uses), and in child processes by
    # mirroring it into their USERPROFILE.
    _real_expanduser = ntpath.expanduser
    _utf8_popen_init = subprocess.Popen.__init__  # the wrapper installed above

    def _home_aware_expanduser(path):
        home = os.environ.get("HOME")
        text = os.fspath(path)
        if home and isinstance(text, str) and text[:1] == "~" and text[1:2] in ("", "/", "\\"):
            return home + text[1:]
        return _real_expanduser(path)

    def _home_aware_popen_init(self, *args, env=None, **kwargs):
        base = os.environ if env is None else env
        if base.get("HOME"):
            env = {**base, "USERPROFILE": base["HOME"]}
        _utf8_popen_init(self, *args, env=env, **kwargs)

    ntpath.expanduser = _home_aware_expanduser
    subprocess.Popen.__init__ = _home_aware_popen_init


@pytest.fixture(autouse=True)
def _home_outside_tmp_path(tmp_path_factory, monkeypatch) -> None:
    """Keep the user's real config out of every test, on every platform.

    Two leaks, one fixture:

    * Windows keeps the temp dir inside the user's home, so every tmp_path is
      "under $HOME" and home-relative behaviour leaks into unrelated tests.
      Point HOME at a sibling of tmp_path, as on POSIX where /tmp is outside it.
    * `_resolve_global_config_dir` is XDG-first: a set `XDG_CONFIG_HOME` wins
      over any `HOME`, so a CI runner that exports it (GitHub's checkout step
      overrides HOME, and other runners set XDG) made every subprocess-based
      CLI test read the runner's real `obsidian-wiki/config` instead of the
      one the test wrote under `HOME`. `OBSIDIAN_VAULT_PATH` is cleared for
      the same reason: a preset vault short-circuits config lookup entirely.
    """
    if os.name == "nt":
        # Git for Windows reads HOME too; keep the runner's identity config.
        gitconfig = Path(_real_expanduser("~")) / ".gitconfig"
        if gitconfig.is_file() and "GIT_CONFIG_GLOBAL" not in os.environ:
            monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    # Every platform: `cli.HOME` is Path.home() at import time, and the pin
    # below reads $HOME to redirect it. Leaving HOME alone on POSIX pinned it
    # right back to /home/runner.
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    xdg = tmp_path_factory.mktemp("xdg-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.delenv("OBSIDIAN_VAULT_PATH", raising=False)


def _pin_global_config_constants(monkeypatch) -> None:
    """Pin the module-level config constants to the sandbox, not just the lookups.

    `_home_outside_tmp_path` redirects *lookups*: `_resolve_global_config_dir`
    reads the environment, so anything that resolves the directory after the
    fixture runs sees the sandbox. But `cli.GLOBAL_CONFIG_DIR` and
    `cli.GLOBAL_CONFIG` are plain module attributes. They are safe today only
    because `obsidian_wiki.cli` happens to be first imported from inside a test
    body — nothing enforces that. A top-level `import obsidian_wiki.cli` in any
    test module (eight already have one) binds them at collection time to the
    developer's real `~/.config/obsidian-wiki`, and every in-process
    `write_config()` then rewrites the user's config. That is how
    `OBSIDIAN_VAULT_PATH` got pointed at a throwaway test vault on 2026-12-20,
    and `obsidian-wiki sync` started answering "vault is not a git repo".

    A handful of tests patched these names by hand; the rest did not, which is
    a hand-written list waiting to drift. This pin is the single place that
    holds them. `HOME` is included because sibling helpers expand `~` through
    it. `tests/test_global_config_isolated.py` is the tripwire.
    """
    from obsidian_wiki import cli

    config_dir = Path(os.environ["XDG_CONFIG_HOME"]) / "obsidian-wiki"
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", config_dir)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", config_dir / "config")
    # Unconditional: `cli.HOME` is `Path.home()` at import time on every
    # platform, and `_home_outside_tmp_path` repoints `HOME` on every platform.
    monkeypatch.setattr(cli, "HOME", Path(os.environ["HOME"]))


@pytest.fixture(autouse=True)
def _global_config_module_constants_in_tmp(_home_outside_tmp_path, monkeypatch) -> None:
    _pin_global_config_constants(monkeypatch)


def make_project(tmp_path: Path, files: dict[str, str], *, git: bool = True) -> Path:
    """Write a mini source tree from files (relpath -> content) and, if git,
    commit it as an initial commit (needed for --since tests)."""
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    for relpath, content in files.items():
        path = project / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    if git:
        _git(project, "init", "-q")
        _git(project, "config", "user.email", "test@example.com")
        _git(project, "config", "user.name", "Wiki Tester")
        _git(project, "add", "-A")
        _git(project, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "initial commit")
    return project


def make_fake_codegraph_bin(tmp_path: Path) -> Path:
    """Copy tests/fixtures/codegraph_fake.py into a bin dir, chmod +x, and
    return the executable path (to pass as CODE_UNDERSTANDING_CODEGRAPH_BIN)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).parent / "fixtures" / "codegraph_fake.py"
    dest = bin_dir / "codegraph"
    dest.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if os.name == "nt":
        # Windows can't exec a shebang script; npm installs a .cmd shim instead.
        shim = bin_dir / "codegraph.cmd"
        shim.write_text(f'@"{sys.executable}" "%~dp0codegraph" %*\r\n', encoding="utf-8")
        return shim
    return dest


def build_index_state(project: Path, *, fresh: bool = True) -> None:
    """Create project/.codegraph/codegraph.db (empty; mtime matters) plus
    source.json. If fresh=False, backdate codegraph.db to 2000-01-01 so it
    is older than the tracked source files (stale index)."""
    codegraph_dir = project / ".codegraph"
    codegraph_dir.mkdir(parents=True, exist_ok=True)
    (codegraph_dir / "codegraph.db").write_bytes(b"")
    (codegraph_dir / "source.json").write_text(
        json.dumps({"sourceDir": str(project.resolve()), "version": 1}),
        encoding="utf-8",
    )
    if not fresh:
        stale = time.mktime((2000, 1, 1, 0, 0, 0, 0, 0, -1))
        os.utime(codegraph_dir / "codegraph.db", (stale, stale))


def _run_cli(
    cwd: Path,
    *args: str,
    env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run `python -m obsidian_wiki.cli <args>` in cwd with the current
    environment merged with env_overrides."""
    env = os.environ.copy()
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
    )


def make_repo_two_commits(tmp_path: Path) -> tuple[Path, str]:
    """A project with 2 commits: first adds src/foo.py + src/only_first.py,
    second modifies foo.py and adds src/bar.py (only_first.py untouched).
    Returns (project, sha_of_first_commit) for --since delta tests.
    The untouched third file makes the delta set ({foo, bar}) strictly
    smaller than the full tracked set ({foo, bar, only_first}), so tests
    actually prove --since filtering rather than passing vacuously."""
    project = make_project(
        tmp_path,
        {
            "src/foo.py": "def foo():\n    return 1\n",
            "src/only_first.py": "x = 1\n",
        },
    )
    sha_first = _git(project, "rev-parse", "HEAD").stdout.strip()
    (project / "src/foo.py").write_text("def foo():\n    return 2\n", encoding="utf-8")
    (project / "src/bar.py").write_text("def bar():\n    return 3\n", encoding="utf-8")
    _git(project, "add", "-A")
    _git(project, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "second commit")
    return project, sha_first


def _git(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        cwd=project,
        check=True,
    )
