---
name: wiki-ingest
description: >
  轻量摄取本地 UTF-8 文本：将每个文件统一规划为独立 ingest documents，并在 fresh sessions
  中直接归并到 Graph Wiki。用于明确要求轻量、无 Job/Packet 的 ingest；小文档一个 document，
  大文档多个 documents。需要 staged review 或 Job 级恢复时使用 wiki-folder-ingest。
---

# Wiki Ingest

所有支持的源文件通过同一个 chunker 标准化为 ingest documents：文件大小只影响 document 数量，
不改变执行协议。每个 pending document 使用独立模型上下文直接更新 Wiki，验证成功后才在
`.manifest.json` 登记完成。

本 skill 不依赖 workflow，也不创建 Job、unit 状态机、Packet、extraction dump 或 source-body
中间文档。document 是独立执行输入，但不是 Wiki 页面边界；页面仍按 canonical topic
existing-first 归并。

执行分为三段固定职责，模型只出现在第二段：

| 段 | 谁做 | 做什么 |
|---|---|---|
| brief | 确定性 CLI | 候选页、路由、页面样例、词表 |
| write | 每个页面一个 fresh subagent | 只写页面，不碰 special files |
| finalize | 确定性 CLI | index/log/hot + manifest 原子提交 |

## Runtime artifacts

每次顶层 invocation 先运行 `graph-wiki artifacts-create --workflow wiki-ingest`，从 JSON
绑定本次唯一 `run_id` 和绝对 `artifacts_dir`。同一次执行的 context、plan、subagents 和重试复用
该绑定，并把两个值显式传给 `wiki-context`；新的 invocation 必须重新创建，禁止复用 `latest` 或
上一次目录。所有 `<artifacts-dir>` 都替换为该绝对路径，不得把运行产物写进 skill 安装目录、源码
目录或 vault。

## Resolve context

执行 `wiki-context`，遵循其 Config Resolution Protocol 解析 canonical vault。传入用户 invocation
与 source CWD，并严格区分 config keys 和 optional reads。

`requested_keys` 只包含真实配置键：

- `OBSIDIAN_VAULT_PATH`
- `WIKI_STAGED_WRITES`
- `OBSIDIAN_LINK_FORMAT`
- `WIKI_TEXT_CHUNK_TARGET_BYTES`
- `WIKI_TEXT_CHUNK_HARD_MAX_BYTES`
- `WIKI_TEXT_CHUNK_MIN_BYTES`
- `WIKI_TEXT_CHUNK_STRATEGY`
- `WIKI_TEXT_CHUNK_OPTIONS`

`optional_reads` 包含：owner `AGENTS.md`、taxonomy、index、manifest、active knowledge pack、writing
profile；`setup_mode` 设为 `false`。`active_knowledge_pack`、`link_format` 和 `taxonomy` 是 resolved
field/optional metadata 名称，不是配置键，绝不能放进 `requested_keys`。

从 `<artifacts-dir>/wiki-context.json` 读取 top-level `write_mode`、`link_format` 和
`optional_metadata.active_knowledge_pack`。开始 plan 前确认 active Knowledge Pack `status` 是
`matched` 并带 frozen hashes；缺失或 stale 时停止并建议运行 `wiki-setup` repair。

轻量模式只执行 direct writes；若 resolved write mode 是 staged，停止并建议改用
`wiki-folder-ingest`。

**不要**为了确认这些字段而逐个 `cat` 或 `python3 -c print(keys)`：字段名与位置就是上面写的这些，
一次读取完整 JSON 即可。

## Plan ingest documents

运行确定性 Python CLI：

```bash
graph-wiki text-document-plan "<source-root>" \
  --vault "<canonical-vault>" \
  --target-budget "<text_chunking.target_bytes>" \
  --min-budget "<text_chunking.min_bytes>" \
  --hard-budget "<text_chunking.hard_max_bytes>" \
  --chunk-strategy "<text_chunking.strategy>" \
  --strategy-options-file "<artifacts-dir>/text-chunk-options.json" \
  --output "<artifacts-dir>/document-plan.json" \
  --pretty
```

CLI 独占 discovery、UTF-8 校验、分片、stable document identity 和 manifest 去重。计划只含
source path/hash、heading 和 line/byte range。下面命令的参数不要再用 `--help` 探测——本文已给全：

- `text-document-read <plan> --document-id <id> [--section "<selector>" | --outline]`
- `text-ingest-outline <plan> --document-id <id> --markdown <file> --output <file> --pretty`
- `text-ingest-brief <plan> --document-id <id> --markdown <file> --output <file> --pretty`
- `text-document-finalize <plan> --document-id <id> --created-page <path> --updated-page <path> [--lint] --output <file> --pretty`
- `wiki-route-resolve --routing <context.json> --page-type <type> --slug <slug>`
- `page-check <vault> --path <target> --content <file> --json`

核对计划版本、vault、完整范围覆盖、document id 唯一性与 pending/unchanged 计数，并确认没有在
vault 中产生 `_meta/ingest-jobs`、Packet 或 source-body artifact。`pending=0` 时直接报告 unchanged
并结束，不要重复摄取。

