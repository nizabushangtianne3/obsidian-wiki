---
name: wiki-setup
description: >
  Initialize or repair an Obsidian wiki vault's required structure and configuration. Use for new-vault setup, .env/config creation, reconfiguration, or broken setup recovery.
---

# Obsidian Setup — Vault Initialization

You are setting up a new Obsidian wiki vault (or repairing an existing one).

## Hermes Skills Hub installs

When running in Hermes, first resolve the vault path with the user and run
`obsidian-wiki setup --vault-only --vault <absolute-path>` (optional
`--timezone <IANA-name>`). Review the existing shared wiki config before changing
its vault selection. This initializes the packaged asset root and writing profile
without touching other agents. If the CLI is unavailable, ask the user to install
it; do not substitute broad setup or automatic dependency installation.
Use the resulting `OBSIDIAN_WIKI_REPO` for shared templates and scripts: a
hub-installed skill's location is not the framework repository root. Do not
create a project `.env` unless the user explicitly wants a project override.
Skip the optional Claude Stop-hook section entirely in Hermes. Sync and history
imports remain separate opt-ins, not part of installing these skills.

## Step 1: Create .env

If `.env` doesn't exist, create it from `.env.example`. Ask the user for:

1. **Where should the vault live?** → `OBSIDIAN_VAULT_PATH`
   - Default: `~/Documents/obsidian-wiki-vault`
   - Must be an absolute path (after expansion)

2. **Where are your source documents?** → `OBSIDIAN_SOURCES_DIR`
   - Can be multiple paths, comma-separated
   - Default: `~/Documents`
   - Local git repo clones (public or private, any host) can be listed here too — clone
     the repo locally first, then add its path. See "Ingesting Git Repositories" in
     `wiki-ingest/SKILL.md` for how repo sources are handled.

3. **Want to import Claude history?** → `CLAUDE_HISTORY_PATH`
   - Default: auto-discovers from `~/.claude`
   - Set explicitly if Claude data is elsewhere

4. **Have QMD installed?** → `QMD_WIKI_COLLECTION` / `QMD_PAPERS_COLLECTION` / `QMD_TRANSPORT`
   - Optional. Enables semantic search in `wiki-query` and source discovery in `wiki-ingest`.
   - Default to `QMD_TRANSPORT=mcp` unless the user wants the agent to call the local `qmd` CLI directly.

