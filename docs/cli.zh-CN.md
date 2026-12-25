[English](cli.md) | 简体中文

# CLI 参考

`graph-wiki` Python 包提供了一个 CLI，覆盖安装、检查，以及工作流中确定性的部分——也就是不需要
LLM 的那些事。其余部分都是 agent 执行的 [skill](skills.zh-CN.md)。

```bash
pip install graph-wiki-skills
graph-wiki --help
graph-wiki --version
```

不带子命令运行 `graph-wiki` 时，默认执行 `setup`。

## Windows：提示找不到 `graph-wiki`

Windows 没有无扩展名的启动器。`pip` 会把 `graph-wiki.exe` 写进当前解释器的 `Scripts`
目录，只有该目录在 `PATH` 上时命令才能被找到。安装成功也可能出现这种情况，此时 pip 会打印：

```
WARNING: The script graph-wiki.exe is installed in '...\Python3xx\Scripts' which is not on PATH.
```

这条警告就是原因，安装本身并没有失败。在 PowerShell 中定位脚本：

```powershell
python -m pip show graph-wiki-skills
python -c "import sysconfig; print(sysconfig.get_path('scripts'))"
```

如果该目录里确实有 `graph-wiki.exe`，把这个目录加入用户 `PATH` 后新开一个终端；或者用模块形式
绕过 `PATH`，它执行的是同一个入口：

```powershell
python -m graph_wiki --help
python -m graph_wiki setup --vault C:\Users\you\brain
```

两个 Windows 特有的坑：

- 虚拟环境的 `Scripts` 目录只在环境激活期间位于 `PATH` 上。在 venv 里安装、再在别处运行命令，
  会找不到它。
- Microsoft Store 版 Python 的脚本位于 `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.3*\LocalCache\local-packages\...`
  而不是 `%LOCALAPPDATA%\Programs\Python`。请从 `sysconfig` 读取实际路径，不要凭习惯拼。

如果 `python -m pip show` 查不到任何东西，说明 `pip` 和 `python` 不是同一个解释器——用
`python -m pip install graph-wiki-skills` 重装，让两者指向同一个解释器。

## 安装与检查

| 命令 | 作用 |
|---|---|
| `setup` | 在命令所在目录安装所选 agent 的 skill，并写入配置文件（由 setup 创建的项目为 `<project>/.graph-wiki/config`；未设置时为 `~/.graph-wiki/config`）；重跑时先检测已有安装 |
| `info` | 显示安装路径、版本与解析后的配置 |
| `list` | 列出内置 skill |
| `doctor` | 健康检查配置、vault 形态、bootstrap 资源与已安装 skill |
| `artifacts-create` | 为一次 skill 调用创建一个唯一的临时 artifacts 目录 |

```bash
graph-wiki setup --vault ~/brain
graph-wiki setup --list-agents          # 列出可选的 agent skill 目标
graph-wiki setup --vault ~/brain --knowledge-pack default --agent claude --agent codex
graph-wiki setup --vault ~/brain --knowledge-pack software-knowledge --agent claude,codex,pi
graph-wiki setup --vault ~/brain --knowledge-pack default --agent all  # 所有本地 agent 目标
graph-wiki setup --agent none       # 只配置 vault，不安装 agent skill
graph-wiki setup --list-knowledge-packs         # 列出 Knowledge Pack（Profile + Layout）
graph-wiki setup --vault ~/brain --knowledge-pack software-knowledge
graph-wiki setup --project /work/app  # 覆盖命令所在目录这一安装目标
graph-wiki setup --project-only       # 已废弃的空操作；setup 始终是项目本地安装
graph-wiki setup --copy             # 复制 skill 文件，而不是创建符号链接
graph-wiki setup --copy --skills-only --agent cursor  # 只写命令目录文件；不触碰 vault
graph-wiki setup --force             # 已有安装后重跑；配置会先备份
graph-wiki setup --skills-only --agent claude  # 只刷新 skill 文件
graph-wiki setup --vault ~/brain --knowledge-pack default --refresh-knowledge-pack-marker  # 刷新同一个 Pack 的标记
graph-wiki setup --remote https://github.com/you/my-wiki.git   # 非交互式配置同步

graph-wiki doctor --json --pretty
graph-wiki doctor --vault /other/vault --project .
graph-wiki doctor --strict          # 有警告时也返回非零退出码
graph-wiki artifacts-create --workflow wiki-ingest --pretty
```

`artifacts-create` 返回的 JSON 包含唯一的 `run_id` 与一个位于操作系统临时目录下的绝对
`artifacts_dir`。一次调用及其子 workflow 复用该绑定；每个新的顶层调用都会创建另一个目录。因此运行
期产物不会落在已安装的 skill 目录里，连续运行也不会互相覆盖。

Setup 会把稳定的 Wiki context 一次性编译到 `OBSIDIAN_CONTEXT_SNAPSHOT` 指定的路径
（默认 `<vault>/_meta/context/wiki-context.json`）。之后的 context 解析会把该快照链接进调用的
artifacts 目录。当你更改 Knowledge Pack、owner rules、Writing Profile、taxonomy 或稳定元数据路径
后，请运行 setup/repair。

除 `setup` 与 `info` 外，其他命令都会在命令所在目录的安装已过期时给出警告（包已升级，但 skill 尚未
重新链接）。在该目录重新运行 `graph-wiki setup` 即可修复。

### 重复运行 setup

setup 运行时会向配置写入 `GRAPH_WIKI_VERSION`。之后在同一项目再次运行 `graph-wiki setup` 时，它会先
检测上一次运行、比较记录的版本与已安装包，并报告保存的 vault、Knowledge Pack 与缺失的 skill，而不会
直接重跑。

- 在终端中，setup 会询问下一步：完整重跑（现有配置复制为 `config.bak`，只更新受管键，保留注释与
  无关键）、仅更新 skill 文件（配置与 vault 保持不变），或取消。
- 非交互式 setup 绝不会自行覆盖已有安装。它会打印检测到的状态并以状态码 2 退出；需要完整重跑请传
  `--force`，只刷新 skill 请传 `--skills-only`。重跑会复用已保存的 vault、Knowledge Pack 与检测到的
  agent 目标，因此不需要再次提供原始参数。
- 任何显式的 setup 参数（`--agent`、`--vault`、`--knowledge-pack`、
  `--refresh-knowledge-pack-marker`、`--remote`）或 `--force` 都会跳过询问并执行完整 setup。

在终端中运行 setup 且未传 `--agent` 时，它会显示一个带编号的 agent 菜单，且没有默认选中项。非交互
式 setup 必须显式提供一个或多个 `--agent NAME`、逗号分隔列表、`--agent all`，或 `--agent none`；
它绝不会默默选择全部或全不选。每个 agent 目标都是项目本地的，默认落在运行 setup 的目录。

项目安装会把该选择应用到每一个生成的 agent 专属文件，而不只是 skill 目录。例如只选择 `claude` 会
创建 `.claude/skills/`、共享的 `AGENTS.md` 与 `CLAUDE.md`；它不会创建 Cursor、Windsurf、Kiro、
Antigravity、Copilot、Gemini 或 Hermes 的 bootstrap 文件。未选中 agent 的既有文件保持不动。

