from collections import namedtuple
import re
import sys
from pathlib import Path

import pytest

from obsidian_wiki import update_check
from obsidian_wiki import cli

ROOT = Path(__file__).resolve().parents[1]
_VersionInfo = namedtuple("_VersionInfo", "major minor micro releaselevel serial")


def _run_as_python_3_9(monkeypatch) -> None:
    # A namedtuple so `sys.version_info < (3, 10)` and `.major` both keep working.
    monkeypatch.setattr(sys, "version_info", _VersionInfo(3, 9, 25, "final", 0))


def test_hint_targets_the_running_install(monkeypatch):
    monkeypatch.setattr(sys, "prefix", "/home/u/.local/pipx/venvs/obsidian-wiki")
    assert cli._server_extra_command().startswith("pipx install --force")
    monkeypatch.setattr(sys, "prefix", "/home/u/.local/share/uv/tools/obsidian-wiki")
    assert cli._server_extra_command().startswith("uv tool install --force")
    monkeypatch.setattr(sys, "prefix", "/some/venv")
    assert cli._server_extra_command().startswith(f"{sys.executable} -m pip install")


def test_on_python_3_9_the_hint_says_why_nothing_installs(monkeypatch):
    """`pip install 'obsidian-wiki[server]'` on 3.9 succeeds and installs nothing:
    every dependency is marked 3.10+. The hint must not just repeat the command."""
    _run_as_python_3_9(monkeypatch)
    monkeypatch.setattr(sys, "prefix", "/home/u/.local/pipx/venvs/obsidian-wiki")
    hint = cli._server_extra_hint()
    assert "Python 3.9" in hint and "3.10 or newer" in hint
    assert hint.endswith(f"pipx install --force '{update_check.install_spec('server')}'")


def test_every_reinstall_command_names_the_fork_not_the_pypi_name(monkeypatch):
    """`obsidian-wiki[server]` on its own is upstream's PyPI project. Printed when
    the server extra is missing, it told every fork install to replace itself with
    upstream — the same hazard update_check was fixed for, at the moment the user
    is trying to get the MCP server running. The requirement must be the PEP 508
    form pipx, pip and uv all accept, and point at this repository."""
    # CI runs the suite from an editable checkout; the git requirement is what a copy
    # in site-packages is told, so pin that case here (the checkout has its own test).
    monkeypatch.setattr(cli, "_checkout_root", lambda: None)
    for prefix in ("/home/u/.local/pipx/venvs/obsidian-wiki",
                   "/home/u/.local/share/uv/tools/obsidian-wiki", "/some/venv"):
        monkeypatch.setattr(sys, "prefix", prefix)
        command = cli._server_extra_command()
        assert f"'{update_check.install_spec('server')}'" in command, command
        assert "git+" in command and update_check.REPO in command, command
    monkeypatch.setattr(sys, "prefix", "/some/venv")
    broken = cli._reinstall_command(force=True)
    assert broken.startswith(f"{sys.executable} -m pip install --force-reinstall 'obsidian-wiki @ git+"), broken


def test_a_checkout_is_reinstalled_in_place_not_replaced_by_a_release(tmp_path, monkeypatch):
    """For an editable install — or a checkout run in place — the hint must keep it
    editable: `pip install 'obsidian-wiki[server] @ git+…'` would uninstall the copy
    being worked in and put a release there instead. pyproject.toml next to the
    package is what tells a checkout from a copy in site-packages."""
    checkout = tmp_path / "repo"
    (checkout / "obsidian_wiki").mkdir(parents=True)
    (checkout / "pyproject.toml").write_text("[project]\nname = 'obsidian-wiki'\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_pkg_dir", lambda: checkout / "obsidian_wiki")
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))

    command = cli._server_extra_command()
    assert command == f"{sys.executable} -m pip install -e '{checkout}[server]'", command
    assert cli._reinstall_command(force=True) == f"{sys.executable} -m pip install --force-reinstall -e '{checkout}'"
    assert cli._checkout_root() == checkout

    site = tmp_path / "site-packages" / "obsidian_wiki"
    site.mkdir(parents=True)
    monkeypatch.setattr(cli, "_pkg_dir", lambda: site)
    assert cli._checkout_root() is None
    assert "git+" in cli._server_extra_command()


def test_every_server_dependency_carries_the_three_ten_marker():
    """server.py imports mcp unconditionally, so a server extra that installs
    fastapi on 3.9 buys a web stack that cannot serve — and starlette 0.49 there
    has advisories no 3.9-compatible release fixes. mcp is marked; all of it must be."""
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    block = re.search(r"^server = \[(.*?)^\]", pyproject, re.MULTILINE | re.DOTALL).group(1)
    specs = [line.strip() for line in block.splitlines() if line.strip().startswith('"')]
    assert len(specs) >= 4, specs
    assert all("python_version >= '3.10'" in spec for spec in specs), specs


@pytest.mark.parametrize("argv", [["mcp", "--vault", "{vault}"], ["ui", "--vault", "{vault}"], ["serve", "--vault", "{vault}"]])
def test_every_server_door_names_the_python_floor(tmp_path, monkeypatch, capsys, argv):
    """The three doors import server.py; on a missing extra each must say 3.10,
    whichever of mcp or fastapi the interpreter lacks first."""
    _run_as_python_3_9(monkeypatch)
    monkeypatch.setenv("OBSIDIAN_VAULT_PATH", str(tmp_path))
    # `None` in sys.modules is how an import halts — and the package attribute has
    # to go too, or `from obsidian_wiki import server` falls back to it where an
    # earlier test already imported the module (the [server] jobs) and `serve` starts.
    monkeypatch.setitem(sys.modules, "obsidian_wiki.server", None)
    import obsidian_wiki

    monkeypatch.delattr(obsidian_wiki, "server", raising=False)
    assert cli.main([part.format(vault=tmp_path) for part in argv]) == 1
    err = capsys.readouterr().err
    assert "3.10" in err and "Python 3.9" in err, err
