"""Package the Codex integration as one plugin instead of 40 loose pieces.

Three things used to land in three places when someone pointed Codex at a
vault: every skill copied into ``~/.codex/skills``, four handlers appended to
``~/.codex/hooks.json``, and an ``[mcp_servers.*]`` table the user wrote into
``config.toml`` by hand. Removing any one of them left the others behind, and
an upgrade re-copied the skills but not the other two.

A Codex plugin carries all three: ``skills/``, ``hooks/hooks.json`` and
``.mcp.json`` live under one directory and ``codex plugin remove`` disables
them together. This module renders that directory from the running install
and registers it with Codex through a local marketplace.

What makes it more than a copy: Codex validates the two JSON files before it
loads them. A plugin MCP server may only start a bare executable name or a
``./``-relative script, with ``cwd`` under the plugin root; a hook command
likewise cannot name a path outside the plugin. Neither may name the venv's
``python.exe`` or the vault, which are the two paths this integration needs.

So both files point at the scripts beside them, and those scripts read the
machine-specific paths from ``plugin.local.json`` in the same directory. The
launcher then has to run the package with *that* interpreter's libraries,
from the bare ``python`` Codex is allowed to start. It puts the venv's
``site-packages`` on ``sys.path`` instead of spawning a second process: one
more process would add a full stdio relay to the MCP handshake, and that
handshake already loses Codex's optional-server grace by a few hundred
milliseconds. ``pyvenv.cfg`` records the interpreter version the venv was
built on; the launcher refuses to load libraries from another minor version
rather than fail later with an unrelated import error.
"""

from __future__ import annotations

import hashlib
import csv
import json
import os
import signal
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from obsidian_wiki._proc import PYTHON_ENV, no_window_flags, package_python
from obsidian_wiki.codex_hooks import PLUGIN_ID

PLUGIN_NAME = "obsidian-wiki"
MARKETPLACE_NAME = "obsidian-wiki"
MARKETPLACE_DIRNAME = f"{MARKETPLACE_NAME}-marketplace"
MANIFEST_DIR = ".codex-plugin"
LOCAL_FILENAME = "plugin.local.json"
MCP_SERVER_NAME = "wiki-memory"
# What the deferred activation is doing, for `codex-plugin status` to show.
ACTIVATION_FILENAME = "obsidian-wiki-plugin-activation.json"
# The module started detached to finish an upgrade a running Codex kept back.
WAITER_MODULE = "obsidian_wiki.codex_plugin_waiter"
# Windows starts the waiter inside the job of the Codex that scheduled it, and
# a job goes down with its last handle: without this flag the waiter died with
# that Codex (12-23 19:31, one second after it quit), at the very moment it
# existed for, and the staged render then waited for nobody. A job that forbids
# breakaway answers ERROR_ACCESS_DENIED (5); the spawn retries without it.
WAITER_BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
# How long that process waits for Codex to quit before it gives up.
WAITER_TIMEOUT = 7 * 24 * 3600
# What `codex plugin add` says when a process holds the installed copy.
LOCK_FAILURES = ("remains active", "failed to back up plugin cache entry")
# The bare executable Codex may start for a plugin. Resolved through PATH, so
# the launcher checks that this interpreter can load the venv's libraries.
BARE_PYTHON = "python"
PLUGIN_TABLE = f'[plugins."{PLUGIN_ID}"]'
# Skills directories Codex scans. `.codex/skills` is Codex's own; `.agents/skills`
# is the generic tree that OpenCode, Aider, Droid and Pi read as well, which is
# why the install says so when it empties it: a loose copy in either shows up
# beside the plugin's `obsidian-wiki:<name>` entry and the agent sees two of each.
CODEX_SKILL_DIRS = ((".codex", "skills"), (".agents", "skills"))


class PluginError(Exception):
    """The plugin cannot be rendered on this machine; the message says why."""


def _default_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")).expanduser()


def _home(codex_home: Optional[Path]) -> Path:
    return Path(codex_home) if codex_home else _default_codex_home()


def marketplace_root(codex_home: Optional[Path] = None) -> Path:
    """The directory ``codex plugin marketplace add`` points at."""
    return _home(codex_home) / "plugins" / MARKETPLACE_DIRNAME


def plugin_root(codex_home: Optional[Path] = None) -> Path:
    """The rendered plugin. Codex copies it into its cache on install."""
    return marketplace_root(codex_home) / "plugins" / PLUGIN_NAME


def config_path(codex_home: Optional[Path] = None) -> Path:
    return _home(codex_home) / "config.toml"


def is_codex_scanned(target: Path) -> bool:
    """Whether *target* is a skills directory Codex scans."""
    return tuple(Path(target).resolve().parts[-2:]) in CODEX_SKILL_DIRS


def _config_state(codex_home: Optional[Path] = None) -> tuple[bool, bool]:
    """``(registered, enabled)`` as Codex's ``config.toml`` records them."""
    config = config_path(codex_home)
    if not config.is_file():
        return False, False
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False, False
    table = ""
    registered = enabled = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            table = stripped
            registered = registered or table == PLUGIN_TABLE
            continue
        if table == PLUGIN_TABLE and "=" in stripped:
            key, _, value = stripped.partition("=")
            if key.strip() == "enabled":
                enabled = value.strip().strip('"').lower() == "true"
    return registered, enabled


def registered(codex_home: Optional[Path] = None) -> bool:
    """Whether Codex's ``config.toml`` has this plugin's table."""
    return _config_state(codex_home)[0]


def enabled(codex_home: Optional[Path] = None) -> bool:
    """Whether Codex has this plugin registered and enabled."""
    return _config_state(codex_home)[1]


def codex_scanned_skill_dirs(codex_home: Optional[Path] = None) -> list[Path]:
    """The global skills directories Codex scans, for the install to empty.

    `.codex/skills` lives under ``CODEX_HOME``; `.agents/skills` under the user
    profile regardless of ``CODEX_HOME``.
    """
    return [_home(codex_home) / "skills", Path.home() / ".agents" / "skills"]


def _local_path(root: Path) -> Path:
    return root / "scripts" / LOCAL_FILENAME


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _skills_source() -> tuple[Path, list[str]]:
    """The bundled skills, through the same lookup ``setup`` uses.

    A wheel keeps them under ``_data/skills`` and a source checkout beside the
    package; ``cli.skills_dir`` knows both and honours ``OBSIDIAN_WIKI_REPO``.
    A second lookup here would drift from the one that installs loose skills.
    """
    from obsidian_wiki import cli

    try:
        source = cli.skills_dir()
    except FileNotFoundError as exc:
        raise PluginError(str(exc)) from exc
    return source, cli.list_skills()


def marketplace_catalog() -> dict:
    """The ``.agents/plugins/marketplace.json`` that lists this one plugin."""
    return {
        "name": MARKETPLACE_NAME,
        "interface": {"displayName": "Obsidian Wiki"},
        "plugins": [
            {
                "name": PLUGIN_NAME,
                "source": {"source": "local", "path": f"./plugins/{PLUGIN_NAME}"},
                # Codex accepts only ON_INSTALL or ON_USE here; this plugin
                # needs no account, so it never prompts either way.
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            }
        ],
    }


