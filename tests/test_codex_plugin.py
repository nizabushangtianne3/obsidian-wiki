"""The single-plugin Codex layout: rendered files, loose-piece removal, status."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from obsidian_wiki import codex_hooks as ch
from obsidian_wiki import codex_plugin as cp

LOOSE_CONFIG = (
    "# keep me\n"
    'model = "x"\n'
    "\n"
    "[mcp_servers.wiki-memory]\n"
    'command = "python"\n'
    'args = ["-m", "obsidian_wiki.cli", "mcp"]\n'
    "startup_timeout_sec = 30\n"
    "\n"
    "[mcp_servers.other]\n"
    'command = "npx"\n'
    "\n"
    '[plugins."other@mp"]\n'
    "enabled = true\n"
)


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "home with spaces"


@pytest.fixture(autouse=True)
def no_codex_running(monkeypatch) -> None:
    """Whether a Codex is open decides between activating now and deferring;
    the suite must not see the machine it runs on."""
    monkeypatch.setattr(cp, "codex_processes", lambda: [])


@pytest.fixture()
def fake_install(tmp_path: Path, monkeypatch) -> dict:
    """A venv-shaped install: two skills, a venv whose pyvenv.cfg names a base python."""
    skills = tmp_path / "pkg" / "_data" / "skills"
    for name in ("wiki-query", "wiki-capture"):
        (skills / name).mkdir(parents=True)
        (skills / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n# {name}\n", encoding="utf-8")
    (skills / "wiki-query" / "reference.md").write_text("ref", encoding="utf-8")
    venv = tmp_path / "venv with spaces"
    site = venv / "Lib" / "site-packages"
    site.mkdir(parents=True)
    base = tmp_path / "base" / "python.exe"
    base.parent.mkdir()
    base.write_bytes(b"")
    (venv / "pyvenv.cfg").write_text(
        f"home = {base.parent}\nversion = {'.'.join(map(str, sys.version_info[:3]))}\n", encoding="utf-8")

    monkeypatch.setattr(cp, "_package_location", lambda: (site, site, base, venv / "pyvenv.cfg"))
    monkeypatch.setattr(cp, "_skills_source", lambda: (skills, ["wiki-capture", "wiki-query"]))
    # Both directories Codex scans, under tmp: the fixture's skill names are
    # real bundled names, and the real `~/.agents/skills` may hold links of
    # just those names on the machine running the suite.
    monkeypatch.setattr(cp, "codex_scanned_skill_dirs",
                        lambda _home=None: [_home / "skills", tmp_path / "agents" / "skills"])
    return {"site": site, "base": base, "skills": skills}


def _install(home: Path, **kwargs) -> dict:
    kwargs.setdefault("register", False)
    return cp.install(home, vault="/tmp/vault", **kwargs)


def test_render_writes_the_three_components_without_machine_paths(home: Path, fake_install) -> None:
    """`.mcp.json` and `hooks/hooks.json` pass Codex's validation only if they
    name nothing outside the plugin: no venv python, no vault. Those go in
    `plugin.local.json`, which the launchers read."""
    outcome = _install(home)
    root = Path(outcome["root"])
    mcp_text = (root / ".mcp.json").read_text(encoding="utf-8")
    hooks_text = (root / "hooks" / "hooks.json").read_text(encoding="utf-8")
    for forbidden in ("python.exe", "site-packages", "/tmp/vault", str(fake_install["base"])):
        assert forbidden not in mcp_text, forbidden
        assert forbidden not in hooks_text, forbidden

    mcp = json.loads(mcp_text)["mcpServers"]["wiki-memory"]
    assert mcp["command"] == "python" and mcp["cwd"] == "." and mcp["args"] == ["./scripts/mcp_server.py"]
    hooks = json.loads(hooks_text)["hooks"]
    commands = [handler["command"] for groups in hooks.values() for group in groups for handler in group["hooks"]]
    assert sorted(commands) == sorted([
        'python "${PLUGIN_ROOT}/scripts/hook.py" SessionStart',
        'python "${PLUGIN_ROOT}/scripts/hook.py" UserPromptSubmit',
        'python "${PLUGIN_ROOT}/scripts/hook.py" Stop capture',
        'python "${PLUGIN_ROOT}/scripts/hook.py" Stop sync',
    ])
    assert "./scripts/hook.py" not in hooks_text
    assert hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"] == ch.SESSION_CONTEXT_LIMIT
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["additionalContextLimit"] == ch.ADDITIONAL_CONTEXT_LIMIT
    assert hooks["Stop"][1]["hooks"][0]["timeout"] == 5

    local = json.loads((root / "scripts" / "plugin.local.json").read_text(encoding="utf-8"))
    assert local == {"package_parent": str(fake_install["site"]), "site_packages": str(fake_install["site"]),
                     "base_python": str(fake_install["base"]),
                     "pyvenv_cfg": str(fake_install["site"].parent.parent / "pyvenv.cfg"),
                     "python": Path(sys.executable).as_posix(),
                     "vault": str(Path("/tmp/vault").resolve())}
    assert not (root / "scripts" / "obsidian_wiki.py").exists(), "children re-enter through -m, not a relay script"
    manifest = json.loads((root / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == cp.PLUGIN_NAME and manifest["skills"] == "./skills/"
    assert manifest["mcpServers"] == "./.mcp.json"
    catalog = json.loads((cp.marketplace_root(home) / ".agents" / "plugins" / "marketplace.json")
                         .read_text(encoding="utf-8"))
    # Codex rejects any authentication policy but ON_INSTALL / ON_USE.
    assert catalog["plugins"][0]["policy"]["authentication"] in {"ON_INSTALL", "ON_USE"}
    assert catalog["plugins"][0]["source"] == {"source": "local", "path": "./plugins/obsidian-wiki"}


def test_render_copies_every_skill_and_drops_stale_ones(home: Path, fake_install) -> None:
    root = Path(_install(home)["root"])
    assert sorted(p.name for p in (root / "skills").iterdir()) == ["wiki-capture", "wiki-query"]
    assert (root / "skills" / "wiki-query" / "reference.md").is_file()
    stale = root / "skills" / "removed-upstream"
    stale.mkdir()
    (stale / "SKILL.md").write_text("old", encoding="utf-8")
    _install(home)
    assert not stale.exists(), "a skill dropped from the package must not linger from the last render"


def test_install_removes_the_loose_pieces_it_duplicates(home: Path, fake_install) -> None:
    """Loose and plugin copies both load: the skill appears twice, the hook runs
    twice, and two MCP servers race. The install takes the loose ones out and
    leaves everything that is not ours alone."""
    home.mkdir(parents=True)
    (home / "skills" / "wiki-query").mkdir(parents=True)
    (home / "skills" / "someone-elses-skill").mkdir()
    (home / "skills" / "wiki-capture").mkdir()
    try:  # setup's default mode symlinks; that form must go too
        (home / "skills" / "wiki-capture").rmdir()
        (home / "skills" / "wiki-capture").symlink_to(fake_install["skills"] / "wiki-capture", target_is_directory=True)
        linked = True
    except (OSError, NotImplementedError):
        linked = False
    ch.install(home, vault="/tmp/vault")
    config = home / "config.toml"
    config.write_text(LOOSE_CONFIG, encoding="utf-8")

    outcome = _install(home)

    assert sorted(outcome["removed"]["skills"]) == ["wiki-capture", "wiki-query"]
    assert (home / "skills" / "someone-elses-skill").is_dir()
    assert not (home / "skills" / "wiki-query").exists()
    if linked:
        assert not (home / "skills" / "wiki-capture").is_symlink()
    assert outcome["removed"]["hooks"] == ["SessionStart", "UserPromptSubmit", "Stop:capture", "Stop:sync"]
    assert json.loads((home / "hooks.json").read_text(encoding="utf-8"))["hooks"] == {}
    assert outcome["removed"]["mcp"] == ["wiki-memory"]
    text = config.read_text(encoding="utf-8")
    assert "# keep me" in text and 'model = "x"' in text
    assert "[mcp_servers.wiki-memory]" not in text and "obsidian_wiki.cli" not in text
    assert "[mcp_servers.other]" in text and '[plugins."other@mp"]' in text

    # Unrelated hooks in the loose file survive a re-render.
    (home / "hooks.json").write_text(json.dumps(
        {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}), encoding="utf-8")
    outcome = _install(home)
    assert outcome["removed"]["hooks"] == []
    loose = json.loads((home / "hooks.json").read_text(encoding="utf-8"))
    assert loose["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo mine"


def test_keep_loose_leaves_every_loose_piece_in_place(home: Path, fake_install) -> None:
    home.mkdir(parents=True)
    (home / "skills" / "wiki-query").mkdir(parents=True)
    (home / "config.toml").write_text("[mcp_servers.wiki-memory]\ncommand = \"python\"\n", encoding="utf-8")
    ch.install(home, vault="/tmp/vault")
    outcome = cp.install(home, vault="/tmp/vault", replace_loose=False, register=False)
    assert outcome["removed"] == {"skills": [], "shared_skills": [], "hooks": [], "mcp": []}
    assert (home / "skills" / "wiki-query").is_dir()
    assert "[mcp_servers.wiki-memory]" in (home / "config.toml").read_text(encoding="utf-8")
    assert "SessionStart" in (home / "hooks.json").read_text(encoding="utf-8")


def test_status_reports_render_state_and_registration(home: Path, fake_install) -> None:
    status = cp.status(home)
    assert status["rendered"] is False and status["registered"] is False and status["enabled"] is False
    _install(home)
    config = home / "config.toml"
    config.write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = false\n', encoding="utf-8")
    status = cp.status(home)
    assert status["rendered"] is True and status["registered"] is True and status["enabled"] is False
    assert status["vault"] == str(Path("/tmp/vault").resolve()) and status["skills"] == ["wiki-capture", "wiki-query"]
    config.write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    assert cp.status(home)["enabled"] is True


def test_uninstall_removes_the_marketplace_dir(home: Path, fake_install, monkeypatch) -> None:
    _install(home)
    assert cp.marketplace_root(home).is_dir()
    seen = []
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "_run_codex", lambda arguments: (seen.append(arguments) or 0, "removed"))
    # A render waiting for Codex to quit goes with the plugin it belongs to.
    (cp.staging_root(home) / "render").mkdir(parents=True)
    outcome = cp.uninstall(home)
    assert seen == [["plugin", "remove", ch.PLUGIN_ID], ["plugin", "marketplace", "remove", cp.MARKETPLACE_NAME]]
    assert outcome["removed"] is True and not cp.marketplace_root(home).exists()
    assert outcome["staging_removed"] is True and not cp.staging_root(home).exists()
    assert cp.uninstall(home)["removed"] is False
    assert "staging_removed" not in cp.uninstall(home)


def test_cli_reports_registration_failure_as_exit_one(home: Path, fake_install, monkeypatch, capsys) -> None:
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    # Codex itself is not running here: the stub stands in for the `plugin add`
    # that writes the enabled table `status` reads.
    def registered(_home: Path, _version: str = "") -> dict:
        (home / "config.toml").write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
        return {"status": "ok", "commands": []}
    home.mkdir(parents=True)
    monkeypatch.setattr(cp, "_register", lambda *_args: {"status": "manual", "detail": "codex exploded", "hint": "run this"})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 1
    out = capsys.readouterr().out
    assert "NOT registered: codex exploded" in out and "run: run this" in out
    monkeypatch.setattr(cp, "_register", registered)
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 0
    out = capsys.readouterr().out
    # The fixture bundles two skills; the version digest is hex and may spell 42.
    assert "registered with Codex (enabled)" in out and "skills: 2 bundled" in out
    assert cli.main(["codex-plugin", "status", "--json"]) == 0
    assert cli.main(["codex-plugin", "status"]) == 0
    assert "Codex:    enabled" in capsys.readouterr().out
    # The stub returns manual again when asked a second time: the exit code follows.
    monkeypatch.setattr(cp, "_register", lambda *_args: {"status": "manual", "detail": "boom", "hint": ""})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 1


def test_cli_says_the_activation_is_deferred_and_exits_zero(home: Path, fake_install, monkeypatch, capsys) -> None:
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    monkeypatch.setattr(cp, "_register", lambda *_args, **_kwargs: {
        "status": "manual", "blocked": True, "detail": "pinned", "hint": "quit Codex", "commands": []})
    monkeypatch.setattr(cp, "_spawn_waiter", lambda *_args, **_kwargs: {
        "status": "deferred", "pid": 7, "detail": "d", "log": "C:/log", "state": "s", "commands": []})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault", "--when-codex-exits",
                     "--trust-hooks"]) == 0
    out = capsys.readouterr().out
    assert "activation deferred" in out and "pid 7" in out and "as --trust-hooks was given" in out
    # status shows the schedule under the render Codex still runs.
    cp._write_json(cp.activation_path(home), {"state": "waiting", "pid": os.getpid(), "version": "1+render.next",
                                             "started": "2026-12-23T00:00:00+00:00",
                                             "waiting_for": "codex pid 17164"})
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    (home / "config.toml").write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    assert cli.main(["codex-plugin", "status"]) == 0
    out = capsys.readouterr().out
    assert "pending:  v1+render.next activates once Codex has completely quit" in out
    assert "waiting for: codex pid 17164" in out and "its activation is pending" in out


def test_register_without_codex_on_path_says_how_to_do_it_by_hand(home: Path, fake_install, monkeypatch) -> None:
    monkeypatch.setattr(cp.shutil, "which", lambda _name: None)
    outcome = cp.install(home, vault="/tmp/vault")
    assert outcome["registered"]["status"] == "manual"
    assert f'codex plugin marketplace add "{cp.marketplace_root(home)}"' in outcome["registered"]["hint"]
    assert f"codex plugin add {ch.PLUGIN_ID}" in outcome["registered"]["hint"]


def test_register_treats_an_already_added_marketplace_as_fine(home: Path, fake_install, monkeypatch) -> None:
    outputs = iter([(1, "Error: marketplace `obsidian-wiki` already exists"), (0, "installed")])
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "_run_codex", lambda arguments: next(outputs))
    registered = cp._register(home)
    assert registered["status"] == "ok"
    outputs = iter([(1, "Error: invalid marketplace file")])
    monkeypatch.setattr(cp, "_run_codex", lambda arguments: next(outputs))
    assert cp._register(home)["status"] == "manual"


def test_hooks_status_recognizes_the_plugin_through_codex(home: Path, fake_install) -> None:
    """With the plugin enabled and the loose file empty, `codex-hooks status`
    must not say NOT registered: Codex lists the four handlers under
    `source: plugin`, and their trust is what decides whether they run."""
    home.mkdir(parents=True)
    entries = [
        {"key": f"{ch.PLUGIN_ID}:hooks/hooks.json:{event}:{index}:0", "eventName": camel, "source": "plugin",
         "pluginId": ch.PLUGIN_ID, "enabled": True, "trustStatus": "untrusted", "currentHash": "sha256:x",
         "displayOrder": order}
        for order, (camel, event, index) in enumerate([
            ("sessionStart", "session_start", 0), ("userPromptSubmit", "user_prompt_submit", 0),
            ("stop", "stop", 0), ("stop", "stop", 1),
        ])
    ]
    runtime = {"available": True, "entries": entries, "error": ""}
    statuses = ch.status(home, runtime=runtime)
    assert [(s.event, s.name, s.registered, s.trust_status) for s in statuses] == [
        ("SessionStart", "handler", True, "untrusted"),
        ("UserPromptSubmit", "handler", True, "untrusted"),
        ("Stop", "capture", True, "untrusted"),
        ("Stop", "sync", True, "untrusted"),
    ]
    # Another plugin's hooks are not ours.
    foreign = [{**entries[0], "pluginId": "other@mp"}]
    statuses = ch.status(home, runtime={"available": True, "entries": foreign, "error": ""})
    assert all(not s.registered for s in statuses)
    # A loose registration still wins over the plugin's.
    ch.install(home, vault="/tmp/vault")
    statuses = ch.status(home, runtime=runtime)
    assert all(s.registered for s in statuses)
    assert all(s.key != entry["key"] for s in statuses for entry in entries), "loose keys, not the plugin's"


def _launcher_env(tmp_path: Path) -> dict:
    # A bare `python` on Windows needs SYSTEMROOT; `Path.home()` needs one of
    # USERPROFILE / HOMEDRIVE+HOMEPATH. Keep the test independent of the host's.
    return {"CODEX_HOME": str(tmp_path / "codex-home"), "PATH": os.environ.get("PATH", ""),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
            "USERPROFILE": str(tmp_path), "HOME": str(tmp_path),
            "OBSIDIAN_VAULT_PATH": str(tmp_path / "no-such-vault"), "WIKI_HOOK_DEBUG": "1"}


def test_launchers_run_the_real_package_from_the_bare_interpreter(tmp_path: Path) -> None:
    """The launchers are text this module renders; the only honest test runs them.
    Started the way Codex starts them — bare `python`, cwd at the plugin root —
    with the real venv recorded, they must reach the package. A hook run needs
    no vault to exist: it must exit 0 and say nothing rather than crash. The
    MCP handshake needs the `[server]` extra, so it runs only where that is
    installed (CI's core-only job exercises the hook half)."""
    if sys.prefix == sys.base_prefix:
        pytest.skip("not running from a virtual environment")
    root = tmp_path / "plugin"
    cp.render(root)
    env = _launcher_env(tmp_path)
    proc = subprocess.run([cp.BARE_PYTHON, "./scripts/hook.py", "SessionStart"], cwd=root, env=env,
                          input=b"", capture_output=True, timeout=60)
    assert proc.returncode == 0 and proc.stdout == b"", proc.stderr[-800:]
    # Codex starts the server with `cwd: "."` and keeps it for the session; a
    # working directory held that long blocks the rename an upgrade starts
    # with. The server must step out as soon as it has bootstrapped.
    proc = subprocess.run(
        [cp.BARE_PYTHON, "-c",
         "import os, runpy, sys, tempfile; sys.argv = ['mcp_server.py']; "
         "runpy.run_path('./scripts/mcp_server.py', run_name='not_main'); "
         "print(os.getcwd()); print(tempfile.gettempdir())"],
        cwd=root, env=env, capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-800:]
    working, temporary = (Path(line).resolve() for line in proc.stdout.decode("utf-8").strip().splitlines())
    assert working == temporary != root.resolve()
    local = json.loads((root / "scripts" / "plugin.local.json").read_text(encoding="utf-8"))
    site = Path(local["site_packages"])
    if not ((site / "fastapi").is_dir() and (site / "mcp").is_dir()):
        pytest.skip("the [server] extra is not installed in this environment")
    # The server refuses to start over a vault that does not exist (`cmd_mcp`:
    # "a mistyped path used to start a server over nothing"), so the handshake
    # half needs a real, empty one; the hook half above must still work without.
    vault = tmp_path / "vault"
    vault.mkdir()
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
    proc = subprocess.run([cp.BARE_PYTHON, "./scripts/mcp_server.py"], cwd=root,
                          env={**env, "OBSIDIAN_VAULT_PATH": str(vault)},
                          input=(init + "\n").encode(), capture_output=True, timeout=60)
    assert proc.returncode == 0, proc.stderr[-800:]
    reply = json.loads(proc.stdout.decode("utf-8").splitlines()[0])
    assert reply["result"]["serverInfo"]["name"] == "obsidian-wiki"


def test_launcher_refuses_libraries_from_another_minor_version(tmp_path: Path, monkeypatch) -> None:
    """site-packages from another minor version loads until a compiled module
    is hit; refusing up front names the real problem."""
    fake_site = tmp_path / "venv" / "Lib" / "site-packages"
    fake_site.mkdir(parents=True)
    (tmp_path / "venv" / "pyvenv.cfg").write_text(
        f"home = {tmp_path}\nversion = {'.'.join(map(str, sys.version_info[:3]))}\n", encoding="utf-8")
    base = tmp_path / "base" / Path(sys.executable).name
    base.parent.mkdir()
    base.write_bytes(b"")
    monkeypatch.setattr(cp, "_package_location", lambda: (fake_site, fake_site, base, tmp_path / "venv" / "pyvenv.cfg"))
    monkeypatch.setattr(cp, "_skills_source", lambda: (fake_site, []))
    root = tmp_path / "plugin"
    cp.render(root)
    other = "2.7" if sys.version_info[:2] != (2, 7) else "3.7"
    (tmp_path / "venv" / "pyvenv.cfg").write_text(
        f"home = {tmp_path}\nversion = {other}.0\n", encoding="utf-8")
    proc = subprocess.run([cp.BARE_PYTHON, "./scripts/hook.py", "SessionStart"], cwd=root,
                          env=_launcher_env(tmp_path), capture_output=True, input=b"", timeout=60)
    err = proc.stderr.decode("utf-8", "replace")
    assert proc.returncode != 0 and f"Python {other}" in err and f"Python {'.'.join(map(str, sys.version_info[:3]))}" in err


def test_launcher_on_a_bare_interpreter_needs_no_venv(tmp_path: Path, monkeypatch) -> None:
    """CI's install: no venv at all. `python` on PATH is the interpreter that
    has the package, so nothing is recorded for the version check and the
    launcher just runs."""
    import obsidian_wiki

    parent = Path(obsidian_wiki.__file__).resolve().parent.parent
    monkeypatch.setattr(cp, "_package_location", lambda: (parent, parent, None, None))
    monkeypatch.setattr(cp, "_skills_source", lambda: (parent / "skills" if (parent / "skills").is_dir() else parent, []))
    root = tmp_path / "plugin"
    cp.render(root)
    local = json.loads((root / "scripts" / "plugin.local.json").read_text(encoding="utf-8"))
    assert local["base_python"] == "" and local["pyvenv_cfg"] == ""
    env = _launcher_env(tmp_path)
    proc = subprocess.run([cp.BARE_PYTHON, "./scripts/hook.py", "SessionStart"], cwd=root, env=env,
                          input=b"", capture_output=True, timeout=60)
    err = proc.stderr.decode("utf-8", "replace")
    assert "another minor version" not in err and "pyvenv" not in err.lower()
    same_interpreter = subprocess.run([cp.BARE_PYTHON, "-c", "import sys; print(sys.version_info[:2])"],
                                      capture_output=True, text=True, timeout=60).stdout.strip() == str(sys.version_info[:2])
    if same_interpreter:
        # CI's shape exactly: the bare `python` is the one with the package.
        assert proc.returncode == 0, err[-800:]
        assert proc.stdout == b""


def test_docs_name_the_command_its_flags_and_the_trust_step() -> None:
    """The reference is how a person finds this layout; it must say what the
    command does, which flags exist, what gets removed, and that plugin hooks
    still need the one-time `/hooks` review — the step people forget."""
    cli_doc = (Path(__file__).resolve().parents[1] / "docs" / "cli.md").read_text(encoding="utf-8")
    section = cli_doc.split("### Codex plugin", 1)[1].split("\n### ", 1)[0]
    for flag in ("--keep-loose", "--no-register", "--trust-hooks", "--when-codex-exits"):
        assert flag in section, flag
    for command in ("codex-plugin install", "codex-plugin status", "codex-plugin uninstall"):
        assert command in section, command
    assert "codex plugin add obsidian-wiki@obsidian-wiki" in section
    for removed in ("~/.codex/skills", "~/.codex/hooks.json", "[mcp_servers.wiki-memory]"):
        assert removed in section, removed
    assert "/hooks" in section and "trust" in section
    table_row = next(line for line in cli_doc.splitlines() if line.startswith("| `codex-plugin`"))
    assert "skills" in table_row and "MCP" in table_row and "hooks" in table_row
    agents_doc = (Path(__file__).resolve().parents[1] / "docs" / "agents.md").read_text(encoding="utf-8")
    assert "codex-plugin install" in agents_doc and "cli.md#codex-plugin" in agents_doc


def test_install_removes_loose_skills_from_every_dir_codex_scans(home: Path, fake_install, tmp_path) -> None:
    """Codex scans `~/.agents/skills` as well as `~/.codex/skills`; a loose copy
    left in either shows up beside the plugin's `obsidian-wiki:<name>` entry
    and the agent sees two of each."""
    home.mkdir(parents=True)
    (home / "skills" / "wiki-query").mkdir(parents=True)
    shared = tmp_path / "agents" / "skills"
    (shared / "wiki-capture").mkdir(parents=True)
    (shared / "someone-elses-skill").mkdir()

    outcome = _install(home)

    assert outcome["removed"]["skills"] == ["wiki-query"]
    assert outcome["removed"]["shared_skills"] == ["wiki-capture"]
    assert not (shared / "wiki-capture").exists() and (shared / "someone-elses-skill").is_dir()


def test_install_skills_skips_dirs_codex_scans_while_plugin_is_enabled(tmp_path, monkeypatch) -> None:
    """`setup`, the stale-skills refresh and project installs all go through
    `install_skills`; with the plugin enabled none of them may put a loose copy
    back where Codex would show it next to the plugin's."""
    from obsidian_wiki import cli

    target = tmp_path / ".codex" / "skills"
    monkeypatch.setattr(cp, "enabled", lambda _home=None: True)
    assert cli.install_skills(target, "~/.codex/skills/ (Codex)") == 0
    assert not target.exists()
    other = tmp_path / ".gemini" / "skills"
    assert cli.install_skills(other, "~/.gemini/skills/ (Gemini CLI)", quiet=True) > 0
    project_local = tmp_path / "project" / ".agents" / "skills"
    assert cli.install_skills(project_local, ".agents/skills/", quiet=True) == 0
    monkeypatch.setattr(cp, "enabled", lambda _home=None: False)
    assert cli.install_skills(target, "~/.codex/skills/ (Codex)", quiet=True) > 0


def _plugin_runtime(*trust: str) -> dict:
    entries = [
        {"key": f"{ch.PLUGIN_ID}:hooks/hooks.json:{event}:{index}:0", "eventName": camel,
         "pluginId": ch.PLUGIN_ID, "trustStatus": status, "currentHash": "sha256:decl/sha256:file", "enabled": True}
        for (camel, event, index), status in zip(
            (("sessionStart", "session_start", 0), ("stop", "stop", 0), ("stop", "stop", 1)), trust)
    ]
    return {"available": True, "entries": entries + [
        {"key": "other@mp:hooks/hooks.json:stop:0:0", "eventName": "stop", "pluginId": "other@mp",
         "trustStatus": "untrusted", "currentHash": "sha256:nope/sha256:x"}], "error": ""}


def test_trust_plugin_hooks_writes_both_hashes_under_the_listed_key(home: Path, monkeypatch) -> None:
    """The shape Codex accepts, found by trying the alternatives against its
    own `hooks/list`: key as listed, the declaration hash and the plugin
    content hash in their own fields. One hash alone reads `trusted` only
    until any file of the plugin changes."""
    home.mkdir(parents=True)
    config = home / "config.toml"
    config.write_text(
        'model = "x"\n\n[plugins."obsidian-wiki@obsidian-wiki"]\nenabled = true\n\n'
        "[hooks.state.'C:\\old\\hooks.json:stop:0:0']\ntrusted_hash = \"sha256:old\"\n"
        "\n[hooks.state.'obsidian-wiki@obsidian-wiki:hooks/hooks.json:stop:1:0']\n"
        "trusted_hash = \"sha256:stale\"\ntrusted_content_hash = \"sha256:stale\"\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: _plugin_runtime("untrusted", "modified", "untrusted"))

    trusted = ch.trust_plugin_hooks(home)

    assert sorted(trusted) == sorted(f"{ch.PLUGIN_ID}:hooks/hooks.json:{event}:{index}:0"
                                     for event, index in (("session_start", 0), ("stop", 0), ("stop", 1)))
    text = config.read_text(encoding="utf-8")
    for key in trusted:
        assert (f"[hooks.state.'{key}']\ntrusted_hash = \"sha256:decl\"\n"
                "trusted_content_hash = \"sha256:file\"\n") in text
    assert "sha256:decl/sha256:file" not in text, "the two hashes go in their own fields"
    assert "sha256:stale" not in text, "a record for the same key is replaced, not duplicated"
    assert "other@mp" not in text, "another plugin's hooks are never touched"
    assert 'trusted_hash = "sha256:old"' in text, "existing trust records survive"
    assert text.count("[hooks.state.") == 4
    # Rewriting is idempotent, and nothing is written once Codex reports trusted.
    ch.trust_plugin_hooks(home)
    assert config.read_text(encoding="utf-8") == text
    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: _plugin_runtime("trusted", "trusted", "trusted"))
    assert ch.trust_plugin_hooks(home) == []
    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: {"available": False, "error": "no codex"})
    assert ch.trust_plugin_hooks(home) == []
    assert config.read_text(encoding="utf-8") == text


