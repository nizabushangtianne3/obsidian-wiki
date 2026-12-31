# Performance

Measured 2026-12-25 on synthetic bench vaults: 120 pages, plus 280 `_raw/`
notes where a raw column is shown. Python 3.12 on Windows, in-process, `min`
of 20-30 runs after warm-up. "Before" is the first measurement of each path
in that campaign; every step landed as its own commit with the number in the
message.

## Retrieval and maintenance paths

| Path | Before | After | Change |
|---|---|---|---|
| `graphrag.query` (120 pages) | 61.5 ms | 21.0 ms | -66% |
| `graphrag.query` (120 + 280 raw) | 94.4 ms | 70.4 ms | -25% |
| `context_pack.build_context_pack` (120 pages) | 59 ms | 35 ms | -41% |
| `context_pack.recall_brief` (120 pages) | 15.4 ms | 12.0 ms | -22% |
| `context_pack.recall_brief` (120 + 280 raw) | 66.2 ms | 39.4 ms | -40% |
| `graph_analysis.parse_vault_graph` (120 pages) | 35.9 ms | 15.1 ms | -58% |
| `memory.rebuild_index` (400 pages) | 32.4 ms | 14.0 ms | -57% |
| `memory.rebuild_hot` (400 pages) | 34.1 ms | 15.3 ms | -55% |
| `memory.sync_memory` (300 pages) | 58 ms | 28 ms | -52% |
| `Memory.sync` (300 pages) | 63 ms | 36 ms | -43% |
| `lint.lint_vault` (400 pages) | 192.5 ms | 131.2 ms | -32% |

## What changed

- **One page scan per sync.** `sync_memory`, `Memory.sync` and the MCP/REST
  `memory_sync` handler rebuilt `index.md` and `hot.md` in the same locked
  region, but each product re-scanned the vault. `rebuild_index` and
  `build_hot` now accept an optional shared `pages` list; the sync entry
  points scan once and pass it through. On a 300-page bench this halves the
  core sync (`58 ms` to `28 ms`) and the `Memory.sync` wrapper (`63 ms` to
  `36 ms`); spy guards in the three test suites pin the scan count to one.

- **One score per candidate.** `rank_candidates` scored every page with
  `_score_detail` and then matched every page again with `_matched_terms` —
  two passes over the same fields, with each term's pattern compiled twice.
  Both now come from the one scoring pass; the two matchers were verified to
  agree term-for-term across the real vault over six queries. Ranking 472
  pages 100 times went from `5.8 ms` to `3.1 ms`.

- **Lint: one walk, one path parse per page.** `lint_vault` walked the vault
  twice (`iter_md` + `iter_instruction_files`) and ran `relative_to` on every
  instruction file and every page again inside `_parse_page`. It now walks
  once via `iter_md_with_rel` / `iter_instruction_files` (which returns the
  relative path the walk already computed) and passes that `rel` straight
  into `_parse_page`. `test_lint.py` 77 cases all pass; `lint_vault` on the
  real vault is ≈41 ms.
- **Lint hot-path cheap fast paths.** `_undated_claims` skips the per-line
  inline-code `re.sub` when a line has no backtick; `_parse_page` reuses the
  `rel` the walk already computed instead of re-running `rel_posix`; the
  page's first line number is counted once from the already-read text. All
  77 lint tests pass.
- **Ranking: one compiled pattern per term.** `_term_re` is `lru_cache`d, so
  `_idf` and `_topic_score` no longer recompile the same term pattern per
  page; a `budget cache packing` run over the demo vault serves 1161 pattern
  lookups from cache with only 3 compiles. All 76 context-pack tests pass.

- **Memory scan: one frontmatter split per page.** `scan_pages` ran
  `split_frontmatter` once for the redirect check and again inside
  `page_from_path`. It now splits once and passes the result through. All 154
  memory tests pass; `sync_memory` on the real vault is ≈47 ms.

- **One read per page, no `relative_to` in hot walks.** `iter_md_with_rel` and
  `graph_analysis.iter_page_entries` hand back the vault-relative path the walk
  already knows. `PurePath.relative_to` is a parse, and hot paths paid it two
  to four times per page (`rels`, `category`, `path`, the `redirects_to`
  pre-check). That pre-check now reuses the text that is read anyway instead
  of reading the file a second time.
- **One page selection.** `iter_page_entries` is the single implementation
  behind `build_index`, `parse_vault_graph` and `iter_pages`, so the graph
  cannot drift between `query`, `graph-analyse` and `lint`. `link_provenance`
  reads through it too, so the weak-link scan no longer re-reads every page.
