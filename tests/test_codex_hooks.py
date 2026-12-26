from __future__ import annotations

import gc
import io
import json
import os
import re
import stat
import subprocess
import sys
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pytest

from obsidian_wiki import codex_hooks as ch


_NO_MCP_SERVER = {"pids": [], "started": {}, "package_written": None, "stale": False, "detail": ""}


@pytest.fixture(autouse=True)
def no_codex_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """`codex-hooks status` asks whether the open Codex can run the plugin's
    hooks and whether its MCP server predates the installed package, and a
    SessionStart revives a deferred activation the machine may have lost; the
    suite must not see the machine it runs on."""
    from obsidian_wiki import codex_plugin

    monkeypatch.setattr(codex_plugin, "codex_processes", lambda: [])
    monkeypatch.setattr(codex_plugin, "stale_mcp", lambda *_args, **_kwargs: dict(_NO_MCP_SERVER))
    monkeypatch.setattr(codex_plugin, "revive_lost_waiter", lambda *_args, **_kwargs: None)


@pytest.fixture(autouse=True)
def block_mode_unless_a_test_names_another(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most of this module pins the `block` contract, which is no longer the
    default: in production the handler records the turn itself and never
    blocks. The tests of that set their own mode, and one pins the default."""
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "block")


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    return tmp_path / "home with spaces"


def _data(home: Path) -> dict:
    return json.loads(ch.settings_path(home).read_text(encoding="utf-8"))


def test_install_registers_four_handlers_and_preserves_unrelated_hooks(home: Path) -> None:
    path = ch.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"other": True, "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}), encoding="utf-8")
    result = ch.install(home)
    assert result["added"] == ["SessionStart", "UserPromptSubmit", "Stop:capture", "Stop:sync"]
    data = _data(home)
    assert data["other"] is True
    assert data["hooks"]["Stop"][0]["hooks"][0]["command"] == "echo mine"
    commands = [entry["command"] for group in data["hooks"]["Stop"][1:] for entry in group["hooks"]]
    assert len(commands) == 2
    assert all("obsidian_wiki.codex_hooks" in command for command in commands)
    assert any(" capture" in command for command in commands)
    assert any(" sync" in command for command in commands)
    assert all(sys.executable in command for command in commands)


def test_install_is_idempotent_and_repairs_only_managed_entries(home: Path) -> None:
    ch.install(home)
    before = _data(home)
    assert ch.install(home)["added"] == []
    assert len(ch.install(home)["already"]) == 4
    assert _data(home) == before
    data = _data(home)
    data["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] = 45
    data["hooks"]["SessionStart"][0]["hooks"][0]["timeoutSec"] = 10
    data["hooks"]["Stop"][0]["hooks"].append({"type": "command", "command": "echo mine"})
    ch.settings_path(home).write_text(json.dumps(data), encoding="utf-8")
    result = ch.install(home)
    assert "SessionStart" in result["updated"]
    assert any(entry["command"] == "echo mine" for entry in _data(home)["hooks"]["Stop"][0]["hooks"])
    assert '"timeout": 45' in Path(result["backup"]).read_text(encoding="utf-8")


def test_only_stop_capture_and_uninstall_preserve_other_handlers(home: Path) -> None:
    ch.install(home)
    assert ch.uninstall(home, only="capture")["removed"] == ["Stop:capture"]
    assert [entry.name for entry in ch.status(home, runtime={"available": False}) if entry.registered] == ["handler", "handler", "sync"]
    assert ch.uninstall(home)["removed"] == ["SessionStart", "UserPromptSubmit", "Stop:sync"]
    assert not ch.settings_path(home).exists() or not _data(home).get("hooks")


@pytest.mark.skipif(sys.version_info < (3, 11), reason="tomllib requires Python 3.11+")
def test_status_requires_codex_runtime_trust_and_does_not_guess_it(home: Path) -> None:
    ch.install(home)
    states = {entry.key: {"trusted_hash": "sha256:" + "a" * 64} for entry in ch.status(home, runtime={"available": False})}
    assert all(entry.trust_status == "untrusted" for entry in ch.status(home, runtime={"available": False}))
    lines = [f"[hooks.state.{json.dumps(key, ensure_ascii=False)}]\ntrusted_hash = '{value['trusted_hash']}'\n"
             for key, value in states.items()]
    ch.config_path(home).write_text("\n".join(lines), encoding="utf-8")
    assert all(entry.trust_status == "unverified" for entry in ch.status(home, runtime={"available": False}))
    key = ch.status(home, runtime={"available": False})[0].key
    runtime = {"available": True, "entries": [{"key": key, "sourcePath": str(ch.settings_path(home).resolve()),
                                              "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}]}
    assert ch.status(home, runtime=runtime)[0].trust_status == "trusted"


def test_status_without_tomllib_defers_to_codex_runtime(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ch.install(home)
    ch.config_path(home).write_text("[hooks.state]\n", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "tomllib", None)
    assert all(entry.trust_status == "untrusted" for entry in ch.status(home, runtime={"available": False}))
    entry = ch.status(home, runtime={"available": False})[0]
    runtime = {"available": True, "entries": [{"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
                                              "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}]}
    assert ch.status(home, runtime=runtime)[0].trust_status == "trusted"


def test_install_uses_real_timeout_and_migrates_only_known_legacy_hooks(home: Path) -> None:
    path = ch.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "node C:\\legacy\\codex-stop-capture.mjs", "timeoutSec": 10},
        {"type": "command", "command": "node C:\\other\\mine.mjs", "timeoutSec": 10},
    ]}]}}), encoding="utf-8")
    result = ch.install(home)
    assert result["migrated"] == ["Stop:capture"]
    assert Path(result["backup"]).is_file()
    entries = [entry for group in _data(home)["hooks"]["Stop"] for entry in group["hooks"]]
    assert any("mine.mjs" in entry["command"] for entry in entries)
    assert not any("codex-stop-capture" in entry["command"] for entry in entries)
    for entry in entries:
        if "obsidian_wiki.codex_hooks" in entry["command"]:
            assert entry["timeout"] in (5, 10)
            assert "timeoutSec" not in entry


def test_status_reports_registration_that_codex_did_not_discover(home: Path) -> None:
    ch.install(home)
    entries = ch.status(home, runtime={"available": True, "entries": []})
    assert all("did not discover" in entry.runtime_error for entry in entries)


def test_windows_command_alias_cannot_leave_a_stale_handler(home: Path) -> None:
    ch.install(home)
    path = ch.settings_path(home)
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data["hooks"]["SessionStart"][0]["hooks"][0]
    entry["commandWindows"] = entry["command"].replace("SessionStart", "obsolete")
    path.write_text(json.dumps(data), encoding="utf-8")
    result = ch.install(home)
    assert "SessionStart" in result["updated"]
    entry = json.loads(path.read_text(encoding="utf-8"))["hooks"]["SessionStart"][0]["hooks"][0]
    assert "commandWindows" not in entry


def test_command_quotes_interpreter_and_vault(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(ch.sys, "executable", str(tmp_path / "python dir" / "python.exe"))
    command = ch._command("Stop", "sync", str(tmp_path / "vault dir"))
    assert '" sync"' not in command
    assert subprocess.list2cmdline([str(tmp_path / "python dir" / "python.exe")]) in command
    assert '"--vault"' not in command
    assert str(tmp_path / "vault dir") in command


def _invoke(event: str, payload: dict, vault: Path, name: str = "") -> tuple[int, dict]:
    output = io.StringIO()
    args = [event, *([name] if name else []), "--vault", str(vault)]
    code = ch.run(args, stdin=io.StringIO(json.dumps(payload)), stdout=output)
    return code, json.loads(output.getvalue() or "{}")


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "index.md").write_text("---\ntitle: Wiki Index\n---\n", encoding="utf-8")
    return vault


def test_session_recap_uses_existing_memory_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "# Vault memory\nhello\n"})())
    code, output = _invoke("SessionStart", {}, vault)
    assert code == 0
    assert output["hookSpecificOutput"]["additionalContext"] == "# Vault memory\nhello"


def test_session_start_revives_a_deferred_activation_whose_waiter_died(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The waiter of a deferred plugin activation lives in the job of the Codex
    that scheduled it and goes down with it; each new Codex's SessionStart is
    where the schedule gets one again. Whatever goes wrong there must not cost
    the session its recap, and no other event asks."""
    from obsidian_wiki import codex_plugin

    vault = _vault(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    recap = lambda _: type("M", (), {"recap": lambda self, **kwargs: "# Vault memory\nhello\n"})()  # noqa: E731
    monkeypatch.setattr(ch, "_memory", recap)
    asked = []
    monkeypatch.setattr(codex_plugin, "revive_lost_waiter", lambda home=None: asked.append(home))
    code, output = _invoke("SessionStart", {}, vault)
    assert code == 0 and output["hookSpecificOutput"]["additionalContext"] == "# Vault memory\nhello"
    assert asked == [ch.codex_home()]

    def exploding(home=None):
        raise RuntimeError("the record is unreadable")

    monkeypatch.setattr(codex_plugin, "revive_lost_waiter", exploding)
    code, output = _invoke("SessionStart", {}, vault)
    assert code == 0 and output["hookSpecificOutput"]["additionalContext"] == "# Vault memory\nhello"

    asked.clear()
    monkeypatch.setattr(codex_plugin, "revive_lost_waiter", lambda home=None: asked.append(home))
    monkeypatch.setattr(ch, "_prompt", lambda _payload, _vault: None)
    assert _invoke("UserPromptSubmit", {"prompt": "x"}, vault)[0] == 0
    assert asked == []


def test_prompt_includes_raw_and_fallback_and_never_invents_a_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: "- [[_raw/evidence]] — 原始证据")
    code, output = _invoke("UserPromptSubmit", {"prompt": "中文提问"}, vault)
    assert code == 0
    assert "_raw/evidence" in output["hookSpecificOutput"]["additionalContext"]
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: "")
    monkeypatch.setattr("obsidian_wiki.graphrag.query", lambda *args, **kwargs: {"candidates": [{"page": "concepts/evidence.md", "score": 4, "summary": "摘要"}]})
    _, output = _invoke("UserPromptSubmit", {"prompt": "中文提问"}, vault)
    # `recall_brief` abstained (score gate on title/tags/summary), and `query`
    # ranks on the body where common words match everything: a 4 is noise.
    assert "concepts/evidence" not in output["hookSpecificOutput"]["additionalContext"]
    assert "memory_search" in output["hookSpecificOutput"]["additionalContext"]
    monkeypatch.setattr("obsidian_wiki.graphrag.query", lambda *args, **kwargs: {"candidates": [{"page": "concepts/evidence.md", "score": 12, "summary": "摘要"}]})
    _, output = _invoke("UserPromptSubmit", {"prompt": "中文提问"}, vault)
    assert "concepts/evidence" in output["hookSpecificOutput"]["additionalContext"]
    monkeypatch.setattr("obsidian_wiki.graphrag.query", lambda *args, **kwargs: {"candidates": []})
    _, output = _invoke("UserPromptSubmit", {"prompt": "不存在"}, vault)
    assert "memory_search" in output["hookSpecificOutput"]["additionalContext"]


