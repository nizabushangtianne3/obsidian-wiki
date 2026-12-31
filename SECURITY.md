# Security Policy

## Supported versions

obsidian-wiki is released from `main` with tags `vX.Y.Z`. The line starts at
1.0.0 and a component at 9 carries into the next one (`1.0.9` → `1.1.0`,
`1.9.9` → `2.0.0`), so there is no `1.0.10`. Releases are this repository's
GitHub Releases, and the PyPI package of this name is upstream's — installing it
would replace every fix this fork carries — so upgrade from the repository. Only
the latest release receives fixes; there are no maintenance branches for older
tags. If you are on an older version, upgrade before reporting:

```bash
pipx install --force 'git+https://github.com/nizabushangtianne3/obsidian-wiki.git@main'
```

## Reporting a vulnerability

Report privately through GitHub's
[**Report a vulnerability**](https://github.com/nizabushangtianne3/obsidian-wiki/security/advisories/new)
form, which opens a draft advisory only the maintainers can see. Please do not
open a public issue for anything exploitable.

Include what you have: the version (`obsidian-wiki --version`), the steps or a
vault layout that reproduces it, and what an attacker gets out of it. A rough
report filed early beats a polished one filed late.

Expect an acknowledgement within a week. Once a fix ships, the advisory is
published with credit unless you ask otherwise.

## What is in scope

The threat model worth reporting against is **a vault, source document, or
agent session whose content you do not control**, because ingestion is the one
place where untrusted input meets your machine:

- Writes that escape `OBSIDIAN_VAULT_PATH` — a crafted page title, source path,
  or `[[link]]` that makes a skill or the CLI read or write outside the vault.
- Secrets leaving the vault: a config value, `.env` line, or API key that ends
  up in a page, an export bundle, or `log.md`.
- Prompt injection in ingested content that redirects the agent into running
  commands or exfiltrating vault contents, where the framework could reasonably
  have contained it.
- Anything in `obsidian-wiki serve` reachable from off-machine. It binds to
  loopback by default; a bypass of that, or an endpoint that serves files from
  outside the vault, is in scope.

## What is not in scope

- **Your own agent doing what you told it.** The skills are instructions for an
  agent you run, with the permissions you grant it. Reporting that an agent with
  write access can write is not a vulnerability.
- Exposing a vault yourself, by committing it to a public repo, by passing
  `--host 0.0.0.0`, or by pointing the tool at a directory you share.
- Vulnerabilities in Obsidian, Python, or a dependency — report those upstream.
  Tell us if obsidian-wiki is what makes one reachable.
- Scanner findings from prose. The `vault/` directory in this repo is a real
  knowledge base, so notes *about* sandboxes, permissions, and approval
  bypasses are content, not configuration.

Known and accepted: the Dependabot alerts against `uv.lock` are the oldest
supported Pythons at work. `pytest` 8.4.2 is resolved only for Python 3.9 (the
fixed 9.0.3 needs 3.10), and `filelock` 3.32.7 — pulled in by the `server`
extra — is resolved for every Python from 3.10 up, because one version has to
cover 3.10 (the fixed 4.3.0 needs 3.11). As of 1.0.0 that is every open
alert. They clear when the floors rise; a report of one is not actionable.
