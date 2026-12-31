"""Install and run the Codex session hooks without another runtime.

Codex reads ``~/.codex/hooks.json`` and sends a JSON payload on stdin. These
handlers reuse the local Python memory APIs: no Node shim, model, API key, or
background service is needed. ``setup --hooks-agent codex`` opts into Codex;
the existing Claude installer remains unchanged for backwards compatibility.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import timeit
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from obsidian_wiki._proc import no_window_flags, reexec

MARKER = "obsidian-wiki"
# The plugin layout's identity in Codex's own hook listing (`pluginId`). Kept
# as a literal: `codex_plugin` imports this module, so it cannot be imported back.
PLUGIN_ID = "obsidian-wiki@obsidian-wiki"
CODEX_HOME_ENV = "CODEX_HOME"
EVENTS = ("SessionStart", "UserPromptSubmit", "Stop")
CAPTURE = "capture"
SYNC = "sync"
STOP_HOOKS = (CAPTURE, SYNC)
EVENT_KEYS = {"SessionStart": "session_start", "UserPromptSubmit": "user_prompt_submit", "Stop": "stop"}
RUNTIME_TIMEOUT = 15
SYNC_RUNNING_STALE_AFTER = 900
HEALTH_SCHEMA = 2
HEALTH_FILENAME = "obsidian-wiki-hook-health.json"
HEALTH_PENDING = "obsidian-wiki-hook-health.pending"
#: How long one health update waits for the lock before it parks its record.
HEALTH_LOCK_TIMEOUT = 2.0
LEGACY_SCRIPTS = {
    ("SessionStart", ""): "codex-session-recap.mjs",
    ("UserPromptSubmit", ""): "codex-prompt-recall.mjs",
    ("Stop", CAPTURE): "codex-stop-capture.mjs",
    ("Stop", SYNC): "codex-stop-sync.mjs",
}
# A `SKIP` the agent writes to honour CAPTURE_REASON's "if there is nothing to
# save, end with `SKIP: <reason>`". It must be its own line and carry a colon:
# `SKIP_DIRS must not trigger skip` is prose, not a declaration. The reason is
# free text — an earlier version required it to open with 本次/knowledge/沉淀/
# capture, so `SKIP: 本轮无沉淀价值` and the template's own `SKIP: <原因>`
# were both ignored and the hook blocked again on a turn that had nothing.
SKIP_RE = re.compile(
    r"(?:^|\n)[ \t>]*(?:[-*][ \t]+)?(?:SKIP[ \t]*[:：][^\n]*|SKIP[ \t]*|跳过\s*[:：][^\n]*)[ \t]*(?=\n|$)",
    re.IGNORECASE,
)
PROMPT_PREFIX = (
    "本地知识库可能相关的页面（线索，不能替代主动检索）：\n"
)
NO_HIT_HINT = (
    "本地知识库自动召回未命中。必须先用 wiki-memory memory_search 或 "
    "`obsidian-wiki query` 主动检索，再用 memory_read 阅读全部 should_read 页面；"
    "回复开头说明「已检索知识库：命中/未命中 + 用到的页面」。"
)
EVIDENCE_RULE = (
    "必须主动调用 wiki-memory memory_search（或 obsidian-wiki query）复核，"
    "并用 memory_read 阅读全部 should_read 页面；回复开头说明检索是否命中及所用页面。"
)
# `additionalContextLimit` for this hook is 900 characters (see the installer).
# The per-line allowance is derived from that ceiling rather than guessed, so
# adding a fifth candidate or lengthening EVIDENCE_RULE cannot quietly push the
# rule — the instruction that makes the agent search at all — past the limit,
# where the host silently truncates it.
ADDITIONAL_CONTEXT_LIMIT = 900
# The session recap gets a larger allowance: it is the owner's profile, open
# threads and recent activity, read once at the start of a session.
SESSION_CONTEXT_LIMIT = 3000
RECAP_CHAR_LIMIT = SESSION_CONTEXT_LIMIT
# The Stop hook's block reason is not injected context, it is a message shown
# to the model and the user. It only has to remind the agent what is open, so it
# gets far less room than the session recap: the instruction must stay the
# loudest thing in it.
CAPTURE_RECAP_LIMIT = 1000
_RECALL_MAX_LINES = 4

CAPTURE_REASON = (
    "结束前必须按 wiki-capture 规则检查并保存有效结论、决策和可复用经验。"
    "不要保存寒暄或临时调试过程，也不要重复写入已有知识。"
    "若本轮确实没有沉淀价值，最终回复末尾单独写 `SKIP: <原因>`。"
    "完成保存或明确 SKIP 后再结束。"
)


@dataclass(frozen=True)
class HookStatus:
    event: str
    name: str
    registered: bool
    enabled: bool
    trust_status: str
    current_hash: str = ""
    key: str = ""
    runtime_error: str = ""
    outcome: str = "unknown"
    outcome_error: str = ""
    outcome_at: str = ""
    outcome_source: str = ""
    outcome_sources: dict = field(default_factory=dict)
    # The processes above the hook that wrote the last outcome: which Codex
    # ran it, for `status` to say — a probe's record and the desktop's look
    # the same without it.
    outcome_pids: list = field(default_factory=list)


def _health_path(home: Optional[Path] = None) -> Path:
    return codex_home(home) / HEALTH_FILENAME


def _safe_error(exc: BaseException) -> str:
    text = re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}").strip()
    return text[:240]


def _parent_pid(pid: int) -> int:
    """The parent of ``pid`` as the OS reports it; 0 when it will not say."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class BasicInformation(ctypes.Structure):
            _fields_ = [("ExitStatus", ctypes.c_long), ("PebBaseAddress", ctypes.c_void_p),
                        ("AffinityMask", ctypes.c_void_p), ("BasePriority", ctypes.c_long),
                        ("UniqueProcessId", ctypes.c_void_p), ("InheritedFromUniqueProcessId", ctypes.c_void_p)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtQueryInformationProcess.argtypes = (wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
                                                    wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
        ntdll.NtQueryInformationProcess.restype = wintypes.ULONG
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return 0
        try:
            info = BasicInformation()
            status = ntdll.NtQueryInformationProcess(handle, 0, ctypes.byref(info), ctypes.sizeof(info), None)
            return int(info.InheritedFromUniqueProcessId or 0) if status == 0 else 0
        finally:
            kernel32.CloseHandle(handle)
    try:  # Linux: /proc/<pid>/stat, the field after the state is the parent
        return int(Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        pass
    if pid == os.getpid():
        return os.getppid()  # macOS and anywhere without /proc: Python asked the OS for this one
    try:  # the ones above: `ps` knows a parent wherever it exists
        output = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                                timeout=2, check=False, creationflags=no_window_flags()).stdout
        return int(output.strip() or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def _process_ancestors(limit: int = 4) -> list[int]:
    """The processes above this one, nearest first: a hook names the Codex that ran it.

    `codex-plugin status` reads "the open Codex ran a plugin hook after the
    newer entry appeared" from this — the fact that its client re-read the
    trust. A record without such an ancestor proves nothing: a `codex exec`
    probe under the real CODEX_HOME writes the same health file.
    """
    ancestors: list[int] = []
    pid = os.getpid()
    for _ in range(limit):
        parent = _parent_pid(pid)
        if not parent or parent == pid:
            break
        ancestors.append(parent)
        pid = parent
    return ancestors


def _safe_ancestors() -> list[int]:
    """`_process_ancestors()` that cannot take the record down with it.

    The ancestry is a diagnostic — which Codex ran this hook — and a hook
    record lost to a diagnostic is the wrong trade. Measured on the macOS CI:
    there the `ps` fallback runs, it met a test's stubbed `subprocess.Popen`,
    and the exception fell through `_record_outcome`'s last `except`, so the
    `Stop:sync` record was never written.
    """
    try:
        return _process_ancestors()
    except Exception:
        return []


def outcomes_after(moment: datetime, home: Optional[Path] = None) -> list[dict]:
    """Health records written at or after ``moment``, oldest first.

    Each is ``handler`` (``event:name``), ``outcome``, ``at``, ``ancestors``
    and ``plugin`` (whether the plugin's own hook wrote it).
    """
    try:
        data = json.loads(_health_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data, dict):
        return []
    if isinstance(data.get("vaults"), dict):
        records = list(data["vaults"].values())
    else:
        records = [data.get("vault")]
    found = []
    for record in records:
        handlers = record.get("handlers") if isinstance(record, dict) else None
        for key, entry in (handlers or {}).items() if isinstance(handlers, dict) else []:
            if not isinstance(entry, dict):
                continue
            try:
                at = datetime.fromisoformat(str(entry.get("at") or "").replace("Z", "+00:00"))
            except ValueError:
                continue
            if at < moment:
                continue
            found.append({
                "handler": str(key), "outcome": str(entry.get("outcome") or ""), "at": at,
                "ancestors": [int(pid) for pid in (entry.get("ancestors") or []) if str(pid).isdigit()],
                "plugin": bool(entry.get("plugin")),
            })
    found.sort(key=lambda item: item["at"])
    return found


def _pending_count(home: Optional[Path] = None) -> int:
    """Health records parked by a writer that could not get the lock in time."""
    try:
        return sum(1 for path in (_health_path(home).parent / HEALTH_PENDING).iterdir() if path.suffix == ".json")
    except OSError:
        return 0


def _drain_pending(path: Path) -> list[dict]:
    """Parked records, oldest first; each file is removed once it has been read."""
    found: list[dict] = []
    try:
        parked = sorted(child for child in (path.parent / HEALTH_PENDING).iterdir() if child.suffix == ".json")
    except OSError:
        return found
    for child in parked:
        try:
            found.append(json.loads(child.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        finally:
            try:
                child.unlink()
            except OSError:
                pass
    return found


def _read_health(path: Path) -> dict:
    """The ``vaults`` mapping of the health file; the schema-1 shape is widened."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError, TypeError):
        data = {}
    if data.get("schema") == HEALTH_SCHEMA and isinstance(data.get("vaults"), dict):
        return data["vaults"]
    if data.get("schema") == 1 and isinstance(data.get("vault"), str):
        return {data["vault"]: {"handlers": data.get("handlers", {})}}
    return {}


def _moment(value: Any) -> datetime:
    """An ``at`` stamp as a UTC datetime; one that does not parse sorts first."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _apply(vaults: dict, pending: dict) -> None:
    """Fold one record into ``vaults``: the newest outcome wins, sources are counted."""
    vault_key, key, event, source = pending["vault"], pending["key"], pending["event"], pending["source"]
    entry = dict(pending["entry"])
    record = vaults.get(vault_key)
    entries = record.get("handlers") if isinstance(record, dict) else None
    if not isinstance(entries, dict):
        entries = {}
        vaults[vault_key] = {"handlers": entries}
    previous = entries.get(key)
    sources: dict = {}
    if isinstance(previous, dict) and isinstance(previous.get("sources"), dict):
        sources = dict(previous["sources"])
    if source:
        sources[source] = int(sources.get(source, 0)) + 1
    if isinstance(previous, dict) and _moment(previous.get("at")) > _moment(entry.get("at")):
        # Merged out of order: this record was parked while a later one for
        # the same handler got the lock. The later outcome stands; only the
        # source counts carry over.
        entry = dict(previous)
        if sources:
            entry["sources"] = sources
    elif sources:
        # The label belongs to the turn that produced it: a later
        # outcome with no evidence of its own must not inherit the
        # previous one's ("skipped (transcript)" was read as "the
        # transcript was consulted" when nothing had been). Only a
        # SessionStart without a `source` keeps the last one it had.
        entry["source"] = source or (str((previous or {}).get("source") or "") if event == "SessionStart" else "")
        entry["sources"] = sources
    entries[key] = entry


def _park(path: Path, pending: dict) -> None:
    """Put one record beside the health file for the next lock holder to merge."""
    try:
        directory = path.parent / HEALTH_PENDING
        directory.mkdir(parents=True, exist_ok=True)
        name = f"{time.time_ns():022d}-{os.getpid()}-{id(pending):x}.json"
        (directory / name).write_text(json.dumps(pending, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _record_outcome(event: str, name: str, vault: Path, outcome: str,
                    error: str = "", *, home: Optional[Path] = None, source: str = "") -> None:
    """Record handler health without prompts, transcripts, or vault excerpts.

    ``source`` is where a SessionStart came from (``startup``, ``resume``,
    ``clear``, ``compact``, ``fork``). The last one is kept and each is counted:
    Codex dispatches SessionStart again after every compaction, and the count is
    how ``codex-hooks status`` shows that the recap really was re-injected.
    For Stop capture it is the evidence that the agent had also saved
    (``transcript`` or ``vault``), kept next to the handler's own outcome.

    A record is never dropped for contention. The writer waits at most
    ``HEALTH_LOCK_TIMEOUT`` for the health lock; past that it parks the record
    beside the file and the next holder merges it. Thirty-two writers once
    outran that budget on a slow macOS runner and five of their records never
    reached ``codex-hooks status``.
    """
    try:
        path = _health_path(home)
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = {
            "vault": str(vault.resolve()),
            "key": f"{event}:{name or 'handler'}",
            "event": event,
            "source": source,
            "entry": {
                "outcome": outcome,
                # already a message: every caller formats its own exception,
                # and a healthy outcome may carry a note here as well
                "error": re.sub(r"\s+", " ", str(error)).strip()[:240] if error else "",
                "at": datetime.now(timezone.utc).isoformat(),
                # Which Codex ran this hook (the processes above it), and
                # whether it is the plugin's: `codex-plugin status` reads "the
                # open Codex ran a hook after the newer entry appeared" from
                # here, and a loose hook must not vouch for the plugin's.
                "ancestors": _safe_ancestors(),
                "plugin": bool(os.environ.get("PLUGIN_ROOT") or os.environ.get("CLAUDE_PLUGIN_ROOT")),
            },
        }
        try:
            with _health_lock(path):
                vaults = _read_health(path)
                for record in _drain_pending(path) + [pending]:
                    _apply(vaults, record)
                temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                temporary.write_text(json.dumps({
                    "schema": HEALTH_SCHEMA,
                    "vaults": vaults,
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(temporary, path)
        except (OSError, RuntimeError):
            # The lock stayed busy past the budget, or the write itself
            # failed: the record waits beside the file instead of vanishing.
            _park(path, pending)
    except Exception:
        pass


def _health(home: Optional[Path], vault: Path) -> dict:
    try:
        data = json.loads(_health_path(home).read_text(encoding="utf-8"))
        if data.get("schema") == 1:
            if data.get("vault") != str(vault.resolve()):
                return {}
            handlers = data.get("handlers", {})
        else:
            if data.get("schema") != HEALTH_SCHEMA or not isinstance(data.get("vaults"), dict):
                return {}
            record = data["vaults"].get(str(vault.resolve()))
            handlers = record.get("handlers", {}) if isinstance(record, dict) else {}
        return handlers if isinstance(handlers, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


@contextmanager
def _health_lock(path: Path):
    """Hold the health lock for at most ``HEALTH_LOCK_TIMEOUT``.

    A timeout raises to the caller, which parks its record: the health file is
    what `codex-hooks status` reports, so a lost record is a false all-clear.
    """
    from obsidian_wiki.cache import advisory_lock

    with advisory_lock(path.with_suffix(".lock"), timeout=HEALTH_LOCK_TIMEOUT, clock=timeit.default_timer):
        yield


def codex_home(home: Optional[Path] = None) -> Path:
    if home is not None:
        return Path(home).expanduser()
    configured = os.environ.get(CODEX_HOME_ENV, "").strip()
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def settings_path(home: Optional[Path] = None) -> Path:
    return codex_home(home) / "hooks.json"


def config_path(home: Optional[Path] = None) -> Path:
    return codex_home(home) / "config.toml"


# Codex 0.147+ gives every optional (non-`required`) MCP server one *shared*
# 1 s grace while it builds a turn's tool catalog, and silently leaves out any
# server still starting when the deadline passes — the only record is a TRACE
# line, "omitting pending optional MCP server". This package's MCP cold start
# is ~1.1 s (the `mcp` SDK alone is ~0.85 s), so at the default it loses that
# race on every launch and the session then sees `Transport closed` for the
# rest of its life. `mcp_optional_startup_grace_ms = 0` at the top level turns
# the shared grace off and waits for each server's own `startup_timeout_sec`
# instead. (0.151+; on 0.147–0.150 the grace is hardcoded.)
MCP_GRACE_KEY = "mcp_optional_startup_grace_ms"
MCP_GRACE_HINT = (
    f'add "{MCP_GRACE_KEY} = 0" at the top of config.toml (above the first '
    "[table]) so Codex waits for this server's startup_timeout_sec instead "
    "of the shared 1 s grace"
)
_MCP_SERVER_TABLE = re.compile(r"^\s*\[\s*mcp_servers\.(?P<name>[^\]\s]+)\s*\]\s*(#.*)?$")
_TOP_LEVEL_KEY = re.compile(r"^(?P<key>[A-Za-z0-9_-]+)\s*=\s*(?P<value>[^#]+?)\s*(#.*)?$")
_MCP_COMMAND = re.compile(r"obsidian[_-]wiki", re.IGNORECASE)


def mcp_grace_check(home: Optional[Path] = None) -> dict[str, str]:
    """Report whether Codex's optional-MCP startup grace will drop this server.

    Returns a doctor-shaped dict (`name`, `status`, `detail`, `hint`). Reads
    the config line by line on purpose: 3.9/3.10 have no `tomllib`, and the two
    facts needed — a top-level `mcp_optional_startup_grace_ms`, and an
    `[mcp_servers.<name>]` table whose command names this package — do not
    need a full parse. `info` when nothing is configured, so a clean install
    still passes `doctor --strict`.
    """
    path = config_path(home)
    if not path.is_file():
        return {"name": "codex-mcp-grace", "status": "info",
                "detail": f"no Codex config at {path}", "hint": ""}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return {"name": "codex-mcp-grace", "status": "warn",
                "detail": f"could not read {path}: {exc}", "hint": ""}

    grace: Optional[str] = None
    table = ""
    wiki_servers: list[str] = []
    table_mentions_package = False

    def close_table() -> None:
        nonlocal table_mentions_package
        if table and table_mentions_package:
            wiki_servers.append(table)
        table_mentions_package = False

    for raw in lines:
        match = _MCP_SERVER_TABLE.match(raw)
        if match:
            close_table()
            table = match.group("name")
            continue
        if raw.lstrip().startswith("["):
            close_table()
            table = ""
            continue
        key = _TOP_LEVEL_KEY.match(raw)
        if not key:
            continue
        if not table and key.group("key") == MCP_GRACE_KEY:
            grace = key.group("value").strip().strip('"').strip("'")
        elif table and _MCP_COMMAND.search(key.group("value")):
            table_mentions_package = True
    close_table()

    if not wiki_servers:
        # The plugin layout ships the same server in the plugin's `.mcp.json`
        # instead of `config.toml`; the grace period applies to it identically.
        from obsidian_wiki import codex_plugin

        if codex_plugin.enabled(home):
            wiki_servers.append(f"{codex_plugin.MCP_SERVER_NAME} (plugin)")
    if not wiki_servers:
        return {"name": "codex-mcp-grace", "status": "info",
                "detail": "no obsidian-wiki MCP server in Codex config", "hint": ""}
    if grace == "0":
        return {"name": "codex-mcp-grace", "status": "pass",
                "detail": f"{MCP_GRACE_KEY} = 0; Codex waits for each server's own startup timeout",
                "hint": ""}
    # A positive grace is a ceiling in milliseconds; the default is 1000 and
    # this server needs ~1100, so anything under ~2000 still loses the race.
    try:
        grace_ms = int(grace) if grace is not None else 1000
    except ValueError:
        grace_ms = 1000
    listed = ", ".join(wiki_servers)
    if grace_ms < 2000:
        return {"name": "codex-mcp-grace", "status": "warn",
                "detail": f"Codex's optional-MCP startup grace is {grace_ms} ms; this server "
                          f"takes ~1100 ms to answer `initialize`, so [{listed}] is left out of the "
                          "first turn and every later call fails with Transport closed",
                "hint": MCP_GRACE_HINT}
    return {"name": "codex-mcp-grace", "status": "pass",
            "detail": f"optional-MCP startup grace is {grace_ms} ms, above this server's ~1100 ms startup",
            "hint": ""}


def trust_plugin_hooks(home: Optional[Path] = None, *, runtime: Optional[dict] = None) -> list[str]:
    """Record trust for the plugin's hooks the way Codex's ``/hooks`` review does.

    Codex keys a plugin hook by the ``key`` ``hooks/list`` reports
    (``<pluginId>:hooks/hooks.json:<event>:<n>:0``) and keeps two hashes
    under ``[hooks.state.'<key>']``: ``trusted_hash`` is the first ``sha256:``
    of ``currentHash`` (the handler's declaration) and ``trusted_content_hash``
    the second, one digest for the whole installed plugin. Any file of the
    plugin changed — a skill, a launcher — and every hook reads ``modified``
    until it is trusted again, so an upgrade needs this once more.

    Storing only the declaration hash, the whole ``currentHash`` in one field,
    or keying by the source path were each tried against ``hooks/list`` before
    this shape was kept: the first survives only while the plugin is unchanged,
    the others leave the hook ``modified`` or ``untrusted``.

    Only hooks Codex currently lists for this plugin are written, and only
    the ones not already trusted. Returns the keys trusted now.
    """
    runtime = runtime_status(home) if runtime is None else runtime
    if not runtime.get("available"):
        return []
    wanted = []
    for entry in runtime.get("entries", []):
        declaration, separator, content = str(entry.get("currentHash", "")).partition("/")
        if (entry.get("pluginId") == PLUGIN_ID and entry.get("key") and separator
                and entry.get("trustStatus") != "trusted"):
            wanted.append((str(entry["key"]), declaration, content))
    if not wanted:
        return []
    path = config_path(home)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True) if path.is_file() else []
    headers = {f"[hooks.state.'{key}']" for key, _, _ in wanted} | {f'[hooks.state."{key}"]' for key, _, _ in wanted}
    kept, skip = [], False
    for line in lines:
        if line.lstrip().startswith("["):
            skip = line.strip() in headers
        if not skip:
            kept.append(line)
    # Rebuilt from a single trailing newline so a rewrite is byte-identical
    # to the first write instead of accumulating blank lines.
    base = "".join(kept).rstrip("\n")
    text = (base + "\n" if base else "") + "".join(
        f"\n[hooks.state.'{key}']\ntrusted_hash = \"{declaration}\"\n"
        f"trusted_content_hash = \"{content}\"\n" for key, declaration, content in wanted)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return [key for key, _, _ in wanted]


def plugin_hook_trust(runtime: dict) -> dict[str, int]:
    """``{trustStatus: hook count}`` for the plugin's hooks Codex lists."""
    counts: dict[str, int] = {}
    for entry in (runtime or {}).get("entries", []):
        if entry.get("pluginId") == PLUGIN_ID:
            status = str(entry.get("trustStatus", ""))
            counts[status] = counts.get(status, 0) + 1
    return counts


def _load(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    if not isinstance(data.get("hooks", {}), dict):
        raise ValueError(f"{path} hooks must contain a JSON object")
    for event, groups in data.get("hooks", {}).items():
        if not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups):
            raise ValueError(f"{path} hook event {event} must contain matcher objects")
        for group in groups:
            if not isinstance(group.get("hooks", []), list):
                raise ValueError(f"{path} hook event {event} hooks must be a list")
    return data


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise


def _command(event: str, name: str = "", vault: str = "") -> str:
    arguments = [sys.executable, "-m", "obsidian_wiki.codex_hooks", event]
    if event == "Stop":
        arguments.append(name)
    if vault:
        arguments.extend(["--vault", vault])
    return subprocess.list2cmdline(arguments)


def _is_managed(entry: dict, event: str, name: str = "") -> bool:
    if not isinstance(entry, dict) or entry.get("type") != "command":
        return False
    command = str(entry.get("command", ""))
    marker = "obsidian_wiki.codex_hooks"
    if marker not in command:
        return False
    if event != "Stop":
        return True
    command_windows = str(entry.get("commandWindows", ""))
    return any(f"obsidian_wiki.codex_hooks Stop {name}" in candidate.replace('"', "")
               for candidate in (command, command_windows))


def _matching_entries(data: dict, event: str, name: str = "") -> list[dict]:
    found = []
    for group in data.get("hooks", {}).get(event, []) or []:
        if not isinstance(group, dict):
            continue
        for entry in group.get("hooks", []) or []:
            if _is_managed(entry, event, name):
                found.append(entry)
    return found


def _remove_managed(data: dict, event: str, name: str = "") -> bool:
    removed = False
    kept_groups = []
    for group in data.get("hooks", {}).get(event, []) or []:
        if not isinstance(group, dict):
            kept_groups.append(group)
            continue
        kept = [entry for entry in group.get("hooks", []) or [] if not _is_managed(entry, event, name)]
        if len(kept) != len(group.get("hooks", []) or []):
            removed = True
        if kept:
            kept_groups.append({**group, "hooks": kept})
    if removed:
        if kept_groups:
            data["hooks"][event] = kept_groups
        else:
            data["hooks"].pop(event, None)
    return removed


def _remove_legacy(data: dict, event: str, name: str = "") -> bool:
    """Remove only the four documented Node shims, never arbitrary Node hooks."""
    script = LEGACY_SCRIPTS[(event, name)]
    removed = False
    groups = []
    for group in data.get("hooks", {}).get(event, []) or []:
        if not isinstance(group, dict):
            groups.append(group)
            continue
        kept = [entry for entry in group.get("hooks", []) or []
                if not (isinstance(entry, dict) and entry.get("type") == "command"
                        and script in str(entry.get("command", "")).replace("/", "\\").split("\\"))]
        if len(kept) != len(group.get("hooks", []) or []):
            removed = True
        if kept:
            groups.append({**group, "hooks": kept})
    if removed:
        if groups:
            data["hooks"][event] = groups
        else:
            data["hooks"].pop(event, None)
    return removed


def _event_names(event: str, only: str = "") -> list[str]:
    if only:
        return [only]
    return list(STOP_HOOKS) if event == "Stop" else [""]


def _desired(event: str, name: str = "", vault: str = "") -> dict:
    timeout = 5 if name == SYNC else 10
    limit = SESSION_CONTEXT_LIMIT if event == "SessionStart" else ADDITIONAL_CONTEXT_LIMIT
    entry = {
        "type": "command",
        "command": _command(event, name, vault),
        "timeout": timeout,
    }
    if event != "Stop":
        entry["additionalContextLimit"] = limit
    return {"matcher": "", "hooks": [entry]}


def install(home: Optional[Path] = None, *, only: str = "", vault: str = "") -> dict:
    """Install or update only this package's handlers; preserve other hooks."""
    if only and only not in {*EVENTS, *STOP_HOOKS}:
        raise ValueError(f"unknown Codex hook: {only}")
    path = settings_path(home)
    data = _load(path)
    backup = None
    if path.is_file():
        backup = path.with_name(path.name + ".obsidian-wiki-backup")
    hooks = data.setdefault("hooks", {})
    added, updated, already, migrated = [], [], [], []
    for event in EVENTS:
        if only and only != event and not (event == "Stop" and only in STOP_HOOKS):
            continue
        for name in _event_names(event, only if event == "Stop" else ""):
            desired = _desired(event, name, str(Path(vault).expanduser().resolve()) if vault else "")
            existing = _matching_entries(data, event, name)
            label = f"{event}:{name}" if name else event
            if existing:
                wanted = desired["hooks"][0]
                matching = [entry for entry in existing if _declaration_matches(entry, wanted)]
                if matching:
                    already.append(label)
                else:
                    _remove_managed(data, event, name)
                    hooks.setdefault(event, []).append(desired)
                    updated.append(label)
            else:
                if _remove_legacy(data, event, name):
                    migrated.append(label)
                hooks.setdefault(event, []).append(desired)
                added.append(label)
    if added or updated or migrated:
        if backup is not None and not backup.exists():
            backup.write_bytes(path.read_bytes())
        _write_json(path, data)
    return {"settings": str(path), "added": added, "updated": updated, "already": already,
            "migrated": migrated, "backup": str(backup) if backup else ""}


def uninstall(home: Optional[Path] = None, *, only: str = "") -> dict:
    if only and only not in {*EVENTS, *STOP_HOOKS}:
        raise ValueError(f"unknown Codex hook: {only}")
    path = settings_path(home)
    data = _load(path)
    removed = []
    for event in EVENTS:
        if only and only != event and not (event == "Stop" and only in STOP_HOOKS):
            continue
        for name in _event_names(event, only if event == "Stop" else ""):
            if _remove_managed(data, event, name):
                removed.append(f"{event}:{name}" if name else event)
    if removed:
        _write_json(path, data)
    return {"settings": str(path), "removed": removed}


def _trust_key(path: Path, event: str, index: int) -> str:
    return f"{path.resolve()}:{EVENT_KEYS[event]}:{index}:0"


def _declaration_matches(entry: dict, wanted: dict) -> bool:
    comparable = {key: value for key, value in entry.items()
                  if key in wanted or key in {"onFailure", "statusMessage", "commandWindows"}}
    return comparable == wanted and "timeoutSec" not in entry


def _trust_states(home: Optional[Path]) -> dict[str, dict]:
    config = config_path(home)
    if not config.is_file():
        return {}
    try:
        import tomllib
    except ModuleNotFoundError:
        return {}

    try:
        states = tomllib.loads(config.read_text(encoding="utf-8")).get("hooks", {}).get("state", {})
        return states if isinstance(states, dict) else {}
    except (OSError, tomllib.TOMLDecodeError, AttributeError):
        return {}


def runtime_status(home: Optional[Path] = None, *, cwd: Optional[Path] = None, timeout: float = RUNTIME_TIMEOUT) -> dict:
    """Ask Codex itself for normalized declarations and per-handler trust.

    Codex hashes a normalized TOML declaration, not a command string. Reimplementing
    that private representation here would give a false health signal; the official
    app-server API is the authority when it is installed.
    """
    executable = shutil.which("codex")
    if not executable:
        return {"available": False, "error": "Codex executable not found on PATH"}
    try:
        return _runtime_status_request(executable, home, cwd, timeout)
    except (OSError, ValueError) as exc:
        return {"available": False, "error": str(exc)}


def _runtime_status_request(executable: str, home: Optional[Path], cwd: Optional[Path], timeout: float) -> dict:
    # Only `status` and the install-time trust step probe the runtime; the
    # hook events never do, and `concurrent.futures` (which drags in
    # `logging`) cost them ~25 ms per invocation at module level.
    from concurrent.futures import ThreadPoolExecutor

    process = subprocess.Popen(
        [executable, "app-server", "--stdio", "--enable", "hooks"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace",
        env={**os.environ, CODEX_HOME_ENV: str(codex_home(home).resolve())},
        cwd=str(cwd or Path.home()),
        creationflags=no_window_flags(),
    )
    try:
        requests = (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "clientInfo": {"name": "obsidian-wiki", "title": None, "version": "0"}, "capabilities": {},
            }},
            {"jsonrpc": "2.0", "method": "initialized", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "hooks/list", "params": {"cwds": [str(Path(cwd or Path.home()).resolve())]}},
        )
        assert process.stdin is not None and process.stdout is not None
        for request in requests:
            process.stdin.write(json.dumps(request) + "\n")
        process.stdin.flush()
        executor = ThreadPoolExecutor(max_workers=1)
        try:
            return executor.submit(_read_hooks_response, process.stdout).result(timeout=timeout)
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
    except Exception as exc:
        return {"available": False, "error": f"Codex app-server hooks/list failed: {exc}"}
    finally:
        if process.stdin is not None:
            process.stdin.close()
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
        # The reader thread only borrows stdout; with the process gone it has
        # hit EOF (or is released by the close). Ours is the only reference
        # left, and leaving it to the collector is reported as a leak.
        if process.stdout is not None:
            process.stdout.close()


def _read_hooks_response(stream) -> dict:
    for line in stream:
        message = json.loads(line)
        if message.get("id") != 2:
            continue
        if "error" in message:
            return {"available": False, "error": str(message["error"])}
        entries = [hook for item in message.get("result", {}).get("data", [])
                   for hook in item.get("hooks", [])]
        return {"available": True, "entries": entries, "error": ""}
    return {"available": False, "error": "Codex app-server returned no hooks/list response"}


def status(home: Optional[Path] = None, *, runtime: Optional[dict] = None) -> list[HookStatus]:
    path = settings_path(home)
    data = _load(path)
    states = _trust_states(home)
    runtime = runtime_status(home) if runtime is None else runtime
    discovered = {}
    runtime_error = runtime.get("error", "")
    if runtime.get("available"):
        resolved = str(path.resolve())
        discovered = {entry["key"]: entry for entry in runtime.get("entries", [])
                      if entry.get("sourcePath") == resolved}
    else:
        runtime_error = runtime_error or "Codex runtime status unavailable"
    # The plugin layout carries the same four handlers in its own hooks.json.
    # Codex reports them from its cache copy under `source: plugin`, keyed by
    # event and position; match on that, not on a path we would have to guess.
    # Codex is the authority, so this is used only when it answered.
    by_plugin: dict[tuple[str, int], dict] = {}
    if runtime.get("available"):
        # Codex numbers handlers across all events; within Stop the two keep
        # their file order, so key them by their rank within the event.
        per_event: dict[str, int] = {}
        for entry in sorted((e for e in runtime["entries"] if e.get("pluginId") == PLUGIN_ID),
                            key=lambda e: int(e.get("displayOrder", 0) or 0)):
            event_name = _snake_event(str(entry.get("eventName")))
            by_plugin[(event_name, per_event.get(event_name, 0))] = entry
            per_event[event_name] = per_event.get(event_name, 0) + 1
    entries = []
    for event in EVENTS:
        names = STOP_HOOKS if event == "Stop" else ("",)
        for name in names:
            records = _managed_locations(path, data, event, name)
            plugin_entry = by_plugin.get((EVENT_KEYS[event], STOP_HOOKS.index(name) if event == "Stop" else 0))
            if not records and plugin_entry is not None:
                entries.append(HookStatus(event, name or "handler", True,
                                          plugin_entry.get("enabled", True), plugin_entry.get("trustStatus", "unknown"),
                                          plugin_entry.get("currentHash", ""), plugin_entry.get("key", ""),
                                          runtime_error=runtime_error))
                continue
            registered = bool(records)
            duplicate = registered and not any(key in discovered for _entry, key in records)
            if duplicate and runtime.get("available"):
                runtime_error = "Codex did not discover a registered command; check its declaration"
            statuses = []
            for entry, key in records:
                state = states.get(key, {}) if isinstance(states.get(key, {}), dict) else {}
                actual = discovered.get(key)
                if actual is not None:
                    statuses.append(HookStatus(event, name or "handler", True,
                                               actual.get("enabled", True), actual.get("trustStatus", "unknown"),
                                               actual.get("currentHash", ""), key))
                else:
                    trust = "untrusted"
                    if state.get("trusted_hash"):
                        trust = "unverified" if not runtime.get("available") else "modified"
                    statuses.append(HookStatus(event, name or "handler", True,
                                               state.get("enabled", True) is not False, trust,
                                               key=key, runtime_error=runtime_error))
            if statuses:
                entries.extend(statuses)
            else:
                entries.append(HookStatus(event, name or "handler", False, False, "unregistered",
                                          runtime_error=runtime_error))
    return entries


def _snake_event(name: str) -> str:
    """Codex reports ``sessionStart``; our keys and the vault log use ``session_start``."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _managed_locations(path: Path, data: dict, event: str, name: str) -> list[tuple[dict, str]]:
    result = []
    for group_index, group in enumerate(data.get("hooks", {}).get(event, []) or []):
        if not isinstance(group, dict):
            continue
        for handler_index, entry in enumerate(group.get("hooks", []) or []):
            if _is_managed(entry, event, name):
                key = f"{path.resolve()}:{EVENT_KEYS[event]}:{group_index}:{handler_index}"
                result.append((entry, key))
    return result


def _declared_vault(data: dict) -> str:
    for event in EVENTS:
        for group in data.get("hooks", {}).get(event, []) or []:
            if not isinstance(group, dict):
                continue
            for entry in group.get("hooks", []) or []:
                if not _is_managed(entry, event, ""):
                    continue
                command = entry.get("command", "")
                match = re.search(r"(?:^|\s)--vault(?:\s+|=)", command)
                if match:
                    try:
                        parts = shlex.split(command, posix=os.name != "nt")
                        index = parts.index("--vault")
                        if index + 1 >= len(parts):
                            return ""
                        value = parts[index + 1]
                        return value[1:-1] if len(value) >= 2 and value[0] == value[-1] == '"' else value
                    except (ValueError, IndexError):
                        return ""
    return ""


def _with_outcomes(entries: list[HookStatus], home: Optional[Path], vault: Path) -> list[HookStatus]:
    health = _health(home, vault)
    for index, entry in enumerate(entries):
        record = health.get(f"{entry.event}:{entry.name}")
        if isinstance(record, dict):
            entries[index] = replace(
                entry,
                outcome=str(record.get("outcome") or "unknown"),
                outcome_error=str(record.get("error") or "")[:240],
                outcome_at=str(record.get("at") or ""),
                outcome_source=str(record.get("source") or ""),
                outcome_sources={str(key): int(count) for key, count in (record.get("sources") or {}).items()
                                 if isinstance(count, int)},
                outcome_pids=[int(pid) for pid in (record.get("ancestors") or []) if str(pid).isdigit()],
            )
    return entries


def _outcome_display(entry: HookStatus) -> str:
    if entry.name != SYNC or entry.outcome != "running" or not entry.outcome_at:
        return entry.outcome
    try:
        recorded = datetime.fromisoformat(entry.outcome_at.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - recorded).total_seconds()
    except ValueError:
        return entry.outcome
    return "stale" if age > SYNC_RUNNING_STALE_AFTER else entry.outcome


def _resolve_vault(explicit: str = "") -> Path:
    from obsidian_wiki import client

    return client.resolve_vault(explicit or None)


def _memory(vault: Path):
    from obsidian_wiki.client import Memory

    return Memory(str(vault))


def _recap(payload: dict, vault: Path) -> dict:
    if os.environ.get("WIKI_SESSION_RECAP", "").strip().lower() in ("0", "false", "off", "no"):
        return {}
    from obsidian_wiki.memory import recap_max_words

    text = _memory(vault).recap(max_words=recap_max_words()).strip()
    # The word budget is not a character budget: `word_count` counts each CJK
    # character as one word, so 500 words of Chinese is ~500 characters while
    # 500 words of English is ~2500 — close to the 3000-character ceiling the
    # host enforces, and over it for a recap that is mostly identifiers and
    # paths. Trim on characters too, so the tail (open threads, recent
    # activity) cannot be silently cut off.
    if len(text) > RECAP_CHAR_LIMIT:
        text = text[: RECAP_CHAR_LIMIT - 1].rstrip() + "…"
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def _prompt(payload: dict, vault: Path) -> dict:
    if os.environ.get("WIKI_PROMPT_RECALL", "").strip().lower() in ("0", "false", "off", "no"):
        return {}
    prompt = str(payload.get("prompt", "")).strip()
    if not prompt:
        return {}
    from obsidian_wiki.context_pack import recall_brief
    from obsidian_wiki.graphrag import query

    brief = recall_brief(vault, prompt, max_notes=4, max_chars=720)
    lines = [line for line in brief.splitlines() if line.startswith("- [[")]
    # `recall_brief` abstains unless a page clearly matches, so it often names
    # the one right page where the lexical query names four. Top up from the
    # query rather than choosing between a precise one and a broader four.
    if len(lines) < _RECALL_MAX_LINES:
        result = query(vault, prompt, top_n=4, max_should_read=2)
        # Same relevance gate as `recall_brief`: what it left out did not clear
        # `min_score` on title/tags/summary alone, and the lexical `query`
        # ranks on the body too, where common words match everything.
        # `score > 0` let a nonsense prompt pull in four pages at 4–10 — the
        # same lines a genuinely related prompt gets, so the clue carried no
        # signal and the agent was told to read noise. Real hits score ~40.
        named = {line.split("]]", 1)[0] for line in lines}
        for candidate in result.get("candidates", []):
            if float(candidate.get("score", 0)) < 7.0:
                continue
            page = str(candidate.get("page", "")).removesuffix(".md")
            if f"- [[{page}" in named:
                continue
            summary = str(candidate.get("summary") or candidate.get("title", ""))
            summary = " ".join(summary.split())
            lines.append(f"- [[{page}]] — {summary}")
            named.add(f"- [[{page}")
            if len(lines) >= _RECALL_MAX_LINES:
                break
        # `recall_brief` budgets its own lines; only a merged block that
        # overflows is trimmed, so a lone precise hit keeps its whole text.
        if sum(len(line) + 1 for line in lines) > _prompt_room():
            lines = _fit_prompt_lines(lines)
    if not lines:
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                       "additionalContext": NO_HIT_HINT}}
    context = PROMPT_PREFIX + "\n".join(lines) + "\n" + EVIDENCE_RULE
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


def _prompt_room() -> int:
    """Characters the clue lines may take inside the hook's output ceiling."""
    return ADDITIONAL_CONTEXT_LIMIT - len(PROMPT_PREFIX) - len(EVIDENCE_RULE) - len("\n") * 2


def _fit_prompt_lines(lines: list[str]) -> list[str]:
    """Trim fallback lines to the hook's output ceiling, sharing room per line.

    Budget on the assembled text, not on a per-line estimate: four summaries
    of ~170 chars each cleared the old per-line budget and still pushed the
    whole block to 1037 against a 900 limit, so the host cut off the tail —
    `EVIDENCE_RULE`, the one line that makes the agent search at all.
    Share the room out per line rather than letting the first long summary
    take it all: these are clues, and four leads beat one. The lines that fit
    keep their full text; only the ones past their share are trimmed.
    `recall_brief` already budgets itself at 720, so the caller trims only a
    merged block that overflows.
    """
    room = _prompt_room()
    kept: list[str] = []
    for index, line in enumerate(lines):
        used = sum(len(k) + 1 for k in kept)
        share = (room - used) // max(len(lines) - index, 1)
        if len(line) > share:
            line = line[: max(share - 1, 0)].rstrip() + "…"
            if len(line) < 20:
                break
        kept.append(line)
    return kept


# The Stop capture handler answers one question for the turn that is stopping:
# will this turn be in the vault? `WIKI_STOP_CAPTURE` picks how:
#
#   auto (default) — the handler writes the turn's record itself: the prompt,
#       the final reply, the files that changed, the tools that ran and the
#       pages the agent saved, appended to one `_raw/` page per Codex thread
#       per day. No model, no block, nothing for the agent or the owner to
#       see. A vault that cannot be written (moved, full, locked by a rebase,
#       a refusing WIKI_WRITE_HOOK) is not a reason to show anything either:
#       the record is spooled under CODEX_HOME and the next Stop writes it.
#       `codex-hooks status` is where a failure shows. A turn that never got
#       a Stop — Codex was closed or restarted while it ran (20 of 666 turns
#       in one month of this machine's rollouts) — is written by the thread's
#       next Stop from the transcript, marked 补记, so that "every turn is
#       recorded" does not depend on the turn having ended politely.
#       `stop_hook_active` (a block happened earlier in this turn — ours, from
#       before the mode was auto, or another hook's) is no reason to stand
#       down here: a three-hour turn that was blocked once at 05:45 ended with
#       the flag set and went unrecorded. The page keeps one section per turn.
#   block — the earlier contract: block with the wiki-capture reminder until
#       the agent saved something or wrote a standalone SKIP. A turn the
#       transcript shows already saved is let through without a block.
#   off — nothing.
#
# In both modes "this turn already saved" is read from the session's own
# transcript. codex-cli 0.179 writes one JSON object per line to the rollout
# and names that file in the Stop payload, and everything is scoped to the
# turn (`turn_id`), never to the vault alone: two Codex threads share one
# vault on one machine, and a page another thread wrote while this one only
# searched is not this agent's capture. Three lines are evidence:
#   1. `McpToolCall`: wiki-memory `memory_write`/`memory_write_many` completed
#      without an error — what CAPTURE_REASON asks for.
#   2. `FileChange`: `apply_patch` touched a page under the vault.
#   3. A page under the vault changed since the turn began and a command of
#      the same turn names that file (a script editing a long page in place).
AUTO = "auto"
BLOCK = "block"
STOP_MODES = (AUTO, BLOCK, "off")
TRANSCRIPT_SCAN_LIMIT = 16 * 1024 * 1024
# A stopping turn longer than the budget gets one more read, this far back:
# a three-hour agentic turn can exceed 16 MiB of rollout, and its prompt
# sits at its start. Past the cap the record says the prompt was not reached.
TRANSCRIPT_SCAN_CAP = 64 * 1024 * 1024
TRANSCRIPT_BLOCK = 1024 * 1024
# Value markers survive any JSON spacing; the one key marker is spelled both
# ways, because a rollout is compact and a test fixture need not be.
TRANSCRIPT_MARKERS = (b'"task_started"', b'"turn_context"', b'"McpToolCall"', b'"FileChange"',
                      b'"type":"function_call"', b'"type": "function_call"',
                      b'"type":"custom_tool_call"', b'"type": "custom_tool_call"',
                      b'"role":"user"', b'"role": "user"',
                      b'"role":"assistant"', b'"role": "assistant"')
CAPTURE_SERVER = "wiki-memory"
CAPTURE_TOOLS = ("memory_write", "memory_write_many")
# Rebuilt by `memory_sync` after any write, including another thread's.
SYNC_GENERATED = {"index.md", "hot.md", "log.md"}
VAULT_SCAN_LIMIT = 20000
RECORD_CATEGORY = "_raw"
# No topic words in tags or summary: the record is evidence for distillation,
# and a summary carrying the owner's own questions ranked first for every
# follow-up on the same subject (measured: 18 points, above the concept page).
RECORD_TAGS = ("会话实录", "自动记录")
RECORD_PROMPT_LIMIT = 1500
RECORD_REPLY_LIMIT = 2500
RECORD_CHANGES_LIMIT = 40
RECORD_SAVED_LIMIT = 20
RECORD_INTRO = (
    "> 本页由 Stop 钩子自动写入：每个轮次一节，只记事实——提问、最终回复、改动的文件、"
    "用到的工具、代理沉淀的页面；未经提炼。要结论，看「代理已沉淀」指向的页面，"
    "或用 wiki-capture / wiki-digest 从本页提炼。"
)
SPOOL_DIRNAME = "obsidian-wiki-record-spool"
# A Stop also writes the thread's earlier turns that are on no record page:
# the ones whose own Stop never ran because Codex was closed or restarted
# while they ran. Bounded both ways — a turn older than the window is
# history rather than a gap, and one Stop writes at most so many.
BACKFILL_WINDOW = 48 * 3600
BACKFILL_LIMIT = 40
BACKFILL_MARK = "（补记）"
BACKFILL_NOTE = (
    "> 补记：这一轮原本不在实录页上——它结束时 Stop 没能写入（Codex 在它运行时被关闭或重启，"
    "或钩子当时没在跑），由之后的 Stop 从会话记录补写；「最终回复」是记录里这一轮的最后一条消息，未必是收尾。"
)
# What Codex puts in the user's seat that the owner did not type: the goal
# continuation, the environment block, a hook's block reason fed back as a
# `<hook_prompt>`, a subagent's report. None of it is the turn's prompt.
_INJECTED_CONTEXT = re.compile(
    r"<(codex_internal_context|environment_context|hook_prompt|subagent_notification|turn_aborted|user_shell_command)"
    r"\b[^>]*>.*?</\1>",
    re.DOTALL,
)


@dataclass
class Turn:
    """What the session's transcript says about one turn: the one that is
    stopping, or — when it is backfilled — an earlier one that never got a Stop."""
    turn_id: str = ""
    saved: str = ""
    started: Optional[float] = None
    read: bool = False
    # The scan budget ran out before this turn's own first line: what was
    # read is its end, and a prompt may sit above the budget.
    truncated: bool = False
    reply: str = ""
    prompts: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    tools: dict = field(default_factory=dict)
    pages: list = field(default_factory=list)
    commands: list = field(default_factory=list)


def _read_block(path: Path, start: int, end: int) -> bytes:
    with open(path, "rb") as handle:
        handle.seek(start)
        return handle.read(end - start)


def _tail_lines(path: Path, limit: int):
    """Complete lines of *path*, newest first, from its last *limit* bytes.

    A rollout grows for the whole thread (125 MB after a week of one session)
    while a turn is a fraction of it, so the file is read from the end in
    blocks and the caller stops at the turn boundary.
    """
    end = path.stat().st_size
    carry = b""
    while end > 0 and limit > 0:
        start = max(0, end - min(TRANSCRIPT_BLOCK, limit))
        limit -= end - start
        pieces = _read_block(path, start, end).split(b"\n")
        pieces[-1] += carry  # the rest of it lay in the newer block
        carry = pieces[0]  # its head lies in the older block
        for line in reversed(pieces[1:]):
            if line:
                yield line
        if start == 0:
            if carry:
                yield carry
            return
        end = start


def _turn_start(event: dict, data: dict) -> Optional[float]:
    started = data.get("started_at")
    if isinstance(started, (int, float)) and not isinstance(started, bool):
        return float(started)
    try:
        return datetime.fromisoformat(str(event.get("timestamp") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _is_vault_page(vault: Optional[Path], path: object) -> bool:
    if vault is None or not isinstance(path, str) or not path.lower().endswith(".md"):
        return False
    if path.replace("/", os.sep).split(os.sep)[-1] in SYNC_GENERATED:
        return False
    root = os.path.normcase(os.path.abspath(vault)) + os.sep
    return os.path.normcase(os.path.abspath(path)).startswith(root)


def _item_saved(item: object, vault: Optional[Path]) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("type") == "McpToolCall":
        result = item.get("result")
        return (item.get("server") == CAPTURE_SERVER and item.get("tool") in CAPTURE_TOOLS
                and item.get("status") == "completed"
                and not (isinstance(result, dict) and result.get("isError") is True))
    changes = item.get("changes") if item.get("type") == "FileChange" else None
    if isinstance(changes, dict):
        paths = list(changes)
    elif isinstance(changes, list):
        paths = [change.get("path") for change in changes if isinstance(change, dict)]
    else:
        return False
    return any(_is_vault_page(vault, path) for path in paths)


def _page_named_since(vault: Path, since: float, commands: list) -> bool:
    """A page changed since the turn began and a command of the turn names it."""
    scanned = 0
    for root, directories, files in os.walk(vault):
        directories[:] = [name for name in directories if not name.startswith(".")]
        for name in files:
            scanned += 1
            if scanned > VAULT_SCAN_LIMIT:
                return False
            if not _is_vault_page(vault, str(Path(root) / name)):
                continue
            try:
                if (Path(root) / name).stat().st_mtime < since - 2:
                    continue
            except OSError:
                continue
            if any(name.encode("utf-8") in command for command in commands):
                return True
    return False


def _stop_mode() -> str:
    """`WIKI_STOP_CAPTURE` from the environment or the global config: `auto` unless it names another mode."""
    value = os.environ.get("WIKI_STOP_CAPTURE", "").strip().lower()
    if not value:
        from obsidian_wiki.cli import _read_config_value

        value = _read_config_value("WIKI_STOP_CAPTURE").strip().lower()
    if value in ("0", "false", "no"):
        return "off"
    return value if value in STOP_MODES else AUTO


def _message_text(data: dict) -> str:
    """The text of a message line, whatever it was split into."""
    return " ".join(str(part.get("text", "")) for part in (data.get("content") or []) if isinstance(part, dict))


def _prompt_text(data: dict) -> str:
    """The owner's words from a user line, without what Codex inserted around them."""
    return " ".join(_INJECTED_CONTEXT.sub("", _message_text(data)).split())[:RECORD_PROMPT_LIMIT]


def _now() -> float:
    """The clock the backfill window is measured against."""
    return time.time()


def _written_paths(result: object) -> list:
    """Pages a `memory_write`/`memory_write_many` call says it wrote."""
    data = result.get("structuredContent") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        try:
            text = str(result["content"][0].get("text", "")) if isinstance(result, dict) else ""
            data = json.loads(text)
        except (ValueError, AttributeError, IndexError, KeyError, TypeError):
            data = None
    if not isinstance(data, dict):
        return []
    written = data.get("written") if isinstance(data.get("written"), list) else [data]
    return [str(page["path"]) for page in written if isinstance(page, dict) and page.get("path")]


def _collect_item(item: object, turn: Turn) -> None:
    if not isinstance(item, dict):
        return
    if item.get("type") == "McpToolCall":
        name = f"{item.get('server')}/{item.get('tool')}"
        turn.tools[name] = turn.tools.get(name, 0) + 1
        if item.get("tool") in CAPTURE_TOOLS and item.get("status") == "completed":
            turn.pages += [path for path in _written_paths(item.get("result")) if path not in turn.pages]
    elif item.get("type") == "FileChange":
        changes = item.get("changes")
        paths = (list(changes) if isinstance(changes, dict)
                 else [change.get("path") for change in changes if isinstance(change, dict)]
                 if isinstance(changes, list) else [])
        turn.changes += [path for path in paths if isinstance(path, str) and path not in turn.changes]


def _scan_turns(payload: dict, vault: Optional[Path], keep_going=None):
    """The stopping turn and each earlier one, newest first, read backwards
    from the rollout's end within the scan budget.

    One pass reads the last ``TRANSCRIPT_SCAN_LIMIT`` bytes. A stopping turn
    that began above that gets one more pass, as far back as
    ``TRANSCRIPT_SCAN_CAP``, before its record says the prompt was not
    reached: a three-hour agentic turn can exceed the budget, and its prompt
    sits at its start.

    Read backwards, a turn's body comes before its name does. Its own
    `task_started` is its oldest line; the lines older than that are the
    previous turn's body, which is named only when its `turn_context` is
    met. So a turn closes at its `task_started`, and what is read after
    that is collected for a nameless turn until a boundary names it —
    otherwise the previous turn's prompts land on this one (measured: a
    section listing ten questions, nine of them asked in earlier turns).

    `keep_going(turn_id, started)` is asked when a turn is closed — with
    the start its own `task_started` gave it, before anything older is
    read — except for the stopping turn, which is always yielded. Without
    it the scan ends at the first boundary, which is all the stopping turn
    needs.
    """
    turn_id = str(payload.get("turn_id") or "")
    transcript = str(payload.get("transcript_path") or "").strip()
    if not turn_id or not transcript:
        return
    path = Path(transcript)
    try:
        if not path.is_file():
            return
    except OSError:
        return
    first_pass = _scan_within(path, payload, vault, keep_going, TRANSCRIPT_SCAN_LIMIT)
    first = next(first_pass, None)
    if first is not None and first.truncated and TRANSCRIPT_SCAN_CAP > TRANSCRIPT_SCAN_LIMIT:
        wider = _scan_within(path, payload, vault, keep_going, TRANSCRIPT_SCAN_CAP)
        first = next(wider, None)
        if first is not None:
            yield first
        yield from wider
        return
    if first is not None:
        yield first
    yield from first_pass


def _scan_within(path: Path, payload: dict, vault: Optional[Path], keep_going, limit: int):
    """One backwards pass over the last ``limit`` bytes of ``path``: see `_scan_turns`."""
    turn_id = str(payload.get("turn_id") or "")
    try:
        oversized = path.stat().st_size > limit
        def wanted(turn: Turn) -> bool:
            return turn.turn_id == turn_id or keep_going is None or bool(keep_going(turn.turn_id, turn.started))

        turn = Turn(turn_id=turn_id, read=True)
        for line in _tail_lines(path, limit):
            if not any(marker in line for marker in TRANSCRIPT_MARKERS):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict) or not isinstance(event.get("payload"), dict):
                continue
            data = event["payload"]
            if event.get("type") == "turn_context" or data.get("type") == "task_started":
                seen, started = str(data.get("turn_id") or ""), _turn_start(event, data)
                if seen != turn.turn_id:
                    # another turn begins here; what was read since is the
                    # body of the one being closed, which had no name yet
                    if turn.turn_id:
                        if not wanted(turn):
                            return
                        yield _settled(turn)
                        turn = Turn(read=True)
                    turn.turn_id, turn.started = seen, started
                else:
                    turn.started = started or turn.started
                if data.get("type") == "task_started" and turn.turn_id == seen:
                    # the turn's own first line: everything older is another turn's
                    if not wanted(turn):
                        return
                    yield _settled(turn)
                    turn = Turn(read=True)
            elif data.get("type") == "item_completed" and (
                    not turn.turn_id or data.get("turn_id") in (None, turn.turn_id)):
                item = data.get("item")
                if not turn.saved and _item_saved(item, vault):
                    turn.saved = "transcript"
                _collect_item(item, turn)
            elif event.get("type") == "response_item" and data.get("role") == "user":
                prompt = _prompt_text(data)
                if prompt:
                    turn.prompts.append(prompt)
            elif event.get("type") == "response_item" and data.get("role") == "assistant":
                # read backwards, the first one met is the turn's last word
                turn.reply = turn.reply or " ".join(_message_text(data).split())
            elif (event.get("type") == "response_item" and data.get("type") in ("function_call", "custom_tool_call")
                  and vault is not None and b".md" in line):
                turn.commands.append(line)
    except OSError:
        return
    if turn.turn_id and wanted(turn):
        if oversized:
            # Its own `task_started` was never met and the file is larger than
            # what was read: the beginning of this turn sits above the budget.
            turn.truncated = True
        yield _settled(turn)


def _settled(turn: Turn) -> Turn:
    """A turn that was read backwards, put back into the order it happened."""
    for listed in (turn.prompts, turn.changes, turn.pages, turn.commands):
        listed.reverse()
    return turn


def _read_turn(payload: dict, vault: Optional[Path]) -> Turn:
    """The stopping turn, read backwards from the rollout's end to its boundary."""
    for turn in _scan_turns(payload, vault):
        if not turn.saved and turn.started is not None and turn.commands:
            if _page_named_since(vault, turn.started, turn.commands):
                turn.saved = "vault"
        return turn
    return Turn()


def _turn_capture(payload: dict, vault: Optional[Path]) -> str:
    """How the stopping turn already saved: ``transcript``, ``vault`` or ````."""
    return _read_turn(payload, vault).saved


def _clip(text: object, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _short_path(path: str) -> str:
    home = str(Path.home())
    return path.replace(home, "~") if home and path.startswith(home) else path


def _record_section(payload: dict, turn: Turn, *, backfill: bool = False) -> str:
    """This turn as one section of its thread's record page.

    The heading is when the turn began — the same for a section written at
    its own Stop and for one backfilled later — and a backfilled one says
    why it is late.
    """
    turn_key = f"轮次 {str(payload.get('turn_id') or '')[-12:]}"
    moment = (datetime.fromtimestamp(turn.started).astimezone() if turn.started is not None
              else datetime.now().astimezone())
    lines = [f"## {moment:%H:%M} {turn_key}{BACKFILL_MARK if backfill else ''}", ""]
    if turn.prompts:
        for prompt in turn.prompts:
            lines += [f"**提问**：{_clip(prompt, RECORD_PROMPT_LIMIT)}", ""]
    else:
        if turn.truncated:
            note = "（本轮很长，开头在会话记录的读取预算之外，提问未读到）"
        elif turn.read:
            note = "（目标自动续跑，无新提问）"
        else:
            note = "（没有会话记录，提问未录到）"
        lines += [f"**提问**：{note}", ""]
    reply = _clip(payload.get("last_assistant_message"), RECORD_REPLY_LIMIT)
    lines += ["**最终回复**：", "", f"> {reply or '（空）'}", ""]
    if backfill:
        lines += [BACKFILL_NOTE, ""]
    if turn.changes:
        lines.append("**改动文件**：")
        lines += [f"- `{_short_path(change)}`" for change in turn.changes[:RECORD_CHANGES_LIMIT]]
        if len(turn.changes) > RECORD_CHANGES_LIMIT:
            lines.append(f"- …另有 {len(turn.changes) - RECORD_CHANGES_LIMIT} 个")
        lines.append("")
    if turn.pages:
        lines.append("**代理已沉淀**：")
        lines += [f"- `{page}`" for page in turn.pages[:RECORD_SAVED_LIMIT]]
        lines.append("")
    if turn.tools:
        lines.append("**工具**：" + "、".join(f"{name} ×{count}" for name, count in sorted(turn.tools.items())))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _append_record(vault: Path, rel: str, title: str, session: str, first: str, latest: str,
                   turn_key: str, section: str) -> str:
    """Append one section to a record page through the one write every door uses.

    One `_raw/` page per thread per day keeps a long thread readable and a
    week of threads separable. `first_prompt` lives in the header so it
    survives appends: the summary is rewritten every turn to name the latest
    one, and the first is what tells two of the day's records apart.
    """
    from obsidian_wiki import clock, page_writer
    from obsidian_wiki.memory import parse_frontmatter
    from obsidian_wiki.vault import split_frontmatter

    os.environ["OBSIDIAN_VAULT_PATH"] = str(vault)  # page_writer reads it once, at import
    page_writer.VAULT = Path(vault)
    today = clock.today(clock.wiki_timezone(vault))
    target = vault / rel
    created, kept_first, body = today, "", ""
    if target.is_file():
        front, body = split_frontmatter(target.read_text(encoding="utf-8"))
        metadata = parse_frontmatter(front)
        created = str(metadata.get("created") or today)
        kept_first = str(metadata.get("first_prompt") or "")
        body = body.lstrip("\r\n")
        if turn_key in body:
            return rel  # the same Stop again: the turn is already on the page
    if not body:
        body = f"# {title}\n\n{RECORD_INTRO}\n\n"
    first = kept_first or first or latest or "（目标自动续跑）"
    turns = body.count("\n## ") + 1  # the sections so far, this one included
    summary = (f"自动实录，未经提炼：Codex 会话 {session}，共 {turns} 轮。"
               "结论看「代理已沉淀」指向的页面，或由 wiki-capture / wiki-digest 从本页提炼。")
    document = "\n".join([
        "---",
        page_writer._folded("title", title),
        f"category: {RECORD_CATEGORY}",
        "tags: [" + ", ".join(RECORD_TAGS) + "]",
        f"sources: [codex-session:{session}]",
        page_writer._folded("summary", summary),
        page_writer._folded("first_prompt", _clip(first, 120)),
        f"created: {created}",
        f"updated: {today}",
        "---", "",
    ]) + "\n" + body.rstrip() + "\n\n" + section
    page_writer.write_page(title, RECORD_CATEGORY, document, path=rel)
    return rel


def _spool_dir(home: Optional[Path] = None) -> Path:
    return codex_home(home) / SPOOL_DIRNAME


def _record_session(payload: dict) -> str:
    """The thread a record page belongs to: the first two groups of its
    session id — a UUID v7's first 12 hex digits, which are its creation
    millisecond. Eight digits (one group) were a 65-second bucket, so two
    sessions created in the same minute — a fork and its sibling, two probes
    of one batch — shared one page: 13 such pairs in one month of one machine."""
    session = str(payload.get("session_id") or "")
    groups = session.split("-")
    return "-".join(groups[:2]) if len(groups) >= 2 else session[:12] or "session"


def _spool(payload: dict, turn: Turn, vault: Path, error: str) -> str:
    """Keep a record the vault refused, for the next Stop to write. Returns where."""
    session = _record_session(payload)
    try:
        folder = _spool_dir()
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
        path = folder / f"{stamp}-{str(payload.get('turn_id') or 'turn')[-12:]}.json"
        path.write_text(json.dumps({
            "vault": str(vault), "session": session, "error": error,
            "rel": _record_rel(vault, payload), "title": _record_title(payload, _record_rel(vault, payload)),
            "first": turn.prompts[0] if turn.prompts else "", "latest": turn.prompts[-1] if turn.prompts else "",
            "turn_key": f"轮次 {str(payload.get('turn_id') or '')[-12:]}",
            "section": _record_section(payload, turn),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        return str(path)
    except Exception as exc:
        return f"not spooled either ({ _safe_error(exc)})"


def _set_aside(path: Path) -> None:
    """Move a spool file that can never land out of the queue, keeping it to look at."""
    try:
        path.replace(path.with_name(path.name + ".corrupt"))
    except OSError:
        pass


def _drain_spool(vault: Path) -> tuple:
    """Write the records earlier Stops could only spool, oldest first.

    Returns ``(landed, waiting, set_aside)``: how many reached the page, how
    many are still queued because the vault would not take them, and how many
    damaged files were moved aside. A file damaged beyond writing — a crash
    mid-write, a field missing — could never land, and left in place it broke
    the drain at the head of the queue, so every record behind it waited for
    good while status went on saying ``recorded``.
    """
    try:
        waiting = sorted(_spool_dir().glob("*.json"))
    except OSError:
        return 0, 0, 0
    landed = left = aside = 0
    for index, path in enumerate(waiting):
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            left = len(waiting) - index  # unreadable right now: the order is kept for the next Stop
            break
        try:
            item = json.loads(content)
        except ValueError:
            item = None
        if not isinstance(item, dict):
            _set_aside(path)
            aside += 1
            continue
        if str(item.get("vault") or "") != str(vault):
            continue  # another vault's record: its own Stop drains it
        try:
            fields = (vault, str(item["rel"]), str(item["title"]), str(item.get("session") or "session"),
                      str(item.get("first") or ""), str(item.get("latest") or ""),
                      str(item["turn_key"]), str(item["section"]))
        except KeyError:
            _set_aside(path)
            aside += 1
            continue
        try:
            _append_record(*fields)
        except Exception:
            left = len(waiting) - index  # still unwritable: the rest keep their order for the next Stop
            break
        try:
            path.unlink()
        except OSError:
            pass
        landed += 1
    return landed, left, aside


def _backfill(vault: Path, payload: dict) -> str:
    """Write the thread's earlier turns that are on no record page, oldest
    first. What it did, for the health record."""
    session = _record_session(payload)
    now = _now()
    missing: list = []

    def unrecorded(turn_id: str, started: Optional[float]) -> bool:
        if not turn_id or started is None or started < now - BACKFILL_WINDOW or len(missing) >= BACKFILL_LIMIT:
            return False
        try:
            page = (vault / _record_rel(vault, payload, started)).read_text(encoding="utf-8")
        except OSError:
            return True  # no page for that day: nothing of it was recorded
        return f"轮次 {turn_id[-12:]}" not in page

    stopping = str(payload.get("turn_id") or "")
    for turn in _scan_turns(payload, None, keep_going=unrecorded):
        if turn.turn_id != stopping:
            missing.append(turn)
    for turn in reversed(missing):
        rel = _record_rel(vault, payload, turn.started)
        section = _record_section({"turn_id": turn.turn_id, "last_assistant_message": turn.reply}, turn, backfill=True)
        _append_record(vault, rel, _record_title(payload, rel), session,
                       turn.prompts[0] if turn.prompts else "", turn.prompts[-1] if turn.prompts else "",
                       f"轮次 {turn.turn_id[-12:]}", section)
    return f"backfilled {len(missing)} turn(s)" if missing else ""


def _record_rel(vault: Path, payload: dict, started: Optional[float] = None) -> str:
    """The thread's record page: one per Codex thread per vault day — the
    stopping turn's, or the day a turn being backfilled started."""
    from obsidian_wiki import clock

    session = _record_session(payload)
    now = datetime.fromtimestamp(started, timezone.utc) if started is not None else None
    today = clock.today(clock.wiki_timezone(vault), now=now)
    return f"{RECORD_CATEGORY}/codex-会话-{session}-{today}.md"


def _record_title(payload: dict, rel: str) -> str:
    session = _record_session(payload)
    return f"Codex 会话实录 {session}（{Path(rel).stem[-10:]}）"


def _capture(payload: dict, vault: Optional[Path]) -> tuple:
    """``(output, outcome, source, error)`` for the turn that is stopping."""
    mode = _stop_mode()
    if mode == "off":
        return {}, "disabled", "", ""
    if mode == BLOCK and payload.get("stop_hook_active") is True:
        # Block mode only: the turn's Stop after our own block, which already
        # ran. Nothing to do and nothing to record — recording it used to
        # overwrite the turn's real outcome with "skipped".
        return {}, None, "", ""
    turn = _read_turn(payload, vault)
    if mode == AUTO:
        if vault is None:
            return {}, "skipped", turn.saved, "no vault to record into"
        _, spool_waiting, spool_aside = _drain_spool(vault)
        session = _record_session(payload)
        turn_key = f"轮次 {str(payload.get('turn_id') or '')[-12:]}"
        rel = _record_rel(vault, payload)
        prompts = turn.prompts or [("（提问未读到：本轮超出会话记录读取预算）" if turn.truncated
                                    else "（目标自动续跑）" if turn.read else "（没有会话记录）")]
        try:
            _append_record(vault, rel, _record_title(payload, rel), session,
                           prompts[0], prompts[-1], turn_key, _record_section(payload, turn))
            notes = []
            # The queue is part of "recorded": a backlog or a damaged file
            # must show in status, not only in a directory nobody lists.
            if spool_waiting:
                notes.append(f"{spool_waiting} spooled record(s) still waiting")
            if spool_aside:
                notes.append(f"{spool_aside} damaged spool file(s) set aside as .corrupt")
            try:
                # the stopping turn is on its page; a turn still missing is
                # found again by the next Stop, so this can only add
                filled = _backfill(vault, payload)
            except Exception as exc:
                filled = f"backfill stopped: {_safe_error(exc)}"
            if filled:
                notes.append(filled)
            try:
                _memory(vault).sync()
            except Exception as exc:  # the page is on disk; the next memory_sync indexes it
                notes.append(f"index not rebuilt: {_safe_error(exc)}")
        except Exception as exc:
            error = _safe_error(exc)
            return {}, "failed", turn.saved, f"{error}; spooled for the next Stop ({_spool(payload, turn, Path(vault), error)})"
        return {}, "recorded", turn.saved, "; ".join(notes)
    if SKIP_RE.search(str(payload.get("last_assistant_message", ""))[-1200:]):
        return {}, "skipped", "", ""
    if turn.saved:
        return {}, "captured", turn.saved, ""
    from obsidian_wiki.memory import recap_max_words

    recap = _memory(vault).recap(max_words=recap_max_words()).strip()
    # The block reason is shown to the model and the user, so it is not a place
    # for an unbounded recap: a long one buries the one instruction that matters
    # ("save the durable findings") under vault context. Trim on characters, and
    # tighter than the session recap — this only has to remind the agent what is
    # open, not hand it the whole vault state.
    if len(recap) > CAPTURE_RECAP_LIMIT:
        recap = recap[: CAPTURE_RECAP_LIMIT - 1].rstrip() + "…"
    reason = CAPTURE_REASON + (f"\n\nCurrent vault context:\n{recap}" if recap else "")
    return {"decision": "block", "reason": reason}, "ok", "", ""


def _auto_sync(vault: Path) -> None:
    from obsidian_wiki.cli import _read_config_value
    from obsidian_wiki.sync import get_remote

    setting = os.environ.get("OBSIDIAN_AUTO_SYNC") or _read_config_value("OBSIDIAN_AUTO_SYNC")
    if setting.strip().lower() in ("0", "false", "off", "no"):
        _record_outcome("Stop", SYNC, vault, "disabled")
        return
    if get_remote(vault) is None:
        _record_outcome("Stop", SYNC, vault, "skipped")
        return

    # The worker is launched with creationflags rather than Start-Process. No
    # shell, extra Node runtime, or task-specific watcher file.
    #
    # DETACHED_PROCESS is deliberately absent. It tells Windows "do not inherit
    # the parent's console", which for a console-subsystem child means "allocate
    # a new one" — and that new one is visible on the desktop. It also overrides
    # CREATE_NO_WINDOW, so the flag that was supposed to prevent the window never
    # took effect. CREATE_NO_WINDOW alone gives the child a hidden console and
    # keeps it out of the parent's job, which is all a background worker needs.
    # `reexec`: under the Codex plugin this hook runs on the base interpreter,
    # where `-m obsidian_wiki.codex_hooks` cannot import the package — the
    # worker died silently and the sync outcome stayed `running`.
    worker = reexec("codex_hooks", "sync-worker", "--vault", str(vault))
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(worker, **kwargs)
    _record_outcome("Stop", SYNC, vault, "running")
    return process


def _sync_settled(vault: Path) -> bool:
    from obsidian_wiki.sync import _git, get_remote

    if get_remote(vault) is None:
        return True
    if _git(vault, "status", "--porcelain").stdout.strip():
        return False
    upstream = _git(vault, "rev-parse", "--abbrev-ref", "@{u}")
    if upstream.returncode != 0:
        return False
    ahead = _git(vault, "rev-list", "--count", "@{u}..HEAD")
    return ahead.returncode == 0 and ahead.stdout.strip() == "0"


def _sync_worker(vault: Path) -> None:
    from obsidian_wiki.cli import _sync_from_hook
    from obsidian_wiki.sync import get_remote

    deadline = time.monotonic() + 360
    delay = 8
    while get_remote(vault) is not None:
        _sync_from_hook(vault, wait=120)
        if _sync_settled(vault):
            _record_outcome("Stop", SYNC, vault, "synced")
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _record_outcome("Stop", SYNC, vault, "failed", "Sync did not settle before the retry deadline")
            return
        time.sleep(min(delay, remaining))
        delay = min(delay * 2, 60)
    _record_outcome("Stop", SYNC, vault, "synced")


def _revive_deferred_activation() -> None:
    """Give a deferred plugin activation a waiter again when its own died.

    `codex-plugin status` calls that schedule `lost`: the waiter lived in the
    job of the Codex that scheduled it and went down with it, so the staged
    render had nobody left to activate it. This hook runs in every new Codex,
    which makes it the one place that can start a waiter again — one that then
    waits out this Codex. A schedule that is fine, or absent, costs one JSON
    read; whatever goes wrong here must not cost the session its recap.
    """
    try:
        from obsidian_wiki import codex_plugin  # a literal import: it imports this module

        codex_plugin.revive_lost_waiter(codex_home())
    except Exception:
        pass


def run(argv: list[str], *, stdin=None, stdout=None) -> int:
    """Protocol entry point. Fail closed for output, open for the session."""
    import argparse

    parser = argparse.ArgumentParser(prog="python -m obsidian_wiki.codex_hooks")
    parser.add_argument("event", choices=[*EVENTS, "sync-worker"])
    parser.add_argument("name", nargs="?", choices=STOP_HOOKS)
    parser.add_argument("--vault", default="")
    args = parser.parse_args(argv)
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    try:
        raw = stdin.read()
        try:
            payload = json.loads(raw or "{}")
            if not isinstance(payload, dict):
                payload = {}
        except (TypeError, json.JSONDecodeError):
            payload = {}
        vault = _resolve_vault(args.vault)
        if args.event == "sync-worker":
            _sync_worker(vault)
            return 0
        if args.event == "SessionStart":
            _revive_deferred_activation()
        disabled_by = {
            "SessionStart": "WIKI_SESSION_RECAP",
            "UserPromptSubmit": "WIKI_PROMPT_RECALL",
            CAPTURE: "WIKI_STOP_CAPTURE",
        }.get(args.name or args.event)
        if disabled_by and os.environ.get(disabled_by, "").strip().lower() in ("0", "false", "off", "no"):
            _record_outcome(args.event, args.name, vault, "disabled")
            return 0
        outcome = source = error = ""
        if args.event == "SessionStart":
            result = _recap(payload, vault)
        elif args.event == "UserPromptSubmit":
            result = _prompt(payload, vault)
        elif args.name == SYNC:
            _auto_sync(vault)
            return 0
        else:
            result, outcome, source, error = _capture(payload, vault)
        if result:
            stdout.write(json.dumps(result, ensure_ascii=False))
        if args.name != SYNC:
            if outcome is None:  # stood down: the turn's first Stop is on record
                return 0
            if not outcome:
                outcome = "skipped" if not result and (
                    args.name == CAPTURE or args.event == "UserPromptSubmit") else "ok"
            # Codex sends `source` with SessionStart (compact after every
            # compaction); it is the only handler whose origin is worth counting.
            if args.event == "SessionStart":
                source = str(payload.get("source") or "")
            _record_outcome(args.event, args.name, vault, outcome, error, source=source)
        return 0
    except Exception as exc:
        try:
            if "vault" in locals():
                event = "Stop" if args.event == "sync-worker" else args.event
                name = SYNC if args.event == "sync-worker" else args.name
                _record_outcome(event, name, vault, "failed", _safe_error(exc))
        except Exception:
            pass
        if os.environ.get("WIKI_HOOK_DEBUG"):
            print(f"obsidian-wiki Codex hook: {exc}", file=sys.stderr)
        return 0


def main() -> None:
    raise SystemExit(run(sys.argv[1:]))


if __name__ == "__main__":
    main()
