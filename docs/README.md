# Documentation

Everything beyond the [README](../README.md) landing page ([繁體中文](../README_TW.md) · [简体中文](../README_CN.md)).

| Page | What's in it |
|---|---|
| [Installation](installation.md) | pip, git clone, agent-driven setup, Skills CLI, multiple vaults ([简体中文](installation.zh-CN.md)) |
| [Agent Compatibility](agents.md) | The full agent matrix and per-agent manual setup |
| [Skills Reference](skills.md) | All 42 skills, what each does, and its slash command |
| [CLI Reference](cli.md) | Every `obsidian-wiki` subcommand ([繁體中文: context packs](cli.zh-TW.md)) |
| [Python API](python-api.md) | Use a vault as agent memory from Python: `from obsidian_wiki import Memory` |
| [Memory Surface](memory.md) | The index, log, hot cache, owner profile and todo index — what the vault remembers between sessions |
| [Configuration](configuration.md) | Every config variable, QMD semantic search, `_raw/` staging, GitHub sync |
| [Architecture](architecture.md) | The four ingest stages, vault structure, what we added to Karpathy's pattern |
| [Session Brain](session-brain.md) | Topic graph over your agent session history |
| [Decision layer](decisions.md) | Optional, off by default: hand small relevance, triage and contradiction judgments to a decision model (TypeSafe Jev); what is sent, fail-open, benchmark |
| [Browser Extension](browser-extension.md) | Capture pages into the vault, and fill web forms from it |
| [Deployment](deployment.md) | Self-host a vault (Docker or `obsidian-wiki serve`) that agents reach over MCP or REST, with TLS, a read-only key and git sync |
| [Contributing](contributing.md) | Adding skills, keeping the two READMEs in sync |
| [Release notes](releases/) | One file per tag, the hand-written part of each GitHub Release |

New here? Read [Installation](installation.md), then [Skills Reference](skills.md).
