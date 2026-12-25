---
name: wiki-query
description: "只读查询 compiled Graph Wiki；默认 fast 路径由单次 query-run runtime 完成 context/query-prepare/证据内联/一次外部 synthesizer 综合/确定性校验/QUERY 日志，显式 --strict 才启用完整证据链与独立审计；按 GraphRAG、索引、QMD、局部正文与多跳 typed graph 渐进检索"
---

# wiki-query

此 skill 是 `workflows/wiki-query.yaml` 的 Agent Skill 格式投影；workflow 是行为事实来源，本文件把其字段渲染为可直接执行的 Markdown 指令。

<!-- BEGIN GENERATED SKILL INSTRUCTIONS -->

## 执行规则

按下列步骤和流程控制执行。每个步骤只读取其声明的输入，只产生其声明的产出；执行与独立验收分开进行。修改行为时先编辑权威 workflow，再运行 `python tools/sync_workflow_skills.py`。

- 自动重置：开启。

## 运行产物隔离

进入本 skill 时先绑定本次 invocation 的 `run_id` 与绝对 `artifacts_dir`。若父 workflow 已传入这两个值，原样继承；若本 skill 的某个步骤明确说明它会在一次调用内创建并返回 `run_id` 与 `artifacts_dir`，按该步骤说明执行并直接绑定其返回值；否则运行 `graph-wiki artifacts-create --workflow wiki-query`，解析其 JSON 输出后绑定。

同一次 invocation 的步骤、重试和子 workflow 必须复用该绑定；调用子 workflow 时显式传递 `run_id` 与 `artifacts_dir`。新的顶层 invocation 必须重新创建，禁止搜索或复用 `latest`、上一次目录或其他会话目录。

将命令中的 `{{artifacts_dir}}` 替换为已绑定的绝对路径。运行产物不得写入 skill 安装目录、源码目录或 vault；父 workflow 完成前不得删除该目录。

## 按需读取的 references

以下文件只在对应步骤明确要求时读取；典型情况是 strict 模式，不要把内容预加载进 fast 路径。

- `references/strict.md`

## 独立验收规则

以下独立审计规则只用于 strict 模式。本 workflow 默认 fast：不启动独立审计 agent，由本 skill 的 `scripts/query_check.py` 做确定性验收，并由 log_query 确认日志与交付。
strict 模式下，你是 Wiki Query 的只读证据审计者，未参与本次执行。除最终唯一 QUERY log append 外，绝不能修改 vault。
答案只能来自允许访问的 compiled wiki/QMD raw-source 层，必须保留 citations、trust annotations、visibility 与检索成本边界。唯一例外是 premise_false 下至多一句库外说明，且必须标注 `outside-wiki knowledge (not evidence)`。
你必须由未参与执行的独立 agent 承担：生产者不得自证，也不得复用生产者的会话上下文来确认自己的输出。
审计以工具可观测事实为准（命令原文、读取行范围、命中数、文件系统影响），不接受 trace 中的自述或“等价做法”措辞。

单次验收超时：`3600000` 毫秒。

## 工作流

### 1. fast 查询由单次确定性 query-run runtime 完成 (`run_fast_query`)

#### 执行

仅当 invocation 未显式带 `--strict` 且当前 retrieval mode 为 live 时，运行：

`graph-wiki query-run --invocation "<原始 invocation>"`

该命令自行创建本轮 invocation artifacts（不传 `{{artifacts_dir}}`，也不要在调用前 artifacts-create），并在 stdout JSON 的 `artifacts.artifacts_dir` 与 `run_id` 返回绑定。它在同一个调用内完成：解析 vault context、`query-prepare` 与内联证据、调用一个外部一次性 synthesizer 命令产生 query-answer.md、再经 `query-finish` 自动写 answer-validation、运行 query-check、按 run_id 幂等追加 QUERY 日志、运行 query-log-check 并写 query-completion.md。外部 synthesizer 的契约是从 stdin 读取完整 prompt、向 stdout 写 Markdown；一次模型综合、不得使用工具；默认命令名为 `graph-wiki-query-synthesizer`（放在 PATH 中）；CLI 调用方也可以用 `--synthesizer-command` 显式指定。

