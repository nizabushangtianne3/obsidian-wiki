"""One resolution order for the vault, whichever command asks.

`@name`, a path, `OBSIDIAN_VAULT_PATH` in the environment, the nearest `.env`,
then the global config — through one lookup, `_locate_vault`. `query` used to
read the global config directly (a project `.env` was silently ignored), and no
CLI command looked at the environment at all while the Python client and the
server bound to it — so `OBSIDIAN_VAULT_PATH=/elsewhere obsidian-wiki memory
write` wrote into the global config's vault and said nothing. `sync`, `doctor`
and `raw expire` each kept a third answer of their own after that.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run(home: Path, *args: str, cwd: Path | None = None, env_vault: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key != "OBSIDIAN_VAULT_PATH"}
    env["HOME"] = str(home)
    env["OBSIDIAN_WIKI_NO_UPDATE_CHECK"] = "1"
    if env_vault is not None:
        env["OBSIDIAN_VAULT_PATH"] = env_vault
    home.mkdir(parents=True, exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True, text=True, env=env, cwd=cwd or home,
    )


def _vault(parent: Path, name: str, word: str) -> Path:
    vault = parent / name
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / f"{word}.md").write_text(
        f"---\ntitle: {word} policy\nsummary: The {word} token policy.\n---\n\n# {word} policy\n\nThe {word} token policy.\n",
        encoding="utf-8",
    )
    return vault


def _setup(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """A global config vault, a project with a nearer `.env` vault, and a third vault."""
    home = tmp_path / "home"
    global_vault = _vault(tmp_path, "global-vault", "globalword")
    local_vault = _vault(tmp_path, "local-vault", "localword")
    env_vault = _vault(tmp_path, "env-vault", "envword")
    config = home / ".obsidian-wiki" / "config"
    config.parent.mkdir(parents=True)
    config.write_text(f'OBSIDIAN_VAULT_PATH="{global_vault}"\n', encoding="utf-8")
    project = home / "project"
    project.mkdir()
    (project / ".env").write_text(f'OBSIDIAN_VAULT_PATH="{local_vault}"\n', encoding="utf-8")
    return home, project, env_vault, local_vault


def _hits(proc: subprocess.CompletedProcess[str]) -> list[str]:
    assert proc.returncode == 0, proc.stderr
    return [candidate["page"] for candidate in json.loads(proc.stdout[proc.stdout.index("{"):])["candidates"]]


def test_the_environment_vault_wins_over_the_project_env_and_the_global_config(tmp_path: Path) -> None:
    home, project, env_vault, _local = _setup(tmp_path)

    status = _run(home, "memory", "status", "--json", cwd=project, env_vault=str(env_vault))
    assert status.returncode == 0, status.stderr
    assert Path(json.loads(status.stdout[status.stdout.index("{"):])["vault"]) == env_vault
    assert _hits(_run(home, "query", "token policy", "--json", cwd=project, env_vault=str(env_vault))) == ["concepts/envword.md"]


def test_an_explicit_path_beats_the_environment(tmp_path: Path) -> None:
    home, project, env_vault, local_vault = _setup(tmp_path)

    assert _hits(_run(home, "query", "token policy", "--json", "--vault", str(local_vault), cwd=project, env_vault=str(env_vault))) == [
        "concepts/localword.md"
    ]


def test_an_empty_environment_value_means_unset(tmp_path: Path) -> None:
    home, project, _env_vault, _local = _setup(tmp_path)

    assert _hits(_run(home, "query", "token policy", "--json", cwd=project, env_vault="")) == ["concepts/localword.md"]


def test_query_follows_the_nearest_project_env_like_every_other_command(tmp_path: Path) -> None:
    home, project, _env_vault, _local = _setup(tmp_path)

    assert _hits(_run(home, "query", "token policy", "--json", cwd=project)) == ["concepts/localword.md"]
    assert _hits(_run(home, "query", "token policy", "--json", cwd=home)) == ["concepts/globalword.md"]


def test_a_named_vault_overrides_the_environment_and_every_file(tmp_path: Path) -> None:
    home, project, env_vault, _local = _setup(tmp_path)
    named = _vault(tmp_path, "named-vault", "namedword")
    (home / ".obsidian-wiki" / "config.work").write_text(f'OBSIDIAN_VAULT_PATH="{named}"\n', encoding="utf-8")

    assert _hits(_run(home, "query", "token policy", "--json", "--vault", "@work", cwd=project, env_vault=str(env_vault))) == [
        "concepts/namedword.md"
    ]
    # context-pack used to treat `@name` as a path and refuse it as not found.
    pack = _run(home, "context-pack", "token policy", "--json", "--vault", "@work", cwd=project, env_vault=str(env_vault))
    assert pack.returncode == 0, pack.stderr
    assert "namedword" in pack.stdout and "envword" not in pack.stdout


def _pin(cli, monkeypatch: pytest.MonkeyPatch, home: Path, project: Path) -> None:
    """Stand in the project with the module-level config constants on this
    file's sandbox: the command functions read those attributes and the
    working directory, not the environment a subprocess would."""
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", home / ".obsidian-wiki")
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", home / ".obsidian-wiki" / "config")
    monkeypatch.setattr(cli, "HOME", home)
    monkeypatch.chdir(project)


def test_sync_and_undo_push_the_project_env_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`sync` and `undo` read the global config alone: a project whose `.env`
    named its own vault had every write land there and every push go to the
    global vault instead."""
    from obsidian_wiki import cli, sync

    home, project, _env_vault, local_vault = _setup(tmp_path)
    _pin(cli, monkeypatch, home, project)
    used: list[Path] = []
    monkeypatch.setattr(sync, "run_sync", lambda path, **_: (used.append(path), (0, "ok"))[1])
    monkeypatch.setattr(sync, "run_undo", lambda path, **_: (used.append(path), (0, "ok"))[1])

    assert cli.cmd_sync(argparse.Namespace(vault=None)) == 0
    assert cli.cmd_undo(argparse.Namespace(vault=None, pending=False)) == 0
    assert used == [Path(local_vault), Path(local_vault)]