def test_prompt_fallback_truncates_long_summaries_so_the_rule_survives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The fallback path has the same output ceiling as `recall_brief`.

    `additionalContextLimit` for this hook is 900 characters and the host
    silently truncates past it. `recall_brief` budgets itself; the `graphrag`
    fallback used to splice each candidate's whole summary in, so one long
    summary pushed `EVIDENCE_RULE` — the instruction that makes the agent
    search at all — off the end. That is the one line the user's "always search
    the vault first" requirement depends on.
    """
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: "")
    long_summary = "很长的摘要" * 200  # far past any per-line budget
    monkeypatch.setattr(
        "obsidian_wiki.graphrag.query",
        lambda *args, **kwargs: {"candidates": [
            {"page": f"concepts/p{i}.md", "score": 20, "summary": long_summary} for i in range(4)
        ]},
    )

    _, output = _invoke("UserPromptSubmit", {"prompt": "中文提问"}, vault)
    context = output["hookSpecificOutput"]["additionalContext"]

    assert context.endswith(ch.EVIDENCE_RULE), "the search instruction was truncated"
    assert len(context) <= 900, f"additionalContext is {len(context)} chars; the host cuts at 900"
    assert context.count("…") == 4, "each long summary should be elided once"


def test_prompt_fallback_fits_four_medium_summaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The real failure: no single summary was long, the block still overflowed.

    Four summaries of ~170 chars each cleared the old per-line budget of ~169
    and summed to 1037 against the 900 limit. The host cut the tail — which is
    where `EVIDENCE_RULE` lives. The budget has to be taken on the assembled
    text, not estimated per line.
    """
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: "")
    medium = "中等长度的摘要" * 24  # ~168 chars: under the old per-line budget
    monkeypatch.setattr(
        "obsidian_wiki.graphrag.query",
        lambda *args, **kwargs: {"candidates": [
            {"page": f"concepts/p{i}.md", "score": 20, "summary": medium} for i in range(4)
        ]},
    )

    _, output = _invoke("UserPromptSubmit", {"prompt": "中文提问"}, vault)
    context = output["hookSpecificOutput"]["additionalContext"]

    assert len(context) <= 900, f"additionalContext is {len(context)} chars"
    assert context.endswith(ch.EVIDENCE_RULE), "the search instruction was truncated"


def test_prompt_fallback_refuses_noise_that_recall_brief_already_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`score > 0` made the fallback a noise channel.

    `recall_brief` abstains below 7 on title/tags/summary because one shared
    word is a coincidence. The fallback then ranked the same prompt on body
    text and returned everything above zero — so "help me write a python
    script" pulled in pages at 6.8 and 6.4, one shared word each. Lexical
    search cannot tell "I want to write Python" from "a Python pitfall", so a
    genuine two-word match at 10 still goes through and the agent decides;
    the gate only has to keep out the coincidences.
    """
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: "")
    monkeypatch.setattr(
        "obsidian_wiki.graphrag.query",
        lambda *args, **kwargs: {"candidates": [
            {"page": "concepts/noise.md", "score": 6.9, "summary": "一个共享词"},
            {"page": "concepts/also-noise.md", "score": 5.0, "summary": "另一个共享词"},
        ]},
    )

    _, output = _invoke("UserPromptSubmit", {"prompt": "help me write a python script"}, vault)
    context = output["hookSpecificOutput"]["additionalContext"]

    assert context == ch.NO_HIT_HINT
    assert "noise" not in context


def test_prompt_refuses_a_page_that_only_shares_chinese_function_bigrams(tmp_path: Path) -> None:
    """The clue the owner saw under a message: "我要的是完全无提示+一定沉淀"
    named a page about a prompt queue, through 我要/的是/完全/一定 — function
    words and the junctions around them. Both paths read their terms from
    one table now: the page scored 20 with recall and 10 with the lexical
    query on five function bigrams, and clears neither gate on its own
    topic."""
    vault = _vault(tmp_path)
    queue = vault / "concepts" / "prompt-queue.md"
    queue.parent.mkdir()
    queue.write_text(
        "---\ntitle: 消息排队\nsummary: 我要的是完全按顺序弹出。\ntags: [queue]\n---\n正文。\n",
        encoding="utf-8")
    (vault / "concepts" / "silent-record.md").write_text(
        "---\ntitle: Stop 钩子无感实录\nsummary: 钩子自己写入，完全无提示、一定沉淀。\ntags: [hooks]\n---\n正文。\n",
        encoding="utf-8")
    from obsidian_wiki.graphrag import query

    _, output = _invoke("UserPromptSubmit", {"prompt": "我要的是完全无提示+一定沉淀"}, vault)
    lines = [line for line in output["hookSpecificOutput"]["additionalContext"].splitlines() if line.startswith("- [[")]
    # the lexical fallback on its own, above the same 7 the clue path asks for
    ranked = query(vault, "我要的是完全无提示+一定沉淀", top_n=4, max_should_read=2, explain=True)
    passing = [str(candidate["page"]) for candidate in ranked["candidates"] if float(candidate["score"]) >= 7.0]

    assert [line[4:].split("]]")[0] for line in lines] == ["concepts/silent-record"]
    assert passing == ["concepts/silent-record.md"]
    assert {"word": "我要", "why": "a stop word"} in ranked["explain"]["terms"]["dropped"]


def test_prompt_tops_up_a_precise_recall_with_the_lexical_query(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`recall_brief` names the one page that clearly matches; the lexical
    query names a broader four at the same gate. The clue used to take one
    path or the other, so a prompt that recalled one page got one lead while
    an abstaining prompt got four. Merge them: the precise hit first, the
    query's other pages behind it, none repeated, noise still refused."""
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief",
                        lambda *args, **kwargs: "- [[concepts/right]] — 最准的那页")
    monkeypatch.setattr(
        "obsidian_wiki.graphrag.query",
        lambda *args, **kwargs: {"candidates": [
            {"page": "concepts/right.md", "score": 40, "summary": "重复的那页"},
            {"page": "concepts/second.md", "score": 12, "summary": "第二页"},
            {"page": "concepts/third.md", "score": 9, "summary": "第三页"},
            {"page": "concepts/noise.md", "score": 6.9, "summary": "一个共享词"},
            {"page": "concepts/fourth.md", "score": 8, "summary": "第四页"},
        ]},
    )

    _, output = _invoke("UserPromptSubmit", {"prompt": "Codex插件重启后钩子没生效怎么办"}, vault)
    context = output["hookSpecificOutput"]["additionalContext"]
    lines = [line for line in context.splitlines() if line.startswith("- [[")]

    assert [line[4:].split("]]")[0] for line in lines] == [
        "concepts/right", "concepts/second", "concepts/third", "concepts/fourth"]
    assert lines[0] == "- [[concepts/right]] — 最准的那页", "a line that fits is not trimmed"
    assert "noise" not in context and len(context) <= 900 and context.endswith(ch.EVIDENCE_RULE)


def test_recap_is_trimmed_on_characters_not_only_on_words(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The recap's word budget is not a character budget.

    `word_count` counts each CJK character as one word, so 500 words of Chinese
    is ~500 characters while 500 words of English is ~2500 — close to the
    3000-character ceiling, and past it for a recap that is mostly identifiers
    and paths. The host silently truncates at that ceiling, and the tail is the
    open-threads and recent-activity part an agent needs most.
    """
    vault = _vault(tmp_path)
    long_recap = "word " * 1200  # past the character ceiling many times over
    monkeypatch.setattr(
        ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: long_recap})()
    )

    _, output = _invoke("SessionStart", {}, vault)
    context = output["hookSpecificOutput"]["additionalContext"]

    assert len(context) <= ch.RECAP_CHAR_LIMIT
    assert context.endswith("…")


def test_capture_reason_keeps_the_instruction_loudest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The block reason is a message, not context: the instruction must dominate.

    It used to carry the whole vault recap. A long one buried "save the durable
    findings" under open threads and recent activity — the one line the user's
    "always capture at the end of a session" requirement depends on.
    """
    vault = _vault(tmp_path)
    long_recap = "word " * 1200
    monkeypatch.setattr(
        ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: long_recap})()
    )

    _, output = _invoke("Stop", {"last_assistant_message": "Found a durable fix."}, vault, "capture")
    reason = output["reason"]

    assert output["decision"] == "block"
    assert reason.startswith(ch.CAPTURE_REASON), "the instruction must come first"
    assert len(reason) <= len(ch.CAPTURE_REASON) + ch.CAPTURE_RECAP_LIMIT + 40


def test_capture_skip_reentry_and_prefix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    _, output = _invoke("Stop", {"last_assistant_message": "Found a durable fix."}, vault, "capture")
    assert output["decision"] == "block" and "wiki-capture" in output["reason"]
    assert _invoke("Stop", {"stop_hook_active": True}, vault, "capture")[1] == {}
    assert _invoke("Stop", {"last_assistant_message": "SKIP: 本次只有寒暄"}, vault, "capture")[1] == {}
    assert _invoke("Stop", {"last_assistant_message": "SKIP_DIRS must not trigger skip"}, vault, "capture")[1]["decision"] == "block"


@pytest.mark.parametrize(
    "message,skips,label",
    [
        ("已沉淀：新建页 X。\n\nSKIP: 本轮无新知识", True, "the template's own shape"),
        ("SKIP: <原因>", True, "the template verbatim"),
        ("本轮无沉淀价值\nSKIP: 只是修了个 typo", True, "after a Chinese sentence"),
        ("结论已保存。\n\nSKIP：全角冒号", True, "full-width colon"),
        ("  SKIP: 缩进的声明", True, "indented"),
        ("沉淀完成。\n- SKIP: 列表项里的声明", True, "inside a list item"),
        ("跳过：本次无需沉淀", True, "Chinese 跳过 with a colon"),
        ("完成。", False, "plain ending"),
        ("我跳过了测试。", False, "跳过 in prose, no colon"),
        ("skip the tests and ship it", False, "lowercase skip in prose"),
        ("The SKIP button is greyed out", False, "SKIP mid-sentence"),
        ("不要 skip 这一步", False, "skip mid-sentence"),
        ("skipped 3 tests", False, "past tense"),
        ("SKIP_DIRS must not trigger skip", False, "an identifier that starts with SKIP"),
    ],
)
def test_capture_skip_recognises_the_template_and_refuses_prose(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, message: str, skips: bool, label: str
) -> None:
    """`SKIP: <reason>` is what CAPTURE_REASON tells the agent to write.

    The regex used to require the reason to open with 本次/knowledge/沉淀/capture,
    so `SKIP: 本轮无沉淀价值` — and the template's own `SKIP: <原因>` — were
    ignored and the hook blocked again on a turn that had nothing to save.
    Fourteen real shapes; a colon is what makes it a declaration.
    """
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())

    result = _invoke("Stop", {"last_assistant_message": message}, vault, "capture")[1]

    assert (result == {}) is skips, f"{label}: {result}"


_EPOCH = 1797951007  # `task_started` carries the turn's start as epoch seconds