5. **Which timezone should the wiki's timestamps use?** → `timezone:` in `index.md` (not `.env`)
   - Optional. An IANA name such as `America/Detroit`; blank means UTC in the `Z` spelling.
   - Lives in the vault so it applies to every writer (CLI, server, Python API) and travels with it.
   - Written by `obsidian-wiki setup --timezone <name>` (step 3 below) or by hand; `obsidian-wiki memory now` prints stamps in it.
   - On Windows, if an IANA name is rejected as unknown, install `tzdata` into the CLI's Python environment and retry; this is the usual missing-Windows-timezone-data failure.
   - If using CLI mode, set `QMD_CLI_SEARCH_MODE=quality` by default; suggest `balanced` if reranking is too slow.
   - If unsure, skip for now — both skills fall back to `Grep` automatically.
   - Install instructions: see `.env.example` (QMD section).
   - **If `QMD_WIKI_COLLECTION` is set, verify the collection excludes `_raw/`.** The wiki
     collection and papers collection must stay disjoint — `wiki-query` cites them as
     separate layers (compiled knowledge vs. raw staging), and `OBSIDIAN_VAULT_PATH` contains
     `_raw/`, so a plain `qmd collection add <vault>` silently merges the two.
     Read `~/.config/qmd/index.yml`, find the entry for `$QMD_WIKI_COLLECTION`, and check its
     `ignore` list includes `_raw/**` (and ideally `log.md`, which has no semantic value). If
     the collection doesn't exist yet, create it (`qmd collection add "$OBSIDIAN_VAULT_PATH"
     --name <collection-name>`), then add the `ignore` block to `index.yml` by hand — `qmd`
     has no `--ignore` flag and refuses a second `collection add` on a path that already has
     one, so editing the YAML is the only way to scope it. Run `qmd update` after editing.
     If the collection already exists without the `ignore` block, tell the user their
     wiki collection is indexing `_raw/` (including `_raw/_archived/` drafts left behind by
     `wiki-ingest`) and offer to add the `ignore` block and re-run `qmd update`.

5. **Token budget warning threshold?** → `WIKI_TOKEN_WARN_THRESHOLD`
   - Default: `100000` (warn when full-wiki read would cost > 100K tokens)
   - Set to `0` to disable the warning entirely
   - `wiki-status` shows a token footprint table and emits this warning automatically

6. **Enable staged writes?** → `WIKI_STAGED_WRITES`
   - Default: unset / `false` (pages written directly to their final location)
   - Set to `true` for team wikis, high-stakes domains, or any vault where the human wants final say on every LLM-written page
   - Set to `risky` to review only pages with low confidence, a contradiction or lost content; the rest go live
   - When enabled: all new/updated pages land in `_staging/` first; run `/wiki-stage-commit` to review and promote them
   - `wiki-status` shows a "Staged writes pending" count when files are waiting

After resolving config, assign the global config directory with the exact
`obsidian_wiki_config_dir` algorithm from the Config Resolution Protocol in
`skills/llm-wiki/SKILL.md`. Create the shared writing profile only when it does not
already exist. Preserve an existing `$GLOBAL_CONFIG_DIR/WRITING.md`; never overwrite it
and do not ask additional writing-style questions.

Use `OBSIDIAN_WIKI_REPO` when it was loaded from config. When it is absent, derive the
absolute repository/data root from this loaded skill's absolute path. Packaged installs
and source checkouts both use `<root>/skills/wiki-setup/SKILL.md`; checkouts from before
the rename used `<root>/.skills/wiki-setup/SKILL.md`. Then check both template layouts:

- Current: `<root>/skills/llm-wiki/references/WRITING.md`
- Older checkout: `<root>/.skills/llm-wiki/references/WRITING.md`

```bash
GLOBAL_CONFIG_DIR="$(obsidian_wiki_config_dir)"
mkdir -p "$GLOBAL_CONFIG_DIR"

SKILL_FILE="<absolute path of this loaded wiki-setup/SKILL.md>"
SKILL_DIR="$(cd "$(dirname "$SKILL_FILE")" && pwd)"
if [ -n "${OBSIDIAN_WIKI_REPO:-}" ]; then
  WIKI_ROOT="${OBSIDIAN_WIKI_REPO%/}"
else
  case "$SKILL_DIR" in
    */.skills/wiki-setup) WIKI_ROOT="${SKILL_DIR%/.skills/wiki-setup}" ;;
    */skills/wiki-setup) WIKI_ROOT="${SKILL_DIR%/skills/wiki-setup}" ;;
    *) echo "Cannot derive writing-profile template root from $SKILL_DIR" >&2; exit 1 ;;
  esac
fi

WRITING_TEMPLATE=""
for candidate in \
  "$WIKI_ROOT/skills/llm-wiki/references/WRITING.md" \
  "$WIKI_ROOT/.skills/llm-wiki/references/WRITING.md"
do
  if [ -f "$candidate" ]; then
    WRITING_TEMPLATE="$candidate"
    break
  fi
done
[ -n "$WRITING_TEMPLATE" ] || { echo "Writing profile template not found under $WIKI_ROOT" >&2; exit 1; }

WRITING_PROFILE="$GLOBAL_CONFIG_DIR/WRITING.md"
if [ ! -e "$WRITING_PROFILE" ]; then
  cp "$WRITING_TEMPLATE" "$WRITING_PROFILE"
