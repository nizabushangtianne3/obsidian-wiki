# Memory Surface

Five files carry what the vault remembers between sessions: `index.md`, `log.md`, `hot.md`, and two tables under `_meta/`. This page covers what they are, who writes them, and how a session picks them up. For command flags, see [CLI Reference: Memory surface](cli.md#memory-surface).

## The problem this solves

These files used to be maintained by prose. Fifteen-odd skills each restated "append a line to the log, add the new pages to the index, rewrite the hot cache" in their own words, rewrote the files wholesale, and took no lock.

Two consequences, both real:

- **Parallel writers dropped updates.** A batch ingest fan-out, or the Dockerized server writing a vault a local skill also has open, is a plain read-modify-write race. Whichever write landed second won, and the first vanished with no error.
- **Documented rules were not rules.** The `~500-word` cap on `hot.md` appeared in five places and was enforced in none.

![Before and after the memory writer](images/memory-architecture.png)

Now one code path handles all five files, serialised by the same advisory lock the manifest writer uses and written atomically via `os.replace`. Nothing torn, nothing dropped.

## The one call you usually want

After any write operation:

```bash
obsidian-wiki memory sync INGEST source="papers/attention.pdf" pages_created=3
```

That appends the log line, reconciles the index against the pages actually on disk, and regenerates the hot cache — **all under one lock**, so another writer cannot interleave between the three and leave a snapshot describing a vault state that never existed.

![The memory commands in a terminal](images/memory-cli-session.png)

## What is generated and what is yours

This is the distinction that matters most in daily use.

| File | Written by | Your part |
|---|---|---|
| `log.md` | `memory log` / `memory sync` | Nothing — append-only history |
| `index.md` | `memory index` / `memory sync` | Any section whose heading is not a category |
| `hot.md` | `memory hot` / `memory sync` | `## Key Takeaways` |
| `_meta/voice.md` | Seeded once by `setup` | All of it; read by `voice show` / `voice check` |
| `_meta/profile.md` | `memory profile set` | Hand edits round-trip |
| `_meta/todos.md` | `memory todo add` | Hand edits round-trip |
| `_meta/facts.md` | `facts add` / `facts retire` | Hand edits round-trip; rows without an ID get one on the next write |

**`index.md` is reconciled, not overwritten.** One section per category is regenerated from disk. The preamble and any section whose heading is not a category are preserved verbatim — a hand-written "Reading queue" survives, a stale entry for a deleted page does not.

**Large vaults get one index per folder.** Add `index_folder_hubs: true` to the frontmatter of the root `index.md` and `memory index` / `memory sync` also write each top-level folder's own `index.md` (`journal/index.md`, `references/index.md`, …). The root then lists each folder once, as a link with a page count, so it stays a few KB however many pages the vault holds. Inside a folder index, a sub-folder that has its own `index.md` (a per-project sub-wiki) is linked once rather than inlined, and nested hubs collapse into the outermost one. The setting travels with the vault because it lives in the file it controls; without it nothing changes.

A folder index that would pass 500 KB, half the size lint warns about and well under the 1–2 MB at which Obsidian's renderer crashes, is split into files under `<folder>/_index/`, each linked from the folder index. When every page's file name starts with a year or its `created:` date carries one, the split is by year (`journal/_index/2024.md`), so a page only changes file when its own year does; a year that is itself too big, or a folder without dates, splits into ordered parts (`2024-part-1.md`, `part-1.md`). Pages never move, so links and manifest paths stay as they are. Each rebuild rewrites these files and deletes splits it no longer needs, and `memory index --check` reports them as drift.

A folder `index.md` without the `generated_by` marker is yours: it is never overwritten, and the root links it as a hub as before. Delete it, or add `generated_by: obsidian-wiki memory index` to its frontmatter, to hand it over to the CLI. Files the CLI generated carry that marker, and hand edits to them are overwritten.

**`hot.md` is generated except for one slot.** `## Key Takeaways` is where a model records what it concluded, and it carries across every rebuild unless `--takeaways` replaces it. Everything else in that file is derived, and hand edits to it are overwritten.

![The generated hot cache](images/memory-hot-cache.png)

The word cap is real. It defaults to 500, overridable with `OBSIDIAN_HOT_MAX_WORDS`, and counts content only — frontmatter and the generated-file note do not spend the budget. Over budget, sections drop in increasing order of value: activity lines first, then contradictions, then threads, and the takeaways are truncated last, because they are the only part written on purpose.

## Timestamps and the vault's timezone

Every stamp the writer puts in a vault — the bracketed time on a log line, `updated:` on `hot.md`, the dates on profile facts and todos, the adoption record, backup directory names — comes from one clock. By default it is UTC in the `Z` spelling (`2026-10-10T18:40:37Z`), which is what the writer has always produced.

A vault can name its own zone in the frontmatter of `index.md` (`obsidian-wiki setup --timezone America/Detroit` writes it, and a brand-new vault created on a terminal is asked once):

```yaml
---
title: Wiki Index
timezone: America/Detroit
---
```

From then on every new stamp carries that zone's offset for its own instant (`2026-10-10T14:40:37-04:00`, and `-05:00` once daylight saving ends), and a bare date is the calendar day there rather than in UTC — the difference that files an evening's work under tomorrow's date for anyone west of Greenwich. The key lives in the file it governs, like `index_folder_hubs`, so it travels with the vault and applies to the CLI, the server, and the Python API alike, whichever `.env` they resolved; `memory index` preserves the frontmatter, so it survives every rebuild. A misspelled zone fails the write with the name in the error instead of writing UTC under a local label.

Skills write their own `created:` and `updated:` into pages. `obsidian-wiki memory now` prints the stamp to use (`--date` for the bare form), so an agent never has to know which zone the vault is in.

The key governs new writes. To bring the vault's history along, `obsidian-wiki memory timezone America/Detroit` previews, per file, every existing stamp that would change — frontmatter, log lines, `hot.md`, page bodies, each converted by its own instant — and `--apply` copies every file it will touch to `_archives/pre-timezone-migration-<stamp>/`, records the key, rewrites the files, and logs one `TIMEZONE` line. Bare dates and naive stamps are left alone and counted; `--skip GLOB` protects a file whose stamps are quoted source text; a second run changes nothing. Details and flags in [CLI Reference: Timestamps](cli.md#timestamps).

## Adopting an existing vault

If your vault predates this writer, its memory files are hand-curated and **nothing overwrites them until you say so.**

`index.md` and `hot.md` are written only when they carry a `generated_by` marker. Without it the guard refuses, and `memory sync` writes just the log line — append-only, always safe — then reports what it skipped. A vault created by `setup` is born marked, so this only affects upgrades.

```bash
obsidian-wiki memory migrate            # preview — changes nothing
obsidian-wiki memory migrate --apply    # back up to _archives/, then adopt
```

![The migration preview](images/memory-migrate.png)

What migration guarantees:

- **A timestamped backup first**, under `_archives/pre-memory-migration-<ts>/`. Everything the generator cannot reconstruct is recoverable from it.
- **Your sections keep their position.** The generated catalog is appended below them, in their original order. A custom table, a Quick Reference code block, a bespoke preamble — all preserved verbatim.
- **Narrative threads become todos.** A hand-written `## Active Threads` list is parsed into the todo index before the rebuild, so that prose survives as live entries rather than being replaced by "no open threads". Skipped entirely if you already have todos.
- **Key Takeaways carry across**, as they do on every rebuild.

Adoption is recorded in `_meta/.memory-adopted`, not only in the files themselves. A skill that still rewrites `hot.md` by hand drops the per-file marker, and without the vault-level record the next sync would refuse as if the vault had never been migrated. Delete that file to re-arm the guard, for instance after restoring a curated `index.md` from `_archives/`.

`obsidian-wiki doctor` reports migration state, so an upgraded install surfaces it on its own.

## Owner profile and todo index

Two tables under `_meta/`, both created empty by `setup`.

```bash
obsidian-wiki memory profile set stack "Python, FastAPI, Postgres" --confidence 0.85
obsidian-wiki memory todo add "Persist the retrieval index" --origin projects/obsidian-wiki.md
obsidian-wiki memory todo done t1
```

They are markdown tables so Obsidian renders them and you can edit them in place; the parser round-trips hand edits, including values containing a literal `|`.

Three rules worth knowing:

- **Only record what the user actually told you.** A durable fact about a person should never be inferred from a document that was ingested — that is the document's content, and it belongs on a page.
- **Confidence is the writer's own calibration**, not a measurement. Stated outright is around 0.9; inferred from one session's behaviour is around 0.5.
- **Time-bound facts take `--until YYYY-MM-DD`.** "Exams this weekend" drops out of the session recap once the date passes instead of being repeated for months; the row stays in the table until you `forget` it.
- **Staleness is reported, never enforced.** An open thread untouched for 30 days is flagged in `memory todo list` and in the recap. Nothing closes it on your behalf.
- **A thread is a pointer, not the whole diagnosis.** The recap and `hot.md` both shorten a
  thread to its first ~110 characters (backing up before a half-open `[[wikilink]]`) and keep
  the origin path, so the detail stays one `memory_read` away. A thread's text is often a full
  diagnosis; replaying it verbatim at every SessionStart spent the injection budget that the
  newest activity needs. The recap also opens at most `DEFAULT_ACTIVE_THREADS` threads, so a
  growing backlog cannot crowd out everything else.

### Who writes them

`wiki-capture` is the loop that keeps these alive. It proposes profile facts and open threads from a conversation under the same KEEP/SKIP discipline it already uses for pages, so the profile fills in as you work rather than needing hand-entry.

The same loop keeps old troubleshooting advice from outranking its verified
fix. When a later session resolves an earlier `_raw/` quick capture, preserve
the finding but add `superseded_by` pointing to the current knowledge page and
a dated resolution note. Default search and context packs exclude the replaced
note; `include_historical` keeps the diagnosis auditable. The current page must
contain the fix and evidence, and its summary must make that resolution
discoverable. Immutable source documents are not rewritten: use
`wiki-capture --correction` for their derived claims instead.

Two rules it enforces, both worth repeating:

- **Only what the user actually told you**, directly or by clear demonstration. A fact inferred from an ingested document is that document's content and belongs on a page.
- **Stable, not incidental.** "Uses Postgres" is a fact. "Ran a migration today" is an event, and belongs in the log.

## Session lifecycle

Pi users can opt into a [session recap extension](cli.md#pi-session-recap) with `obsidian-wiki hooks install --agent pi`. It reads memory once per session and leaves capture to the agent.

In Claude Code, the SessionStart hook injects memory and the Stop hook can remind the agent to capture findings.

Codex has a four-handler equivalent: `obsidian-wiki setup --hooks-agent codex` (or `obsidian-wiki codex-hooks install --vault /absolute/path`). In addition to SessionStart recap and Stop capture, UserPromptSubmit always reminds the agent to search actively, including when automatic Chinese or `_raw` recall misses; a second Stop handler syncs in the background. Run `obsidian-wiki codex-hooks status` to inspect Codex's authoritative per-command trust status. Do not install both Claude and Codex Stop capture handlers into the same agent.

Trusted registration and successful execution are separate checks. The same
status command also reports the last recorded handler outcome and fails when
that outcome is `failed`; a sync worker that exhausts its retry deadline is
therefore visible rather than silently disappearing. Outcomes live in
`$CODEX_HOME/obsidian-wiki-hook-health.json` and contain no prompt, transcript,
or knowledge-page content. `unknown` and `running` are not claimed as proof of
success, and handler/monitoring errors continue to fail open for the session.
Records are partitioned by vault and migrate from the legacy single-vault
shape. Explicitly disabled handlers report `disabled` instead of `skipped` or
`ok`; a legitimate empty-prompt or explicit-SKIP no-op remains `skipped`.
Sync `running` older than 15 minutes becomes `stale` and fails status; a
terminated worker therefore cannot masquerade as ongoing healthy progress.
Stop capture's `ok` confirms only that its protocol request was emitted, not
that the agent saved a page. The capture skill preserves reusable mistakes and
verified fixes; it neither counts errors nor archives every transient debug step.

`obsidian-wiki setup` registers both. To check them, or to wire them up after `setup --no-hooks`:

```bash
obsidian-wiki hooks status
obsidian-wiki hooks install
```

![Session lifecycle](images/memory-session-lifecycle.png)

`wiki-session-recap.sh` runs at SessionStart and prints the profile, open threads, and recent activity, which Claude Code adds to the session's context. Before it existed, every session started blind and the model had to remember to go read `hot.md`, which it mostly did not. On a vault that has been set up but not used yet, it prints a one-line "Getting started" hint (capture, ingest, query) instead, until the first real write.

`wiki-stop-capture.sh` runs at Stop and nudges a `/wiki-capture --quick` when the session changed anything.

`wiki-precompact-capture.sh` runs at PreCompact. Claude Code uses its output as instructions for the compaction summary, so the summary keeps a "Wiki capture candidates" list and the Stop capture still sees findings from before the compaction. It never blocks compaction. `WIKI_PRECOMPACT_CAPTURE=off` disables it.

`doctor` reports a `session-context` line with the approximate token cost of what SessionStart injects.

`wiki-prompt-recall.sh` is an opt-in third hook, at UserPromptSubmit. On each prompt it adds up to 4 note links with their summaries, or nothing when no note clearly matches, which is most of the time. A note counts only when at least two words of the prompt match its title, aliases, tags, or summary. It is not installed by default because it touches every turn:

```bash
obsidian-wiki hooks install --only UserPromptSubmit
```

**Neither hook can fail a session.** Every error path — no vault configured, package not importable, vault directory missing, slow filesystem — exits 0 with no output. A hook that breaks session startup is worse than a hook that contributes nothing.

The cost of that silence is that a missing registration or an unreachable package is invisible from inside a session. `obsidian-wiki hooks status` and `doctor` both check for it, and `WIKI_RECAP_DEBUG=1` makes the recap hook say why it exited.

Tune or disable per session:

| Variable | Default | Effect |
|---|---|---|
| `WIKI_SESSION_RECAP` | *(on)* | `false` skips recap injection |
| `WIKI_RECAP_MAX_WORDS` | `500` | Word budget for the injected block |
| `WIKI_RECAP_MIN_CONFIDENCE` | `0.0` | Drop profile facts below this confidence |
| `WIKI_RECAP_TIMEOUT` | `10` | Seconds before the recap is abandoned |
| `WIKI_RECAP_PROJECT` | *(auto)* | Override the scoped project (default: git repo name) |
| `WIKI_STOP_CAPTURE` | *(on)* | `false` skips the end-of-session capture nudge |
| `WIKI_PROMPT_RECALL` | *(on once registered)* | `false` silences the opt-in per-prompt recall hook |
| `WIKI_RECALL_TIMEOUT` | `5` | Seconds before a per-prompt recall is abandoned |

`HIVEMIND_CAPTURE=false` is the older spelling of `WIKI_STOP_CAPTURE=false` and is still honoured.

The injected block is framed as reference data, not instructions. It describes the user and their open work; it is not a channel for telling the agent what to do.

## Keeping it honest in CI

`--check` reports drift and exits **2** without writing, so a job can fail on a stale index without a bot committing to the vault. Exit 1 stays reserved for bad input, so a caller can tell the two apart.

![The check gate](images/memory-check-gate.png)

```yaml
- name: Vault index is current
  run: obsidian-wiki memory index --check --vault ./vault
```

`memory status --json` gives the same picture as a document: index drift, log size, hot-cache budget, profile and todo counts.

## From Python

```python
from obsidian_wiki import Memory

memory = Memory("~/brain", user_id="alice")
memory.add("Postgres was chosen for partial indexes.")
memory.recap()
```

`user_id` namespaces the profile and todo list so one vault can serve several people; pages stay shared. Full reference, and an honest comparison with the vector-store memory layers, in [Python API](python-api.md).

## For remote agents

The Dockerized server exposes the same surface, so an agent that reaches the vault over HTTP or MCP gets memory rather than just search.

| MCP tool | REST | Purpose |
|---|---|---|
| `memory_recap` | `GET /v1/memory/recap` | Call at session start; takes `project` |
| `memory_profile` | `GET`/`POST /v1/memory/profile` | `list` / `set` / `forget` |
| `memory_todo` | `GET`/`POST /v1/memory/todos` | `list` / `add` / `done` / `drop` |
| `memory_sync` | `POST /v1/memory/sync` | Reconcile after writes, under one lock |
| `memory_write` | `POST /v1/pages` | Write one page. CLI: `memory write` calls the same function and is the door to use when the MCP server is absent from the session |
| `memory_forget` | — (MCP only) | Archive a page to `_archives/forgotten/` (recoverable); no REST route on purpose, so removing pages stays a deliberate agent action |
| `memory_supersede` | — (MCP only) | Mark an old page replaced by a newer one, in place: writes `superseded_by` and `lifecycle: superseded` into its frontmatter, so search and context packs stop using it for current answers while its path and links stay intact. Refuses a missing replacement, a self-replacement, or a cycle |

The hosted workspace serves the same memory from the synced `hot.md`, `_meta/profile.md` and `_meta/todos.md`: every MCP agent gets it in the server instructions when it connects (expired facts and closed threads left out), and its `memory_recap` tool refreshes it. A connection limited to some notes only gets the memory files inside its reach.

`memory_sync` returns **409** on an unmigrated vault rather than clobbering it, matching the CLI's refusal. Page writes through the API now go through the shared writer too, so they produce the same parseable log line as every other operation.

An update keeps every header key it is not asked about: tags, sources and summary when they are omitted, and `lifecycle`, `base_confidence`, `superseded_by`, `aliases` or any other key always — only a complete document sent with `path` replaces the page wholesale. A complete document sent without `path` has its header merged into the generated one instead of being left in the body as a second frontmatter block (lint fails such a page: its real fields are invisible to every reader). A generated header that names no lifecycle anywhere is stamped `lifecycle: draft`, dated today: creation is the only moment the state machine sets that state, and a page without it sits outside the lifecycle ledger until someone remembers to stamp it. `base_confidence` is the author's estimate to send; the write result's `warnings` name what lint will miss.

## For skill authors

If your skill writes to the vault, end it with `memory sync`. If it only reads, the **only** write you may perform is the log line:

```bash
obsidian-wiki memory log QUERY query="how do transformers work" result_pages=4
```

Do not touch `index.md`, `hot.md`, `_insights.md`, or `.manifest.json` from a read-only skill.

The full procedure, including the verb list and the profile/todo rules, is in [`skills/llm-wiki/references/MEMORY.md`](../skills/llm-wiki/references/MEMORY.md).

## Related

- [CLI Reference: Memory surface](cli.md#memory-surface) — every flag
- [Architecture](architecture.md) — where this sits in the ingest pipeline
- [Configuration](configuration.md#session-hooks) — the hook variables

## Durable takeaways: fail-closed update contract

**Breaking safety changes:** generated activity/threads/contradictions may be trimmed; durable Key Takeaways never is. If it cannot fit the chosen cap (500 words by default), hot/sync raises takeaways_overflow BEFORE writing log/index/hot. Move detail to a knowledge page and supply a reviewed summary, or explicitly choose a larger --max-words. The framework never silently raises the cap or archives prose.

Ordinary mechanical sync omits --takeaways and carries the current section forward under the existing official lock. No revision is needed. Explicit replacement of existing non-placeholder prose requires --expect-takeaways-sha256 (Python: expected_takeaways_sha256). First read the full current section and reconcile all still-valid conclusions; obtain hot.takeaways_sha256 from memory status --json for that reviewed snapshot. If it changes, review again rather than blindly retrying.

~~~bash
obsidian-wiki memory status --json --vault "$OBSIDIAN_VAULT_PATH"
# Save hot.takeaways_sha256 as TAKEAWAYS_REVISION after reviewing its section.
obsidian-wiki memory sync INGEST source='papers/attention.pdf' --takeaways '<reviewed replacement>' --expect-takeaways-sha256 "$TAKEAWAYS_REVISION" --operation-id '<stable-operation-id>' --vault "$OBSIDIAN_VAULT_PATH"
~~~

The revision is the SHA-256 of the UTF-8 canonical section body (surrounding whitespace stripped by the existing section parser), not the whole cache. Generated activity alone causes no narrative conflict. Missing revisions raise takeaways_revision_required with migration instructions; stale revisions raise takeaways_conflict under the lock. Initial empty/placeholder seeding remains compatible. Clearing/repeating existing prose still requires a revision.

Python writes use rebuild_hot(..., expected_takeaways_sha256=revision) or sync_memory(vault, verb, fields, takeaways=..., expected_takeaways_sha256=revision, operation_id=...). build_hot is render-only; lock=False callers must hold memory_lock themselves.

MCP and REST writers use the same rule with `expected_takeaways_sha256`. `memory_recap` / `GET /v1/memory/recap` returns the current `takeaways` and matching `takeaways_sha256`; `memory_sync` / `POST /v1/memory/sync` returns the new revision under `hot.takeaways_sha256`. A stale revision fails without replacing the current narrative, so MCP callers do not need to fall back to the CLI to obtain this contract.

Optional --operation-id is sync-only. An identical request/ID returns already_applied: true without writes, even if its previous response was lost. Different content/options under the same ID raises memory_operation_conflict. Without an ID, every successful sync appends a new operation as before. Deduplication depends on retaining operation log history. No new manifest/idempotency database is added.

## Interrupted memory sync and recovery

All outputs are rendered/validated under the official lock BEFORE mutation. A durable vault-local .memory-transaction.json stores before/after bytes. Caught interruptions roll back uncommitted updates. After process death, the next official lock-owning writer recovers uncommitted bytes or completes committed cleanup before proceeding; the existing advisory lock's crash/staleness timeout still applies. Do not delete the journal or bypass a live lock.

Recovery checks ALL targets first: unknown external edits raise memory_recovery_conflict while preserving the edits and journal. memory status --json reports transaction_pending without silently repairing. This is recoverable atomicity for cooperating lock users, NOT instantaneous multi-file snapshot isolation for unlocked readers/Obsidian: hard termination can leave a transient mixed on-disk view until recovery. Treat a pending journal as incomplete. Per-file replacement remains atomic. Filesystem corruption, lock-bypassing writers, and durability beyond filesystem fsync/rename guarantees are outside this contract. The private journal contains memory text and must not be publicly exported.

Unmigrated curated vaults retain legacy log-only acceptance with a warning when no narrative replacement is requested; do not claim full synchronization for that mode. Explicit replacement on an unmigrated surface rejects before writing anything. No automatic migration or production repair is implied.

New memory files and journals use private 0600 permissions; existing memory output mode bits are retained. hot --check and sync --check do not recover a pending transaction: they reject with memory_recovery_required without changing target files.

The status JSON hot.takeaways body and hot.takeaways_sha256 are derived from the same file read: review that paired snapshot rather than reading a body and a later hash independently. A revision is content-based (not a monotonic history counter). Do not act on status while transaction_pending is true.
