"""Tests for the doctor CLI command."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from obsidian_wiki.cli import list_skills, skills_dir

from conftest import build_index_state, make_fake_codegraph_bin, make_project


def _run(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def _run_env(
    home: Path, env_overrides: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(home)
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def _write_config(home: Path, vault: Path, *, version: str | None = None) -> None:
    config_dir = home / ".obsidian-wiki"
    config_dir.mkdir(parents=True, exist_ok=True)
    lines = [f'OBSIDIAN_VAULT_PATH="{vault}"']
    if version is not None:
        lines.append(f'OBSIDIAN_WIKI_VERSION="{version}"')
    (config_dir / "config").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _make_vault(vault: Path, *, manifest: str = '{"sources": {}}', migrated: bool = True) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "log.md").write_text("# log.md\n", encoding="utf-8")
    # `scaffold_vault` stamps index.md and hot.md with the memory writer's
    # marker, so a vault from `setup` is already adopted. Without it the
    # memory-surface check correctly warns that sync would skip those files.
    for name, kind in (("index.md", "index"), ("hot.md", "hot")):
        marker = f"generated_by: obsidian-wiki memory {kind}\n" if migrated else ""
        (vault / name).write_text(
            f"---\ntitle: {name}\n{marker}---\n\n# {name}\n", encoding="utf-8"
        )
    (vault / ".manifest.json").write_text(manifest, encoding="utf-8")


def _install_all_skills(home: Path) -> None:
    target = home / ".claude" / "skills"
    target.mkdir(parents=True, exist_ok=True)
    # A real copy of the bundled files: doctor compares content, so a stub
    # SKILL.md would read as an install that has drifted from the package.
    shutil.copytree(skills_dir(), target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def test_doctor_json_clean_install(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "pass"
    assert any(check["name"] == "manifest-json" and check["status"] == "pass" for check in data["checks"])
    # `pass` when the [server] extra is installed, `info` on a core-only
    # install (the extra's deps are absent by design). Either is healthy;
    # `fail` is the only outcome that means a broken install.
    modules = [c for c in data["checks"] if c["name"] == "package-modules"]
    assert modules and modules[0]["status"] in ("pass", "info"), modules


def test_doctor_names_a_package_module_that_fails_to_import(tmp_path: Path, monkeypatch) -> None:
    """An installed copy can drift from its own modules (a subcommand-only
    import, a helper added after the wheel was built). Doctor is run after an
    upgrade, so it is where that has to surface."""
    import importlib

    from obsidian_wiki.cli import _package_modules_check

    real_import_module = importlib.import_module

    def broken_import_module(name, *args, **kwargs):
        if name == "obsidian_wiki.lint":
            raise ImportError("cannot import name 'archived_names' from 'obsidian_wiki.provenance'")
        return real_import_module(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", broken_import_module)

    check = _package_modules_check()

    assert check["status"] == "fail"
    assert check["name"] == "package-modules"
    # The broken module is named, and so is any module that imports it.
    assert "lint" in check["detail"] and "archived_names" in check["detail"]
    assert "reinstall" in check["hint"]


def test_doctor_treats_a_missing_optional_extra_as_info_not_fail(monkeypatch) -> None:
    """The core wheel is dependency-free on purpose; `fastapi`/`mcp` arrive
    only with `[server]`. On a core-only install `server` and `oauth` cannot
    import, and that is a feature the user has not installed — not a broken
    package. Reporting it as `fail` made `doctor` exit 1 on every such install
    and told the user to reinstall for nothing."""
    import importlib

    from obsidian_wiki.cli import _package_modules_check

    real_import_module = importlib.import_module

    def missing_server_extra(name, *args, **kwargs):
        if name == "obsidian_wiki.server":
            raise ModuleNotFoundError("No module named 'fastapi'", name="fastapi")
        if name == "obsidian_wiki.oauth":
            raise ModuleNotFoundError("No module named 'mcp'", name="mcp")
        return real_import_module(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", missing_server_extra)

    check = _package_modules_check()

    assert check["status"] == "info"
    assert "server needs fastapi" in check["detail"]
    assert "oauth needs mcp" in check["detail"]
    assert "[server]" in check["hint"]
    assert "reinstall" not in check["detail"]


def test_doctor_still_fails_on_a_missing_internal_module(monkeypatch) -> None:
    """Positive control for the test above: a `ModuleNotFoundError` for one of
    *this package's* modules is real breakage and must stay `fail`, so the
    optional-extra carve-out cannot be widened into a blanket downgrade."""
    import importlib

    from obsidian_wiki.cli import _package_modules_check

    real_import_module = importlib.import_module

    def missing_internal_module(name, *args, **kwargs):
        if name == "obsidian_wiki.lint":
            raise ModuleNotFoundError("No module named 'obsidian_wiki.missing_helper'", name="obsidian_wiki.missing_helper")
        return real_import_module(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", missing_internal_module)

    check = _package_modules_check()

    assert check["status"] == "fail"
    assert "lint" in check["detail"]
    assert "reinstall" in check["hint"]


def test_optional_extra_roots_match_top_level_imports() -> None:
    """`_OPTIONAL_EXTRA_ROOTS` is a hand-written list, so it can silently go
    stale. Derive the truth from the source instead: every third-party package
    imported at module top level (not inside a function) must be registered,
    and everything registered must actually be imported that way."""
    import ast
    import importlib.util
    import sys
    import sysconfig

    from obsidian_wiki import cli
    import obsidian_wiki

    # "Is this the stdlib?" by location rather than by name: `sys.stdlib_module_names`
    # only exists on 3.10+ and the suite still runs on 3.9. The stdlib lives under
    # sysconfig's `stdlib` (with DLLs/ beside it in venvs); frozen and built-in
    # modules have no file at all.
    # A module that is not importable at all is third-party, not stdlib — that is
    # the case for the optional extras on a core-only install.
    stdlib_dir = os.path.normcase(sysconfig.get_paths()["stdlib"])
    # C-extension modules of the stdlib sit in DLLs/ (Windows) or lib-dynload/,
    # which is a sibling of the pure-Python stdlib directory, not inside it.
    stdlib_roots = {
        stdlib_dir,
        os.path.normcase(os.path.join(os.path.dirname(stdlib_dir), "DLLs")),
        os.path.normcase(os.path.join(stdlib_dir, "lib-dynload")),
    }
    # A prefix install — pyenv, the hostedtoolcache Python on a CI runner —
    # keeps site-packages *inside* its stdlib directory, so location alone
    # called every installed extra "stdlib" there and the list looked stale.
    # A module under site-packages is third-party wherever that directory sits.
    site_roots = {
        os.path.normcase(sysconfig.get_paths()[name]) for name in ("purelib", "platlib")
    }

    def is_stdlib(root: str) -> bool:
        if root in sys.builtin_module_names:
            return True
        spec = importlib.util.find_spec(root)
        origin = getattr(spec, "origin", None) if spec is not None else None
        if origin in ("built-in", "frozen"):
            return True
        if not origin:
            return False
        directory = os.path.normcase(os.path.dirname(origin))
        if any(directory == site or directory.startswith(site + os.sep) for site in site_roots):
            return False
        return any(
            directory == candidate or directory.startswith(candidate + os.sep)
            for candidate in stdlib_roots
        )

    top_level_third_party: set[str] = set()
    for source_path in Path(obsidian_wiki.__file__).parent.glob("*.py"):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        for node in tree.body:
            targets: list[str] = []
            if isinstance(node, ast.Import):
                targets = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                targets = [node.module]
            for target in targets:
                root = target.split(".", 1)[0]
                if root == "obsidian_wiki" or is_stdlib(root):
                    continue
                top_level_third_party.add(root)

    assert top_level_third_party == set(cli._OPTIONAL_EXTRA_ROOTS), (
        "top-level third-party imports and _OPTIONAL_EXTRA_ROOTS disagree: "
        f"unregistered={sorted(top_level_third_party - set(cli._OPTIONAL_EXTRA_ROOTS))} "
        f"stale={sorted(set(cli._OPTIONAL_EXTRA_ROOTS) - top_level_third_party)}"
    )


def test_doctor_reports_installed_skills_that_differ_from_the_package(tmp_path: Path) -> None:
    """`agent-installs` counts directories; an install can be "fully
    provisioned" while its SKILL.md files are a release behind the code."""
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    stale = home / ".claude" / "skills" / list_skills()[0] / "SKILL.md"
    stale.write_text("# an older release of this skill\n", encoding="utf-8")

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 0, proc.stderr
    check = next(c for c in json.loads(proc.stdout)["checks"] if c["name"] == "skill-content")
    assert check["status"] == "warn"
    assert "differ from this package" in check["detail"]
    assert "SKILL.md" in check["detail"]
    assert "setup" in check["hint"]