fi
```

## Step 2: Create Vault Directory Structure

```bash
mkdir -p "$OBSIDIAN_VAULT_PATH"/{concepts,entities,skills,references,synthesis,journal,projects,_archives,_raw,_staging,.obsidian}
```

- `.obsidian/` — Obsidian's own config. Creates vault recognition.
- `projects/` — Per-project knowledge (populated during ingest).
- `_archives/` — Stores wiki snapshots for rebuild/restore operations.
- `_raw/` — Staging area for unprocessed drafts. Drop rough notes here; `wiki-ingest` will promote them to proper wiki pages and move the originals into `_raw/_archived/` (created on first use).
- `_staging/` — Review queue for LLM-written pages when `WIKI_STAGED_WRITES=true`. Pages here are not visible in Obsidian's graph until promoted via `/wiki-stage-commit`.

## Step 3: Create Special Files

`obsidian-wiki setup --vault <path> [--timezone <IANA name>]` creates all of these in one go. **In Hermes, use `obsidian-wiki setup --vault-only --vault <path> [--timezone <IANA name>]` instead**: skills installed through Hermes Skills Hub are already managed there; broad setup would also install into other agents and profiles. The templates below are what it writes, for setups done by hand.

### index.md

```markdown
---
title: Wiki Index
---

# Wiki Index

*This index is automatically maintained. Last updated: TIMESTAMP*

## Concepts

*No pages yet. Use `wiki-ingest` to add your first source.*

## Entities

## Skills

## References

## Synthesis

## Journal
```

### log.md

```markdown
---
title: Wiki Log
---

# Wiki Log

- [TIMESTAMP] INIT vault_path="OBSIDIAN_VAULT_PATH" categories=concepts,entities,skills,references,synthesis,journal
```

### hot.md

```markdown
---
title: Hot Cache
updated: TIMESTAMP
---

# Hot Cache

*A ~500-word semantic snapshot of recent activity. Updated after every major write operation.*

## Recent Activity

- [TIMESTAMP] INIT — vault created at OBSIDIAN_VAULT_PATH

## Active Threads

*None yet — start ingesting sources to populate.*

## Key Takeaways

*None yet.*

## Flagged Contradictions

