"""The release version policy and the files that carry it."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki.versioning import next_version, parse_version

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "current,expected",
    [
        ("1.0.0", "1.0.1"),
        ("1.0.8", "1.0.9"),
        ("1.0.9", "1.1.0"),
        ("1.9.8", "1.9.9"),
        ("1.9.9", "2.0.0"),
        ("9.9.9", "10.0.0"),
    ],
)
def test_next_version_carries_at_nine(current: str, expected: str) -> None:
    assert next_version(current) == expected


def test_parse_version_rejects_non_release_shapes() -> None:
    assert parse_version("1.0.0") == (1, 0, 0)
    with pytest.raises(ValueError):
        parse_version("1.0")
    with pytest.raises(ValueError):
        parse_version("1.0.0.dev1")
    for version in ("1.0.10", "1.10.0", "1.10.1"):  # minor and patch carry at 9
        with pytest.raises(ValueError):
            parse_version(version)


def test_release_versions_agree() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    packages = {package["registryType"]: package for package in server["packages"]}
    source = (ROOT / "obsidian_wiki" / "_version.py").read_text(encoding="utf-8")
    # Read as text, not with tomllib, so Python 3.9 and 3.10 run this too.
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    locked = re.search(r'^name = "obsidian-wiki"\r?\nversion = "([^"]+)"', lock, re.MULTILINE)

    assert plugin["version"] == version
    assert server["version"] == version
    assert "pypi" not in packages  # the PyPI project is upstream's; test_deploy_templates says why
    assert packages["oci"]["identifier"].endswith(f":v{version}")
    assert re.search(rf'^__version__ = "{re.escape(version)}"$', source, re.MULTILINE)
    # `uv lock --check` fails on a lock whose root package is not the static version
    # ("expected to have a static version"): the move off hatch-vcs left it `dynamic`.
    assert locked and locked.group(1) == version


def test_security_policy_names_this_release_line_and_upgrade_path() -> None:
    """SECURITY.md described CalVer tags and `pip install --upgrade obsidian-wiki`
    after the move to static 1.x: the tag scheme was wrong, and the command installs
    upstream's PyPI package over this fork's fixes. The upgrade path it names must
    be the repository update_check points at."""
    from obsidian_wiki import update_check

    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "CalVer" not in security and "vYYYY" not in security
    assert "pip install --upgrade obsidian-wiki" not in security
    assert "1.0.0" in security and "1.0.9" in security  # the start and the carry
    assert f"git+https://github.com/{update_check.REPO}.git" in security


def test_security_policy_known_alerts_name_versions_the_lock_still_carries() -> None:
    """SECURITY.md's "Known and accepted" paragraph names the versions Dependabot
    flags. The day a lock bump replaces one, the paragraph is no longer true —
    this fails until it is corrected, which is the point of writing the debt down."""
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    paragraph = security.split("Known and accepted:", 1)[1]
    named = re.findall(r"`(\w+)` (\d+(?:\.\d+)+)", paragraph)
    assert len(named) >= 2, named
    for package, version in named:
        assert re.search(
            rf'^name = "{package}"\r?\nversion = "{re.escape(version)}"$', lock, re.MULTILINE
        ), (package, version)


def test_contributing_release_steps_name_every_version_source() -> None:
    """contributing.md lists the files `bump_version.py` updates. `uv.lock` was
    added to the script after the list was written and the list stayed at four:
    the doc must name every `ROOT / ...` source the script declares."""
    script = (ROOT / "scripts" / "bump_version.py").read_text(encoding="utf-8")
    doc = (ROOT / "docs" / "contributing.md").read_text(encoding="utf-8")
    section = doc.split("## Releases", 1)[1].split("\n## ", 1)[0]
    sources = re.findall(r'^\w+ = ROOT / (.+)$', script, re.MULTILINE)
    assert len(sources) >= 5, sources
    for source in sources:
        file_name = re.findall(r'"([^"]+)"', source)[-1]
        assert file_name in section, (file_name, source)


def test_bump_script_check_and_dry_run() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)

    checked = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bump_version.py"), "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert checked.returncode == 0, checked.stderr
    assert version in checked.stdout

    dry = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "bump_version.py"), "--dry-run"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.strip() == f"{version} -> {next_version(version)}"


def test_bump_script_refuses_a_version_that_skips_the_carry() -> None:
    """`--version 1.0.10` would put the sources on a version the policy says
    does not exist; `--check` with such a tag must fail the release too."""
    for arguments in (["--version", "1.0.10"], ["--check", "--version", "1.0.10"]):
        argv = [sys.executable, str(ROOT / "scripts" / "bump_version.py"), *arguments]
        result = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True)
        assert result.returncode == 1, result
        assert "1.0.10" in result.stderr and "Traceback" not in result.stderr, result


def test_bump_rewrites_only_the_version_strings(tmp_path, monkeypatch) -> None:
    """A bump touches the version strings and nothing else. The setters used to
    `json.dumps` plugin.json and server.json whole — every compact object
    exploded onto its own lines, 35 changed lines for three version strings —
    and wrote in text mode, which on Windows turned every LF into CRLF
    (`_version.py` ships in the wheel). The five sources are copied into a
    temp tree — pyproject with CRLF, as a Windows checkout can have it —
    bumped there, and compared line by line."""
    spec = importlib.util.spec_from_file_location(
        "_bump_version_under_test", ROOT / "scripts" / "bump_version.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sources = [
        ("pyproject.toml", "PYPROJECT"),
        (".claude-plugin/plugin.json", "PLUGIN"),
        ("server.json", "SERVER"),
        ("obsidian_wiki/_version.py", "VERSION_PY"),
        ("uv.lock", "UV_LOCK"),
    ]
    old = module._pyproject_version()
    new = next_version(old)
    for relative, attribute in sources:
        copy = tmp_path / relative
        copy.parent.mkdir(parents=True, exist_ok=True)
        data = (ROOT / relative).read_bytes()
        if relative == "pyproject.toml":
            data = data.replace(b"\n", b"\r\n")
        copy.write_bytes(data)
        monkeypatch.setattr(module, attribute, copy)
    before = {relative: (tmp_path / relative).read_bytes() for relative, _ in sources}

    assert module.main(["--version", new]) == 0

    for relative, _ in sources:
        after = (tmp_path / relative).read_bytes()
        old_lines = before[relative].splitlines(keepends=True)
        new_lines = after.splitlines(keepends=True)
        assert len(old_lines) == len(new_lines), relative
        changed = [(was, now) for was, now in zip(old_lines, new_lines) if was != now]
        assert len(changed) == (2 if relative == "server.json" else 1), (relative, len(changed))
        for was, now in changed:
            assert now == was.replace(old.encode(), new.encode()), (relative, was, now)
        assert after.count(b"\r\n") == before[relative].count(b"\r\n"), relative
    assert b"\r\n" in (tmp_path / "pyproject.toml").read_bytes()


def test_deployment_pin_matches_the_image_tag_scheme() -> None:
    """`WIKI_VERSION` in docs/deployment.md names an image tag. docker.yml gives
    docker/metadata-action no `tags:` input, so the image tag is the raw git tag
    (`v1.0.0`): GHCR listed `v1.0.0, latest` when the first release went out, and
    the doc had said `1.0.0` — an image that does not exist. If the workflow ever
    switches to a semver pattern, the pin must drop the `v` with it."""
    docker = (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
    pin = re.search(r"WIKI_VERSION=(\S+?)`", (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8"))
    assert pin, "deployment.md must show how to pin an image"
    assert pin.group(1).startswith("v") is not ("type=semver" in docker), pin.group(1)


def test_every_release_has_its_notes_file_and_the_workflow_prepends_it() -> None:
    """`docs/releases/vX.Y.Z.md` is the Release's hand-written part: publish.yml
    passes it to `gh release create --notes-file` next to `--generate-notes`,
    and GitHub puts the file in front of the generated notes. This fork takes
    direct pushes, so the generated notes list no pull requests and are one
    compare link — v1.0.0's Release had to be written by hand through the API
    after the tag ran. The version pyproject declares must already have its
    file: the workflow's tag check requires tag == pyproject, so a tag can only
    reach the Release step with its notes in the tagged commit. And the file
    is only found if the release job checks the directory out, by the exact
    name the job looks up (`${TAG}.md`, a `vX.Y.Z` under the carry-at-9 rule)."""
    workflow = (ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    job = workflow.split("\n  release:", 1)[1].split("\n  publish:", 1)[0]
    assert "sparse-checkout: docs/releases" in job
    assert "TAG: ${{ github.ref_name }}" in job
    assert "--notes-file" in job and "--generate-notes" in job
    assert "docs/releases/${TAG}.md" in job
    section = (ROOT / "docs" / "contributing.md").read_text(encoding="utf-8").split("## Releases", 1)[1]
    assert "docs/releases/vX.Y.Z.md" in section

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE).group(1)
    files = sorted(path.name for path in (ROOT / "docs" / "releases").iterdir())
    assert files, "docs/releases/ holds no notes"
    for name in files:
        assert name.startswith("v") and name.endswith(".md"), name
        parse_version(name[1:-3])
    assert f"v{version}.md" in files, files