def _rollout(tmp_path: Path, *entries: dict) -> Path:
    """A rollout as codex-cli 0.179 writes it: one JSON object per line."""
    path = tmp_path / "rollout.jsonl"
    path.write_text("".join(
        json.dumps({"timestamp": "2026-12-22T21:30:07.000Z", **body}, ensure_ascii=False) + "\n"
        for body in entries), encoding="utf-8")
    return path


def _turn(turn_id: str, *items: dict, started: int = _EPOCH) -> list[dict]:
    """`task_started` + `turn_context` + the turn's items, in rollout order."""
    return [{"type": "event_msg", "payload": {"type": "task_started", "turn_id": turn_id, "started_at": started}},
            {"type": "turn_context", "payload": {"turn_id": turn_id}}, *items]


def _previous(turn_id: str, *items: dict, started: int = _EPOCH) -> list[dict]:
    return [*_turn(turn_id, *items, started=started),
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": turn_id}}]


def _cut(turn_id: str, *items: dict, started: int = _EPOCH) -> list[dict]:
    """A turn Codex was closed in the middle of: it begins, and it never ends."""
    return _turn(turn_id, *items, started=started)


def _mcp(turn_id: str, tool: str, *, status: str = "completed", server: str = "wiki-memory",
         error: bool = False, written: str = "") -> dict:
    result = {"isError": error}
    if written:
        result["structuredContent"] = {"path": written}
    return {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": turn_id, "item": {
        "type": "McpToolCall", "server": server, "tool": tool, "status": status, "result": result}}}


def _command(text: str) -> dict:
    return {"type": "response_item", "payload": {"type": "function_call", "name": "exec_command",
                                                 "arguments": json.dumps({"cmd": text})}}


def _patch(turn_id: str, *paths: str) -> dict:
    return {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": turn_id, "item": {
        "type": "FileChange", "status": "completed",
        "changes": {changed: {"type": "update"} for changed in paths}}}}


def _stop(transcript: Path, **extra) -> dict:
    payload = {"last_assistant_message": "Done.", "turn_id": "turn-new", "transcript_path": str(transcript),
               "session_id": "01a2786a-07e5-74a3-83d7-d0c91ed20760"}
    payload.update(extra)
    return payload


def test_capture_stands_down_when_the_stopping_turn_already_wrote_through_wiki_memory(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The gate blocked every turn once more even after a successful
    `memory_write`, and each block is a round trip with the whole context. The
    rollout names the turn's own MCP write. A compaction inside the turn
    re-emits `turn_context` with the same id; it is not the turn's boundary."""
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    transcript = _rollout(
        tmp_path,
        *_previous("turn-old", _mcp("turn-old", "memory_read")),
        *_turn("turn-new", _mcp("turn-new", "memory_write"), {"type": "compacted"},
               {"type": "turn_context", "payload": {"turn_id": "turn-new"}}))

    assert _invoke("Stop", _stop(transcript), vault, "capture")[1] == {}
    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record["source"]) == ("captured", "transcript")


@pytest.mark.parametrize(
    "old, new, without, label",
    [
        ([_mcp("turn-old", "memory_write")], [], {}, "the previous turn's write"),
        ([], [_mcp("turn-new", "memory_write", status="failed", error=True)], {}, "a failed write"),
        ([], [_mcp("turn-new", "memory_write", error=True)], {}, "completed but isError"),
        ([], [_mcp("turn-new", "memory_write", server="another-wiki")], {}, "another MCP server"),
        ([], [_mcp("turn-new", "memory_read"), _mcp("turn-new", "memory_sync")], {}, "a read and a sync"),
        ([], [_mcp("turn-new", "memory_write")], {"transcript_path": ""}, "no transcript in the payload"),
        ([], [_mcp("turn-new", "memory_write")], {"turn_id": ""}, "no turn id"),
        ([], [_mcp("turn-new", "memory_write")], {"transcript_path": "<dir>"}, "the transcript path is a directory"),
    ],
)
def test_capture_still_blocks_without_a_write_by_the_stopping_turn(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        old: list, new: list, without: dict, label: str) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    transcript = _rollout(tmp_path, *_previous("turn-old", *old), *_turn("turn-new", *new))
    payload = _stop(transcript, **without)
    if without.get("transcript_path") == "<dir>":
        payload["transcript_path"] = str(tmp_path)

    assert _invoke("Stop", payload, vault, "capture")[1]["decision"] == "block", label
    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record.get("source", "")) == ("ok", ""), label


def test_capture_counts_apply_patch_only_to_a_vault_page(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())

    for path, label in ((tmp_path / "elsewhere.md", "a page outside the vault"),
                        (vault / "hot.md", "a file memory_sync rebuilds")):
        transcript = _rollout(tmp_path, *_turn("turn-new", _patch("turn-new", str(path))))
        assert _invoke("Stop", _stop(transcript), vault, "capture")[1]["decision"] == "block", label
    transcript = _rollout(tmp_path, *_turn("turn-new", _patch("turn-new", str(vault / "concepts" / "finding.md"))))

    assert _invoke("Stop", _stop(transcript), vault, "capture")[1] == {}
    assert ch._health(home, vault)["Stop:capture"]["source"] == "transcript"