返回 `ok=true` 且 `status=committed` 时，直接进入 log_query 交付，不要重跑 `resolve_context`、`query-prepare`、`query-finish`、`query_check` 或手工写答案/日志。把返回的 `answer`（与 query-answer.md 相同）作为最终用户答案。

若返回 `status=fallback`（例如 pinned 检索、gap/premise_false、项目页需要完整 source-code 证据、没有 synthesizer）或 `status=synthesis_failed`/`check_failed`，本步按验收失败处理：保留 runtime 返回的 artifacts，然后按 on_fail 进入 resolve_context 走原有流程；不要再次运行 query-run，不要重写或重复追加日志。

若 invocation 显式 `--strict`，本步不适用：不要调用 query-run；先按通用规则 artifacts-create，然后从 resolve_context 开始原有流程。pinned 检索若在本步执行 query-run 后会返回 `status=fallback`，按 on_fail 转入 resolve_context；也可以直接从 resolve_context 开始。

#### 输入

原始 invocation + 当前 CWD + 可用的外部 synthesizer 命令

#### 产出

query-answer.md + query-check.json + query-log-check.json + query-completion.md + query-run.json（由 query-run 在一次调用内创建 artifacts）

#### 验收

fast + live 路径：stdout 返回 `ok=true,status=committed`；runtime 返回的 artifacts 目录存在且包含 query-answer.md、query-check.json、query-log-check.json、query-completion.md 与 query-run.json；query-check.json 与 query-log-check.json 的 `ok` 均为 true；log.md 中恰有一条本轮 query_id 且 `run_id` 为 artifacts 目录名的 QUERY 行；stdout 的 `answer` 与 query-answer.md 一致，且 Based on the wiki、Pages consulted、Gaps、Source code、citations 与 lifecycle 完整。strict、pinned 或 runtime fallback/failed 属于本步不适用或按 on_fail 转入原有流程，不是重复调用的理由。

#### 流程控制

- 验收通过：转到 `log_query`。

- 验收失败：返回 `resolve_context`。

- 最多连续失败 `2` 次；达到上限后停止并报告阻塞。

### 2. 复用共享子 workflow 解析只读查询上下文 (`resolve_context`)

#### 执行

调用 `wiki-context` skill，并把下列输入传给它。以被调用 skill 的验收结果作为本步骤结果。

#### 输入

查询 invocation 与当前 CWD

调用参数：

- `requested_keys`: OBSIDIAN_VAULT_PATH,WIKI_RETRIEVAL_MODE,WIKI_PACK_CHANNEL,QMD_TRANSPORT,QMD_WIKI_COLLECTION,QMD_PAPERS_COLLECTION,QMD_CLI_SEARCH_MODE

- `optional_reads`: owner AGENTS,index,hot,manifest,active knowledge pack

- `setup_mode`: false

#### 产出

wiki-context.json + wiki-context.md

#### 验收

采用被调用 skill 的验收结论，不在本步骤重复验收。

#### 流程控制

- 验收通过：转到 `resolve_and_classify`。

- 验收失败：返回 `resolve_context`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 3. 解析 vault、visibility/mode 并执行 GraphRAG 机械准备 (`resolve_and_classify`)

#### 执行

使用 wiki-context.json 中已验证的配置和 retrieval order。

**fast 机械准备（一条命令）**：
`graph-wiki query-prepare --invocation "<原始 invocation>" --artifacts "{{artifacts_dir}}"`（只有已清理的 question 时改用 `<question>` 位置参数；需要语义改判时加 `--query-shape gap|premise_false`、`--mode`、`--blocked-tags`；不确定 `index_only`/`filtered` 时不要乱加）。
它读取 artifacts/wiki-context.json，清理路由/档位/`@name`，计算 `query_id`，在打开任何正文前执行 GraphRAG pre-pass，判定 `query_shape`/`vault_scale`，并写 `query-profile.json`、`query-context.md`、`graph-prepass.json`；fast 同时写 `candidate-evidence.json` 与 `retrieval-trace.json`（direct），按查询词把候选收窄到最多 2 页，并把候选页的锚定 section（短页整页）内联进 brief 的 `evidence`。命令只打印 brief（含 `should_read`、`evidence`、`query_terms`、`read_budget`、owner 路径、candidate 摘要）。**不要整份读取 wiki-context.json，也不要读取 index.md / hot.md 全文**。