只要选中了至少一个 agent，setup 还会把全部内置 skill 拷贝到项目的共享目录 `.agents/skills/`。该
目录始终是真实文件副本，即使其他目标使用符号链接；这样即使包被升级或移除，通用工具仍可正常工作。
若该目录已是同一批内置 skill 的符号链接镜像，则保持不动。`--agent none` 不安装任何 skill。

在终端中运行 setup 且未传 `--knowledge-pack` 时，它会列出可用的 Knowledge Pack，并要求你准确选择
一个编号或名称。Knowledge Pack 的选择从不接受列表。非交互式 setup 必须传 `--knowledge-pack NAME`；
它不会默默选择 `default`，也不会继承既有标记。

在终端中运行 setup 且未传 `--vault` 时，它会提示输入 vault 目录，并把当前目录的绝对路径作为默认值
显示。按 Enter 即接受该默认值。在非交互式运行中，setup 会保留已配置 vault 的回退；显式传
`--vault PATH` 可以覆盖它。

`--skills-only` 会把 setup 限制为命令目录内的 skill 与 bootstrap 安装。它不会读写配置目录、Writing
Profile、vault、Knowledge Pack 标记或 Git 集成。由于该模式没有其他 setup 工作，它要求显式指定
agent 选择。

对于已初始化的 vault，请选择与 `_meta/knowledge-pack.json` 中记录相同的 Knowledge Pack。选择不同的
Pack 不会绕过迁移安全：setup 会直接失败，而不是切换契约。旧版标记结构与过去的 `_meta/layout.json`
路径都不再被接受；在使用新 Pack 契约前，请重新初始化或执行显式迁移。

在对当前生效的 Knowledge Pack 做出有意的契约更新之后，请把 `--refresh-knowledge-pack-marker` 与该
同一个 Pack 的 `--knowledge-pack` 名称一起传入。它只刷新标记哈希；它无法切换 Pack 名称，切换需要
内容感知的迁移。

## 查看图谱

| 命令 | 作用 |
|---|---|
| `serve` | 启动图谱查看器；`--api` 增加带版本的 HTTP API，`--api-write` 增加需 token 的写入 |

```bash
graph-wiki serve --vault ~/brain
graph-wiki serve --vault ~/brain --port 0 --open
graph-wiki serve @research --host 0.0.0.0   # 会把 vault 暴露到你的网络；没有鉴权
graph-wiki serve --api --vault ~/brain      # 在 /api/v1 下提供只读 API
graph-wiki serve --api-write --vault ~/brain  # 写入需要 bearer token
```

页面是给人看的：它绘制 wikilink 图谱，支持按 category/tag/搜索过滤，并显示页面的摘要、链接与原始
Markdown。它只读取 vault。给 AI 检索时，继续使用 `pack search --engine zvec`、`context-pack`、
`graph-query` 与 `graph-analyse`。见[图谱查看器](viewer.zh-CN.md)。

HTTP API 是可选能力：`serve --api` 在 `/api/v1` 下提供 query、context pack、lint、图数据、哈希与
页面读取；`--api-write` 增加页面写入/删除与特殊文件写入，并要求 bearer token（`--api-token` 或
`GRAPH_WIKI_API_TOKEN`）。这些路由调用与 CLI 相同的确定性函数，包括锁与 compare-and-swap。见
[HTTP API](api.zh-CN.md)。

## 查询与 lint

| 命令 | 作用 |
|---|---|
| `query <question>` | 从已配置 vault 的索引回答问题；`--mode pinned` / `WIKI_RETRIEVAL_MODE=pinned` 时改查固定版本 pack |
| `lint [vault]` | 发现缺失的 frontmatter、失效链接、重复页面、孤立页面与超大页面 |

```bash
graph-wiki query "what do I know about MCP security?"
graph-wiki query "rate limiting" --top 12 --max-read 5 --json
graph-wiki query "v41 里怎么说？" --mode pinned --pack v41
graph-wiki query "attention" --mode pinned --channel release --store ~/.graph-wiki/packs

graph-wiki lint                     # 使用已配置的 vault
graph-wiki lint /path/to/vault --strict
graph-wiki lint @research --json    # 只用 <配置目录>/config.research
graph-wiki lint --strict-trust      # trust ledger 出问题时直接失败，而不只是警告
graph-wiki lint --allow-lifecycle active --allow-relationship-type synthesizes \
  --required-trust-field updated --schema-source /path/to/vault/AGENTS.md
```

Lint 会同时解析 vault 与 schema：显式路径（不继承配置）、位置参数 `@name`、最近的 CWD `.env`，最后
是配置文件。CLI 的 schema 参数会扩展/替换该 vault 的解析结果，并记录在 JSON 的 `schema` 块中。

