"""The in-process config constants must never point at the user's real config.

`tests/conftest.py::_pin_global_config_constants`, installed as an autouse fixture, is what makes that
true. It is an autouse fixture, so nothing fails loudly when somebody deletes
it — the suite stays green and the developer's `~/.config/obsidian-wiki/config`
gets rewritten by the next in-process `write_config()` call, which is how the
bug shipped twice on 2026-12-20.

This file is the tripwire. The first test reproduces the leak condition on
purpose — `cli` already imported with its constants bound to the real home,
which is what a top-level `import obsidian_wiki.cli` in any test module
produces at collection time — and then checks that the fixture body pulls them
back into the sandbox. Deleting the pin turns it red.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _real_home() -> Path:
    """The home of the user running pytest, independent of the sandbox.

    The conftest fixture repoints `HOME` (and, for subprocesses on Windows,
    `USERPROFILE`), so `Path.home()` reports the sandbox too. On Windows the
    real profile is still in `HOMEDRIVE`/`HOMEPATH`, which the fixture does not
    touch; elsewhere a subprocess started with `HOME` removed resolves it.
    """
    if os.name == "nt":
        drive = os.environ.get("HOMEDRIVE", "")
        rest = os.environ.get("HOMEPATH", "")
        if drive or rest:
            return Path(drive + rest)
    env = {k: v for k, v in os.environ.items() if k not in {"HOME", "USERPROFILE"}}
    home = subprocess.run(
        [sys.executable, "-c", "from pathlib import Path; print(Path.home())"],
        capture_output=True, text=True, env=env, check=True,
    ).stdout.strip()
    return Path(home)


def test_fixture_pulls_collection_time_constants_back_into_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reproduce "cli imported at collection" and run the fixture body on it."""
    import conftest
    from obsidian_wiki import cli

    real_home = _real_home().resolve()
    leaked = real_home / ".config" / "obsidian-wiki"
    monkeypatch.setattr(cli, "GLOBAL_CONFIG_DIR", leaked)
    monkeypatch.setattr(cli, "GLOBAL_CONFIG", leaked / "config")
    monkeypatch.setattr(cli, "HOME", real_home)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    conftest._pin_global_config_constants(monkeypatch)

    expected_dir = (tmp_path / "xdg" / "obsidian-wiki").resolve()
    assert Path(cli.GLOBAL_CONFIG_DIR).resolve() == expected_dir
    assert Path(cli.GLOBAL_CONFIG).resolve() == expected_dir / "config"
    assert Path(cli.HOME).resolve() == (tmp_path / "home").resolve()
    for config in _real_config_candidates(real_home):
        assert Path(cli.GLOBAL_CONFIG).resolve() != config.resolve()


def test_write_config_lands_where_the_constant_points(tmp_path: Path) -> None:
    """End to end: the file `write_config` creates is the one the constant names."""
    from obsidian_wiki import cli

    sandbox = tmp_path / "sandbox-config"
    sandbox.mkdir()
    config = sandbox / "config"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cli, "GLOBAL_CONFIG_DIR", sandbox)
        mp.setattr(cli, "GLOBAL_CONFIG", config)
        cli.write_config(str(tmp_path / "vault"), quiet=True)

    assert config.is_file(), "write_config did not write to cli.GLOBAL_CONFIG"
    assert str(tmp_path / "vault") in config.read_text(encoding="utf-8")


def _real_config_candidates(real_home: Path) -> list[Path]:
    r"""Every location the real global config could live in.

    "Under the real home" is the wrong predicate on Windows: pytest's tmp root
    is `%LOCALAPPDATA%\Temp`, which *is* under the home. What matters is that
    the constant is not the user's config file, wherever that file lives.
    """
    return [
        real_home / ".config" / "obsidian-wiki" / "config",
        real_home / ".obsidian-wiki" / "config",
    ]


def test_every_test_sees_a_sandboxed_config() -> None:
    """Inside an ordinary test the constants point at the sandbox, not the user."""
    from obsidian_wiki import cli

    real_home = _real_home().resolve()
    for config in _real_config_candidates(real_home):
        assert Path(cli.GLOBAL_CONFIG).resolve() != config.resolve(), (
            f"cli.GLOBAL_CONFIG is the user's real config {config}; "
            "an in-process write_config() would rewrite it"
        )
    assert Path(os.environ["XDG_CONFIG_HOME"], "obsidian-wiki").resolve() == Path(cli.GLOBAL_CONFIG_DIR).resolve()
    assert Path(cli.HOME).resolve() == Path(os.environ["HOME"]).resolve()


def test_a_collection_time_import_cannot_leak_setup_into_the_real_home(tmp_path: Path) -> None:
    """End to end, in a subprocess with a fake "real" home.

    This is the bug as it shipped: a test module imports `obsidian_wiki.cli` at
    collection time, so `GLOBAL_CONFIG` is bound before any fixture runs, and
    an in-process `cli.main(["setup", ...])` writes the developer's config.
    The fake `USERPROFILE` stands in for the real home so the probe cannot
    touch it even if the pin is missing.
    """
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    # The probe must live under tests/ so pytest loads this repo's conftest.py —
    # that is where the pin is installed. A file in tmp_path runs without it.
    probe = REPO_ROOT / "tests" / "test_zz_collection_leak_probe.py"
    probe.write_text(
        "import obsidian_wiki.cli as cli\n"
        "def test_setup(tmp_path):\n"
        "    (tmp_path / 'vault').mkdir()\n"
        "    assert cli.main(['setup', '--vault', str(tmp_path / 'vault')]) == 0\n",
        encoding="utf-8",
    )
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "USERPROFILE": str(fake_home), "HOME": str(fake_home)}
    env.pop("XDG_CONFIG_HOME", None)
    env.pop("OBSIDIAN_VAULT_PATH", None)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(probe), "-q", "-p", "no:cacheprovider", "--rootdir", str(REPO_ROOT)],
        capture_output=True, text=True, env=env,
    )
    probe.unlink(missing_ok=True)
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    assert not (fake_home / ".config" / "obsidian-wiki" / "config").exists(), (
        "setup wrote the global config under the user's home: the conftest pin is missing"
    )