fast 确认问题在 Knowledge Profile scope 内、没有可判定的假前提；若需改判，重跑 query-prepare 并带 `--query-shape`。pinned 模式不使用 query-prepare，继续原 pack 路径。

同一 invocation 中把连续的确定性命令放在同一次 shell 调用中执行；互不依赖的页面读完即可合成答案，不要为相同结果重复调用工具。

**strict**：读取本 skill 目录下的 `references/strict.md` 的 `resolve_and_classify (strict)` 部分，执行完整判定与独立验收。query-prepare 可生成机械字段，但仍须独立复核语义字段；需要时重跑 query-prepare。

#### 输入

wiki-context.json + 用户 invocation（含可选 --strict/--fast 与 @name）与当前 CWD

#### 产出

query-profile.json + query-context.md + graph-prepass.json + candidate-evidence.json + retrieval-trace.json（fast direct）

#### 验收

1. strict 模式按本 skill 目录下的 `references/strict.md` 的 `resolve_and_classify` 验收；fast 跳过本步独立验收（由 step 6 的确定性检查负责）。

#### 流程控制

- 验收通过：转到 `rank_candidates`。

- 验收失败：返回 `resolve_and_classify`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 4. 形成最小候选集（fast 已由 query-prepare 完成） (`rank_candidates`)

#### 执行

fast（默认）：query-prepare 已按 graph pre-pass 写出 `candidate-evidence.json`（按查询词从 `should_read` 收窄到最多 2 个候选页，`evidence` 已内联；不写 `retrieval-plan.md`）。本步没有新的必需工具调用，直接进入 `retrieve_evidence`。

**strict**：读取本 skill 目录下的 `references/strict.md` 的 `rank_candidates (strict)` 部分，生成完整候选集、QMD（如已配置）与 retrieval-plan.md。

若 query-prepare 不可用，fast 回退到 strict 参考中的 live 候选规则，但只取 `should_read`（最多 2 个）、不运行 QMD、不写 `retrieval-plan.md`；此时 evidence 未内联，仍可按原 fast 规则用 page-sections/整页读取并手写 retrieval-trace 与 answer-validation。

#### 输入

query-profile.json + query-context.md + graph prepass（strict 另含 index/frontmatter 与可选 QMD）

#### 产出

candidate-evidence.json（fast 已由 query-prepare 写出，无新增）；candidate-evidence.json + retrieval-plan.md（strict）

#### 验收

1. strict 模式按本 skill 目录下的 `references/strict.md` 的 `rank_candidates` 验收；fast 跳过本步独立验收。

#### 流程控制

- 验收通过：转到 `retrieve_evidence`。

- 验收失败：返回 `rank_candidates`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 5. 按需执行 section/full read 或 bounded typed graph traversal (`retrieve_evidence`)

#### 执行

retrieval.mode=pinned：候选只来自 pack search snippets；需要正文时先运行 `graph-wiki pack materialize "{{artifacts_dir}}/pinned"`，只读该目录内的页面，禁止读取 live vault 的 knowledge page 正文。引用 locator 使用 pack 内相对路径并标注 pack_id/version。

profile=fast（默认）的取证：
- direct：直接使用 brief / `candidate-evidence.json` 的 `evidence`。短页是整页正文（`read_mode=full`），长页是锚定 section（`read_mode=section`，保留 `start_line`/`end_line`）；引用时使用这些行范围。**不运行 page-sections，也不整页 read**。query-prepare 已把读取的行范围写入 `retrieval-trace.json`（direct/index_only），不要重写。
- direct 但 `evidence` 为空或 `matched=false`：报告证据缺口，不自行扩面读取。
- gap/premise_false：对 active Layout 全部内容根做覆盖扫描，记录 0 命中证据；premise_false 记 premise=unverified；本步记录真实命令到 `retrieval-trace.json`。
- relationship：从 nested relationships/type keys/@type 归一化 typed edges，去重保留 representations/direction。
- path/multi-hop：优先用 graph pre-pass path_edges，再按需 graph 命令；否则建双向 adjacency（typed 优先）；无 typed edge 报 graph gap。
- index_only：不读正文；query-prepare 已写空 bodies 的 retrieval-trace.json。
- pinned：只读 pack/snippets。
标注 reverse/untyped；路径为空必须报告 disconnected/graph gap；filtered 在每次 citation 前复核 visibility；raw papers 与 compiled wiki 分层。fast 不运行 QMD、不做 broad content grep（需要扩面时报告限制，不自行升级）。