def manifest(skills: list[str], version: str = "") -> dict:
    import obsidian_wiki
    from obsidian_wiki._version import FORK_URL

    return {
        "name": PLUGIN_NAME,
        "version": version or obsidian_wiki.__version__,
        "description": (
            "Obsidian Wiki: a local markdown knowledge base the agent must search at the start "
            "of every conversation and capture into at the end. Bundles the wiki skills, the "
            "wiki-memory MCP server and the session hooks as one unit."
        ),
        "author": {"name": "Ar9av", "url": "https://github.com/Ar9av"},
        "homepage": FORK_URL,
        "repository": FORK_URL,
        "license": "MIT",
        "keywords": ["obsidian", "knowledge-base", "memory", "agent-memory", "second-brain"],
        "skills": "./skills/",
        "mcpServers": "./.mcp.json",
        "interface": {
            "displayName": "Obsidian Wiki",
            "shortDescription": "Search the local wiki first; capture into it last",
            "longDescription": (
                "Searches a local Obsidian vault at the start of every conversation, injects "
                "relevant pages on each prompt, and reminds the agent to save conclusions at "
                "the end of the turn. Ships the wiki-memory MCP server and every wiki skill."
            ),
            "category": "Productivity",
            "capabilities": ["Interactive", "Read", "Write"],
        },
        # For a person reading the manifest; Codex discovers skills from the directory.
        "x-bundled-skills": skills,
    }


def mcp_config() -> dict:
    """The plugin's ``.mcp.json``. Machine-specific paths stay out of it."""
    return {
        "mcpServers": {
            MCP_SERVER_NAME: {
                "command": BARE_PYTHON,
                "cwd": ".",
                "args": ["./scripts/mcp_server.py"],
                # The handshake takes about a second cold; the server gets its
                # own startup timeout rather than the shared optional-server grace.
                "startup_timeout_sec": 30,
            }
        }
    }


def _hook_command(event: str, name: str = "") -> str:
    """The command in ``${PLUGIN_ROOT}``, never ``./``.

    A plugin hook has no ``cwd``: Codex runs it in the session's working
    directory, which for a new chat is a fresh folder without ``scripts/``.
    ``./scripts/hook.py`` then exits 2 and Codex blocks the message.
    """
    return " ".join([BARE_PYTHON, '"${PLUGIN_ROOT}/scripts/hook.py"', event, name]).strip()


def hooks_config() -> dict:
    """The plugin's ``hooks/hooks.json``, mirroring the four loose handlers."""
    return {
        "description": "Obsidian Wiki session context: SessionStart recap, UserPromptSubmit recall, Stop capture gate.",
        "hooks": {
            "SessionStart": [{"matcher": "", "hooks": [{
                "type": "command", "command": _hook_command("SessionStart"),
                "timeout": 10, "additionalContextLimit": 3000}]}],
            "UserPromptSubmit": [{"matcher": "", "hooks": [{
                "type": "command", "command": _hook_command("UserPromptSubmit"),
                "timeout": 10, "additionalContextLimit": 900}]}],
            "Stop": [
                {"matcher": "", "hooks": [{
                    "type": "command", "command": _hook_command("Stop", "capture"), "timeout": 10}]},
                {"matcher": "", "hooks": [{
                    "type": "command", "command": _hook_command("Stop", "sync"), "timeout": 5}]},
            ],
        },
    }


LAUNCHER = '''"""Start the Obsidian Wiki integration with the venv's libraries.

Codex may only launch this plugin through a bare ``python``; that interpreter
need not be the one the package is installed into. ``plugin.local.json`` next
to this file names the venv. Its ``site-packages`` goes on ``sys.path`` here,
so the package runs in this process instead of behind a stdio relay.
"""
from __future__ import annotations

import os
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _bootstrap() -> dict:
    local = json.loads((HERE / "plugin.local.json").read_text(encoding="utf-8"))
    package = Path(local["package_parent"])
    site = Path(local["site_packages"])
    built_on = version = None
    # Recorded by the renderer: the cfg sits two levels above site-packages on
    # Windows and three on POSIX, and deriving that here got it wrong once.
    cfg = Path(local.get("pyvenv_cfg") or "")
    if cfg.is_file():
        for line in cfg.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home":
                built_on = Path(value.strip())
            elif key.strip() == "version":
                version = value.strip()
    running = "%d.%d.%d" % sys.version_info[:3]
    if version and running.split(".")[:2] != version.split(".")[:2]:
        # Another minor version than the venv was built on: compiled
        # extensions in site-packages target another ABI.
        raise SystemExit(
            f"obsidian-wiki plugin: Codex started this plugin with Python {running} "
            f"({sys.executable}) but the package is installed on Python {version} "
            f"(built on {built_on}). Install obsidian-wiki into the interpreter Codex "
            "starts, or point the plugin's mcpServers command at it."
        )
    # The package first, so the plugin runs the copy that rendered it; then the
    # venv's dependencies (the same directory for a normal install), ahead of
    # whatever the base interpreter carries in its own site-packages — `python`
    # on PATH is the base interpreter, and a fastapi it happens to have is not
    # the one this package was installed against.
    #
    # `site.addsitedir` rather than a bare path entry: it also runs the
    # directory's `.pth` files, which is how pywin32 gets `pywin32_system32`
    # onto the path. The venv's own interpreter does this at startup; the base
    # interpreter only does it for *its* site dirs, so without this the server
    # extra dies on `No module named 'pywintypes'`.
    if site != package:
        import site as _site

        before = list(sys.path)
        _site.addsitedir(str(site))
        # `addsitedir` appends, which would leave the venv behind the base
        # interpreter's own site-packages; move it, and whatever its `.pth`
        # files appended, up to right after the package.
        added = sys.path[len(before):]
        del sys.path[len(before):]
        sys.path[1:1] = added
    sys.path.insert(0, str(package))
    # Children this process spawns (`sync-worker`, the git merge driver, a
    # retrying `sync --hook`) must run on the interpreter the package is
    # installed in: on this one `-m obsidian_wiki.<module>` cannot import it.
    # `_proc.reexec` reads this.
    os.environ["OBSIDIAN_WIKI_PYTHON"] = local["python"]
    return local


_LOCAL = _bootstrap()
VAULT = _LOCAL.get("vault", "")


def _argv() -> list[str]:
    args = sys.argv[1:]
    if "--vault" not in args and VAULT:
        args = [*args, "--vault", VAULT]
    return args
'''

MCP_LAUNCHER = LAUNCHER + '''


import tempfile

# This server lives as long as the Codex session. Codex starts it with
# `cwd: "."`, and a process holds its working directory for exactly that
# long: an upgrade renames the installed cache entry out of the way first, so
# with the directory pinned it fails ("failed to back up plugin cache entry",
# os error 5; or "while <version> remains active") until Codex is restarted.
# Nothing the server does reads a relative path, so it steps out.
os.chdir(tempfile.gettempdir())


def main() -> int:
    from obsidian_wiki import cli

    if VAULT:
        os.environ["OBSIDIAN_VAULT_PATH"] = VAULT
    # stdio opens no listener; the HTTP server's API key guards nothing here.
    os.environ["WIKI_ALLOW_ANONYMOUS"] = "1"
    return cli.main(["mcp", *_argv()])


if __name__ == "__main__":
    raise SystemExit(main())
'''

HOOK_LAUNCHER = LAUNCHER + '''


def main() -> int:
    from obsidian_wiki import codex_hooks

    return codex_hooks.run(_argv())


if __name__ == "__main__":
    raise SystemExit(main())
'''