def test_install_reports_the_trust_the_plugin_hooks_have(home: Path, fake_install, monkeypatch, capsys) -> None:
    """After an upgrade every hook reads `modified` again and Codex leaves it
    alone: the install says so, and `--trust-hooks` is the one-step fix."""
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(cp, "_register", lambda *_args: {"status": "ok", "commands": []})
    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: _plugin_runtime("modified", "modified", "modified"))

    outcome = cp.install(home, vault="/tmp/vault", register=False)
    assert outcome["untrusted"] == {"modified": 3} and outcome["trusted"] == []
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 0
    assert "plugin hooks not trusted (3 modified): Codex does not run them" in capsys.readouterr().out

    monkeypatch.setattr(ch, "trust_plugin_hooks", lambda _home=None, **_k: ["k1", "k2", "k3", "k4"])
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault", "--trust-hooks"]) == 0
    assert "trusted 4 plugin hook(s) with Codex (--trust-hooks)" in capsys.readouterr().out

    monkeypatch.setattr(ch, "trust_plugin_hooks", lambda _home=None, **_k: [])
    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: _plugin_runtime("trusted", "trusted", "trusted"))
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault", "--trust-hooks"]) == 0
    assert "already trusted with Codex (3)" in capsys.readouterr().out

    monkeypatch.setattr(ch, "runtime_status", lambda *_a, **_k: {"available": False, "error": "no codex"})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault", "--trust-hooks"]) == 0
    assert "hook trust not checked: no codex" in capsys.readouterr().out


