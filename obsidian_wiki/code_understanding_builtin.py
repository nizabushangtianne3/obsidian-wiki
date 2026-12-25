"""Builtin focus-map provider: regex AST extraction + ripgrep references.

Zero-dependency backend for obsidian_wiki.code_understanding. Seeds are the
class/function symbols ast_extractor finds in the seed files; ripgrep adds
cross-file reference items (best-effort — a missing rg only degrades output).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from obsidian_wiki._proc import no_window_flags
from obsidian_wiki.code_understanding import _item, _SUBPROCESS_TIMEOUT


class BuiltinProvider:
    def __init__(self, project: Path) -> None:
        self.project = project

    def build_focus_map(
        self,
        seed_files: list[str],
        origin_files: set[str],
        max_symbols: int,
        warnings: list[str],
    ) -> list[dict]:
        from obsidian_wiki.ast_extractor import extract
        from obsidian_wiki.code_understanding import _finalize

        data = extract(self.project)
        nodes = data["nodes"]
        degree: dict[str, int] = {}
        for e in data["edges"]:
            degree[e["source"]] = degree.get(e["source"], 0) + 1
            degree[e["target"]] = degree.get(e["target"], 0) + 1

        seed_set = set(seed_files)
        defined = [n for n in nodes if n["kind"] in ("class", "function")]
        items: list[dict] = []
        seen: set[tuple] = set()
        for n in defined:
            if n["file"] not in seed_set:
                continue
            if (n["label"], n["file"]) in seen:
                continue
            seen.add((n["label"], n["file"]))
            changed = n["file"] in origin_files
            item = _item(n["label"], n["kind"], n["file"], [n["line"]])
            item["evidence"] = "changed-file" if changed else "ast"
            item["relation"] = "changed-file" if changed else "defines"
            items.append(item)
        items = self._rg_references(items, seen, defined, seed_set, warnings)
        items.sort(
            key=lambda it: (
                0 if it["evidence"] == "changed-file" else 1,
                0 if it["evidence"] in ("changed-file", "ast") else 1,
                -degree.get(it["symbol"], 0),
                it["symbol"],
            )
        )
        return _finalize(items, max_symbols)

    def _rg_references(
        self,
        items: list[dict],
        seen: set[tuple],
        defined: list[dict],
        seed_set: set[str],
        warnings: list[str],
    ) -> list[dict]:
        """Add cross-file references via ripgrep (best-effort; never crash).

        One rg run per label bucket, not one per symbol: a run per definition
        made this a subprocess and a full scan per symbol, minutes on a medium
        repository. Labels travel only as the argument of ``-e``, so a seeded
        path can still never be parsed as an rg option (GHSA-vr5p-jr6c-mj2h).
        """
        if shutil.which("rg") is None:
            warnings.append("rg not available; skipping cross-file reference detection")
            return items
        seed_files = sorted(f for f in seed_set if (self.project / f).exists())
        seed_labels: dict[str, list[dict]] = {}
        other_labels: dict[str, list[dict]] = {}
        for node in defined:
            bucket = seed_labels if node["file"] in seed_set else other_labels
            bucket.setdefault(node["label"], []).append(node)
        # References to seed symbols in files other than their defining file.
        satisfied: set[tuple[str, str]] = set()
        for label, file, line in self._rg_many(sorted(seed_labels), None):
            for node in seed_labels[label]:
                key = (label, node["file"])
                if file == node["file"] or key in satisfied:
                    continue
                satisfied.add(key)
                item = _item(label, node["kind"], file, [line])
                item["evidence"] = "rg-reference"
                item["relation"] = "reference"
                item["via"] = label
                self._merge(items, seen, item)
        if not seed_files:
            return items
        # External symbols referenced inside seed files.
        external: set[tuple[str, str]] = set()
        for label, file, line in self._rg_many(sorted(other_labels), seed_files):
            for node in other_labels[label]:
                key = (label, node["file"])
                if key in external:
                    continue
                external.add(key)
                via = next((m["label"] for m in defined if m["file"] == file), "")
                item = _item(label, node["kind"], file, [line])
                item["evidence"] = "rg-reference"
                item["relation"] = "reference"
                item["via"] = via
                self._merge(items, seen, item)
        return items

    def _rg_many(
        self, labels: list[str], files: list[str] | None
    ) -> list[tuple[str, str, int]]:
        """``(matched label, file, line)`` for every label, one rg run per chunk.

        The alternation is chunked to stay well under the platform's command
        line limit (Windows caps it near 32 KB).
        """
        found: list[tuple[str, str, int]] = []
        chunk: list[str] = []
        length = 0
        for label in labels:
            width = len(re.escape(label)) + 1
            if chunk and length + width > 8_000:
                found.extend(self._rg_alternation(chunk, files))
                chunk, length = [], 0
            chunk.append(label)
            length += width
        if chunk:
            found.extend(self._rg_alternation(chunk, files))
        return found

    def _rg_alternation(
        self, labels: list[str], files: list[str] | None
    ) -> list[tuple[str, str, int]]:
        pattern = r"\b(?:" + "|".join(re.escape(label) for label in labels) + r")\b"
        # The pattern goes through -e and the file names after "--": seed names
        # come from the analysed repository (git diff --name-only), so a tracked
        # path like "--pre=x/run.sh" must never be parsed as an rg option.
        args = ["rg", "--json", "-n", "--no-messages", "--no-heading", "-e", pattern]
        if files:
            args.append("--")
            args.extend(files)
        try:
            proc = subprocess.run(
                args,
                cwd=str(self.project),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_SUBPROCESS_TIMEOUT,
                creationflags=no_window_flags(),
            )
        except (OSError, subprocess.SubprocessError):
            return []
        matches: list[tuple[str, str, int]] = []
        for raw in proc.stdout.splitlines():
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if obj.get("type") != "match":
                continue
            data = obj.get("data", {})
            path = data.get("path", {}).get("text", "")
            line = data.get("line_number")
            if not path or not isinstance(line, int):
                continue
            # rg prints `src\foo.py` on Windows; focus-map files are POSIX.
            posix = Path(path).as_posix()
            for submatch in data.get("submatches", []):
                text = submatch.get("match", {}).get("text", "")
                if text:
                    matches.append((text, posix, line))
        return matches

    @staticmethod
    def _merge(items: list[dict], seen: set[tuple], item: dict) -> None:
        key = (item["symbol"], item["file"])
        if key in seen:
            return
        seen.add(key)
        items.append(item)