def _package_location() -> tuple[Path, Path, Optional[Path], Optional[Path]]:
    """``(package_parent, site_packages, base_python, pyvenv_cfg)`` for the copy running now.

    The launcher puts ``package_parent`` on ``sys.path``: that is the venv's
    ``site-packages`` for a normal install, or the checkout itself for an
    editable one. Reading it from the running module, not from ``sysconfig``,
    is what makes the plugin run *this* code rather than whatever copy happens
    to sit in site-packages. For an editable install the dependencies still
    live in the venv's ``site-packages``, so that goes on the path after the
    package. ``base_python`` is the interpreter the venv was built on when
    there is a venv, else None (a bare interpreter has no ``pyvenv.cfg`` and
    the version check does not apply).
    """
    import sysconfig

    import obsidian_wiki

    package = Path(obsidian_wiki.__file__).resolve().parent
    parent = package.parent
    prefix = Path(sys.prefix).resolve()
    site = Path(sysconfig.get_paths()["purelib"]).resolve()
    cfg = prefix / "pyvenv.cfg"
    if sys.prefix == sys.base_prefix or not cfg.is_file():
        # A bare interpreter: `python` on PATH is this very interpreter, so the
        # libraries already match and there is nothing to record for the check.
        return parent, parent, None, None
    home = None
    for line in cfg.read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "home":
            home = Path(value.strip())
            break
    if home is None:
        raise PluginError(f"cannot tell which interpreter built {prefix}: pyvenv.cfg has no home")
    base = home / Path(sys.executable).name
    if not base.is_file():
        raise PluginError(f"the interpreter that built {prefix} is gone: {base}")
    return parent, site, base, cfg


def render(root: Path, *, vault: str = "") -> dict:
    """Write the plugin directory. Returns what was written for the CLI to print."""
    package_parent, site, base, pyvenv_cfg = _package_location()
    skills_source, skills = _skills_source()
    root.mkdir(parents=True, exist_ok=True)

    skills_dir = root / "skills"
    skills_dir.mkdir(exist_ok=True)
    for name in skills:
        dest = skills_dir / name
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(skills_source / name, dest, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    # A skill dropped from the package must not linger from the last render.
    for stale in skills_dir.iterdir():
        if stale.name not in skills:
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
            else:
                stale.unlink()

    scripts = root / "scripts"
    scripts.mkdir(exist_ok=True)
    # Rendered in place, and `plugin add` copies the whole directory: what an
    # earlier version left here (it shipped a generic entry script) must not
    # ride along into the next install.
    for stale in scripts.iterdir():
        if stale.name not in {"mcp_server.py", "hook.py", LOCAL_FILENAME}:
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
            else:
                stale.unlink()
    (scripts / "mcp_server.py").write_text(MCP_LAUNCHER, encoding="utf-8")
    (scripts / "hook.py").write_text(HOOK_LAUNCHER, encoding="utf-8")
    _write_json(_local_path(root), {
        "package_parent": str(package_parent),
        "site_packages": str(site),
        "base_python": str(base) if base else "",
        "pyvenv_cfg": str(pyvenv_cfg) if pyvenv_cfg else "",
        "python": Path(package_python()).as_posix(),
        "vault": str(Path(vault).expanduser().resolve()) if vault else "",
    })
    _write_json(root / MANIFEST_DIR / "plugin.json", manifest(skills))
    _write_json(root / ".mcp.json", mcp_config())
    _write_json(root / "hooks" / "hooks.json", hooks_config())
    version = plugin_version(_tree_digest(root))
    _write_json(root / MANIFEST_DIR / "plugin.json", manifest(skills, version))
    return {
        "root": str(root),
        "version": version,
        "skills": skills,
        "package_parent": str(package_parent),
        "site_packages": str(site),
        "base_python": str(base) if base else "",
        "pyvenv_cfg": str(pyvenv_cfg) if pyvenv_cfg else "",
        "vault": str(Path(vault).expanduser().resolve()) if vault else "",
    }


def _tree_digest(root: Path) -> str:
    """Content digest of the rendered plugin, the manifest left out (it carries it)."""
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        relative = path.relative_to(root).as_posix()
        if relative == f"{MANIFEST_DIR}/plugin.json":
            continue
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:12]


def plugin_version(digest: str) -> str:
    """``<package version>+…render.<digest>``: one cache entry per render.

    Codex installs a plugin into ``cache/<marketplace>/<plugin>/<version>/``
    and upgrades by renaming the entry being replaced. On Windows that rename
    fails with ``os error 5`` while a running session's MCP server has the
    directory as its cwd, so an in-place upgrade waits for a restart. A version
    per render installs beside the live copy instead, and identical content
    gives the same version, so an unchanged re-render is recognised and skipped.
    """
    import obsidian_wiki

    base, separator, local = obsidian_wiki.__version__.partition("+")
    tail = f"render.{digest}"
    return f"{base}+{local}.{tail}" if separator else f"{base}+{tail}"


def _remove_config_table(path: Path, table: str) -> bool:
    """Drop the ``[mcp_servers.<table>]`` table and its lines from a Codex config.

    Line-based like ``codex_hooks.mcp_grace_check``: 3.9 and 3.10 have no
    ``tomllib``, and a rewrite through a TOML writer would lose the comments
    and key order the user cares about. Returns whether anything was removed.
    """
    if not path.is_file():
        return False
    headers = (f"[mcp_servers.{table}]", f'[mcp_servers."{table}"]')
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept: list[str] = []
    in_table = removed = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_table = stripped in headers
            if in_table:
                removed = True
                continue
        if not in_table:
            kept.append(line)
    if removed:
        path.write_text("".join(kept), encoding="utf-8")
    return removed


def _run_codex(arguments: list[str]) -> tuple[int, str]:
    proc = subprocess.run(["codex", *arguments], capture_output=True, text=True, timeout=120,
                          encoding="utf-8", errors="replace", creationflags=no_window_flags())
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def installed_version() -> str:
    """The version Codex says it runs, from ``codex plugin list --json``; ``""``
    when Codex is not on PATH or does not say.

    The cache directory cannot answer this. A ``plugin add`` that could not
    activate its version leaves the staged copy there, byte-identical to the
    render, and comparing trees called that "already registered".
    """
    if not shutil.which("codex"):
        return ""
    try:
        code, output = _run_codex(["plugin", "list", "--json"])
    except (OSError, subprocess.TimeoutExpired):
        return ""
    start = output.find("{") if code == 0 else -1
    if start < 0:
        return ""
    try:
        listed, _ = json.JSONDecoder().raw_decode(output, start)
    except ValueError:
        return ""
    for entry in listed.get("installed", []):
        if entry.get("pluginId") == PLUGIN_ID and entry.get("installed"):
            return str(entry.get("version", ""))
    return ""


def activation_path(codex_home: Optional[Path] = None) -> Path:
    """The record a deferred activation writes and ``codex-plugin status`` reads."""
    return _home(codex_home) / ACTIVATION_FILENAME


def cache_root(codex_home: Optional[Path] = None) -> Path:
    """Where ``codex plugin add`` keeps the installed copies of the plugin."""
    return _home(codex_home) / "plugins" / "cache" / MARKETPLACE_NAME / PLUGIN_NAME


STAGING_DIRNAME = "obsidian-wiki-plugin-staging"


def staging_root(codex_home: Optional[Path] = None) -> Path:
    """Where a render waits while Codex runs: outside every marketplace Codex lists.

    A local marketplace directory is live. The app-server's ``plugin/list``
    starts a cache refresh of the configured plugins whenever the version in
    that directory differs from the installed one (codex-rs/core-plugins/src/
    manager.rs, ``maybe_start_plugin_list_background_tasks`` ->
    ``refresh_non_curated_plugin_cache_with_mode``), and the refresh replaces the
    cache entry the open Codex is running — from then on every plugin hook in it
    fails until Codex restarts or its client re-approves the hooks. Measured on
    this machine (0.179): a render written there at 09:56 while Codex ran became
    the running copy at 09:57 with no ``plugin add`` anywhere. So a new version
    is rendered here while Codex runs, and into the marketplace only once
    nothing runs (or when it is the very version Codex runs, which changes
    nothing there).
    """
    return _home(codex_home) / STAGING_DIRNAME