def test_mcp_grace_check_sees_the_plugins_server(home: Path) -> None:
    """With the loose table gone, the server comes from the plugin's
    `.mcp.json`; the optional-server grace applies to it identically."""
    home.mkdir(parents=True)
    config = home / "config.toml"
    config.write_text('mcp_optional_startup_grace_ms = 0\n\n[plugins."obsidian-wiki@obsidian-wiki"]\nenabled = true\n',
                      encoding="utf-8")
    assert ch.mcp_grace_check(home)["status"] == "pass"
    config.write_text('[plugins."obsidian-wiki@obsidian-wiki"]\nenabled = true\n', encoding="utf-8")
    assert ch.mcp_grace_check(home)["status"] == "warn"
    config.write_text("mcp_optional_startup_grace_ms = 0\n", encoding="utf-8")
    assert ch.mcp_grace_check(home)["status"] == "info"


def test_reexec_names_the_interpreter_the_package_is_in(tmp_path: Path, monkeypatch) -> None:
    """A child must reach the package the same way this one did: under the
    plugin launcher `sys.executable` is a bare interpreter that cannot."""
    from obsidian_wiki import _proc

    monkeypatch.delenv(_proc.PYTHON_ENV, raising=False)
    assert _proc.reexec("merge", "%O") == [sys.executable, "-m", "obsidian_wiki.merge", "%O"]
    python = tmp_path / "venv" / "python.exe"
    monkeypatch.setenv(_proc.PYTHON_ENV, str(python))
    assert _proc.reexec("codex_hooks", "sync-worker") == [str(python), "-m", "obsidian_wiki.codex_hooks", "sync-worker"]


