"""Tests for the retrieval benchmark, plus the benchmark itself as a gate.

`test_bench_vault_meets_baseline` is the regression gate: it runs the checked-in
fixture vault against the checked-in gold set and fails if retrieval quality
drops below the measured baseline. Any ranking change has to move these numbers
deliberately.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from obsidian_wiki.evaluate import (
    GoldError,
    _redundant_pages,
    load_goldset,
    render_text,
    run_eval,
)

BENCH = Path(__file__).parent / "fixtures" / "bench"
BENCH_VAULT = BENCH / "vault"
BENCH_GOLD = BENCH / "gold.jsonl"
BENCH_CJK = Path(__file__).parent / "fixtures" / "bench_cjk"
BENCH_CJK_VAULT = BENCH_CJK / "vault"
BENCH_CJK_GOLD = BENCH_CJK / "gold.jsonl"

#: Measured on the checked-in fixture (2026-09, pure lexical index), minus a
#: small margin. Raise these when retrieval genuinely improves — an embedding
#: index should move recall@5 and MRR well past them.
#: Re-measured on 2026-12-15 after `_raw/` notes joined the index and three
#: `_raw` cases were added to the gold set: recall@1 0.870, recall@5 0.957,
#: mrr 0.913. The floors below keep their original shape with a wider margin,
#: and now also guard the `_raw` default: deleting it drops recall@1 to 0.783.
BASELINE = {
    "recall@1": 0.84,
    "recall@5": 0.92,
    "mrr": 0.88,
    "intent_accuracy": 1.00,
}

#: The Chinese benchmark mirrors the user's actual query language. Its seven
#: cases include two `_raw`-only answers, so this gate protects both CJK
#: bigram matching and the default inclusion of rough notes in retrieval.
#: Measured on 2026-12-16: recall@1/3/5 and MRR are all 1.000.
CJK_BASELINE = {
    "recall@1": 1.00,
    "recall@5": 1.00,
    "mrr": 1.00,
}


def _write_gold(tmp_path: Path, lines: list[str]) -> Path:
    path = tmp_path / "gold.jsonl"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _page(vault: Path, relpath: str, summary: str) -> None:
    path = vault / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join([
            "---",
            f"title: {path.stem}",
            "category: concepts",
            "tags: [test]",
            "sources: [manual]",
            "created: 2026-01-01",
            "updated: 2026-01-01",
            f"summary: {summary}",
            "---",
            f"# {path.stem}",
        ]) + "\n",
        encoding="utf-8",
    )


def _page_with_body(
    vault: Path, relpath: str, summary: str, body: str, *, title: str | None = None
) -> None:
    """A page whose body is supplied, so two slugs can carry the same text."""
    path = vault / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join([
            "---",
            f"title: {title or path.stem}",
            "category: concepts",
            "tags: [test]",
            "sources: [manual]",
            "created: 2026-01-01",
            "updated: 2026-01-01",
            f"summary: {summary}",
            "---",
            body,
        ]) + "\n",
        encoding="utf-8",
    )


# --- gold set parsing ------------------------------------------------------

def test_load_goldset_skips_blanks_and_comments(tmp_path: Path) -> None:
    gold = _write_gold(tmp_path, [
        "# a section header",
        "",
        '{"q": "alpha", "expect": "concepts/alpha.md"}',
        '{"q": "beta", "intent": "hubs"}',
    ])

    cases = load_goldset(gold)

    assert [c["q"] for c in cases] == ["alpha", "beta"]
    assert cases[0]["expect"] == ["concepts/alpha.md"], "a bare string becomes a list"
    assert cases[1]["expect"] == []
    assert cases[1]["intent"] == "hubs"


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{not json}", "invalid JSON"),
        ('["alpha"]', "expected a JSON object"),
        ('{"expect": ["a.md"]}', 'no non-empty "q"'),
        ('{"q": "alpha", "expect": {"a": 1}}', '"expect" must be'),
        ('{"q": "alpha"}', "scores nothing"),
    ],
)
def test_load_goldset_reports_the_offending_line(tmp_path: Path, line: str, message: str) -> None:
    gold = _write_gold(tmp_path, ['{"q": "ok", "intent": "hubs"}', line])

    with pytest.raises(GoldError) as excinfo:
        load_goldset(gold)

    assert message in str(excinfo.value)
    assert "gold.jsonl:2" in str(excinfo.value)


def test_load_goldset_rejects_an_empty_file(tmp_path: Path) -> None:
    with pytest.raises(GoldError, match="no cases found"):
        load_goldset(_write_gold(tmp_path, ["# nothing but a comment"]))


# --- scoring ---------------------------------------------------------------

def test_expect_matches_path_stem_or_wikilink(tmp_path: Path) -> None:
    """A gold set must survive a page moving between category folders."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha is a distinctive topic.")

    for spelling in ("concepts/alpha.md", "concepts/alpha", "alpha", "[[alpha]]"):
        report = run_eval(vault, [{"q": "alpha", "expect": [spelling], "intent": None, "as_of": None}])
        assert report["metrics"]["recall@1"] == 1.0, spelling