def test_a_named_vault_is_read_where_a_path_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """`sync-setup` and `undo` took a path only; `@work` was looked up as a
    directory literally named `@work`."""
    from obsidian_wiki import cli

    home, project, _env_vault, _local = _setup(tmp_path)
    _pin(cli, monkeypatch, home, project)
    named = _vault(tmp_path, "named-vault", "namedword")
    (cli.GLOBAL_CONFIG_DIR / "config.work").write_text(f'OBSIDIAN_VAULT_PATH="{named}"\n', encoding="utf-8")

    assert Path(cli.resolve_vault_path("@work")) == named
    assert cli.resolve_vault_path("@bad name!") == ""
    assert "named vault" in capsys.readouterr().err


def test_an_empty_project_env_stops_sync_instead_of_the_global_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A project that says "no vault here" must not have its pushes go to the
    global one, and the error names the file that stopped the lookup."""
    from obsidian_wiki import cli

    home, project, _env_vault, _local = _setup(tmp_path)
    _pin(cli, monkeypatch, home, project)
    (project / ".env").write_text("OBSIDIAN_VAULT_PATH=\n", encoding="utf-8")

    assert cli.resolve_vault_path(None) == ""
    error = capsys.readouterr().err
    assert str((project / ".env").resolve()) in error and "blocks the global config" in error


def test_setup_inside_a_project_keeps_the_global_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`setup` writes the global default. Run from a project with its own
    `.env`, adopting that vault would make it every later command's default."""
    from obsidian_wiki import cli, hooks

    home, project, _env_vault, local_vault = _setup(tmp_path)
    _pin(cli, monkeypatch, home, project)
    monkeypatch.setenv("OBSIDIAN_AGENT_RULES", "off")

    def untouched(*_args, **_kwargs):
        pytest.fail("vault-only setup touched an agent or sync")

    for name in ("install_global_skills", "install_project", "_maybe_configure_sync"):
        monkeypatch.setattr(cli, name, untouched)
    monkeypatch.setattr(hooks, "install", untouched)

    assert cli.main(["setup", "--vault-only"]) == 0
    written = cli.GLOBAL_CONFIG.read_text(encoding="utf-8")
    assert f'OBSIDIAN_VAULT_PATH="{tmp_path / "global-vault"}"' in written
    assert str(local_vault) not in written