def test_merge_driver_names_the_package_interpreter_when_started_from_the_plugin(tmp_path: Path, monkeypatch) -> None:
    """Git runs the merge driver through a shell with none of this process's
    setup, and keeps the line in the vault's config: it must name the
    interpreter the package is in, never a plugin cache entry."""
    import subprocess

    from obsidian_wiki import _proc
    from obsidian_wiki.sync import MERGE_DRIVER, _ensure_merge_rules

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.delenv(_proc.PYTHON_ENV, raising=False)
    _ensure_merge_rules(tmp_path)
    loose = subprocess.run(["git", "-C", str(tmp_path), "config", "--get", f"merge.{MERGE_DRIVER}.driver"],
                           capture_output=True, text=True, check=True).stdout.strip()
    assert loose == f'"{Path(sys.executable).as_posix()}" -m obsidian_wiki.merge %O %A %B %P'
    python = tmp_path / "venv with spaces" / "python.exe"
    monkeypatch.setenv(_proc.PYTHON_ENV, str(python))
    _ensure_merge_rules(tmp_path)
    driver = subprocess.run(["git", "-C", str(tmp_path), "config", "--get", f"merge.{MERGE_DRIVER}.driver"],
                            capture_output=True, text=True, check=True).stdout.strip()
    assert driver == f'"{python.as_posix()}" -m obsidian_wiki.merge %O %A %B %P'


def test_register_names_the_running_copy_that_blocks_an_upgrade(home: Path, fake_install, monkeypatch) -> None:
    """Codex backs the installed cache entry up by renaming it, and a session's
    MCP server that still has it as its working directory refuses (os error 5).
    The render is in place already: the way out is a restart and a re-run."""
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    for output in ("Error: failed to back up plugin cache entry: 拒绝访问。 (os error 5)",
                   "failed to activate updated plugin cache version `b` while `a` remains active"):
        monkeypatch.setattr(cp, "_run_codex", lambda _arguments, output=output: (1, output))
        failure = cp._register(home, "b")
        assert failure["status"] == "manual" and "quit Codex" in failure["hint"], output


def test_when_codex_exits_turns_the_pinned_failure_into_a_scheduled_activation(home: Path, fake_install, monkeypatch) -> None:
    """Nobody is at the keyboard when Codex finally quits, so the owner cannot
    "re-run install with Codex closed". Asked to, the command starts a waiter
    for that moment instead of failing; it keeps the flags it was given, and
    hook trust waits for the activation (the hashes belong to the render that
    ends up installed). Without the flag the failure stays manual, and the
    hint names the flag."""
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "_run_codex", lambda _arguments: (1, "Error: failed to back up plugin cache entry: 拒绝访问。 (os error 5)"))
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    spawned = []
    monkeypatch.setattr(cp, "_spawn_waiter", lambda _home, version, **kwargs: spawned.append((version, kwargs))
                        or {"status": "deferred", "pid": 4242, "detail": "d", "log": "log", "state": "s", "commands": []})
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    blocked = cp.install(home, vault="/tmp/vault", register=True, trust_hooks=True)
    assert blocked["registered"]["status"] == "manual" and blocked["registered"]["blocked"] is True
    assert "--when-codex-exits" in blocked["registered"]["hint"]
    assert spawned == [] and blocked["trusted"] == []
    deferred = cp.install(home, vault="/tmp/vault", register=True, trust_hooks=True, when_codex_exits=True)
    assert deferred["registered"]["status"] == "deferred" and deferred["registered"]["pid"] == 4242
    assert spawned == [(deferred["version"], {"vault": "/tmp/vault", "replace_loose": True,
                                              "trust_hooks": True, "why": "pinned"})]
    # Trust is the waiter's step: these hashes would be the old render's.
    assert deferred["trusted"] == [] and deferred["untrusted"] == {}


def test_install_defers_while_codex_runs_instead_of_activating_under_it(home: Path, fake_install, monkeypatch) -> None:
    """Measured on codex-cli 0.179: a Codex that was open when the installed
    entry changed fails every plugin hook with "plugin contents changed; hook
    approval required" until it restarts, whatever the trust table on disk
    says — so an in-place upgrade reads as installed while nothing runs. A
    running Codex therefore never sees `plugin add`: the render is staged and
    the waiter scheduled by default, with no flag, and trust waits for it."""
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    registered, spawned = [], []
    monkeypatch.setattr(cp, "_register", lambda *_args: registered.append(1) or {"status": "ok", "commands": []})
    monkeypatch.setattr(cp, "_spawn_waiter", lambda _home, version, **kwargs: spawned.append((version, kwargs))
                        or {"status": "deferred", "pid": 4242, "detail": "d", "log": "log", "state": "s",
                            "why": kwargs.get("why"), "commands": []})
    outcome = cp.install(home, vault="/tmp/vault", register=True, trust_hooks=True)
    assert registered == [] and outcome["activated_while_running"] == []
    assert outcome["registered"]["status"] == "deferred" and outcome["registered"]["why"] == "running"
    assert spawned == [(outcome["version"], {"vault": "/tmp/vault", "replace_loose": True,
                                             "trust_hooks": True, "why": "running"})]
    assert outcome["trusted"] == [] and outcome["untrusted"] == {}
    assert outcome["dropped"] == []  # the copy Codex runs is exactly where it was
    # … and so is the marketplace. A local marketplace is live — the open
    # Codex's next `plugin/list` re-materializes from it whatever version is
    # written there — so the render waits in staging, where no marketplace looks.
    assert outcome["staged"] == str(cp.staging_root(home) / "render")
    assert outcome["root"] == str(cp.plugin_root(home))
    assert not (cp.plugin_root(home) / cp.MANIFEST_DIR / "plugin.json").exists()
    assert not (cp.marketplace_root(home) / ".agents" / "plugins" / "marketplace.json").exists()
    staged = cp.status(home)["staged"]
    assert staged["version"] == outcome["version"] and staged["path"] == outcome["staged"]
    assert json.loads((cp.staging_root(home) / "render" / cp.MANIFEST_DIR / "plugin.json")
                      .read_text(encoding="utf-8"))["version"] == outcome["version"]


def test_install_renders_in_place_the_version_codex_runs_and_clears_staging(home: Path, fake_install, monkeypatch) -> None:
    """The version Codex already runs is rendered into the marketplace even
    while it runs: identical content, nothing for the refresh to change. A
    render an earlier deferred install left in staging has nothing left to do
    then, and goes. `--no-register` stages a different version all the same —
    the marketplace is no less live for a render nobody registers."""
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    staged = cp.install(home, vault="/tmp/vault", register=False)
    assert staged["staged"] and not (cp.plugin_root(home) / cp.MANIFEST_DIR / "plugin.json").exists()
    monkeypatch.setattr(cp, "installed_version", lambda: staged["version"])
    outcome = cp.install(home, vault="/tmp/vault", register=False)
    assert "staged" not in outcome and not cp.staging_root(home).exists()
    assert cp.status(home)["staged"] is None and cp.status(home)["version"] == staged["version"]
    assert json.loads((cp.plugin_root(home) / cp.MANIFEST_DIR / "plugin.json")
                      .read_text(encoding="utf-8"))["version"] == staged["version"]


def test_install_with_no_codex_renders_live_and_drops_a_stale_staging_copy(home: Path, fake_install, monkeypatch) -> None:
    """No Codex: straight into the marketplace, and the staging copy an earlier
    run left while Codex was open does not outlive it."""
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    cp.install(home, vault="/tmp/vault", register=False)
    assert cp.staged_render(home) is not None
    monkeypatch.setattr(cp, "codex_processes", lambda: [])
    outcome = cp.install(home, vault="/tmp/vault", register=False)
    assert "staged" not in outcome and not cp.staging_root(home).exists()
    assert cp.status(home)["version"] == outcome["version"]


@pytest.mark.skipif(os.name != "nt", reason="an open handle blocks deletion only on Windows")
def test_install_survives_a_staging_file_someone_holds_open(home: Path, fake_install, monkeypatch) -> None:
    """An indexer holding a handle on the old staging copy must not fail an
    install that otherwise worked: that copy stays until the next install
    finds it loose, and `uninstall` says whether it really went."""
    held = cp.staging_root(home) / "render" / "held.txt"
    held.parent.mkdir(parents=True)
    held.write_text("x", encoding="utf-8")
    with held.open("rb"):
        outcome = cp.install(home, vault="/tmp/vault", register=False)
        assert "staged" not in outcome
        assert (cp.plugin_root(home) / cp.MANIFEST_DIR / "plugin.json").is_file()
        assert held.exists()  # still held: left for the next install
        (cp.staging_root(home) / "render" / "loose.txt").write_text("y", encoding="utf-8")
        monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
        monkeypatch.setattr(cp, "_run_codex", lambda _arguments: (0, "removed"))
        removed = cp.uninstall(home)
        assert removed["staging_removed"] is False and held.exists()
        assert not (cp.staging_root(home) / "render" / "loose.txt").exists()  # what it could, it took
    cp.install(home, vault="/tmp/vault", register=False)
    assert not cp.staging_root(home).exists()