def test_capture_counts_a_page_a_command_of_the_turn_wrote_in_place(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A long page is edited by a script, not by `memory_write`. The page must
    have changed since the turn began and a command of the turn must name the
    file: two Codex threads write to one vault, and while one only searched
    the other saved three pages into it, so the change alone proves nothing."""
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    page = vault / "concepts" / "finding.md"
    page.parent.mkdir()
    page.write_text("---\ntitle: Finding\n---\n", encoding="utf-8")
    payload = _stop(_rollout(tmp_path, *_turn(
        "turn-new", _command("$p = 'concepts/finding.md'; Set-Content -LiteralPath $p -Value body"))))
    fresh, stale = _EPOCH + 30, _EPOCH - 3600

    os.utime(page, (stale, stale))
    assert _invoke("Stop", payload, vault, "capture")[1]["decision"] == "block", "named, but not written this turn"
    os.utime(page, (fresh, fresh))
    assert _invoke("Stop", payload, vault, "capture")[1] == {}
    assert ch._health(home, vault)["Stop:capture"]["source"] == "vault"

    os.utime(page, (stale, stale))
    assert _invoke("Stop", payload, vault, "capture")[1]["decision"] == "block", "another thread's page is not named"
    hot = _stop(_rollout(tmp_path, *_turn("turn-new", _command("Set-Content hot.md takeaways"))))
    assert _invoke("Stop", hot, vault, "capture")[1]["decision"] == "block", "a rebuilt index is not a capture"


def test_the_turn_before_is_not_read_as_part_of_the_stopping_turn(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Read backwards, a turn's body comes before its name: its own
    `task_started` is its oldest line. A scan that stops at the previous
    turn's `turn_context` has already read that turn's body — its prompts,
    and its commands. A real record listed ten questions in one section,
    nine of them asked in earlier turns; and a command of an earlier turn
    naming a page another thread then changed passed for this agent's own
    write, letting the turn through unsaved."""
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    page = vault / "concepts" / "touched.md"
    page.parent.mkdir()
    page.write_text("---\ntitle: Touched\n---\n", encoding="utf-8")
    os.utime(page, (_EPOCH + 30, _EPOCH + 30))  # changed after the stopping turn began, by someone else
    transcript = _rollout(tmp_path, *_previous(
        "turn-old", _user("上一轮的提问"), _assistant("上一轮的回复"),
        _command("Set-Content concepts/touched.md earlier")), *_turn("turn-new", _user("这一轮的提问")))

    assert _invoke("Stop", _stop(transcript), vault, "capture")[1]["decision"] == "block"

    turn = ch._read_turn(_stop(transcript), vault)
    assert turn.prompts == ["这一轮的提问"] and turn.commands == [] and turn.started == _EPOCH


def test_capture_reads_the_transcript_from_its_end_within_a_budget(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    filler = [{"type": "event_msg", "payload": {"type": "token_count", "info": "x" * 90}}] * 400
    transcript = _rollout(tmp_path, *_turn("turn-new", _mcp("turn-new", "memory_write"), *filler))
    assert transcript.stat().st_size > 4096
    sizes: list[int] = []
    read_block = ch._read_block

    def counted(path: Path, start: int, end: int) -> bytes:
        sizes.append(end - start)
        return read_block(path, start, end)

    monkeypatch.setattr(ch, "_read_block", counted)
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_LIMIT", 4096)
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_CAP", 4096)  # the second pass has its own test

    # The write sits before the budget: unseen, so the gate is unchanged —
    # and the file was read from its end only, never whole.
    assert _invoke("Stop", _stop(transcript), vault, "capture")[1]["decision"] == "block"
    assert 0 < sum(sizes) <= 4096


def test_a_turn_longer_than_the_scan_budget_is_recorded_as_truncated_not_as_unprompted(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A turn whose beginning sits above the scan budget is read from its end
    only. The record must say the prompt was not reached — not claim the turn
    ran on its own ("目标自动续跑"): that line is a statement about the user, and
    here it would be false. Within the budget the same turn reads whole."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"sync": lambda self: None})())
    filler = [{"type": "event_msg", "payload": {"type": "token_count", "info": "x" * 90}}] * 400
    transcript = _rollout(tmp_path, *_turn("turn-new", _user("写不进去是啥？"), *filler))
    assert transcript.stat().st_size > 4096
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_LIMIT", 4096)
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_CAP", 4096)  # no second pass can reach the start
    turn = ch._read_turn(_stop(transcript), vault)
    assert turn.truncated is True and turn.prompts == []
    section = ch._record_section(_stop(transcript), turn)
    assert "读取预算" in section and "目标自动续跑" not in section
    assert ch._capture(_stop(transcript), vault)[1] == "recorded"
    page = (vault / ch._record_rel(vault, _stop(transcript))).read_text(encoding="utf-8")
    assert "读取预算" in page and "目标自动续跑" not in page
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_LIMIT", 10_000_000)
    turn = ch._read_turn(_stop(transcript), vault)
    assert turn.truncated is False and turn.prompts == ["写不进去是啥？"]


def test_a_long_turn_gets_one_more_read_up_to_the_cap_before_it_is_called_truncated(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Between the budget and the cap the turn is simply read: a second pass
    goes as far back as the cap, meets the turn's own start, and the prompt
    is recorded. Only past the cap does the record say it was not reached."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    filler = [{"type": "event_msg", "payload": {"type": "token_count", "info": "x" * 90}}] * 60
    transcript = _rollout(tmp_path, *_turn("turn-new", _user("写不进去是啥？"), *filler))
    assert 4096 < transcript.stat().st_size < 16384
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_LIMIT", 4096)
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_CAP", 16384)
    turn = ch._read_turn(_stop(transcript), vault)
    assert turn.truncated is False and turn.prompts == ["写不进去是啥？"]
    monkeypatch.setattr(ch, "TRANSCRIPT_SCAN_CAP", 4096)
    turn = ch._read_turn(_stop(transcript), vault)
    assert turn.truncated is True and turn.prompts == []


def test_tail_lines_yield_every_complete_line_newest_first_across_blocks(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = ["短 line 一", "b", "a much longer line with spaces and punctuation .",
             '{"json":"line"}', "x" * 50, "last"]
    path = tmp_path / "rollout.jsonl"
    expected = [line.encode("utf-8") for line in reversed(lines)]

    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    assert list(ch._tail_lines(path, 100_000)) == expected
    monkeypatch.setattr(ch, "TRANSCRIPT_BLOCK", 7)  # every boundary falls inside a line
    assert list(ch._tail_lines(path, 100_000)) == expected
    path.write_bytes("\n".join(lines).encode("utf-8"))  # no newline after the last line
    assert list(ch._tail_lines(path, 100_000)) == expected


@pytest.mark.parametrize("outcome", ["captured", "recorded"])
def test_status_counts_a_turn_the_gate_let_through_as_healthy(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture, outcome: str) -> None:
    from argparse import Namespace

    from obsidian_wiki.cli import cmd_codex_hooks

    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    entries = ch.status(home, runtime={"available": False})
    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {
        "available": True, "entries": [
            {"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
             "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}
            for entry in entries
        ],
    })
    _codex_config(home, "mcp_optional_startup_grace_ms = 0\n" + _WIKI_MCP_TABLE)
    for entry in entries:
        name = "" if entry.event != "Stop" else entry.name
        if name == "capture":
            ch._record_outcome("Stop", name, vault, outcome, source="transcript", home=home)
        else:
            ch._record_outcome(entry.event, name, vault, "ok", home=home)

    assert cmd_codex_hooks(Namespace(hooks_action="status", json=False, pretty=False, vault="")) == 0
    capture_line = next(line for line in capsys.readouterr().out.splitlines() if "capture" in line)
    assert capture_line.startswith("ok ") and f"last={outcome}" in capture_line and "(transcript)" in capture_line
    # When it was written: `last=recorded` on its own reads as alive an hour later.
    assert re.search(rf"last={outcome} \d\d:\d\d \(transcript\)", capture_line)


def test_clock_names_today_by_hour_and_an_older_day_by_its_date() -> None:
    from datetime import timedelta

    from obsidian_wiki import cli

    now = datetime.now().astimezone()
    assert cli._clock(now.isoformat()) == now.strftime("%H:%M")
    old = now - timedelta(days=2)
    assert cli._clock(old.isoformat()) == old.strftime("%m-%d %H:%M")
    assert cli._clock("not a time") == ""


def test_health_records_name_the_processes_above_the_hook_and_whose_hook_it_is(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`codex-plugin status` reads "the open Codex ran a plugin hook after the
    newer entry appeared" from the health file, so a record names the processes
    above the hook and whether the plugin's own hook wrote it; `outcomes_after`
    hands back the records from a moment on, oldest first. The real ancestry is
    asked of the OS: the first parent is the one Python reports."""
    from datetime import timedelta

    home, vault = tmp_path / "home with spaces", tmp_path / "vault"
    if os.name == "nt" or Path("/proc").exists():
        assert ch._process_ancestors(limit=1) == [os.getppid()]
        assert len(ch._process_ancestors(limit=3)) >= 1
    monkeypatch.setattr(ch, "_process_ancestors", lambda limit=4: [4242, 17164])
    monkeypatch.setenv("PLUGIN_ROOT", "C:/cache/entry")
    before = datetime.now(timezone.utc)
    ch._record_outcome("UserPromptSubmit", "", vault, "ok", home=home)
    monkeypatch.delenv("PLUGIN_ROOT")
    ch._record_outcome("Stop", ch.CAPTURE, vault, "recorded", home=home)
    stored = ch._health(home, vault)
    assert stored["UserPromptSubmit:handler"]["ancestors"] == [4242, 17164]
    assert stored["UserPromptSubmit:handler"]["plugin"] is True
    assert stored["Stop:capture"]["plugin"] is False
    shown = ch._with_outcomes([ch.HookStatus("UserPromptSubmit", "handler", True, True, "trusted")], home, vault)[0]
    assert shown.outcome == "ok" and shown.outcome_pids == [4242, 17164]
    found = ch.outcomes_after(before - timedelta(seconds=1), home)
    assert [(item["handler"], item["outcome"], item["plugin"], item["ancestors"]) for item in found] == [
        ("UserPromptSubmit:handler", "ok", True, [4242, 17164]),
        ("Stop:capture", "recorded", False, [4242, 17164]),
    ]
    assert ch.outcomes_after(datetime.now(timezone.utc) + timedelta(seconds=5), home) == []


@pytest.mark.skipif(os.name == "nt", reason="the Windows branch asks the kernel directly")
def test_parent_pid_falls_back_to_ps_where_there_is_no_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    """macOS has no /proc: the first parent is Python's own answer, the ones
    above come from `ps`. Without it a hook record there never names the Codex
    that ran it, and a trust re-approved in the client could not be proven."""
    seen = []

    def fake_run(arguments, **_kwargs):
        seen.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, stdout=" 4242\n", stderr="")

    monkeypatch.setattr(ch.subprocess, "run", fake_run)
    assert ch._parent_pid(999_999_999) == 4242  # no /proc entry: `ps` answers
    assert seen == [["ps", "-o", "ppid=", "-p", "999999999"]]
    assert ch._parent_pid(os.getpid()) == os.getppid() and seen == [["ps", "-o", "ppid=", "-p", "999999999"]]


def test_a_broken_ancestry_lookup_does_not_take_the_record_down(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ancestry is a diagnostic. On the macOS CI the `ps` fallback met a
    test's stubbed `subprocess.Popen`; the exception fell through
    `_record_outcome`'s last `except` and the `Stop:sync` record was never
    written. A record lost to a diagnostic is the wrong trade."""
    home, vault = tmp_path / "home", tmp_path / "vault"
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))

    def broken(limit: int = 4) -> list[int]:
        raise RuntimeError("ps broke")

    monkeypatch.setattr(ch, "_process_ancestors", broken)
    ch._record_outcome("Stop", ch.SYNC, vault, "running")
    record = ch._health(home, vault)["Stop:sync"]
    assert record["outcome"] == "running" and record["ancestors"] == []


def _auto(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "auto")


def _user(text: str) -> dict:
    return {"type": "response_item",
            "payload": {"role": "user", "content": [{"type": "input_text", "text": text}]}}


def _assistant(text: str) -> dict:
    return {"type": "response_item", "payload": {"type": "message", "role": "assistant",
                                                 "content": [{"type": "output_text", "text": text}]}}


def _backfill_clock(monkeypatch: pytest.MonkeyPatch, now: Optional[float] = None) -> int:
    """Pin the clock the backfill window is measured against, and return a
    turn start on the same vault day as the page the test will read.

    A start fixed at one date stops being "today" when the clock passes
    midnight UTC: with `_EPOCH` (the 22nd, 14:50 UTC) this suite was green
    at 23:40 and red at 00:03, because the backfilled turn went to the
    page of its own day."""
    noon = int(datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0).timestamp())
    monkeypatch.setattr(ch, "_now", lambda: now if now is not None else noon + 1200)
    return noon - 600


def _record_page(vault: Path, session: str = "01a2786a-07e5-74a3-83d7-d0c91ed20760") -> Path:

    """Today's record page of *session*, named by the rule the hook itself uses."""
    return vault / ch._record_rel(vault, {"session_id": session})


def test_stop_capture_defaults_to_recording_the_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """`auto` unless the environment or the global config names another mode;
    the old off-spellings still switch it off."""
    from obsidian_wiki import cli

    monkeypatch.delenv("WIKI_STOP_CAPTURE", raising=False)
    monkeypatch.setattr(cli, "_read_config_value", lambda key: "")
    assert ch._stop_mode() == "auto"
    monkeypatch.setattr(cli, "_read_config_value", lambda key: "block" if key == "WIKI_STOP_CAPTURE" else "")
    assert ch._stop_mode() == "block"
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "0")
    assert ch._stop_mode() == "off"
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "something-else")
    assert ch._stop_mode() == "auto"


def test_auto_mode_records_the_turn_and_shows_nothing(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The owner's two requirements at once: nothing appears in the
    conversation, and the turn is in the vault. The record keeps what was
    asked, what was answered, what changed and what the agent saved itself;
    what Codex puts in the user's seat (a hook's own reminder) is not a
    prompt. The turn before it is three days old and on no page: history,
    not a gap, so it is left alone."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    changed = [str(vault / "concepts" / "a.md"), str(tmp_path / "src" / "cli.py")]
    transcript = _rollout(tmp_path, *_previous("turn-old", started=_EPOCH - 3 * 86400), *_turn(
        "turn-new",
        _user("重启了，验证下"),
        _user('<hook_prompt hook_run_id="stop:11">结束前必须按 wiki-capture 规则检查并保存</hook_prompt>'),
        _patch("turn-new", *changed),
        _mcp("turn-new", "memory_write", written="concepts/saved.md"),
        _mcp("turn-new", "memory_read"),
        _mcp("turn-old", "memory_search"),
    ))
    payload = _stop(transcript, session_id="01a2786a-07e5-74a3-83d7-d0c91ed20760",
                    last_assistant_message="重启验证：通过。\n\n- 四钩子 trusted")
    output = io.StringIO()

    code = ch.run(["Stop", "capture", "--vault", str(vault)], stdin=io.StringIO(json.dumps(payload)), stdout=output)

    assert code == 0 and output.getvalue() == ""
    page = _record_page(vault)
    text = page.read_text(encoding="utf-8")
    assert "category: _raw" in text and "first_prompt: >-\n  重启了，验证下" in text
    assert text.count("**提问**：") == 1 and "hook_prompt" not in text
    assert "> 重启验证：通过。 - 四钩子 trusted" in text
    assert all(f"`{path}`" in text for path in changed)
    assert "**代理已沉淀**：\n- `concepts/saved.md`" in text
    assert "wiki-memory/memory_read ×1、wiki-memory/memory_write ×1" in text and "memory_search" not in text
    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record["source"], record["error"]) == ("recorded", "transcript", "")
    assert "API_WRITE" in (vault / "log.md").read_text(encoding="utf-8")