def test_doctor_skill_content_passes_when_copies_match(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 0, proc.stderr
    check = next(c for c in json.loads(proc.stdout)["checks"] if c["name"] == "skill-content")
    assert check["status"] == "pass"


def test_doctor_warns_without_agent_installs_but_exits_zero(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "warn"
    assert any(check["name"] == "agent-installs" and check["status"] == "warn" for check in data["checks"])


def test_doctor_fails_on_invalid_manifest(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault, manifest="{not json")
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["status"] == "fail"
    assert any(check["name"] == "manifest-json" and check["status"] == "fail" for check in data["checks"])


def test_doctor_strict_turns_warnings_into_nonzero_exit(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault, version="0.0.0")

    proc = _run(home, "doctor", "--json", "--strict")

    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert any(check["name"] == "setup-version" and check["status"] == "warn" for check in data["checks"])


def test_doctor_explains_a_package_built_without_its_tags(tmp_path: Path, monkeypatch) -> None:
    """The maintainer's machine: setup recorded 2026.12.6.dev195+g6aff4c0ab and
    the package metadata says 0.1.dev679+g6aff4c0ab — one commit under two
    labels. "Run setup" would only relabel the package; the cure is a build
    that can see the tags, so this is `info`, not a warning."""
    from obsidian_wiki import cli

    home, vault = tmp_path / "home", tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault, version="2026.12.6.dev195+g6aff4c0ab")
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", home / ".obsidian-wiki")
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", home / ".obsidian-wiki" / "config")
    monkeypatch.setattr(cli, "_version", lambda: "0.1.dev679+g6aff4c0ab")

    check = next(c for c in cli.run_doctor()["checks"] if c["name"] == "setup-version")

    assert check["status"] == "info"
    assert "built without its tags" in check["detail"] and "git fetch --tags" in check["hint"]

    monkeypatch.setattr(cli, "_version", lambda: "2026.12.6.dev7+g0000000")
    check = next(c for c in cli.run_doctor()["checks"] if c["name"] == "setup-version")
    assert check["status"] == "warn", "a different commit is still a stale setup"


def test_same_commit_tolerates_an_abbreviated_hash_and_rejects_others() -> None:
    from obsidian_wiki.cli import _same_commit

    assert _same_commit("2026.12.6.dev195+g6aff4c0ab", "0.1.dev679+g6aff4c0ab")
    assert _same_commit("2026.12.6.dev195+g6aff4c0abcdef1", "0.1.dev679+g6aff4c0ab")
    assert not _same_commit("2026.12.6.dev195+g6aff4c0ab", "0.1.dev679+g6aff4c0ac")
    assert not _same_commit("2026.12.6", "0.1.dev679+g6aff4c0ab"), "a release has no hash to compare"
    assert not _same_commit("2026.12.6.dev195+g6aff4c0ab", "0.1.dev679+g6aff4c0ab.d20261225"), "a dirty build is not the commit's code"
    assert not _same_commit("0.0.0", "0.0.0")


def test_doctor_without_project_has_no_code_understanding_checks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert not any(check["name"].startswith("code-understanding") for check in data["checks"])


def test_doctor_project_shows_builtin_checks(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(tmp_path, {"src/foo.py": "def foo():\n    return 1\n"}, git=False)

    proc = _run(home, "doctor", "--json", "--project", str(project))

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    names = {check["name"] for check in data["checks"]}
    assert "code-understanding.builtin" in names
    assert "code-understanding.rg" in names
    assert data["status"] != "fail"


def test_doctor_project_auto_missing_codegraph_is_info_not_fail(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(tmp_path, {"src/foo.py": "def foo():\n    return 1\n"}, git=False)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(home, {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": ""}, "doctor", "--json", "--project", str(project))

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] != "fail"
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph")
    assert check["status"] == "info"


def test_doctor_project_explicit_codegraph_broken_fails(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(tmp_path, {"src/foo.py": "def foo():\n    return 1\n"}, git=False)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_BACKEND": "codegraph", "CODE_UNDERSTANDING_CODEGRAPH_BIN": ""},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 1
    data = json.loads(proc.stdout)
    assert data["status"] == "fail"
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph")
    assert check["status"] == "fail"


def test_doctor_project_codegraph_enhanced_checks_pass(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": ".codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    build_index_state(project)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    statuses = {check["name"]: check["status"] for check in data["checks"]}
    assert statuses["code-understanding.codegraph"] == "pass"
    assert statuses["code-understanding.codegraph-index"] == "pass"
    assert statuses["code-understanding.codegraph-fresh"] == "pass"


def test_doctor_project_index_stale_warns(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": ".codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    build_index_state(project, fresh=False)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph-fresh")
    assert check["status"] == "warn"
    assert check["hint"] == "re-run: obsidian-wiki code-understand --project <project>"


def test_doctor_strict_passes_when_optional_codegraph_missing(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {
            "AGENTS.md": "# project\n",
            ".cursor/rules/obsidian-wiki.mdc": "# r\n",
            ".windsurf/rules/obsidian-wiki.md": "# r\n",
            ".kiro/steering/obsidian-wiki.md": "# r\n",
            ".agent/rules/obsidian-wiki.md": "# r\n",
            ".agent/workflows/obsidian-wiki.md": "# r\n",
            ".github/copilot-instructions.md": "# r\n",
            "CLAUDE.md": "# a\n",
            "GEMINI.md": "# a\n",
            ".hermes.md": "# a\n",
            "src/foo.py": "def foo():\n    return 1\n",
        },
        git=False,
    )
    rg_bin = tmp_path / "rg-bin"
    rg_bin.mkdir()
    if os.name == "nt":  # which() only finds PATHEXT executables there
        (rg_bin / "rg.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
    else:
        rg_script = rg_bin / "rg"
        rg_script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        rg_script.chmod(0o755)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": f"{rg_bin}{os.pathsep}{no_bin}", "CODE_UNDERSTANDING_BACKEND": "", "CODE_UNDERSTANDING_CODEGRAPH_BIN": ""},
        "doctor",
        "--json",
        "--strict",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    assert data["status"] == "pass"


def test_doctor_project_codegraph_gitignore_warns_without_gitignore(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(tmp_path, {"src/foo.py": "def foo():\n    return 1\n"}, git=False)
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    build_index_state(project)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph-gitignore")
    assert check["status"] == "warn"
    assert check["detail"] == ".codegraph/ is not ignored"
    assert check["hint"] == "add .codegraph/ to .gitignore"


def test_doctor_project_codegraph_gitignore_ignores_comments(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": "# .codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    build_index_state(project)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph-gitignore")
    assert check["status"] == "warn"


def test_doctor_project_codegraph_gitignore_passes_when_ignored(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": ".codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    build_index_state(project)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph-gitignore")
    assert check["status"] == "pass"
    assert check["detail"] == ".codegraph/ is ignored"
    assert check["hint"] == ""


def test_doctor_ignores_codegraph_bin_from_project_env(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": ".codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    (project / ".env").write_text(
        f'CODE_UNDERSTANDING_CODEGRAPH_BIN="{codegraph_bin}"\n', encoding="utf-8"
    )
    build_index_state(project)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_BACKEND": "", "CODE_UNDERSTANDING_CODEGRAPH_BIN": ""},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph")
    assert check["status"] == "info"  # repo .env may not pick the binary (GHSA-334c-x34r-49fv)


def test_doctor_project_codegraph_not_initialized_hints_run_command(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    project = make_project(
        tmp_path,
        {"src/foo.py": "def foo():\n    return 1\n", ".gitignore": ".codegraph/\n"},
        git=False,
    )
    codegraph_bin = make_fake_codegraph_bin(tmp_path)
    no_bin = tmp_path / "no-bin"
    no_bin.mkdir()

    proc = _run_env(
        home,
        {"PATH": str(no_bin), "CODE_UNDERSTANDING_CODEGRAPH_BIN": str(codegraph_bin)},
        "doctor",
        "--json",
        "--project",
        str(project),
    )

    assert proc.returncode == 0
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "code-understanding.codegraph-index")
    assert check["status"] == "warn"
    assert check["hint"] == "run: obsidian-wiki code-understand --project <project>"


def test_doctor_warns_when_the_memory_surface_is_unmigrated(tmp_path: Path) -> None:
    """An upgraded vault silently skips index/hot writes until it is adopted,
    so doctor has to surface it rather than letting sync stay a no-op."""
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault, migrated=False)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "memory-surface")
    assert check["status"] == "warn"
    assert "memory migrate" in check["hint"]


def test_doctor_passes_on_an_adopted_memory_surface(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json")

    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "memory-surface")
    assert check["status"] == "pass"


def test_doctor_reports_unregistered_hooks_as_info_not_warn(tmp_path: Path) -> None:
    """The hooks are optional. A clean install that never asked for them must
    still pass — but the line has to be there, because without it nobody
    learns that session-start memory is not happening."""
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json", "--strict")

    assert proc.returncode == 0, proc.stdout
    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "session-hooks")
    assert check["status"] == "info"
    assert "hooks install" in check["hint"]


def test_doctor_passes_the_hooks_check_once_installed(tmp_path: Path) -> None:
    from obsidian_wiki import hooks as hk

    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    hk.install(home)

    proc = _run(home, "doctor", "--json")

    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "session-hooks")
    assert check["status"] in ("pass", "warn")  # warn only if this box cannot reach the package
    if check["status"] == "warn":
        assert "reach" in check["detail"]


def test_doctor_reports_what_session_start_injects(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run(home, "doctor", "--json", "--strict")

    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "session-context")
    assert check["status"] == "info"
    assert "tokens" in check["detail"]


def test_doctor_counts_session_context_with_the_recap_own_rules(tmp_path: Path) -> None:
    """The estimate said `73/350 words` for a recap that held 454, and put the
    budget at the Claude hook's 350 while the Codex hook serves 500: three
    different yardsticks for one injected block."""
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    from obsidian_wiki import memory as mem

    mem.add_todo(vault, "模型路由故障未恢复，四个会话仍绑定故障后端，需要重启应用与服务器才能恢复")

    proc = _run(home, "doctor", "--json", "--strict")

    data = json.loads(proc.stdout)
    check = next(c for c in data["checks"] if c["name"] == "session-context")
    recap = mem.build_recap(vault)
    expected_words = mem.word_count(recap)
    # Reported against the budget the Codex hook actually uses, not 350.
    assert f"/{mem.DEFAULT_RECAP_MAX_WORDS} words" in check["detail"]
    # The word count is the recap's own, which counts each CJK character.
    reported = int(check["detail"].split("(")[1].split("/")[0])
    assert reported == expected_words
    assert reported > len(recap.split()), "the old str.split() count came back"
    # A CJK character is about a token; chars//4 halved a Chinese vault.
    cjk = sum(1 for char in recap if mem._is_cjk_char(char))
    expected_tokens = cjk + (len(recap) - cjk) // 4
    reported_tokens = int(check["detail"].split("~")[1].split(" ")[0])
    assert reported_tokens == expected_tokens


def test_doctor_warns_when_codex_will_drop_the_mcp_server(tmp_path: Path) -> None:
    """`codex-hooks status` says every hook is trusted and the server answers
    `initialize` in 1.1 s, yet every tool call in the session fails with
    Transport closed. Only a TRACE line explains it: Codex's shared 1 s grace
    for optional servers leaves this one out of the first turn. Doctor is the
    command a person runs when things look right and do not work, so the
    diagnosis has to be there."""
    home = tmp_path / "home"
    codex_home = tmp_path / "codex"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)
    codex_home.mkdir()
    (codex_home / "config.toml").write_text(
        '[mcp_servers.wiki-memory]\ncommand = "python"\nargs = ["-m", "obsidian_wiki.cli", "mcp"]\n'
        "startup_timeout_sec = 30\n",
        encoding="utf-8",
    )

    proc = _run_env(home, {"CODEX_HOME": str(codex_home)}, "doctor", "--json", "--strict")

    assert proc.returncode == 1, proc.stdout  # the warning is what --strict is for
    check = next(c for c in json.loads(proc.stdout)["checks"] if c["name"] == "codex-mcp-grace")
    assert check["status"] == "warn"
    assert "Transport closed" in check["detail"]
    assert "mcp_optional_startup_grace_ms = 0" in check["hint"]

    # One line fixes it, and doctor has to say so rather than keep warning.
    (codex_home / "config.toml").write_text(
        "mcp_optional_startup_grace_ms = 0\n" + (codex_home / "config.toml").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    proc = _run_env(home, {"CODEX_HOME": str(codex_home)}, "doctor", "--json", "--strict")
    check = next(c for c in json.loads(proc.stdout)["checks"] if c["name"] == "codex-mcp-grace")
    assert check["status"] == "pass"


def test_doctor_does_not_nag_about_mcp_grace_without_a_codex_config(tmp_path: Path) -> None:
    """A clean install has no Codex config. The check must be `info`, or every
    `doctor --strict` on such a machine would fail for a server it never set up."""
    home = tmp_path / "home"
    vault = tmp_path / "vault"
    _make_vault(vault)
    _write_config(home, vault)
    _install_all_skills(home)

    proc = _run_env(home, {"CODEX_HOME": str(tmp_path / "no-codex")}, "doctor", "--json", "--strict")

    assert proc.returncode == 0, proc.stdout
    check = next(c for c in json.loads(proc.stdout)["checks"] if c["name"] == "codex-mcp-grace")
    assert check["status"] == "info"