def test_install_still_registers_the_running_version_and_when_told_to_activate_anyway(
        home: Path, fake_install, monkeypatch) -> None:
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    staged = cp.install(home, vault="/tmp/vault", register=False)["version"]
    (home / "config.toml").write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    calls, spawned = [], []
    monkeypatch.setattr(cp, "_register", lambda *_args: calls.append(1) or {"status": "ok", "commands": []})
    monkeypatch.setattr(cp, "_spawn_waiter", lambda *_args, **_kwargs: spawned.append(1) or {"status": "deferred"})
    # Codex runs this very version: `plugin add` would change nothing.
    monkeypatch.setattr(cp, "installed_version", lambda: staged)
    outcome = cp.install(home, vault="/tmp/vault", register=True)
    assert calls == [1] and spawned == [] and outcome["activated_while_running"] == []
    # Another version while Codex runs, taken knowingly: activated, and said so.
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    outcome = cp.install(home, vault="/tmp/vault", register=True, activate_while_running=True)
    assert calls == [1, 1] and spawned == [] and outcome["activated_while_running"] == [17164]


def test_running_codex_says_when_its_hooks_cannot_run(home: Path, monkeypatch) -> None:
    """The installed entry created after the open Codex started: that process
    loaded the previous copy's trust, and its plugin hooks fail until it
    restarts. A Codex started after the entry is fine; no Codex, nothing said."""
    monkeypatch.setattr(cp, "codex_processes", lambda: [17200, 17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.new")
    entry = cp.cache_root(home) / "0.1+render.new"
    entry.mkdir(parents=True)
    created = cp._entry_created(entry)
    earlier = (created - timedelta(hours=1)).astimezone()
    later = (created + timedelta(hours=1)).astimezone()
    monkeypatch.setattr(cp, "codex_start_times", lambda: {17164: earlier, 17200: later})
    running = cp.running_codex(home)
    assert running["pids"] == [17164, 17200] and running["stale"] is True
    assert running["earliest"] == earlier.isoformat() and "pid 17164" in running["detail"]
    assert "plugin contents changed; hook approval required" in running["detail"]
    monkeypatch.setattr(cp, "codex_start_times", lambda: {17164: later, 17200: later})
    assert cp.running_codex(home)["stale"] is False
    monkeypatch.setattr(cp, "codex_processes", lambda: [])
    assert cp.status(home)["running"] == {"pids": [], "started": {}, "earliest": None, "entry": "",
                                          "entry_created": None, "stale": False, "retrusted": None, "detail": ""}


def test_running_codex_takes_a_plugin_hook_it_ran_after_the_entry_as_retrust(home: Path, monkeypatch) -> None:
    """The entry is newer than the open Codex, and the trust was re-approved in
    its own client (`/hooks`): that Codex re-read the trust and runs the newer
    copy's hooks. The health file shows it — a plugin hook written under that
    Codex after the entry appeared — and status stops saying NOT running, or
    the owner restarts for nothing. A record whose Codex is gone (a `codex exec`
    probe), one older than the entry, or a loose hook's, is no such proof."""
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.new")
    entry = cp.cache_root(home) / "0.1+render.new"
    entry.mkdir(parents=True)
    created = cp._entry_created(entry)
    earlier = (created - timedelta(hours=1)).astimezone()
    monkeypatch.setattr(cp, "codex_start_times", lambda: {17164: earlier})
    monkeypatch.delenv("PLUGIN_ROOT", raising=False)
    vault = home / "vault"
    # A clock of our own, anchored on the entry's own creation: the proof is
    # about the order of events; a runner's clock need not move between two
    # writes (the CI Windows runner stamped both records with the same
    # microsecond), and a fixed wall-clock hour stops being "after the entry,
    # before now" once the day moves past it.
    noon = created.astimezone(timezone.utc)

    class Clock(datetime):
        ticks = 0

        @classmethod
        def now(cls, tz=None):
            cls.ticks += 1
            moment = noon + timedelta(seconds=cls.ticks)
            return moment.astimezone(tz) if tz else moment

    monkeypatch.setattr(ch, "datetime", Clock)
    assert cp.running_codex(home)["stale"] is True
    # A probe wrote this one: the Codex above it is not running any more.
    monkeypatch.setattr(ch, "_process_ancestors", lambda limit=4: [4242])
    ch._record_outcome("UserPromptSubmit", "", vault, "ok", home=home)
    assert cp.running_codex(home)["stale"] is True and cp.running_codex(home)["retrusted"] is None
    # Under the open Codex, but a loose hook's: it does not vouch for the plugin's.
    monkeypatch.setattr(ch, "_process_ancestors", lambda limit=4: [17164])
    ch._record_outcome("UserPromptSubmit", "", vault, "ok", home=home)
    assert cp.running_codex(home)["stale"] is True
    # The plugin's own hook under the open Codex, but older than the entry: no proof.
    monkeypatch.setenv("PLUGIN_ROOT", str(entry))
    ch._record_outcome("Stop", ch.CAPTURE, vault, "recorded", home=home)
    older = datetime.fromisoformat(ch._health(home, vault)["Stop:capture"]["at"])
    # The plugin's own hook, under the open Codex, after the entry: proof.
    ch._record_outcome("UserPromptSubmit", "", vault, "ok", home=home)
    newer = datetime.fromisoformat(ch._health(home, vault)["UserPromptSubmit:handler"]["at"])
    assert newer > older
    # Both records older than the entry: no proof.
    monkeypatch.setattr(cp, "_entry_created", lambda _path: newer + timedelta(seconds=1))
    assert cp.running_codex(home)["stale"] is True
    # The entry appeared between the two.
    appeared = older + (newer - older) / 2
    monkeypatch.setattr(cp, "_entry_created", lambda _path: appeared)
    running = cp.running_codex(home)
    assert running["stale"] is False and running["retrusted"]["pid"] == 17164
    assert running["retrusted"]["handler"] == "UserPromptSubmit:handler"
    assert running["earliest"] == earlier.isoformat()
    assert "ran UserPromptSubmit:handler" in running["detail"]
    assert "the hooks it runs are this copy" in running["detail"]
    assert "re-approved" in running["detail"] and "loaded its plugins after the install" in running["detail"]
    assert "plugin contents changed" not in running["detail"]
    # The health record is a UTC stamp; the line a person reads is local time.
    assert f"at {newer.astimezone():%H:%M} after" in running["detail"]
    assert [item["handler"] for item in ch.outcomes_after(appeared, home)] == ["UserPromptSubmit:handler"]
    assert ch.outcomes_after(appeared, home)[-1]["ancestors"] == [17164]
    assert ch.outcomes_after(appeared, home)[-1]["plugin"] is True
    assert cp.status(home)["running"]["retrusted"]["pid"] == 17164


def test_stale_mcp_names_a_server_that_predates_the_package(home: Path, monkeypatch) -> None:
    """The MCP server imports the package once. One started before the package
    was last written answers every memory tool with the code loaded then — a
    build 159 commits old kept serving while `codex plugin list` named the
    newest. A server started after the write is fine; no server, nothing said."""
    monkeypatch.setattr(cp, "mcp_server_processes", lambda: [17720])
    monkeypatch.setattr(cp, "codex_processes", lambda: [])
    written = datetime(2026, 12, 23, 3, 42).astimezone()
    monkeypatch.setattr(cp, "package_written_at", lambda *_args, **_kwargs: written)
    earlier, later = written - timedelta(hours=4), written + timedelta(minutes=5)
    monkeypatch.setattr(cp, "_start_times", lambda pids: {17720: earlier})
    running = cp.stale_mcp(home)
    assert running["pids"] == [17720] and running["stale"] is True
    assert "pid 17720" in running["detail"]
    assert "imported the package before it was last written" in running["detail"]
    monkeypatch.setattr(cp, "_start_times", lambda pids: {17720: later})
    assert cp.stale_mcp(home)["stale"] is False
    monkeypatch.setattr(cp, "mcp_server_processes", lambda: [])
    assert cp.status(home)["mcp"] == {"pids": [], "started": {}, "package_written": None, "stale": False, "detail": ""}


def test_mcp_server_processes_count_a_launcher_pair_once(monkeypatch) -> None:
    """A venv `python.exe` is a launcher that spawns the interpreter the modules
    load in: two rows, one server. The listing costs a PowerShell start, so it
    runs without a window like every other subprocess in the package."""
    seen: list = []

    def fake_run(*args, **kwargs):
        seen.append((args[0], kwargs))
        return subprocess.CompletedProcess(args[0], 0, stdout="901\t900\n900\t1\nnot a row\n", stderr="")

    monkeypatch.setattr(cp.subprocess, "run", fake_run)
    found = cp.mcp_server_processes()
    command, options = seen[0]
    if os.name == "nt":
        assert found == [901]
        assert command[0].lower().endswith("powershell")
        assert "mcp_server" in command[-1] and "obsidian_wiki\\.cli mcp" in command[-1]
        assert options.get("creationflags") == subprocess.CREATE_NO_WINDOW
    else:
        assert found == []  # /proc has no process 901 here, so nothing can be dated
        assert command[0] == "pgrep"
    assert cp._launcher_children([(222, 1), (900, 1), (901, 900)]) == [222, 901]


def test_package_written_at_judges_the_installed_package_not_a_checkout(home: Path, tmp_path: Path, monkeypatch) -> None:
    """The installed entry's plugin.local.json names the package a server loads.
    Without one, a checkout must keep quiet: its files are never what a running
    server imported, so comparing against them would call every server stale."""
    monkeypatch.setattr(cp, "installed_version", lambda: "")
    site = tmp_path / "venv" / "Lib" / "site-packages"
    (site / "obsidian_wiki").mkdir(parents=True)
    module = site / "obsidian_wiki" / "cli.py"
    module.write_text("x = 1\n", encoding="utf-8")
    stamp = datetime(2026, 12, 22, 23, 4).timestamp()
    os.utime(module, (stamp, stamp))
    assert cp.package_written_at(home) is None
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.new")
    scripts = cp.cache_root(home) / "0.1+render.new" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "plugin.local.json").write_text(json.dumps({"package_parent": str(site)}), encoding="utf-8")
    assert cp.package_written_at(home) == datetime.fromtimestamp(stamp).astimezone()


def test_cli_install_and_status_explain_a_running_codex(home: Path, fake_install, monkeypatch, capsys) -> None:
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.old")
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    monkeypatch.setattr(cp, "_spawn_waiter", lambda *_args, **_kwargs: {
        "status": "deferred", "pid": 7, "detail": "a Codex is open", "log": "C:/log", "state": "s", "commands": []})
    registered = []
    monkeypatch.setattr(cp, "_register", lambda *_args: registered.append(1) or {"status": "ok", "commands": []})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 0
    out = capsys.readouterr().out
    assert registered == [] and "activation deferred: a Codex is open" in out and "pid 7" in out
    assert "staged at:" in out and "marketplace is live" in out
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault", "--activate-while-running"]) == 0
    out = capsys.readouterr().out
    assert registered == [1] and "WARNING: activated under a running Codex (pid 17164)" in out
    assert "staged at:" not in out and not cp.staging_root(home).exists()
    # status names the open Codex and, when it predates the installed entry, says its hooks cannot run.
    _install(home)
    (home / "config.toml").write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1+render.new")
    entry = cp.cache_root(home) / "0.1+render.new"
    entry.mkdir(parents=True)
    earlier = (cp._entry_created(entry) - timedelta(hours=1)).astimezone()
    monkeypatch.setattr(cp, "codex_start_times", lambda: {17164: earlier})
    monkeypatch.setattr(cp, "stale_mcp", lambda *_args, **_kwargs: {
        "pids": [17720], "started": {}, "package_written": earlier.isoformat(), "stale": True,
        "detail": "the MCP server (pid 17720, started 2026-12-22 23:42) imported the package before it was "
                  "last written"})
    assert cli.main(["codex-plugin", "status"]) == 0
    out = capsys.readouterr().out
    assert "open:     Codex is running (pid 17164" in out
    assert "staged:   v" in out and "waiting in" in out  # the `_install` above staged it
    assert "hooks:    NOT running in the open Codex" in out and "Quit and reopen Codex" in out
    assert "mcp:      server pid 17720 — STALE:" in out
    assert "imported the package before it was last written" in out
    assert cli.main(["codex-plugin", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["mcp"]["stale"] is True
    # The client re-approved the hooks and the open Codex ran a plugin hook
    # afterwards: that is proof, and both commands say so instead of red.
    monkeypatch.setattr(ch, "_process_ancestors", lambda limit=4: [17164])
    monkeypatch.setenv("PLUGIN_ROOT", str(entry))
    ch._record_outcome("Stop", ch.CAPTURE, home / "vault", "recorded", home=home)
    assert cli.main(["codex-plugin", "status"]) == 0
    out = capsys.readouterr().out
    assert "hooks:    running in the open Codex" in out and "NOT running" not in out
    monkeypatch.setattr(ch, "runtime_status", lambda *_args, **_kwargs: {
        "available": False, "error": "no Codex runtime in this test"})
    assert cli.main(["codex-hooks", "status", "--vault", str(home / "vault")]) in (0, 1)
    out = capsys.readouterr().out
    assert "note: Stop:capture ran under the open Codex (pid 17164) at" in out
    assert "so the hooks it runs are this copy" in out and "NOT running" not in out
    assert "last=recorded" in out and "under pid 17164" in out  # which Codex ran it, at a glance
    monkeypatch.setattr(cp, "codex_start_times", lambda: {17164: (earlier + timedelta(days=2)).astimezone()})
    assert cli.main(["codex-plugin", "status"]) == 0
    assert "NOT running" not in capsys.readouterr().out


def test_cli_status_explains_a_first_install_staged_while_codex_runs(home: Path, fake_install, monkeypatch, capsys) -> None:
    """A first install under an open Codex leaves the marketplace empty by
    design: the render is staged and the waiter registers it once Codex quits.
    `status` must not then say "not rendered — run install", which sends the
    owner to run it again for the same deferred result."""
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "codex_processes", lambda: [17164])
    monkeypatch.setattr(cp, "installed_version", lambda: "")
    monkeypatch.setattr(cp, "_spawn_waiter", lambda *_args, **_kwargs: {
        "status": "deferred", "pid": 7, "detail": "a Codex is open", "log": "C:/log", "state": "s", "commands": []})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 0
    assert not (cp.plugin_root(home) / cp.MANIFEST_DIR / "plugin.json").exists()
    assert cp.staged_render(home) is not None
    assert cli.main(["codex-plugin", "status"]) == 0
    out = capsys.readouterr().out
    assert "marketplace: empty" in out and "is staged and lands there once Codex has quit" in out
    assert "not rendered" not in out and "staged:   v" in out


def test_spawn_waiter_starts_the_package_interpreter_without_a_window_or_a_pin(home: Path, monkeypatch) -> None:
    """The waiter runs the package's own interpreter on its record, with no
    console, and from the temp dir: a cwd inside the plugin would be the very
    pin it waits out. The record names PID 0 until the waiter reports itself,
    so the two never race over the file."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    launched = {}

    class Process:
        pid = 4242

    def popen(command, **kwargs):
        launched["command"] = command
        launched.update(kwargs)
        return Process()

    monkeypatch.setattr(cp.subprocess, "Popen", popen)
    deferred = cp._spawn_waiter(home, "1+render.abc", vault="/tmp/vault", replace_loose=False, trust_hooks=True)
    assert deferred["status"] == "deferred" and deferred["pid"] == 4242
    assert launched["command"][1:] == ["-m", cp.WAITER_MODULE, str(cp.activation_path(home))]
    assert launched["command"][0] == cp.package_python()
    assert launched["creationflags"] == cp.no_window_flags() | cp.WAITER_BREAKAWAY
    assert launched["stdin"] == cp.subprocess.DEVNULL and launched["stderr"] == cp.subprocess.STDOUT
    assert not Path(launched["cwd"]).is_relative_to(cp.marketplace_root(home))
    assert launched["env"][cp.PYTHON_ENV] == cp.package_python()
    record = json.loads(cp.activation_path(home).read_text(encoding="utf-8"))
    assert {key: record[key] for key in record if key not in ("started",)} == {
        "state": "waiting", "pid": 0, "version": "1+render.abc", "vault": "/tmp/vault",
        "replace_loose": False, "trust_hooks": True, "codex_home": str(home), "deadline": cp.WAITER_TIMEOUT,
        "why": "running"}
    # A second call for the same render does not start a second waiter.
    record["pid"] = os.getpid()
    cp._write_json(cp.activation_path(home), record)
    again = cp._spawn_waiter(home, "1+render.abc", vault="/tmp/vault", replace_loose=False, trust_hooks=True)
    assert again["status"] == "deferred" and again["pid"] == os.getpid() and "already scheduled" in again["detail"]


def test_spawn_waiter_leaves_the_scheduling_codex_job_when_windows_allows_it(home: Path, monkeypatch) -> None:
    """The waiter must outlive the Codex that scheduled it. On Windows that Codex
    tears down its job — and the waiter with it — the moment it quits (12-23
    19:31); the breakaway flag is what takes the waiter out of the job. A job
    that forbids it answers error 5, and the waiter then starts as before."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    attempts = []

    class Process:
        pid = 4242

    def popen(command, **kwargs):
        attempts.append(kwargs["creationflags"])
        if len(attempts) == 1:
            denied = PermissionError(13, "Access is denied")
            denied.winerror = 5
            raise denied
        return Process()

    monkeypatch.setattr(cp, "WAITER_BREAKAWAY", 0x0100_0000)
    monkeypatch.setattr(cp.subprocess, "Popen", popen)
    deferred = cp._spawn_waiter(home, "1+render.abc", vault="", replace_loose=True, trust_hooks=False)
    assert deferred["status"] == "deferred" and deferred["pid"] == 4242
    assert attempts == [cp.no_window_flags() | 0x0100_0000, cp.no_window_flags()]
    # Any other failure to start the waiter is reported, not retried.
    def broken(command, **kwargs):
        raise OSError("python is gone")

    monkeypatch.setattr(cp.subprocess, "Popen", broken)
    cp._write_json(cp.activation_path(home), {"state": "done"})
    outcome = cp._spawn_waiter(home, "1+render.abc", vault="", replace_loose=True, trust_hooks=False)
    assert outcome["status"] == "manual" and "python is gone" in outcome["detail"]


def test_revive_lost_waiter_starts_a_waiter_for_a_dead_one(home: Path, monkeypatch) -> None:
    """12-23 to 12-26: the waiter died with the Codex that scheduled it and the
    staged render waited for nobody. The SessionStart hook asks for a new one,
    with the schedule's own vault and trust flags."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    launched = []

    class Process:
        pid = 5151

    monkeypatch.setattr(cp.subprocess, "Popen",
                        lambda command, **_kwargs: launched.append(command) or Process())
    lost = {"state": "lost", "pid": 4242, "version": "1+render.next", "codex_home": str(home),
            "vault": "/tmp/vault", "replace_loose": False, "trust_hooks": True}
    monkeypatch.setattr(cp, "activation_state", lambda _home=None: lost)
    revived = cp.revive_lost_waiter(home)
    assert revived["status"] == "deferred" and revived["pid"] == 5151 and revived["why"] == "revived"
    assert "died with the Codex that scheduled it" in revived["detail"]
    record = json.loads(cp.activation_path(home).read_text(encoding="utf-8"))
    assert record["state"] == "waiting" and record["version"] == "1+render.next"
    assert record["vault"] == "/tmp/vault" and record["replace_loose"] is False and record["trust_hooks"] is True
    # A living schedule, a finished one, none at all, or one without a version starts nothing.
    for quiet in ({"state": "waiting", "pid": 4242, "version": "1+render.next"}, {"state": "done"}, None,
                  {"state": "lost", "version": ""}):
        monkeypatch.setattr(cp, "activation_state", lambda _home=None, record=quiet: record)
        assert cp.revive_lost_waiter(home) is None
    assert len(launched) == 1


def test_spawn_waiter_reports_a_waiter_it_could_not_start(home: Path, monkeypatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)

    def popen(*_args, **_kwargs):
        raise OSError("python is gone")

    monkeypatch.setattr(cp.subprocess, "Popen", popen)
    outcome = cp._spawn_waiter(home, "1+render.abc", vault="", replace_loose=True, trust_hooks=False)
    assert outcome["status"] == "manual" and "python is gone" in outcome["detail"]
    assert cp.activation_state(home)["state"] == "done"


def test_spawn_waiter_stops_the_waiter_of_another_render(home: Path, monkeypatch) -> None:
    """Two renders staged under one open Codex must not leave two waiters. One
    started by this package steps aside once its record is replaced; one started
    by an older package does not, and would run `plugin add` beside the new one.
    The record's PID alone proves nothing — PIDs are reused — so only a process
    that still answers to the waiter module is stopped."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    killed, launched = [], {}
    alive = {4242: True}

    class Process:
        pid = 5151

    monkeypatch.setattr(cp, "_python_processes_matching", lambda pattern: [(4242, 4241)] if "waiter" in pattern else [])
    monkeypatch.setattr(cp, "pid_alive", lambda pid: alive.get(pid, False))

    def kill(pid, _sig):
        killed.append(pid)
        alive[pid] = False

    monkeypatch.setattr(cp.os, "kill", kill)
    monkeypatch.setattr(cp.subprocess, "Popen",
                        lambda command, **_kwargs: launched.update(command=command) or Process())
    old = {"state": "waiting", "pid": 4242, "version": "1+render.old", "codex_home": str(home)}
    cp._write_json(cp.activation_path(home), old)
    # The same render keeps its waiter; a reused PID or a finished record stops nothing.
    assert cp._superseded_waiter(old, "1+render.old") == 0
    assert cp._superseded_waiter({**old, "pid": 7777}, "1+render.new") == 0
    assert cp._superseded_waiter({**old, "state": "done"}, "1+render.new") == 0 and killed == []
    deferred = cp._spawn_waiter(home, "1+render.new", vault="", replace_loose=True, trust_hooks=False)
    assert killed == [4242] and deferred["status"] == "deferred" and deferred["pid"] == 5151
    assert "stopped the waiter of v1+render.old (pid 4242)" in deferred["detail"]
    record = json.loads(cp.activation_path(home).read_text(encoding="utf-8"))
    assert record["version"] == "1+render.new" and record["state"] == "waiting"


def test_status_reports_a_pending_activation_and_the_last_outcome(home: Path) -> None:
    home.mkdir(parents=True)
    assert cp.status(home)["pending"] is None and cp.status(home)["activation"] is None
    record = {"state": "waiting", "pid": os.getpid(), "version": "1+render.new",
              "started": "2026-12-23T00:00:00+00:00", "waiting_for": "codex pid 17164"}
    cp._write_json(cp.activation_path(home), record)
    assert cp.status(home)["pending"]["waiting_for"] == "codex pid 17164"
    # A waiter that died without a word is not a pending activation.
    cp._write_json(cp.activation_path(home), {**record, "pid": 0x7FFFFFFF})
    state = cp.status(home)
    assert state["pending"] is None and state["activation"]["state"] == "lost"
    # PID 0 is the instant before the waiter reports itself; minutes of it is not.
    cp._write_json(cp.activation_path(home), {**record, "pid": 0, "started": "2026-01-01T00:00:00+00:00"})
    assert cp.status(home)["activation"]["state"] == "lost"
    # Mid-activation counts as pending too: the waiter is alive and installing.
    cp._write_json(cp.activation_path(home), {**record, "state": "installing"})
    assert cp.status(home)["pending"]["state"] == "installing" and cp.status(home)["activation"] is None
    cp._write_json(cp.activation_path(home), {"state": "failed", "version": "1+render.new", "detail": "pinned"})
    outcome = cp.status(home)
    assert outcome["pending"] is None and outcome["activation"]["detail"] == "pinned"


def test_uninstall_withdraws_a_scheduled_activation(home: Path, fake_install, monkeypatch) -> None:
    """Otherwise the waiter would reinstall what was just uninstalled."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    _install(home)
    cp._write_json(cp.activation_path(home), {"state": "waiting", "pid": os.getpid(), "version": "x"})
    outcome = cp.uninstall()
    assert outcome["cancelled"] == "x" and cp.activation_state(home)["state"] == "cancelled"


def test_an_install_that_activates_the_render_itself_settles_the_schedule(home: Path, fake_install, monkeypatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(home))
    cp._write_json(cp.activation_path(home), {"state": "waiting", "pid": os.getpid(), "version": "x"})
    monkeypatch.setattr(cp, "_register", lambda *_args: {"status": "ok", "commands": []})
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    cp.install(home, vault="/tmp/vault", register=True)
    assert cp.activation_state(home)["state"] == "done"


def test_install_drops_the_empty_cache_entries_an_earlier_upgrade_left(home: Path, fake_install, monkeypatch) -> None:
    """Codex empties the entry it replaces, then cannot delete the directory
    while a session's MCP server has it as its cwd. The shell that stays
    answers "held" to the pin probe although it can serve nobody; it goes once
    nothing holds it. Anything with a file in it, and the entry Codex runs,
    stays."""
    monkeypatch.setenv("CODEX_HOME", str(home))
    home.mkdir(parents=True)
    version = _install(home)["version"]
    entries = cp.cache_root(home)
    shell, live, staged, running = (entries / name for name in
                                    ("0.1+render.shell", "0.1+render.live", "0.1+render.staged", version))
    for entry in (shell, live, staged, running):
        entry.mkdir(parents=True)
    (live / "plugin.json").write_text("{}", encoding="utf-8")
    (staged / "plugin.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cp, "_register", lambda *_args: {"status": "ok", "commands": []})
    monkeypatch.setattr(ch, "runtime_status", lambda _home: {"available": True, "hooks": []})
    outcome = cp.install(home, vault="/tmp/vault", register=True)
    assert outcome["dropped"] == [shell.name]
    # The version sorts differently in CI (0.0.0+dev…) than from a tagged checkout.
    assert {path.name for path in entries.iterdir()} == {live.name, staged.name, running.name}
    assert cp.drop_empty_cache_entries(home, keep=version) == []


def test_codex_pids_come_from_the_exact_executable_name() -> None:
    """`tasklist` lists the sandbox service and the computer-use helper too;
    neither is Codex, and waiting for them would be waiting forever."""
    listing = ('"codex-windows-sandbox-service.exe","6740","Services","0","25,700 K"\n'
               '"codex.exe","17164","Console","1","221,020 K"\n'
               '"ChatGPT.exe","2528","Console","1","800,000 K"\n'
               '"codex-computer-use-swift.exe","18168","Console","1","29,920 K"\n')
    assert cp._pids_in_tasklist(listing) == [17164]
    assert cp._pids_in_tasklist("INFO: No tasks are running which match the specified criteria.") == []


@pytest.mark.skipif(os.name != "nt", reason="a cwd pins a directory only on Windows")
def test_pinned_entries_see_the_directory_a_process_runs_in(tmp_path: Path) -> None:
    """Opening the entry for DELETE access asks the OS the same question the
    rename in `plugin add` does: error 32 while a process has it as its cwd."""
    home = tmp_path / "home"
    entries = cp.cache_root(home)
    live, free = entries / "0.1+render.live", entries / "0.1+render.free"
    live.mkdir(parents=True)
    free.mkdir()
    assert cp.pinned_entries(home) == {}
    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=live,
                              creationflags=cp.no_window_flags())
    try:
        # The child opens its working directory as it starts, a beat after Popen returns —
        # and a loaded machine (the full suite spawning children, a virus scanner looking
        # at each python.exe) can take seconds; 5 s was seen to be too short, so wait 20.
        for _ in range(400):
            held = cp.pinned_entries(home)
            if held:
                break
            time.sleep(0.05)
        assert held == {live.name: 32}
    finally:
        holder.terminate()
        holder.wait(timeout=30)
    assert cp.pinned_entries(home) == {}


def test_render_versions_the_plugin_by_its_content(home: Path, fake_install, tmp_path) -> None:
    """One cache entry per render: Codex upgrades by renaming the entry being
    replaced, which Windows refuses while a running session's MCP server has
    it as its cwd. Identical content must keep the version so a re-render is
    recognised and skipped."""
    first = _install(home)
    assert re.search(r"render\.[0-9a-f]{12}$", first["version"]), first["version"]
    manifest = json.loads((Path(first["root"]) / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["version"] == first["version"]
    assert _install(home)["version"] == first["version"]
    (fake_install["skills"] / "wiki-query" / "new-note.md").write_text("changed\n", encoding="utf-8")
    changed = _install(home)
    assert changed["version"] != first["version"]


def test_render_drops_what_an_earlier_render_left_in_scripts(home: Path, fake_install) -> None:
    """The plugin is rendered in place and `plugin add` copies the directory:
    a script the previous version wrote (a generic entry, since removed) would
    ship again with the new one."""
    root = Path(_install(home)["root"])
    (root / "scripts" / "leftover.py").write_text("# earlier render\n", encoding="utf-8")

    outcome = _install(home)

    scripts = Path(outcome["root"]) / "scripts"
    assert sorted(path.name for path in scripts.iterdir()) == ["hook.py", "mcp_server.py", "plugin.local.json"]


def test_register_skips_add_only_when_codex_runs_this_render(home: Path, fake_install, monkeypatch) -> None:
    """A `plugin add` that could not activate its version leaves the staged copy
    in the cache, byte-identical to the render. Comparing trees called that
    "already registered"; what Codex runs comes from Codex."""
    outcome = _install(home)
    (home / "config.toml").write_text(f'[plugins."{cp.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
    ran = []
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "_run_codex", lambda arguments: ran.append(arguments) or (0, "ok"))
    monkeypatch.setattr(cp, "installed_version", lambda: "0.1.dev477+gc583f0833")

    staged = cp._register(home, outcome["version"])

    assert staged["status"] == "ok" and ran, "a staged copy is not an installed one"
    ran.clear()
    monkeypatch.setattr(cp, "installed_version", lambda: outcome["version"])
    skipped = cp._register(home, outcome["version"])
    assert skipped["status"] == "ok" and skipped["commands"] == [] and ran == []
    assert "already registered" in skipped["detail"]


def test_installed_version_reads_what_codex_says_it_runs(monkeypatch) -> None:
    listing = json.dumps({"installed": [{"pluginId": cp.PLUGIN_ID, "version": "1.0+render.abc",
                                         "installed": True, "enabled": True}], "available": []})
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "codex")
    monkeypatch.setattr(cp, "_run_codex", lambda _arguments: (0, "warning: noise\n" + listing + "\ntrailing text"))
    assert cp.installed_version() == "1.0+render.abc"
    monkeypatch.setattr(cp, "_run_codex", lambda _arguments: (0, json.dumps({"installed": [], "available": []})))
    assert cp.installed_version() == ""
    monkeypatch.setattr(cp, "_run_codex", lambda _arguments: (1, "Error: codex exploded"))
    assert cp.installed_version() == ""
    monkeypatch.setattr(cp.shutil, "which", lambda _name: "")
    assert cp.installed_version() == ""


def test_children_of_a_launcher_process_reach_the_package(tmp_path: Path) -> None:
    """A hook the plugin started runs on the bare interpreter; the worker it
    detaches and the merge driver it writes into git's config are separate
    processes. Started on the interpreter the render recorded, they must
    import the package from any directory."""
    if sys.prefix == sys.base_prefix:
        pytest.skip("not running from a virtual environment")
    root = tmp_path / "plugin"
    cp.render(root)
    env = _launcher_env(tmp_path)
    child = subprocess.run(
        [cp.BARE_PYTHON, "-c",
         "import runpy, subprocess, sys\n"
         "sys.argv = ['hook.py', 'SessionStart']\n"
         "runpy.run_path('./scripts/hook.py', run_name='not_main')\n"
         "from obsidian_wiki import _proc\n"
         "command = _proc.reexec('cli', '--version')\n"
         "print(command[0])\n"
         f"print(subprocess.run(command, cwd=r'{tmp_path}', capture_output=True, text=True).stdout.strip())"],
        cwd=root, env=env, capture_output=True, timeout=60)
    assert child.returncode == 0 and b"Traceback" not in child.stderr, child.stderr[-600:]
    python, version = child.stdout.decode("utf-8").strip().splitlines()
    assert python == Path(sys.executable).as_posix(), "the render's own interpreter, not the bare one"
    import obsidian_wiki

    assert obsidian_wiki.__version__ in version, version


def _enabled(home: Path, *, enabled: bool = True) -> None:
    (home / "config.toml").write_text(
        f'[plugins."{ch.PLUGIN_ID}"]\nenabled = {str(enabled).lower()}\n', encoding="utf-8")


def _running(*, stale: bool = False, pids=(6820,)) -> dict:
    return {"pids": list(pids), "started": {}, "earliest": None, "entry": "0.1+render.running",
            "entry_created": None, "stale": stale,
            "detail": "the open Codex (pid 6820) loaded an earlier copy" if stale else ""}


def _server(*, stale: bool = False, pids=(17080,)) -> dict:
    return {"pids": list(pids), "started": {}, "package_written": None, "stale": stale,
            "detail": "the MCP server (pid 17080) imported the package before it was last written" if stale else ""}


def _quiet(monkeypatch, running: dict, server: dict, health: dict | None = None, pending: dict | None = None) -> None:
    monkeypatch.setattr(cp, "running_codex", lambda *_args, **_kwargs: running)
    monkeypatch.setattr(cp, "stale_mcp", lambda *_args, **_kwargs: server)
    monkeypatch.setattr(cp, "activation_state", lambda *_args, **_kwargs: pending)
    monkeypatch.setattr(ch, "_health", lambda *_args, **_kwargs: health or {})


def test_doctor_says_nothing_without_a_rendered_plugin(home: Path) -> None:
    """A machine that never installed the plugin gains no doctor line at all."""
    assert cp.doctor_checks(home, vault=None) == []


def test_doctor_passes_when_the_plugin_runs_the_installed_copy(home: Path, fake_install, monkeypatch) -> None:
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(), _server())

    plugin, server = cp.doctor_checks(home, vault=None)

    assert plugin == {"name": "codex-plugin", "status": "pass",
                      "detail": "v0.1+render.running runs in the open Codex (pid 6820)", "hint": ""}
    assert server["name"] == "codex-plugin-mcp" and server["status"] == "pass" and "pid 17080" in server["detail"]


def test_doctor_names_a_deferred_activation_without_calling_it_a_fault(home: Path, fake_install, monkeypatch) -> None:
    """"Installed, waiting for Codex to quit" explains hooks that are not
    running; it is not itself a fault."""
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(), _server(),
           pending={"state": "waiting", "version": "0.1+render.next", "waiting_for": "codex pid 6820"})

    plugin, _ = cp.doctor_checks(home, vault=None)

    assert plugin["status"] == "pass"
    assert "v0.1+render.next activates once Codex has completely quit (codex pid 6820)" in plugin["detail"]


def test_doctor_warns_when_a_deferred_activation_has_no_waiter(home: Path, fake_install, monkeypatch) -> None:
    """`lost`: the waiter died with the Codex that scheduled it. For three days
    the staged render sat there while doctor passed."""
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(), _server(),
           pending={"state": "lost", "version": "0.1+render.next", "pid": 4242})

    plugin, server = cp.doctor_checks(home, vault=None)

    assert plugin["status"] == "warn"
    assert "the deferred activation of v0.1+render.next has no waiter" in plugin["detail"]
    assert "codex-plugin install --vault <path> --trust-hooks --when-codex-exits" in plugin["hint"]
    assert server["status"] == "pass", "one fault is named once"


def test_doctor_warns_when_the_open_codex_cannot_run_the_hooks(home: Path, fake_install, monkeypatch) -> None:
    """The night of 12-22: installed, enabled, trusted, and every plugin hook
    in the open Codex failing. `codex-hooks status` said so; doctor passed."""
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(stale=True), _server())

    plugin, server = cp.doctor_checks(home, vault=None)

    assert plugin["status"] == "warn" and "loaded an earlier copy" in plugin["detail"]
    assert plugin["hint"] == f"{cp.RESTART_HINT} (see: obsidian-wiki codex-plugin status)"
    assert server["status"] == "pass", "one fault is named once"


def test_doctor_warns_about_a_stale_mcp_server_and_failed_handlers(
        home: Path, fake_install, monkeypatch, tmp_path: Path) -> None:
    from datetime import timezone

    _install(home)
    _enabled(home)
    stale_sync = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    _quiet(monkeypatch, _running(), _server(stale=True), health={
        "Stop:capture": {"outcome": "recorded", "source": "transcript"},
        "Stop:sync": {"outcome": "running", "at": stale_sync},
        "UserPromptSubmit:handler": {"outcome": "failed", "error": "local retrieval failed"},
    })

    plugin, server = cp.doctor_checks(home, vault=tmp_path)  # the handler records are per vault

    assert plugin["status"] == "warn"
    assert "the last UserPromptSubmit handler run failed: local retrieval failed" in plugin["detail"]
    assert "the last Stop sync run failed: started and did not finish within 15 minutes" in plugin["detail"]
    assert "obsidian-wiki codex-hooks status" in plugin["hint"]
    assert server["status"] == "warn" and server["hint"] == cp.RESTART_HINT
    assert "imported the package" in server["detail"]


def test_doctor_warns_when_the_plugin_is_rendered_but_disabled(home: Path, fake_install, monkeypatch) -> None:
    _install(home)
    _enabled(home, enabled=False)
    _quiet(monkeypatch, _running(pids=()), _server(pids=()))

    plugin, server = cp.doctor_checks(home, vault=None)

    assert plugin["status"] == "warn" and "not enabled" in plugin["detail"] and "/plugins" in plugin["hint"]
    assert server["status"] == "pass" and "no Codex is open" in server["detail"]


def test_doctor_does_not_call_an_unlisted_server_present(home: Path, fake_install, monkeypatch) -> None:
    """Where the OS will not list processes, "absent" and "unknown" look the
    same; that is `info`, not a pass and not a warning."""
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(), _server(pids=()))

    _, server = cp.doctor_checks(home, vault=None)

    assert server["status"] == "info" and "no wiki-memory MCP server is listed" in server["detail"]


def test_doctor_command_carries_the_plugin_lines(home: Path, monkeypatch, tmp_path: Path) -> None:
    from obsidian_wiki import cli

    line = {"name": "codex-plugin", "status": "warn", "detail": "hooks are not running", "hint": "restart"}
    seen = []
    monkeypatch.setattr(cp, "doctor_checks", lambda **kwargs: seen.append(kwargs) or [line])
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / ".manifest.json").write_text('{"sources": {}}', encoding="utf-8")

    report = cli.run_doctor(vault_override=str(vault))

    # The other lines depend on the machine; this one must be there, about
    # this vault, and counted by the headline like any other warning.
    assert line in report["checks"]
    assert seen == [{"vault": vault}]
    assert cli._doctor_status(report["checks"]) in {"warn", "fail"}


def test_a_staged_render_older_than_the_package_is_named(home: Path, fake_install, monkeypatch) -> None:
    """`install` re-stages only when it runs. A package upgraded after a render
    was staged leaves the older copy waiting, and the waiter would activate it:
    on 01-01 the 02:33 render — its setup skill still fetching a hook from
    upstream — sat behind a package fixed at 06:45, and both status commands
    showed the staged version without saying it was old. Compared by mtime."""
    _install(home)
    _enabled(home)
    _quiet(monkeypatch, _running(pids=()), _server(pids=()))
    manifest = cp.staging_root(home) / "render" / cp.MANIFEST_DIR / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"version": "1.0.0+render.old"}), encoding="utf-8")
    written = datetime(2027, 1, 1, 6, 45).astimezone()
    monkeypatch.setattr(cp, "package_written_at", lambda *_args, **_kwargs: written)
    old = written - timedelta(hours=4)
    os.utime(manifest, (old.timestamp(), old.timestamp()))

    stale = cp.stale_staged_render(home)
    assert stale["stale"] is True and "predates the installed package" in stale["detail"]
    assert cp.status(home)["staged_stale"]["stale"] is True
    checks = {check["name"]: check for check in cp.doctor_checks(home, vault=None)}
    assert checks["codex-plugin"]["status"] == "warn"
    assert "predates the installed package" in checks["codex-plugin"]["detail"]
    assert "codex-plugin install" in checks["codex-plugin"]["hint"]

    # Re-staged after the upgrade: nothing said. Nothing to judge by: nothing said.
    os.utime(manifest, ((written + timedelta(minutes=1)).timestamp(),) * 2)
    assert cp.stale_staged_render(home)["stale"] is False
    monkeypatch.setattr(cp, "package_written_at", lambda *_args, **_kwargs: None)
    assert cp.stale_staged_render(home) == {"stale": False, "rendered": None, "package_written": None, "detail": ""}