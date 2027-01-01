# Contributing

This is early. The skills work, but there's room to make the brain smarter: better cross-referencing, sharper deduplication, bigger vaults, new ingest sources. If you've been chewing on this problem or have a workflow that could be a skill, PRs are welcome.

## Adding a new skill

1. Create a folder in `skills/your-skill-name/`
2. Add a `SKILL.md` with YAML frontmatter (`name`, `description`) and markdown instructions
3. Run `bash setup.sh` to symlink it into every agent directory
4. Test by saying something to your agent that matches the description

The `description` is load-bearing — it's the only thing an agent sees when deciding whether your skill is relevant. Write it as a list of the phrases a user would actually say, and state what the skill is *not* for when it's easily confused with a neighbour.

See [`skills/skill-creator/SKILL.md`](../skills/skill-creator/SKILL.md) for the full guide, or just ask your agent to run `/skill-creator`.

When you add a skill, also add it to the [skills reference](skills.md) and the routing table in `AGENTS.md`.

## Keeping the READMEs in sync

`README.md` (English) and every `README_<LANG>.md` translation — today `README_TW.md` (Traditional Chinese) and `README_CN.md` (Simplified Chinese) — are **one documentation surface**. Keep headings, examples, links, and user-facing behavior structurally and semantically aligned.

Syncing is advisory, not a merge gate — the `readme-translation-drift` CI job only reports when the translation falls behind. To catch up:

```bash
python tools/check_readme_sync.py
```

For each translation, it lists the commits that changed `README.md` without a later update to that translation, plus the pending English diff. Translate and backfill those changes. Reviewers assess translation quality.

The `docs/` pages are English-first. A translation is a sibling named `<page>.zh-CN.md` / `<page>.zh-TW.md` that opens by linking its English page and is listed in `docs/README.md` — two tests enforce both, because a translation nobody can find does not exist. Translate the prose only, as for the READMEs.

## Adding a README translation

New languages are one of the easiest ways to contribute, and no code changes are needed. The drift checker finds every tracked `README_<LANG>.md` on its own.

1. **Copy** `README.md` to `README_<LANG>.md` at the repo root, with an upper-case code: `README_JA.md`, `README_KO.md`, `README_ES.md`, `README_JA.md` (today: `README_TW.md` is Traditional, `README_CN.md` is Simplified).
2. **Translate the prose only.** Leave commands, code blocks, slash commands (`/wiki-ingest`), skill and file names, and URLs exactly as they are. User-facing phrases agents match on, like **"set up my wiki"**, stay in English, with a translation alongside if it helps (see how `README_TW.md` does it).
3. **Keep the structure identical:** the same headings in the same order, the same tables, the same images and links. A reader switching languages should land in the same place.
4. **Add the language to the switcher** near the top of `README.md` and of every existing translation, e.g. `English | <a href="…/README_TW.md">繁體中文</a> | <a href="…/README_JA.md">日本語</a>`. A test checks that every translation is linked from `README.md`.
5. **Run the checks:**

   ```bash
   python tools/check_readme_sync.py
   python -m pytest tests/test_readme_sync.py
   ```

6. **Open a PR.** Say in the description whether you're a native or fluent speaker. A second speaker's review is welcome but not required to merge.

After that, the `readme-translation-drift` job reports when your translation falls behind the English README. Backfilling later is welcome, and drift never blocks a merge.

## Releases

Versions start at `1.0.0` and carry at 9: `1.0.8 -> 1.0.9 -> 1.1.0`, and
`1.9.9 -> 2.0.0`. There is no `1.0.10`.

1. Run `python scripts/bump_version.py`. It updates `pyproject.toml`,
   `.claude-plugin/plugin.json`, `server.json`, `obsidian_wiki/_version.py`, and
   the root entry of `uv.lock` (a checkout without a lock is skipped) together,
   then verifies they agree.
