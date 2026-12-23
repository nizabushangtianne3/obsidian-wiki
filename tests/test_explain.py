"""`--explain`: an answer says why it came out as it did, from the computation that produced it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from obsidian_wiki import cli
from obsidian_wiki.context_pack import recall_brief
from obsidian_wiki.graphrag import query


def _page(vault: Path, rel: str, title: str, summary: str = "", *, body: str = "", extra: str = "") -> str:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {title}\nsummary: {summary}\n{extra}---\n# {title}\n{body}\n", encoding="utf-8"
    )
    return rel


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "vault"
    _page(root, "concepts/alpha.md", "Alpha deployment", "Alpha deployment steps and rollback.", body="[[beta]]")
    _page(root, "concepts/beta.md", "Beta deployment", "Beta deployment steps and rollback.", body="[[alpha]]")
    _page(root, "concepts/gamma.md", "Gamma deployment", "Gamma deployment steps and rollback.")
    _page(root, "concepts/unrelated.md", "Unrelated", "Nothing about deploying here.")
    return root


def test_the_explanation_is_recorded_by_the_computation_that_made_the_answer(vault: Path) -> None:
    plain = query(vault, "deployment rollback")
    explained = query(vault, "deployment rollback", explain=True, max_should_read=2)
    assert "explain" not in plain
    assert {key: value for key, value in explained.items() if key != "explain"} == query(
        vault, "deployment rollback", max_should_read=2
    )
    explain = explained["explain"]
    assert explain["terms"]["used"] == ["deployment", "rollback"] and explain["terms"]["dropped"] == []
    assert explain["scope"] == {
        "indexed": 4, "retrievable": 4, "historical_excluded": 0, "path_prefix": None,
        "searched": 4, "raw_included": True,
    }
    top = explain["ranking"]["rows"][0]
    # 6 for the title hit + 2 for the summary hit, +0.2 for its two links.
    assert (top["page"], top["rank"], top["score"], top["base"]) == ("concepts/alpha.md", 1, 8.2, 8.0)
    assert [(hit["term"], hit["field"], hit["points"]) for hit in top["hits"]] == [
        ("deployment", "title", 6.0), ("rollback", "summary", 2.0),
    ]
    assert top["score"] == explained["candidates"][0]["score"]
    assert (top["outcome"], top["outcome_detail"]) == ("read", "position 1 of should_read")
    assert explain["gates"]["terms_required"] == 2
    assert explain["gates"]["strong_pages"] == [
        "concepts/alpha.md", "concepts/beta.md", "concepts/gamma.md",
    ]
    assert explain["reading"] == {
        "limit": 2, "list": ["concepts/alpha.md", "concepts/beta.md"],
        "skipped": [{"page": "concepts/gamma.md", "reason": "beyond the reading limit (2)"}],
    }


def test_dropped_words_and_the_gate_that_keeps_a_weak_match_out(vault: Path) -> None:
    explain = query(vault, "what is the alpha thing", explain=True)["explain"]
    assert explain["terms"]["used"] == ["alpha", "thing"]
    assert {item["word"]: item["why"] for item in explain["terms"]["dropped"]} == {
        "what": "a stop word", "is": "a stop word", "the": "a stop word",
    }
    weak = explain["ranking"]["rows"][0]
    assert weak["page"] == "concepts/alpha.md" and weak["outcome"] == "not read"
    assert weak["outcome_detail"] == "matches only 1 term; should_read requires at least 2"
    assert explain["gates"]["index_only"] is True
    assert explain["gates"]["why_index_only"] == (
        "no candidate matched as many distinct terms as should_read requires (2)"
    )


def test_a_structural_answer_explains_why_no_page_is_opened(vault: Path) -> None:
    explain = query(vault, "what breaks if I delete beta?", explain=True)["explain"]
    assert explain["answer_type"] == "impact"
    assert explain["gates"]["why_index_only"] == "a structural answer (impact): read from the graph, no page is opened"
    assert explain["ranking"]["rows"]
    assert {row["outcome_detail"] for row in explain["ranking"]["rows"]} == {
        "structural answer: no page is opened"
    }


def test_page_verdicts_name_the_first_rule_that_kept_a_page_out(vault: Path) -> None:
    def verdict(question: str, ref: str, **options) -> dict:
        return query(vault, question, explain=True, explain_page=ref, **options)["explain"]["page"]

    read = verdict("alpha deployment", "concepts/alpha.md")
    assert (read["verdict"], read["rank"], read["detail"]) == ("read", 1, "position 1 of should_read")
    assert read["hits"] == [{"term": "alpha", "field": "exact", "points": 10.0},
                            {"term": "deployment", "field": "title", "points": 6.0}]

    # A stem resolves too, and the answer does not change with --page.
    assert verdict("alpha deployment", "beta", top_n=1)["detail"] == (
        "below the top 1 (--top); raise --top to see it among the candidates"
    )
    assert verdict("alpha deployment", "beta", top_n=1)["verdict"] == "cut"

    limited = verdict("deployment rollback", "concepts/gamma.md", max_should_read=2)
    assert (limited["verdict"], limited["detail"]) == ("not read", "beyond the reading limit (2)")

    weak = verdict("beta thing", "concepts/beta.md")
    assert (weak["verdict"], weak["detail"]) == (
        "not read", "matches only 1 term; should_read requires at least 2",
    )

    none = verdict("alpha deployment", "concepts/unrelated.md")
    assert (none["verdict"], none["score"], none["hits"]) == ("no match", 0.0, [])
    assert "a body is never scored" in none["detail"]

    missing = verdict("alpha deployment", "concepts/nowhere.md")
    assert (missing["verdict"], missing["page"]) == ("not indexed", None)

    (vault / "_raw").mkdir()
    (vault / "_raw" / "2026-01-01-alpha.md").write_text(
        "---\ntitle: Alpha notes\n---\n# Alpha notes\nAlpha deployment log.\n", encoding="utf-8"
    )
    raw = verdict("alpha deployment", "_raw/2026-01-01-alpha.md", include_raw=False)
    assert raw["verdict"] == "not indexed" and "--skip-raw" in raw["detail"]
    found = verdict("alpha notes", "_raw/2026-01-01-alpha.md")
    assert (found["verdict"], found["page"]) == ("read", "_raw/2026-01-01-alpha.md")

    _page(vault, "concepts/old.md", "Old deployment", "Old alpha deployment.",
          extra="valid_until: 2020-01-01\n")
    old = verdict("alpha deployment", "concepts/old.md")
    assert old["verdict"] == "historical" and "valid until 2020-01-01" in old["detail"]
    assert verdict("alpha deployment", "concepts/old.md", include_historical=True,
                   max_should_read=10)["verdict"] == "read"

    scoped = verdict("alpha deployment", "concepts/alpha.md", path_prefix="skills")
    assert scoped["verdict"] == "out of scope"


def test_a_duplicate_body_says_which_page_is_listed_instead(tmp_path: Path) -> None:
    root = tmp_path / "vault"
    for name in ("dup-a", "dup-b"):
        (root / "concepts").mkdir(parents=True, exist_ok=True)
        (root / "concepts" / f"{name}.md").write_text(
            f"---\ntitle: {name} deployment\nsummary: {name} deployment copy.\n---\n"
            "# Same\n\nIdentical text.\n",
            encoding="utf-8",
        )
    explain = query(root, "dup deployment", explain=True, explain_page="concepts/dup-b.md")["explain"]
    assert explain["reading"]["list"] == ["concepts/dup-a.md"]
    assert explain["reading"]["skipped"] == [
        {"page": "concepts/dup-b.md", "reason": "same body as concepts/dup-a.md, which is listed instead"}
    ]
    assert explain["page"]["verdict"] == "not read"
    assert explain["page"]["detail"] == "same body as concepts/dup-a.md, which is listed instead"


def test_the_cli_prints_the_explanation_only_when_asked(vault: Path, capsys) -> None:
    assert cli.main(["query", "alpha deployment", "--vault", str(vault)]) == 0
    assert "explain:" not in capsys.readouterr().out
    assert cli.main(["query", "alpha deployment", "--vault", str(vault), "--explain", "--page", "unrelated"]) == 0
    out = capsys.readouterr().out
    assert "explain:" in out and "terms:    alpha, deployment" in out
    assert "page concepts/unrelated.md: no match." in out
    assert "-> read: position 1 of should_read" in out
    assert "not read: concepts/gamma.md" not in out  # the default limit of 3 reads it
    assert cli.main(["query", "alpha deployment", "--vault", str(vault), "--json"]) == 0
    assert "explain" not in json.loads(capsys.readouterr().out)
    # --page implies --explain, and the JSON carries the whole record.
    assert cli.main(["query", "alpha deployment", "--vault", str(vault), "--page", "unrelated", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["explain"]["page"]["verdict"] == "no match"
    assert payload["explain"]["ranking"]["rows"][0]["hits"][0]["field"] == "exact"
    # `graph-query` prints JSON only; the same two flags add the same record.
    assert cli.main(["graph-query", str(vault), "deployment rollback", "--explain", "--page", "unrelated"]) == 0
    graph = json.loads(capsys.readouterr().out)
    assert graph["explain"]["terms"]["used"] == ["deployment", "rollback"]
    assert graph["explain"]["page"]["verdict"] == "no match"
    assert [row["outcome"] for row in graph["explain"]["ranking"]["rows"]] == ["read", "read", "read"]
    assert cli.main(["graph-query", str(vault), "deployment rollback"]) == 0
    assert "explain" not in json.loads(capsys.readouterr().out)


def _note(vault: Path, rel: str, title: str, summary: str, tags: str = "[]") -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: {title}\ntags: {tags}\nsummary: {summary}\n---\n# {title}\n", encoding="utf-8"
    )


def test_recall_explains_the_gate_each_page_met_or_failed(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _note(vault, "concepts/rate-limiting.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api, backend]")
    _note(vault, "concepts/api-gateway.md", "API gateway", "Routes requests to the backend.")
    _note(vault, "skills/pypi-release.md", "PyPI release", "How the package ships to PyPI.")
    prompt = "how should we do rate limiting on the api?"
    plain = recall_brief(vault, prompt)
    trace: dict = {}
    assert recall_brief(vault, prompt, explain=trace) == plain != ""
    assert trace["terms"]["used"] == ["api", "limiting", "rate"]
    assert {"term": "the", "why": "a stop word"} in trace["terms"]["dropped"]
    rows = {row["page"]: row for row in trace["pages"]}
    assert set(rows) == {"concepts/rate-limiting.md", "concepts/api-gateway.md"}
    passed = rows["concepts/rate-limiting.md"]
    assert (passed["passes"], passed["score"], passed["terms_hit"]) == (True, 17.0, 3)
    assert [(hit["term"], hit["points"]) for hit in passed["hits"]] == [("api", 3.0), ("limiting", 7.0), ("rate", 7.0)]
    failed = rows["concepts/api-gateway.md"]
    assert failed["reasons"] == ["scores 5, below min_score 7", "matches 1 distinct term; two must agree"]
    assert trace["gate"] == {"min_score": 7.0, "min_terms": 2, "max_notes": 4, "max_chars": 900}
    assert trace["listed"] == trace["passed"] == ["concepts/rate-limiting.md"] and trace["cut"] == []


def test_recall_explains_why_a_page_that_no_longer_holds_is_left_out(tmp_path: Path) -> None:
    """`--explain` exists to answer "why wasn't that page recalled". A page dropped
    before it is scored would vanish from it without a word, knowledge or `_raw/`."""
    vault = tmp_path / "vault"
    _note(vault, "concepts/rate-limiting.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api]")
    _note(vault, "concepts/old-rate-limiting.md", "Rate limiting (old)", "Leaky bucket rate limiting for APIs.", "[api]")
    _note(vault, "_raw/expired-rate-limiting.md", "Rate limiting draft", "Token bucket rate limiting for APIs, draft.", "[api]")
    old = vault / "concepts/old-rate-limiting.md"
    old.write_text(old.read_text(encoding="utf-8").replace("tags:", 'superseded_by: "[[rate-limiting]]"\ntags:', 1), encoding="utf-8")
    expired = vault / "_raw/expired-rate-limiting.md"
    expired.write_text(expired.read_text(encoding="utf-8").replace("tags:", "valid_until: 2020-01-01\ntags:", 1), encoding="utf-8")
    trace: dict = {}

    brief = recall_brief(vault, "how should we do rate limiting on the api?", explain=trace)

    assert trace["passed"] == ["concepts/rate-limiting.md"]
    assert "[[concepts/rate-limiting]]" in brief and "old-rate-limiting" not in brief and "expired" not in brief
    rows = {row["page"]: row for row in trace["pages"]}
    assert rows["concepts/old-rate-limiting.md"]["reasons"] == ["superseded by another page"]
    assert rows["_raw/expired-rate-limiting.md"]["reasons"] == ["outside its valid_from/valid_until window"]


def test_recall_explains_the_chinese_function_bigrams_it_dropped(tmp_path: Path) -> None:
    """One table serves both paths: what `query --explain` reports as a dropped
    word, `recall --explain` reports as a dropped term. "我要的是完全无提示"
    used to reach a page through 我要/的是/完全 as well as through its topic."""
    vault = tmp_path / "vault"
    _note(vault, "concepts/silent.md", "Stop 钩子无感实录", "钩子自己写入，完全无提示、不出声。", "[hooks]")
    trace: dict = {}

    assert "[[concepts/silent]]" in recall_brief(vault, "我要的是完全无提示", explain=trace)

    assert set(trace["terms"]["used"]) == {"是完", "全无", "无提", "提示"}
    dropped = {item["term"]: item["why"] for item in trace["terms"]["dropped"]}
    assert dropped == {"我要": "a stop word", "要的": "a stop word", "的是": "a stop word", "完全": "a stop word"}


def test_a_page_sharing_only_function_bigrams_is_not_a_clue(tmp_path: Path) -> None:
    """Two pages, one question. The queue page has nothing topical in common
    with it — only 我要的是, 完全 — and before the table it scored 20 on five
    function bigrams and was listed second."""
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "prompt-queue.md").write_text(
        "---\ntitle: 消息排队\nsummary: 我要的是完全按顺序弹出。\ntags: [queue]\n---\n正文。\n", encoding="utf-8")
    _note(vault, "concepts/silent.md", "Stop 钩子无感实录", "钩子自己写入，完全无提示、一定沉淀。", "[hooks]")

    brief = recall_brief(vault, "我要的是完全无提示+一定沉淀")

    assert "[[concepts/silent]]" in brief and "prompt-queue" not in brief


def test_recall_names_the_pages_the_note_limit_cut(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    for index in range(5):
        _note(vault, f"concepts/copy-{index}.md", f"Rate limiting {index}",
              f"Token bucket rate limiting for APIs number {index}.", "[api]")
    trace: dict = {}
    recall_brief(vault, "how should we do rate limiting on the api?", explain=trace, max_notes=2)
    assert len(trace["listed"]) == 2
    assert trace["cut_count"] == len(trace["cut"]) == 3
    assert {item["reason"] for item in trace["cut"]} == {"beyond --max-notes 2"}


def test_recall_cli_offers_the_explanation_as_text_or_json(tmp_path: Path, capsys) -> None:
    vault = tmp_path / "vault"
    _note(vault, "concepts/rate-limiting.md", "Rate limiting", "Token bucket rate limiting for APIs.", "[api]")
    prompt = "how should we do rate limiting on the api?"
    assert cli.main(["recall", prompt, "--vault", str(vault)]) == 0
    assert "explain:" not in capsys.readouterr().out
    assert cli.main(["recall", prompt, "--vault", str(vault), "--explain"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("- [[concepts/rate-limiting]]")
    assert "explain:" in out and "gate:     a note needs min_score 7" in out
    assert "passes" in out and "rate->title + summary (+7)" in out
    assert cli.main(["recall", prompt, "--vault", str(vault), "--explain", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["explain"]["listed"] == ["concepts/rate-limiting.md"]
    assert payload["brief"].startswith("- [[")