def test_doctor_reports_the_vault_the_working_directory_resolves_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`doctor` read the global config alone, so it passed a project setup
    whose writes went to the vault in its `.env`, and `--vault @work` was
    looked up as a directory named `@work`."""
    from obsidian_wiki import cli

    home, project, _env_vault, local_vault = _setup(tmp_path)
    _pin(cli, monkeypatch, home, project)
    named = _vault(tmp_path, "named-vault", "namedword")
    (cli.GLOBAL_CONFIG_DIR / "config.work").write_text(f'OBSIDIAN_VAULT_PATH="{named}"\n', encoding="utf-8")

    def vault_config(**kwargs) -> str:
        check = next(c for c in cli.run_doctor(**kwargs)["checks"] if c["name"] == "vault-config")
        return f"{check['status']} {check['detail']}"

    assert vault_config().startswith(f"pass {local_vault.resolve()}  (from ")
    assert vault_config(vault_override="@work").startswith(f"pass {named.resolve()}  (from ")
    assert vault_config(vault_override="@nobody").startswith("fail ")
    (project / ".env").write_text("OBSIDIAN_VAULT_PATH=\n", encoding="utf-8")
    assert vault_config() == f"fail OBSIDIAN_VAULT_PATH is empty in {(project / '.env').resolve()}"


def _expired_note(vault: Path, name: str) -> None:
    (vault / "_raw").mkdir(exist_ok=True)
    (vault / "_raw" / f"{name}.md").write_text(
        f"---\ntitle: {name}\nexpires: 2020-01-01\n---\n\nA draft nobody promoted.\n", encoding="utf-8",
    )


def _expired(proc: subprocess.CompletedProcess[str]) -> list[str]:
    assert proc.returncode == 0, proc.stderr
    return [note["path"] for note in json.loads(proc.stdout)["expired"]]


def test_raw_expire_reads_a_named_vault_and_the_project_env(tmp_path: Path) -> None:
    """`raw expire` resolved on its own — the global config only — although
    its help text already promised the CWD `.env`."""
    home, project, _env_vault, local_vault = _setup(tmp_path)
    named = _vault(tmp_path, "named-vault", "namedword")
    (home / ".obsidian-wiki" / "config.work").write_text(f'OBSIDIAN_VAULT_PATH="{named}"\n', encoding="utf-8")
    _expired_note(named, "named-expired")
    _expired_note(local_vault, "local-expired")

    assert _expired(_run(home, "raw-expire", "--json", "--vault", "@work")) == ["_raw/named-expired.md"]
    assert _expired(_run(home, "raw-expire", "--json", cwd=project)) == ["_raw/local-expired.md"]
    assert _expired(_run(home, "raw-expire", "--json")) == []


def test_mcp_and_ui_refuse_a_vault_that_is_not_there(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """A mistyped `--vault` started a server over nothing: exit 0, then a
    not-found on every tool call. `serve` refused; these two did not."""
    from obsidian_wiki import cli

    home, _project, _env_vault, _local = _setup(tmp_path)
    _pin(cli, monkeypatch, home, home)
    monkeypatch.setenv("OBSIDIAN_WIKI_NO_UPDATE_CHECK", "1")

    for command in ("mcp", "ui"):
        assert cli.main([command, "--vault", str(tmp_path / "nope")]) == 1
        assert "vault not found" in capsys.readouterr().err