## Plan the page set from the outline

不要为了决定「要写几页」而通读整篇正文。先取确定性 outline：

```bash
graph-wiki text-ingest-outline "<plan.json>" \
  --document-id "<document-id>" \
  --markdown "<artifacts-dir>/<document-id>-outline.md" \
  --output "<artifacts-dir>/<document-id>-outline.json" \
  --pretty
```

outline 列出每个**自身有正文的章节**的标题路径、行/字节范围、大小，以及该节与现有页的排名匹配。
叶子章节列出全部正文；有子章节的容器只列它**自己的引言**（不含子章节），因此把父章节与其子章节
分给不同 worker 也不会重复读到同一段。

`coverage.uncovered_ranges` 会点名任何选择器都覆盖不到的字节区间。它应当是空的，或只含 H1 标题
与来源头；若出现大段未覆盖正文，说明 outline 有缺口，先停下核对，不要带着缺失继续分配页面。

它**不给页面数**——页面集合是编辑判断。你读完 outline 后自己决定「并入哪几页、新建哪几页」，并给
每个保留的页面记下它对应的 chapter selector。

## Brief each document

对每个 pending document，再取确定性 brief，补齐页面形态与词表：

```bash
graph-wiki text-ingest-brief "<plan.json>" \
  --document-id "<document-id>" \
  --markdown "<artifacts-dir>/<document-id>-brief.md" \
  --output "<artifacts-dir>/<document-id>-brief.json" \
  --pretty
```

`<document-id>-brief.md` 已经包含：候选现有页（按共享词排序，带标题、摘要、小节）、declared page
types 到路径的完整路由表、每个 category 一篇真实页面样例、受控 tag 词表，以及探索预算。

**读这份 brief，不要再去 grep vault、不要 ls 目录、不要翻其他页面确认格式。** brief 未覆盖的内容
才允许探索，上限 3 次 tool call。

## Write pages

父 Agent 按 brief 中候选页的结论决定「并入哪几页、新建哪几页」，然后**每页派发一次独立
subagent**（`subagent_type=general-purpose`），prompt 只含 brief 路径、一个目标页面路径、
document binding：

```text
/wiki-ingest-document {"brief_path":"<...>-brief.md","plan_path":"<absolute document-plan.json>","document_id":"<document-id>","wiki_context_path":"<absolute wiki-context.json>","target_page":"<vault-relative path>","section":"<chapter selector>"}
```

`section` 是该页面依据的章节选择器（outline 里的 `selector`）。worker 用
`text-document-read --section "<section>"` 只读自己那一段，而不是整篇 document——这是把 worker
输入从整篇压到单节、并让页面与其证据一一对应的关键。同一章节被多页引用时才共享。


不同目标页面之间没有依赖，可以并行派发；**同一个 canonical 页面只能有一个写入者**。并发写入同一
页面由 `page-write` 的 per-page lock + base-hash 比较串行化：后写者收到 conflict 后必须重读并重新
归并，不能盲写。若宿主限制并行度则串行，不要放弃 subagent 改用一个长会话。每个 subagent 都是独立
短上下文，只写自己那一页，**不更新 index.md / log.md / hot.md**，也不碰 manifest。

不得使用 `claude -p`、shell worker 或嵌套 subagent；worker skill 本身也不得再派生 subagent。
若当前会话的 delegation depth 已耗尽而无法派发 subagent，允许 inline 逐页写，但必须仍然每页
单独聚焦、并且只在 finalize 段结束时一次性提交。

## Finalize

所有页面写完后，**只调用一次** CLI 完成 special files 与 manifest：

```bash
graph-wiki text-document-finalize "<plan.json>" \
  --document-id "<document-id>" \
  --created-page "<vault-relative-page>" \
  --updated-page "<vault-relative-page>" \
  --lint \
  --output "<artifacts-dir>/<document-id>-finalize.json" \
  --pretty
```

该命令会：逐页重跑契约校验（失败即中止、不写 manifest）→ 重建 `index.md` 并保留已有条目原文 →
幂等追加一条 `INGEST_DOCUMENT` 到 `log.md` → 刷新 `hot.md` 的 `updated` 与 Recent Activity →
最后原子写 `.manifest.json`。

**禁止**手工 edit `index.md`、`log.md`、`hot.md` 或 `.manifest.json`。`hot.md` 的 Active Threads 与
Key Takeaways 是编辑判断，本命令不改写；需要更新它们时由父 Agent 单独 edit 那一段散文，不要用
脚本拼。

失败 worker 不写 document record，下次 invocation 自然重试。不要因为 document 独立而机械创建
一 document 一页面。

## Report

依据 `document-plan.json`、finalize 输出和 permanent manifest 报告 source/document 总数、
manifest skipped、complete、failed、created/updated pages 与失败 document ids。只有所有 pending
documents 均有 exact-binding complete record 才报告完成。事实一致后输出
`<promise>done</promise>`。