*None yet.*
```

### .manifest.json

Create an empty manifest so ingest skills have a tracking file to append to and
`obsidian-wiki doctor` reports the vault as complete (it treats `.manifest.json`
as a required core file):

```bash
printf '{}\n' > "$OBSIDIAN_VAULT_PATH/.manifest.json"
```

## Step 4: Create .obsidian Configuration

Create minimal Obsidian config for a good out-of-box experience:

### .obsidian/app.json
```json
{
  "strictLineBreaks": false,
  "showFrontmatter": false,
  "defaultViewMode": "preview",
  "livePreview": true
}
```

### .obsidian/appearance.json
```json
{
  "baseFontSize": 16,
  "enabledCssSnippets": ["obsidian-wiki-folders"]
}
```

### Folder colors and graph defaults

`obsidian-wiki setup` also writes `.obsidian/snippets/obsidian-wiki-folders.css` (one color per category folder in the file explorer, `_` folders dimmed) and `.obsidian/graph.json` (the same colors in graph view, with `_raw/`, `_archives/`, `_staging/`, `_meta/`, `index`, `log`, and `hot` filtered out). If the CLI is available, run `obsidian-wiki setup --vault "$OBSIDIAN_VAULT_PATH"` rather than writing them by hand. Never overwrite an existing `.obsidian` file; to recolor later, use `graph-colorize`.

## Step 5: Recommend Obsidian Plugins

Tell the user about these recommended community plugins (they install manually):

1. **Dataview** — Query page metadata, create dynamic tables. Essential for a wiki.
2. **Graph Analysis** — Enhanced graph view for exploring connections.
3. **Templater** — If they want to create pages manually using templates.
4. **Obsidian Git** — Auto-backup the vault to a git repo.

## Step 6: Verify Setup

Run a quick sanity check:
- [ ] Vault directory exists with: `concepts/`, `entities/`, `skills/`, `references/`, `synthesis/`, `journal/`, `projects/`, `_archives/`, `_raw/`
- [ ] `index.md` exists at vault root
- [ ] `index.md` frontmatter carries `timezone:` if the user chose one (`obsidian-wiki memory status` shows the zone in use)
- [ ] `log.md` exists at vault root
- [ ] `hot.md` exists at vault root
- [ ] `.manifest.json` exists at vault root (empty `{}` is fine)
- [ ] `.env` has `OBSIDIAN_VAULT_PATH` set
- [ ] `.obsidian/` directory exists
- [ ] `_staging/` directory exists (required even when `WIKI_STAGED_WRITES` is not set — created on setup for future use)
- [ ] `WRITING_PROFILE` exists at the resolved global config directory
- [ ] Source directories (if configured) exist and are readable

Report the results, including the resolved absolute `WRITING_PROFILE` path, and tell the user they can now:
1. Open the vault in Obsidian (File → Open Vault → select the directory)
2. Run `wiki-status` to see what's available to ingest
3. Run `wiki-ingest` to add their first sources
4. Run `claude-history-ingest` to mine their Claude conversations
5. Run `codex-history-ingest` to mine their Codex sessions (if they use Codex)
6. Run `wiki-status` again anytime to check the delta

## Optional Pi session recap

When the user wants a memory recap in Pi, run `obsidian-wiki hooks install --agent pi`
and verify with `obsidian-wiki hooks status --agent pi`. Pi loads the extension on
restart or `/reload`. It adds the recap to model requests. Pi already reads skills
from `~/.agents/skills/` as `/skill:wiki-query` and similar commands.
Skip the Claude Code Stop hook section for a Pi-only setup.

## Optional: Install the Stop Hook (Auto-Capture)

For Codex, use the dedicated installer instead of the Claude JSON procedure below:

```bash
obsidian-wiki setup --vault /absolute/path/to/brain --hooks-agent codex
# Or, after setup:
obsidian-wiki codex-hooks install --vault /absolute/path/to/brain
obsidian-wiki codex-hooks status
```

This registers SessionStart recap, UserPromptSubmit active retrieval (Chinese and `_raw` included), Stop capture, and detached Stop sync. It preserves unrelated hooks, backs up `hooks.json` once, and pins the installing interpreter and vault path. Codex must trust the current commands; `status` uses its app-server `hooks/list`, so `untrusted`/`modified` means the reviewed commands need Codex approval before they run. The JSON field is `timeout`, not `timeoutSec`.

To install skills + MCP server + the four hooks as one Codex plugin instead of
loose pieces (the user-facing answer to "42 skills scattered everywhere"):

```bash
obsidian-wiki codex-plugin install --vault /absolute/path/to/brain
obsidian-wiki codex-plugin status
```

It renders `$CODEX_HOME/plugins/obsidian-wiki-marketplace/` and runs
`codex plugin marketplace add` + `codex plugin add obsidian-wiki@obsidian-wiki`
(on 0.179 the marketplace `authentication` policy accepts only `ON_INSTALL` or
`ON_USE`; `NONE` is rejected). It then removes the loose copies so nothing
loads twice: bundled skills in every directory Codex scans (`~/.codex/skills`
and `~/.agents/skills` — the latter is shared with OpenCode/Aider/Pi, which
lose the copies until `setup` runs again with the plugin disabled), the four
handlers in `~/.codex/hooks.json`, and the `[mcp_servers.wiki-memory]` table.
While the plugin is enabled, `setup` and the stale-skills refresh skip both
directories, and `doctor` reports them "served by plugin". Flags:
`--keep-loose`, `--no-register`, `--trust-hooks` (records the trust the
`/hooks` review would: key = the `key` from Codex's `hooks/list`, i.e.
`<pluginId>:hooks/hooks.json:<event>:<n>:0`; `trusted_hash` = the FIRST
`sha256:` of its `currentHash` AND `trusted_content_hash` = the second, both
required. Probed on 0.179 by touching one file at a time in the installed
copy: the content hash is one digest of the whole plugin tree — any file
changed, a skill included, and every hook reads `modified`; only the first
hash stored → `modified` as soon as the content changes; the combined `A/B`
string in one field → `modified`; a source-path key → `untrusted`; editing
the marketplace source changes nothing, Codex hashes the cache copy. So every
upgrade needs `--trust-hooks` again or the hooks stop running). Plugin
`.mcp.json`/`hooks.json` may not name
paths outside the plugin (Codex validates its stdio `command`: bare executable
or `./`-relative; its `cwd`: `./` or `${PLUGIN_ROOT}`), so the MCP entry runs
`python ./scripts/mcp_server.py` under `cwd: "."`. A hook has no `cwd`: Codex
runs it in the session's working directory, so `./scripts/hook.py` only works
in a chat opened inside the plugin and every other chat fails with `can't open
file ...scripts\hook.py` — on `UserPromptSubmit` that exit code 2 shows as
"Hook blocked this message". Hook commands therefore start with
`"${PLUGIN_ROOT}/scripts/hook.py"`, which Codex expands to the installed
plugin's directory (verified on codex-cli 0.179: `hooks/list` echoes the
expanded absolute path; the hook process also gets `PLUGIN_ROOT` and
`CLAUDE_PLUGIN_ROOT` in its environment). Each script reads
`scripts/plugin.local.json` (package dir, venv site-packages, vault). The
launcher must use `site.addsitedir`, not a bare `sys.path` entry:
that is what runs the venv's `.pth` files, without which pywin32's
`pywintypes` is missing on Windows and the server extra fails to import. It
also puts the venv site-packages ahead of the base interpreter's own, which may
carry a different fastapi. Plugin hooks appear in `hooks/list` with
`source: plugin` and key `<pluginId>:hooks/hooks.json:<event>:<n>:0`;
`codex-hooks status` recognises them when the loose file has none; without
`--trust-hooks` they still need the one-time `/hooks` trust review.

Two plugin-only failure modes, both met on the first real install. (1) The
hook process runs on the base interpreter, so anything it re-spawns with
`python -m obsidian_wiki.<module>` cannot import the package: the Stop sync
worker died silently and the outcome stayed `running`. `_proc.reexec` sends
children to `python -m obsidian_wiki.<module>` on the interpreter recorded in
`plugin.local.json` (the launchers export `OBSIDIAN_WIKI_PYTHON`), the same
command as the loose layout; the git merge driver is built the same way and
must not name a cache entry, since git keeps it in the vault's config. (2)
Never activate a new render under a running Codex. Codex judges the plugin's
hooks by the trust it loaded at its own start: measured on codex-cli 0.179
against a fresh app-server, the moment the installed entry changes, every
plugin hook in a Codex that was already open fails with `plugin contents
changed; hook approval required` until it restarts — with an unchanged and
with a changed hook declaration, whatever `trust_plugin_hooks` wrote afterwards.
That is the real reason an upgrade can read as installed (`codex plugin list`
shows the version, `hooks/list` says trusted) while no hook runs; hook runs
recorded by a `codex exec` probe are easily mistaken for the desktop app's. So
`install` samples `codex_processes()` first and, while any `codex` is open,
renders and schedules `python -m obsidian_wiki.codex_plugin_waiter` detached
and without a window instead of running `plugin add`; `--when-codex-exits`
remains only for the case the process list missed but `plugin add` found the
entry held, and `--activate-while-running` takes the dead hooks knowingly.
The waiter blocks on the running processes' handles (`wait_for_processes`,
`WaitForMultipleObjects`) so it acts the moment Codex is gone, re-scans every
5 s, needs two quiet polls a second apart, then re-runs `install` with the
same flags (`--trust-hooks` included, since the hashes belong to the render
that ends up installed) and records the outcome in
`$CODEX_HOME/obsidian-wiki-plugin-activation.json` with a log beside it:
`codex-plugin status` shows it as `pending:` while it waits and as `last:`
afterwards; `uninstall` withdraws it. The older pin failure (`os error 5`,
`remains active`) came from Codex renaming the installed entry while a process
held it as its working directory; the MCP launcher now `os.chdir`s to the
system temp dir right after bootstrapping, and the waiter still waits out
entries held by sessions started on an older launcher. Not every held entry
blocks: Codex empties the entry it replaces before deleting the directory, and
the empty shell it leaves still answers 32 to the `DELETE` probe although it
serves nobody; `install` drops empty entries once nothing holds them.
`running_codex()` names the stale state from outside: an installed entry
created after the earliest running Codex started means that Codex cannot run
the plugin's hooks, and both status commands say so — `codex-hooks status`
fails then even though every hook reads trusted. `stale_mcp()` judges the MCP
server the same way: it imports the package once, so one started before the
package was last written answers with the code loaded then (`mcp: … STALE` in
`codex-plugin status`, a failing `-- MCP stale` line in `codex-hooks status`),
and `doctor` reports both under `codex-plugin` / `codex-plugin-mcp` — it is
the command a person runs first, and it used to pass through all of this.
Only a restart fixes either.

A third failure showed up on the first night of real use: the hooks were
rendered with `python ./scripts/hook.py`. That passes a test run from the
plugin root and blocks every new chat, whose working directory has no
`scripts/` (see above); `${PLUGIN_ROOT}` is the fix. Because the trust hash
covers the whole plugin, the fixed render needs `--trust-hooks` once more.

`status` additionally checks `$CODEX_HOME/obsidian-wiki-hook-health.json` for
the latest outcome. Trusted plus `last=failed` exits nonzero: a valid command
can still fail to retrieve, capture, or finish background sync. `running` and
`unknown` are explicitly unconfirmed, not success evidence. The file stores no
prompt, transcript, or vault excerpt; handler and monitoring failures still do
not block the user's session. A retry-clock test must not replace the health
lock's real monotonic timer, or its lock context can close before yielding and
silently discard the failure record.
Health records are partitioned by vault so a second vault cannot hide the
first one's failure. Legacy records migrate on the next write. An environment
opt-out records `disabled`, not `skipped` or `ok`; successful status only
includes `ok`, `skipped`, and `synced` after declaration trust is verified.
`running` older than 15 minutes is surfaced as `stale`, not left as indefinite
progress. JSON status exposes that evaluated outcome as well as the exit code.
For Stop capture, `ok` means that the reminder was emitted, not that the agent
completed a knowledge write. `wiki-capture` preserves reusable mistakes and
verified fixes; it does not count errors or save every transient debugging step.

When testing setup through a child Python process, set `XDG_CONFIG_HOME` inside the temporary HOME and remove external vault/config overrides. Setting only `HOME` can leak a test vault into the real Linux global config and contaminate later tests. On Python 3.9, `status` conservatively reports local TOML trust as `untrusted` when `tomllib` is unavailable; an available Codex `hooks/list` response still supplies the authoritative trust state. Do not add a partial TOML parser or infer trust from a stored hash.

Ask the user: **"Want to auto-capture findings at session end?"**

If yes, install the Stop hook into their global Claude Code settings so that every session
with meaningful work automatically prompts `/wiki-capture --quick` before closing.

**What the hook does:** reads the session transcript on Stop, counts file edits and shell
calls, and if significant work happened, asks Claude to run `/wiki-capture --quick` once.
The `wiki-capture` quick-mode KEEP/SKIP gate prevents noise — routine or
inconclusive sessions are skipped automatically.

**Installation steps:**

Run `obsidian-wiki hooks install`. It registers the SessionStart recap, the PreCompact capture
(keeps capture candidates through a compaction) and this Stop hook in `~/.claude/settings.json`,
appending without touching other hooks; `obsidian-wiki hooks status` checks them. Use the manual
steps below only when the CLI is older than the `hooks` command:

1. Find the obsidian-wiki repo path. If `OBSIDIAN_WIKI_REPO` is set in config, use that.
   Otherwise, check common locations: `~/Documents/projects/obsidian-wiki`, `~/obsidian-wiki`,
   or ask the user.

2. Locate the `wiki-stop-capture.sh` script. Its path differs between a pip/uv install and a
   source checkout, so check both layouts under `<REPO_PATH>` and use the first that exists:

   - `<REPO_PATH>/hooks/wiki-stop-capture.sh` — packaged install (`OBSIDIAN_WIKI_REPO`
     points at the bundled `_data/` dir, which ships the hook under `hooks/`).
   - `<REPO_PATH>/.claude/hooks/wiki-stop-capture.sh` — source checkout.

   If neither exists (e.g. an older wheel that predates bundling the hook), fetch the canonical
   copy to a stable location and point at that instead. Use the global config dir from the
   Config Resolution Protocol in `llm-wiki/SKILL.md` (XDG-style `~/.config/obsidian-wiki` by
   default, or the legacy `~/.obsidian-wiki` if that already exists):

   ```bash
   CONFIG_DIR="$( [[ -d "$HOME/.obsidian-wiki" && ! -e "${XDG_CONFIG_HOME:-$HOME/.config}/obsidian-wiki" ]] && echo "$HOME/.obsidian-wiki" || echo "${XDG_CONFIG_HOME:-$HOME/.config}/obsidian-wiki" )"
   mkdir -p "$CONFIG_DIR/hooks"
   curl -fsSL https://raw.githubusercontent.com/nizabushangtianne3/obsidian-wiki/main/.claude/hooks/wiki-stop-capture.sh \
     -o "$CONFIG_DIR/hooks/wiki-stop-capture.sh"
   chmod +x "$CONFIG_DIR/hooks/wiki-stop-capture.sh"
   ```

   Use the resolved absolute path as `<HOOK_PATH>` below.

3. Merge the hook entry into `~/.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      {
        "matcher": "",
        "hooks": [
          {
            "type": "command",
            "command": "bash <HOOK_PATH>"
          }
        ]
      }
    ]
  }
}
```

   If `~/.claude/settings.json` already exists and has a `hooks.Stop` array, **append** the new
   entry rather than replacing — don't clobber existing hooks.

   > **Note — expect a duplicate nudge inside this repo.** The obsidian-wiki repo ships its own
   > git-tracked `.claude/settings.json` registering the same Stop hook at a relative path. Claude
   > Code *merges* project-level and user-level hook config rather than letting one override the
   > other, so sessions ending inside the repo itself fire both registrations. This is expected and
   > harmless — the hook claims an atomic per-session sentinel, so only one nudge is emitted. Leave
   > both in place: removing the project entry dirties a tracked framework file and disables capture
   > for anyone who clones the repo without doing the global install.

4. Confirm: "Stop hook installed. Claude Code will prompt `/wiki-capture --quick` at the
   end of any session where you write files or run ≥ 4 shell commands."

**To uninstall later:** remove the hook entry from `~/.claude/settings.json` or set
`WIKI_STOP_CAPTURE=false` in your shell to skip capture for a single session
(`HIVEMIND_CAPTURE=false` is still honoured).

## Optional: Keep the Wiki Up to Date Automatically

If the user ran `obsidian-wiki setup`, this is already done. Otherwise ask: **"Should your agents
save finished work and decisions to the wiki without being asked?"**

If yes, run `obsidian-wiki rules install`. It adds a marked block to the global instruction file of
each agent on the machine and prints which files it changed; tell the user. `obsidian-wiki rules
remove` takes it out. If the CLI is not installed, say so and offer to install it. Do not write the
rules into the user's files by hand.

## Optional: Configure GitHub Sync

Ask the user: **"Want to sync your vault to a private GitHub repo?"**

The vault is plain markdown, so pushing it to git gets you version history, backup, and
cross-device sync for free. This is opt-in — skip it if the user declines or has no repo ready.

If yes:

1. Ask for the repo URL (e.g. `https://github.com/you/my-wiki.git`). Recommend it be **private**
   if the vault holds personal notes.
