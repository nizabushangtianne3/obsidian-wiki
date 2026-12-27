"""One resolution order for the vault, whichever command asks.

`@name`, a path, `OBSIDIAN_VAULT_PATH` in the environment, the nearest `.env`,
then the global config. `query` used to read the global config directly (a
project `.env` was silently ignored), and no CLI command looked at the
environment at all while the Python client and the server bound to it — so
`OBSIDIAN_VAULT_PATH=/elsewhere obsidian-wiki memory write` wrote into the
global config's vault and said nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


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