fast 的 direct/index_only `retrieval-trace.json` 已由 query-prepare 生成（commands、bodies_read、retrieval_path、escalated）；只有 gap/premise_false 的覆盖扫描由本步追加真实命令。不要把 page-sections/整页读取补写进 trace；不写 `evidence-pack.md`。

**strict**：读取本 skill 目录下的 `references/strict.md` 的 `retrieve_evidence (strict)` 部分，按 A–G 规则生成证据并写 evidence-pack.md 与 retrieval-trace.json。

#### 输入

retrieval-plan.md（strict）/ candidate evidence + allowed wiki/QMD pages

#### 产出

retrieval-trace.json（fast direct/index_only 已由 query-prepare 写出；gap/premise_false 在本步补齐）；evidence-pack.md（strict）

#### 验收

1. strict 模式按本 skill 目录下的 `references/strict.md` 的 `retrieve_evidence` 验收；fast 跳过本步独立验收。

#### 流程控制

- 验收通过：转到 `synthesize_answer`。

- 验收失败：返回 `retrieve_evidence`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 6. 生成带 wikilink、trust annotation、gap 与 source path 的答案 (`synthesize_answer`)

#### 执行

profile=fast（默认）：不写长篇 claim matrix。直接用 brief 的 inline `evidence`（含页与行范围）与 retrieval-trace.json 合成简短 query-answer.md（不必有 evidence-pack.md）；保留 `Based on the wiki`、Pages consulted、Gaps、Source code、citations 与 lifecycle；不复制整页。**不写 answer-validation.md**（query-finish 从答案自动生成 claim→citation→trust 表）；不启动独立审计。

fast 答案必须满足：
- index-only 开头声明 `index-only answer — page bodies not read; facts below are from page summaries and may miss nuance`。
- premise_false 开头写明“问题预设不成立 / 库内无证据支持该预设”，仅此 shape 允许至多一句库外说明并标注 `outside-wiki knowledge (not evidence)`，answer-validation 记 `outside_wiki_claim=true`。
- 不适用 `Source code:` 时写 `Source code: not applicable`；whole-read 写 `full read`，不得写 `section`。
- 每个 cited page 标 lifecycle/updated 与 read_mode（full read/section）；contradictions 呈现而不抹平；多跳显示 typed chain/hop count/reverse/untyped；filtered 不提 excluded pages。

**strict**：读取本 skill 目录下的 `references/strict.md` 的 `synthesize_answer (strict)` 部分，执行完整规则（含 pinned、project source_cwd、claim→citation→trust 校验）。

#### 输入

query-context.md + query-profile.json + candidate-evidence.json（fast 内联 evidence）+ retrieval-trace.json（strict 另含 evidence-pack.md）

#### 产出

query-answer.md（fast；answer-validation.md 由 query-finish 自动生成）+ answer-validation.md（strict）

#### 验收

1. strict 模式按本 skill 目录下的 `references/strict.md` 的 `synthesize_answer` 验收；fast 跳过本步独立验收。

#### 流程控制

- 验收通过：转到 `deterministic_check`。

- 验收失败：返回 `synthesize_answer`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 7. 运行确定性检查并提交 QUERY 日志 (`deterministic_check`)

#### 执行

fast（默认）：运行 `graph-wiki query-finish --vault "<vault>" --artifacts "{{artifacts_dir}}"`。该命令先为 fast 从 query-answer.md 的 citations 与 cited page frontmatter 自动生成 answer-validation.md，再做全量确定性检查（`ok=true` 才继续），再用 `run_id` 幂等追加本轮 QUERY 行，随后执行带日志的最终检查与 `query-log-check --verify-ids`，并把结果写入 `query-check.json`、`query-log-check.json` 与 `query-completion.md`。这是 fast 唯一的最终提交命令；不要再单独运行 query_check、log-append 或 query-log-check。命令返回 `ok=true` 后直接进入 log_query 的交付步骤。若旧 CLI 没有 `query-finish`：回退为 strict 参考中的手工检查、`log-append --idempotency-key run_id` 与 `query-log-check`，并写 query-completion.md；标注 fallback。