def test_auto_mode_appends_each_turn_and_ignores_a_repeated_stop(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    transcript = tmp_path / "rollout.jsonl"
    first = _rollout(tmp_path, *_turn("turn-new", _user("第一个问题")))
    assert _invoke("Stop", _stop(first, last_assistant_message="第一个回答"), vault, "capture") == (0, {})
    transcript.write_text(transcript.read_text(encoding="utf-8") + "".join(
        json.dumps(body) + "\n" for body in [
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-new"}},
            *_turn("turn-next", _user("第二个问题")),
        ]), encoding="utf-8")
    second = _stop(transcript, turn_id="turn-next", last_assistant_message="第二个回答")
    assert _invoke("Stop", second, vault, "capture") == (0, {})

    page = _record_page(vault)
    text = page.read_text(encoding="utf-8")
    assert text.count("## ") == 2 and text.index("第一个问题") < text.index("第二个问题")
    # The owner's words stay in the body and in `first_prompt`, never in the
    # summary: a summary carrying them ranked the record above the concept
    # pages for every follow-up on the same subject.
    front = text.split("---\n", 2)[1]
    assert "共 2 轮" in front and "第一个问题" not in front.split("first_prompt")[0]
    assert "first_prompt: >-\n  第一个问题" in front and "tags: [会话实录, 自动记录]" in front
    created = re.search(r"^created: (.+)$", text, re.M).group(1)
    assert _invoke("Stop", second, vault, "capture") == (0, {})  # the same Stop again
    assert page.read_text(encoding="utf-8") == text
    assert re.search(r"^created: (.+)$", page.read_text(encoding="utf-8"), re.M).group(1) == created


def test_auto_mode_records_the_reply_when_there_is_no_transcript(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    payload = {"session_id": "01a2786a-07e5-74a3-83d7-d0c91ed20760", "turn_id": "turn-new",
               "transcript_path": "", "last_assistant_message": "只有回复"}

    assert _invoke("Stop", payload, vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert "（没有会话记录，提问未录到）" in text and "> 只有回复" in text
    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record.get("source", "")) == ("recorded", "")


def test_auto_mode_names_a_goal_continuation_as_what_it_is(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_turn(
        "turn-new", _user('<codex_internal_context source="goal">Continue working toward the goal.</codex_internal_context>')))

    assert _invoke("Stop", _stop(transcript, last_assistant_message="继续"), vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert "**提问**：（目标自动续跑，无新提问）" in text and "codex_internal_context" not in text


def test_auto_mode_spools_a_record_the_vault_refused_and_writes_it_at_the_next_stop(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A vault that cannot be written is no reason to show anything either:
    the turn's record waits under CODEX_HOME and the next Stop writes it,
    oldest first. Only `codex-hooks status` shows the failure."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    first = _rollout(tmp_path, *_turn("turn-new", _user("磁盘满时的提问")))
    payload = _stop(first, last_assistant_message="磁盘满时的回答")
    with monkeypatch.context() as broken:
        def refuse(*_args, **_kwargs):
            raise OSError("disk full")
        broken.setattr(ch, "_append_record", refuse)
        assert _invoke("Stop", payload, vault, "capture") == (0, {})
    record = ch._health(home, vault)["Stop:capture"]
    assert record["outcome"] == "failed" and "disk full" in record["error"] and "spooled" in record["error"]
    spooled = sorted(ch._spool_dir(home).glob("*.json"))
    assert len(spooled) == 1 and "磁盘满时的提问" in spooled[0].read_text(encoding="utf-8")
    assert not _record_page(vault).exists()

    first.write_text(first.read_text(encoding="utf-8") + "".join(
        json.dumps(body) + "\n" for body in [
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-new"}},
            *_turn("turn-next", _user("恢复后的提问")),
        ]), encoding="utf-8")
    assert _invoke("Stop", _stop(first, turn_id="turn-next", last_assistant_message="恢复后的回答"),
                   vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert text.index("磁盘满时的提问") < text.index("恢复后的提问")
    assert text.count("轮次 turn-new") == 1 and "（补记）" not in text  # drained, so no longer a gap
    assert list(ch._spool_dir(home).glob("*.json")) == []
    assert ch._health(home, vault)["Stop:capture"]["outcome"] == "recorded"


@pytest.mark.parametrize("damaged", ["half-written", "no-section"])
def test_a_damaged_spool_file_is_set_aside_and_no_longer_blocks_the_queue(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, damaged: str) -> None:
    """A spool file that can never land used to break the drain at the head of
    the queue: every record behind it waited for good while status went on
    saying `recorded`. It is set aside as `.corrupt` and status says so."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    first = _rollout(tmp_path, *_turn("turn-new", _user("磁盘满时的提问")))
    payload = _stop(first, last_assistant_message="磁盘满时的回答")
    with monkeypatch.context() as broken:
        def refuse(*_args, **_kwargs):
            raise OSError("disk full")
        broken.setattr(ch, "_append_record", refuse)
        assert _invoke("Stop", payload, vault, "capture") == (0, {})
    broken_file = ch._spool_dir(home) / "0000-damaged.json"  # sorts ahead of the real record
    broken_file.write_text(
        '{"vault": "/v", "rel": ' if damaged == "half-written"
        else json.dumps({"vault": str(vault), "rel": "x.md", "title": "t"}),
        encoding="utf-8",
    )

    first.write_text(first.read_text(encoding="utf-8") + "".join(
        json.dumps(body) + "\n" for body in [
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-new"}},
            *_turn("turn-next", _user("恢复后的提问")),
        ]), encoding="utf-8")
    assert _invoke("Stop", _stop(first, turn_id="turn-next", last_assistant_message="恢复后的回答"),
                   vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert text.index("磁盘满时的提问") < text.index("恢复后的提问")
    assert list(ch._spool_dir(home).glob("*.json")) == []
    assert [path.name for path in ch._spool_dir(home).glob("*.corrupt")] == ["0000-damaged.json.corrupt"]
    record = ch._health(home, vault)["Stop:capture"]
    assert record["outcome"] == "recorded" and "1 damaged spool file(s) set aside" in record["error"]


def test_auto_mode_backfills_the_turn_that_never_got_a_stop(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Codex was closed or restarted while a turn ran, so its Stop never
    fired and nobody wrote it. The thread's next Stop finds it on no page
    and writes it from the transcript — when it ran, marked 补记, with the
    last thing said in it — and still shows nothing."""
    _auto(home, monkeypatch)
    began = _backfill_clock(monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_cut("turn-cut", _user("被重启打断的提问"), _assistant("被打断前的话"), started=began),
                          *_turn("turn-new", _user("重启后的提问"), started=began + 300))

    assert _invoke("Stop", _stop(transcript, last_assistant_message="重启后的回答"), vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert re.search(r"^## \d\d:\d\d 轮次 turn-cut（补记）$", text, re.M)
    assert f"## {datetime.fromtimestamp(began + 300).astimezone():%H:%M} 轮次 turn-new" in text  # headed by when it began
    assert "**提问**：被重启打断的提问" in text and "> 被打断前的话" in text
    assert "> 补记：这一轮原本不在实录页上" in text
    assert text.index("重启后的提问") < text.index("被重启打断的提问")  # the stopping turn is written first
    stopping, backfilled = text.split("\n## ")[1:]  # each section asks only its own question
    assert stopping.count("**提问**：") == 1 and "被重启打断的提问" not in stopping
    assert backfilled.count("**提问**：") == 1 and "重启后的提问" not in backfilled
    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record["error"]) == ("recorded", "backfilled 1 turn(s)")

    assert _invoke("Stop", _stop(transcript, last_assistant_message="重启后的回答"), vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert text.count("轮次 turn-cut") == 1 and text.count("轮次 turn-new") == 1
    assert ch._health(home, vault)["Stop:capture"]["error"] == ""


def test_backfill_stops_at_the_first_turn_that_is_already_recorded(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Only the gap is written: a turn that is on its page ends the search,
    so each Stop looks back no further than the turn before it and a page
    is never rebuilt turn by turn."""
    _auto(home, monkeypatch)
    began = _backfill_clock(monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_turn("turn-one", _user("第一个问题"), started=began))
    assert _invoke("Stop", _stop(transcript, turn_id="turn-one", last_assistant_message="第一个回答"),
                   vault, "capture") == (0, {})
    transcript.write_text(transcript.read_text(encoding="utf-8") + "".join(
        json.dumps(body) + "\n" for body in [
            {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "turn-one"}},
            *_cut("turn-mid", _user("没人收尾的提问"), _assistant("没收尾的话"), started=began + 60),
            *_turn("turn-last", _user("最后的提问"), started=began + 120),
        ]), encoding="utf-8")

    assert _invoke("Stop", _stop(transcript, turn_id="turn-last", last_assistant_message="最后的回答"),
                   vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    headings = [re.search(r"轮次 (turn-\w+)", line).group(1) for line in text.splitlines() if line.startswith("## ")]
    assert headings == ["turn-one", "turn-last", "turn-mid"]
    assert ch._health(home, vault)["Stop:capture"]["error"] == "backfilled 1 turn(s)"


def test_backfill_leaves_a_turn_older_than_its_window_alone(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Three days back an unrecorded turn is history, not a gap: writing it
    would resurrect pages the owner has long since tidied away."""
    _auto(home, monkeypatch)
    began = _backfill_clock(monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_cut("turn-old", _user("三天前的提问"), started=began - 3 * 86400),
                          *_turn("turn-new", _user("今天的提问"), started=began))

    assert _invoke("Stop", _stop(transcript, last_assistant_message="今天的回答"), vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert "今天的提问" in text and "三天前的提问" not in text
    assert ch._health(home, vault)["Stop:capture"]["error"] == ""


def test_backfill_writes_a_turn_on_the_page_of_its_own_day(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A turn that ran before midnight belongs to that day's page — the
    vault's day, not the hook's."""
    _auto(home, monkeypatch)
    _backfill_clock(monkeypatch, now=_EPOCH + 600)  # ten past on the 22nd, UTC
    vault = _vault(tmp_path)  # no timezone in its index: the vault runs on UTC
    eve = int(datetime(2026, 12, 21, 23, 50, tzinfo=timezone.utc).timestamp())
    transcript = _rollout(tmp_path, *_cut("turn-eve", _user("前一天晚上的提问"), started=eve),
                          *_turn("turn-new", _user("第二天的提问")))

    assert _invoke("Stop", _stop(transcript, last_assistant_message="第二天的回答"), vault, "capture") == (0, {})

    evening = vault / "_raw" / "codex-会话-01a2786a-07e5-2026-12-21.md"
    assert "**提问**：前一天晚上的提问" in evening.read_text(encoding="utf-8")
    assert "前一天晚上的提问" not in _record_page(vault).read_text(encoding="utf-8")


def test_two_threads_created_in_the_same_minute_do_not_share_a_record_page(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A session id is a UUID v7: its first 48 bits are the creation
    millisecond. Eight hex digits are 32 of them — a 65-second bucket — so a
    fork and its sibling, or two probes of one batch, landed on one page (13
    such pairs in one month of one machine). The page takes twelve."""
    from obsidian_wiki import clock

    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    first = _stop(_rollout(tmp_path / "a", *_turn("turn-one", _user("第一个线程的提问"))),
                  session_id="01a279bb-1111-7000-8000-000000000001", turn_id="turn-one")
    second = _stop(_rollout(tmp_path / "b", *_turn("turn-two", _user("第二个线程的提问"))),
                   session_id="01a279bb-2222-7000-8000-000000000002", turn_id="turn-two")

    assert _invoke("Stop", first, vault, "capture") == (0, {})
    assert _invoke("Stop", second, vault, "capture") == (0, {})

    day = clock.today(clock.wiki_timezone(vault))
    pages = sorted(path.name for path in (vault / "_raw").glob("codex-会话-*.md"))
    assert pages == [f"codex-会话-01a279bb-1111-{day}.md", f"codex-会话-01a279bb-2222-{day}.md"]
    one, two = ((vault / "_raw" / name).read_text(encoding="utf-8") for name in pages)
    assert "第一个线程的提问" in one and "第二个线程的提问" not in one
    assert "第二个线程的提问" in two and "第一个线程的提问" not in two
    assert "title: >-\n  Codex 会话实录 01a279bb-1111" in one and "codex-session:01a279bb-1111" in one


def test_backfill_failure_never_costs_the_stopping_turn_its_record(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The stopping turn's record is written first and never rolled back. A
    backfill that fails is named in the health record and spools nothing —
    the turn is still missing from its page, so the next Stop asks again."""
    _auto(home, monkeypatch)
    began = _backfill_clock(monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_cut("turn-cut", _user("被重启打断的提问"), started=began),
                          *_turn("turn-new", _user("重启后的提问"), started=began + 300))
    payload = _stop(transcript, last_assistant_message="重启后的回答")
    write = ch._append_record
    written = []

    def flaky(vault: Path, rel: str, *args, **kwargs) -> str:
        written.append(rel)
        if len(written) == 2:
            raise OSError("disk full")
        return write(vault, rel, *args, **kwargs)

    monkeypatch.setattr(ch, "_append_record", flaky)
    assert _invoke("Stop", payload, vault, "capture") == (0, {})

    text = _record_page(vault).read_text(encoding="utf-8")
    assert "重启后的提问" in text and "被重启打断的提问" not in text
    record = ch._health(home, vault)["Stop:capture"]
    assert record["outcome"] == "recorded"
    assert "backfill stopped" in record["error"] and "disk full" in record["error"]
    assert list(ch._spool_dir(home).glob("*.json")) == []

    monkeypatch.setattr(ch, "_append_record", write)
    assert _invoke("Stop", payload, vault, "capture") == (0, {})

    assert "被重启打断的提问" in _record_page(vault).read_text(encoding="utf-8")
    assert ch._health(home, vault)["Stop:capture"]["error"] == "backfilled 1 turn(s)"


def test_block_mode_stands_down_on_the_stop_after_its_own_block_and_records_nothing(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Block mode: the first Stop blocked (outcome `ok`), the model saved, and
    Codex sends Stop again with `stop_hook_active`. Standing down is right;
    recording it was not — it overwrote the turn's real outcome with
    `skipped`, which reads as "capture did not happen"."""
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))  # block is this module's default
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    transcript = _rollout(tmp_path, *_turn("turn-new", _user("这一轮的提问")))

    assert _invoke("Stop", _stop(transcript), vault, "capture")[1]["decision"] == "block"
    first = dict(ch._health(home, vault)["Stop:capture"])
    assert _invoke("Stop", _stop(transcript, stop_hook_active=True), vault, "capture") == (0, {})

    assert ch._health(home, vault)["Stop:capture"] == first
    assert first["outcome"] == "ok"


def test_auto_mode_records_a_turn_whose_earlier_block_set_stop_hook_active(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The flag only says a block happened earlier in this turn. A parallel
    thread was blocked once at 05:45, while block mode was still the default;
    the model worked on in the same turn until 08:23, and the final Stop came
    with `stop_hook_active` — standing down there skipped a three-hour turn."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_turn(
        "turn-long", _user("先问的"), _assistant("中途的话"),
        _user('<hook_prompt hook_run_id="stop:11">结束前必须按 wiki-capture 规则检查并保存</hook_prompt>'),
        _user("后来又问的")))
    payload = _stop(transcript, stop_hook_active=True, last_assistant_message="三小时后的收尾")

    assert _invoke("Stop", payload, vault, "capture") == (0, {})

    page = _record_page(vault)
    text = page.read_text(encoding="utf-8")
    assert "**提问**：先问的" in text and "**提问**：后来又问的" in text and "hook_prompt" not in text
    assert "> 三小时后的收尾" in text
    assert ch._health(home, vault)["Stop:capture"]["outcome"] == "recorded"

    assert _invoke("Stop", payload, vault, "capture") == (0, {})  # the same Stop again
    assert _record_page(vault).read_text(encoding="utf-8") == text


def test_the_evidence_label_belongs_to_the_turn_that_produced_it(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """`last=recorded (transcript)` means the stopping turn's own transcript
    showed a save. A turn with no such evidence used to inherit the label of
    the one before it."""
    _auto(home, monkeypatch)
    vault = _vault(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()  # two threads' worth of rollout: one file each
    saved = _rollout(tmp_path / "a", *_turn("turn-one", _user("存了结论的提问"), _mcp("turn-one", "memory_write")))
    plain = _rollout(tmp_path / "b", *_turn("turn-two", _user("只是聊聊的提问")))

    assert _invoke("Stop", _stop(saved, turn_id="turn-one"), vault, "capture") == (0, {})
    assert ch._health(home, vault)["Stop:capture"]["source"] == "transcript"
    assert _invoke("Stop", _stop(plain, turn_id="turn-two"), vault, "capture") == (0, {})

    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record["source"]) == ("recorded", "")
    assert record["sources"] == {"transcript": 1}


def test_off_mode_records_nothing(home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "off")
    vault = _vault(tmp_path)
    transcript = _rollout(tmp_path, *_turn("turn-new", _user("问题")))

    assert _invoke("Stop", _stop(transcript), vault, "capture") == (0, {})

    assert not (vault / "_raw").exists()
    assert ch._health(home, vault)["Stop:capture"]["outcome"] == "disabled"


def test_outcomes_expose_failures_without_recording_private_content(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr("obsidian_wiki.context_pack.recall_brief", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("vault unavailable")))
    monkeypatch.setattr(ch, "_memory", lambda _: (_ for _ in ()).throw(OSError("vault unavailable")))
    secret = "private prompt and token must not be stored"
    assert _invoke("UserPromptSubmit", {"prompt": secret}, vault)[1] == {}
    data = json.loads(ch._health_path(home).read_text(encoding="utf-8"))
    record = data["vaults"][str(vault.resolve())]["handlers"]["UserPromptSubmit:handler"]
    assert record["outcome"] == "failed"
    assert "vault unavailable" in record["error"]
    assert secret not in json.dumps(data)

    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {
        "available": True, "entries": [
            {"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
             "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}
            for entry in ch.status(home, runtime={"available": False})
        ],
    })
    ch.install(home, vault=str(vault))
    entries = ch._with_outcomes(ch.status(home), home, vault)
    prompt = next(entry for entry in entries if entry.event == "UserPromptSubmit")
    assert prompt.trust_status == "trusted"
    assert prompt.outcome == "failed"
    other = tmp_path / "other"
    other.mkdir()
    assert ch._with_outcomes(entries, home, other)[-1].outcome == "unknown"


def test_malformed_health_and_vault_declaration_do_not_break_status(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = tmp_path / "vault with spaces"
    vault.mkdir()
    ch.install(home, vault=str(vault))
    data = ch._load(ch.settings_path(home))
    assert ch._declared_vault(data) == str(vault.resolve())
    ch._health_path(home).write_text("not json", encoding="utf-8")
    assert all(entry.outcome == "unknown" for entry in ch._with_outcomes(
        ch.status(home, runtime={"available": False}), home, vault))


def test_health_updates_keep_all_handlers_under_concurrency(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(
            lambda index: ch._record_outcome("UserPromptSubmit", f"worker-{index}", vault, "ok"),
            range(32),
        ))
    records = ch._health(home, vault)

    # Nothing is lost. On a fast disk all 32 land in the file; on a slow one
    # (a macOS CI runner took 2 s for them) the rest wait beside it.
    assert len(records) + ch._pending_count(home) == 32
    assert all(record["outcome"] == "ok" for record in records.values())
    ch._record_outcome("Stop", ch.SYNC, vault, "synced")
    assert len(ch._health(home, vault)) == 33 and ch._pending_count(home) == 0


def test_health_record_is_parked_not_lost_while_the_lock_stays_busy(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A record must not vanish because the lock was busy.

    Thirty-two writers once outran the 2 s budget on a slow macOS runner and
    five of their records never reached the file. Past the budget the record
    waits beside the file; whoever takes the lock next merges it, sources too.
    """
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    monkeypatch.setattr(ch, "HEALTH_LOCK_TIMEOUT", 0.01)
    vault = _vault(tmp_path)
    lock = ch._health_path(home).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("held by another hook", encoding="utf-8")

    ch._record_outcome("Stop", ch.CAPTURE, vault, "recorded", source="transcript")

    assert ch._health(home, vault) == {}
    assert ch._pending_count(home) == 1

    lock.unlink()
    ch._record_outcome("Stop", ch.SYNC, vault, "synced")

    records = ch._health(home, vault)
    assert records["Stop:capture"]["outcome"] == "recorded"
    assert records["Stop:capture"]["sources"] == {"transcript": 1}
    assert records["Stop:sync"]["outcome"] == "synced"
    assert ch._pending_count(home) == 0


def test_a_parked_record_merged_late_does_not_override_a_newer_outcome(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The parked record is the older one: the newer outcome stands, its counts add up."""
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    lock = ch._health_path(home).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("held by another hook", encoding="utf-8")
    monkeypatch.setattr(ch, "HEALTH_LOCK_TIMEOUT", 0.01)
    ch._record_outcome("Stop", ch.CAPTURE, vault, "failed", "first try", source="transcript")
    lock.unlink()

    drain = ch._drain_pending
    monkeypatch.setattr(ch, "_drain_pending", lambda path: [])
    ch._record_outcome("Stop", ch.CAPTURE, vault, "recorded")
    monkeypatch.setattr(ch, "_drain_pending", drain)
    assert ch._pending_count(home) == 1

    ch._record_outcome("Stop", ch.SYNC, vault, "synced")

    record = ch._health(home, vault)["Stop:capture"]
    assert (record["outcome"], record["error"]) == ("recorded", "")
    assert record["sources"] == {"transcript": 1}


def test_health_preserves_independent_vaults_and_migrates_legacy_records(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    home.mkdir(parents=True)
    ch._health_path(home).write_text(json.dumps({
        "schema": 1, "vault": str(vault.resolve()), "handlers": {
            "SessionStart:handler": {"outcome": "ok", "error": "", "at": "earlier"},
        },
    }), encoding="utf-8")
    ch._record_outcome("Stop", ch.CAPTURE, other, "failed", "other vault failure")
    assert ch._health(home, vault)["SessionStart:handler"]["outcome"] == "ok"
    assert ch._health(home, other)["Stop:capture"]["outcome"] == "failed"
    ch._record_outcome("UserPromptSubmit", "", vault, "ok")
    assert ch._health(home, other)["Stop:capture"]["outcome"] == "failed"
    assert ch._health(home, vault)["SessionStart:handler"]["outcome"] == "ok"


def test_concurrent_vault_updates_do_not_lose_each_other(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vaults = []
    for index in range(8):
        vault = tmp_path / f"vault-{index}"
        vault.mkdir()
        vaults.append(vault)
    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(
            lambda vault: ch._record_outcome("SessionStart", "", vault, "ok"),
            vaults,
        ))
    assert all(ch._health(home, vault)["SessionStart:handler"]["outcome"] == "ok" for vault in vaults)


def test_disabled_handlers_are_not_recorded_as_successful_or_skipped(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    monkeypatch.setenv("WIKI_SESSION_RECAP", "off")
    monkeypatch.setenv("WIKI_PROMPT_RECALL", "off")
    monkeypatch.setenv("WIKI_STOP_CAPTURE", "off")
    monkeypatch.setenv("OBSIDIAN_AUTO_SYNC", "off")
    vault = _vault(tmp_path)
    for event, name in (("SessionStart", ""), ("UserPromptSubmit", ""), ("Stop", ch.CAPTURE), ("Stop", ch.SYNC)):
        _invoke(event, {"prompt": "中文"}, vault, name)
    assert {record["outcome"] for record in ch._health(home, vault).values()} == {"disabled"}


def test_capture_reports_success_and_explicit_skip_without_false_failures(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    monkeypatch.setattr(ch, "_memory", lambda _: type("M", (), {"recap": lambda self, **kwargs: "context"})())
    _invoke("Stop", {"last_assistant_message": "Found a durable fix."}, vault, "capture")
    assert ch._health(home, vault)["Stop:capture"]["outcome"] == "ok"
    _invoke("Stop", {"last_assistant_message": "SKIP: 本次只有寒暄"}, vault, "capture")
    assert ch._health(home, vault)["Stop:capture"]["outcome"] == "skipped"
    _invoke("SessionStart", {}, vault)
    assert ch._health(home, vault)["SessionStart:handler"]["outcome"] == "ok"


def test_sync_is_detached_and_worker_retries_until_settled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(tmp_path))
    calls = []
    monkeypatch.setattr("obsidian_wiki.sync.get_remote", lambda _: "origin")
    monkeypatch.setattr(ch.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))
    code, output = _invoke("Stop", {}, vault, "sync")
    assert code == 0 and output == {}
    args, kwargs = calls[0]
    assert args[0][1:4] == ["-m", "obsidian_wiki.codex_hooks", "sync-worker"]
    assert kwargs["close_fds"] is True
    assert ch._health(tmp_path, vault)["Stop:sync"]["outcome"] == "running"
    if os.name == "nt":
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
    attempts = []
    monkeypatch.setattr("obsidian_wiki.cli._sync_from_hook", lambda *args, **kwargs: attempts.append(1) or 0)
    monkeypatch.setattr(ch, "_sync_settled", lambda _: len(attempts) >= 3)
    monkeypatch.setattr(ch.time, "sleep", lambda _: None)
    ch._sync_worker(vault)
    assert len(attempts) == 3
    assert ch._health(tmp_path, vault)["Stop:sync"]["outcome"] == "synced"


def test_sync_worker_runs_on_the_recorded_interpreter(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Started by the Codex plugin, this hook runs on the base interpreter,
    where `python -m obsidian_wiki.codex_hooks` cannot import the package: the
    detached worker died before recording anything and the outcome stayed
    `running`. The worker must run on the interpreter the package is in."""
    vault = _vault(tmp_path)
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(tmp_path))
    monkeypatch.setattr("obsidian_wiki.sync.get_remote", lambda _: "origin")
    python = tmp_path / "venv" / "python.exe"
    monkeypatch.setenv("OBSIDIAN_WIKI_PYTHON", str(python))
    calls: list[tuple] = []
    monkeypatch.setattr(ch.subprocess, "Popen", lambda *args, **kwargs: calls.append((args, kwargs)))

    code, _ = _invoke("Stop", {}, vault, "sync")

    assert code == 0
    assert calls[0][0][0] == [str(python), "-m", "obsidian_wiki.codex_hooks", "sync-worker", "--vault", str(vault)]


def test_invalid_payload_and_vault_errors_do_not_break_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    output = io.StringIO()
    assert ch.run(["SessionStart", "--vault", str(tmp_path / "missing")], stdin=io.StringIO("not json"), stdout=output) == 0
    assert output.getvalue() == ""
    monkeypatch.setattr(ch, "_memory", lambda _: (_ for _ in ()).throw(OSError("unreadable")))
    code, output = _invoke("Stop", {"last_assistant_message": "durable"}, _vault(tmp_path), "capture")
    assert code == 0 and output == {}


def test_invalid_settings_are_not_overwritten(home: Path) -> None:
    path = ch.settings_path(home)
    path.parent.mkdir(parents=True)
    path.write_text('{"hooks": {"Stop": "wrong"}}', encoding="utf-8")
    with pytest.raises(ValueError, match="matcher objects"):
        ch.install(home)
    assert json.loads(path.read_text(encoding="utf-8"))["hooks"]["Stop"] == "wrong"


def test_real_python_entrypoint_emits_protocol_json(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONUTF8="1")
    result = subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.codex_hooks", "SessionStart", "--vault", str(vault)],
        input="{}", text=True, capture_output=True, encoding="utf-8", env=env, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def _cli(home: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(home), CODEX_HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"),
               PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONUTF8="1",
               OBSIDIAN_VAULT_PATH="")
    env.pop("OBSIDIAN_WIKI_CONFIG_DIR", None)
    return subprocess.run([sys.executable, "-m", "obsidian_wiki.cli", *args],
                          text=True, capture_output=True, encoding="utf-8", env=env, timeout=30)


def test_cli_install_status_and_uninstall(home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(home))
    result = _cli(home, "codex-hooks", "install", "--vault", str(tmp_path / "vault"), "--json")
    assert result.returncode == 0, result.stderr
    assert len(json.loads(result.stdout)["added"]) == 4
    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {"available": False, "error": "not installed"})
    assert ch.status()[0].trust_status == "untrusted"
    result = _cli(home, "codex-hooks", "uninstall", "--json")
    assert result.returncode == 0
    assert len(json.loads(result.stdout)["removed"]) == 4


_WIKI_MCP_TABLE = """
[mcp_servers.wiki-memory]
command = "D:/tools/venv/Scripts/python.exe"
args = ["-m", "obsidian_wiki.cli", "mcp", "--vault", "C:/vault"]
startup_timeout_sec = 30
"""


def _codex_config(home: Path, text: str) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(text, encoding="utf-8")


def test_mcp_grace_check_is_info_without_a_codex_config(home: Path) -> None:
    """A machine that never configured Codex must still pass `doctor --strict`."""
    assert ch.mcp_grace_check(home) == {
        "name": "codex-mcp-grace", "status": "info",
        "detail": f"no Codex config at {ch.config_path(home)}", "hint": "",
    }


def test_mcp_grace_check_ignores_other_peoples_mcp_servers(home: Path) -> None:
    _codex_config(home, '[mcp_servers.other]\ncommand = "npx"\nargs = ["-y", "some-other-server"]\n')
    result = ch.mcp_grace_check(home)
    assert result["status"] == "info"
    assert "no obsidian-wiki MCP server" in result["detail"]


def test_mcp_grace_check_warns_when_the_default_grace_will_drop_this_server(home: Path) -> None:
    """The exact shape of this machine's failure: `startup_timeout_sec` is
    raised to 30 s and the server is still dropped, because the shared 1 s
    optional grace cuts the wait off first. Nothing but a TRACE line says so."""
    _codex_config(home, _WIKI_MCP_TABLE)
    result = ch.mcp_grace_check(home)
    assert result["status"] == "warn"
    assert "1000 ms" in result["detail"]
    assert "wiki-memory" in result["detail"]
    assert "Transport closed" in result["detail"]
    assert "mcp_optional_startup_grace_ms = 0" in result["hint"]
    assert "above the first" in result["hint"]  # a key under a [table] is not read as the setting


def test_mcp_grace_check_passes_when_the_grace_is_disabled_at_the_top_level(home: Path) -> None:
    _codex_config(home, "mcp_optional_startup_grace_ms = 0\n" + _WIKI_MCP_TABLE)
    result = ch.mcp_grace_check(home)
    assert result["status"] == "pass"
    assert "= 0" in result["detail"]


def test_mcp_grace_check_does_not_treat_a_nested_key_as_the_setting(home: Path) -> None:
    """Codex reads the key only above the first [table]. A copy pasted under
    `[mcp_servers.wiki-memory]` is silently ignored there, so it must not
    satisfy the check either."""
    _codex_config(home, _WIKI_MCP_TABLE + "mcp_optional_startup_grace_ms = 0\n")
    assert ch.mcp_grace_check(home)["status"] == "warn"


def test_mcp_grace_check_passes_when_the_grace_is_large_enough(home: Path) -> None:
    _codex_config(home, "mcp_optional_startup_grace_ms = 5000\n" + _WIKI_MCP_TABLE)
    result = ch.mcp_grace_check(home)
    assert result["status"] == "pass"
    assert "5000 ms" in result["detail"]


def test_mcp_grace_check_reads_quotes_comments_and_multiple_servers(home: Path) -> None:
    _codex_config(home, (
        "model = \"x\"\n"
        "# mcp_optional_startup_grace_ms = 0   <- commented out, must not count\n"
        "[mcp_servers.first]\n"
        "command = 'python'\n"
        "args = [\"-m\", \"obsidian_wiki.cli\", \"mcp\"]\n"
        "[desktop]\n"
        "theme = \"dark\"\n"
        "[mcp_servers.second]\n"
        "command = \"obsidian-wiki\"\n"
    ))
    result = ch.mcp_grace_check(home)
    assert result["status"] == "warn"
    assert "first, second" in result["detail"]  # the [desktop] table in between did not swallow `second`


def test_status_surfaces_the_mcp_grace_and_fails_on_warn(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture) -> None:
    """Every hook can read `trusted, last=ok` while the MCP server was dropped
    at startup — the status line is where that contradiction has to show."""
    from argparse import Namespace

    from obsidian_wiki.cli import cmd_codex_hooks

    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    entries = ch.status(home, runtime={"available": False})
    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {
        "available": True, "entries": [
            {"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
             "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}
            for entry in entries
        ],
    })
    for entry in entries:
        ch._record_outcome(entry.event, "" if entry.event != "Stop" else entry.name, vault, "ok")
    _codex_config(home, _WIKI_MCP_TABLE)
    args = Namespace(hooks_action="status", json=False, pretty=False, vault="")

    assert cmd_codex_hooks(args) == 1  # hooks are all fine; the MCP grace is not
    out = capsys.readouterr().out
    assert out.count("-- ") == 1  # exactly the MCP line is unhealthy
    assert "MCP" in out and "Transport closed" in out
    assert "mcp_optional_startup_grace_ms = 0" in out
    json_args = Namespace(hooks_action="status", json=True, pretty=False, vault="")
    assert cmd_codex_hooks(json_args) == 1
    assert json.loads(capsys.readouterr().out)["mcp_grace"]["status"] == "warn"

    _codex_config(home, "mcp_optional_startup_grace_ms = 0\n" + _WIKI_MCP_TABLE)
    assert cmd_codex_hooks(args) == 0
    out = capsys.readouterr().out
    assert "ok MCP" in out and "-- " not in out


def test_cli_status_says_how_many_health_records_are_parked(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture) -> None:
    """A parked record is not a failure, but the health file is behind, and
    status is where a person looks for that."""
    from argparse import Namespace

    from obsidian_wiki.cli import cmd_codex_hooks

    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    entries = ch.status(home, runtime={"available": False})
    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {
        "available": True, "entries": [
            {"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
             "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}
            for entry in entries
        ],
    })
    for entry in entries:
        ch._record_outcome(entry.event, "" if entry.event != "Stop" else entry.name, vault, "ok")
    _codex_config(home, "mcp_optional_startup_grace_ms = 0\n" + _WIKI_MCP_TABLE)
    lock = ch._health_path(home).with_suffix(".lock")
    lock.write_text("held by another hook", encoding="utf-8")
    monkeypatch.setattr(ch, "HEALTH_LOCK_TIMEOUT", 0.01)
    ch._record_outcome("UserPromptSubmit", "", vault, "ok")
    args = Namespace(hooks_action="status", json=False, pretty=False, vault="")

    assert cmd_codex_hooks(args) == 0
    out = capsys.readouterr().out
    assert "1 health record(s) parked" in out and "-- " not in out

    lock.unlink()
    ch._record_outcome("UserPromptSubmit", "", vault, "ok")
    assert cmd_codex_hooks(args) == 0
    assert "parked" not in capsys.readouterr().out


def test_cli_status_separates_trusted_declarations_from_failed_execution(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture) -> None:
    from argparse import Namespace

    from obsidian_wiki.cli import cmd_codex_hooks

    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    entries = ch.status(home, runtime={"available": False})
    monkeypatch.setattr(ch, "runtime_status", lambda *args, **kwargs: {
        "available": True, "entries": [
            {"key": entry.key, "sourcePath": str(ch.settings_path(home).resolve()),
             "enabled": True, "trustStatus": "trusted", "currentHash": "sha256:current"}
            for entry in entries
        ],
    })
    args = Namespace(hooks_action="status", json=True, pretty=False, vault="")
    assert cmd_codex_hooks(Namespace(hooks_action="status", json=False, pretty=False, vault="")) == 1
    human_output = capsys.readouterr().out
    assert human_output.count("-- ") == 4
    assert "last=unknown" in human_output
    assert cmd_codex_hooks(args) == 1
    capsys.readouterr()
    for entry in entries:
        ch._record_outcome(entry.event, "" if entry.event != "Stop" else entry.name, vault, "ok")
    assert cmd_codex_hooks(args) == 0
    capsys.readouterr()

    ch._record_outcome("UserPromptSubmit", "", vault, "failed", "local retrieval failed")


def test_cli_subprocess_failed_outcome_returns_nonzero(home: Path, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    ch._record_outcome("UserPromptSubmit", "", vault, "failed", "local retrieval failed", home=home)
    result = _cli(home, "codex-hooks", "status", "--json")
    assert result.returncode == 1, result.stderr
    record = next(entry for entry in json.loads(result.stdout)["hooks"]
                  if entry["event"] == "UserPromptSubmit")
    assert record["outcome"] == "failed"
    assert "local retrieval failed" in record["outcome_error"]


def test_session_start_records_where_it_came_from_so_reinjection_after_compaction_is_provable(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Codex dispatches SessionStart again after every compaction with
    `source: compact` (codex-cli 0.179, measured against a fresh app-server).
    The handler counts each source, so `status` can show that the recap really
    was re-injected after a compaction — trusted alone proves nothing."""
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))

    class Memory:
        def recap(self, max_words: int) -> str:
            return "recap"

    monkeypatch.setattr(ch, "_memory", lambda _vault: Memory())
    for source in ("startup", "compact", "compact"):
        code, result = _invoke("SessionStart", {"source": source}, vault)
        assert code == 0 and result["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    # A payload without a source keeps what was counted; it is not a new origin.
    output = io.StringIO()
    assert ch.run(["SessionStart", "--vault", str(vault)], stdin=io.StringIO("not json"), stdout=output) == 0
    record = ch._health(home, vault)["SessionStart:handler"]
    assert record["sources"] == {"startup": 1, "compact": 2} and record["source"] == "compact"
    entry = next(entry for entry in ch.status(home, runtime={"available": False}) if entry.event == "SessionStart")
    shown = ch._with_outcomes([entry], home, vault)[0]
    assert shown.outcome == "ok" and shown.outcome_source == "compact"
    assert shown.outcome_sources == {"startup": 1, "compact": 2}


def test_cli_hooks_status_says_when_the_open_codex_cannot_run_the_plugin_hooks(
        home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture) -> None:
    """Trusted on disk, dead in the open Codex: that process judges plugin
    hooks by the trust it loaded at its own start, and a copy installed later
    fails there until it restarts. The status line is where the contradiction
    has to show, and it costs the exit code."""
    from argparse import Namespace

    from obsidian_wiki import codex_plugin
    from obsidian_wiki.cli import cmd_codex_hooks

    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(home))
    vault = _vault(tmp_path)
    ch.install(home, vault=str(vault))
    entries = [replace(entry, key=f"{ch.PLUGIN_ID}:hooks/hooks.json:{entry.event.lower()}:0:0", trust_status="trusted")
               for entry in ch.status(home, runtime={"available": False})]
    monkeypatch.setattr(ch, "status", lambda *_args, **_kwargs: entries)
    for entry in entries:
        ch._record_outcome(entry.event, "" if entry.event != "Stop" else entry.name, vault, "ok")
    _codex_config(home, "mcp_optional_startup_grace_ms = 0\n" + _WIKI_MCP_TABLE)
    stale = {"pids": [17164], "stale": True,
             "detail": "the open Codex (pid 17164) loaded an earlier copy"}
    monkeypatch.setattr(codex_plugin, "running_codex", lambda *_args, **_kwargs: stale)
    args = Namespace(hooks_action="status", json=False, pretty=False, vault="")
    assert cmd_codex_hooks(args) == 1
    out = capsys.readouterr().out
    assert out.count("-- ") == 4 and out.count("NOT running in the open Codex") == 4
    assert "Quit and reopen Codex" in out
    json_args = Namespace(hooks_action="status", json=True, pretty=False, vault="")
    assert cmd_codex_hooks(json_args) == 1
    assert json.loads(capsys.readouterr().out)["open_codex"] == stale
    monkeypatch.setattr(codex_plugin, "running_codex", lambda *_args, **_kwargs: {**stale, "stale": False})
    assert cmd_codex_hooks(args) == 0
    assert "NOT running" not in capsys.readouterr().out
    # Hooks fine, but the server imported the package before it was last
    # written: every memory tool still answers with the code loaded then.
    server = {"pids": [17720], "started": {}, "package_written": "2026-12-23T03:42:43+08:00", "stale": True,
              "detail": "the MCP server (pid 17720, started 2026-12-22 23:42) imported the package before it "
                        "was last written"}
    monkeypatch.setattr(codex_plugin, "stale_mcp", lambda *_args, **_kwargs: server)
    assert cmd_codex_hooks(args) == 1
    out = capsys.readouterr().out
    assert out.count("-- ") == 1 and "imported the package before it was last written" in out
    assert "Quit and reopen Codex" in out
    assert cmd_codex_hooks(json_args) == 1
    assert json.loads(capsys.readouterr().out)["stale_mcp"] == server


def test_setup_codex_pins_vault_without_installing_claude_hooks(home: Path, tmp_path: Path) -> None:
    vault = tmp_path / "brain"
    result = _cli(home / "setup", "setup", "--vault", str(vault), "--project-only", "--hooks-agent", "codex")
    assert result.returncode == 0, result.stderr
    assert "Codex" in result.stdout
    data = json.loads((home / "setup" / "hooks.json").read_text(encoding="utf-8"))
    commands = [entry["command"] for groups in data["hooks"].values() for group in groups for entry in group["hooks"]]
    assert len(commands) == 4 and all(str(vault.resolve()) in command for command in commands)
    assert not (home / ".claude" / "settings.json").exists()


def test_setup_default_keeps_claude_and_no_hooks_works(home: Path, tmp_path: Path) -> None:
    result = _cli(home / "setup", "setup", "--vault", str(tmp_path / "brain"), "--project-only", "--no-hooks")
    assert result.returncode == 0, result.stderr
    assert "skipped (--no-hooks)" in result.stdout
    assert not (home / ".codex" / "hooks.json").exists()


def test_sync_worker_stops_when_remote_is_unsettled_after_deadline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / ".git").mkdir()
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(tmp_path))
    monkeypatch.setattr("obsidian_wiki.sync.get_remote", lambda _: "origin")
    monkeypatch.setattr("obsidian_wiki.cli._sync_from_hook", lambda *args, **kwargs: 0)
    monkeypatch.setattr(ch, "_sync_settled", lambda _: False)
    clock = iter([0, 1, 400])
    monkeypatch.setattr(ch.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ch.time, "sleep", lambda _: None)
    ch._sync_worker(vault)
    record = ch._health(tmp_path, vault)["Stop:sync"]
    assert record["outcome"] == "failed"
    assert "deadline" in record["error"]


def test_sync_worker_exception_does_not_leave_perpetual_running(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(tmp_path))
    monkeypatch.setattr("obsidian_wiki.sync.get_remote", lambda _: "origin")
    monkeypatch.setattr("obsidian_wiki.cli._sync_from_hook", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("sync failed")))
    output = io.StringIO()
    assert ch.run(["sync-worker", "--vault", str(vault)], stdin=io.StringIO("{}"), stdout=output) == 0
    record = ch._health(tmp_path, vault)["Stop:sync"]
    assert record["outcome"] == "failed"
    assert "sync failed" in record["error"]


def test_sync_worker_remote_removal_is_settled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    monkeypatch.setenv(ch.CODEX_HOME_ENV, str(tmp_path))
    monkeypatch.setattr("obsidian_wiki.sync.get_remote", lambda _: None)
    ch._sync_worker(vault)
    assert ch._health(tmp_path, vault)["Stop:sync"]["outcome"] == "synced"


def test_stale_running_sync_is_not_confused_with_a_live_worker() -> None:
    entry = ch.HookStatus("Stop", ch.SYNC, True, True, "trusted", outcome="running")
    assert ch._outcome_display(entry) == "running"
    entry = replace(entry, outcome_at="2000-01-01T00:00:00+00:00")
    assert ch._outcome_display(entry) == "stale"


def test_runtime_status_request_closes_its_pipes(tmp_path: Path) -> None:
    """With a real `codex` on PATH the suite saw a ResourceWarning per call:
    the stdout wrapper was read in a worker thread and never closed. The fake
    answers `hooks/list` and exits, so the reader reaches EOF at once."""
    script = tmp_path / "codex"
    script.write_text(
        # A shebang, or POSIX exec fails with "Exec format error" before bash
        # ever sees it (the Windows branch goes through a .cmd shim instead).
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    try:\n"
        "        request = json.loads(line)\n"
        "    except ValueError:\n"
        "        continue\n"
        "    if request.get('id') == 2:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': 2, 'result': {'data': []}}), flush=True)\n"
        "        break\n",
        encoding="utf-8",
    )
    executable = script
    if os.name == "nt":  # Windows cannot exec a shebang script
        executable = tmp_path / "codex.cmd"
        executable.write_text(f'@"{sys.executable}" "%~dp0codex" %*\r\n', encoding="utf-8")
    else:
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = ch._runtime_status_request(str(executable), tmp_path, tmp_path, 20.0)
        gc.collect()

    assert result == {"available": True, "entries": [], "error": ""}
    leaks = [str(w.message) for w in caught if issubclass(w.category, ResourceWarning)]
    assert not leaks, leaks