2. Write `docs/releases/vX.Y.Z.md`: what changed since the previous tag, and
   how to upgrade. It becomes the Release's notes, in front of GitHub's
   generated ones. This repository is pushed to directly, so the generated
   notes list no pull requests and are only a compare link; without the file
   that one line is the whole Release.
3. Commit the version bump and the notes.
4. Tag and push it: `git tag vX.Y.Z && git push origin vX.Y.Z`.

`python scripts/bump_version.py --check` verifies the five version sources
without changing anything; `--dry-run` prints the next version. A minor or
patch above 9 (`1.0.10`) is refused: the policy has no such version.

### What a tag publishes

A `vX.Y.Z` tag always builds the sdist and wheel and attaches them to a
GitHub Release (`publish.yml`), and pushes `ghcr.io/<owner>/obsidian-wiki:vX.Y.Z`
(`docker.yml`). Two channels are opt-in through repository variables, because
they belong to whoever owns the name, not to whoever runs the workflow:

- `PYPI_PUBLISH=true` — publish to PyPI (`publish.yml`). Only for a repository
  that owns the `obsidian-wiki` project there; a fork's push would fail with
  `invalid-publisher`.
- `MCP_REGISTRY_PUBLISH=true` — list the release in the MCP Registry
  (`mcp-registry.yml`). It verifies ownership of the `io.github/<owner>/*`
  namespace of this repository and waits for its GHCR image; `server.json` lists the
  image and the remote only — the PyPI project belongs to upstream.

Without the variables both jobs are skipped, so a tag is green end to end.

## Repo conventions

- `skills/` is the source of truth. Everything else — `.claude/skills/`, `~/.codex/skills/`, and so on — is symlinks created by setup. Never edit a symlinked copy.
- `CLAUDE.md`, `GEMINI.md`, and `.hermes.md` are symlinks to `AGENTS.md`. Edit `AGENTS.md`.
- New config variables belong in three places: `.env.example`, [`docs/configuration.md`](configuration.md), and the skill that reads them.
- New CLI subcommands belong in [`docs/cli.md`](cli.md).

## Tests

```bash
pytest
```

Tests live in `tests/`. Skill behavior that can be asserted deterministically (config resolution, manifest handling, graph math, session indexing) has coverage there; the LLM-driven parts don't.

The suite does not touch the network, so its timing does not depend on PyPI or a CDN being up. Two product paths do, and the tests keep both out. `tests/conftest.py` sets `OBSIDIAN_WIKI_NO_UPDATE_CHECK=1` for every CLI subprocess (each test has a fresh config dir, so the day-long update cache was always cold). `sessions-build` fetches the pinned vis-network release the first time an output directory is used: the in-process session modules pre-seed a cache and pin the digest to it (`conftest.seed_vis_cache`) and refuse `urlopen` outright, while the CLI subprocess tests point `https_proxy` at port 0, which fails at once into the CDN fallback. A test that needs either path online opts back in with `monkeypatch`.

A few gates read the repository itself and fail on drift rather than on behavior: every command line that starts with `obsidian-wiki` in the English docs and skills must parse against the real argument parser (`test_docs_cli_flags.py`), every relative link in them must resolve (`test_doc_links.py`), every `SKILL.md` must open with a header the loaders accept — `name` equal to the folder, a description no longer than 1024 characters (`test_skill_frontmatter.py`), no `.py` file may contain an invalid escape sequence (`test_no_invalid_escapes.py`), shell scripts must keep LF line endings in the working tree (`test_line_endings.py`), and the committed web viewer bundle must point only at files it ships and ship only files something references (`test_webui_bundle.py`). CI also runs `ruff check .` — every name resolves and every file parses, the rules set in `pyproject.toml`; style is not linted — `shellcheck` on the shell scripts, and the web viewer's own tests, `node --test ui/src/lib.test.js`, which need no `npm install`. When one of these fails, the fix is in the file it names — a stale command or link in a document, a skill header that drifted from its folder, a backslash in a non-raw string, a CRLF checkout, a dead import, a half-committed bundle — not in the gate.