**strict**：读取本 skill 目录下的 `references/strict.md` 的 `deterministic_check (strict)` 部分，运行 query_check 并写 query-check.json；随后在 log_query 用 query-finish 完成提交与最终检查。

#### 输入

query artifacts + query-profile.json + query-context.md + retrieval-trace.json + vault

#### 产出

query-check.json + answer-validation.md（fast 自动生成，另含本轮 QUERY log、query-log-check.json、query-completion.md）

#### 验收

读取 query-check.json：`ok` 为 true、`errors` 为空、`stage` 为 all，且其中 `profile`、`query_id` 与 query-profile.json/query-context.md 一致；保留真实命令退出码。fast 还必须确认 query-finish 返回 `ok=true`、query-log-check.json 的 `ok=true`、log.md 中恰有一条该 `query_id` 且 `run_id` 为 artifacts 目录名的 QUERY 行、且 `query-completion.md` 存在（该命令本身就是独立确定性验收，不要再重跑同一检查）；strict 按本 skill 目录下的 `references/strict.md` 的 `deterministic_check` 与 `log_query` 验收。若 errors 指向更早的 artifact，回到对应 Producer 修正后重跑本步；不得手改 query-check.json。

#### 流程控制

- 验收通过：转到 `log_query`。

- 验收失败：返回 `synthesize_answer`。

- 最多连续失败 `2` 次；达到上限后停止并报告阻塞。

### 8. 交付答案（fast 的日志与完成报告已由 query-run 或 step 6 提交） (`log_query`)

#### 执行

1. fast（默认）：若 run_fast_query 成功返回 `status=committed`，QUERY 日志、query-check.json、query-log-check.json 与 query-completion.md 已由 query-run 的 query-finish 事务完成；若本次走的是旧 fast 流程，则已由 step 6 的 query-finish 完成。两者都不要再次 append、重写这些文件或重复运行 query-check。若 query-run 走了 fallback 后由旧 fast 流程完成，按旧 fast 验收。
2. **strict**：读取本 skill 目录下的 `references/strict.md` 的 `log_query (strict)` 部分，用 query-finish 提交（或 fallback）并做最终验收。
3. 提交事务唯一会写的 vault 文件是 log.md；禁止修改 pages、index、hot、_insights、manifest、QMD、pack 或 source project。
4. 交付：fast query-run 成功时使用其 stdout JSON 的 `answer`；否则读取 query-answer.md。把该内容作为最终用户答案；若含写入请求只提供正确 workflow 路由。确认 query-completion.md 存在。
5. 日志与报告验证后输出 <promise>done</promise>。

#### 输入

已验证 query-answer.md 或 query-run 返回的 answer + query-profile.json + query-check.json + query-context/retrieval trace + log.md

#### 产出

本轮 QUERY log + query-completion.md + 最终答案

#### 验收

1. fast：若 run_fast_query 成功，确认其返回 `ok=true,status=committed`、query-run.json 存在且 query-check.json 与 query-log-check.json 均 `ok=true`、query-completion.md 存在、日志中恰有一条该 query_id 且 `run_id` 为 artifacts 目录名的 QUERY 行，并确认交付内容与 stdout `answer` 一致；若走旧 fast，确认 step 6 的 query-finish 返回 `ok=true` 且同样满足上述日志/报告条件（query_id 与 `graph-wiki query-id "<question>"` 重算一致，query 与 query-profile.json 的 question 一致，result_pages 与 query-check.json 的 result_pages 一致，mode/filtered/retrieval/escalated 与 trace 一致，pinned 的 pack_id/version 真实）；strict 按本 skill 目录下的 `references/strict.md` 的 `log_query` 验收。

2. fast/strict 均需：文件系统审计确认除 log.md 和 artifacts 外零写入，QMD index/source project/pages/index/hot/manifest/pack 未变化。

3. fast/strict 均需：最终呈现与 query-answer.md 一致、citations/gaps/source code/route 完整，filtered/index-only/path 承诺均未被交付层破坏。

#### 流程控制

- 验收通过：转到 `done`。

- 验收失败：返回 `log_query`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

<!-- END GENERATED SKILL INSTRUCTIONS -->
