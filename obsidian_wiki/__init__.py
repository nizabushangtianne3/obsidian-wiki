"""obsidian-wiki: a markdown vault your agents can use as memory.

Three faces onto the same vault:

* the agent skills under ``skills/`` (the original product, bundled as data)
* the ``obsidian-wiki`` CLI — see ``cli.py``
* :class:`~obsidian_wiki.client.Memory`, for using a vault from Python::

      from obsidian_wiki import Memory

      memory = Memory("~/brain", user_id="alice")
      memory.remember("stack", "Python, FastAPI", confidence=0.9)
      memory.add("Postgres was chosen over MySQL for partial indexes.")
      memory.search("database choice")
      memory.recap()
"""

def _installed_version() -> str:
    """Resolve the installed version on first access, not on import.

    `importlib.metadata` costs ~87 ms cold (it drags in `email.message` and
    `zipfile`), and `import obsidian_wiki` sits on the path of every core
    module — `page_writer`, `memory`, `clock` — none of which ever prints a
    version. Paying it there made the core-only `memory write` fallback, the
    door that exists for when the MCP server is gone, slower for no reason.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("obsidian-wiki")
    except PackageNotFoundError:  # running from a source tree without an install
        from obsidian_wiki._version import __version__ as source_version

        return f"{source_version}+dev"


def __getattr__(name: str):
    # Resolved lazily so importing `obsidian_wiki` stays cheap: the client is
    # only needed by CLI/UI entry points, and the version only by code that
    # prints it or compares against the setup record.
    if name == "__version__":
        value = _installed_version()
        globals()["__version__"] = value  # cache: the second access is free
        return value
    if name in ("Memory", "MemoryError_", "resolve_vault"):
        from obsidian_wiki import client

        return getattr(client, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["__version__", "Memory", "MemoryError_", "resolve_vault"]
