<p align="center"><img src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/logo.png" alt="obsidian-wiki logo" width="96" height="96"></p>
<h1 align="center">obsidian-wiki</h1>
<!-- mcp-name: io.github.nizabushangtianne3/obsidian-wiki -->

<p align="center"><b>一个你和 AI agent 一起培育的统一数字大脑。</b></p>

<p align="center">
  它记住你弄明白的东西，把它和你已经知道的联系起来，<br>
  你问的时候它回答。
</p>

<p align="center">
  <a href="https://github.com/nizabushangtianne3/obsidian-wiki/releases"><img src="https://img.shields.io/github/v/release/nizabushangtianne3/obsidian-wiki?color=blue" alt="Release" /></a>
  <a href="https://github.com/ar9av/obsidian-wiki/pulls"><img src="https://img.shields.io/badge/PRs-welcome-brightgreen.svg" alt="PRs Welcome" /></a>
  <a href="https://x.com/_ar9av"><img src="https://img.shields.io/badge/@__ar9av-black?logo=x&logoColor=white" alt="X" /></a>
  <a href="https://discord.gg/FH2PRX754c"><img src="https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white" alt="Discord" /></a>
</p>

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-ask-dark.png"><img width="900" alt="obsidian-wiki web viewer: Ask answers a question from the vault with cited page links" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-ask.png" /></picture>
  <br><sub>Ask：本地网页查看器里，从示例 vault 给出带引用的回答。</sub>
</p>

<p align="center">
  <a href="https://github.com/Ar9av/obsidian-wiki/blob/main/README.md">English</a> | <a href="https://github.com/Ar9av/obsidian-wiki/blob/main/README_TW.md">繁體中文</a> | 简体中文
</p>

---

某个周二你解掉了一个难题。三个月后，在另一个 repo 里，你又从头解了一次——因为答案躺在一份你永远找不到的对话记录里。

这个项目解决那个问题。指定一个文件夹，告诉你的 agent 要记住什么，它就会把你学到的东西编译成彼此链接、归你所有的 markdown。这个模式来自 Andrej Karpathy 的 [LLM Wiki gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)：把知识编译一次并持续维护，而不是永远向 LLM 问同样的问题，或每次重新跑 RAG。

**你的第二大脑。AI agent 是你让它成长的方式。**

这里的每个 skill 都是一个 markdown 文件，任何 agent——Claude Code、Cursor、Codex、Windsurf、Gemini CLI，以及[另外十几种](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/agents.md)——都能读取并执行。没有 runtime、没有 API key、不绑定任何厂商。

## 60 秒上手

```bash
# 从本 fork 自己的仓库安装；PyPI 上的 `obsidian-wiki` 是上游构建。
pip install 'obsidian-wiki @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'
obsidian-wiki setup --vault ~/brain
```

这一步同时注册两个 session hook：每个新 session 一开始就知道你是谁、有哪些事还没做完，结束时把值得留下的内容沉淀下来。加 `--no-hooks` 可以跳过。

setup 还会把一小段规则写进你机器上各个 agent 的全局指令文件（`~/.claude/CLAUDE.md`、`~/.codex/AGENTS.md` 等），让它们主动去 wiki 里查资料，并把做完的工作、决策和修复存进去，不用你每次开口。加 `--no-rules` 可跳过，或之后运行 `obsidian-wiki rules remove` 撤掉。没有这类文件的 agent，把 `obsidian-wiki rules show` 的输出贴进去即可。

