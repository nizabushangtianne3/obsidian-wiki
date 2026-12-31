# 安装说明

> 本页是 [installation.md](installation.md) 的简体中文翻译。命令、路径、代码块与链接保持原样。

五条路进来。任选一条——终点相同：你的 vault 路径写进全局配置（`~/.config/obsidian-wiki/config`），skill 能被你的 agent 发现。

所有完整 setup 入口——`obsidian-wiki setup`、`setup.sh`，以及运行 `wiki-setup` skill 的 agent——还会在 `~/.config/obsidian-wiki/WRITING.md`（或当前生效的旧版配置目录）创建全局写作档案。重复运行 setup 不会覆盖已有档案。编辑 `WRITING.md` 来定义你所有使用 wiki skill 的项目的写作习惯。

> **从旧版本升级？** 配置目录以前是 `~/.obsidian-wiki`。如果你已经有它，一切照常工作——那个路径仍然被认可，什么都不用搬。见[全局配置在哪](configuration.md#where-the-global-config-lives)（英文）。

| 方式 | 适合谁 | 写全局配置 | 装进所有 agent |
|---|---|---|---|
| [pip / uv / pipx](#install-via-pip-uv-or-pipx-recommended) | 大多数人 | ✅ | ✅ |
| [让 agent 来做](#let-your-agent-set-it-up) | 不想碰终端 | ✅ | ✅ |
| [git clone + `setup.sh`](#install-via-git-clone) | 贡献者、爱折腾的 | ✅ | ✅ |
| [Claude Code plugin](#install-as-a-claude-code-plugin) | 不想装 Python 的 Claude Code 用户 | ✅（首次 "set up my wiki" 时） | ❌（仅 Claude Code） |
| [Skills CLI](#install-via-skills-cli-deprecated) | 已弃用——部分安装 | ❌ | ❌（仅当前 agent） |

## 通过 pip、uv 或 pipx 安装（推荐）

从这个仓库安装：PyPI 上的 `obsidian-wiki` 是上游构建，没有本 fork 的任何改动。

```bash
pip install 'obsidian-wiki @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'
obsidian-wiki setup --vault /path/to/your/digital/brain
```

`uv` 和 `pipx` 同样可用——用你手边已有的：

```bash
uv tool install 'obsidian-wiki @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'   # 或：uv pip install
pipx install 'obsidian-wiki @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'
```

升级从 fork 的 tag 装：`pipx install --force git+https://github.com/nizabushangtianne3/obsidian-wiki@vX.Y.Z`（或同一地址用 `pip install --force-reinstall`）；对裸包名执行 `pipx upgrade` 会把上游的 PyPI 包盖到 fork 上。下一条 `obsidian-wiki` 命令会刷新 setup 已装进每个 agent 的 skill，新 skill 无需重跑 setup 就会出现（带 `--hook` 的调用——钩子自己的 `recall` 与 `sync`——不算：它们的输出被丢弃，刷新与升级提示留给用户看得见的命令）。fork 的 GitHub Releases 有新版本时，CLI 和 SessionStart hook 会打一行提示（最多每天查一次；设 `OBSIDIAN_WIKI_NO_UPDATE_CHECK=1` 关闭）。检出（`pip install -e` 的可编辑安装，或版本号带 `.dev`、`+g`、`+dev` 的源码构建）只提示「从自己的检出更新」——装正式版会把它覆盖掉；缺 server extra 时建议的也是 `pip install -e '<检出>[server]'`，而不是装一个发布版顶掉它。

> **不要用 `uvx obsidian-wiki setup`。** `uvx` 跑在一个一次性环境里，而 setup 会把 skill 软链*到已安装的包里*。环境被丢弃后，`~/.claude/skills/`、`~/.codex/skills/` 等处的每个 skill 链接都指向一个不复存在的路径。如果非要这么跑，用 `uvx obsidian-wiki setup --copy`，它复制 skill 文件而不是软链。

`obsidian-wiki setup` 把配置写到 `~/.config/obsidian-wiki/config`，并把每个 wiki skill 装进你所有的 AI agent（Claude Code、Cursor、Codex、Gemini、Hermes、Pi 等）。skill 软链到已安装的包，所以用上面 fork 的安装命令升级已安装的包，就会在所有地方升级它们，下一条 `obsidian-wiki` 命令会链入新 skill。

然后在你的 agent 里打开一个项目，说 **"set up my wiki"**（搭建我的 wiki）。

常用参数：

```bash
obsidian-wiki setup --project .   # 同时把项目本地 skill + AGENTS.md 放进当前 repo
obsidian-wiki setup --copy        # 复制 skill 文件而不是软链
```

`OBSIDIAN_VAULT_PATH` 就是你想让数字大脑安家的任意目录——一个新的空文件夹，或一个已有的 Obsidian vault。省略 `--vault` 会被提示输入，或之后在 `~/.config/obsidian-wiki/config` 里设置。

运行 `obsidian-wiki info` 查看解析后的路径，`obsidian-wiki doctor` 对结果做健康检查。包里其余的一切见 [CLI 参考](cli.md)（英文）。

## Hermes：按 profile 安装与原生更新

按上文用 pip、uv tool 或 pipx 安装 Python CLI，但只想要一个 Hermes profile 时**不要跑宽泛的 setup 命令**。CLI 仍然需要：skill 包不含仓库级脚本和资源。

```bash
# 已有的 profile 目录；用 HERMES_HOME 代替这个参数也行
obsidian-wiki install-hermes --hermes-home /absolute/path/to/profile --dry-run
obsidian-wiki install-hermes --hermes-home /absolute/path/to/profile

# 初始化 vault + 共享 wiki 配置，不装其他 agent
obsidian-wiki setup --vault-only --vault /absolute/path/to/brain
```

Windows 上给原生绝对路径加引号，例如
`--hermes-home "C:/Users/you/AppData/Local/hermes/profiles/research"`。
`install-hermes` 要求 profile home 已存在且为绝对路径；它从不猜 Windows 安装根目录，
也不扫描兄弟 profile。它对每个打包的 skill 调用
`hermes skills install https://raw.githubusercontent.com/<owner>/<repo>/HEAD/skills/<name>/SKILL.md --name <name>`，
保留原生的安全扫描、确认、来源和更新处理。直接 URL 避开 Hermes 解析器的一个冲突：
完全限定的 GitHub 标识可能选中一个同名的无关官方 skill。Hermes 在原生 check/update 操作时
重新拉取这些 URL。被引用的辅助文件走原生 URL 适配器；仓库级资源和其他共享引用
仍可通过 Python 包配置的 `OBSIDIAN_WIKI_REPO` 访问。加 `--yes` 跳过确认但不绕过扫描。
用可重复的 `--skill wiki-query --skill llm-wiki` 选一个子集，或用 `--source owner/repo`
跟踪某个 fork 的默认分支。本地未推送的 skill 改动**不会**经此路径安装。不会自动安装依赖。

某个 skill 被 Hermes 拦截、拉不到，或你拒绝了，不会中断整批：其余仍会尝试，命令以一份
摘要结尾，并给一行 `--skill ...` 用来重试失败的（有任何失败则退出码 1）。已存在的目标名在
任何安装开始前就会被拒绝，包括复制或软链的 skill。

目前并非每个 skill 都能经 Hermes 干净安装。它的扫描器会拦一些社区来源的 skill（例如对
编辑 agent 配置的 skill 给出 `CAUTION`/`DANGEROUS` 判定），它的 URL 适配器会拒绝
SKILL.md 提到了旁边不存在的 `references/`、`scripts/` 或 `assets/` 路径的 skill。
先读 Hermes 的判定，再决定某个具体 skill 是否值得 `--force`；`install-hermes` 从不传它。

手动复制迁移时，先备份你的改动，安装前只删掉预期的旧副本。不要为了让冲突消失而用 `--force`。

维护时用**同一个 profile**运行 Hermes：

```bash
hermes -p research skills check
hermes -p research skills update
hermes -p research skills update wiki-query
```

或者把 `HERMES_HOME` 设为同一个绝对目录。Hermes 默认跳过本地修改过的 hub skill；
先审查改动再考虑它的 `--force` 选项。不要重跑宽泛的 `obsidian-wiki setup` 来更新 hub skill。
Python CLI/资源有独立的生命周期：用你的 Python 安装器升级。skill 跟踪所选仓库的默认分支，
不是某个固定的 Python 版本，所以两者要用兼容的版本。

`--vault-only` 写的是现有的**用户级** wiki 配置和写作档案，不是 Hermes 私有的 vault 配置。
改之前先看清你当前的 vault 选择。它跳过 agent skill、Claude hook 和同步配置；
`--project`、`--project-only` 和 `--remote` 不能与它组合。不装 Hermes 生命周期 hook 或自动记忆集成。

### 从 checkout 开发

对于未推送的改动，用 Hermes 的配置工具把这个 checkout 的绝对 `skills` 目录加进该 profile 的
Hermes `skills.external_dirs`。这是 Git 管理的发现，**不是** Skills Hub 的更新跟踪。可写的
外部 skill 可以被 Hermes 原地编辑。本地副本优先，且不能遮住外部 skill。保持 Python CLI/资源
已安装，并按上文用 `setup --vault-only` 初始化 vault。

见 [Hermes skill 来源与更新生命周期](https://hermes-agent.nousresearch.com/docs/user-guide/features/skills)（英文）。

## 让 agent 来做

最快的路——不需要任何命令。把这个仓库交给你的 agent，说：

```text
https://github.com/nizabushangtianne3/obsidian-wiki — set up my wiki
```

agent 从仓库读 [`skills/wiki-setup/SKILL.md`](../skills/wiki-setup/SKILL.md)，问你 vault 想放哪，然后初始化完整结构：目录、索引、日志、Obsidian 配置，以及一个可选的自动沉淀 hook。这个 skill *就是* setup 指南。

任何能读文件的 agent 都行（Claude Code、Cursor、Windsurf、Codex、Gemini CLI、Kiro 等）。setup 之后，每个 wiki skill 立即可用。

## 通过 git clone 安装

```bash
git clone https://github.com/nizabushangtianne3/obsidian-wiki.git
cd obsidian-wiki
bash setup.sh
```

`setup.sh` 问你的 vault 路径，把配置写到 `~/.config/obsidian-wiki/config`，把 skill 软链进你所有的 agent，并全局安装 `wiki-update`、`wiki-query` 和 `wiki-context-pack`，这样你在任何项目里都能用。它需要 `bash`：Windows 上从 Git Bash 运行，`python` 和 `python3` 它都认。Windows 上的 skill 软链需要 `core.symlinks=true` 的 Git（或开发者模式）；否则改用 pip 和 `obsidian-wiki setup --copy`。

在你的 agent 里打开项目，说 **"set up my wiki"**。

只要本地配置的话，把 `.env.example` 复制为 `.env` 并设置 `OBSIDIAN_VAULT_PATH`——工作目录（或向上直到 `$HOME` 的任一父目录）里的 `.env` 优先于全局配置。见[配置](configuration.md)（英文）。

### `setup.sh` 接通了什么

1. **全局配置**在 `~/.config/obsidian-wiki/config`，含你的 vault 路径和仓库位置。skill 靠它知道去哪读写。
2. **可移植 skill**——`wiki-update`、`wiki-query` 和 `wiki-context-pack` 软链进 `~/.claude/skills/`，在 Claude Code 的任何项目里都能用。
3. **全局软链**，覆盖每个 agent 的发现路径：
   - `~/.gemini/skills/` — Gemini CLI（规范位置）
   - `~/.gemini/antigravity/skills/` — Google Antigravity（旧版）
   - `~/.codex/skills/` — Codex
   - `~/.hermes/skills/` — Hermes
   - `~/.openclaw/skills/` — OpenClaw（托管）
   - `~/.copilot/skills/` — GitHub Copilot CLI
   - `~/.trae/skills/` + `~/.trae-cn/skills/` — Trae / Trae CN
   - `~/.kiro/skills/` — Kiro CLI
   - `~/.agents/skills/` — OpenCode、Aider、Factory Droid、Pi 及其他识别 `AGENTS.md` 的 agent
4. **项目本地软链**——`.claude/skills/`、`.cursor/skills/`、`.windsurf/skills/`、`.agents/skills/`、`.kiro/skills/`
5. **常驻规则文件**——`CLAUDE.md`、`GEMINI.md`、`AGENTS.md`、`.hermes.md`、`.cursor/rules/…`、`.windsurf/rules/…`、`.kiro/steering/…`、`.agent/rules/…`、`.agent/workflows/…`、`.github/copilot-instructions.md`
6. **GitHub 同步**（可选）——见[配置 → 把 vault 同步到 GitHub](configuration.md#syncing-your-vault-to-github)（英文）
7. **时区**（可选）——`--timezone America/Detroit`，或对新 vault 回答一次性的提示；之后 wiki 写的每个时间戳都带那个时区。见[记忆表面 → 时间戳](memory.md#timestamps-and-the-vaults-timezone)（英文）

Windows 的 Python 运行时没有 IANA 时区数据库，`zoneinfo` 需要 `tzdata` 包。pip 包已把它声明为 Windows 专属依赖，正常的 `pip` / `uv` / `pipx` 安装会自动带上；只有用 `--no-deps` 装出的环境才会缺它。若 setup 此时以「no time-zone database is available」拒绝 `Asia/Shanghai` 这类合法时区，在安装 CLI 的同一个 Python 环境里运行 `pip install tzdata`，然后重试。

`obsidian-wiki setup` 和 `setup.sh` 共用同一实现，所以 pip 安装和源码安装结果完全相同。

## 作为 Claude Code plugin 安装

这个仓库本身就是它自己的 Claude Code plugin marketplace。在 Claude Code 里：

```text
/plugin marketplace add nizabushangtianne3/obsidian-wiki
/plugin install obsidian-wiki@obsidian-wiki
```

或者从 shell：

```bash
claude plugin marketplace add nizabushangtianne3/obsidian-wiki
claude plugin install obsidian-wiki@obsidian-wiki
```

然后说 **"set up my wiki"**（搭建我的 wiki）。`wiki-setup` skill 问你的 vault 路径并写全局配置，和其他每条路一样。

有什么不同：

- **skill 带命名空间。** 斜杠命令变成 `/obsidian-wiki:wiki-ingest`、`/obsidian-wiki:wiki-query` 等。自然语言请求（"ingest this folder"）照常路由。
- **只有 skill。** plugin 不注册 session hook，也不把 `obsidian-wiki` CLI 放进你的 `PATH`。要那些，再用 pip 安装并运行 `obsidian-wiki setup`。
- **更新随每个版本发布。** plugin 的 `version` 随每次打 tag 的发布递增，所以 Claude Code 只在有新版本时提示更新。想什么都不做就拿到发布，给这个 marketplace 开自动更新：运行 `/plugin`，打开 **Marketplaces**，选 `obsidian-wiki`，选 **Enable auto-update**（第三方 marketplace 默认关闭）。之后 Claude Code 启动时会更新 plugin。手动更新：`claude plugin marketplace update obsidian-wiki`，再 `claude plugin update obsidian-wiki@obsidian-wiki`，然后重启 Claude Code。

## 在其他 agent 里作为 plugin 安装

同一份 manifest 可以作为读 Claude Code marketplace 的 agent 的 plugin。每个都拿到 `skills/` 下的全部 skill：

| Agent | 安装 |
|---|---|
| Codex | `codex plugin marketplace add nizabushangtianne3/obsidian-wiki`，然后 `codex plugin add obsidian-wiki@obsidian-wiki` |
| Qwen Code | `qwen extensions install https://github.com/nizabushangtianne3/obsidian-wiki:obsidian-wiki` |
| Cursor | 把 `https://github.com/nizabushangtianne3/obsidian-wiki` 添加为 plugin marketplace，然后安装 `obsidian-wiki` |

同样的注意事项：只有 skill，没有 hook 和 CLI。这里没列的 agent 需要用上面的某条路。

## 通过 Skills CLI 安装（已弃用）

```bash
npx skills add nizabushangtianne3/obsidian-wiki
```

这只把 markdown skill 装进当前 agent。它**不**写全局配置、不配置 GitHub 同步、也不接 `obsidian-wiki setup` / `setup.sh` 做的全局多 agent 引导。

只有你刻意想要部分的、agent 本地的安装，并准备好自己管配置时，才走这条路。要完整 setup，改用 pip 或 git clone。

浏览完整 skill 列表：[skills.sh/nizabushangtianne3/obsidian-wiki](https://skills.sh/nizabushangtianne3/obsidian-wiki)。

## 在 Obsidian 里打开

在 Obsidian 里打开你的 vault 目录（File → Open Vault）。wiki 页面、wikilink 和图谱视图都原生可用。vault 没有任何专有之处——它就是带 YAML frontmatter 的 markdown 文件。

## 多个 vault

在 `~/.config/obsidian-wiki/config` 里保持一个默认 vault，或用 `/wiki-switch new work` 创建像 `~/.config/obsidian-wiki/config.work` 这样的命名配置。

在任何目录下，用 `@name` 把一次请求路由到命名 vault：

```text
@work update wiki
@research save this
wiki-query @personal what do I know about MCP security
```

`@name` 覆盖**只对那一次请求**生效，从不改你的默认 vault。要改默认，用 `/wiki-switch <name>`——它重新指向当前软链。

`obsidian-wiki setup` 或 `setup.sh` 之后，所有受支持的 agent 都能用这个语法，因为共享 skill 和常驻引导文件都指回同一个配置解析协议。Claude Code、Cursor、Windsurf、Codex、Gemini、Kiro、Hermes、OpenClaw、Copilot CLI、Pi 以及通用 `AGENTS.md` agent 都从同一份说明里拿到它。

路由标记对写 skill（`@work update wiki`、`@research save this`）和读 skill（`wiki-query @personal what do I know about X`）都有效。

## 验证安装

```bash
obsidian-wiki doctor
```

`doctor` 能发现坏掉的 setup、过时的安装和畸形的 vault 状态。加 `--json` 得到机器可读的输出。

## 下一步

- [Skills 参考](skills.md)——你实际能要求什么（英文）
- [配置](configuration.md)——每个配置变量、QMD、GitHub 同步（英文）
- [Agent 兼容性](agents.md)——各 agent 的细节和手动设置（英文）

## Session hook

`obsidian-wiki setup` 注册两个 Claude Code hook：session 开始时注入记忆，结束时沉淀发现。加 `--no-hooks` 跳过。

Codex 要显式选 `obsidian-wiki setup --vault /path/to/brain --hooks-agent codex`。它装四个 Python handler：SessionStart 回忆、UserPromptSubmit 检索加一条主动检索指令、Stop 沉淀，以及分离的 Stop 同步。这个选择不会同时装 Claude hook。`obsidian-wiki codex-hooks status` 检查注册情况和当前 Codex 信任状态；它报 `untrusted` 或 `modified` 时，在 Codex 里批准已审查的命令。

```bash
obsidian-wiki hooks status     # 确认，并检查 hook 能否访问到包
obsidian-wiki hooks install    # 之前跳过了，之后再接上
obsidian-wiki codex-hooks status   # Codex 的等价命令；四个 handler
```

要把同样的四个 handler、全部内置 skill 和 `wiki-memory` 服务装成**一个 Codex 插件**——从本地市场安装，一条 `codex plugin remove` 整体移除——用 `obsidian-wiki codex-plugin install --vault /path/to/brain --trust-hooks` 代替 `setup --hooks-agent codex`。`codex-plugin status` 会说明开着的 Codex 在跑哪一份、是否有更新的渲染在等它退出、钩子在那里能不能跑；见 [CLI → Codex plugin](cli.md#codex-plugin-everything-in-one-unit)（英文）。

没有 hook，vault、CLI 和 MCP 工具都仍然能用——只是 session 开始时不注入任何东西。两种情况 `doctor` 都会报告。见[记忆表面 → Session 生命周期](memory.md#session-lifecycle)（英文）。