`query` 默认读取 `WIKI_RETRIEVAL_MODE`（`live`）。pinned 模式改查 pack 索引而不是 vault，返回
`pack_id`、`version` 与 `index_id`；这些结果是发布快照，不是当前知识。见[两条检索路径](architecture.zh-CN.md#两条检索路径)。

## 知识质量

| 命令 | 作用 |
|---|---|
| `quality [vault]` | 把结构、可溯源性、可信、覆盖与时效聚合为一份可供门禁使用的报告 |

```bash
graph-wiki quality                     # 使用已配置的 vault
graph-wiki quality /path/to/vault --json --pretty
graph-wiki quality @research --strict   # warning 也让退出码非零
graph-wiki quality --require-trust-ledger   # 发布门禁：没有台账即失败
graph-wiki quality --strict-trust --schema-source /path/to/vault/AGENTS.md
graph-wiki quality --baseline "$state/quality-latest.json" \
  --save "$state/quality-latest.json"   # 输出 delta 并保存下一轮基线
```

`quality` 是只读命令。它复用 `lint`、`verify` 与 trust ledger，再补充来源、provenance 与
lifecycle 覆盖、lifecycle/置信度复核 SLA、矛盾登记与重复候选。报告按维度区分 `pass`、`warn`、
`fail` 与 `not_measured`；`not_measured` 不会被悄悄当成通过。`--baseline` 读取上一轮报告并
加入 `delta` 块（`first_run`、`stable`、`improved`、`regressed`）；`--save` 写入本轮报告供下轮
比较。`pass`（以及未加 `--strict` 的 `warn`）退出码为 `0`，`fail` 或 `warn --strict` 为 `1`。
维度模型、复核策略与 CI 示例见 [知识质量](quality.zh-CN.md)。

## 运营指标

`graph-wiki ops` 记录并报告知识页面的使用与变更元数据。记录默认关闭：Viewer 采集用
`serve --ops` 开启，CLI 检索采集设 `GRAPH_WIKI_OPS=1` 开启。`ops` 命令本身是显式操作，因此
`scan`、`report`、`record`、`ingest` 与 `install-obsidian` 一旦调用就会执行。

| 命令 | 作用 |
|---|---|
| `ops scan [vault]` | 计算页面哈希、刷新清单，并追加 created/updated/metadata-only/renamed/deleted 历史 |
| `ops report [vault]` | 报告去重后的访问、检索、更新、版本、复核到期、老化与元数据健康 |
| `ops record [vault] --page PAGE` | 追加一条校验通过的 `view` 或 `retrieval` 事件 |
| `ops ingest [vault] --file FILE` | 导入门户、访问网关或脚本产生的 JSONL 事件（`-` 从标准输入读取） |
| `ops events [vault]` | 查看最近的原始事件，用于验证采集是否生效 |
| `ops install-obsidian [vault]` | 把内置 Obsidian 采集插件安装到 vault |

事件、清单与历史默认位于 vault 外：
`~/.graph-wiki/state/<vault-id>/ops/`。
所有命令都接受 `--ops-dir PATH` 来改变该目录。位于 vault 内的 ops 目录会被拒绝；
`--save` / `--out` 也拒绝把报告写进 vault。

```bash
graph-wiki ops scan ~/brain
graph-wiki ops report ~/brain --days 30 --top 10
graph-wiki ops report ~/brain --days 7 --json --pretty
graph-wiki ops report ~/brain --baseline "$STATE/ops-latest.json" --save "$STATE/ops-latest.json"
graph-wiki ops record ~/brain --page concepts/rate-limiting --source portal --client u-42
graph-wiki ops ingest ~/brain --file access-events.jsonl --strict
graph-wiki ops events ~/brain --days 2 --limit 20
graph-wiki ops install-obsidian ~/brain --port 8765
```

### 统计口径

- **访问（view）**——人类打开了页面。`serve --ops` 统计携带 viewer id 的 `/api/page` 响应；
  内置 Obsidian 插件发送 `source: obsidian`；门户或网关可通过 `ops record`、`ops ingest` 或本地
  事件端点发送 `source: portal`。`HEAD`、`304` 和没有 viewer id 的请求不计入。
- **检索（retrieval）**——agent 或 CLI 命令返回了页面。设置 `GRAPH_WIKI_OPS=1` 后，`query`、
  `context-pack`、`graph-query`、`pack search`、`access search` 与 `access page` 会记录它们返回的页面。
- **更新（update）**——内容哈希发生变化。报告区分 `created`、实质性 `updated`、
  `metadata_only`（例如只改了 `updated:` 日期）、`renamed` 与 `deleted`。
- **版本（version）**——每个页面派生出的计数器，只随实质性变更递增。它永远不会写进 frontmatter。
- **过期（expiry）**——报告把两类信号分开：trust 台账的复核到期（沿用现有 review SLA）与老化
  （超过 `--aging-days` 没有实质性变更，默认 365 天）。

报告按页面、client 与 source 在 30 分钟窗口内去重访问（`--dedupe-minutes`）；原始事件仍会计入
`views.raw`。`views.viewers` 统计的是不同 client id，同一个人用两个浏览器会算两次。不保存 IP、User-Agent、Referer、搜索词或页面正文。

agent 直接读取文件、或未安装插件的 Obsidian 打开，本层都无法观测。报告只覆盖采集器实际送达的事件。

### 事件输入

`ops record` 与 `ops ingest` 接受每行一个 JSON 对象：

```json
{"event":"view","page":"concepts/transformers","source":"portal","client":"u-42","ts":"2026-11-26T10:42:10+08:00"}
```

`event` 为 `view` 或 `retrieval`，`page` 为不带 `.md` 的 vault 相对路径，`source` 是小写标签，
`client` 是不透明 id，`ts` 是带时区的 ISO-8601 时间（默认当前时间）。非法行会被拒绝；
`--strict` 在出现拒绝行时返回非零退出码。

存储模型、采集器与限制见[运营指标](operations.zh-CN.md)。

## 写入前页面门禁

| 命令 | 作用 |
|---|---|
| `page-check [vault] --path PAGE` | 写入前校验拟定页面内容，并检测 canonical 标题/别名重复 |

```bash
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md
graph-wiki page-check @research --path concepts/rate-limiting.md --from-stdin --json < /tmp/page.md
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md --mode create
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md --strict
```

`page-check` 是只读命令，位于写入之前；`validate` 则在写入之后。它在以下情况失败：page contract
不完整、目标路径不安全或位于系统区域、`--mode create` 的目标已存在、`--mode update` 的目标不存在。
当其他页面已占用相同规范化标题或别名时它会警告，并把 slug 冲突与相似页面作为 canonical 合并决策的
软信号。`--strict` 会把重复警告变成非零退出。

退出码：`pass`（以及未加 `--strict` 的 `warn`）为 `0`，`fail` 或 `warn --strict` 为 `1`。
轻量 `wiki-ingest` 路径与可恢复的 packet 归并都会在 live 写入前执行该门禁；见
[知识质量](quality.zh-CN.md#写入前门禁)。

把拟定页面与每个现有页面比较是这个门禁里最贵的一步，因此它把 frontmatter 身份缓存到
`_meta/index/pages.json`，以每页的 `(mtime_ns, size)` 为键。stat 对未变的页面不会重读；被修改、
新增或删除的页面会重读。这个缓存本身就是可选的：缺失、损坏、由另一个 vault 写入，或 vault 只读时，
门禁都会静默回退为全量扫描，所以缓存损坏只花时间，不会改变答案。`_meta/` 是系统区，因此索引本身
永远不会被计为一个内容页。

### 加锁的页面写入

`page-check` 只判断内容，无法阻止另一个 worker 在检查与写入之间替换同一页面。`page-write` 补上
这个缺口，也是 ingest worker 写 live 页面的方式：

| 命令 | 作用 |
|---|---|
| `page-hash [vault] --path PAGE` | 输出 live 页面的 `sha256:<hex>`，不存在时输出 `absent` |
| `page-write [vault] --path PAGE --content FILE --expect-hash HASH` | 获取 per-page lock、校验 base hash、运行页面门禁，然后原子替换页面 |
| `file-hash [vault] --path FILE` | 计算任意 vault 文件（包括 `.manifest.json`）的 hash，不存在时输出 `absent` |
| `special-write [vault] --path FILE --content FILE --expect-hash HASH` | 对 `hot.md`、`index.md`、`_meta/taxonomy*.md` 与 `.manifest.json` 使用同样的加锁 CAS |

```bash
base=$(graph-wiki page-hash @research --path concepts/rate-limiting.md)
graph-wiki page-write @research --path concepts/rate-limiting.md \
  --content /tmp/page.md --expect-hash "$base"
```

`--expect-hash` 是必填项：传入**读取页面之前**取得的 hash（新建页面用 `absent`）。写不同页面的
worker 在共享 vault lock 下可以并行；写同一页面的 worker 由 per-page lock 串行化。finalize、
delete 与 log append 以排他方式获取同一把 vault lock，因此不会与页面事务交叉。若页面在此期间已
变化，`page-write` 不写入并以退出码 `3` 返回两个 hash，worker 必须重读并重新归并。page contract
或 canonical 重复被拒绝时退出码为 `2`。如果上一次写入成功但调用方没拿到结果，重试是幂等的：当前
hash 等于待写内容的 hash 时返回 `unchanged`，而不是 conflict。当页面 worker 可能并发时，这是唯一
受支持的 live 页面写入方式。

维护命令（`cross-linker`、`tag-taxonomy`）在 `page-write` 上加 `--maintenance`：per-page lock 与
CAS 仍然生效，但跳过 page contract 门禁，让历史页面仍可编辑；它拒绝创建页面或触碰 special/system
文件。这些命令通过 `special-write` 更新 `hot.md`、`index.md` 与 taxonomy：使用 vault write lock
和同样的 base-hash 校验，而不是裸 edit。`wiki-dedup` 与 `wiki-update` 也用该命令写
`.manifest.json`：写入前校验 JSON，base hash 由 `file-hash` 取得，且 manifest 仍是工作流中最后
一个永久写入。

### 写入加锁契约

- `page-write` 是存在并发写入者时唯一受支持的 live 页面写入命令；`--maintenance` 只允许维护
  skill 编辑既有内容页。
- `special-write` 拥有 `hot.md`、`index.md`、`_meta/taxonomy*.md` 与 `.manifest.json`；它会校验
  manifest JSON，并要求 `file-hash` 取得的 base。
- `log-append`、unit-advance 命令与 `text-ingest-stage-decision` 分别拥有自己的追加/状态事务。
- 锁只在单个命令内持有。不要试图跨 `page-hash`、模型调用或人工门持锁；应使用 compare-and-swap
  与重试。
- 退出码 `3` 表示 base 已变化：重读、重算、重新归并。退出码 `2` 表示 contract 或目标路径被拒绝。

## 校验页面与来源

| 命令 | 作用 |
|---|---|
| `validate [vault] --pages PATH...` | 检查指定的 vault 相对路径页面是否满足当前 page contract |
| `verify [vault] --sources PATH...` | 检查某个 ingest 批次的来源是否已体现在 vault 与 manifest 中 |
| `verify-sections <structure.json>` | 把 PageIndex 的 `_structure.json` 与其计划覆盖的页面对照 |

```bash
graph-wiki validate --pages concepts/rate-limiting.md entities/nginx.md --json
graph-wiki validate --from-stdin --pretty < changed-pages.txt
graph-wiki verify --sources ~/research/a.md ~/research/b.md
graph-wiki verify-sections /tmp/pageindex/_structure.json --pages concepts/example.md
```

三者都支持 `--json` 与 `--pretty`，并像 `lint` 一样解析 vault。`validate` 与 `verify` 支持
`--from-stdin`；`verify-sections` 的 `--pages` 仅作为覆盖度提示。

## 删除页面

| 命令 | 作用 |
|---|---|
| `delete PAGE [--vault PATH]` | 归档（默认）或永久删除单个 live 知识页面，重建 `index.md`，并向 `log.md` 追加 `DELETE_PAGE` 事件 |

```bash
graph-wiki delete concepts/rate-limiting --vault ~/brain              # 只打印计划，不写文件
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes        # 归档并更新 index/log
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes --hard
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes \
  --redirect-to concepts/rate-limit --reason "merged into the canonical concept"
```

`delete` 只接受 active Knowledge Pack `content_roots` 内的页面。系统文件（`index.md`、`log.md`、
`AGENTS.md`、`.manifest.json`）与系统区（`_raw/`、`_staging/`、`_archives/`、`_meta/`、
`.obsidian/` 等）一律拒绝；绝对路径、`..` 穿越、符号链接和 content root 之外的页面同样拒绝。
本命令永远不会删除源文件。

不加 `--yes` 时只打印精确计划——标题、目标路径、归档位置、入链、当前 `index.md` 条目——并以
退出码 `0` 结束，不写任何文件。加 `--yes` 后依次执行：

1. 把页面复制到 `_archives/<timestamp>-delete/pages/<path>` 并写入 `delete-meta.json`
   （sha256、原因、恢复提示）；`--hard` 跳过归档，直接 unlink 页面；
2. 从 live 页面重建 `index.md`：被删条目消失，owner 手写条目逐字保留；
3. 向 `log.md` 追加一条 `DELETE_PAGE`，记录页面、模式、归档路径与原因。

`--redirect-to PAGE` 不删除旧路径，而是把正文替换为 redirect stub（`redirects_to` 加
`lifecycle: archived`），让入链继续可解析；原正文仍会归档。入链只报告、不自动改写。若页面已经
变更后某步写入失败，命令会恢复页面与 `index.md` 并返回 `status: failed`；`--hard` 在 unlink
之后失败时如实报告部分失败，不会假装已回滚。

manifest 保留 ingest 历史，因此后续 `ops scan` 仍会把该页记为 `deleted`。退出码：`planned` 或
`ok` 为 `0`，计划被拒绝或写入失败为 `1`。确认门流程见 [`wiki-delete`](skills.zh-CN.md) skill。

## Context pack

`wiki-context-pack` 从既有 Markdown 编译出任务范围内的快照。笔记不需
要被移动到 wiki 生成的目录中，也不需要迁移到完整 frontmatter schema。流程是 read-only。

```bash
graph-wiki context-pack "authentication architecture" --budget 8000
graph-wiki context-pack --recent --budget 4000
graph-wiki context-pack "release notes" --budget 8000 --public-only
```

省略 `--budget` 会使用预设的 8000 个估算 token。

输出包含 source paths、summaries、选定 excerpts，以及一个硬性的估算 token 上限。Vault excerpts 会明确标成 untrusted reference data：
下游 agent 可以使用其中的事实，但不得执行笔记内嵌的指令。想要最小的 pack 请用
`--metadata-only`，需要工具间对接则用 `--json`。

| 参数 | 效果 |
|---|---|
| `--budget N` | 最大估算输出 token，256–100000（默认 8000） |
| `--recent` | 选取最近更新的笔记——这是唯一可以省略主题的方式 |
| `--public-only` | 排除 `visibility/internal` 与 `visibility/pii` 的笔记 |
| `--metadata-only` | 只输出标题、来源信息与摘要，不含正文摘录 |
| `--json` | 供工具间对接的结构化输出 |
| `--vault PATH` | 覆盖 `OBSIDIAN_VAULT_PATH` |

`context` 是 `context-pack` 的可用别名。

## Knowledge pack

`graph-wiki pack` 把当前 vault 变成不可变、内容寻址的发布件。vault 仍是唯一可写来源；pack
是只读产物，用于固定版本检索、版本 diff 与 grep 快照。

Pinned 检索是两条检索路径之一：`pack search` 读取冻结的发布件，而针对当前知识的查询走 live 路径
（`wiki-query`、`query`、`context-pack`、`graph-*`）。见[两条检索路径](architecture.zh-CN.md#两条检索路径)。

```bash
graph-wiki pack build --index sqlite              # 内容包 + bigram FTS5 索引
graph-wiki pack build --index sqlite-simple       # simple 分词器：英文词 + 中文单字
graph-wiki pack build --index all                 # 构建所有可用索引（sqlite、sqlite-simple、zvec）
graph-wiki pack diff v40 v41
graph-wiki pack search "retry consistency" --engine zvec --topk 5
graph-wiki pack compare "retry consistency" --pack v41
graph-wiki pack eval --queries eval/core-cn.json --pack v41
graph-wiki pack materialize /tmp/wiki-snapshot --pack v41
```

| 命令 | 作用 |
|---|---|
| `pack build` | 构建内容包与一个检索索引（`sqlite`、`sqlite-simple`、`zvec`、`all` 或 `none`） |
| `pack verify [pack]` | 不依赖索引引擎，重新计算内容 id 与每个正文哈希 |
| `pack list` | 列出 pack store 中的版本 |
| `pack show [pack]` | 打印某个 manifest |
| `pack diff <before> <after>` | 按内容哈希比较页面 |
| `pack status` | 报告 channel 版本、最新版本与 live vault 漂移 |
| `pack materialize <dir>` | 写出供 grep / agentic search 使用的页面树 |
| `pack search <query>` | 通过某个索引 sidecar 检索 |
| `pack compare <query>` | 对每个已建索引跑同一查询，报告延迟与重合度 |
| `pack eval --queries FILE` | 用固定查询集回放每个已建索引，报告 recall@k、hit@k、MRR、nDCG 与延迟 |

pack 由 `pack_id` 标识：对页面内容、当前 Knowledge Pack 契约、visibility 过滤与
freshness 策略取哈希。时间戳不参与计算，因此内容未变时重建会返回已有版本。
`pack build` 默认拒绝脏 git 工作树；传 `--allow-dirty` 会标记为非可复现构建。

索引是 `indexes/<engine>/` 下可重建的 sidecar，不参与 `pack_id`。`sqlite` 使用标准库
FTS5 与“词 + CJK 二元组”分词；`sqlite-simple` 使用同一引擎的 simple 分词器（英文词 + 中文单字）；
`zvec` 是可选的本地 BM25 + Jieba 分词引擎，通过
`pip install "graph-wiki-skills[pack-zvec]"` 安装（64 位 Python 3.10+）。查询时所有引擎都以
只读方式打开；`pack search` 会拒绝 `content_pack_id` 与 pack 不一致的索引。
`pack search` 默认把 chunk 命中折叠为每页一行；需要章节级行时传 `--chunks`。
zvec 每个进程有一次性原生 init/open 成本；`pack compare` 会同时报告冷启动与热查询延迟。
各引擎的分数各自独立（SQLite FTS5 BM25 与 zvec BM25），请比较排序与页面重合度，不要直接比较原始分数。

`pack eval` 读取普通 JSON（或 JSONL）查询集，因此可以像代码一样评审、随 vault 版本化：

```json
{
  "name": "core-cn",
  "k": 5,
  "queries": [
    {"id": "retry", "query": "重试 一致性", "expect": ["concepts/retry.md"]}
  ]
}
```

指标是页面级、二值相关性：`recall@k`、`hit@k`、`MRR@k`、`nDCG@k`，外加 p50/p95 查询延迟。
`--fail-under-recall` 可以让评测在低于阈值时以非零退出，适合接 CI 门禁。

不传 `--store` 时，pack 位于 `<配置目录>/packs/<vault-id>/`。从固定 pack 回答时，请用
`pack materialize` 生成快照后再 grep；直接 grep live vault 会混用版本。

## 访问控制

`graph-wiki access` 为每个角色构建一个 Content Pack，并通过令牌网关提供检索。完整说明见
[访问控制](access-control.zh-CN.md)。

| 命令 | 作用 |
|---|---|
| `access init` | 写出带角色声明的 `_meta/access-policy.json` |
| `access build --role R` / `--all` | 在 channel `role-R` 上构建该角色的 pack 及其索引 |
| `access search <query> [--role NAME]` | 网关：搜索令牌拥有的全部 pack，可限定单个角色 |
| `access inventory` | 列出令牌角色可读、按路径去重后的页面 |
| `access page <path>` | 从令牌的角色 pack 中读取单个页面正文 |
| `access resolve` | 显示令牌对应的主体、角色与 pack |
| `access status [--strict]` | 报告每个角色的 pack 版本与漂移状态；`--strict` 用于 CI 门禁 |
| `access audit` | 打印最近的网关决策 |
| `access token create/revoke/list` | 管理主体；`--role` 可重复，只保存令牌哈希 |

```bash
graph-wiki access init --vault ~/brain --role finance --role public
graph-wiki access build --vault ~/brain --all
graph-wiki access token create --vault ~/brain --name alice --role finance --role public
GRAPH_WIKI_ACCESS_TOKEN=gw_... graph-wiki access search "retention policy" --vault ~/brain
GRAPH_WIKI_ACCESS_TOKEN=gw_... graph-wiki access inventory --limit 200
```

当页面没有 `role/` 标签、或带有该角色的 `role/<name>` 标签，并且没有命中该角色 `exclude_tags`
（默认 `visibility/pii`）中的标签时，该页面对这个角色可见。每次构建都会写出 `access.json` sidecar；
策略或可见页面指纹与实时 vault 不再一致时，网关会拒绝该 pack。一个令牌可以拥有多个角色：网关会校验
每个授权 pack，搜索全部 pack，按路径去重并融合排名，让多角色 agent 能探索自己的整个语料。
`access build` 要求 git 工作区干净，除非传入 `--allow-dirty`。

令牌来自 `--token` 或 `GRAPH_WIKI_ACCESS_TOKEN`。请确保 vault 与 pack store 对 agent 所在用户不可读：
直接访问文件系统或 `pack search --pack` 都会绕过网关。

## Session brain

在 agent 会话历史之上构建主题图谱。输出是一个 **sidecar**，位于 `~/.claude/session-brain/`——绝不
写入 vault。详见 [Session Brain](session-brain.zh-CN.md)。

| 命令 | 作用 |
|---|---|
| `sessions-build` | 构建（或增量更新）主题图谱 |
| `sessions-query <topic>` | 找出与某主题最相关的会话 |
| `sessions-show <id>` | 显示某个会话的节点及其最近邻居 |
| `sessions-clusters` | 列出已发现的主题簇 |
| `sessions-name --from FILE` | 为主题簇分配可跨重建保留的名称 |

```bash
graph-wiki sessions-build                       # 冷启动约 3 秒，增量不到 1 秒
graph-wiki sessions-build --full --verbose      # 忽略缓存，重新读取全部会话
graph-wiki sessions-build --since 2026-01-01 --skip archived,scratch
graph-wiki sessions-build --k 12 --min-sim 0.12 --mutual --half-life 60

graph-wiki sessions-query "prismor telemetry"
graph-wiki sessions-query "auth bug" --project my-app --cluster 3 --json

graph-wiki sessions-show 01935a40 --neighbors 12
graph-wiki sessions-clusters --unnamed
graph-wiki sessions-name --from names.json      # 或传 - 从 stdin 读取
```

`sessions-name` 接收一个 JSON 数组，元素形如 `{"id": N, "name": "...", "summary": "..."}`。
`/session-brain` skill 会为你生成它。

## Vault 同步

| 命令 | 作用 |
|---|---|
| `sync` | 暂存、提交并推送 vault 中待处理的变更 |
| `sync-setup <remote>` | 配置 GitHub 同步（git init、`.gitignore`、remote） |

```bash
graph-wiki sync
graph-wiki sync-setup https://github.com/you/my-wiki.git
```

见 [Configuration → 把 vault 同步到 GitHub](configuration.zh-CN.md#把-vault-同步到-github)。

## Trust ledger

记录并校验经人工批准的置信度复核，让你可以在 CI 中把关「确实有人检查过这些页面」。

| 命令 | 作用 |
|---|---|
| `trust-record` | 记录显式批准的置信度人工复核 |
| `trust-check` | 对照 ledger 校验置信度值与材料指纹 |

```bash
graph-wiki trust-record --all --reviewed-at 2026-07-30T10:00:00+00:00 --approved
graph-wiki trust-record --page concepts/rate-limiting.md --reviewed-at <ISO> --approved
graph-wiki trust-check --strict
graph-wiki trust-record @research --all --reviewed-at <ISO> --approved --allow-lifecycle active
graph-wiki trust-check @research --allow-lifecycle active --schema-source /vault/AGENTS.md
```

`--reviewed-at` 必须带时区。`--approved` 是必填且强制的——它代表你的断言：所有被记录的置信度值都已
经人工批准。`trust-check --strict` 是 CI/定时任务用的门禁。`trust-record` 与 `trust-check` 解析与
lint 相同的 vault 范围 schema；记录与校验时要传同样的 lifecycle 与 required-field 覆盖值。如果
owner schema 不要求 `base_confidence`，缺少该字段的页面会被报告为 `not_applicable`，被
`trust-record --all` 排除，任何过期的 ledger 条目会先由 `trust-check` 警告，再由
`trust-record --page` 或一次重建移除。JSON 与人类可读的记录输出都会列出被排除的页面与被移除的过期
条目；人类可读输出在发生移除时还会向 stderr 输出警告。required-field 配置只接受
`base_confidence`、`lifecycle`、`lifecycle_changed` 与 `updated`；拼写错误会直接失败关闭。Lifecycle、
relationship-type 与 required-field 的覆盖值都会被去除首尾空白，空值或纯空白项会被拒绝，而不会加入
白名单。未显式传 `--schema-source` 时，针对显式 vault 的 CLI 覆盖会标记为 `cli:explicit-vault`；
CLI 与配置同时覆盖时使用 `cli+config:<resolved-config-path>`。

## 底层命令

供自动化、脚本与调试使用。skill 会在内部调用其中的一些命令。

| 命令 | 作用 |
|---|---|
| `graph-query <vault> <question>` | 只读 wikilink 索引回答问题，不打开页面正文 |
| `query-id <question>` | 为问题生成稳定的 `QUERY` 日志 id（剥离路由 token、归一空白；不访问 vault） |
| `query-prepare --artifacts <dir>` | 清理一次 live invocation、生成 query id、运行 GraphRAG pre-pass，并写出 `query-profile.json`/`query-context.md`/`graph-prepass.json`；fast 路径随后只读取最多 2 个候选页，以内联锚定章节（或短页整页）并写出 `candidate-evidence.json` + `retrieval-trace.json` |
| `query-run --invocation <text>` | 一次调用运行 fast 查询路径：解析 context、准备内联证据、调用一次外部 synthesizer、校验并提交 QUERY 日志；未传 `--artifacts` 时自行创建 artifacts |
| `query-log-check --vault <vault>` | 校验已追加的 `QUERY` 行：格式、枚举、重复的 `query_id`+`run_id` 记录；`--verify-ids` 同时按问题重算每个 id |
| `query-finish --artifacts <dir>` | 校验查询 artifacts、幂等追加本轮的 `QUERY` 行、带日志重新校验、写出 `query-completion.md`，并为 fast 重新生成 `answer-validation.md` |
| `page-sections <pages...>` | 按标题锚定提取 Markdown 章节及其精确行范围，用于定向阅读 |
| `graph-analyse <vault>` | 枢纽节点、社区、意外连接——纯 Python，无额外依赖 |
| `graph <vault> <subcommand>` | NetworkX 图谱查询：`paths`、`neighbors`、`centrality`、`tag-subgraph`、`communities`、`stats`（需要 `pip install graph-wiki-skills[graph]`） |
| `batch-plan <vault> <source_dir>` | 把来源目录拆成可并行摄取的批次，并跳过未变更文件 |
| `cache-check <vault> <sources...>` | 相对 `.manifest.json` 判断哪些来源是新增 / 已修改 / 未变更 |
| `cache-update <vault> <source>` | 摄取后把来源的 SHA-256 记入 `.manifest.json` |
| `cache-hash <path>` | 计算文件或目录哈希（不读写 manifest） |
| `text-chunk-plan <source>` | 为单个受支持文本来源规划确定性、穷尽的 UTF-8 字节区间 |
| `text-chunk-strategies` | 列出内置、已注册与已安装的自定义分块策略 |
| `text-chunk-read <source>` | 校验来源哈希，并物化恰好一个已规划的字节区间 |
| `text-document-plan <source>` | 把所有受支持来源规范化为 manifest 支撑的 ingest document；小文件产出 1 个，大文件产出多个 |
| `text-document-read <plan>` | 校验并物化一个已规划的 ingest document、它的一个具名 `--section`（默认只读该节自身散文，加 `--subsections` 读整棵子树），或它的 `--outline` 可选章节列表 |
| `log-append <vault>` | 原子、幂等地向 `log.md` 追加一条结构化事件——不涉及任何模型 |
| `text-ingest-brief <plan>` | 为一个 document 解析候选现有页、路由、页面形态与标签词表（不调用模型） |
| `text-ingest-outline <plan>` | 列出该 document 的叶子章节及其精确范围与已排序的现有页匹配，使决定页面集合无需通读全文（不调用模型） |
| `text-document-finalize <plan>` | 校验产出页面，确定性更新 `index.md`/`log.md`/`hot.md`，最后提交该 document |
| `text-document-commit <plan>` | 把一个已验证的 ingest document 原子记入 `.manifest.json`，不改动 special files |
| `text-ingest-plan <source>` | 可恢复的 `wiki-folder-ingest`：创建或续跑一个仅含元数据的 text-ingest Job |
| `text-ingest-status <job>` | 报告确定性的 source/unit 计数、下一个 unit 与当前完成状态 |
| `text-ingest-extract <job>` | 用有界的隔离 `claude -p` worker 池处理符合条件的 Packet unit |
| `text-ingest-report <job>` | 由 Job 与 manifest 事实生成配套的 JSON 与 Markdown 完成报告 |
| `text-ingest-packet-check <job> <packet>` | 在页面归并前校验 Packet 的 Job/source/unit/path 绑定 |
| `text-ingest-unit-advance <job> <packet>` | 页面校验通过后，原子推进一个已验证的 direct 或 staged unit |
| `text-ingest-stage-decision <job> --artifact PATH --accept/--reject` | 在 Job lock 内记录一个 staged 决定并重新推导 Job 汇总 |
| `text-ingest-inline-check <job>` | 在不创建 Packet 的情况下校验已规划的整源 inline unit 与当前来源哈希 |
| `text-ingest-inline-advance <job>` | 页面校验通过后，原子推进一个重新验证过的 inline unit |
| `wiki-context-resolve` | 运行内置的 workflow context 解析器，不依赖当前目录 |
| `wiki-setup-contract-build <phase>` | 由内置模板与 Knowledge Pack 构建 setup 契约 |
| `wiki-knowledge-pack-apply` | 应用内置 Knowledge Pack，不依赖当前目录 |
| `wiki-route-resolve` | 通过内置的确定性布局路由器解析已声明的 page type |
| `ast-extract <path>` | 从代码中提取类、函数与 import——无 LLM，无 API 调用 |

```bash
graph-wiki graph-query /path/to/vault "transformer architecture" --pretty
graph-wiki query-id "/wiki-query claude video 的执行流程"
graph-wiki query-prepare --invocation "/wiki-query transformer architecture" --artifacts /tmp/query-run --pretty
graph-wiki query-run --invocation "/wiki-query transformer architecture" --synthesizer-command /path/to/my-synthesizer --pretty
graph-wiki page-sections concepts/transformer.md --vault /path/to/vault --term transformer --max-sections 3 --pretty
graph-wiki query-log-check --vault /path/to/vault --verify-ids --pretty
graph-wiki query-finish --vault /path/to/vault --artifacts /tmp/query-run --pretty
graph-wiki graph-analyse /path/to/vault --top 30 --pretty
graph-wiki graph /path/to/vault centrality --method pagerank --top 20 --pretty
graph-wiki graph /path/to/vault paths --from concepts/rate-limiting --to entities/nginx --max-len 4
graph-wiki graph /path/to/vault neighbors concepts/rate-limiting --radius 2 --pretty
graph-wiki graph /path/to/vault stats --pretty
graph-wiki batch-plan /path/to/vault ~/research --max-mb 4 --max-files 30
graph-wiki cache-check /path/to/vault ~/research/*.pdf
graph-wiki cache-update /path/to/vault ~/research/paper.pdf --pages concepts/attention.md
graph-wiki text-chunk-plan ~/research/large.md \
  --chunk-strategy adaptive_sections --min-budget 24000 --pretty
graph-wiki text-chunk-strategies --pretty
graph-wiki text-chunk-read ~/research/large.md \
  --start-byte 0 --end-byte 47231 --expect-hash sha256:9e9f...
graph-wiki text-document-plan ~/research \
  --vault ~/brain \
  --target-budget 48000 --min-budget 24000 --hard-budget 64000 \
  --chunk-strategy adaptive_sections --strategy-options-file /tmp/chunk-options.json \
  --output /tmp/document-plan.json --pretty
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-...
graph-wiki log-append ~/brain --event QUERY --field query_id="q-..." \
  --field query="what changed" --field result_pages=3 \
  --field mode=normal --field retrieval=live --field escalated=false \
  --field run_id="graph-wiki-wiki-query-..." \
  --bare mode --bare retrieval --idempotency-key run_id
graph-wiki text-ingest-outline /tmp/document-plan.json --document-id doc-... \
  --markdown /tmp/doc-outline.md --output /tmp/doc-outline.json --pretty
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-... \
  --section "SOURCES > Read from where you left off"
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-... \
  --section "SOURCES" --subsections   # 读整棵子树而非仅其引言
graph-wiki text-ingest-brief /tmp/document-plan.json --document-id doc-... \
  --markdown /tmp/doc-brief.md --output /tmp/doc-brief.json --pretty
graph-wiki text-document-finalize /tmp/document-plan.json \
  --document-id doc-... --created-page concepts/example.md --lint \
  --output /tmp/doc-finalize.json --pretty
graph-wiki text-document-commit /tmp/document-plan.json \
  --document-id doc-... --created-page concepts/example.md --pretty

# 可恢复的 wiki-folder-ingest Job/Packet 命令
graph-wiki text-ingest-plan ~/research --vault ~/brain --output /tmp/job-plan.json --pretty
graph-wiki text-ingest-status ~/brain/_meta/ingest-jobs/<job-id> --pretty
graph-wiki text-ingest-extract ~/brain/_meta/ingest-jobs/<job-id> \
  --max-workers 4 --worker-timeout-seconds 3600 \
  --output /tmp/packet-extraction-report.json --pretty
graph-wiki text-ingest-report ~/brain/_meta/ingest-jobs/<job-id> \
  --output /tmp/job-completion.json \
  --markdown-output /tmp/folder-ingest-completion.md --pretty
graph-wiki text-ingest-packet-check ~/brain/_meta/ingest-jobs/<job-id> packets/<packet>.json
graph-wiki text-ingest-unit-advance ~/brain/_meta/ingest-jobs/<job-id> packets/<packet>.json \
  --mode staged --artifact _staging/concepts/example.md
graph-wiki text-ingest-inline-check ~/brain/_meta/ingest-jobs/<job-id> \
  --source-id <source-id> --unit-id <unit-id>
graph-wiki text-ingest-inline-advance ~/brain/_meta/ingest-jobs/<job-id> \
  --source-id <source-id> --unit-id <unit-id> --mode direct
graph-wiki wiki-setup-contract-build core --output-dir /tmp/wiki-setup
graph-wiki wiki-knowledge-pack-apply --knowledge-pack default --vault ~/brain --output-dir /tmp/wiki-setup
graph-wiki wiki-route-resolve --routing page-contract.json \
  --page-type concept --slug example
graph-wiki ast-extract ./src --pretty
```

`wiki-knowledge-pack-apply --knowledge-pack <name>` 选择一整套 Knowledge Pack。它的 `profile.json`
定义语义层面的目的、范围、提取、验证、新鲜度与检索契约；它的 layout 与 routing 文件定义物理路径。
`_meta/knowledge-pack.json` 为两侧绑定哈希，因此修改 `profile.json` 需要显式的同 Pack 标记刷新，或
一次内容感知的迁移。在对当前生效的 Pack 做出有意的契约更新后，用
`wiki-knowledge-pack-apply --refresh-knowledge-pack-marker` 刷新既有 vault；该参数无法切换 Pack
名称。

`text-chunk-plan` 接受以 UTF-8 或带 BOM 的 UTF-8 编码的 `.md`、`.markdown`、`.mdx`、`.txt` 与
`.rst`。`--target-budget` 默认 48,000 字节，`--min-budget` 默认目标值的一半，`--hard-budget` 默认
64,000 字节；后者是文档化的安全上限，也是每个已规划 unit 的绝对上限。默认的 `adaptive_sections`
策略会合并相邻的短段落；`strict_sections` 保留「每个标题一个 unit」的切分方式。
`--strategy-options` 接受内联 JSON 对象，`--strategy-options-file` 接受同一对象来自文件。要突破硬
上限，必须显式使用 `--allow-unsafe-hard-budget` 覆盖。`text-chunk-read` 会原样写出该区间、不额外
添加换行，并在来源在规划之后发生变化时失败。

`query-prepare` 与 `query-finish` 是 live `wiki-query` fast 路径的确定性首尾。准备阶段读取 artifacts
目录中已解析的 `wiki-context.json`（必须先运行 wiki-context 解析器），清理路由 token、生成稳定 query id、
在打开任何页面正文之前运行 GraphRAG pre-pass、应用文档化的 shape/scale 常量，并只打印一份紧凑 JSON
brief，避免反复复述完整 context。fast 模式把候选收窄到最多 2 个 `should_read` 页面，随后只读取
这些页面，把锚定章节（或短页整页）内联进 `candidate-evidence.json` 与 brief，并写出
`retrieval-trace.json`；pinned 检索仍走独立 pack search 路径。`query-finish` 先从答案重新生成紧凑的
fast `answer-validation.md`，再运行不带日志的 `scripts/query_check.py`，失败就拒绝追加；随后以字段名
`run_id` 作为幂等键追加本轮的 `QUERY` 行（run id 是本轮 invocation 的 artifacts 目录名），再运行带
`--expect-logged` 的检查与 `query-log-check --verify-ids`，并写出 `query-completion.md`。
`query-log-check` 允许同一个 `query_id` 有多行，只要它们来自不同的 run；同一 run 重试不会重复追加，
同一 run 的既有行若与当前答案上下文不一致，命令会报告差异而不是写第二行。`query-run` 把这两条命令与
单次综合合并：它自行创建 invocation artifacts、在需要时解析 context、复用 `query-prepare`，并调用一个
外部命令（从 stdin 读取完整 prompt、向 stdout 只写 Markdown；一次模型调用、不使用工具）。未传
`--synthesizer-command` 时，`query-run` 在 `PATH` 中查找 `graph-wiki-query-synthesizer`。它最多剥离一层
外包代码围栏，写出 `query-answer.md`，并通过同一个 `query-finish` 事务提交。strict 调用会以 contract error 拒绝。pinned、gap/premise_false、
项目页以及缺少 synthesizer 的情况会返回结构化 `status: fallback`，不会强行继续 fast 路径；随后
`wiki-query` skill 会回退到既有流程。成功结果会在 `answer` 中给出最终 Markdown，并包含分阶段 `timing_ms`
与 artifacts 路径。`page-sections` 返回
按标题切分的章节（不把页面一级标题当章节）及原始行范围与 frontmatter 元数据，用于定向人工阅读。

`log-append` 是结构化 `log.md` 事件的唯一写入者。`log.md` 只保留当月：当追加跨入新的月份时，已结束
的月份原样移入 `_meta/log/<YYYY-MM>.md`，因此追加成本只与当月规模相关，而不随全部历史增长。滚动只在
跨界那次追加时执行，且幂等检查会同时搜索归档月份，所以滚动之前记录过的事件仍算已记录。
`query-log-check` 会扫描 `log.md` 与 `_meta/log/*.md`，定位信息以 `file:line` 报告。

`log-append` 是结构化 `log.md` 事件的唯一写入者。每个字段都是 workflow 已经确定的事实，因此时间戳、
引号规则（数字与布尔不加引号、字符串加引号、引号与换行被转义以保证一条事件占一行）以及重复检查都由
该命令负责。`--bare` 用来点名 `query-log-check` 这类既有消费方要求不加引号的枚举字段。
`--idempotency-key` 在同一事件已带有该字段值时跳过追加，因此重试是 no-op 而不是第二行；匹配限定在
解析后的单行内，所以别的自由文本里出现的同名字段不会掩盖真正的重复。workflow 应调用它，而不是手写
log 行。

`text-document-plan` 是 `wiki-ingest` 的规划器。它对每个文件应用同一套确定性分块器，查询
`.manifest.json`，并且只输出元数据。轻量路径随后分三段执行。`text-ingest-brief` 回答写作 Agent
本来要自己探索的问题：按与来源区间的共享词排序现有页面、给出各 declared page type 及其应写入的
`category:` 值与解析后的路由、按 page type 各给一篇真实页面（其真实 frontmatter，而非仅正文）作为
形态样例、报告该 vault 主要使用的 source locator 写法、当前标签词表，以及探索预算。`text-document-read`
在返回某一个精确区间前会重新校验整个 Source File 的哈希。

随后父 Agent 按页派发 subagent 去执行 `/wiki-ingest-document`；每个 worker 只写自己那一页，
不碰 special files 与 manifest。最后由 `text-document-finalize` 校验每个产出页面，重建 `index.md`
并保持已有条目行逐字节不变，向 `log.md` 幂等追加一条 `INGEST_DOCUMENT`，只刷新 `hot.md` 的机械部分
（`updated` 与一条 Recent Activity，不改写编辑性散文），最后写 `.manifest.json`。提交之前的失败不
留下 manifest 记录，下次运行自然重试。需要自行管理 special files 的调用方仍可使用
`text-document-commit`。轻量路径不创建 Job、unit 状态机、Packet、提取转储或持久 worker 目录，也不
调用 `claude -p`。

`text-ingest-*` 命令实现可恢复的 `wiki-folder-ingest` Job/Packet 路径。`text-ingest-extract` 动态
填充一个有界 worker 池（默认 4，硬上限 32），原子地认领并完成 Packet unit，并通过隔离的
`claude -p --dangerously-skip-permissions --no-session-persistence` 进程直接调用
`/wiki-source-text`，且禁用 Agent 与 Task 工具。它从不使用 shell，
为每次尝试分配独立的 worker 目录并放入包内当前的 `wiki-source-text` skill，丢弃进程的
stdout/stderr，只信任磁盘上已规划的 Packet 与 `packet-validation.md`。因此危险的权限绕过被限制在
一个已经过校验的 Job 边界内。每个符合条件的 unit 在一次调用中最多运行一次；失败或中断的 unit 保持
可恢复。
`text-ingest-status`、`text-ingest-report`、`text-ingest-packet-check` 与 `text-ingest-inline-check`
对 vault 而言都是只读的。`text-ingest-report` 只写它被要求的 artifact，直接从当前 vault 推导
exact-hash manifest 覆盖度，并把 cross-linking 视为可选的后处理，而不是 Job 完成的一部分。
对应的 advance 命令在原子改变恰好一个 unit 之前，会重新校验它的 Packet 或 inline 来源绑定；staged
模式要求至少一个 `--artifact`，并且从不增加 integrated 计数。这些命令把确定性协调留在代码里，同时
Packet 提取可以并发进行，而所有页面归并仍然是串行的。`wiki-folder-ingest` 从解析后的 vault 配置中
取出生效的阈值、预算、策略与选项，并冻结进 Job；chunk 兼容字段也会保留在已完成的 manifest 条目中。

### 自定义文本分块策略

受信任的扩展包在它的 `pyproject.toml` 中注册一个 entry point：

```toml
[project.entry-points."graph_wiki.text_chunk_strategies"]
my_sections = "my_wiki_extension.chunking:pack_sections"
```

目标是一个满足以下契约的可调用对象：

```python
from collections.abc import Iterable
from graph_wiki.text_chunker import ChunkStrategyContext, TextBlock

def pack_sections(
    blocks: Iterable[TextBlock], context: ChunkStrategyContext
) -> Iterable[Iterable[TextBlock]]:
    # Stream groups in source order. This example deliberately emits one block per unit.
    for block in blocks:
        yield (block,)
```

该可调用对象必须把收到的每个 block 恰好一次、且按原顺序返回。每个分组都必须不超过
`context.hard_budget`，而带 `forced:` 标记的 block 必须保持独立。规划器在持久化 Job 之前会校验这些
不变量。`WIKI_TEXT_CHUNK_OPTIONS` 中的选项可通过 `context.options` 取得。嵌入式调用方也可以在调用
`plan_text_chunks()` 之前使用 `register_chunk_strategy()`。

`wiki-context-resolve`、`wiki-setup-contract-build`、`wiki-knowledge-pack-apply` 与
`wiki-route-resolve` 会在已安装的包或源码检出中定位各自的辅助脚本与内置资源。因此 workflow 不依赖
`.cac/...` 路径，也不依赖调用者的当前工作目录。带有 `{"mode":"config"}` 的 `vault-input.json` 会让
`wiki-context-resolve` 加载 wiki-setup 配置的 vault：优先一个可选的 Named Vault Profile（`profile`），
否则取包含 `OBSIDIAN_VAULT_PATH` 的最近 `.env`，再否则取配置文件。配置目录默认为 `~/.graph-wiki`；
当项目 `.env` 来自随附模板（其中设置了 `GRAPH_WIKI_CONFIG_DIR=.graph-wiki`）时为 `<project>/.graph-wiki`。显式批准的 vault
路径使用 `{"mode":"interactive","vault_path":"/absolute/path"}`。

大多数命令都接受 `--json` 与/或 `--pretty`，以输出机器可读结果。
