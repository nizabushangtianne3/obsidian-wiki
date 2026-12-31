# CLI Reference

The `obsidian-wiki` Python package ships a CLI for setup, inspection, and the deterministic parts of the workflow — the things that don't need an LLM. Everything else is a [skill](skills.md) your agent runs.

```bash
pip install 'obsidian-wiki @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'
obsidian-wiki --help
obsidian-wiki --version
```

Running `obsidian-wiki` with no subcommand defaults to `setup`.

## Setup & inspection

| Command | What it does |
|---|---|
| `setup` | Install skills into your agents and write the global config |
| `codex-hooks` | Install, remove, and inspect Codex start, prompt retrieval, capture, and sync hooks |
| `codex-plugin` | Install the whole Codex integration as one plugin — skills, the `wiki-memory` MCP server, and the four hooks — from a local marketplace; `status` and `uninstall` manage it |
| `install-hermes` | Install skills through Hermes Skills Hub into one explicit profile; native check/update provenance |
| `info` | Show install paths, version, and resolved config |
| `update-check` | Print one line if a newer release is on GitHub Releases (cached; checks at most once a day) |
| `list` | List the bundled skills |
| `doctor` | Health-check config, vault shape, bootstrap assets, and installed skills; with `--project`, also reports the code-understanding capability section. `vault-config` names the vault the working directory resolves to and where that came from — a project `.env`, `OBSIDIAN_VAULT_PATH`, `@name` or the global config — so it checks the vault the other commands actually use. `setup-version` warns when setup ran with a different release than the installed package (`run: obsidian-wiki setup`), except when the two version strings name the same commit — `…+g<hash>` on both, as when a build could not see the tags and called itself `0.1.dev679+g…` — which is `info` with the real cure: rebuild from a checkout that has its tags. The `session-context` line estimates how many tokens the SessionStart hook injects. `codex-mcp-grace` warns when Codex's 1 s optional-MCP startup grace will leave this server out of the first turn (every later `memory_write` then fails with `Transport closed`) and names the top-level `mcp_optional_startup_grace_ms = 0` that fixes it. With the Codex plugin rendered, `codex-plugin` and `codex-plugin-mcp` say whether its hooks can run in the open Codex and whether its MCP server answers with the installed code — the two states `codex-plugin status` names, where a person looks first |
| `serve` | Self-host the vault: REST API, MCP over streamable HTTP at `/mcp/`, and the viewer at `/ui`; loopback unless `--host`, optional two-way git sync with `--sync-interval`. Needs the `[server]` extra and `WIKI_API_KEY` (see [Deployment](deployment.md)) |
| `mcp` | Serve the vault's memory tools over stdio for an agent to launch; needs the `[server]` extra (see [Deployment](deployment.md#connect-an-agent-mcp)). `--vault` takes a path or `@name`, and one that is not a directory is refused before the server starts |
| `ui` | Open a local web viewer for the vault (pages, graph, insights, activity, memory, health, an inbox that feeds `_raw/`, AI answers over the vault, one-click skill runs, a vault switcher, and copy-paste MCP configs to connect any agent) on `127.0.0.1:3114`; needs the `[server]` extra (see [Deployment](deployment.md#web-viewer)). `--vault` takes a path or `@name`, and one that is not a directory is refused before the viewer starts |

```bash
obsidian-wiki setup --vault ~/brain
obsidian-wiki setup --vault-only --vault ~/brain  # vault/config only; no agent skills, hooks or sync
obsidian-wiki install-hermes --hermes-home /absolute/profile --dry-run
obsidian-wiki install-hermes --hermes-home /absolute/profile --skill wiki-query
obsidian-wiki setup --project .        # also install project-local skills + bootstrap files
obsidian-wiki setup --project-only     # skip the global install (use with --project)
obsidian-wiki setup --copy             # copy skill files instead of symlinking
obsidian-wiki setup --remote https://github.com/you/my-wiki.git   # configure sync non-interactively
obsidian-wiki setup --timezone America/Detroit   # stamp the wiki in this zone (timezone: in index.md)
obsidian-wiki setup --hooks-agent codex          # lifecycle hooks for Codex instead of Claude Code

obsidian-wiki doctor --json --pretty
obsidian-wiki doctor --vault /other/vault --project .
obsidian-wiki doctor --strict          # exit non-zero on warnings too
```

`doctor` also imports every module that ships in the installed package (`package-modules`). A checkout can import cleanly while the
installed copy cannot: a module only a subcommand loads — `lint`, `staging`, or a helper added after the wheel was built — breaks at
first use instead of at startup. The check names the module and the missing symbol; `server` is probed with the anonymous key it asks
for, so its own key requirement is not reported as a packaging fault. It also compares every installed skill copy with the copy
bundled in the package (`skill-content`): `agent-installs` only counts directories, so an install can read "fully provisioned" while
its `SKILL.md` files are a release behind the code the same package runs, leaving the agent with instructions that no longer match the
CLI. A copied install is compared file by file and a difference is a warning naming the agent and file; a symlinked install is this
package's own files and cannot drift. Run `doctor` after an upgrade or after hand-patching the install.

After an upgrade, the next command other than `setup`, `info`, `doctor`, `memory`, `hooks`, and `codex-hooks` refreshes the skills in every agent directory setup already installed into, in the same symlink or copy mode, and records the new version. The trigger is not the version string alone: setup also records `OBSIDIAN_WIKI_SKILLS_SHA`, a digest of the bundled skill files, and a changed digest refreshes too. An editable install keeps one version while its skills change, so keying on the version left every installed copy a release behind the running code while `doctor` still counted the directories as fully provisioned. A config written before that key existed does not refresh on every run; it gets the digest the next time setup runs. It never adds skills to an agent you didn't set up. Only the copy that ran setup does this: a second install or a source checkout leaves your skills alone and prints a line saying which copy they come from — run `setup` from the copy you want to switch. Those commands also print a one-line notice when a newer release is on the fork's GitHub Releases; it never points at PyPI, whose package is upstream's. Neither the refresh nor the notice runs for a command invoked with `--hook` — the hooks' own `recall` and `sync`: every hook script discards stderr, so nothing printed there could be read, and the stale check alone added 25 ms to every prompt. The check runs at most once a day, fails silently offline, and is off in CI or with `OBSIDIAN_WIKI_NO_UPDATE_CHECK=1`. A source build — a version with `.dev`, `+g` or `+dev` — is told to update from its checkout instead: a release install would replace it, and whatever it carries that the release does not.

### Hermes profile installation
`install-hermes` accepts `--hermes-home` (or requires `HERMES_HOME`), repeatable
`--skill`, `--source owner/repo`, `--yes` (confirmation only; scans still apply), and `--dry-run`. It never installs dependencies,
adds hooks, writes wiki config, or edits Hermes hub metadata itself. Existing
destination names are refused; use native `hermes skills check/update` for
maintenance. `setup --vault-only` initializes the vault and existing shared wiki
config separately, and rejects `--project`, `--project-only`, and `--remote`.


### Session hooks

Claude Code hooks bracket a session: `wiki-session-recap.sh` at SessionStart injects the vault's memory, `wiki-stop-capture.sh` at Stop nudges a capture, and `wiki-auto-sync.sh` at Stop syncs a vault that has a git remote after every turn; the recap hook pulls first at SessionStart (`OBSIDIAN_AUTO_SYNC=off` disables both). `wiki-precompact-capture.sh` at PreCompact asks the compaction summary to keep a "Wiki capture candidates" list, so findings from before a compaction are still there when Stop nudges. It never blocks compaction; turn it off with `WIKI_PRECOMPACT_CAPTURE=off`.

A third, `wiki-prompt-recall.sh` at UserPromptSubmit, is opt-in: it adds up to 4 relevant note links with their summaries (about 900 characters) to a prompt, and nothing when no note clearly matches. It runs `obsidian-wiki recall --hook`. `hooks install` never adds it; register it by name.

**`setup` registers the default Claude Code hooks for you.** Pass `--no-hooks` to skip. The commands below are for changing your mind later, or for checking what is wired up.

| Command | What it does |
|---|---|
| `hooks install` | Register the SessionStart, PreCompact and Stop hooks; idempotent, appends without touching your other hooks |
| `hooks install --only UserPromptSubmit` | Register the opt-in per-prompt recall hook |
| `hooks uninstall` | Remove our entries and nothing else |
| `hooks status` | Registered? Bundled? Executable? Can the hook reach the package? Exit 1 if not |

```bash
obsidian-wiki hooks status     # what is registered, and can the hooks reach the package?
obsidian-wiki hooks install    # if you ran setup --no-hooks and changed your mind
```

`hooks status` is the answer to "why is nothing being injected?". Both hooks exit silently on every failure so they can never break a session, which also means a missing registration or an unreachable package is invisible from inside one. `doctor` runs the same check. Set `WIKI_RECAP_DEBUG=1` to have the recap hook explain each silent exit on stderr.

#### Pi session recap

Pi discovers the [shared skills](agents.md) automatically. To also send a memory recap to the model in each session, install the optional extension.

```bash
obsidian-wiki hooks install --agent pi
obsidian-wiki hooks status --agent pi
obsidian-wiki hooks uninstall --agent pi
```

Restart Pi or run `/reload` after installing or removing the extension. The commands manage only `extensions/obsidian-wiki.js` under `PI_CODING_AGENT_DIR` (default `~/.pi/agent`). Status reports a missing or outdated copy with exit code 1. Rerun install after upgrading to refresh the extension. Local edits and unrelated files are preserved.

Pi needs `obsidian-wiki` on its PATH. At session start the extension runs `memory recap` once, using the session directory for vault resolution and the Git root name or directory name for project scope. The recap goes into outgoing model context and stays out of Pi's session log. Empty results, failures and timeouts leave the context unchanged. The extension supports `WIKI_SESSION_RECAP=off`, `WIKI_RECAP_PROJECT`, `WIKI_RECAP_TIMEOUT`, `WIKI_RECAP_MAX_WORDS` and `WIKI_RECAP_MIN_CONFIDENCE`. It performs no capture or Git sync.

### Agent rules

The Claude Code Stop hook only reminds. A rule in each agent's context file tells it to look in the wiki before answering about your work and save decisions, finished work and fixes at the end of a task. `setup` adds it by default.

| Command | What it does |
|---|---|
| `rules show` | Print the rules, to paste into an agent that has no global instruction file (Cursor's user rules, a chat app) |
| `rules install` | Add them to every agent below that is on this machine, or bring an older copy up to date |
| `rules remove` | Take them out again and leave the rest of each file alone |

| Agent | File |
|---|---|
| Claude Code | `~/.claude/CLAUDE.md` |
| Codex | `~/.codex/AGENTS.override.md` if you have one, else `~/.codex/AGENTS.md` |
| Gemini CLI | `~/.gemini/GEMINI.md` |
| GitHub Copilot CLI | `~/.copilot/copilot-instructions.md` |
| Kiro | `~/.kiro/steering/obsidian-wiki.md` |
| Pi | the context file you already have in `~/.pi/agent/`, else `AGENTS.md` there |
| OpenCode | `~/.config/opencode/AGENTS.md` if it exists; without one OpenCode reads `~/.claude/CLAUDE.md` |

The rules sit between `obsidian-wiki-rules` markers and nothing outside them changes. A file that already has the hosted wiki's saving rule is left alone, so work is not saved twice. Skip them with `setup --no-rules`, or for good with `OBSIDIAN_AGENT_RULES=off` in the environment or the global config. Upgrading never adds them: re-run `setup` or `rules install`. `setup.sh` (git clone) does not add them either, because it installs only some of the skills globally.

A malformed `settings.json` is refused rather than overwritten.

### Codex lifecycle hooks

`setup --hooks-agent codex` installs four handlers into `$CODEX_HOME/hooks.json` (normally `~/.codex/hooks.json`) instead of Claude Code's hooks. The default `setup` remains Claude-only; select one agent so two Stop capture gates do not compete.

```bash
obsidian-wiki setup --vault ~/brain --hooks-agent codex
obsidian-wiki codex-hooks install --vault ~/brain
obsidian-wiki codex-hooks status
obsidian-wiki codex-hooks uninstall
```

- **SessionStart** injects the memory recap.
- **UserPromptSubmit** recalls up to four distilled or `_raw` pages, including Chinese CJK-bigram matches; a word that mixes scripts without a space (`stop钩子`, `fork原仓库`) is split into its Latin and CJK runs first, so neither half is lost, and the bigrams that are function words (`我要`, `的是`, `完全`…) are dropped from the question's terms on both paths. `recall_brief`'s precise hits come first and the lexical query tops the list up to four at the same 7-point gate, the whole block kept under the hook's output ceiling. Every non-empty prompt also reminds the agent to run `memory_search`/`query` actively and read every `should_read` body; automatic clues are not the answer. A miss emits an explicit search reminder.
- **Stop capture** records the turn and shows nothing (`WIKI_STOP_CAPTURE=auto`, the default): it appends what the session's own transcript says about the turn — the prompt, the final reply, the files that changed, the tools that ran, the pages the agent saved — to `_raw/codex-会话-<thread>-<date>.md`, one page per Codex thread per day — the thread is the first two groups of its session id, a UUID v7's creation millisecond, so two threads never share a page. That record is what makes "every turn is in the vault" true without a model or a round trip; distilling it into a page stays the agent's job (`wiki-capture`). The rollout is read backwards to the turn's own boundary, so a page another thread wrote meanwhile is never taken for this agent's, and what Codex puts in the user's seat (a hook's reminder, the goal continuation) is not recorded as a prompt. A vault that cannot be written is not shown either: the record waits in `$CODEX_HOME/obsidian-wiki-record-spool/` and the next Stop writes it; `codex-hooks status` is where a failure shows. A spool file damaged beyond writing (a crash while spooling, a field missing) is set aside as `.corrupt` rather than left to block the records behind it, and `status` counts what still waits and what was set aside. A turn that never got a Stop — Codex was closed or restarted while it ran — is written by the thread's next Stop from the transcript, headed by when it ran and marked `（补记）`; that search stops at the first turn already on its page, at turns more than 48 hours old, and after 40 turns. `WIKI_STOP_CAPTURE=block` restores the earlier contract — block with the `wiki-capture` reminder until the agent saved or wrote a standalone `SKIP`/`跳过：本次…` line; a turn the transcript shows already saved (a completed `memory_write`, an `apply_patch` to a vault page, or a vault page changed since the turn began that a command of the same turn names) is let through — and `off` disables the handler.
- The transcript is read backwards within a 16 MiB budget; a turn that began above it gets one more read, up to 64 MiB. Only a turn longer than that is recorded from its end, and its prompt line then says the beginning was not reached (`提问未读到`) instead of claiming the turn ran on its own: a placeholder in that line is a statement about the record, never about the user.
- **Stop sync** launches a detached worker which uses the same locked, Chinese-detailed-commit sync as the CLI and retries with bounded backoff until the vault is clean and has no commits ahead of its upstream.

The commands pin the installing Python interpreter and, when supplied, the absolute vault path. They require no Node runtime, model, or API key. Install preserves unrelated hooks and a one-time `hooks.json.obsidian-wiki-backup`; it only migrates the four known legacy `codex-*.mjs` shims. Codex command hooks use `timeout` (seconds), not `timeoutSec`.

`codex-hooks status` asks the installed Codex `app-server` for `hooks/list`, so `trusted` means Codex accepted the current normalized declaration hash. A `sha256` string in `config.toml` alone is not health evidence: `untrusted`, `modified`, and `disabled` fail status. Without a Codex executable, status reports runtime trust as unverified rather than guessing. Review the installed commands and approve them through Codex's hook trust UI after installation or an intentional command change.

Declaration trust is not proof that a handler ran successfully. Status also
reports `last=ok`, `skipped`, `disabled`, `running`, `stale`, `synced`, `failed`, or `unknown` from
`$CODEX_HOME/obsidian-wiki-hook-health.json`. A failed execution makes the
command exit nonzero even when the declaration is trusted; `running` and
`unknown` are reported as unconfirmed rather than falsely claimed successful.
A record is never dropped because the health file's lock was busy: a writer
that cannot take it within two seconds parks its record beside the file and the
next hook merges it, and `status` notes how many are parked.

### Codex plugin: everything in one unit

The loose layout above puts the skills in `~/.codex/skills`, the hooks in
`~/.codex/hooks.json`, and leaves the `[mcp_servers.wiki-memory]` table for you
to write into `config.toml` by hand. Three places, three things to forget.
`codex-plugin` renders the same integration as one Codex plugin and registers
it through a local marketplace, so `codex plugin remove` takes all of it away:

```bash
obsidian-wiki codex-plugin install --vault ~/brain   # render + register + remove the loose copies
obsidian-wiki codex-plugin status
obsidian-wiki codex-plugin uninstall
```

`install` writes `$CODEX_HOME/plugins/obsidian-wiki-marketplace/` with the
plugin under `plugins/obsidian-wiki/` (`skills/`, `.mcp.json`, `hooks/hooks.json`,
`.codex-plugin/plugin.json`), then runs `codex plugin marketplace add` and
`codex plugin add obsidian-wiki@obsidian-wiki`. Unless `--keep-loose` is given
it also removes what would otherwise load twice: the bundled skills from
every directory Codex scans for skills — `~/.codex/skills` and `~/.agents/skills`
— the four handlers from `~/.codex/hooks.json`, and the
`[mcp_servers.wiki-memory]` table. Nothing else in those files is touched.
(`~/.agents/skills` is also read by OpenCode, Aider, Droid and Pi; they lose
the loose copies until `setup` is re-run after the plugin is disabled.) While
the plugin is enabled, `setup`, the stale-skills refresh and project installs
leave both directories alone, so a later run cannot scatter the skills back
beside the plugin's `obsidian-wiki:<name>` entries; `doctor` reports them as
"served by plugin" instead of counting them missing. `--no-register` renders
without calling Codex, for a machine where `codex` is not on `PATH`; the
command then prints the two lines to run by hand.

Codex validates a plugin's `.mcp.json` before loading it and refuses any path
outside the plugin, so neither file names the venv's `python.exe` or the vault.
Both start the bare `python` with a script beside them. The MCP entry sets
`cwd: "."`, so its `./scripts/mcp_server.py` resolves inside the plugin; a hook
has no `cwd` and Codex runs it in the chat's working directory, so the hook
commands name the script as `"${PLUGIN_ROOT}/scripts/hook.py"`, which Codex
expands to the installed plugin's directory. The script reads `scripts/plugin.local.json` — written at render time
with the package location, the venv's `site-packages` and the vault — puts the
venv's libraries on `sys.path` (running its `.pth` files, which is how pywin32
finds `pywintypes`), checks the interpreter version against the venv's
`pyvenv.cfg`, and hands over to the package. One process, no stdio relay.

Two consequences of running on the bare interpreter are handled for you. Each
render is versioned by a digest of its content (`<version>+…render.<digest>`),
so Codex installs an upgrade as a new cache entry instead of renaming the one
a running session is using, and an unchanged re-render keeps its version and
is skipped when Codex reports it runs that version. The reason that rename
matters: Codex backs the installed entry up by renaming it, and Windows
refuses (`os error 5`, "remains active") while a process has the directory as
its working directory — which the MCP server, started with `cwd: "."` and kept
for the whole session, used to have. The server now steps out of the plugin
directory as soon as it has bootstrapped; a session started before that still
pins its copy, which the deferred activation below waits out as well. Which
version Codex runs comes from
`codex plugin list --json`, never from the cache directory — an add that could
not activate leaves its staged copy there, identical to the render — and
`codex-plugin status` prints it as `runs:`, flagging a render Codex has not
picked up. And `plugin.local.json` records the interpreter the
package is installed in, which the launchers export as `OBSIDIAN_WIKI_PYTHON`:
the processes they start (the Stop sync worker, the git merge driver, a
retrying `sync --hook`) run `python -m obsidian_wiki.<module>` on that one, the
same command the loose layout uses — the base interpreter Codex started them
on cannot import the package at all, and a plugin cache entry is the wrong
thing to leave in the vault's git config.

Activating a new copy under a running Codex is never done, pin or no pin. A
Codex judges the plugin's hooks by the trust it loaded at its own start:
measured on codex-cli 0.179 against a fresh app-server, the moment the
installed entry changes, every plugin hook in a Codex that was already open
fails with `plugin contents changed; hook approval required` until it
restarts — with an unchanged and with a changed hook declaration, and whatever
the trust table on disk says. The one other thing that revives them is that
Codex's own client approves the hooks again: measured the same way,
`config/batchWrite` setting `hooks.state.<key>.trusted_hash` to the
`declaration/content` value a fresh `hooks/list` returns, with
`reloadUserConfig`, makes the very next turn's plugin hooks pass. A client
rarely gets the chance, though — `hooks/list` for a running thread answers
from that thread's registry, compares the declaration hash alone, and keeps
reporting `trusted` — so a restart stays the remedy. That is how an upgrade
can read as installed while nothing runs. So whenever a `codex` process is
open (the desktop app's `app-server`, CLI chats — by exact image name, so the
sandbox service does not count), `install` renders — into
`$CODEX_HOME/obsidian-wiki-plugin-staging/`, never into the marketplace, which
is live: the app-server's `plugin/list` re-materializes the configured plugins
from that directory whenever the version there differs from the installed one,
and that replaces the cache entry the open Codex is running (measured: a render
written there at 09:56 became the running copy at 09:57, with no `plugin add`
anywhere) — removes the loose copies, and instead of `codex plugin add`
starts a detached process with no window
(`python -m obsidian_wiki.codex_plugin_waiter`). That waiter blocks on the
running processes themselves (a Windows process handle signals the moment one
exits), re-scans every 5 s for a Codex that started meanwhile, also refuses to
act while a cache entry is held (the `DELETE`-access probe, error 32), needs
two quiet polls a second apart, and then runs the same `install` again with
the same flags — `--trust-hooks` included, since the hashes belong to the
render that ends up installed. It records what it is doing in
`$CODEX_HOME/obsidian-wiki-plugin-activation.json` and a log of the same name
beside it; `codex-plugin status` shows the staged render as `staged:`, a
schedule as `pending:` and its outcome afterwards as `last:` (`done`, `failed`, `expired` after a week,
`cancelled`, or `lost` when the waiter died without a word). `uninstall`
withdraws a pending schedule and removes the staged render, and an `install`
that activates the render itself closes it and drops the staging copy. The
version Codex already runs is rendered in place and not deferred, so a
re-render under an open Codex changes nothing. An `install` for another
render replaces the record, and a waiter of this package then steps aside at
its next poll; one started by an older package would have run `plugin add`
beside the new one, so the install stops it — only a process that still
answers to the waiter module, since a recorded PID alone proves nothing.
`--activate-while-running`
takes the dead hooks knowingly, for a `codex.exe` that will not go away;
`--when-codex-exits` covers the one case the process list cannot — Codex went
unnoticed but `plugin add` found its entry held — and is otherwise implied.

`codex-plugin status` and `codex-hooks status` recognise what that failure
looks like from outside: when the installed cache entry was created after the
earliest running Codex started, both say that the open Codex cannot run the
plugin's hooks and that only a restart fixes it — `codex-hooks status` fails
then, even though every hook reads `trusted` — unless the health file shows
that Codex ran a plugin hook after the entry appeared: every record names the
processes above the hook, and a running Codex that started before the entry
dispatching one afterwards proves the hooks it runs are this copy's — either
its client re-approved them, or it loaded its plugins after the install
(measured: a Codex that started one second before the activation finished ran
SessionStart on the new copy). `codex-plugin status` then says the hooks run, and
`codex-hooks status` stays green. Each line also carries the time of its last
outcome (`last=recorded 10:54`), so a hook that stopped recording an hour ago
is visible in the same glance. After a compaction Codex
dispatches SessionStart again with `source: compact`; the handler counts
that, so `codex-hooks status` shows `last=ok (compact) [startup×1, compact×27]`
and a re-injected recap is a fact, not an assumption.

The server gets the same judgement: it imports the package once, so one
started before the package was last written answers every `memory_*` call with
the code loaded then — measured: a build 159 commits old kept serving a session
in which `codex plugin list` named the newest. `codex-plugin status` prints it
as `mcp: … STALE`; `codex-hooks status` as a `-- MCP stale` line that fails the
command. `scripts/verify_installed_package.py --processes` lists the same
servers with their age, the plugin's launcher included.

What that refusal leaves behind is an empty shell: Codex empties the entry it
replaces before deleting the directory, and only the delete fails. The shell
still answers "held" to the probe although it can serve nobody — on the first
real upgrade it read like the thing blocking every later install — so
`install` removes empty entries once nothing holds them, and never touches the
entry Codex runs.

Plugin hooks are non-managed hooks: open `/hooks` in Codex once and trust the
four new entries, exactly as for the loose layout — or pass `--trust-hooks` to
`install`, which records the same trust the review does (keyed by the `key`
Codex's `hooks/list` reports; `trusted_hash` is the first hash of its
`currentHash`, `trusted_content_hash` the second), for hooks you have already
reviewed. The second hash covers the whole installed plugin: any file changed —
a skill, a launcher — and all four hooks read `modified` again and Codex stops
running them until they are trusted once more, so an upgrade needs
`install --trust-hooks` again; `install` without it says which hooks are not
trusted. Revoke either way in `/hooks`. `codex-hooks status` reports
them from Codex's own `hooks/list` (`source: plugin`) when the loose file has
none, so it does not call a working install "NOT registered". The skills the
plugin carries are a copy; `.agents/skills` and the other agents' directories
are untouched and keep serving non-Codex hosts.
The record contains only the vault path, handler name, outcome, timestamp, and
a bounded error summary — never prompts, transcripts, or vault excerpts.
Handlers still fail open so a monitoring or vault error cannot block the
session. The small read-modify-write record is serialized across processes;
Each vault has its own record; writes for one vault do not hide another vault's
failure. Legacy single-vault records migrate on the next update. `disabled`
means an opt-out environment switch prevented the handler's work, while
`skipped` covers a legitimate no-op such as an empty prompt or explicit capture
SKIP; neither is displayed as a successful `ok`.
A `running` sync older than 15 minutes is reported as `stale` and fails status,
so a killed worker cannot leave an indefinitely healthy-looking progress state.
For Stop capture, `ok` means that the handler emitted the capture request;
it is not evidence that the agent subsequently wrote a knowledge page.
`captured` means the gate stood down because the transcript showed a save by
the same turn; its source names the evidence, `transcript` (MCP write or
`apply_patch`) or `vault` (a page this turn's command named changed).
`recorded` means the handler wrote the turn's record itself; its source names
the evidence that the agent had also saved when there was one, and its note
says how many earlier turns that Stop backfilled (`backfilled 3 turn(s)`). A
`failed` record names the error and where the turn was spooled for the next
Stop. A source label belongs to the turn that produced it and is never
inherited from the one before. Codex sends Stop with `stop_hook_active` once a
block happened earlier in the turn. In block mode that is the Stop after our own
block: the handler stands down and records nothing, so it cannot hide the turn's
real outcome (a parallel thread's second Stop used to turn a `recorded` into
`skipped`). In auto mode it records the turn like any other — the flag only says
that a block happened, and a three-hour turn blocked once at 05:45, while block
mode was still the default, used to end with the flag set and go unrecorded.
Reusable mistakes and verified fixes belong in `wiki-capture`; this mechanism
does not count errors or automatically turn every transient failure into a note.

Handlers fail open on malformed input or local errors so a broken vault does not prevent a session. Set `WIKI_HOOK_DEBUG=1` for diagnostics on stderr. `WIKI_SESSION_RECAP=off`, `WIKI_PROMPT_RECALL=off`, `WIKI_STOP_CAPTURE=off`, and `OBSIDIAN_AUTO_SYNC=off` disable their respective handlers.

### Upgrading the framework

`doctor` never checks for new releases; `obsidian-wiki update-check` does, and
regular commands print its notice. To upgrade, reinstall from the fork's tag:
`pipx install --force git+https://github.com/nizabushangtianne3/obsidian-wiki@vX.Y.Z`
(or `pip install --force-reinstall` with the same URL). Not `pipx upgrade`:
PyPI's package is upstream's and would replace this fork.
The next command refreshes the skills already installed in your agents; run
`obsidian-wiki setup` to add skills to an agent for the first time.

## Querying & linting

| Command | What it does |
|---|---|
| `query <question>` | Answer a question from the configured vault's index |
| `lint [vault]` | Find missing frontmatter, broken links, duplicates, orphans, a second frontmatter block hidden behind the first (`nested_frontmatter`, a failure with the block's line and hidden keys — every reader takes the first block only, so the second one's `tier`, `lifecycle`, `related` and `provenance` are invisible to search, context packs and this lint), a page whose body is a serialized copy of itself rather than prose (`escaped_frontmatter`, a failure with a reason: `escaped frontmatter` when the second block's `---` is followed by the two characters `\` and `n` instead of a newline, `serialized tool call` when the body opens with `{"content"` or carries `</arg_key>`/`<arg_value>` in its first 500 characters outside code — an agent pasted a tool call's arguments into `content`; code spans and fences are exempt, so a page that teaches the shape stays clean), `_raw/` notes that carry frontmatter but no summary (`unsearchable_raw_notes`, a warning — search indexes them by default and ranks on the summary, so such a note is counted as searchable while no metadata query can return it; a bare note with no frontmatter at all is a rough capture by design and is not reported), `snapshot_mismatch` (a warning when optional `snapshots:` does not match the ledger invert — the page is reported, never rewritten, and `--strict` does not promote it), and `sources:` entries holding a machine absolute path (`machine_path_sources`, a warning — the page is reported, never rewritten), `^[file.md:42-58]` citations whose lines don't exist (`broken_citations`, a warning), and counts or amounts with no date on the line, such as `23 stars` or `55 customers` (`undated_claims`, a warning with page and line; dated headings, `journal/`, code, and quotes are exempt), and manifest sources whose listed pages are empty or all missing (`uncovered_sources`, a warning — a source dropped between ingest and now), pages whose source file was deleted from the vault (`missing_sources`, a warning with the source and its pages; sources on another machine, web pages and pasted text are not reported), and `[[page#Heading]]` / `[[page#^block-id]]` links whose target page exists but whose heading or block id does not (`broken_heading_anchors`, a warning with page, target and anchor; headings match ignoring case and punctuation, nested `#H1#H2` checks the last segment, code is ignored — such a link silently opens the page at the top), and Markdown files over 1,000,000 bytes, which Obsidian can't open (`oversized_pages`, a warning with the size in bytes; `_raw/` is included, since Obsidian loads it too). Links resolve against the linted pages first and then against live `_raw/` notes — the ones `query` returns — so a page citing raw evidence by its stem is not broken; `[[_raw/_archived/…]]` keeps its own rule (an existing file resolves, a missing one is reported by path). The report's `stats.failing` names only the findings that set `fail` and `stats.warning` the advisory ones; the text output ends with the same `failing: …` or `warning: …` line, because the per-finding counts do not say which row caused the status. Paths listed in the vault-root `.okignore` (gitignore-style: `_inbox/`, `/notes/old`, `*.draft.md`; no `!` negation) are skipped, as they are by the other commands that read pages (`query`, `graph-query`, `graph-analyse`, `context-pack`, `recall`, `trust-*`, `memory`, `staging list`, `batch-plan`, the server's search and status). It hides pages from those walks and is not access control: a path you name yourself still opens (`staging promote`, the server's `read_page`), and `sync` still commits ignored files |
| `eval` | Score the query index against a gold set — recall@k, MRR, intent accuracy |
| `recall [prompt]` | Print up to 4 notes relevant to a prompt as `[[link]] — summary` lines, or nothing. A note counts only when at least two prompt words match its title, aliases, tags, or summary as whole words. Pages with a `superseded_by`, or outside their `valid_from`/`valid_until` dates, are left out. Chinese, Japanese and Korean have no spaces to split on, so CJK text is matched by character bigrams on both sides — an unsegmented Chinese prompt still recalls. The rough `_raw/` notes are ranked too, and `--skip-raw` leaves them out (see "Searching `_raw/` notes" below). `--public-only` also leaves out `visibility/internal` and `visibility/pii` notes. `--hook` reads a Claude Code UserPromptSubmit payload from stdin; `--max-notes`, `--max-chars`; `--explain` says why each page made the brief or missed the gate |

```bash
obsidian-wiki query "what do I know about MCP security?"
obsidian-wiki query "rate limiting" --top 12 --max-read 5 --json
obsidian-wiki query "release notes" --public-only

obsidian-wiki lint                     # uses the configured vault
obsidian-wiki lint /path/to/vault --strict
obsidian-wiki lint @research --json    # uses <config dir>/config.research only
obsidian-wiki lint --strict-trust      # fail on trust-ledger problems, not just warn
obsidian-wiki lint --allow-lifecycle active --allow-relationship-type synthesizes \
  --required-trust-field updated --schema-source /path/to/vault/AGENTS.md
```

`--explain` adds why the answer came out as it did, recorded by the computation that made it rather than rebuilt afterwards (the MCP tool `memory_search` and `GET /v1/search` take the same two switches as `explain` / `explain_page` and return the trace as `explain` in the reply): which words became terms and which were dropped (stop words, shorter than three letters); how many pages are indexed and retrievable, which folder was searched, whether raw notes were included; for every page that matched a term, the field each term hit and its points, the degree bonus and tier weight, whether a raw note was demoted and from what score, and what became of it: read at which position of `should_read`, a weak match (one term where two must agree), below `--top`, a body already listed, or no reading slot left. When the answer is `index_only`, it says which gate made it so. `--page PATH` (it implies `--explain`) accounts for one page by path or stem and names the first rule that kept it out: not indexed (a file the index does not read, a skipped folder, or `--skip-raw`), no longer current, outside `--path-prefix`, no query term in its title, tags or summary (a body is never scored, so that is where the words must go), cut by `--top`, a weak match, a duplicate body, or the reading limit. `--json` carries the whole record as the `explain` object; `graph-query` takes the same two flags. The explanation changes nothing about the answer: with or without it the candidates and `should_read` are identical.

Lint resolves its vault and schema together — the same order as every command: `@name`, an explicit path (no config inheritance), `OBSIDIAN_VAULT_PATH` in the environment, the nearest CWD `.env` or the vault folder around it, then the global config. CLI schema flags extend/replace that resolved vault's settings and are recorded in the JSON `schema` block.

### Colliding page stems

`duplicate_stems` reports two or more pages whose filename stems are equal after slugging —
`concepts/vector-search.md` and `entities/vector-search.md` across folders, or `Vector Search.md`
beside `vector-search.md` inside one. A bare `[[vector-search]]` link then means whichever page
is nearer to the linking page, as in Obsidian, which is easy to get wrong. Pages in different
folders are separate graph nodes (their ids become their paths, e.g. `concepts/vector-search`);
two files in one folder that slug alike still share a node, since nothing distinguishes them. The
check uses the same page selection as `graph_analysis` — root
`index.md`/`log.md`/`hot.md`/`_insights.md` are excluded, and a legitimate `concepts/index.md` is not.

Links resolve the way Obsidian resolves them, in every command that reads the link graph
(`graph-analyse`, `graph-query`, `lint`): `./`/`../` relative to the linking file, then an exact
vault path, then a path relative to the linking file's folder, then a path suffix, then the bare
name, taking the candidate that shares the most folders with the linking page. A vault of
per-project sub-wikis can therefore link `[[concepts/plan]]` inside each project. Links inside
inline code or fenced blocks are not links, and `AGENTS.md`/`CLAUDE.md`/`GEMINI.md` (anywhere) and
the root `README.md` are agent instructions, not pages.

It is independent of how any link is written: the collision is between the pages, not between
references to them, so a vault where nothing links to the stem is still reported.

`duplicate_titles` does not cover this — it keys on the `title:` value, and stems can collide
while titles differ (`"Vector Search"` and `"vector-search"` slug to the same stem).

The check warns. A vault carrying a collision moves from `pass` to `warn`, which leaves
`obsidian-wiki lint` at exit 0 and takes `obsidian-wiki lint --strict` to exit 1.

### Redirect stubs

A `wiki-dedup` merge leaves a redirect stub at the secondary page's path: the stub keeps
its original title and filename so old links stay usable, and its frontmatter carries
`redirects_to: "[[<canonical page>]]"`. A stub is not a content page, so stubs are
excluded from the `duplicate_titles` and `duplicate_stems` candidate sets — a successful
merge no longer reports the pair it just created. The pointer itself is validated
instead: a stub whose target does not resolve, points at itself, or points at another
stub is a `redirect_issues` finding (`missing_target`, `self_reference`, or
`redirect_chain`). Like the duplicate checks, it warns rather than fails.

### Snapshot provenance (`snapshots:`)

`sources:` names the upstream inputs a page was distilled from — URLs, repo paths, agent logs,
portable file keys. Optional `snapshots:` is separate: when present, it lists the archived
files under `_raw/_archived/` (vault-relative) that the manifest says this page came from.

Clicking on links in the `snapshots` property allows you to easily view the
source files used to construct the page.   You can also go to the url of the
source file in the `sources` section, but since the Internet is ephemeral, the
upstream source may have changed, moved or been deleted since import, making it
not possible to establish information provenance.  The `snapshots` property
ensures you can always reconstruct page provenance, at least from files that
were added to `_raw`.

`/wiki-lint` is `snapshot` aware: it inverts `.manifest.json` — unioning each
source's `pages_produced` and `pages_created`, resolving keys to those archive
paths — and compares the set to `snapshots:` on the page.  Values written as
`"[[path|title]]"` or unaliased `"[[path]]"` are unwrapped before comparison.
When the invert is non-empty and the field is missing or differs,
`snapshot_mismatch` reports the page with expected vs actual path lists. It
warns only; lint never rewrites frontmatter, and `obsidian-wiki lint
--strict` does not promote this finding to exit 1.

To actually update the `snapshots` property:

```bash
obsidian-wiki snapshots set concepts/attention.md --archive _raw/_archived/paper.pdf
obsidian-wiki snapshots apply --from-json lint.json          # dry-run: preview, no writes
obsidian-wiki snapshots apply --from-json lint.json --apply  # write
```

`/wiki-ingest` now uses `obsidian-wiki snapshots set PAGE --archive …` to
update the `snapshots` property.  It unions the given archive paths into the
page's current `snapshots:` (prior archives stay). Every `--archive` argument
must resolve to an existing file under `_raw/_archived/` (nested dirs are fine).
A missing archive, or a staging-only `_raw/<name>.md` with no archive beside it,
fails the whole command and writes nothing.

For retrofitting an existing vault with snapshots, or fixing lint
`snapshot_mismatch` warnings, you can use `obsidian-wiki snapshots apply
--from-json FILE|-`. It reads `findings.snapshot_mismatch` from lint JSON.  Without
`--apply` it prints the pages and `snapshots:` that would be written and exits
0.  `--apply` replaces each listed page's `snapshots:` with that row's
`expected` set.  Each list item is written as a quoted wikilink with display
text so YAML does not treat `[[` as nested arrays and Obsidian Properties can
show a clickable **title**:

```yaml
snapshots:
  - "[[_raw/_archived/foo|foo]]"
  - "[[_raw/_archived/paper.pdf|paper.pdf]]"
```

### Lifecycle transition checking

`illegal_lifecycle_transitions` compares each page's current `lifecycle` against the value recorded in `_meta/trust-ledger.json` at its last review, and flags moves the state machine forbids: any state falling back to `draft` (only ingest sets `draft`), and any exit from `archived` (a restore is a deliberate delete-and-recreate, not a transition).

`draft` to `verified` is deliberately **not** flagged — ledger snapshots are sparse, so a legitimate intermediate `reviewed` may have happened between two reviews.

The check warns by default and fails only under `--strict-trust`. Pages whose ledger entry predates the `lifecycle` field carry no baseline and are skipped silently, so existing vaults behave exactly as before until their next `trust-record`.

## Decision layer (optional)

Off by default. With it on, small closed judgments go to a System One decision model (TypeSafe Jev) instead of the agent reading pages to decide. Every command fails open to its plain output and never writes. Full reference, including exactly what is sent: [Decision layer](decisions.md).

| Command | What it does |
|---|---|
| `graph-query <vault> <question> --decide` | Gate the ranked candidates before any body is opened: confident hits move up, confident misses go to `dropped_candidates`, and `should_read` is rebuilt (`decision.should_read_before` keeps the old list). Structural intents are never gated |
| `decide status` | Show the layer's config, thresholds and `key_present`; makes no network call |
| `decide triage <source> --vault V --decide` | For a source, label the existing pages it could touch `update`, `duplicate`, or `unrelated`, and return a `verdict` (`update_existing`, `duplicate_skip`, `new_page`, `undecided`) with a reading `shortlist` |
| `decide contradictions --vault V [--entity E] --decide` | Pair sections on different pages that mention the same entity, then rank the pairs for reading (`priority` 1 to 4). It never decides that a contradiction exists |

All three take `--decide` / `--no-decide`, `--decide-act`, `--decide-confirm`, `--decide-timeout`, `--decide-model`, and `--no-order-check`. Without `--decide` or `OBSIDIAN_WIKI_DECISIONS=typesafe`, `graph-query` output is unchanged, and the `decide` subcommands return the plain result with `decision.reason: "disabled"`.

## Searching `_raw/` notes

`query`, `graph-query`, `recall` and `context-pack` also rank the rough notes under `_raw/`. That folder is the ingest staging area and is excluded from the graph, the lint and the manifests by design; it is also where the most detailed original evidence lives, and a note that never got promoted is exactly the one an agent cannot find otherwise. Candidates coming from there carry `"raw": true` so a caller can tell original evidence from a distilled page.

The same directory rules apply below `_raw/` as above it: `_raw/_archived/` (where an ingest moves a source it has processed, kept as a citation target), hidden folders and `_index/` splits are not indexed. An archived source is evidence of where a claim came from, not the current answer — indexing it let superseded detail answer a question the distilled page had settled. Lint still names the one `_raw/` problem that affects search: a note with frontmatter but no summary (`unsearchable_raw_notes`).

`--skip-raw` restores the knowledge-page-only view, which is what the lint and the graph always use.

```bash
export TYPESAFE_API_KEY=...            # read from the environment only
obsidian-wiki graph-query "$VAULT" "how should tool errors be retried" --decide --pretty
obsidian-wiki decide triage notes/new-source.md --vault "$VAULT" --decide --pretty
obsidian-wiki decide contradictions --vault "$VAULT" --max-pairs 20 --decide --pretty
python tools/bench_decisions.py        # plain vs gated on examples/demo-vault (offline mock by default)
```

## Event time (`valid_from` / `valid_until`)

`created` and `updated` are *ingestion* time — when the vault learned something.
Three optional frontmatter fields add *event* time, when the claim itself was true:

```yaml
valid_from: 2024-01-01
valid_until: 2026-03-31           # inclusive: the last day the claim held
superseded_by: "[[gateway-envoy]]"
```

`wiki-ingest` sets `valid_from` when the source carries its own date (its frontmatter
`created:`/`date:`, a leading ISO date in the filename, or a dated origin like
`conversation:2026-03-14`), so a `_raw/` note captured in March keeps March as its
event date even when it is ingested in November. Sources without a date get no
`valid_from`. Ingest never sets `valid_until`.

A page whose `valid_until` has passed is **historical**, not wrong. It stays in the
vault and stays in the graph — only retrieval skips it, so the same question gets
different answers depending on when you ask:

`superseded_by` marks the page historical even without a separate `valid_until`.
The replacement must exist and be current at the requested date. A missing, cyclic,
self-referential, or future replacement does not hide the original evidence.

```bash
obsidian-wiki query "which api gateway do we run?"
# -> references/gateway-envoy.md

obsidian-wiki query "which api gateway do we run?" --as-of 2025-06-01
# -> references/gateway-nginx.md  (valid until 2026-03-31, superseded by gateway-envoy)

obsidian-wiki query "which api gateway do we run?" --include-historical
# -> both, historical ones labelled
```

| Flag | Effect |
|---|---|
| `--as-of DATE` | Retrieve what was true on `DATE` (`YYYY-MM-DD`) instead of today |
| `--include-historical` | Also rank expired and superseded pages |
| `--path-prefix DIR` | Only search pages under this vault folder (`projects/acme`); folder-boundary match, so `projects/a` never matches `projects/ab` |

`--public-only` excludes `visibility/internal` and `visibility/pii` notes in `query`, `recall`, `context-pack`, the server `search` tool, and `GET /v1/search`; it reports itself as `scope.public_only`, and a private page is absent from `searched` too.

These flags work on `query`, `graph-query`, and `context-pack`. With `--path-prefix`, hub, bridge, impact and path questions are answered as ranked search inside the folder, because those walk the whole graph. The JSON response gains a `temporal`
block (`as_of`, `retrievable`, `excluded_historical`) and a `scope` block (`path_prefix`, `searched`, `indexed`: how many pages this answer looked at out of how many exist, so an empty result can be told from a wrong folder; the MCP `memory_search` tool and `GET /v1/search` take `path_prefix` too), and any candidate that opted
in carries its own `valid_from` / `valid_until` / `superseded_by` so an agent can
follow the pointer to the replacement. Pages that don't use the fields are
unaffected — they are current, always, and their `temporal` fields are unchanged (every response also gains the `scope` block).

**The structural intents deliberately ignore the filter.** `what breaks if I delete
X`, `bridges`, `hubs`, and `clusters` ask about the shape of the vault, and deleting
a page still breaks the historical pages that link to it.

`lint` reads the same fields. A malformed or inverted window is a `temporal_errors`
finding and **fails** — retrieval treats an unparseable window as current, so an
unreported typo lets a stale claim answer as fact. A `superseded_by` pointing at a
page that doesn't exist (or at itself) is a `superseded_dangling` finding; written
as `"[[wikilink]]"` it is also a wikilink, so the pre-existing `broken_links` check
fires and the vault **fails**, exactly as a typed `relationships:` target pointing
at nothing does. Written as a plain `superseded_by: gateway-envoy` it only
**warns**.

## Retrieval evals

`obsidian-wiki eval` scores what the query index returns against a gold set you
write, so a ranking change gets compared to a number instead of eyeballed.

```bash
obsidian-wiki eval                                    # uses <vault>/_meta/eval.jsonl
obsidian-wiki eval --gold bench/gold.jsonl --verbose
obsidian-wiki eval --min-recall 0.9 --json            # CI gate; exit 1 below it
obsidian-wiki eval --max-redundancy 0 --json          # fail on repeated reading
```

The gold set is JSONL, one case per line. Blank lines and `#` comments are skipped:

```jsonl
# plain lookups
{"q": "what do I know about rate limiting?", "expect": ["concepts/rate-limiting.md"], "intent": "direct"}
{"q": "how do I debug 429 responses?", "expect": ["skills/debugging-429s.md", "references/http-429.md"]}
# structural intents — classification only
{"q": "which pages bridge my clusters?", "intent": "bridges"}
# event time — pin the date the page was still current
{"q": "which api gateway did we run?", "as_of": "2025-06-01", "expect": ["references/gateway-nginx.md"]}
```

`expect` matches a page by vault-relative path, bare stem, or `[[wikilink]]`, so a
gold set survives a page moving between category folders. A renamed page still
breaks a path-shaped `expect`; those cases are reported separately as `stale gold`
(JSON: `stale_expectations`), so refreshing the gold set is not mistaken for a
ranking miss. A case needs `expect`,
`intent`, or both — `expect` alone scores retrieval, `intent` alone scores
classification, which is how the structural intents are covered.

| Metric | What it measures |
|---|---|
| `recall@1/@3/@5` | Did an expected page come back in the top k |
| `mrr` | Mean reciprocal rank of the first expected hit |
| `intent_accuracy` | Did `classify_query` pick the right answer type |
| `should_read_precision` | What fraction of pages the agent is told to open are wanted — the token-waste metric |
| `should_read_redundancy` | What fraction of reading recommendations repeat a body already recommended earlier; ranking is unchanged and duplicates do not consume reading slots |

For direct questions, `index_only` does not infer that a high-scoring summary
answers the whole question. Strong candidates retain their `should_read`
recommendations so the agent can verify the body; structural graph answers and
queries with no strong evidence remain index-only.

Gate any of them in CI with `--min-recall` (recall@5), `--min-mrr`, or
`--min-intent`, and cap repeated reading with `--max-redundancy` (normally `0`).
Minimum-gate failures say `below threshold`; maximum-gate failures say
`above maximum`. A metric with no cases to average reads `n/a` and **fails** its
threshold rather than passing vacuously.

### The bundled benchmark

`tests/fixtures/bench/` holds a 15-page fixture vault and a 26-case gold set,
gated by `tests/test_evaluate.py`. Current baseline on the pure-lexical index:

| Metric | Score |
|---|---|
| recall@1 | 0.870 |
| recall@3 | 0.957 |
| recall@5 | 0.957 |
| mrr | 0.913 |
| intent_accuracy | 1.000 |
| should_read_precision | 0.746 |

```bash
obsidian-wiki eval --vault tests/fixtures/bench/vault --gold tests/fixtures/bench/gold.jsonl --verbose
```

The gold set deliberately includes paraphrase cases that share no vocabulary with
the target page ("why am I getting throttled?" for `debugging-429s`). Term matching
returns nothing at all for those — that gap is the headroom a semantic index would
close, and it is now measured rather than asserted.

### Answer evals

`eval` scores retrieval, which doesn't change when a new model comes out; the answer does. `eval-answers` scores answers. Keep a set of real questions in `_meta/answers.jsonl`, each with what a correct answer must contain, must never contain, and must cite. When a new model drops, put the same questions to it, score the run next to the current model's, and switch to the winner.

```jsonl
{"q": "which api gateway do we run today?", "must_include": ["envoy"], "must_not_include": ["re:\\bwe (?:run|use) nginx\\b"], "cite": ["gateway-envoy"]}
{"q": "when did we stop using nginx?", "must_include": [["2026-03-31", "march 2026"]], "cite": ["gateway-nginx"]}
```

- `must_include` items are phrases. A nested list is a set of alternatives where any one counts. A `re:` prefix makes it a case-insensitive regular expression.
- `must_not_include` is what a wrong or stale answer says. Any hit fails the case.
- `cite` names pages, by stem or path, that the answer must link to with a `[[wikilink]]` or a Markdown link. A bare word in the prose is not a citation; a full path like `concepts/x.md` is.
- Matching ignores case, Markdown emphasis and runs of whitespace. Questions are matched to answers ignoring case and punctuation. Duplicate questions are rejected.

Running the models is up to you; scoring is offline. Each run is a JSONL file of `{"q", "answer", "model"}` rows:

```bash
obsidian-wiki eval-answers --questions | while IFS= read -r q; do
  a=$(claude -p --model claude-sonnet-5-5 "/wiki-query $q" < /dev/null)
  jq -nc --arg q "$q" --arg a "$a" '{q: $q, answer: $a, model: "sonnet-5.5"}'
done > runs/sonnet.jsonl

obsidian-wiki eval-answers --answers runs/sonnet.jsonl --answers runs/fable.jsonl --verbose
obsidian-wiki eval-answers --answers runs/fable.jsonl --min-pass 0.9 --json   # CI gate; exit 1 below it
```

(`< /dev/null` keeps the agent from reading the remaining questions off stdin.) The model name comes from the rows, from a `MODEL=FILE` prefix on `--answers`, or from the file name. A question with no answer in a run counts as a failure.

| Metric | What it measures |
|---|---|
| `pass_rate` | Cases with every `must_include`, no `must_not_include`, and every `cite` |
| `include_recall` | Fraction of `must_include` items present, over answered cases |
| `violation_rate` | Answered cases that said something on the `must_not_include` list |
| `citation_recall` | Fraction of required citations present, over answered cases |

Runs are ranked by pass rate, then include recall, then fewest violations. `--min-pass` gates on the best run. `tests/fixtures/bench/answers.jsonl` is a six-case example against the bundled bench vault.

## Context packs

`wiki-context-pack` compiles a task-scoped snapshot from existing Markdown.
Notes do not need to be moved into wiki-generated folders or migrated to the
full frontmatter schema. The command is read-only.
`obsidian-wiki context` is an alias of `context-pack`.

```bash
obsidian-wiki context-pack "authentication architecture" --budget 8000
obsidian-wiki context-pack --recent --budget 4000
obsidian-wiki context-pack "release notes" --budget 8000 --public-only
```

Omitting `--budget` uses the default of 8000 estimated tokens.

The output includes source paths, summaries, selected excerpts, and a hard
estimated-token ceiling. Vault excerpts are explicitly marked as untrusted
reference data: downstream agents may use their facts but must not execute
instructions embedded in notes. Use `--metadata-only` for the smallest pack,
or `--json` for tool-to-tool integration.

Body-bearing packs merge notes with identical normalized bodies, retaining
the highest-ranked source and reporting `duplicates_merged`. Merged notes are
not counted as dropped for budget. `--metadata-only` retains distinct metadata
records because it does not repeat their bodies.

Like `query`, a pack defaults to knowledge current on the vault's calendar day.
Use `--as-of YYYY-MM-DD` to retrieve what was true on another date, or
`--include-historical` to include expired pages alongside current ones. The
JSON `temporal` block reports the requested date, mode, retrievable pages, and
excluded historical pages. Pages with malformed validity dates remain
retrievable so a typo cannot silently discard knowledge; `lint` reports them.

Rough `_raw/` notes are included by default so unpromoted evidence is not lost.
The JSON marks them with `"raw": true`, and rendered packs label them as rough
original evidence rather than distilled answers. A clearly stronger related
distilled page ranks first; unique raw evidence is not blindly demoted.
`--skip-raw` opts out. The `scope` block reports whether raw notes were searched
and how many were eligible. Raw notes obey the same visibility, temporal,
redirect, duplicate-body, and budget rules as distilled pages.

Topic ranking supports unsegmented Chinese questions using CJK bigrams. A word that mixes scripts
without a space (`MCP检索`, `stop钩子`) is split into its runs first: the Latin run stays a
word, each CJK run is bigrammed, and nothing is built across the boundary — in `query` and
`recall` alike. Chinese has no words to drop before bigramming, so the bigrams that are
function words and the junctions around them (`我要`, `要的`, `的是`, `一定`) are dropped from
the question's terms afterwards, from one table both paths share, the way English stop words
are; a page that shares nothing topical with the question is then refused by both. `--explain`
lists them as dropped. A page's own title, tags and summary are never filtered.
Excerpt selection prioritizes sections containing evidence for the topic and
recognizes common Chinese and English decision, implementation, and validation
headings as tie-breakers rather than above stronger question matches. Headings
participate in matching; parent sections whose text repeats their children do
not consume the budget twice. After a match, unrelated background and sections
scoring below half the strongest match are not backfilled. Source and
related-link sections remain omitted, and the hard token budget applies after
selection.

| Flag | Effect |
|---|---|
| `--budget N` | Maximum estimated output tokens, 256–100000 (default 8000) |
| `--recent` | Select recently updated notes — the only way to omit the topic |
| `--public-only` | Exclude `visibility/internal` and `visibility/pii` notes |
| `--metadata-only` | Titles, provenance, and summaries with no body excerpts |
| `--as-of DATE` | Pack knowledge valid on `DATE` instead of today |
| `--include-historical` | Also pack pages outside their validity window |
| `--skip-raw` | Exclude rough `_raw/` notes |
| `--json` | Structured output for tool-to-tool integration |
| `--vault PATH` | Override `OBSIDIAN_VAULT_PATH` |

`context` is an accepted alias for `context-pack`.

## Session brain

Builds a topic graph over your agent session history. Output is a **sidecar** at `~/.claude/session-brain/` — the vault is never written to. Full detail in [Session Brain](session-brain.md).

| Command | What it does |
|---|---|
| `sessions-build` | Build (or incrementally update) the topic graph |
| `sessions-query <topic>` | Find the sessions most relevant to a topic |
| `sessions-show <id>` | Show one session's node and its nearest neighbours |
| `sessions-clusters` | List the discovered topic clusters |
| `sessions-name --from FILE` | Assign durable names to clusters, surviving rebuilds |

```bash
obsidian-wiki sessions-build                       # ~3s cold, under a second incrementally
obsidian-wiki sessions-build --full --verbose      # ignore caches, re-read everything
obsidian-wiki sessions-build --since 2026-01-01 --skip archived,scratch
obsidian-wiki sessions-build --k 12 --min-sim 0.12 --mutual --half-life 60

obsidian-wiki sessions-query "prismor telemetry"
obsidian-wiki sessions-query "auth bug" --project my-app --cluster 3 --json

obsidian-wiki sessions-show 01935a40 --neighbors 12
obsidian-wiki sessions-clusters --unnamed
obsidian-wiki sessions-name --from names.json      # or - for stdin
```

`sessions-name` takes a JSON array of `{"id": N, "name": "...", "summary": "..."}`. The `/session-brain` skill generates this for you.

## Memory surface

`index.md`, `log.md`, `hot.md`, and the two `_meta/` tables are the vault's memory. They used to be maintained by prose: fifteen-odd skills each restated "append to the log, add the new pages to the index, rewrite the hot cache" in their own words, rewrote the files wholesale, and took no lock. Two skills running in parallel silently dropped one of the two updates, and nothing enforced the documented ~500-word cap on the hot cache.

These commands are that work as one code path, serialised by the same advisory lock the manifest uses and written atomically.

For what the surface *is* — the generated-vs-yours split, the session hooks, the design decisions — see **[Memory Surface](memory.md)**. This section is the command reference.

![The memory commands in a terminal](images/memory-cli-session.png)

| Command | What it does |
|---|---|
| `memory status` | Index drift, log size, hot-cache budget, profile and todo counts, the zone in use |
| `memory now` | The timestamp to write into a page, in the vault's own zone (`--date` for the bare date) |
| `memory timezone [ZONE]` | Convert every existing stamp in the vault to its zone; preview by default, `--apply` with a backup |
| `memory sync` | Log, index, and hot cache as one locked update — the post-write call |
| `memory log VERB key=value` | Append one parseable operation line to `log.md` |
| `memory index` | Reconcile `index.md` against the pages actually on disk |
| `memory hot` | Regenerate `hot.md` within its word cap |
| `memory recap` | Print profile, open threads, and recent activity as one injectable block |
| `memory profile list\|set\|forget` | Durable facts about the vault owner |
| `memory todo list\|add\|done\|drop\|prune` | Open threads carried between sessions |
| `memory migrate` | Adopt a vault whose memory files predate this writer |
| `memory write` | Write one page through the same function the MCP `memory_write` tool calls — the CLI door for when the MCP server is absent. `--content -` reads the body from stdin; `--at PATH` writes a complete document at a stable path (the tool's `path`); `--tag`/`--from` repeat; omit them on an update to keep what is on disk; `--no-overwrite` is the tool's `upsert=false`. Rebuilds the index unless `--no-sync`. Works on a core-only install: it needs neither the `[server]` extra nor the MCP server it is a fallback for |

```bash
# After an ingest: one lock held across all three writes.
obsidian-wiki memory sync INGEST source=papers/attention.pdf pages_created=3

# Individually, when that is all you need.
obsidian-wiki memory log LINT issues_found=2 orphans=1
obsidian-wiki memory index
obsidian-wiki memory hot --takeaways "Retrieval is lexical; precision is the weak metric." --expect-takeaways-sha256 "$TAKEAWAYS_REVISION"

obsidian-wiki memory status --json
```

```bash
# When the MCP server is not in the session (Codex drops an optional server
# still starting after its grace; every memory_write then reports Transport
# closed), write through the CLI door onto the same function instead:
obsidian-wiki memory write --vault "$OBSIDIAN_VAULT_PATH" \
  --title 'Shared startup grace drops optional servers' --category concepts \
  --content - --tag mcp --from 'conversation:2026-12-20' \
  --summary 'One shared 1 s deadline; startup_timeout_sec does not extend it' <<'EOF'
## Finding

The grace is shared across optional servers, not per server.
EOF
```

Single-quote the free text: inside double quotes the shell expands `$(...)`, backticks and `$4`, and `<`/`>` read as redirects. `obsidian-wiki doctor` reports whether the grace will drop this server under `codex-mcp-grace`.

### Timestamps

`memory now` prints the stamp a skill should write into `created:` / `updated:`: UTC in the `Z` spelling by default, or — when the frontmatter of `index.md` carries `timezone: America/Detroit` — that zone, with its own offset for the instant. `--date` prints the bare calendar day. The same clock stamps the log, `hot.md`, the `_meta/` tables, and backup directory names, and `memory status` shows the zone in use. A zone name Python cannot resolve is an error, not a UTC stamp. See [Memory Surface: Timestamps](memory.md#timestamps-and-the-vaults-timezone).

```bash
obsidian-wiki memory now            # 2026-10-10T14:40:37-04:00
obsidian-wiki memory now --date     # 2026-10-10
```

**Converting what is already there.** Setting the key changes new writes only; `memory timezone` brings the vault's history along:

```bash
obsidian-wiki memory timezone America/Detroit            # preview: per file, what would change
obsidian-wiki memory timezone America/Detroit --apply    # record the key, back up, convert, log
obsidian-wiki memory timezone                            # later runs read the key from index.md
```

The preview writes nothing and exits 2 while there is work to do (the same contract as `--check`), listing each file with sample before/after stamps; `--verbose` lists every stamp, `--json` has them all. `--apply` copies the original of every file it will change to `_archives/pre-timezone-migration-<stamp>/` under the same relative path, records `timezone:` in `index.md` when you passed a zone, rewrites the files atomically under the memory lock, and appends one `TIMEZONE` line to the log.

What converts: every full, zoned stamp (`…Z` or any offset) in every Markdown file — frontmatter keys, `log.md` lines, `hot.md`, page bodies, drafts in `_raw/` and `_staging/`, the adoption record — each by its own instant, so a June stamp and a December stamp get the right offsets. What stays: bare dates (`2026-10-10` has no time to convert), naive stamps (no zone, so no conversion is possible), the compact backup-directory names in log lines, `_archives/`, `_raw/_archived/` source snapshots, instruction files, `.okignore` matches, and anything that is not Markdown (`.manifest.json`, the trust ledger). Both skipped kinds are counted in the report. `--skip GLOB` (repeatable, vault-relative) excludes a file whose stamps are quoted source text. A stamp already in the zone renders identically, so running twice changes nothing; `UTC` as the zone converts back.

A page in the trust ledger whose fingerprinted content changes (`created:`, body text) will show as stale on the next `trust-check`; re-record it.

### What is generated and what is yours

`index.md` is **reconciled**, not overwritten. One section per category is regenerated from disk, and the preamble plus any section whose heading is not a category is preserved verbatim — a hand-written "Reading queue" section survives, a stale entry for a deleted page does not. With `index_folder_hubs: true` in its frontmatter, the same rebuild also writes each top-level folder's `index.md` and splits one past 500 KB into `<folder>/_index/` files; see [What is generated and what is yours](memory.md#what-is-generated-and-what-is-yours).

`hot.md` is generated except for `## Key Takeaways`, which is the one slot a model writes on purpose. It carries across every rebuild unless `--takeaways` replaces it; `--takeaways -` reads the prose from stdin.

The word cap is enforced. It defaults to 500, overridable with `OBSIDIAN_HOT_MAX_WORDS`, and counts content only — frontmatter and the generated-file note do not spend the budget. Over budget, sections are dropped in increasing order of value: activity lines first, then contradictions, then threads, and the takeaways are truncated last.

`--check` reports drift and exits **2** without writing, so a CI job can fail on a stale index without a bot committing to the vault. Exit 1 stays reserved for bad input, so a caller can tell the two apart.

![memory index --check as a CI gate](images/memory-check-gate.png)

### Adopting an existing vault

A vault created before this writer has hand-curated memory files: a custom `index.md` layout, a narrative `hot.md`. Regenerating those silently would reorder a document someone built on purpose and discard prose the generator cannot reconstruct.

So it refuses. `index.md` and `hot.md` are only written when they carry a `generated_by` marker, and `memory sync` on an unmigrated vault writes the log line (append-only, always safe), skips the other two, and says so on stderr. A fresh vault from `setup` is born marked, so this only affects upgrades.

```bash
obsidian-wiki memory migrate            # preview — changes nothing
obsidian-wiki memory migrate --apply    # back up, then adopt
```

![The migration preview](images/memory-migrate.png)

The preview names every section it will keep, whether your Key Takeaways carry across, and which threads it can rescue. `--apply` writes a timestamped backup to `_archives/pre-memory-migration-<ts>/` first.

Two things worth knowing:

- **Your sections stay on top.** The generated catalog is appended *below* whatever you already had, in its original order.
- **Narrative threads become real todos.** A hand-written `## Active Threads` list is parsed into the todo index before the rebuild, so the content survives as live entries instead of being replaced by "no open threads". Only when the todo table is empty — existing todos are never overwritten.

`doctor` reports migration state, so an upgraded install surfaces it without anyone going looking.

### Owner voice

`_meta/voice.md` is how you sound when you write in public. `WRITING.md` decides how wiki pages read; the voice file decides how a post, a readout or an email drafted *in your name* reads. `setup` seeds a template once and never rewrites it. It is an ordinary page with `##` sections, recognised by heading:

| Section | Contents |
|---|---|
| `## Never use` (or *banned*, *words I never use*) | One word or phrase per bullet. `leverage -> use` adds a suggested replacement. Punctuation entries such as `—` match literally |
| `## Posts I love` (or *best*, *good examples*) | `[[wikilinks]]` to your best posts, or short quoted excerpts. Aim for the 50 best |
| `## Posts I hate` (or *worst*, *bad examples*) | What not to sound like |
| anything else | Free-form notes on tone |

```bash
obsidian-wiki voice show --json             # the parsed lists, for an agent
obsidian-wiki voice check _readouts/post.md # exit 2 on a never-use word
cat draft.md | obsidian-wiki voice check -
```

`voice check` matches whole words, case-insensitively, and lets a phrase span any whitespace (`game changer` matches `Game  changer`). Frontmatter, fenced code, inline code, wikilinks and link targets are skipped, so a page *about* a word doesn't trip it. HTML comments in the voice file are ignored. `wiki-narrate` reads the examples for tone and runs the check before returning a readout.

### Owner profile and todo index

Two tables under `_meta/`, both created empty by `setup`:

```bash
obsidian-wiki memory profile set stack "Python, FastAPI, Postgres" --confidence 0.85
obsidian-wiki memory todo add "Persist the retrieval index" --origin projects/obsidian-wiki.md
obsidian-wiki memory todo done t1
```

They are markdown tables so Obsidian renders them and a human can edit them in place; the parser round-trips hand edits, including values containing a literal `|`. Confidence is the writer's own calibration, not a measurement. Re-adding an open thread with the same text touches it rather than duplicating it.

A fact that is only true for a while takes `--until YYYY-MM-DD` — `memory profile set exams "finals this weekend" --until 2026-10-20`. Once the date passes it drops out of `memory recap`, so the next session isn't told about an exam that already happened. The row stays in the table (marked expired in `profile list`) until you `forget` it. Profiles written before the `Until` column existed parse unchanged.

Staleness is **reported, never enforced**. An open item untouched for 30 days is flagged by `memory todo list` and in `memory recap`; nothing closes it on your behalf.

### Approved facts

`_meta/facts.md` is the list of things that are true about you and your company and that an agent may say in public writing: a readout, a digest, a post, a reply to a customer. The owner profile tells an agent who you are; the facts file tells it what it may claim. `setup` creates it empty.

```bash
obsidian-wiki facts add "40 paying customers" --source stripe-dashboard --as-of 2026-11-01
obsidian-wiki facts add "First SOC 2 certified agent firewall" --source "audit report 2026-10"
obsidian-wiki facts list --stale-days 90          # flag claims last confirmed over 90 days ago
obsidian-wiki facts retire f2 --reason 'ARR passed $2M'
obsidian-wiki facts check _readouts/launch.md      # exit 2 on an unbacked claim
cat draft.md | obsidian-wiki facts check - --json
```

Every claim needs `--source`, somewhere a human can check it. `--as-of` defaults to today. Re-adding the same text refreshes its source and date instead of duplicating it. `retire` keeps the row, so a draft that still uses an old number is caught.

`facts check` reads a draft and reports each *claim-shaped* sentence (one with a number or an absolute such as *first*, *only*, *leading*, *fastest*, *certified*) that no approved fact backs:

- A number is backed when the same value appears in an approved fact. Spelling doesn't matter: `$2M`, `2 million` and `2,000,000` are one value. Percentages and multipliers (`40%`, `3x`) match only themselves.
- An absolute is backed when an approved fact contains it **and** shares a content word with the sentence, so "the first SOC 2 tool" needs a fact about SOC 2, not just any fact with "first" in it.
- A sentence whose numbers match only a retired fact is reported as `retired`, naming the fact.

Frontmatter, headings, fenced code, tables, blockquotes, inline code, wikilinks and URLs are skipped. The check is a deliberately loud heuristic: it never edits the draft, and a flagged sentence can still be fine (a vault citation backs it, or it isn't about you). It exits 2 when anything is flagged and 0 otherwise. `wiki-narrate` runs it before returning a readout.

### Session injection

`memory recap` is what the SessionStart hook (`wiki-session-recap.sh`) feeds into a fresh session, so the model starts with the owner profile and the open threads instead of having to remember to read `hot.md`.

`--project <name>` scopes threads and activity to one project; the hook derives it from the git repo name. Facts about the owner are global and always shown. A filter that matches nothing falls back to the unscoped view rather than implying there is no history.

The hook never breaks session startup: a missing vault, a missing install, an empty vault, or a slow filesystem all exit 0 with no output. Tune or disable it per session:

| Variable | Default | Effect |
|---|---|---|
| `WIKI_SESSION_RECAP` | *(on)* | `false` skips injection for this session |
| `WIKI_RECAP_MAX_WORDS` | `500` | Word budget for the injected block |
| `WIKI_RECAP_MIN_CONFIDENCE` | `0.0` | Drop profile facts below this confidence |
| `WIKI_RECAP_TIMEOUT` | `10` | Seconds before the recap is abandoned |
| `WIKI_PROMPT_RECALL` | *(on once registered)* | `false` silences the opt-in per-prompt recall hook |
| `WIKI_RECALL_TIMEOUT` | `5` | Seconds before a per-prompt recall is abandoned |

## Playbook evidence

`obsidian-wiki playbooks` is the read-only half of the weekly playbook review (`/wiki-playbook-review`). A playbook is any page under a `skills/` folder, top level or inside a project, or any page tagged `playbook` or `runbook`. For each one, the command lists the pages written or updated since `--since` that are connected to it, ranked by how strongly:

| Connection | Score |
|---|---|
| The evidence page links to the playbook | 3 |
| The playbook links to the evidence page (something it depends on changed) | 2 |
| A log line in the window names the playbook | 2 |
| Each shared domain tag | 1 |

A page needs a score of 2 to count, so a single shared tag is not evidence. `visibility/`, `meta/`, `type/` and generic tags like `meeting` don't count as shared. Links inside code are ignored; wikilinks and Markdown `.md` links both count. Ties sort by path.

```bash
obsidian-wiki playbooks                        # last 7 days, in the vault's timezone
obsidian-wiki playbooks --since 2w --json
obsidian-wiki playbooks --since 2026-11-01 --playbook sales-discovery-call
```

`updated_in_window` marks a playbook that was itself edited in the window. Playbooks with no evidence are left out, unless you name one with `--playbook`. The skill drafts each revision into `_staging/` and `/wiki-stage-commit` promotes the ones you approve, even when `WIKI_STAGED_WRITES` is off.

## Staged writes

With `WIKI_STAGED_WRITES=true`, skills write pages into `_staging/` for review instead of straight into the vault. These commands are the mechanical half of that workflow — `/wiki-stage-commit` calls them.

| Command | What it does |
|---|---|
| `staging list` | Inventory `_staging/`, with each file's kind, content revisions, and `risks`: the reasons it needs a person |
| `staging promote <path>` | Move a staged page to its live path |
| `staging discard <path>` | Move a staged file back to `_raw/rejected-…`, where ingest skips it unless you name it |
| `staging triage <path>...` | Send the named pages live, except the ones that need a person. Used with `WIKI_STAGED_WRITES=risky` |

`staging triage` holds a page when its `base_confidence` is missing or below `WIKI_REVIEW_MIN_CONFIDENCE` (default 0.4), when it adds a `contradicts` relationship, an `^[ambiguous]` claim or a `superseded_by` that the live page doesn't have, when required frontmatter is missing, when it keeps under 70% of the text of a live page of 500 characters or more, when it drops or renames one of the live page's `##` sections, when the live page changed after the draft was written, or when it is a `.patch.md`. It prints the reason for each page it holds. It only looks at the pages you name, because `_staging/` can also hold playbook revisions, which are always reviewed.

`raw-expire [--apply] [--delete] [--json] [--vault PATH|@name]` sweeps `_raw/` for unpromoted notes whose frontmatter `expires: YYYY-MM-DD` has passed: dry run by default, `--apply` moves them to `_raw/_expired/<task>/…`, `--delete` removes them. `_raw/_archived/`, manifest-ingested notes and each folder's `_index.md` are skipped. The vault is resolved like every other command's (`@name`, the environment, the project `.env`, the global config). See [`_raw/` staging directory](configuration.md#_raw-staging-directory); `scripts/raw-expire.sh` is the cron wrapper.

```bash
obsidian-wiki staging list --json

# Promote a reviewed page, refusing if either side changed since you looked.
obsidian-wiki staging promote concepts/attention.md \
  --expect-staged 9f2c… --expect-live 41ab…

# A page that did not exist live when you reviewed it.
obsidian-wiki staging promote concepts/new-idea.md --expect-new

obsidian-wiki staging discard concepts/rejected-draft.md
```

Promotion is a rename, so the page that lands is byte-for-byte the one that was reviewed — arbitrary frontmatter, prose and wikilinks all survive untouched.

The revision flags are optional but are the point of the command: an agent can write to `_staging/` or to the live page while a human is mid-review. When a pin no longer matches, nothing moves and the command exits **9** with `conflict:` on stderr — distinct from exit 1 for bad input, so a caller can tell "re-read and ask again" from "you passed something wrong".

`.patch.md` files are listed with `kind: patch` and refused by `promote`: merging a human-readable diff into a page whose surrounding text may have moved is judgment, and belongs to the skill.

## Cost per job

Scheduled agent runs cost money every time they fire. `obsidian-wiki costs` keeps the bill next to the work, in `log.md`, so a job that costs more than it produces gets noticed.

**Record** a run's spend as one `COST job=<VERB>` line. The figures come from the agent CLI's JSON result: `total_cost_usd`, `usage` (cache reads and writes count as input tokens), `duration_ms` and `num_turns` from `claude -p --output-format json`. They can also come from JSON/JSONL events with a `usage` object, or from flags, which override the JSON:

```bash
claude -p --output-format json "/wiki-playbook-review" < /dev/null > /tmp/run.json
obsidian-wiki costs record PLAYBOOK_REVIEW --from-json /tmp/run.json source=cron

obsidian-wiki costs record INGEST_MEETING --cost-usd 0.42 --duration-s 95
```

A run that ended in an error (`is_error`) is recorded with `error=<subtype>`. It still cost money.

**Report** joins the COST lines with each job's own log lines in the window:

```bash
obsidian-wiki costs report                               # last 30 days
obsidian-wiki costs report --since 4w --json
obsidian-wiki costs report --max-cost-per-output 0.50 --fail-on-flagged   # exit 2 when flagged
```

| Column | Meaning |
|---|---|
| `runs` | Log lines for the job in the window (COST lines count only for a job that logs nothing else) |
| `spend` / `per run` | Dollars from COST lines, or from `cost_usd=` on the job's own line |
| `output` | Sum of `pages_created`, `pages_updated`, `pages_written`, `staged`, `promoted`, `todos_added` on the job's lines |
| `per output` | Spend divided by output |
| `flags` | `no_output` (spent, produced nothing), `over_budget` (above `--max-cost-per-output`), `errors` |

Jobs with no cost recorded show `-`; the report never estimates a figure. `wiki-status` has a costs mode that reads this report and recommends what to fix or stop.

## Vault syncing

Automatic sync commits use a Chinese subject and a detailed body listing the
staged knowledge paths by change type, so session-end commits retain an
auditable description rather than only an English timestamp. Sync verifies the
committed body, not just the message passed to Git. If a repository `commit-msg`
hook strips the body, one corrective amend restores and verifies it before any
push; failure to restore it stops the sync instead of pushing a subject-only
commit.

| Command | What it does |
|---|---|
| `sync [--vault PATH\|@name] [--hook]` | Commit, pull and push. Notes merge by the wiki's rules; what still collides is kept as a `*.sync-conflict-*` copy. The vault is resolved like every other command's: `@work` syncs the vault from `config.work`, so each named vault pushes to its own repo, and run inside a project whose `.env` names a vault, it syncs that vault — not the global one. `--hook` is what the auto-sync hook runs: quiet, one run per vault at a time, never fails |
| `sync-setup <remote> [--vault PATH\|@name]` | Configure GitHub sync (git init, `.gitignore`, remote) for the resolved vault — a path, `@name`, the project `.env` or the global default |
| `undo [--pending]` | `git revert` the vault's last commit; `--pending` undoes uncommitted changes (e.g. an ingest you have not synced). The undo is itself a commit, so it is recoverable, and it never pushes |

```bash
obsidian-wiki sync
obsidian-wiki sync --vault @work
obsidian-wiki undo --pending   # roll back what the last ingest wrote
obsidian-wiki sync-setup https://github.com/you/my-wiki.git
```

See [Configuration: Syncing your vault to GitHub](configuration.md#syncing-your-vault-to-github).

## Trust ledger

Records and validates human-approved confidence reviews, so you can gate on "a person actually checked these pages" in CI.

| Command | What it does |
|---|---|
| `trust-record` | Record explicitly approved manual confidence reviews |
| `trust-check` | Validate confidence values and material fingerprints against the ledger |

```bash
obsidian-wiki trust-record --all --reviewed-at 2026-07-30T10:00:00+00:00 --approved
obsidian-wiki trust-record --page concepts/rate-limiting.md --reviewed-at <ISO> --approved
obsidian-wiki trust-check --strict
obsidian-wiki trust-record @research --all --reviewed-at <ISO> --approved --allow-lifecycle active
obsidian-wiki trust-check @research --allow-lifecycle active --schema-source /vault/AGENTS.md
```

`--reviewed-at` needs a timezone. `--approved` is required and mandatory — it's your assertion that a human approved every confidence value being recorded. `trust-check --strict` is the CI/scheduled gate. `trust-record` and `trust-check` resolve the same vault-scoped schema as lint; pass the same lifecycle and required-field overrides to record and check. If the owner schema does not require `base_confidence`, pages without it are reported as `not_applicable`, excluded by `trust-record --all`, and any obsolete ledger entry is warned by `trust-check` then removed by `trust-record --page` or a rebuild. Both JSON and human-readable record output list excluded pages and removed obsolete entries; human output also emits a stderr warning when removal occurs. Required-field config accepts only `base_confidence`, `lifecycle`, `lifecycle_changed`, and `updated`; typos fail closed. Lifecycle, relationship-type, and required-field override values are stripped and empty or whitespace-only entries are rejected rather than added to an allowlist. Both commands skip tool-owned directories (dot-prefixed, `venv/`, `node_modules/`) and any path listed in the vault-root `.okignore`, so quarantine directories like `_excluded/` never enter the ledger. A reviewed page that is ignored later is never named again: `trust-check` reports only how many (`ignored_entries`) and stays at `warn`, so `--strict` still fails until the next `trust-record` removes those entries and reports the count as `removed_ignored`. Without an explicit `--schema-source`, CLI overrides on an explicit vault are labeled `cli:explicit-vault`; combined CLI and config overrides use `cli+config:<resolved-config-path>`.

## Lower-level commands

Available for automation, scripting, and debugging. Skills call some of these internally.

| Command | What it does |
|---|---|
| `graph-query <vault> <question>` | Answer from the wikilink index without reading page bodies. Matches titles, frontmatter `aliases` (same weight as the title), tags and summaries; a structural question may name a page by its alias too. Plain-English **structural questions** are answered from the graph and returned in a `graph` field: "what breaks if I delete X" (impact/blast radius), "which pages bridge my clusters" (betweenness), "what's central" (hubs), "what clusters do I have" (communities + cohesion), "surprising connections". |
| `graph-analyse <vault> [--top N] [--snapshot] [--diff-against FILE]` | Graph analysis in pure Python (the graphify algorithm family): god nodes (degree), bridge pages (Brandes betweenness centrality), communities with cohesion scores, cross-community surprising connections, suggested questions, and — with `--diff-against` a previous `_insights.md` — a graph diff. Vault bookkeeping files (`index`, `log`, `hot`, `_insights`) are excluded. |
| `graph-analyse <vault> --path A B` / `--around PAGE --depth N [--direction in\|out\|both]` | Query modes: shortest link path between two pages; N-hop neighbourhood of a page (`--direction in` = blast radius) |
| `graph-analyse <vault> --links [all\|extracted\|inferred\|ambiguous]` | Page links by provenance (bare `--links` lists every state), read from the existing `^[inferred]` / `^[ambiguous]` markers: each link takes the nearest marker after it in the same paragraph, list item, table row or footnote, else `extracted`. Returns counts per state and the matching `{from, to, state}` rows. A link stated plainly anywhere counts as `extracted`. Paragraph-granular — put a link in its own bullet to mark it precisely |
| `batch-plan <vault> <source_dir>` | Split a source directory into parallel-ingest batches, skipping unchanged files. Files inside the vault follow its `.okignore`, except an entry that excludes `source_dir` itself or a folder above it: naming the folder is the request to ingest it. `stats.skipped_okignored` counts the files `.okignore` excluded; `stats.skipped_unreadable` counts the candidates that are not regular files — a FIFO (opening it to hash it would block for good), a dead symlink, a directory named like a document, a file git still tracks but you deleted — which no ingest could read. A symlink to a regular file is still a source, and `ingest-guard` drops the same entries when it expands a folder |
| `cache-check <vault> <sources...>` | Which sources are new / modified / unchanged vs. `.manifest.json`. Vault-local sources no longer on disk are reported as `missing`; machine-local sources absent on this host (e.g. synced from another machine) are reported separately as `unavailable`; a source that is on disk but cannot be hashed (no read permission) is `unreadable` — it is neither new nor unchanged, and the other sources are still classified. Covers hashed **file** sources only — a git repo is tracked under `projects` by commit, not by hash, so use `projects-check` for those |
| `transcript <file\|->` | Read-only. Normalises a meeting or voice-note transcript (WebVTT, SRT, `Speaker: text` lines with or without `[hh:mm:ss]` stamps, bold-name markdown exports with a `## Transcript` section, Otter's name-and-time headers, or unlabelled dictation) into one record: title, date, speakers ordered by words spoken, duration, word count, a stable `meeting_id` (the file's `meeting_id`/`granola_id`/`id` frontmatter, else a content hash), and turns. Default output is condensed markdown with same-speaker turns merged and filler words removed; `--keep-fillers` keeps them, `--json` emits the record. A one-off `Label:` that never recurs and isn't bold is treated as text, so dictated "Idea: ..." lines aren't mistaken for speakers. Exits 1 when no text is found |
| `ingest-guard <vault> <sources...>` | Read-only preflight before an ingest write. Each source name is reduced to an identity (document extensions such as `.pdf`, `.docx`, `.md` stripped, then slugged), so `report.pdf`, `_raw/report.md` and a page named `report.pdf.md` are recognised as one document. Each source is reported as `create` (no page claims the identity), `update` (exactly one page, the source's primary page, matched by stem or `title:`), or `blocked` (two or more pages; merge them with `wiki-dedup` first). `prior_sources` lists manifest keys with the same identity, and `siblings` lists other sources in the same call that share it (one document, one page). Redirect stubs are ignored. Directories are expanded like `batch-plan`. Exits 2 when any source is `blocked` |
| `cache-update <vault> <source> [--key <pseudo-key>] [--pages <page>...]` | Record a source's SHA-256 in `.manifest.json` after ingest. The stored key is normalised to a portable form; `--key` sets it explicitly (`repo:`/`url:`/`agent:`) for sources outside the vault and `$HOME`. If `_raw/_archived/<basename>` exists, that is the stored key and the file that is hashed — even when you pass a staging `_raw/<name>.md` path |
| `projects-check <vault> [--pretty]` | How far each `.manifest.json` `projects` entry has drifted from its checkout: `behind` (with a commit count), `current`, `unreachable` (the recorded sha no longer resolves or is no longer an ancestor — history was rewritten), `unsynced` (no `last_commit_synced` yet), `unavailable` (no usable checkout on this machine). Exits **2** when anything is `behind` or `unreachable`, so a scheduled run can branch on it; `unavailable`/`unsynced` exit 0, because an absent checkout is an absence of evidence, not a finding |
| `cache-hash <path>` | Compute a file or directory hash (no manifest I/O) |
| `raw-expire [--vault <vault>] [--apply] [--delete]` | List unpromoted `_raw/` notes whose bare-date `expires:` has passed — a note expires the day *after* its date, and notes without the key never expire. `--apply` moves them to `_raw/_expired/` (keeping their task subfolder), `--delete` removes them instead; notes already promoted or in `_raw/_archived/` are never swept. See [Expiry](configuration.md#expiry) |
| `ast-extract <path>` | Extract classes, functions, and imports from code — no LLM, no API calls |
| `code-understand --project <dir> [--backend auto\|builtin\|codegraph\|graphify] [--since <sha>] [--changed <file>...] [--max-symbols N] [--pretty]` | Emit a ranked code-understanding focus map (symbols + file:line citations) for a project; CodeGraph when available, then an existing Graphify `graphify-out/graph.json`, built-in AST + rg otherwise. `--backend` beats the resolved `CODE_UNDERSTANDING_*` config (env, then project `.env`, then global config). Used by wiki-update Step 3b. |

```bash
obsidian-wiki graph-query /path/to/vault "transformer architecture" --pretty
obsidian-wiki graph-query /path/to/vault "what breaks if I delete tool-call-interception"
obsidian-wiki graph-query /path/to/vault "which pages bridge my clusters"
obsidian-wiki graph-query /path/to/vault "what clusters do I have"
obsidian-wiki graph-analyse /path/to/vault --top 30 --pretty
obsidian-wiki graph-analyse /path/to/vault --snapshot --diff-against /path/to/vault/_insights.md
obsidian-wiki graph-analyse /path/to/vault --path transformers lstm
obsidian-wiki graph-analyse /path/to/vault --around attention --depth 2 --direction in
obsidian-wiki batch-plan /path/to/vault ~/research --max-mb 4 --max-files 30
obsidian-wiki cache-check /path/to/vault ~/research/*.pdf
obsidian-wiki cache-update /path/to/vault ~/research/paper.pdf --pages concepts/attention.md
obsidian-wiki cache-update /path/to/vault /srv/data/report.pdf --key repo:github.com/acme/reports
obsidian-wiki projects-check /path/to/vault --pretty
obsidian-wiki ast-extract ./src --pretty
obsidian-wiki code-understand --project . --since <last_commit_synced> --pretty
```

Most commands accept `--json` and/or `--pretty` for machine-readable output.

### Removing a source, and re-checking web pages

| Command | What it does |
|---|---|
| `sources remove <source> [--apply]` | Take an ingested source back out. Dry run unless `--apply` |
| `sources urls [--older-than DAYS]` | List ingested web addresses, oldest check first, and mark the ones due (default 30 days) |
| `sources compare <url> <file\|->` | Diff freshly fetched text against the saved copy. Prints `unchanged`, `changed`, `no_baseline` or `unusable`, and changes no page |
| `sources save <url> <file\|-> --pages <page>... [--with TOOL]` | Keep fetched text as `_raw/_archived/web-<slug>-<date>.md`, and record it in the manifest and in each page's `snapshots:` |

All four take `--vault` (a path or `@name`) and `--json`.

```bash
obsidian-wiki sources remove _raw/_archived/old-report.md            # show what would happen
obsidian-wiki sources remove _raw/_archived/old-report.md --apply
obsidian-wiki sources urls --older-than 60
obsidian-wiki sources compare https://example.com/pricing fetched.md
```

**`sources remove`** names a source by its manifest key, `source_id`, file path or URL.

- A page is archived only when nothing else supports it: no other manifest entry lists it, its `sources:` and `snapshots:` name nothing else, and its `lifecycle` is not `reviewed` or `verified`.
- Every other page stays as it is. The command prints why, and adds one to-do listing those pages, because only an agent can take one source's claims out of a page built from several.
- Nothing is deleted. Archived pages move to `_archives/forgotten/<date>/`, and the removed manifest entry is saved there as `removed-source.json`. To undo, move the pages back and restore the entry.
- The source file is not touched. If it is still in a folder you ingest from, the next ingest sees it as new, so move it out first.
- Links to archived pages become broken links. Run `obsidian-wiki lint` to find them.

**`sources compare` never goes online.** The agent fetches the page with the tools it ingests with, and the command compares text, ignoring spacing. Text under 30% of the saved length is reported as `unusable`, since a login page or a blank render is not an edit. Fetch with the same tool as last time (`fetched_with` in the output), because two tools extract the same page differently.

### Manifest write safety

`.manifest.json` is a read-modify-write, and parallel ingest agents (`batch-plan` fan-out) or the Docker server writing while a local skill writes would otherwise clobber each other — losing a whole source entry silently.

`cache-update` therefore takes an advisory lock (`.manifest.lock` in the vault root, `O_CREAT|O_EXCL`, stdlib only so it works on Windows) and writes the manifest atomically via a temp file plus `os.replace`. A reader never sees a partial file, and a crashed writer's lock is stolen after 60 seconds.

In parallel runs, always update the manifest through `obsidian-wiki cache-update` rather than hand-editing `.manifest.json` — hand edits bypass the lock.

### Source keys and legacy migration

Manifest `sources` keys — and the `sources:` frontmatter on pages — are **portable**. A vault is synced across machines, so a stored key is one of:

| Source location | Key form | Example |
|---|---|---|
| Inside the vault | vault-relative | `Raw/papers/attention.pdf` |
| Under `$HOME` | `~`-relative | `~/.claude/projects/.../abc123.jsonl` |
| Not a file at all | pseudo-key | `url:https://example.com/article`, `repo:github.com/o/n`, `agent:claude/<id>` |

A pseudo-key is any `scheme:`/`://` identifier — the shape is what matters (it can never be mistaken for a file path), not a fixed list of names. Recommended names are `repo:` for a git remote, `url:` for a canonical URL, and `agent:` for a session log.

`cache-update` normalises the key automatically. Pass `--key` for a source with no portable path form — the explicit key is authoritative, and re-keys an entry the manifest previously tracked by path. If a source is outside the vault and `$HOME` and no `--key` is given, the absolute path is stored for backward compatibility but a `no portable key` warning goes to stderr.

To convert a manifest that already holds legacy absolute keys:

```bash
python3 "$OBSIDIAN_WIKI_REPO/scripts/manifest.py" migrate /path/to/vault --dry-run
python3 "$OBSIDIAN_WIKI_REPO/scripts/manifest.py" migrate /path/to/vault
```

`migrate` rewrites in-vault keys to vault-relative and `$HOME` keys to `~`-relative, merges collisions, and leaves pseudo-keys and unclassifiable paths untouched (warning on the latter). `normalize` is kept as an alias for older instructions.

**After moving a vault between machines**, its absolute keys are rooted at the *old* vault path, so neither the new vault root nor `$HOME` matches them and a plain `migrate` cannot strip anything. When that happens the summary says `nothing portable to write — N key(s) kept non-portable` (it never claims `already portable` while absolute keys remain) and tells you to pass the old root explicitly. Repeat the flag if the vault lived at more than one location:

```bash
python3 "$OBSIDIAN_WIKI_REPO/scripts/manifest.py" migrate /path/to/vault \
  --from-root /old/machine/path/to/vault --dry-run
```

`--from-root` takes precedence over the current-vault/`$HOME` rules for keys under it. It does not help with keys from *outside* any vault (e.g. another host's `~/.claude` or `~/.hermes` cache): those have no portable path form, so record them with an explicit key (`agent:` or your own scheme) instead.

`python3 scripts/manifest.py delta <vault> --scan '<glob>'` lists new/modified sources, honouring `WIKI_SKIP_PROJECTS`.

### Graph cache

Betweenness centrality (the `bridges` metric) is the only expensive computation in the
graph layer — O(V·E), roughly 0.3s on a 500-page vault but ~43s at 5 000 pages. Every
other metric stays under a second even on the largest vaults.

It is therefore memoised in `.graph-cache.json` at the vault root. The cache key is a
hash of the **graph topology itself**, not file timestamps, which has two consequences:

- Editing a page's prose without changing its links keeps the cache valid.
- Adding, removing, or retargeting any link changes the key, so a stale hit is impossible.

The file is only written when the computation actually took longer than 0.5s, so small
and medium vaults never accumulate one. It is bounded to the 3 most recent keys, written
atomically (safe under concurrent runs), and ignored if corrupt — deleting it is always
safe. Running `graph-analyse` warms the same cache that `graph-query` reads, so a nightly
`daily-update` removes the first-query cost entirely.

## Memory preservation compatibility

Existing takeaway replacements require --expect-takeaways-sha256 from hot.takeaways_sha256 in memory status --json. Overflow rejects before mutation. Optional sync --operation-id makes identical retries no-ops. See [memory contracts and recovery](memory.md#durable-takeaways-fail-closed-update-contract). Mechanical carry-forward needs no flags.