def test_recall_and_mrr_reflect_rank(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha names the primary subject.")
    _page(vault, "concepts/beta.md", "Beta mentions alpha only in passing.")

    report = run_eval(vault, [
        {"q": "alpha", "expect": ["concepts/beta.md"], "intent": None, "as_of": None},
    ])

    # beta ranks second behind the title match, so it misses @1 but makes @3.
    assert report["metrics"]["recall@1"] == 0.0
    assert report["metrics"]["recall@3"] == 1.0
    assert report["metrics"]["mrr"] == 0.5


def test_stale_gold_path_is_reported_apart_from_ranking(tmp_path: Path) -> None:
    """A renamed page must read as a stale gold path, not as a ranking miss."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha names the primary subject.")

    report = run_eval(vault, [
        {"q": "alpha", "expect": ["concepts/renamed-away"], "intent": None, "as_of": None},
    ])

    assert report["stale_expectations"] == [
        {"q": "alpha", "line": None, "entries": ["concepts/renamed-away"]}
    ]
    assert "stale gold: 1 case(s)" in render_text(report)


def test_query_deduplicates_should_read_and_the_redundancy_metric_is_zero(tmp_path: Path) -> None:
    """A duplicate is removed and its reading slot goes to different evidence."""
    vault = tmp_path / "vault"
    body = "# Shared\n\nThe same knowledge, written twice."
    _page_with_body(vault, "concepts/alpha.md", "Alpha topic.", body)
    _page_with_body(vault, "concepts/alpha-copy.md", "Alpha topic.", body)
    _page_with_body(vault, "concepts/beta.md", "Alpha topic.", "# Beta\n\nDifferent knowledge.")

    report = run_eval(vault, [
        {"q": "alpha topic shared knowledge", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None},
    ])

    assert report["metrics"]["should_read_redundancy"] == 0.0
    assert report["cases_detail"][0]["redundant"] == 0


def test_redundant_pages_counts_only_repeated_known_bodies() -> None:
    fingerprints = {"a.md": "same", "b.md": "same", "c.md": "different"}

    assert _redundant_pages(["a.md", "b.md", "c.md", "unindexed.md"], fingerprints) == 1


def test_redundancy_maximum_gates_status_and_rendering(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page_with_body(
        vault, "concepts/alpha.md", "Alpha topic.", "# Alpha\n\nA distinct body.", title="Topic reference"
    )
    _page_with_body(
        vault, "concepts/beta.md", "Alpha topic.", "# Beta\n\nAnother distinct body.", title="Topic reference"
    )

    cases = [{"q": "topic reference", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None}]
    report = run_eval(vault, cases, thresholds={"max_redundancy": 0.0})

    assert report["status"] == "pass"
    assert report["max_thresholds"] == {"should_read_redundancy": 0.0}

    with patch(
        "obsidian_wiki.graphrag.query",
        return_value={
            "candidates": [{"page": "concepts/alpha.md"}, {"page": "concepts/beta.md"}],
            "should_read": ["concepts/alpha.md", "concepts/beta.md"],
            "answer_type": "direct",
        },
    ), patch(
        "obsidian_wiki.evaluate._body_fingerprints",
        return_value={"concepts/alpha.md": "same", "concepts/beta.md": "same"},
    ):
        excessive = run_eval(vault, cases, thresholds={"max_redundancy": 0.0})

    assert excessive["metrics"]["should_read_redundancy"] == 0.5
    assert excessive["violations"] == [
        {
            "metric": "should_read_redundancy",
            "threshold": 0.0,
            "actual": 0.5,
            "kind": "max",
        }
    ]
    assert "above maximum: should_read_redundancy 0.500 > 0.000" in render_text(excessive)

    unmeasured = run_eval(
        vault,
        [{"q": "what clusters do I have?", "expect": [], "intent": "clusters", "as_of": None}],
        thresholds={"max_redundancy": 0.0},
    )
    assert unmeasured["status"] == "fail"
    assert unmeasured["violations"] == [
        {
            "metric": "should_read_redundancy",
            "threshold": 0.0,
            "actual": None,
            "kind": "max",
        }
    ]
    assert "above maximum: should_read_redundancy" in render_text(unmeasured)


def test_should_read_redundancy_is_zero_for_distinct_pages(tmp_path: Path) -> None:
    """Different bodies are not redundant, even when both are correct."""
    vault = tmp_path / "vault"
    _page_with_body(vault, "concepts/alpha.md", "Alpha topic.", "# Alpha\n\nFirst section about alpha.")
    _page_with_body(vault, "concepts/beta.md", "Alpha topic.", "# Beta\n\nSecond section about beta.")

    report = run_eval(vault, [
        {"q": "alpha topic beta", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None},
    ])

    assert report["metrics"]["should_read_redundancy"] == 0.0


def test_should_read_redundancy_is_unmeasured_without_a_should_read(tmp_path: Path) -> None:
    """No `should_read` means nothing to judge — the metric stays unmeasured."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")

    report = run_eval(vault, [
        {"q": "configuration deployment", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None},
    ])

    assert report["metrics"]["should_read_redundancy"] is None