def staged_render(codex_home: Optional[Path] = None) -> Optional[dict]:
    """The render waiting in ``staging_root`` — version, path, when written; None without one."""
    root = staging_root(codex_home) / "render"
    manifest_path = root / MANIFEST_DIR / "plugin.json"
    if not manifest_path.is_file():
        return None
    try:
        version = str(json.loads(manifest_path.read_text(encoding="utf-8")).get("version", ""))
        written = datetime.fromtimestamp(manifest_path.stat().st_mtime).astimezone().isoformat()
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    return {"version": version, "path": str(root), "written": written}


def stale_staged_render(codex_home: Optional[Path] = None) -> dict:
    """Whether the render waiting in staging predates the installed package.

    ``install`` writes a fresh render only when it runs. A package upgraded
    afterwards leaves the older one staged, and the waiter then activates
    that: on 01-01 a render staged at 02:33 — its setup skill still fetching
    a hook from upstream — waited behind a package fixed at 06:45, and both
    status commands showed the staged version without saying it was old.
    Compared by mtime: the staged manifest against the package's newest
    module (``package_written_at``). Nothing staged, or no installed package
    to judge by, says nothing.
    """
    result: dict = {"stale": False, "rendered": None, "package_written": None, "detail": ""}
    staged = staged_render(codex_home)
    written = package_written_at(codex_home)
    if not staged or written is None:
        return result
    try:
        rendered = datetime.fromisoformat(str(staged["written"]))
    except ValueError:
        return result
    result["rendered"], result["package_written"] = staged["written"], written.isoformat()
    if rendered >= written:
        return result
    result["stale"] = True
    result["detail"] = (f"the staged render v{staged['version']} ({rendered:%m-%d %H:%M}) predates the installed "
                        f"package (written {written:%m-%d %H:%M}); the waiter would activate the older copy")
    return result


def pinned_entries(codex_home: Optional[Path] = None) -> dict[str, int]:
    """Installed cache entries a process holds as its working directory, with the error.

    ``codex plugin add`` backs the installed entry up by renaming it, and
    Windows refuses to rename a directory that is a running process's cwd.
    Opening the directory asking for ``DELETE`` access puts the same question
    to the OS: error 32 (sharing violation) is that refusal. Elsewhere a cwd
    pins nothing, so the answer is empty.
    """
    root = cache_root(codex_home)
    if os.name != "nt" or not root.is_dir():
        return {}
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    invalid = wintypes.HANDLE(-1).value
    delete, share_all, open_existing, backup_semantics = 0x00010000, 0x7, 3, 0x02000000
    held: dict[str, int] = {}
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        handle = kernel32.CreateFileW(str(entry), delete, share_all, None, open_existing, backup_semantics, None)
        if not handle or handle == invalid:
            held[entry.name] = ctypes.get_last_error()
        else:
            kernel32.CloseHandle(handle)
    return held


def codex_processes() -> list[int]:
    """PIDs of running ``codex`` executables: the desktop app's app-server, CLI chats.

    Empty when the OS cannot say. Names that merely start with ``codex`` (the
    sandbox service, the computer-use helper) are not Codex and do not count.
    """
    try:
        if os.name == "nt":
            listing = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=30,
                                     creationflags=no_window_flags()).stdout
            return _pids_in_tasklist(listing)
        listing = subprocess.run(["pgrep", "-x", "codex"], capture_output=True, text=True, timeout=30,
                                 creationflags=no_window_flags())
        return [int(pid) for pid in listing.stdout.split()]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


def _pids_in_tasklist(listing: str) -> list[int]:
    """The ``codex`` rows of ``tasklist /FO CSV /NH`` output, as PIDs."""
    found = []
    for line in listing.splitlines():
        fields = next(csv.reader([line]), [])
        if len(fields) > 1 and fields[0].lower() in ("codex.exe", "codex"):
            found.append(int(fields[1]))
    return found