用 `uv` 或 `pipx`？`uv tool install` 和 `pipx install` 带同一个 requirement，效果相同。（不要用 `uvx`——见[安装说明](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md#install-via-pip-uv-or-pipx-recommended)。）

然后在你的 agent 里打开任意项目，说 **"set up my wiki"**（搭建我的 wiki）。

不想碰终端？把下面这行交给你的 agent，它会全部处理好：

```text
https://github.com/Ar9av/obsidian-wiki — set up my wiki
```

用 Claude Code？也可以改用 plugin 安装，不需要 Python：

```text
/plugin marketplace add Ar9av/obsidian-wiki
/plugin install obsidian-wiki@obsidian-wiki
```

Plugin 里的 skill 带命名空间（`/obsidian-wiki:wiki-ingest`），而且 plugin 只包含 skill——不含 session hook 和 `obsidian-wiki` CLI。

其他方式——`git clone`、Claude Code plugin、Skills CLI、多个 vault：**[安装说明](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md)**（英文）

## 你实际会做的事

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/loop-dark.svg"><img width="800" alt="循环：喂养它、编译成互相链接的页面、向它提问、保持正确；每个 session 都从上一次留下的地方开始" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/assets/loop.svg" /></picture>
</p>

**先从三个开始。** `/wiki-setup` 执行一次，`/wiki-capture` 把刚想通的事存起来，`/wiki-query` 把它找回来。下面的其他功能，需要时再用。

**喂养它。** 任何文本形态的东西：文档、PDF、聊天导出、会议记录、截图、URL。

```text
/wiki-ingest ~/research
/wiki-update                        # 提炼你当前所在的 repo（感知代码图）
/wiki-capture                       # 保存这次对话
/wiki-history-ingest claude         # 挖掘你问过 Claude 的所有问题
```

手边没有终端？在[网页查看器的收件箱](#在浏览器里使用)里拖文件、贴笔记或加链接。它们会在 `_raw/` 里等下一次 ingest。

**问它。** 回答带 `[[wikilink]]` 引用，不是凭感觉。

```text
/wiki-query what do I know about rate limiting?
/wiki-narrate MCP security          # 某个主题的带引用简报
/wiki-digest week                   # 我这周学到了什么？
```

**找到那个你叫不出名字的会话。**

```bash
obsidian-wiki sessions-build
obsidian-wiki sessions-query "the auth bug with the weird retry loop"   # 那个重试循环很诡异的鉴权 bug
```

**保持它正确。** vault 自己会变乱；这些命令负责清理。

```text
/wiki-lint            # 坏链接、孤页、矛盾
/wiki-dedup           # "RSC" 和 "React Server Components" 现在是同一页
/cross-linker         # 把新页面织进图谱
/wiki-status          # 已摄取什么、待处理什么、枢纽在哪
```

全部 42 个 skill：**[Skills 参考](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/skills.md)**（英文）

## 看看它

在 Obsidian 里打开 vault，进入图谱视图（Cmd/Ctrl+P，然后选择 "Open graph view"）。说 **"color my graph"**（给我的图谱上色），它会按标签、分类或可见性给节点着色。

想先看再建？[`examples/demo-vault/`](https://github.com/Ar9av/obsidian-wiki/tree/main/examples/demo-vault) 是一个 18 页的示例 vault，主题是构建可靠的 LLM agent，已按文件夹着色。克隆仓库，在 Obsidian 里选 *Open folder as vault*，选那个文件夹。

<p align="center">
  <img width="900" alt="obsidian-wiki graph view" src="https://github.com/user-attachments/assets/f2980840-4b5b-438a-8264-5ad1de42f483" />
</p>

或者把整张图谱导出为 `graph.json`、GraphML（Gephi/yEd）、Neo4j Cypher、Postgres SQL，或一个自包含的可交互 `graph.html`。

## 在浏览器里使用

不需要 Obsidian。vault 自带一个本地网页查看器：

```bash
pip install 'obsidian-wiki[server] @ git+https://github.com/nizabushangtianne3/obsidian-wiki@main'   # Python 3.10+
obsidian-wiki ui                      # 打开 http://127.0.0.1:3114/ui
```

它不只是阅读器：

- **Ask。** 回答来自你自己的页面，带引用，并附一个「值得补充」列表指出它碰到的空白。网页搜索默认开启用来填补空白，可以在设置里或按问题关闭。它通过 Claude Code 跑在你的 Claude 订阅上，或跑在你在设置里保存的 Anthropic API key 上。相关的摘录（以及搜索查询）会发给你选的模型。vault 的其余部分留在你的机器上。
- **收件箱。** 把文件拖到任意位置，贴一条笔记或截图，加一个链接。所有东西在 `_raw/` 里等下一次 ingest，或者点 **Ingest now**。
- **待办。** 接下来该做什么（未整理的文件、lint 发现、过时的线索），一键运行 ingest、lint、cross-linker、synthesize 和 digest。
- **洞察。** 你链接图谱里的枢纽、桥梁、聚类和盲点，以及值得就此提出的问题。
- **Vault 切换器。** 在你用 `/wiki-switch` 设置的多个 vault 之间切换。
- 还有阅读侧：搜索、带反向链接和属性的渲染页面、图谱、活动、个人资料和未完成线索、热缓存，以及 vault 健康状况。

它只监听 loopback。用 `--vault` 选择 vault，`--port` 改端口。

<table>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-overview-dark.png"><img width="440" alt="obsidian-wiki web viewer: overview with next actions" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-overview.png" /></picture></td>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-inbox-dark.png"><img width="440" alt="obsidian-wiki web viewer: inbox" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-inbox.png" /></picture></td>
  </tr>
  <tr>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-insights-dark.png"><img width="440" alt="obsidian-wiki web viewer: insights" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-insights.png" /></picture></td>
    <td><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-page-dark.png"><img width="440" alt="obsidian-wiki web viewer: a rendered page with backlinks" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-page.png" /></picture></td>
  </tr>
</table>

**把任何 agent 接进来。** 在侧栏打开 **Connect an agent**：

1. 选你的 agent（Claude Code、Codex、Cursor、Claude Desktop、Gemini CLI、VS Code、Windsurf，或任何 MCP 客户端）并复制配置。Stdio 不需要运行中的服务器。HTTP 指向一个托管 vault。
2. 让它自己保存。同一个标签页会给你 `obsidian-wiki setup` 命令（本机的 Claude Code、Codex 和 Gemini CLI），或一段可贴进 agent 每次 session 都会加载的文件里的简短规则（其他客户端，以及所有走 HTTP 的情况）。这样完成的工作会自动保存，不用你提醒。
3. 验证：让 agent 调用 `memory_recap`。

<p align="center">
  <picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-connect-dark.png"><img width="900" alt="obsidian-wiki web viewer: connect an agent" src="https://raw.githubusercontent.com/Ar9av/obsidian-wiki/main/docs/images/ui-connect.png" /></picture>
</p>

更多：**[网页查看器](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/deployment.md#web-viewer)**（英文）

## 从 Python 使用

```python
from obsidian_wiki import Memory

memory = Memory("~/brain")
memory.remember("stack", "Python, FastAPI", confidence=0.9)
memory.add("Postgres was chosen over MySQL for partial indexes.")
memory.search("postgres")
memory.recap()                       # 在 session 开始时注入
```

没有 API key、没有 embedding 模型、没有向量库、没有网络——vault 就是磁盘上的 markdown，所以你的 agent 记住的一切都可读、可 grep、可 diff。`user_id` 把按人划分的记忆分开，知识则保持共享。

更多：**[Python API](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/python-api.md)**（英文）

## 它在 session 之间记忆

一个 session 开始时，vault 的记忆已经在上下文里——你是谁、哪些线索未完成、最近变了什么——结束时在上下文关闭前把可复用的东西沉淀下来。

`index.md`、`log.md`、`hot.md`，以及 `_meta/` 下的个人资料和待办索引，全部经过同一个写入器——它加锁并原子写入，所以并行的 agent 不会丢掉彼此的更新。

更多：**[记忆表面](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/memory.md)**（英文）

## 为什么用它，而不是一个笔记文件夹

- **它是编译，不是堆积。** 新知识合并进已有页面。矛盾会被标记。不会有重复。
- **它只读变化的部分。** 一个 manifest 跟踪每个已摄取的来源，所以第二次运行只处理增量——不是再来一遍整个资料库。
- **你能分清知识和猜测。** 每条论断都标着 `extracted`、`^[inferred]` 或 `^[ambiguous]`，lint 会标记滑向臆测的页面。
- **规模变大后查询仍然便宜。** 标题、标签和摘要先于正文被读取。20 页还是 2000 页，成本大致相同。
- **它是你的。** 一个文件夹里的纯 markdown。推到私有仓库、在 Obsidian 里打开、grep 它、删掉它。没有服务、没有锁定、没有任何东西离开你的机器。
- **它在 session 之间携带上下文。** 个人资料、未完成线索和一份滚动快照在 session 开始时注入，你不用重新解释自己。
- **在你已经在工作的地方工作。** 一个 `skills/` 目录，软链到你用的每个 agent。

**它不是什么**

- **不是对话记录器。** 除非你或某个 skill 认定值得保留，否则什么都不会被提炼成知识。在 Codex 上，每轮结束的 hook 会保留这一轮的原始记录（提问、回复、改动的文件），所以什么都不会丢，而且从不打断；把这份记录变成知识，正是各个 skill 的活。
- **不是同步服务，也不是备份。** 它是一个文件夹。放进 git 或你自己的同步工具。
- **不是神谕。** 页面的质量取决于来源。推断的论断有标记，lint 会标记滑向臆测的页面。
- **不是文件转换器。** 文本、PDF 和图片由你的 agent 自己读。音频和视频跳过，Office 文件取决于你的 agent。[每种输入实际得到什么](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md#what-each-input-actually-gets)（英文）

更多：**[架构](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md)**（英文）

## 和同类方案的比较

| | obsidian-wiki | Desktop LLM-wiki apps | MCP memory servers | Single-skill LLM wikis |
|---|---|---|---|---|
| **知识在哪** | 你 Obsidian vault 里的 markdown | 应用管理的文件夹 | 数据库或事件日志 | 一个 markdown 文件夹 |
| **和谁一起用** | Claude Code、Codex、Cursor、Gemini CLI 等十几种 | 应用本身 | 任何 MCP 客户端 | 通常一个 agent |
| **装什么** | markdown skill；Python CLI 可选 | 桌面应用加 LLM API key | 一个服务进程 | 一个 skill |
| **挖掘历史 agent 会话** | Claude、Codex、Copilot、Hermes、OpenClaw、Pi | 否 | 只捕获新会话 | 否 |
| **自我清理** | lint、去重、交叉链接、标签分类法 | 各异 | 不适用 | 有 lint 就不错了 |

## 它真的有用吗？

结构性问题——"X 和 Y 怎么连起来"、"哪些页面撑起了我的 vault"、
"删掉这个会坏什么"——恰恰是普通 agent 最不擅长的。它每次都得 grep
每个文件、手工重建链接图谱。

同一个模型、同一个 vault、同样的问题。唯一区别是装没装 `obsidian-wiki`：

| | 普通 agent | 装了 obsidian-wiki |
|---|---|---|
| **回答耗时** | 81s | **19s**——快 4.4 倍 |
| **正确率** | 44% | **83%** |
| **工具调用次数** | 9.9 | **4.6** |
| **API 费用** | $0.202 | $0.208——不变 |

| 问题 | 普通 agent | 装了 obsidian-wiki |
|---|---|---|
| "X 和 Y 怎么连起来？" | 122s | 18s |
| "我有哪些主题聚类？" | 117s | 21s |
| "哪些页面撑起了我的 vault？" | 61s | 12s |
| "删掉 X 会坏什么？" | 26s | 24s |

准确率的差距不是舍入误差。被要求追踪一条连接时，普通 agent 经由 `index.md` 走——
它链接到*每一*页，所以它"找到"一条毫无意义的短路径。两次运行都犯了同样的错，
并把 `index` 列为 vault 里最重要的页面之一。skill 查询的图谱排除了簿记文件，
所以那个答案根本不可达。

<details>
<summary>方法，以及这不能证明什么</summary>

Claude Sonnet，headless，在一个真实的 38 页 vault 上。问题用普通英语提出，
不提供图谱定义——普通 agent 有 `Read`/`Grep`/`Glob`/`Bash`，得自己想办法，
而它做得不错（它自己写了中心性实现而不是瞎猜）。4 个问题 × 2 种条件 × 2 次重复，
串行运行以免争抢 CPU。

基准真值来自 **networkx**，不是本项目自己的代码：每个节点的介数匹配到
3.5e-18，全部 630 对最短路径一致。

这是个小研究——每格 n=2，一个 38 页 vault——所以具体百分比仅供参考。
墙钟差距（3–6 倍）远大于运行间波动；准确率数字样本更少。「装了」一列有一次
彻底失败：模型忽略了 CLI，手工 grep，答错了。

完整数据、每次运行的日志和规模测量见
[PR #175](https://github.com/Ar9av/obsidian-wiki/pull/175)。

</details>

## 文档

| | |
|---|---|
| **[安装说明](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/installation.md)** | pip、clone、agent 驱动的 setup、多个 vault |
| **[Skills 参考](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/skills.md)** | 全部 42 个 skill 及其斜杠命令 |
| **[Agent 兼容性](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/agents.md)** | 完整矩阵 + 各 agent 的手动设置 |
| **[CLI 参考](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/cli.md)** | 每个 `obsidian-wiki` 子命令 |
| **[配置](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/configuration.md)** | 配置变量、QMD 语义搜索、`_raw/` 暂存、GitHub 同步 |
| **[架构](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/architecture.md)** | 四个摄取阶段、vault 结构、我们在 Karpathy 模式上加了什么 |
| **[Python API](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/python-api.md)** | `from obsidian_wiki import Memory`——把 vault 当 agent 记忆用 |
| **[记忆表面](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/memory.md)** | 索引、日志、热缓存、个人资料和待办索引 |
| **[Session Brain](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/session-brain.md)** | 基于 agent 会话历史的主题图谱 |
| **[决策层](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/decisions.md)** | 可选、默认关闭：把相关性、摄取分诊和矛盾判断这类小决策交给决策模型（TypeSafe Jev）。失败时放行，从不写入 |
| **[浏览器扩展](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/browser-extension.md)** | 把页面捕获进 vault，并用它填网页表单 |
| **[部署](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/deployment.md)** | 本地网页查看器、通过 MCP 接入 agent、自托管 vault（Docker 或 `obsidian-wiki serve`）含 TLS、只读 key 和 git 同步 |
| **[贡献](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md)** | 添加 skill、保持各 README 同步 |

## 参与

项目还早。skill 能用，但让大脑更聪明的空间很大——更好的交叉引用、更精准的去重、更大的 vault、新的摄取来源。如果你有一个可以做成 skill 的工作流，[欢迎 PR](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md)。

会说另一种语言？翻译这份 README 是一个很好的首个 PR，不需要写代码：见[添加 README 翻译](https://github.com/Ar9av/obsidian-wiki/blob/main/docs/contributing.md#adding-a-readme-translation)（英文）。

## 许可证

[MIT](https://github.com/Ar9av/obsidian-wiki/blob/main/LICENSE)