def test_a_total_miss_scores_zero_and_is_listed_as_a_failure(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")

    report = run_eval(vault, [
        {"q": "zzzznothing", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None},
    ])

    assert report["metrics"]["recall@5"] == 0.0
    assert report["metrics"]["mrr"] == 0.0
    assert report["failures"][0]["rank"] is None


def test_intent_only_cases_score_intent_and_not_recall(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")

    report = run_eval(vault, [
        {"q": "what clusters do I have?", "expect": [], "intent": "clusters", "as_of": None},
    ])

    assert report["metrics"]["intent_accuracy"] == 1.0
    assert report["metrics"]["recall@5"] is None, "no retrieval cases to average"
    assert report["scored"] == {"retrieval": 0, "intent": 1, "should_read": 0}


def test_top_n_is_floored_at_the_largest_reported_cutoff(tmp_path: Path) -> None:
    """--top 1 must not report recall@5 as if ranks 2-5 came back empty."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha names the primary subject.")
    _page(vault, "concepts/beta.md", "Beta mentions alpha only in passing.")

    report = run_eval(
        vault,
        [{"q": "alpha", "expect": ["concepts/beta.md"], "intent": None, "as_of": None}],
        top_n=1,
    )

    assert report["metrics"]["recall@5"] == 1.0


def test_thresholds_gate_the_status(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")
    cases = [{"q": "zzzznothing", "expect": ["concepts/alpha.md"], "intent": None, "as_of": None}]

    assert run_eval(vault, cases)["status"] == "pass", "no thresholds means no gate"

    gated = run_eval(vault, cases, thresholds={"min_recall": 0.5})
    assert gated["status"] == "fail"
    assert gated["violations"] == [
        {"metric": "recall@5", "threshold": 0.5, "actual": 0.0}
    ]


def test_an_unmeasurable_metric_fails_its_threshold(tmp_path: Path) -> None:
    """Gating on recall with only intent cases is a broken gate, not a pass."""
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")

    report = run_eval(
        vault,
        [{"q": "what clusters do I have?", "expect": [], "intent": "clusters", "as_of": None}],
        thresholds={"min_recall": 0.5},
    )

    assert report["status"] == "fail"
    assert report["violations"][0]["actual"] is None


def test_render_text_survives_unmeasured_metrics(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")
    report = run_eval(vault, [
        {"q": "what clusters do I have?", "expect": [], "intent": "clusters", "as_of": None},
    ])

    text = render_text(report)

    assert "n/a" in text
    assert "status: pass" in text


# --- the benchmark ---------------------------------------------------------

def test_bench_vault_meets_baseline() -> None:
    report = run_eval(BENCH_VAULT, load_goldset(BENCH_GOLD))

    below = {
        metric: (report["metrics"][metric], floor)
        for metric, floor in BASELINE.items()
        if report["metrics"][metric] is None or report["metrics"][metric] < floor
    }
    assert not below, f"retrieval regressed (actual, floor): {below}"
    assert report["scored"]["should_read"] >= 19
    assert report["metrics"]["should_read_precision"] >= 0.74


def test_bench_cjk_vault_meets_baseline() -> None:
    report = run_eval(BENCH_CJK_VAULT, load_goldset(BENCH_CJK_GOLD))

    below = {
        metric: (report["metrics"][metric], floor)
        for metric, floor in CJK_BASELINE.items()
        if report["metrics"][metric] is None or report["metrics"][metric] < floor
    }
    assert not below, f"Chinese retrieval regressed (actual, floor): {below}"
    assert report["scored"]["should_read"] == 7
    assert report["metrics"]["should_read_precision"] >= 0.50


def test_bench_gold_sets_expect_pages_that_exist() -> None:
    """A typo'd `expect` path silently depresses recall forever — catch it here."""
    for vault, gold in ((BENCH_VAULT, BENCH_GOLD), (BENCH_CJK_VAULT, BENCH_CJK_GOLD)):
        stems = {path.stem for path in vault.rglob("*.md")}
        paths = {path.relative_to(vault).as_posix() for path in vault.rglob("*.md")}

        missing = [
            item
            for case in load_goldset(gold)
            for item in case["expect"]
            if item not in paths and Path(item).stem not in stems
        ]

        assert missing == []


# --- CLI -------------------------------------------------------------------

def _run(*args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).parents[1])
    return subprocess.run(
        [sys.executable, "-m", "obsidian_wiki.cli", *args],
        capture_output=True, check=False, text=True, env=env,
    )


def test_eval_cli_emits_json_and_exits_zero() -> None:
    result = _run("eval", "--vault", str(BENCH_VAULT), "--gold", str(BENCH_GOLD), "--json")

    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "pass"
    assert payload["cases"] == 29
    assert payload["gold"] == str(BENCH_GOLD)


def test_eval_cli_exits_one_below_threshold() -> None:
    result = _run(
        "eval", "--vault", str(BENCH_VAULT), "--gold", str(BENCH_GOLD), "--min-recall", "1.01"
    )

    assert result.returncode == 1
    assert "below threshold" in result.stdout


def test_eval_cli_exits_one_when_redundancy_is_unmeasurable(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")
    gold = _write_gold(tmp_path, [
        '{"q": "what clusters do I have?", "intent": "clusters"}',
    ])

    result = _run(
        "eval", "--vault", str(vault), "--gold", str(gold), "--max-redundancy", "0"
    )

    assert result.returncode == 1
    assert "above maximum: should_read_redundancy" in result.stdout


def test_eval_cli_defaults_the_gold_set_to_vault_meta(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha is a distinctive topic.")
    (vault / "_meta").mkdir(parents=True)
    (vault / "_meta" / "eval.jsonl").write_text(
        '{"q": "alpha", "expect": ["concepts/alpha.md"]}\n', encoding="utf-8"
    )

    result = _run("eval", "--vault", str(vault), "--json")

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["metrics"]["recall@1"] == 1.0


def test_eval_cli_explains_a_missing_gold_set(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _page(vault, "concepts/alpha.md", "Alpha.")

    result = _run("eval", "--vault", str(vault))

    assert result.returncode == 1
    assert "no gold set at" in result.stderr
    assert str(Path("_meta/eval.jsonl")) in result.stderr  # a native path