- **Batch-level precomputation.** `demote_raw_candidate_against` builds the
  distilled term sets once per batch; the old loop rebuilt them for every raw
  candidate, which was quadratic in the batch. `_extract_scalar` caches its
  per-key regex instead of calling `re.compile` per field.
- **Cheap fast paths.** `script_runs` returns ASCII words without the
  per-character CJK loop. `_without_yaml_comment` returns early when a scalar
  has no `#`. `superseded_target`, the frontmatter parser, the section
  ranker and the sources stripper are `lru_cache`d per string, which the
  budget binary search in `build_context_pack` hits dozens of times per page.
- **MCP `/v1/status`** takes relative paths from the walk instead of two
  `relative_to` calls per page, keeping `recent_pages` ordered by mtime.
- **CLI startup** defers imports used only by install, doctor and Hermes.
  `import obsidian_wiki.cli` drops from 35.1 ms to 33.6 ms and
  `build_parser` from 63.1 ms to 58.0 ms on warm Windows runs.
- **Cheap correctness fast paths.** `strip_code` skips fence scanning when a
  page has neither a backtick nor `~~~`; `archive_wikilink_relpath` rejects
  non-archive links before allocating snapshot forms. `bundled_skills_digest`
  walks once with `os.walk` instead of `rglob` and hashes each file's bytes
  directly, dropping the warm digest from 18.8 ms to 14.7 ms on Windows.
- **The device-name check lives in the `vault` leaf.** `staging.resolve_in_vault`
  refuses Windows device names on every staged write, and it took the check from
  `page_names` — which imports `memory` for `parse_frontmatter`, a module
  `staging` had deliberately kept out of its import (two lazy uses inside
  functions). That put `memory` back on the path: `import obsidian_wiki.staging`
  went 61.8 ms → 47.7 ms once the check moved to `vault`, and
  `test_import_cost` pins that `staging` loads neither `memory` nor
  `page_names`.
- **`clock` imports `zoneinfo` on call.** Nine modules import `clock` at
  startup, but a zone is resolved only when a vault names one or a stamp is
  converted. Deferring the import took `import page_writer` 63 → 58 ms,
  `staging` 48 → 41 ms and `clock` alone 40 → 33 ms. `import cli` did not
  move (24 ms): the stdlib modules `zoneinfo` needs were already on its plate.
  `test_import_cost` pins that `clock` loads no `zoneinfo` until asked.

## Reproducing

The bench vaults are synthetic and not committed. To measure a path on your
own vault:

```python
import time
from pathlib import Path
from obsidian_wiki.graphrag import query

vault = Path("/path/to/vault")
query(vault, "budget cache packing")  # warm-up
samples = []
for _ in range(20):
    start = time.perf_counter()
    query(vault, "budget cache packing")
    samples.append(time.perf_counter() - start)
print(round(min(samples) * 1000, 1), "ms")
```

Swap in `context_pack.build_context_pack`, `context_pack.recall_brief`,
`memory.rebuild_index` or `lint.lint_vault` for the other rows.

## Code understanding (builtin backend)

`code_understand` on this repository (all tracked files as seeds, no codegraph
binary): before the fix it ran one ripgrep process per defined symbol — a full
scan per definition, plus one file read per symbol per seed file — and had not
finished after 90 seconds when it was interrupted. After: 1.36 seconds.

`BuiltinProvider._rg_references` now runs one rg alternation per label bucket
(seed symbols over the whole project, non-seed symbols over the seed files
only), chunked under the platform's command-line limit, and attributes each
`submatches[].match.text` back to its symbol. Labels only ever travel as the
argument of `-e`, so a seeded path still cannot be parsed as an rg option.

## Chinese-heavy vault

On the maintainer's real vault (448 pages including 278 `_raw/` notes, mostly
Chinese), `recall_brief` — the per-prompt hook — went from 124.6 ms to
107.7 ms, and `query` sits at ~151 ms:

- `script_runs` splits a word into CJK and non-CJK runs with one regex pass
  instead of a Python loop over its characters (`_is_cjk` per char).
- CJK tokens skip `casefold`: every code point in the four CJK ranges was
  checked to be casefold-identity, so the pass was a no-op.
- ASCII words skip `script_runs` entirely, and CJK bigrams are added through
  a generator instead of an intermediate set.

## MCP server index reuse

`memory_search` and `memory_read` both need the whole link graph. The server
now keeps one index until any page's `(path, mtime_ns, size)` changes — the
same signal a rebuild reads — so an agent's usual search-then-read cycle pays
for one build. On the maintainer's real vault:

| Call | First (builds) | Then (reused) |
|---|---|---|
| `memory_search` | 188.6 ms | 31.2 ms |
| `memory_read` (with backlinks) | 174.9 ms | 22.6 ms |
| `memory_context_pack` | 173.2 ms | 69.1 ms |
| `/v1/graph` (viewer) | 220.3 ms | 22.4 ms |

The reuse is conditional: a `public_only` search builds its own index, since
the cached one was built without the visibility filter. `graphrag.query`
gained a keyword-only `index` argument for this, and `build_context_pack` a
`pages` argument fed from the same signature; `current_pages` and
`rank_candidates` were already read-only over the index, so sharing it is safe.
The context pack applies the `include_raw` / `public_only` selection itself
when pages are handed in, matching what the loaders would have returned. The
graph endpoint draws from a `_raw`-free index (the same page set and link
resolution `wiki-status` insights use) plus cached titles and link provenance;
one signature check serves all of its views. The signature skips the root
bookkeeping files (`index.md`, `hot.md`, `log.md`, `_insights.md`) — no view
reads them — so the `memory_sync` that follows a write does not invalidate the
views the write already refreshed.

## Test suite

Two network calls sat in front of the work under test. Neither is a product
regression; both made the suite's wall time depend on a third party. Measured
on Windows, full suite before 794 s (2214 passed), after 302 s (2219 passed):

- **The PyPI update check.** `cli.main` asks for a newer release before most
  commands and caches the answer for a day under the config dir. Every test
  gets a fresh config dir, so the cache was always cold and every CLI
  subprocess made a real round trip first (1-5 s on this link).
  `tests/conftest.py` sets the existing opt-out, `OBSIDIAN_WIKI_NO_UPDATE_CHECK=1`,
  for the whole suite; the check's own tests opt back in.
- **The vis-network download.** `sessions-build` inlines the library into
  `graph.html`, fetching 640 KB from unpkg into the output directory the first
  time that directory is used. Every session test built into a fresh
  `tmp_path`, so every build downloaded it: 2.3 s in one measurement, 16.4 s
  twenty minutes later on the same machine. The in-process session modules
  pre-seed a cache (`conftest.seed_vis_cache`) and refuse `urlopen`; the CLI
  subprocess tests point `https_proxy` at port 0, which fails at once into the
  CDN fallback (a merely closed port costs Windows ~2 s of connect retries).
  The three session files went from 225.7 s to 6.1 s, slowest test 21.1 s to
  0.9 s.

`tests/test_session_viz.py` covers the download, its offline fallback and its
size floor for the first time, and the suite's `graph.html` check now asserts
the library is inlined (`<script src=` absent) rather than merely named.

## Hook invocations

`recall --hook` runs before every prompt and `sync --hook` after every turn.
Both used to pay `cli.main`'s startup nags first — the stale-skills check
and the PyPI update check — although every hook script sends stderr to
`/dev/null`, so neither could be read there. On the maintainer's real vault
(448 pages), in-process:

| Call | Before | After |
|---|---|---|
| `recall --hook` | 148 ms | 127 ms |

`_check_stale` alone was 24.5 ms per prompt: it digests the bundled skills to
compare with the one setup recorded. The update check is 0.2 ms with a
day-old cache and a real PyPI round trip without one — once a day, in front
of the prompt, inside the hook's 5 s timeout. A run with `--hook` now skips
both; the same commands typed by hand still run them. What remains of the
fixed cost is the interpreter (30 ms), `import obsidian_wiki.cli` (42 ms,
almost all stdlib) and `build_parser` (23 ms for 51 subcommands), none of
which is worth a second code path for the two hook commands.

### 2027-01-01: skip tokenizing the pages that match nothing

`recall_brief` tokenizes title, tags and summary of every page on every prompt —
1579 `_query_terms` calls for 200 pages plus 326 `_raw/` notes. Every term it
yields (a whole word, a CJK bigram, a casefolded Latin run) is a verbatim
substring of the text it came from, so "some prompt term is a substring of the
page's casefolded title/aliases/tags/summary" is a necessary condition for a
hit; one `in` scan per page now gates the tokenization, and the output and
`--explain` are byte-identical on the real vault. `_page_from_path` also stopped
scanning the whole body for the H1 when the frontmatter names a title (nearly
every page). On the maintainer's vault (200 pages + 326 raw), in-process, `min`
of 5: `load_pages` 40 → 31 ms, `load_raw_pages` 69 → 52 ms. The hook command
itself, interleaved `min`/median of 10 runs: `recall --hook` 319 → 299 ms median
— the remaining ~180 ms is the interpreter, `import cli` and `build_parser`,
not page work. Measured and rejected: reading only the head of each file when
the body is unused (23 → 18 ms for 200 files; the per-file open dominates, and
`PageRecord.body` would differ by mode).