2. Run the CLI, which handles `git init`, a default `.gitignore`, and wiring the `origin` remote —
   this is the same code path `obsidian-wiki setup`'s interactive prompt and `setup.sh` use, so
   there's one implementation to keep correct (see issue #153 for why that matters):
   ```bash
   obsidian-wiki sync-setup "<repo-url>" --vault "$OBSIDIAN_VAULT_PATH"
   ```
   If the `obsidian-wiki` binary isn't on PATH (source checkout without an install), run it from
   the repo instead: `PYTHONPATH="$OBSIDIAN_WIKI_REPO" python3 -m obsidian_wiki.cli sync-setup ...`
   using whichever of `OBSIDIAN_WIKI_REPO` or a local checkout path is available.
3. Tell the user they can run `obsidian-wiki sync` any time afterward to commit and push pending
   vault changes (stages everything, commits with a timestamp, pushes). There's no config file to
   check for sync status — the vault's own `git remote` is the source of truth.

## Optional: Refresh QMD After Setup

If `QMD_WIKI_COLLECTION` is configured and the local QMD CLI is available, run `qmd update` after the initial vault files exist so the fresh vault is immediately queryable. No embedding pass is usually needed at setup time because the vault starts empty, so a plain update is enough unless you have already populated pages. Before running it, confirm the `_raw/` exclusion described in Step 1.4 is in place — otherwise this update indexes the (currently empty) staging directory into the wiki collection too, and every future draft dropped there joins it silently.