def pid_alive(pid: int) -> bool:
    """Whether a process with this PID exists; ``False`` for 0 or an unknown PID."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        # Access denied means it exists and belongs to someone else.
        return ctypes.get_last_error() == 5
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def _age_seconds(stamp: str) -> float:
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
        return max(0.0, (datetime.now(timezone.utc) - moment).total_seconds())
    except (TypeError, ValueError):
        return float("inf")


def codex_start_times() -> dict[int, datetime]:
    """When each running ``codex`` process started; empty where the OS will not say.

    A Codex evaluates the plugin's hooks against the trust it had loaded at
    its own start (measured on 0.179: an entry installed later fails there
    with "plugin contents changed; hook approval required" until it restarts),
    so "started before this install" is the fact that decides whether the
    hooks of the installed copy can run at all.
    """
    return _start_times(codex_processes())


def _start_times(pids: list[int]) -> dict[int, datetime]:
    """When each of these processes started; empty where the OS will not say."""
    if not pids:
        return {}
    started: dict[int, datetime] = {}
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        for pid in pids:
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                continue
            try:
                creation, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
                if kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exited),
                                            ctypes.byref(kernel), ctypes.byref(user)):
                    ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                    started[pid] = datetime.fromtimestamp(ticks / 1e7 - 11644473600, tz=timezone.utc).astimezone()
            finally:
                kernel32.CloseHandle(handle)
        return started
    try:  # Linux: /proc/<pid>/stat field 22 is the start time in ticks since boot
        boot = float(next(line.split()[1] for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines()
                          if line.startswith("btime ")))
        ticks = os.sysconf("SC_CLK_TCK")
        for pid in pids:
            fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
            started[pid] = datetime.fromtimestamp(boot + int(fields[19]) / ticks, tz=timezone.utc).astimezone()
    except (OSError, ValueError, IndexError, StopIteration):
        return {}
    return started


def _entry_created(entry: Path) -> Optional[datetime]:
    try:
        stat = entry.stat()
    except OSError:
        return None
    # Windows: st_birthtime (3.12+) or st_ctime, both the creation time there.
    return datetime.fromtimestamp(getattr(stat, "st_birthtime", None) or stat.st_ctime).astimezone()


def running_codex(codex_home: Optional[Path] = None) -> dict:
    """The open Codex processes, and whether they can run the installed hooks.

    ``stale`` is True when the installed cache entry was created after the
    earliest running Codex started: that process loaded the previous copy's
    trust, and from then on every plugin hook in it fails with "plugin
    contents changed; hook approval required" — whatever the trust table on
    disk says now. Measured on codex-cli 0.179 against a fresh app-server,
    both with an unchanged and with a changed hook declaration. The fix is
    never an install; it is a restart — or the client's own re-approval
    (`/hooks`), after which that Codex re-reads the trust and runs the hooks
    of the newer copy. A plugin hook it ran after the entry appeared is the
    proof of that (``retrusted``), and then ``stale`` stays False: saying
    "NOT running" about hooks that are recording would send the owner to
    restart for nothing.
    """
    home = _home(codex_home)
    pids = sorted(codex_processes())
    running: dict = {"pids": pids, "started": {}, "earliest": None, "entry": "",
                     "entry_created": None, "stale": False, "retrusted": None, "detail": ""}
    if not pids:
        return running
    started = codex_start_times()
    running["started"] = {str(pid): moment.isoformat() for pid, moment in started.items()}
    version = installed_version()
    running["entry"] = version
    created = _entry_created(cache_root(home) / version) if version else None
    running["entry_created"] = created.isoformat() if created else None
    if not started or created is None:
        return running
    first = min(started, key=started.get)
    running["earliest"] = started[first].isoformat()
    if created > started[first]:
        ran = _ran_under(started, created, home)
        if ran:
            running["retrusted"] = {**ran, "at": ran["at"].isoformat()}
            running["detail"] = (
                f"the open Codex (pid {ran['pid']}, started {started[ran['pid']]:%Y-%m-%d %H:%M}) started "
                f"before v{version} was installed {created:%Y-%m-%d %H:%M}, yet ran {ran['handler']} at "
                f"{ran['at'].astimezone():%H:%M} afterwards — the hooks it runs are this copy's "
                "(its client re-approved them, or it loaded its plugins after the install)")
            return running
        running["stale"] = True
        running["detail"] = (
            f"the open Codex (pid {first}, started {started[first]:%Y-%m-%d %H:%M}) loaded an earlier "
            f"copy; v{version} was installed {created:%Y-%m-%d %H:%M}, so until Codex restarts every "
            "plugin hook in it fails: plugin contents changed; hook approval required")
    return running


def _ran_under(started: dict[int, datetime], created: datetime, codex_home: Optional[Path]) -> Optional[dict]:
    """A plugin hook a running Codex dispatched after ``created``: ``pid``, ``handler``, ``at``.

    The health file is written by the hook process itself and names the
    processes above it. An ancestor that is a running Codex which started
    before ``created`` means that Codex ran a hook after the newer entry was
    installed — only a client re-approval gets it there. A record with no such
    ancestor proves nothing: a ``codex exec`` probe with the real CODEX_HOME
    writes the same file.
    """
    from obsidian_wiki import codex_hooks

    for record in reversed(codex_hooks.outcomes_after(created, codex_home)):  # the latest is the one to name
        if not record.get("plugin"):
            continue
        for pid in record.get("ancestors") or []:
            moment = started.get(int(pid))
            if moment is not None and moment < created:
                return {"pid": int(pid), "handler": record["handler"], "at": record["at"]}
    return None


def mcp_server_processes() -> list[int]:
    """PIDs of this integration's running MCP servers, a launcher pair counted once.

    The server imports the package once and never re-reads it, so one started
    before an upgrade answers every ``memory_*`` call with the code loaded
    then — measured here: a build 159 commits old kept serving while
    ``codex plugin list`` named the newest. Only the command line tells these
    from other Python processes, so this asks CIM on Windows and ``pgrep -f``
    elsewhere: too slow for the waiter's loop, right for ``status``.
    """
    return _launcher_children(_python_processes_matching(r"mcp_server\.py|obsidian_wiki\.cli mcp"))


def _python_processes_matching(pattern: str) -> list[tuple[int, int]]:
    """``(pid, parent pid)`` of Python processes whose command line matches ``pattern``.

    Empty where the OS will not say (no ``/proc`` on macOS). Command lines are
    the only thing that tells one Python process from another.
    """
    rows: list[tuple[int, int]] = []
    try:
        if os.name == "nt":
            script = (
                "Get-CimInstance Win32_Process "
                "-Filter \"Name='python.exe' OR Name='python3.exe' OR Name='pythonw.exe'\" | "
                f"Where-Object {{ $_.CommandLine -match '{pattern}' }} | "
                "ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)\" }"
            )
            listing = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True,
                                     text=True, encoding="utf-8", errors="replace", timeout=60,
                                     creationflags=no_window_flags()).stdout
            for line in listing.splitlines():
                fields = line.split("\t")
                if len(fields) == 2:
                    rows.append((int(fields[0]), int(fields[1])))
        else:
            listing = subprocess.run(["pgrep", "-f", pattern],
                                     capture_output=True, text=True, timeout=30,
                                     creationflags=no_window_flags()).stdout
            for pid in listing.split():
                # /proc/<pid>/stat: the parent is the second field after the comm.
                parent = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[1]
                rows.append((int(pid), int(parent)))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return []
    return rows


def _launcher_children(rows: list[tuple[int, int]]) -> list[int]:
    """The processes that imported the package.

    A venv's ``python.exe`` is a launcher that spawns the interpreter the
    modules load in as a child; both carry the same command line, so a server
    whose launcher is listed too is counted by the child alone.
    """
    parents = {parent for _, parent in rows}
    return sorted(pid for pid, parent in rows if pid not in parents)


def _superseded_waiter(record: Optional[dict], version: str) -> int:
    """Stop a live waiter that an install is about to supersede; return its PID or 0.

    A waiter of this package steps aside by itself once its record is replaced.
    One started by an older package does not: it would run ``plugin add``
    beside the new one the moment Codex quits, and write its stale record back
    over the newer one. The record's PID alone proves nothing — PIDs are
    reused — so the process must still answer to the waiter module.
    """
    try:
        pid = int((record or {}).get("pid") or 0)
    except (TypeError, ValueError):
        return 0
    if not record or record.get("state") != "waiting" or pid <= 0 or record.get("version") == version:
        return 0
    if pid not in {found for found, _parent in _python_processes_matching(WAITER_MODULE)}:
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return 0
    for _ in range(20):  # it may be mid-poll; give it a moment to lie down
        if not pid_alive(pid):
            break
        time.sleep(0.1)
    return pid


def package_written_at(codex_home: Optional[Path] = None) -> Optional[datetime]:
    """When the package an MCP server loads was last written: its newest top-level module.

    The installed entry's ``plugin.local.json`` names that package. Without a
    plugin, an installed package (one under ``site-packages``) judges itself.
    A source checkout judges nobody: it is never what a running server loaded.
    """
    packages: list[Path] = []
    root = cache_root(_home(codex_home))
    if root.is_dir():
        version = installed_version()
        for entry in ([root / version] if version else []) + sorted(root.iterdir(), reverse=True):
            try:
                named = Path(json.loads((entry / "scripts" / "plugin.local.json")
                                        .read_text(encoding="utf-8"))["package_parent"]) / "obsidian_wiki"
            except (OSError, ValueError, KeyError):
                continue
            if named.is_dir():
                packages.append(named)
    own = Path(__file__).resolve().parent
    if any(part in ("site-packages", "dist-packages") for part in own.parts):
        packages.append(own)
    newest = max((path.stat().st_mtime for package in packages for path in package.glob("*.py")), default=None)
    return datetime.fromtimestamp(newest).astimezone() if newest else None


def stale_mcp(codex_home: Optional[Path] = None) -> dict:
    """The running MCP servers, and whether they still answer with the installed code.

    ``stale`` is True when a server started before the package was last
    written. Like hooks an open Codex will not run, it is replaced only by a
    Codex restart, so ``status`` says so instead of letting "the plugin is
    installed" pass for "its tools run the current code".
    """
    pids = mcp_server_processes()
    running: dict = {"pids": pids, "started": {}, "package_written": None, "stale": False, "detail": ""}
    if not pids:
        return running
    started = _start_times(pids)
    running["started"] = {str(pid): moment.isoformat() for pid, moment in started.items()}
    written = package_written_at(codex_home)
    running["package_written"] = written.isoformat() if written else None
    if not started or written is None:
        return running
    first = min(started, key=started.get)
    if started[first] < written:
        running["stale"] = True
        running["detail"] = (
            f"the MCP server (pid {first}, started {started[first]:%Y-%m-%d %H:%M}) imported the package "
            f"before it was last written ({written:%Y-%m-%d %H:%M}), so every memory tool it answers "
            "runs the code loaded then")
    return running


RESTART_HINT = "Quit and reopen Codex; an install cannot fix it"


def _failed_handlers(codex_home: Optional[Path], vault: Optional[Path]) -> list[tuple[str, str]]:
    """``(handler, error)`` for handlers whose last run failed or never finished."""
    from obsidian_wiki import codex_hooks

    if vault is None:
        return []
    failed: list[tuple[str, str]] = []
    for key, record in codex_hooks._health(codex_home, vault).items():
        if not isinstance(record, dict):
            continue
        outcome = str(record.get("outcome") or "")
        if outcome == "failed":
            failed.append((key.replace(":", " "), str(record.get("error") or "")))
        elif key == "Stop:sync" and outcome == "running":
            try:
                started = datetime.fromisoformat(str(record.get("at") or "").replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - started).total_seconds()
            except ValueError:
                continue
            if age > codex_hooks.SYNC_RUNNING_STALE_AFTER:
                failed.append(("Stop sync", "started and did not finish within 15 minutes"))
    return failed


def doctor_checks(codex_home: Optional[Path] = None, vault: Optional[Path] = None) -> list[dict[str, str]]:
    """What `doctor` says about the Codex integration as it runs right now.

    Nothing when the plugin is not rendered: a machine that never installed
    it gains no line, let alone a warning. Otherwise two doctor-shaped lines.

    ``codex-plugin`` — whether the installed plugin's hooks can run: `warn`
    when it is rendered but not enabled, when the open Codex loaded an earlier
    copy (``running_codex``), or when a handler's last run failed; `pass`
    otherwise. A deferred activation is named either way: "installed, waiting
    for Codex to quit" is what explains hooks that are not running.

    ``codex-plugin-mcp`` — whether the running MCP server answers with the
    installed package (``stale_mcp``): `warn` when it predates the last write,
    `pass` otherwise. No listed server while Codex is open is `info`, not
    `pass`: the process listing is empty wherever the OS will not say (macOS
    has no ``/proc``), so "absent" and "unknown" look the same from here.

    `codex-plugin status` and `codex-hooks status` said all of this first. On
    the night of 12-22 both would have, for hours, while `doctor` passed:
    nobody runs three commands when the first one says the install is healthy.
    """
    state = status(codex_home)
    if not state["rendered"]:
        return []
    running: dict = state["running"]
    problems: list[str] = []
    hints: list[str] = []
    if not state["enabled"]:
        problems.append("rendered but not enabled in Codex's config.toml")
        hints.append("enable it in /plugins, or reinstall with: "
                     "obsidian-wiki codex-plugin install --vault <path> --trust-hooks")
    if running.get("stale"):
        problems.append(str(running.get("detail") or ""))
        hints.append(f"{RESTART_HINT} (see: obsidian-wiki codex-plugin status)")
    failed = _failed_handlers(codex_home, vault)
    problems += [f"the last {name} run failed: {error}" for name, error in failed]
    if failed:
        hints.append("run: obsidian-wiki codex-hooks status")
    lost = state.get("activation") or {}
    if lost.get("state") == "lost":
        problems.append(f"the deferred activation of v{lost.get('version', '')} has no waiter: "
                        "it died with the Codex that scheduled it, so the staged render never "
                        "activates by itself")
        hints.append("re-armed at the next session start, or run: obsidian-wiki codex-plugin install "
                     "--vault <path> --trust-hooks --when-codex-exits")
    staged_stale = state.get("staged_stale") or {}
    if staged_stale.get("stale"):
        problems.append(str(staged_stale["detail"]))
        hints.append("re-stage the current package: obsidian-wiki codex-plugin install --vault <path> --trust-hooks")

    entry = str(running.get("entry") or "")
    if problems:
        detail = "; ".join(problems)
    elif running.get("pids"):
        detail = (f"v{entry} runs in the open Codex" if entry else "the installed copy runs in the open Codex")
        detail += f" (pid {', '.join(map(str, running['pids']))})"
    else:
        detail = f"v{state['version']} is installed; no Codex is open"
    pending = state.get("pending")
    if pending:
        detail += (f"; v{pending.get('version', '')} activates once Codex has completely quit"
                   f" ({pending.get('waiting_for') or 'waiting'})")
    plugin_line = {"name": "codex-plugin", "status": "warn" if problems else "pass",
                   "detail": detail, "hint": " — ".join(dict.fromkeys(hints))}

    server: dict = state["mcp"]
    if server.get("stale"):
        mcp_line = {"name": "codex-plugin-mcp", "status": "warn",
                    "detail": str(server.get("detail") or ""), "hint": RESTART_HINT}
    elif server.get("pids"):
        mcp_line = {"name": "codex-plugin-mcp", "status": "pass",
                    "detail": "the MCP server (pid "
                              f"{', '.join(map(str, server['pids']))}) answers with the installed package",
                    "hint": ""}
    elif running.get("pids"):
        mcp_line = {"name": "codex-plugin-mcp", "status": "info",
                    "detail": "Codex is open but no wiki-memory MCP server is listed — it may have been "
                              "left out of the session, or the OS does not list it",
                    "hint": "see: obsidian-wiki codex-hooks status"}
    else:
        mcp_line = {"name": "codex-plugin-mcp", "status": "pass",
                    "detail": "no Codex is open; the MCP server starts with it", "hint": ""}
    return [plugin_line, mcp_line]


def wait_for_processes(pids: list[int], seconds: float) -> None:
    """Block until one of these processes exits or ``seconds`` pass.

    The waiter's alternative to ticking: Windows signals a process handle the
    moment it exits, so the activation starts as soon as Codex is gone instead
    of on the next poll — a desktop app that is reopened within seconds would
    otherwise come back on the old copy. Where no handle can be had, sleep.
    """
    if os.name != "nt" or not pids:
        time.sleep(seconds)
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForMultipleObjects.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
                                                wintypes.BOOL, wintypes.DWORD)
    kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handles = [handle for handle in (kernel32.OpenProcess(0x00100000, False, pid) for pid in pids[:64])  # SYNCHRONIZE
               if handle]
    try:
        if handles:
            array = (wintypes.HANDLE * len(handles))(*handles)
            kernel32.WaitForMultipleObjects(len(handles), array, False, int(seconds * 1000))
        else:
            time.sleep(seconds)
    finally:
        for handle in handles:
            kernel32.CloseHandle(handle)


def activation_state(codex_home: Optional[Path] = None) -> Optional[dict]:
    """The deferred activation's record, with a waiter that died reported as ``lost``."""
    try:
        record = json.loads(activation_path(codex_home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("state") in ("waiting", "installing"):
        pid = int(record.get("pid") or 0)
        # pid 0 is the moment between the record being written and the waiter
        # reporting itself; that takes a Python start-up, not minutes.
        if (pid and not pid_alive(pid)) or (not pid and _age_seconds(record.get("started", "")) > 120):
            record["state"] = "lost"
    return record


def _settle_schedule(home: Path, detail: str) -> None:
    """Close a schedule an install made unnecessary (it activated the render itself)."""
    record = activation_state(home)
    if record and record.get("state") in ("waiting", "installing"):
        record.update(state="done", finished=datetime.now(timezone.utc).isoformat(), detail=detail)
        _write_json(activation_path(home), record)


def drop_empty_cache_entries(codex_home: Optional[Path] = None, keep: str = "") -> list[str]:
    """Remove installed cache entries that hold no file at all; return their names.

    Codex empties the entry it replaces and then deletes the directory — which
    Windows refuses while a session's MCP server still has it as its cwd. What
    stays behind is an empty shell that can serve nobody, yet still answers
    "held" to the pin probe and reads like the thing blocking an upgrade. It
    goes as soon as nothing holds it; the entry Codex runs is never touched.
    """
    root = cache_root(codex_home)
    dropped = []
    if not root.is_dir():
        return dropped
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name == keep or any(entry.iterdir()):
            continue
        try:
            entry.rmdir()
        except OSError:
            continue
        dropped.append(entry.name)
    return dropped


def _spawn_waiter(home: Path, version: str, *, vault: str, replace_loose: bool,
                  trust_hooks: bool, why: str = "running") -> dict:
    """Start the detached process that finishes the upgrade once Codex has quit.

    The record is written before the process starts and names PID 0: the waiter
    is the one that reports its own PID, so two writers never race over the
    file. Its working directory is the system temp dir — never a plugin
    directory, which is the pin it may exist to wait out — and it gets no
    window. ``why`` is ``running`` (a Codex is open, and activating now would
    leave its hooks failing until it restarts) or ``pinned`` (Codex went
    unnoticed, but `plugin add` found its entry held).
    """
    detail = {
        "running": "a Codex is open; activating a new copy under it would leave every plugin hook "
                   "in it failing until it restarts",
        "pinned": "a running Codex still uses the installed copy",
        "revived": "the waiter that was to activate it died with the Codex that scheduled it",
    }.get(why, why)
    record = activation_state(home)
    if record and record.get("state") in ("waiting", "installing") and record.get("version") == version:
        return {"status": "deferred", "commands": [], "pid": record.get("pid"),
                "state": str(activation_path(home)),
                "log": str(activation_path(home).with_suffix(".log")),
                "detail": f"{detail}; an activation is already scheduled", "why": why}
    stopped = _superseded_waiter(record, version)
    state = activation_path(home)
    state.parent.mkdir(parents=True, exist_ok=True)
    _write_json(state, {
        "state": "waiting", "pid": 0, "version": version, "codex_home": str(home),
        "vault": vault, "replace_loose": replace_loose, "trust_hooks": trust_hooks,
        "why": why, "started": datetime.now(timezone.utc).isoformat(), "deadline": WAITER_TIMEOUT,
    })
    log = state.with_suffix(".log")
    interpreter = package_python()
    with log.open("a", encoding="utf-8") as sink:
        command = [interpreter, "-m", WAITER_MODULE, str(state)]
        options = dict(stdin=subprocess.DEVNULL, stdout=sink, stderr=subprocess.STDOUT,
                       cwd=tempfile.gettempdir(), env={**os.environ, PYTHON_ENV: interpreter},
                       close_fds=True)
        try:
            try:
                process = subprocess.Popen(command, creationflags=no_window_flags() | WAITER_BREAKAWAY, **options)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 5:  # only a job that forbids breakaway
                    raise
                process = subprocess.Popen(command, creationflags=no_window_flags(), **options)
        except OSError as exc:
            _settle_schedule(home, f"the waiter could not be started: {exc}")
            return {"status": "manual", "commands": [],
                    "detail": f"could not start the deferred activation: {exc}",
                    "hint": "quit Codex and run `obsidian-wiki codex-plugin install` again"}
    if stopped:
        detail += f"; stopped the waiter of v{record.get('version')} (pid {stopped}), so the two cannot install side by side"
    return {"status": "deferred", "commands": [], "pid": process.pid,
            "state": str(state), "log": str(log), "why": why,
            "detail": f"{detail}; the activation runs by itself once Codex has completely quit"}


def revive_lost_waiter(codex_home: Optional[Path] = None) -> Optional[dict]:
    """Start a new waiter for a deferred activation whose own waiter died.

    ``activation_state`` calls that schedule ``lost``. Nothing else ever looked
    at it: from 12-23 to 12-26 a staged render sat there because the one process
    meant to activate it had gone down with the Codex that scheduled it, and
    only ``codex-plugin status`` said so. The SessionStart hook runs this in
    every new Codex, so the next session gives the schedule a waiter of its own
    — one that then waits out that Codex. ``None`` when there is nothing to revive.
    """
    record = activation_state(codex_home)
    if not record or record.get("state") != "lost":
        return None
    version = str(record.get("version") or "")
    if not version:
        return None
    return _spawn_waiter(_home(codex_home), version, vault=str(record.get("vault") or ""),
                         replace_loose=bool(record.get("replace_loose", True)),
                         trust_hooks=bool(record.get("trust_hooks", False)), why="revived")


def _register(home: Path, version: str = "") -> dict:
    """``codex plugin marketplace add`` + ``codex plugin add``; never raises."""
    codex = shutil.which("codex")
    if not codex:
        return {"status": "manual", "detail": "codex is not on PATH",
                "hint": f'codex plugin marketplace add "{marketplace_root(home)}" && '
                        f"codex plugin add {PLUGIN_NAME}@{MARKETPLACE_NAME}"}
    if version and enabled(home) and installed_version() == version:
        return {"status": "ok", "commands": [],
                "detail": "already registered; Codex runs this render"}
    ran = []
    for arguments in (["plugin", "marketplace", "add", str(marketplace_root(home))],
                      ["plugin", "add", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"]):
        try:
            code, output = _run_codex(arguments)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"status": "manual", "detail": f"codex {' '.join(arguments[:3])}: {exc}", "commands": ran}
        ran.append({"command": "codex " + " ".join(arguments[:3]), "returncode": code, "output": output[-400:]})
        if code != 0:
            # Re-adding a marketplace that is already configured is the normal upgrade path.
            if "already" in output.lower():
                continue
            failure = {"status": "manual", "detail": output[-400:], "commands": ran}
            if any(text in output for text in LOCK_FAILURES):
                # A process still has the installed copy as its working
                # directory: a session Codex started on a launcher that had
                # not yet stepped out of it.
                failure["blocked"] = True
                failure["hint"] = ("a running Codex still uses the installed copy; quit Codex and run "
                                   "`obsidian-wiki codex-plugin install` again, or add "
                                   "`--when-codex-exits` to have it activate by itself once Codex has "
                                   "quit — the render is already in place")
            return failure
    return {"status": "ok", "commands": ran}


def _render_for(home: Path, vault: str, *, running: list[int], force_live: bool) -> tuple[dict, bool]:
    """``(render, staged)``: into the marketplace, or — while Codex runs another version — only into staging.

    Why not the marketplace: see ``staging_root``. The version Codex already
    runs is rendered in place even while it runs: identical content, nothing
    for the refresh to change. ``force_live`` is ``--activate-while-running``,
    which takes the dead hooks knowingly and so needs the marketplace written.
    """
    live = plugin_root(home)
    if not running or force_live:
        return render(live, vault=vault), False
    waiting = staging_root(home) / "render"
    outcome = render(waiting, vault=vault)
    if installed_version() == outcome["version"]:
        return render(live, vault=vault), False
    return outcome, True


def install(codex_home: Optional[Path] = None, *, vault: str = "", replace_loose: bool = True,
            register: bool = True, trust_hooks: bool = False, when_codex_exits: bool = False,
            activate_while_running: bool = False) -> dict:
    """Render the plugin and, unless told not to, take the loose pieces out.

    Loose and plugin copies of the same skill or hook both load: the skill
    appears twice and the hook runs twice. ``replace_loose`` removes the loose
    ones this package owns, leaving anything else in those files alone.

    ``trust_hooks`` records trust for the plugin's four hooks the way Codex's
    ``/hooks`` review does, so an install the owner asked for is complete in one
    command. It is opt-in because it is exactly that review, done by script.

    A running Codex never gets a new copy activated under it. It judges the
    plugin's hooks by the trust it loaded at its own start, so from the moment
    the installed entry changes, every plugin hook in it fails with "plugin
    contents changed; hook approval required" until it restarts — measured on
    codex-cli 0.179 with an unchanged and with a changed hook declaration,
    and the reason an in-place upgrade looked installed while nothing ran.
    So while Codex runs, ``install`` renders and schedules the detached
    waiter (``codex_plugin_waiter``) instead of calling ``plugin add`` — and
    renders into ``staging_root``, not into the marketplace, which is live
    (see ``staging_root``); the waiter renders and activates it right after
    Codex has quit, with the same flags, and records hook trust there for the
    hooks of the render that ends up installed. ``--activate-while-running``
    takes the dead hooks knowingly.

    ``when_codex_exits`` covers the one case the process list cannot: Codex
    went unnoticed but ``plugin add`` found its entry held. Given it, that
    failure becomes the same deferred success instead of a manual step.
    """
    from obsidian_wiki import codex_hooks

    home = _home(codex_home)
    # Sampled before anything below starts a `codex` of its own — with
    # `--no-register` too: a render in the live marketplace is what the open
    # Codex's next `plugin/list` activates, registered or not.
    running = sorted(codex_processes())
    outcome, staged = _render_for(home, vault, running=running, force_live=activate_while_running)
    outcome["root"] = str(plugin_root(home))
    if staged:
        outcome["staged"] = str(staging_root(home) / "render")
    else:
        _write_json(marketplace_root(home) / ".agents" / "plugins" / "marketplace.json", marketplace_catalog())
        if staging_root(home).exists():
            # An indexer holding a handle on the old staging copy must not fail
            # an install that otherwise worked; the next one tries again.
            shutil.rmtree(staging_root(home), ignore_errors=True)
    removed: dict[str, list[str]] = {"skills": [], "shared_skills": [], "hooks": [], "mcp": []}
    if replace_loose:
        for index, skills_dir in enumerate(dict.fromkeys(codex_scanned_skill_dirs(home))):
            bucket = "skills" if index == 0 else "shared_skills"
            for name in outcome["skills"]:
                target = skills_dir / name
                if target.is_symlink() or target.is_file():
                    target.unlink()
                elif target.is_dir():
                    shutil.rmtree(target)
                else:
                    continue
                removed[bucket].append(name)
        if _remove_config_table(config_path(home), MCP_SERVER_NAME):
            removed["mcp"].append(MCP_SERVER_NAME)
        hooks_settings = codex_hooks.settings_path(home)
        if hooks_settings.is_file():
            before = json.loads(hooks_settings.read_text(encoding="utf-8"))
            after = json.loads(json.dumps(before))
            present = []
            for event in codex_hooks.EVENTS:
                # The named Stop handlers first: removing by the bare event
                # would take both, and the named passes would then find nothing
                # to report.
                names = (*codex_hooks.STOP_HOOKS, "") if event == "Stop" else ("",)
                for name in names:
                    if codex_hooks._remove_managed(after, event, name):
                        present.append(f"{event}:{name}" if name else event)
            if after != before:
                hooks_settings.write_text(json.dumps(after, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                removed["hooks"] = present
    outcome["removed"] = removed
    outcome["activated_while_running"] = []
    if not register:
        outcome["registered"] = {"status": "skipped", "detail": "--no-register"}
    else:
        # Only a copy Codex does not already run is worth deferring; the same
        # version is left alone by `plugin add` anyway.
        current = bool(running) and enabled(home) and installed_version() == outcome["version"]
        if running and not current and not activate_while_running and shutil.which("codex"):
            outcome["registered"] = _spawn_waiter(home, outcome["version"], vault=vault,
                                                  replace_loose=replace_loose, trust_hooks=trust_hooks,
                                                  why="running")
        else:
            outcome["registered"] = _register(home, outcome["version"])
            if running and not current and outcome["registered"]["status"] == "ok":
                outcome["activated_while_running"] = running
    if register and outcome["registered"].get("blocked") and when_codex_exits:
        outcome["registered"] = _spawn_waiter(home, outcome["version"], vault=vault,
                                              replace_loose=replace_loose, trust_hooks=trust_hooks,
                                              why="pinned")
    elif register and outcome["registered"]["status"] == "ok":
        _settle_schedule(home, "activated by a later install; the waiter had nothing left to do")
    if register and outcome["registered"]["status"] in {"ok", "deferred"}:
        outcome["dropped"] = drop_empty_cache_entries(home, keep=outcome["version"])
    outcome["trusted"], outcome["already_trusted"], outcome["untrusted"] = [], 0, {}
    outcome["trust_error"] = ""
    if outcome["registered"]["status"] in {"ok", "skipped"}:
        runtime = codex_hooks.runtime_status(home)
        if not runtime.get("available"):
            outcome["trust_error"] = runtime.get("error", "")
        else:
            before = codex_hooks.plugin_hook_trust(runtime)
            if trust_hooks:
                outcome["trusted"] = codex_hooks.trust_plugin_hooks(home, runtime=runtime)
                # Nothing left to trust: say so instead of sending the owner to /hooks.
                outcome["already_trusted"] = 0 if outcome["trusted"] else before.get("trusted", 0)
            else:
                outcome["untrusted"] = {status: count for status, count in before.items() if status != "trusted"}
    return outcome


def uninstall(codex_home: Optional[Path] = None) -> dict:
    """Disable the plugin in Codex, then delete the marketplace directory.

    Loose pieces the install took out are not restored: ``codex-hooks install``
    and ``setup --hooks-agent codex`` bring that layout back. A deferred
    activation is withdrawn: the waiter checks its record before it acts.
    """
    home = _home(codex_home)
    outcome: dict = {"root": str(marketplace_root(home)), "removed": False, "codex": ""}
    record = activation_state(home)
    if record and record.get("state") in ("waiting", "installing"):
        record.update(state="cancelled", finished=datetime.now(timezone.utc).isoformat(),
                      detail="uninstall withdrew the schedule")
        _write_json(activation_path(home), record)
        outcome["cancelled"] = record.get("version", "")
    if shutil.which("codex"):
        try:
            for arguments in (["plugin", "remove", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"],
                              ["plugin", "marketplace", "remove", MARKETPLACE_NAME]):
                _, output = _run_codex(arguments)
                outcome["codex"] = output[-400:]
        except (OSError, subprocess.TimeoutExpired) as exc:
            outcome["codex"] = f"codex {arguments[1]} failed: {exc}"
    root = marketplace_root(home)
    if root.is_dir():
        shutil.rmtree(root)
        outcome["removed"] = True
    staging = staging_root(home)
    if staging.is_dir():
        shutil.rmtree(staging, ignore_errors=True)
        outcome["staging_removed"] = not staging.exists()
    return outcome


def status(codex_home: Optional[Path] = None) -> dict:
    """What is on disk right now, for a person deciding whether to re-render.

    ``pending`` is a deferred activation still waiting for Codex to quit, or
    installing right now; ``activation`` is the last one's outcome (done,
    failed, expired, cancelled or lost — a waiter that died without a word).
    """
    home = _home(codex_home)
    root = plugin_root(home)
    local: dict = {}
    if _local_path(root).is_file():
        try:
            local = json.loads(_local_path(root).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            local = {}
    manifest_path = root / MANIFEST_DIR / "plugin.json"
    version = ""
    if manifest_path.is_file():
        try:
            version = json.loads(manifest_path.read_text(encoding="utf-8")).get("version", "")
        except (OSError, json.JSONDecodeError):
            version = ""
    is_registered, is_enabled = _config_state(home)
    skills_on_disk = sorted(p.name for p in (root / "skills").iterdir()) if (root / "skills").is_dir() else []
    record = activation_state(home)
    return {
        "root": str(root),
        "rendered": manifest_path.is_file(),
        "version": version,
        "vault": local.get("vault", ""),
        "site_packages": local.get("site_packages", ""),
        "skills": skills_on_disk,
        "registered": is_registered,
        "enabled": is_enabled,
        "running": running_codex(home),
        "mcp": stale_mcp(home),
        "staged": staged_render(home),
        "staged_stale": stale_staged_render(home),
        "pending": record if record and record.get("state") in ("waiting", "installing") else None,
        "activation": record if record and record.get("state") not in ("waiting", "installing") else None,
    }
