"""The self-hosting templates and the MCP Registry entry stay consistent with the code."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SERVER_JSON = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
NAME = SERVER_JSON["name"]
IMAGE = "ghcr.io/nizabushangtianne3/obsidian-wiki"


def test_registry_ownership_markers_match_the_server_name():
    # The registry checks the PyPI README and the image label against server.json.
    assert f"<!-- mcp-name: {NAME} -->" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert f'io.modelcontextprotocol.server.name="{NAME}"' in (ROOT / "Dockerfile").read_text(encoding="utf-8")
    # Every translation keeps the same marker; enumerate them so a new one is covered on day one.
    for translation in sorted(ROOT.glob("README_*.md")):
        assert f"<!-- mcp-name: {NAME} -->" in translation.read_text(encoding="utf-8"), translation.name


def test_registry_packages_point_at_what_we_publish():
    packages = {p["registryType"]: p for p in SERVER_JSON["packages"]}
    # No PyPI package: `obsidian-wiki` there is the upstream repository's build, and a
    # registry entry naming it would install upstream's server under this fork's name.
    assert set(packages) == {"oci"}
    assert packages["oci"]["identifier"].startswith(f"{IMAGE}:")
    assert packages["oci"]["packageArguments"] == [
        {"type": "positional", "value": "obsidian-wiki"},
        {"type": "positional", "value": "mcp"},
    ]
    assert SERVER_JSON["remotes"][0]["url"].endswith("/mcp/")


def test_registry_entry_is_this_repository_s():
    """server.json names the namespace this repository's owner controls, and the
    registry workflow publishes this repository's image. As inherited from upstream
    it named `io.github.Ar9av/*` — unverifiable by this account — and, worse, the
    workflow waited for this repository's image but stamped the OCI identifier back
    to upstream's, so a publish would have listed upstream's server."""
    from obsidian_wiki import update_check

    assert NAME == f"io.github.{update_check.REPO}"
    assert SERVER_JSON["repository"]["url"] == update_check.FORK_URL
    assert SERVER_JSON["websiteUrl"].startswith(f"{update_check.FORK_URL}/")
    workflow = (ROOT / ".github" / "workflows" / "mcp-registry.yml").read_text(encoding="utf-8")
    assert "ar9av" not in workflow.lower() and "pypi.org" not in workflow
    assert 'ghcr.io/${GITHUB_REPOSITORY,,}' in workflow


def test_every_template_runs_the_image_this_repository_publishes():
    """docker.yml pushes to `ghcr.io/${{ github.repository }}` — this repository's own
    namespace. A template still naming upstream's image runs upstream's build, with
    none of this checkout's changes; that is how the fork's compose file behaved."""
    docker_workflow = (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
    assert "images: ghcr.io/${{ github.repository }}" in docker_workflow
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"image: {IMAGE}:${{WIKI_VERSION:-latest}}" in compose
    for relative in ("deploy/fly.toml", "render.yaml"):
        assert f"{IMAGE}:latest" in (ROOT / relative).read_text(encoding="utf-8"), relative
    bump = (ROOT / "scripts" / "bump_version.py").read_text(encoding="utf-8")
    assert f'OCI_IMAGE = "{IMAGE}"' in bump
    deployment = (ROOT / "docs" / "deployment.md").read_text(encoding="utf-8")
    assert "ghcr.io/ar9av/" not in deployment


def test_paas_templates_use_the_image_volume_and_health_check():
    if sys.version_info >= (3, 11):
        import tomllib

        fly = tomllib.loads((ROOT / "deploy" / "fly.toml").read_text(encoding="utf-8"))
        assert fly["build"]["image"].startswith(IMAGE)
        assert fly["mounts"][0]["destination"] == "/vault"
        assert fly["http_service"]["checks"][0]["path"] == "/health"
    railway = json.loads((ROOT / "deploy" / "railway.json").read_text(encoding="utf-8"))
    assert railway["deploy"]["requiredMountPath"] == "/vault"
    assert railway["deploy"]["healthcheckPath"] == "/health"
    render = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "mountPath: /vault" in render and "healthCheckPath: /health" in render
    assert "generateValue: true" in render  # the key is generated, never committed


def test_dockerfile_leaves_port_to_the_platform():
    """PaaS hosts assign PORT; a baked-in WIKI_PORT would override it."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert not re.search(r"^ENV .*WIKI_PORT=", dockerfile, re.M)
    assert "os.environ.get('PORT')" in dockerfile
