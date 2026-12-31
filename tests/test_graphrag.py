"""Tests for the GraphRAG query index module."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from obsidian_wiki import graphrag as g
from obsidian_wiki.graphrag import (
    _score,
    build_index,
    classify_query,
    find_path,
    query,
    rank_candidates,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def vault(tmp_path):
    v = tmp_path / "vault"
    v.mkdir()
    return v


def _page(vault: Path, name: str, *, title: str = "", summary: str = "",
          tags: list[str] | None = None, links: list[str] | None = None,
          tier: str = "supporting", category: str = "concepts") -> Path:
    lines = ["---", f"title: {title or name}"]
    if summary:
        lines.append(f"summary: {summary}")
    if tags:
        lines.append(f"tags: [{', '.join(tags)}]")
    lines.append(f"tier: {tier}")
    lines.append(f"category: {category}")
    lines.append("---")
    lines.append(f"# {title or name}")
    for lnk in (links or []):
        lines.append(f"[[{lnk}]]")
    p = vault / f"{name}.md"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


@pytest.fixture
def simple_vault(vault):
    _page(vault, "transformer", title="Transformer Architecture",
          summary="Self-attention mechanism for sequence modelling.",
          tags=["deep-learning", "nlp"], tier="core", links=["attention", "embedding"])
    _page(vault, "attention", title="Attention Mechanism",
          summary="Computes weighted sums over value vectors.",
          tags=["deep-learning"], links=["transformer"])
    _page(vault, "embedding", title="Word Embedding",
          summary="Dense vector representation of tokens.",
          tags=["nlp"])
    _page(vault, "python", title="Python",
          summary="General-purpose programming language.",
          tags=["programming"])
    return vault


# ---------------------------------------------------------------------------
# build_index
# ---------------------------------------------------------------------------

class TestBuildIndex:
    def test_returns_slugs(self, simple_vault):
        idx = build_index(simple_vault)
        assert "transformer" in idx
        assert "attention" in idx

    def test_reads_title(self, simple_vault):
        idx = build_index(simple_vault)
        assert idx["transformer"]["title"] == "Transformer Architecture"

    def test_reads_summary(self, simple_vault):
        idx = build_index(simple_vault)
        assert "Self-attention" in idx["transformer"]["summary"]

    def test_reads_tags(self, simple_vault):
        idx = build_index(simple_vault)
        assert "deep-learning" in idx["transformer"]["tags"]

    def test_reads_block_list_tags_as_last_frontmatter_key(self, vault):
        (vault / "block.md").write_text(
            "---\ntitle: block\ntags:\n  - alpha\n  - beta\n---\n# Block\n"
        )
        idx = build_index(vault)
        assert idx["block"]["tags"] == ["alpha", "beta"]

    def test_reads_tier(self, simple_vault):
        idx = build_index(simple_vault)
        assert idx["transformer"]["tier"] == "core"

    def test_out_links(self, simple_vault):
        idx = build_index(simple_vault)
        assert "attention" in idx["transformer"]["out_links"]

    def test_in_links_reverse(self, simple_vault):
        idx = build_index(simple_vault)
        assert "transformer" in idx["attention"]["in_links"]

    def test_empty_vault(self, vault):
        idx = build_index(vault)
        assert idx == {}

    def test_indexes_raw_dir_by_default(self, vault):
        (vault / "_raw").mkdir()
        _page(vault / "_raw", "draft", title="Draft")
        idx = build_index(vault)
        # The index key is the slug; `path` carries the vault-relative note.
        assert idx["draft"]["path"] == "_raw/draft.md"

    def test_skips_raw_dir_when_not_wanted(self, vault):
        (vault / "_raw").mkdir()
        _page(vault / "_raw", "draft", title="Draft")
        idx = build_index(vault, include_raw=False)
        assert "draft" not in idx

    def test_raw_index_skips_archived_and_tool_owned_subdirs(self, vault):
        """An ingest moves a processed source to `_raw/_archived/`.

        That file is a citation target, not current evidence: indexing it let a
        superseded detail answer a question the distilled page had settled.
        """
        (vault / "_raw").mkdir()
        _page(vault / "_raw", "draft", title="Live draft")
        (vault / "_raw" / "_archived").mkdir()
        _page(vault / "_raw" / "_archived", "old", title="Archived source")
        (vault / "_raw" / "_index").mkdir()
        _page(vault / "_raw" / "_index", "split", title="Folder index split")
        (vault / "_raw" / ".hidden").mkdir()
        _page(vault / "_raw" / ".hidden", "secret", title="Hidden note")

        paths = {entry["path"] for entry in build_index(vault).values()}

        assert paths == {"_raw/draft.md"}

    def test_reads_folded_block_scalar_summary(self, vault):
        # Regression for #156: `summary: >-` puts the real text on the next
        # indented line(s), not on the `summary:` line itself.
        (vault / "folded.md").write_text(
            "---\n"
            "title: >-\n"
            "  Folded Title\n"
            "summary: >-\n"
            "  Some text that wraps\n"
            "  onto a second line.\n"
            "category: concepts\n"
            "---\n"
            "# Folded\n"
        )
        idx = build_index(vault)
        assert idx["folded"]["title"] == "Folded Title"
        assert idx["folded"]["summary"] == "Some text that wraps onto a second line."

    def test_reads_literal_block_scalar_summary(self, vault):
        (vault / "literal.md").write_text(
            "---\n"
            "title: Literal\n"
            "summary: |-\n"
            "  Literal block text.\n"
            "category: concepts\n"
            "---\n"
            "# Literal\n"
        )
        idx = build_index(vault)
        assert idx["literal"]["summary"] == "Literal block text."


# ---------------------------------------------------------------------------
# rank_candidates
# ---------------------------------------------------------------------------

class TestRankCandidates:
    def test_exact_title_match_scores_highest(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["transformer"])
        assert result[0]["slug"] == "transformer"

    def test_tag_match_included(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["nlp"])
        slugs = [r["slug"] for r in result]
        assert "transformer" in slugs or "embedding" in slugs

    def test_no_match_returns_empty(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["zzznomatch"])
        assert result == []

    def test_core_tier_boosted(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["deep-learning"])
        # transformer is tier:core; attention is tier:supporting — transformer should score higher
        transformer_score = next((r["score"] for r in result if r["slug"] == "transformer"), 0)
        attention_score = next((r["score"] for r in result if r["slug"] == "attention"), 0)
        assert transformer_score > attention_score

    def test_respects_top_n(self, simple_vault):
        idx = build_index(simple_vault)
        result = rank_candidates(idx, ["deep-learning"], top_n=1)
        assert len(result) <= 1

    def test_negative_top_n_returns_no_candidates(self, simple_vault):
        idx = build_index(simple_vault)
        assert rank_candidates(idx, ["deep-learning"], top_n=-1) == []

    def test_negative_query_limits_return_no_candidates(self, simple_vault):
        result = query(simple_vault, "deep learning", top_n=-1, max_should_read=-1)
        assert result["candidates"] == [] and result["should_read"] == []

    def test_ranks_with_one_scoring_pass_per_page(self, simple_vault, monkeypatch):
        # The result set is unchanged by the single-pass refactor, so result
        # assertions cannot see it: guard the mechanism instead — every page
        # must be scored exactly once per ranking.
        idx = build_index(simple_vault)
        calls = []
        real = g._score_parts

        def spy(slug, entry, terms, pairs):
            calls.append(slug)
            return real(slug, entry, terms, pairs)

        monkeypatch.setattr(g, "_score_parts", spy)
        rank_candidates(idx, ["deep-learning", "transformer"])
        assert len(calls) == len(idx), f"expected one pass per page, got {len(calls)}"


# ---------------------------------------------------------------------------
# find_path
# ---------------------------------------------------------------------------

class TestFindPath:
    def test_direct_link(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "attention")
        assert path is not None
        assert "transformer" in path
        assert "attention" in path

    def test_same_node(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "transformer")
        assert path == ["transformer"]

    def test_unknown_node_returns_none(self, simple_vault):
        idx = build_index(simple_vault)
        path = find_path(idx, "transformer", "zzznone")
        assert path is None

    def test_multi_hop(self, vault):
        _page(vault, "a", links=["b"])
        _page(vault, "b", links=["c"])
        _page(vault, "c", links=[])
        idx = build_index(vault)
        path = find_path(idx, "a", "c")
        assert path is not None
        assert len(path) == 3

    def test_no_path_returns_none(self, vault):
        _page(vault, "x", links=[])
        _page(vault, "y", links=[])
        idx = build_index(vault)
        path = find_path(idx, "x", "y")
        assert path is None


# ---------------------------------------------------------------------------
# classify_query
# ---------------------------------------------------------------------------

class TestClassifyQuery:
    def test_direct_query(self):
        qt, terms = classify_query("What is a transformer?")
        assert qt == "direct"
        assert any("transformer" in t.lower() for t in terms)

    def test_path_query(self):
        qt, terms = classify_query("How is transformer connected to embedding?")
        assert qt == "path"
        assert len(terms) == 2

    def test_gap_query(self):
        qt, _ = classify_query("What do I not know about reinforcement learning?")
        assert qt == "gap"

    def test_list_query(self):
        qt, _ = classify_query("List all pages about deep learning")
        assert qt == "list"

    def test_stop_words_filtered(self):
        _, terms = classify_query("What is the difference?")
        assert "the" not in terms
        assert "is" not in terms

    def test_gap_query_strips_trailing_punctuation(self):
        # A trailing "?" used to survive on the gap path, leaving a term like
        # "mise?" that can never match a title, tag or summary.
        _, terms = classify_query("What don't I know about mise?")
        assert terms == ["mise"]

    def test_only_the_negated_form_is_a_gap_question(self):
        # "what do I know about X" is the plain lookup the wiki-query skill
        # documents; it used to fall down the gap branch.
        for q in ("What don't I know about mise?", "What do I not know about mise?",
                  "what gaps are there?", "what's missing?"):
            assert classify_query(q)[0] == "gap", q
        for q in ("What do I know about mise?", "what do I know about attention"):
            assert classify_query(q)[0] == "direct", q

    def test_list_query_strips_trailing_punctuation(self):
        _, terms = classify_query("List all pages about transformers?")
        assert "transformers" in terms
        assert not any(t.endswith("?") for t in terms)

    def test_gap_and_direct_agree_on_punctuation(self):
        # Both paths must yield the same term for the same subject.
        _, gap_terms = classify_query("What do I know about transformers?")
        _, direct_terms = classify_query("What is transformers?")
        assert "transformers" in gap_terms
        assert "transformers" in direct_terms

    def test_unsegmented_chinese_yields_character_bigrams(self):
        # str.split() sees a whole Chinese sentence as one word, which could
        # never match a title. CJK runs come out as bigrams instead — minus the
        # ones that are function words: "怎么" asks how, it names nothing.
        qt, terms = classify_query("闲鱼全店下架怎么操作")
        assert qt == "direct"
        assert terms == ["闲鱼", "鱼全", "全店", "店下", "下架", "架怎", "么操", "操作"]

    def test_mixed_text_keeps_the_ascii_word_and_bigrams_only_the_cjk_run(self):
        _, terms = classify_query("smart-retry 的活动去重键")
        assert terms == ["smart-retry", "的活", "活动", "动去", "去重", "重键"]


# ---------------------------------------------------------------------------
# query (integration)
# ---------------------------------------------------------------------------

def test_cjk_terms_match_inside_an_unspaced_title(tmp_path):
    # `\b` never fires between two ideographs, so a CJK term in the middle of
    # a title scored 0 before; CJK terms are matched anywhere they occur.
    _page(tmp_path, "takedown", title="闲鱼全店下架操作记录", summary="有在途订单的商品无下架按钮")
    index = build_index(tmp_path)
    entry = next(iter(index.values()))
    assert _score("takedown", entry, ["全店"]) > 0
    assert _score("takedown", entry, ["下架"]) > 0
    assert _score("takedown", entry, ["天气"]) == 0

    ranked = rank_candidates(index, classify_query("闲鱼全店下架怎么操作")[1], top_n=3)
    assert ranked[0]["page"] == "takedown.md"

class TestQuery:
    def test_returns_required_keys(self, simple_vault):
        result = query(simple_vault, "What is a transformer?")
        assert set(result.keys()) >= {"answer_type", "candidates", "path",
                                       "god_nodes_relevant", "should_read", "index_only"}

    def test_finds_exact_match(self, simple_vault):
        result = query(simple_vault, "transformer architecture")
        pages = [c["page"] for c in result["candidates"]]
        assert any("transformer" in p for p in pages)

    def test_path_query_populated(self, simple_vault):
        result = query(simple_vault, "How is transformer connected to embedding?")
        assert result["answer_type"] == "path"

    def test_exact_title_match_still_recommends_the_body(self, simple_vault):
        result = query(simple_vault, "Transformer Architecture")
        assert result["index_only"] is False
        assert result["should_read"] == ["transformer.md"]

    def test_multi_term_question_does_not_stop_at_a_high_scoring_summary(self, tmp_path):
        (tmp_path / "concepts").mkdir(parents=True)
        _page(
            tmp_path,
            "concepts/sync-guide",
            title="Vault sync",
            summary="Vault sync stores knowledge remotely.",
        )

        result = query(tmp_path, "vault sync network path")

        assert result["should_read"] == ["concepts/sync-guide.md"]
        assert result["index_only"] is False

    def test_empty_vault(self, vault):
        result = query(vault, "anything")
        assert result["candidates"] == []
        assert result["index_only"] is True

    def test_json_serialisable(self, simple_vault):
        result = query(simple_vault, "deep learning")
        json.dumps(result)

    def test_non_english_question_about_absent_topic_returns_no_candidates(self, simple_vault):
        # Regression for #191: short German function words ("ich", "über")
        # used to substring-match inside unrelated title words ("Architektur"),
        # scoring a page unrelated to the actual topic and flagging it
        # index_only — telling the agent it can answer without reading a page.
        result = query(simple_vault, "Was weiß ich über Kubernetes?")
        assert result["candidates"] == []
        assert result["index_only"] is False

    def test_mid_word_substring_does_not_match_title(self, simple_vault):
        idx = build_index(simple_vault)
        # "bed" sits mid-word inside "embedding" (em-BED-ding), not at a word
        # boundary. A bare substring check used to score this a title hit.
        result = rank_candidates(idx, ["bed"])
        assert result == []


# ---------------------------------------------------------------------------
# Aliases: a page answers to its other names
# ---------------------------------------------------------------------------

def _raw_page(vault: Path, name: str, front: str, body: str = "") -> None:
    (vault / f"{name}.md").write_text(f"---\n{front}\n---\n{body}\n", encoding="utf-8")


@pytest.fixture
def alias_vault(vault):
    _raw_page(vault, "retrieval-augmented-generation",
              "title: Retrieval Augmented Generation\naliases:\n  - RAG\n  - Grounded Answers\n"
              "summary: Fetch documents before answering.\ncategory: concepts",
              "[[vector-store]]")
    _page(vault, "vector-store", title="Vector Store", summary="Nearest neighbour lookup.",
          links=["prompt-caching", "retrieval-augmented-generation"])
    _page(vault, "prompt-caching", title="Prompt Caching", summary="Reuse a prefix.")
    return vault


class TestAliases:
    @pytest.mark.parametrize("front,expected", [
        ("aliases: [RAG, Grounded Answers]", ["RAG", "Grounded Answers"]),
        ("aliases: ['RAG', \"Grounded Answers\"]", ["RAG", "Grounded Answers"]),
        ("aliases:\n  - RAG\n  - Grounded Answers", ["RAG", "Grounded Answers"]),
        ("aliases:\n- RAG\n- Grounded Answers", ["RAG", "Grounded Answers"]),
        ("aliases: [\"RAG, naive\", Grounded Answers]", ["RAG, naive", "Grounded Answers"]),
        ("aliases: RAG", ["RAG"]),
        ("aliases: []", []),
        ("aliases:", []),
        ("aliases: null", []),
        ("tags: [llm]", []),
    ])
    def test_index_reads_aliases(self, vault, front, expected):
        _raw_page(vault, "p", f"title: P\n{front}")
        assert build_index(vault)["p"]["aliases"] == expected

    @pytest.mark.parametrize("question", ["RAG", "rag", "What is RAG?", "grounded answers"])
    def test_query_finds_page_by_alias(self, alias_vault, question):
        found = query(alias_vault, question)["candidates"]
        assert [c["page"] for c in found] == ["retrieval-augmented-generation.md"]
        assert found[0]["aliases"] == ["RAG", "Grounded Answers"]

    def test_exact_alias_outranks_partial_title(self, alias_vault):
        # A core page beats a partial match on the aliased one: only the exact name puts that one first.
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", summary="Scoring answers.", tier="core")
        found = query(alias_vault, "RAG")["candidates"]
        assert [c["page"] for c in found] == ["retrieval-augmented-generation.md", "rag-evaluation.md"]

    def test_merged_page_outranks_its_redirect_stub(self, alias_vault):
        # What wiki-dedup leaves behind: the old title is an alias of the page that
        # was kept, and an empty stub stays at the old path.
        _raw_page(alias_vault, "grounded-answers",
                  'title: Grounded Answers\nredirects_to: "[[retrieval-augmented-generation]]"\naliases: []')
        found = query(alias_vault, "Grounded Answers")["candidates"]
        assert found[0]["page"] == "retrieval-augmented-generation.md"

    def test_alias_kept_by_a_redirect_stub_names_the_merged_page(self, alias_vault):
        # wiki-dedup copies the old page's own aliases to the kept page and leaves them on the stub.
        _raw_page(alias_vault, "grounded-answers",
                  'title: Old Page\nredirects_to: "[[retrieval-augmented-generation]]"\naliases: [RAG]')
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", tier="core")
        for i in range(20):
            _page(alias_vault, f"run-{i}", title=f"Run {i}", links=["rag-evaluation"])
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_alias_matches_at_word_starts_only(self, alias_vault):
        assert query(alias_vault, "swers")["candidates"] == []

    def test_path_question_accepts_an_alias(self, alias_vault):
        answer = query(alias_vault, "how is RAG connected to Prompt Caching?")
        assert answer["path"] == ["retrieval-augmented-generation.md", "vector-store.md", "prompt-caching.md"]

    def test_impact_question_accepts_an_alias(self, alias_vault):
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"
        assert graph["direct_dependents"] == ["vector-store"]

    def test_subject_prefers_the_exact_alias_over_a_partial_title(self, alias_vault):
        # A well-linked core page scores above an exact name in plain ranking.
        _page(alias_vault, "rag-evaluation", title="RAG Evaluation", tier="core",
              links=["vector-store", "prompt-caching", "retrieval-augmented-generation"])
        for i in range(20):
            _page(alias_vault, f"run-{i}", title=f"Run {i}", links=["rag-evaluation"])
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_subject_prefers_the_page_titled_so(self, alias_vault):
        _page(alias_vault, "notes-2024", title="RAG", summary="The page called RAG.", tier="core")
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "notes-2024"

    def test_subject_with_a_shared_alias_falls_back_to_ranking(self, alias_vault):
        _raw_page(alias_vault, "a-rag-cloth", "title: Cleaning Cloth\naliases: [RAG]\ntier: peripheral")
        graph = query(alias_vault, "what breaks if I delete RAG")["graph"]
        assert graph["seed"] == "retrieval-augmented-generation"

    def test_hub_is_relevant_by_its_alias(self, alias_vault):
        assert query(alias_vault, "RAG")["god_nodes_relevant"] == ["retrieval-augmented-generation.md"]

    def test_hub_match_does_not_span_title_and_tag(self, vault):
        _page(vault, "a", title="Vector", tags=["store"], links=["b"])
        _page(vault, "b", title="Other")
        assert query(vault, "what breaks if I delete vector store")["god_nodes_relevant"] == []

    def test_page_without_aliases_keeps_its_payload(self, simple_vault):
        assert all("aliases" not in c for c in query(simple_vault, "transformer")["candidates"])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

class TestGraphQueryCLI:
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "obsidian_wiki.cli", *args],
            capture_output=True, text=True,
        )

    def test_outputs_json(self, simple_vault):
        proc = self._run("graph-query", str(simple_vault), "transformer")
        assert proc.returncode == 0
        data = json.loads(proc.stdout)
        assert "candidates" in data

    def test_pretty_flag(self, simple_vault):
        proc = self._run("graph-query", str(simple_vault), "transformer", "--pretty")
        assert proc.returncode == 0
        assert "\n  " in proc.stdout

    def test_missing_vault_exits_nonzero(self, tmp_path):
        proc = self._run("graph-query", str(tmp_path / "nope"), "anything")
        assert proc.returncode != 0


# ---------------------------------------------------------------------------
# Unified graph layer — bookkeeping files must not pollute the query graph
# ---------------------------------------------------------------------------

class TestBookkeepingExcluded:
    def test_index_log_hot_not_indexed(self, simple_vault):
        for name in ("index", "log", "hot", "_insights"):
            (simple_vault / f"{name}.md").write_text(
                "---\ntitle: %s\n---\n" % name
                + "\n".join(f"[[{p}]]" for p in ("transformer", "attention", "embedding", "python"))
            )
        idx = build_index(simple_vault)
        assert {"index", "log", "hot", "_insights"}.isdisjoint(idx)

    def test_path_does_not_route_through_index(self, simple_vault):
        """index.md links to everything; a path through it is meaningless."""
        (simple_vault / "index.md").write_text(
            "---\ntitle: Index\n---\n[[python]]\n[[embedding]]\n"
        )
        idx = build_index(simple_vault)
        path = find_path(idx, "python", "embedding")
        # python and embedding are genuinely disconnected without the index hub
        assert path is None or "index" not in path

    def test_real_path_still_found(self, simple_vault):
        idx = build_index(simple_vault)
        assert find_path(idx, "attention", "embedding") == ["attention", "transformer", "embedding"]

    def test_max_depth_respected(self, simple_vault):
        idx = build_index(simple_vault)
        assert find_path(idx, "attention", "embedding", max_depth=1) is None


# ---------------------------------------------------------------------------
# Structural intents
# ---------------------------------------------------------------------------

class TestStructuralClassification:
    @pytest.mark.parametrize("q,expected", [
        ("what breaks if I delete transformer", "impact"),
        ("what depends on transformer", "impact"),
        ("what links to attention", "impact"),
        ("blast radius of transformer", "impact"),
        ("which pages bridge my clusters", "bridges"),
        ("what would fragment my vault", "bridges"),
        ("what's central in my vault", "hubs"),
        ("show me the top hubs", "hubs"),
        ("what are my main topics", "hubs"),
        ("what clusters do I have", "clusters"),
        ("how is my wiki organised", "clusters"),
        ("show me surprising connections", "surprising"),
        ("any unexpected links?", "surprising"),
    ])
    def test_intent_detected(self, q, expected):
        assert classify_query(q)[0] == expected

    @pytest.mark.parametrize("q,expected", [
        ("how is transformer connected to embedding", "path"),
        ("what connects transformer and embedding", "path"),
        ("list all pages about nlp", "list"),
        ("what don't I know about attention", "gap"),
        ("what do I know about attention", "direct"),   # plain lookup, not a gap
        ("attention mechanism", "direct"),
    ])
    def test_existing_intents_unchanged(self, q, expected):
        assert classify_query(q)[0] == expected


class TestStructuralAnswers:
    def test_impact_lists_dependents(self, simple_vault):
        r = query(simple_vault, "what breaks if I delete transformer")
        g = r["graph"]
        assert r["answer_type"] == "impact" and r["index_only"] is True
        assert g["seed"] == "transformer"
        assert "attention" in g["direct_dependents"]

    def test_impact_unresolvable_falls_back(self, simple_vault):
        r = query(simple_vault, "what breaks if I delete zzz-nonexistent-qqq")
        assert r["answer_type"] == "direct"
        assert r["graph"] is None

    def test_hubs_ranked_by_degree(self, simple_vault):
        g = query(simple_vault, "what's central in my vault")["graph"]
        assert g["hubs"][0]["page"] == "transformer"
        assert "title" in g["hubs"][0]

    def test_bridges_have_betweenness(self, simple_vault):
        g = query(simple_vault, "which pages bridge my clusters")["graph"]
        assert all("betweenness" in b for b in g["bridges"])

    def test_clusters_have_cohesion(self, simple_vault):
        g = query(simple_vault, "what clusters do I have")["graph"]
        assert g["clusters"]
        for c in g["clusters"]:
            assert 0.0 <= c["cohesion"] <= 1.0
            assert isinstance(c["fragmented"], bool)

    def test_surprising_returns_list(self, simple_vault):
        g = query(simple_vault, "show me surprising connections")["graph"]
        assert isinstance(g["connections"], list)

    def test_non_structural_query_has_no_graph_payload(self, simple_vault):
        assert query(simple_vault, "attention mechanism")["graph"] is None
        assert query(simple_vault, "what don't I know about attention")["graph"] is None

    def test_structural_queries_need_no_page_reads(self, simple_vault):
        for q in ("what's central in my vault", "what clusters do I have",
                  "which pages bridge my clusters", "show me surprising connections"):
            r = query(simple_vault, q)
            assert r["index_only"] is True, q
            assert r["should_read"] == [], q


def test_query_scope_empty_vault_and_prefix_boundary(tmp_path):
    from obsidian_wiki.graphrag import query

    assert query(tmp_path, "x", path_prefix="a")["scope"] == {
        "path_prefix": "a", "searched": 0, "indexed": 0, "public_only": False,
    }
    for rel in ("projects/a/page.md", "projects/ab/page.md"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True)
        f.write_text("---\ntitle: Page\nsummary: page\n---\npage\n")
    out = query(tmp_path, "page", path_prefix="projects/a/")
    assert out["scope"] == {"path_prefix": "projects/a", "searched": 1, "indexed": 2,
                            "public_only": False}
    assert [c["page"] for c in out["candidates"]] == ["projects/a/page.md"]


# ---------------------------------------------------------------------------
# _raw retrieval (on by default; `include_raw=False` opts out)
# ---------------------------------------------------------------------------

@pytest.fixture
def raw_vault(vault):
    (vault / "concepts").mkdir(parents=True)
    _page(vault, "concepts/canonical", title="Rate limiting",
          summary="Token bucket rate limiting for APIs.", tags=["api"], tier="core")
    raw = vault / "_raw" / "2026-12-15-pricing-notes.md"
    raw.parent.mkdir(parents=True)
    # A raw note is rough: it carries an H1 and no tidy frontmatter summary.
    raw.write_text("---\ntitle: Pricing notes\n---\n# Pricing notes\n"
                   "Rate limiting pricing experiments and API tiers.\n", encoding="utf-8")
    return vault


def test_raw_notes_are_skipped_by_default(raw_vault):
    # The rough notes hold the most detailed original evidence, so they are part
    # of a search by default; `include_raw=False` is the deliberate opt-out.
    result = query(raw_vault, "rate limiting pricing")
    pages = [c["page"] for c in result["candidates"]]
    assert "_raw/2026-12-15-pricing-notes.md" in pages
    assert any(c["raw"] is True for c in result["candidates"])


def test_include_raw_false_keeps_the_knowledge_pages_only(raw_vault):
    result = query(raw_vault, "rate limiting pricing", include_raw=False)
    assert [c["page"] for c in result["candidates"]] == ["concepts/canonical.md"]
    assert all(c["raw"] is False for c in result["candidates"])


def test_raw_hits_are_flagged_and_the_canonical_page_still_leads(raw_vault):
    result = query(raw_vault, "rate limiting pricing", include_raw=True)
    pages = [c["page"] for c in result["candidates"]]
    assert "concepts/canonical.md" in pages
    assert "_raw/2026-12-15-pricing-notes.md" in pages

    raw_hit = next(c for c in result["candidates"] if c["page"].startswith("_raw/"))
    assert raw_hit["raw"] is True
    assert raw_hit["title"] == "Pricing notes"
    # A raw note is evidence for where the detail lives, never a distilled answer:
    # the canonical page still wins.
    assert pages[0] == "concepts/canonical.md"


def test_include_raw_without_a_raw_dir_changes_nothing(vault):
    before = query(vault, "attention mechanism")
    after = query(vault, "attention mechanism", include_raw=False)
    assert [c["page"] for c in after["candidates"]] == [c["page"] for c in before["candidates"]]


def test_a_raw_note_does_not_outrank_the_page_that_covers_the_question(tmp_path):
    """A rough note is evidence, not the distilled answer.

    The note quotes the incident end to end and therefore scores higher on the
    words of the question. The distilled page is the one that actually covers
    the topic, so it has to lead — otherwise the agent reads the incident log
    instead of the concept and never learns the topic.
    """
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/sync-architecture", title="Sync architecture",
          summary="Knowledge vault sync to GitHub private repository over a local proxy.",
          tags=["sync"], tier="core")
    raw = tmp_path / "_raw" / "2026-12-14-sync-setup.md"
    raw.parent.mkdir(parents=True)
    raw.write_text(
        "---\n"
        "title: Sync setup notes\n"
        "summary: Knowledge vault sync to GitHub private repository setup details "
        "with network path and retry behaviour.\n"
        "---\n"
        "# Sync setup notes\n"
        "Knowledge vault sync to GitHub private repository over a local proxy.\n",
        encoding="utf-8",
    )

    result = query(tmp_path, "knowledge vault sync to GitHub private repository")
    pages = [c["page"] for c in result["candidates"]]

    assert pages[0] == "concepts/sync-architecture.md"
    assert "_raw/2026-12-14-sync-setup.md" in pages


def test_a_raw_note_that_holds_the_only_answer_is_not_demoted(tmp_path):
    """Demotion must not cost recall.

    When no distilled page covers the question, the note *is* the answer: it
    matched four of the question's words while the only rival matched one
    incidental word. A shared word is not competition, so the note keeps the
    lead.
    """
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/token-bucket", title="Token bucket",
          summary="A rate limiting algorithm holding a refilling bucket of tokens.",
          tags=["api"], tier="core")
    raw = tmp_path / "_raw" / "2026-05-11-pricing-spike.md"
    raw.parent.mkdir(parents=True)
    raw.write_text(
        "---\n"
        "title: Pricing spike notes\n"
        "summary: The per-client bucket was enforced at 30 rps instead of the "
        "negotiated 60 rps because the tier label was missing from the request "
        "header the internal test harness sends.\n"
        "---\n"
        "# Pricing spike notes\n"
        "The per-client bucket was enforced at 30 rps instead of the negotiated 60 rps.\n",
        encoding="utf-8",
    )

    result = query(
        tmp_path,
        "what made the per-client bucket cap at 30 instead of the negotiated 60?",
    )
    pages = [c["page"] for c in result["candidates"]]

    assert pages[0] == "_raw/2026-05-11-pricing-spike.md"


def test_a_single_term_overlap_is_not_recommended_for_reading(tmp_path):
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/runtime-config", title="Runtime configuration",
          summary="Reference for runtime configuration options.", tags=["runtime"])

    result = query(tmp_path, "configuration deployment")

    assert [c["page"] for c in result["candidates"]] == ["concepts/runtime-config.md"]
    assert result["should_read"] == []


def test_two_term_matches_remain_recommended_for_reading(tmp_path):
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/deployment-guide", title="Deployment guide",
          summary="Reference for deployment configuration options.")

    result = query(tmp_path, "configuration deployment")

    assert result["should_read"] == ["concepts/deployment-guide.md"]


def test_a_single_term_query_can_still_be_recommended(tmp_path):
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/runtime-config", title="Runtime configuration",
          summary="Reference for runtime configuration options.")

    result = query(tmp_path, "configuration")

    assert result["should_read"] == ["concepts/runtime-config.md"]


def test_a_repeated_single_term_query_can_still_be_recommended(tmp_path):
    (tmp_path / "concepts").mkdir(parents=True)
    _page(tmp_path, "concepts/runtime-config", title="Runtime configuration",
          summary="Reference for runtime configuration options.")

    result = query(tmp_path, "configuration configuration")

    assert result["should_read"] == ["concepts/runtime-config.md"]


def test_a_raw_note_with_the_only_two_term_answer_is_recommended(tmp_path):
    raw = tmp_path / "_raw" / "2026-12-15-pricing-experiments.md"
    raw.parent.mkdir(parents=True)
    raw.write_text(
        "---\n"
        "title: Pricing experiments\n"
        "---\n"
        "# Pricing experiments\n"
        "Rate limiting pricing experiments and API tiers.\n",
        encoding="utf-8",
    )

    result = query(tmp_path, "pricing experiments")

    assert [c["page"] for c in result["candidates"]] == [
        "_raw/2026-12-15-pricing-experiments.md"
    ]
    assert result["should_read"] == ["_raw/2026-12-15-pricing-experiments.md"]


def test_should_read_deduplicates_raw_and_distilled_bodies_and_backfills(tmp_path):
    shared_body = "# Shared evidence\n\nThe same deployment facts.\n"
    for relpath, title in (
        ("concepts/deployment-a.md", "Deployment alpha"),
        ("_raw/deployment-copy.md", "Deployment alpha copy"),
        ("concepts/deployment-b.md", "Deployment beta"),
    ):
        page = tmp_path / relpath
        page.parent.mkdir(parents=True, exist_ok=True)
        body = (
            shared_body
            if relpath != "concepts/deployment-b.md"
            else "# Independent evidence\n\nDifferent deployment facts.\n"
        )
        page.write_text(
            f"---\ntitle: {title}\nsummary: Shared deployment configuration evidence.\n---\n{body}",
            encoding="utf-8",
        )

    result = query(tmp_path, "shared deployment configuration", max_should_read=2)

    assert result["should_read"] == [
        "concepts/deployment-a.md",
        "concepts/deployment-b.md",
    ]
    assert len(result["candidates"]) == 3


def test_path_reading_deduplicates_a_middle_node_outside_the_candidates(tmp_path):
    for relpath, title, body, link in (
        ("concepts/alpha.md", "Alpha", "Shared body", "middle"),
        ("concepts/middle.md", "Middle", "Shared body", "beta"),
        ("_raw/beta.md", "Beta", "Different body", ""),
    ):
        page = tmp_path / relpath
        page.parent.mkdir(parents=True, exist_ok=True)
        link_line = f"[[{link}]]\n" if link else ""
        page.write_text(
            f"---\ntitle: {title}\nsummary: {title} bridge topic\n---\n# {title}\n{body}\n{link_line}",
            encoding="utf-8",
        )

    result = query(tmp_path, "how is alpha connected to beta", top_n=2)

    assert result["path"] == ["concepts/alpha.md", "concepts/middle.md", "_raw/beta.md"]
    assert [candidate["page"] for candidate in result["candidates"]] == [
        "_raw/beta.md",
        "concepts/alpha.md",
    ]
    assert result["should_read"] == ["concepts/alpha.md", "_raw/beta.md"]


def _scoped_vault(root):
    for rel, links in (("projects/acme/zebra.md", ""), ("other/hub.md", "[[other/x]] [[other/y]]"), ("other/x.md", ""), ("other/y.md", "")):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"---\ntitle: {f.stem}\nsummary: {f.stem} page\n---\n{f.stem} {links}\n")


def test_path_prefix_does_not_count_other_folders_as_historical(tmp_path):
    from obsidian_wiki.graphrag import query

    _scoped_vault(tmp_path)
    out = query(tmp_path, "zebra", path_prefix="projects/acme")
    assert out["scope"]["searched"] == 1
    assert out["temporal"]["excluded_historical"] == 0 and out["temporal"]["retrievable"] == 4


def test_path_prefix_keeps_structural_questions_inside_the_folder(tmp_path):
    from obsidian_wiki.graphrag import query

    _scoped_vault(tmp_path)
    out = query(tmp_path, "what are my top hubs", path_prefix="projects/acme")
    assert out["answer_type"] == "direct" and out["graph"] is None
    assert all(c["page"].startswith("projects/acme/") for c in out["candidates"])
    assert query(tmp_path, "what are my top hubs")["answer_type"] == "hubs"  # unscoped is unchanged


def test_classify_query_keeps_both_halves_of_a_mixed_script_word() -> None:
    """Chinese technical writing mixes scripts without spaces. "fork原仓库…"
    used to keep only its CJK bigrams and lose "fork"; "stop钩子" lost "stop".
    The CJK runs are bigrammed, the Latin runs go through the Latin rules, and
    nothing is built across the boundary; a pure Latin word is reported as
    before, and the dropped Latin half of a mixed word is still explained."""
    from obsidian_wiki import graphrag

    kind, terms = graphrag.classify_query("fork原仓库最新的代码记得合并")
    assert kind == "direct"
    assert "fork" in terms and {"原仓", "仓库", "合并"} <= set(terms)
    assert all(len(term) <= 2 or term.isascii() for term in terms), terms
    assert not [term for term in terms if len(term) == 2 and not all(graphrag._is_cjk(c) for c in term)]

    report: dict = {}
    _, terms = graphrag.classify_query("stop钩子 an 拦截 by钩子", report)
    assert terms[:2] == ["钩子", "stop"] and "拦截" in terms and "an" not in terms and "by" not in terms
    assert report["words"][0] == {"word": "stop钩子", "terms": ["钩子", "stop"]}
    assert report["words"][1] == {"word": "an", "dropped": "a stop word"}
    assert report["words"][3]["dropped_parts"] == [{"word": "by", "why": "shorter than 3 letters"}]


def test_classify_query_drops_the_bigrams_that_are_function_words() -> None:
    """Chinese has no words to drop before bigramming, so "我要的是完全无提示"
    matched any page on 我要/的是/完全 — function words and the junctions
    around them. They go the way English stop words do, and the report says
    so; topical two-character words are not in the table."""
    from obsidian_wiki import graphrag

    report: dict = {}
    kind, terms = graphrag.classify_query("我要的是完全无提示", report)
    assert kind == "direct" and terms == ["是完", "全无", "无提", "提示"]
    assert report["words"][0]["dropped_parts"] == [
        {"word": "我要", "why": "a stop word"}, {"word": "要的", "why": "a stop word"},
        {"word": "的是", "why": "a stop word"}, {"word": "完全", "why": "a stop word"},
    ]
    assert graphrag.classify_query("我要的是")[1] == []
    assert {"钩子", "沉淀", "stop"} <= set(graphrag.classify_query("stop钩子一定沉淀")[1])


def test_explain_lists_the_dropped_latin_half_of_a_mixed_word(vault) -> None:
    """The trace says what became of the Latin half too: "by钩子" keeps its
    bigram and reports that "by" was shorter than three letters."""
    from obsidian_wiki import graphrag

    _page(vault, "stop", title="Stop 钩子", summary="重启之后")
    terms = graphrag.query(vault, "stop钩子 an by钩子", explain=True)["explain"]["terms"]
    assert "stop" in terms["used"] and "钩子" in terms["used"]
    assert {"word": "an", "why": "a stop word"} in terms["dropped"]
    assert {"word": "by", "why": "shorter than 3 letters"} in terms["dropped"]
# ---------------------------------------------------------------------------
# Chinese, Japanese and Korean: no spaces between words
# ---------------------------------------------------------------------------

CJK_QUESTIONS = [
    ("快取", "kv-cache"),
    ("快取壓縮如何降低記憶體", "kv-cache"),
    ("Redis 快取是什麼？", "kv-cache"),
    ("怎麼做酸種麵包？", "bread"),
    ("カレーの作り方", "curry"),
    ("김치는 어떻게 만드나요", "kimchi"),
]


@pytest.mark.parametrize("question,expected", CJK_QUESTIONS)
def test_cjk_questions_find_the_page_in_both_search_paths(vault, question, expected):
    from obsidian_wiki.context_pack import load_pages, rank_pages

    _page(vault, "kv-cache", title="鍵值快取壓縮", summary="使用Redis壓縮快取以降低記憶體用量")
    _page(vault, "bread", title="酸種麵包", summary="如何製作酸種麵包")
    _page(vault, "curry", title="カレーのレシピ", summary="カレーの作り方をまとめたもの")
    _page(vault, "kimchi", title="김치 담그기", summary="배추 김치 만드는 방법")
    _page(vault, "other", title="Other", summary="Unrelated page")

    assert Path(query(vault, question)["candidates"][0]["page"]).stem == expected
    assert Path(rank_pages(load_pages(vault), question)[0][0].path).stem == expected


def test_latin_term_matches_right_after_a_cjk_character(vault):
    _page(vault, "a", title="使用Redis的筆記")
    _page(vault, "b", title="Predis client")
    assert [c["title"] for c in query(vault, "redis")["candidates"]] == ["使用Redis的筆記"]


def test_one_shared_cjk_word_does_not_claim_the_index_answers_it(vault):
    _page(vault, "a", title="注意力訓練", summary="專注練習")
    result = query(vault, "注意力機制的記憶體用量")
    assert result["candidates"] and result["index_only"] is False


def test_cjk_split_leaves_other_words_alone():
    from obsidian_wiki.vault import cjk_split

    assert cjk_split(["naïve", "C++", "GPT-4"]) == ["naïve", "C++", "GPT-4"]
    assert cjk_split(["kv快取壓縮"]) == ["kv", "快取壓縮", "快取", "取壓", "壓縮"]
