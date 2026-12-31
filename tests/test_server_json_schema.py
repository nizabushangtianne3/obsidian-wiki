"""server.json is what the MCP Registry reads (mcp-registry.yml stamps and publishes it).

Its shape was last changed when the fork dropped the PyPI package and renamed the
server to its own namespace; that edit was valid by luck, not by check. The
official 2025-12-11 schema is vendored so CI validates offline; when server.json's
`$schema` moves, refresh the fixture from the URL it names.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema", reason="dev dependency on Python >= 3.10; the 3.9 CI job has no mcp to bring it in")

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "tests" / "fixtures" / "mcp-server.schema.json").read_text(encoding="utf-8"))


def test_server_json_validates_against_the_official_schema() -> None:
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    assert server["$schema"] == SCHEMA["$id"], "server.json and the vendored schema disagree on the schema version"
    jsonschema.Draft7Validator(SCHEMA).validate(server)  # a failure names the path inside server.json