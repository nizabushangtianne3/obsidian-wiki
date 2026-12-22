"""The single-plugin Codex layout: rendered files, loose-piece removal, status."""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
    return {"site": site, "base": base, "skills": skills}


def _install(home: Path, **kwargs) -> dict:
    return cp.install(home, vault="/tmp/vault", register=False, **kwargs)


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
        "python ./scripts/hook.py SessionStart",
        "python ./scripts/hook.py UserPromptSubmit",
        "python ./scripts/hook.py Stop capture",
        "python ./scripts/hook.py Stop sync",
    ])
    assert hooks["SessionStart"][0]["hooks"][0]["additionalContextLimit"] == ch.SESSION_CONTEXT_LIMIT
    assert hooks["UserPromptSubmit"][0]["hooks"][0]["additionalContextLimit"] == ch.ADDITIONAL_CONTEXT_LIMIT
    assert hooks["Stop"][1]["hooks"][0]["timeout"] == 5

    local = json.loads((root / "scripts" / "plugin.local.json").read_text(encoding="utf-8"))
    assert local == {"package_parent": str(fake_install["site"]), "site_packages": str(fake_install["site"]),
                     "base_python": str(fake_install["base"]),
                     "pyvenv_cfg": str(fake_install["site"].parent.parent / "pyvenv.cfg"),
                     "vault": str(Path("/tmp/vault").resolve())}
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
    assert outcome["removed"] == {"skills": [], "hooks": [], "mcp": []}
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
    outcome = cp.uninstall(home)
    assert seen == [["plugin", "remove", ch.PLUGIN_ID], ["plugin", "marketplace", "remove", cp.MARKETPLACE_NAME]]
    assert outcome["removed"] is True and not cp.marketplace_root(home).exists()
    assert cp.uninstall(home)["removed"] is False


def test_cli_reports_registration_failure_as_exit_one(home: Path, fake_install, monkeypatch, capsys) -> None:
    from obsidian_wiki import cli

    monkeypatch.setenv("CODEX_HOME", str(home))
    # Codex itself is not running here: the stub stands in for the `plugin add`
    # that writes the enabled table `status` reads.
    def registered(_home: Path) -> dict:
        (home / "config.toml").write_text(f'[plugins."{ch.PLUGIN_ID}"]\nenabled = true\n', encoding="utf-8")
        return {"status": "ok", "commands": []}
    home.mkdir(parents=True)
    monkeypatch.setattr(cp, "_register", lambda _home: {"status": "manual", "detail": "codex exploded", "hint": "run this"})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 1
    out = capsys.readouterr().out
    assert "NOT registered: codex exploded" in out and "run: run this" in out
    monkeypatch.setattr(cp, "_register", registered)
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 0
    out = capsys.readouterr().out
    assert "registered with Codex (enabled)" in out and "42" not in out
    assert cli.main(["codex-plugin", "status", "--json"]) == 0
    assert cli.main(["codex-plugin", "status"]) == 0
    assert "Codex:    enabled" in capsys.readouterr().out
    # The stub returns manual again when asked a second time: the exit code follows.
    monkeypatch.setattr(cp, "_register", lambda _home: {"status": "manual", "detail": "boom", "hint": ""})
    assert cli.main(["codex-plugin", "install", "--vault", "/tmp/vault"]) == 1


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
    local = json.loads((root / "scripts" / "plugin.local.json").read_text(encoding="utf-8"))
    site = Path(local["site_packages"])
    if not ((site / "fastapi").is_dir() and (site / "mcp").is_dir()):
        pytest.skip("the [server] extra is not installed in this environment")
    init = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}})
    proc = subprocess.run([cp.BARE_PYTHON, "./scripts/mcp_server.py"], cwd=root, env=env,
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
    for flag in ("--keep-loose", "--no-register"):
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
