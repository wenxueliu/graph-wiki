---
name: daily-update
description: "运行 vault-scoped 的每日 Wiki 维护：source freshness、index、hot cache、质量 delta、状态文件、独立验证与日志"
---

# daily-update

此 skill 是 `workflows/daily-update.yaml` 的 Agent Skill 格式投影；workflow 是行为事实来源，本文件把其字段渲染为可直接执行的 Markdown 指令。

<!-- BEGIN GENERATED SKILL INSTRUCTIONS -->

## 执行规则

按下列步骤和流程控制执行。每个步骤只读取其声明的输入，只产生其声明的产出；执行与独立验收分开进行。修改行为时先编辑权威 workflow，再运行 `python tools/sync_workflow_skills.py`。

- 自动重置：开启。

## 运行产物隔离

进入本 skill 时先绑定本次 invocation 的 `run_id` 与绝对 `artifacts_dir`。若父 workflow 已传入这两个值，原样继承；若本 skill 的某个步骤明确说明它会在一次调用内创建并返回 `run_id` 与 `artifacts_dir`，按该步骤说明执行并直接绑定其返回值；否则运行 `graph-wiki artifacts-create --workflow daily-update`，解析其 JSON 输出后绑定。

同一次 invocation 的步骤、重试和子 workflow 必须复用该绑定；调用子 workflow 时显式传递 `run_id` 与 `artifacts_dir`。新的顶层 invocation 必须重新创建，禁止搜索或复用 `latest`、上一次目录或其他会话目录。

将命令中的 `{{artifacts_dir}}` 替换为已绑定的绝对路径。运行产物不得写入 skill 安装目录、源码目录或 vault；父 workflow 完成前不得删除该目录。

## 独立验收规则

你是 Daily Update 的独立维护审计者。严格核对 manifest/source mtime、live page inventory、hot freshness 和 vault-scoped state。
不得摄取 stale source、删除 missing source 的页面或 manifest，也不得把 pending delta 伪装成已同步。

单次验收超时：`3600000` 毫秒。

## 工作流

### 1. 复用共享子 workflow 解析 daily maintenance 上下文 (`resolve_context`)

#### 执行

调用 `wiki-context` skill，并把下列输入传给它。以被调用 skill 的验收结果作为本步骤结果。

#### 输入

daily invocation 与当前 CWD

调用参数：

- `requested_keys`: OBSIDIAN_VAULT_PATH,GRAPH_WIKI_REPO,QMD_TRANSPORT,QMD_WIKI_COLLECTION,QMD_CLI_SEARCH_MODE

- `optional_reads`: owner AGENTS,index,hot,manifest,active knowledge pack

- `setup_mode`: false

#### 产出

wiki-context.json + wiki-context.md

#### 验收

采用被调用 skill 的验收结论，不在本步骤重复验收。

#### 流程控制

- 验收通过：转到 `resolve_and_check_sources`。

- 验收失败：返回 `resolve_context`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 2. 解析 vault-scoped 状态并检查全部 source freshness (`resolve_and_check_sources`)

#### 执行

使用 wiki-context.json 检查 vault-scoped state 与 source freshness。

1. 使用 context 的 canonical OBSIDIAN_VAULT_PATH、GRAPH_WIKI_REPO、QMD 设置和 owner rules；不得重新选择 profile。
2. 用 canonical vault path 的 MD5 前 8 位派生 `$HOME/.graph-wiki/state/<vault-id>`，记录准确算法和 STATE_DIR；不得复用其他 vault 的全局状态。
3. 读取并兼容解析 `.manifest.json` 的 source list/dict 与 project metadata。对每个文件 source 比较 filesystem mtime 和 manifest ingested_at/last_ingested：mtime<=ingested 为 fresh，mtime>ingested 为 stale，不存在为 missing。
4. timestamp 必须 timezone/epoch 可比较；无效或缺失字段单列 warning，不猜为 fresh。Missing 只报告潜在 stale pages，绝不删除页面或 manifest。
5. 写 artifacts/daily-context.md、source-freshness.json 和 freshness-report.md，包含 stable cycle_id、vault/state/config、fresh/stale/missing/invalid counts、paths、timestamps 与建议的 sync workflow。此步骤不修改 vault/state/QMD。

#### 输入

/daily-update 或 morning sync 请求（vault 由 wiki-context 交互式确认）

#### 产出

daily-context.md + source-freshness.json + freshness-report.md

#### 验收

1. 独立复核 interactive canonical vault、config defaults/overrides 与 vault-id/state-dir derivation，确认多 vault state 不碰撞

2. 从 manifest 和 stat 重算每个 source 的 fresh/stale/missing/invalid 分类与计数，时区比较正确，missing 未触发删除

3. 确认 artifacts 完整且本步骤没有修改 vault、state files、sources、manifest 或 QMD

#### 流程控制

- 验收通过：转到 `reconcile_index`。

- 验收失败：返回 `resolve_and_check_sources`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 3. 将 index.md 与 live knowledge page inventory 对齐 (`reconcile_index`)

#### 执行

1. 用 `rg --files` 或等价 find 枚举 vault live `.md` 页面；只纳入 active Knowledge Pack content_roots，排除其 skip/system dirs，并区分 root special files；不得硬编码 default Pack 目录。
2. 读取 index.md 及每个 live page 的 title/category/tags/summary frontmatter，不为 index refresh 全读 page body。
3. 比较实际 inventory 与 index links：添加缺失 live page，移除不存在/非 live/staged entry，修正重复、category、summary/tags drift；每页在 index 恰好一次。
4. 保持 owner index conventions 与 header；没有差异时字节不变。写入前运行 `graph-wiki file-hash "<vault>" --path index.md` 取 base hash，把完整 index 写临时文件后用 `graph-wiki special-write "<vault>" --path index.md --content "<temp-file>" --expect-hash "<base-hash>"` 在 vault lock 下原子写入；冲突退出 `3` 时重读最新 index、重新对账后用新 hash 重试，禁止覆盖。
5. 写 index-reconciliation.json 和 index-report.md，列出 before/after count、added/removed/updated/duplicates、validation 与是否实际刷新。

#### 输入

daily-context.md + vault/index.md + live page frontmatter inventory

#### 产出

已对齐或保持不变的 index.md + index-reconciliation.json + index-report.md

#### 验收

1. 独立重建 live page inventory，确认所有排除目录/special files正确，index 中每个 live knowledge page 恰好一次且无 phantom/staged entry

2. 抽样核对 index title/category/summary/tags 与页面 frontmatter，added/removed/updated/duplicate counts 可复算

3. 审计 index diff 仅含必要 reconciliation、owner conventions preserved、无差异时字节不变且写入原子

#### 流程控制

- 验收通过：转到 `refresh_hot_and_state`。

- 验收失败：返回 `reconcile_index`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 4. 条件刷新 hot.md 并原子写 vault-scoped runtime state (`refresh_hot_and_state`)

#### 执行

1. 读取 hot.md 的 `updated:`。若有效且距现在<=48h，保持 hot.md 字节不变；缺失、无效或>48h 才刷新。
2. 刷新时只读取 10 个最近修改的 live knowledge pages，按 wiki-context.json 的 retrieval order 生成约 500 字 semantic snapshot；保持 `# Hot Cache`、updated、Recent Activity、Active Threads、Key Takeaways、Flagged Contradictions，并保留最近 3 次 operations。不得把 staged 内容说成 live。Recent Activity 由本步骤从 `log.md` 与 `_meta/log/*.md` 重建为有界窗口（默认最近 20 条事件），因为 ingest 已不再向该段落追加，若在此不重建则该段落会停止更新。
刷新写入时先运行 `graph-wiki file-hash "<vault>" --path hot.md` 取 base hash，把完整 hot.md 写临时文件后用 `graph-wiki special-write "<vault>" --path hot.md --content "<temp-file>" --expect-hash "<base-hash>"` 加锁原子写入；冲突退出 `3` 时重读、重算 Recent Activity/timestamp 后再写。未刷新时不得调用该命令。
3. 用 source-freshness.json 的 stale_count 写 STATE_DIR：`.last_update`=当前 epoch、`.pending_delta`=非负 stale count、`.vault_path`=canonical vault。mkdir/write 使用安全 exact path 与 atomic replacement。
4. `.last_update` 必须在写入完成时接近当前时间；state files 不混入其他 vault。写 hot-state-report.md，记录 hot age/refreshed、selected pages、state paths/values/timestamps。

#### 输入

daily-context.md + freshness/index reports + hot.md + 最近修改 live pages

#### 产出

条件更新的 hot.md + vault-scoped state files + hot-state-report.md

#### 验收

1. 复算 hot age；<=48h 确认字节不变，过期时确认约500字、required headings、last-3、语义内容与10个最近 live pages一致且无 staged 声称

2. 检查 .last_update 为最近 epoch、.pending_delta 为 freshness stale_count 非负整数、.vault_path 为 canonical vault，STATE_DIR vault-id 正确

3. 审计写入只限 hot.md（必要时）和当前 vault state files，source/pages/manifest/index/log/QMD 未被越权修改

#### 流程控制

- 验收通过：转到 `assess_quality_delta`。

- 验收失败：返回 `refresh_hot_and_state`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 5. 计算质量快照并输出相对上一轮的 delta (`assess_quality_delta`)

#### 执行

1. 复用 refresh_hot_and_state 已确定的 STATE_DIR（`$HOME/.graph-wiki/state/<vault-id>`）；只写 STATE_DIR 与 artifacts，不写 vault。
2. 按 wiki-context.json 的 owner schema 传入与 wiki-lint 相同的 `--allow-lifecycle`、`--allow-relationship-type`、`--required-trust-field`、`--schema-source`，然后运行：
   `graph-wiki quality "<vault>" --baseline "$STATE_DIR/quality-latest.json" --save "$STATE_DIR/quality-latest.json" --json > quality-report.json`
   若 console script 不在 PATH，使用 `python3 -m graph_wiki ...`。命令只读 vault；`--save` 以原子替换把本轮快照写到 STATE_DIR。退出码 1 表示质量 fail，报告仍然有效；保留并解析 JSON，不得因非零退出跳过 delta。
3. 从 quality-report.json 的 delta 写 quality-delta.json：status、baseline/current generated_at、status_change、dimension_changes、counts、new_findings、resolved_findings、totals。再写 quality-delta.md，逐项呈现本轮新增/修复、review overdue、contradictions、duplicate candidates、review due soon 与建议动作。
4. delta.status=first_run 必须明确写成“首轮基线”，不得伪装成 stable。不得修改 vault、index、hot、manifest、log 或 QMD。

#### 输入

wiki-context.json + 最新 vault 状态 + STATE_DIR

#### 产出

quality-report.json + quality-delta.json + quality-delta.md + STATE_DIR/quality-latest.json

#### 验收

1. 重读 quality-report.json 与 delta，确认 vault、status、new/resolved totals 可从 findings 重算，first_run 未被标成 stable

2. 确认状态快照只位于 STATE_DIR、内容为本轮 report，vault 字节未变化

3. 确认 review overdue、contradictions、duplicate candidates 与 due soon 在 Markdown 中逐项呈现且有建议动作

#### 流程控制

- 验收通过：转到 `validate_cycle`。

- 验收失败：返回 `assess_quality_delta`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 6. 调用 impl-validator 复核维护产物并修复 FAIL (`validate_cycle`)

#### 执行

调用 `impl-validator` skill，并把下列输入传给它。以被调用 skill 的验收结果作为本步骤结果。

#### 输入

freshness/index/hot-state/quality artifacts 与实际 vault/state files

调用参数：

- `goal`: Daily wiki maintenance — index reconciled, hot.md refreshed when stale, vault-scoped state and quality delta written

- `artifacts`: index.md、hot.md、STATE_DIR/.last_update、.pending_delta、.vault_path、STATE_DIR/quality-latest.json、freshness/index/hot-state/quality reports

- `checks`: - .last_update 是 60 秒内 Unix timestamp
- .pending_delta 是与 stale_count 相等的非负整数
- hot.md 若本轮刷新则 updated 为今天；未刷新则原时间<=48h
- index.md 精确覆盖 live knowledge page inventory，而非仅“至少一样多”
- vault path/state scope 与 cycle report 一致
- quality delta 的 status/new/resolved 与 quality-report.json 可重算，first_run 未伪装成 stable

#### 产出

impl-validation.md（结构化 verdict，必须无 FAIL）

#### 验收

采用被调用 skill 的验收结论，不在本步骤重复验收。

#### 流程控制

- 验收通过：转到 `log_refresh_report`。

- 验收失败：返回 `validate_cycle`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 7. 幂等记录 DAILY-UPDATE、条件刷新 QMD 并交付报告 (`log_refresh_report`)

#### 执行

1. impl-validator 无 FAIL 后，用确定性 CLI 幂等记录，不要手写 log 行：`graph-wiki log-append "<vault>" --event DAILY-UPDATE --field cycle_id="<cycle_id>" --field fresh=<N> --field stale=<N> --field missing=<N> --field index_added=<N> --field hot_refreshed=<true|false> --idempotency-key cycle_id`。重试同 cycle_id 返回 unchanged，时间戳与转义由命令负责。
2. 若本 workflow 写过 vault Markdown 且 QMD_WIKI_COLLECTION 配置、CLI 可用，则运行 `${QMD_CLI:-qmd} update`；只在提示 vectors stale/missing 时 embed，再 qmd ls/get 验证。未配置/不可用/失败按 daily-update 标准状态报告，QMD 失败不回滚 vault。
3. 写 daily-update-completion.md：source counts、index total/added/removed/updated、hot refreshed/up-to-date、state paths、quality delta status/new/resolved/review overdue、impl verdict、stale paths及对应 wiki-history-ingest/wiki-folder-ingest 建议、QMD 状态。
4. 本 workflow 不 ingest stale sources，不更新 permanent manifest，不安装 cron/notification；安装请使用 `wiki/daily-update-setup`。
5. 磁盘事实一致后输出 <promise>done</promise>。

#### 输入

已验证的 cycle artifacts + log.md + QMD config

#### 产出

唯一 DAILY-UPDATE log + daily-update-completion.md + 可选 QMD refresh

#### 验收

1. 核对 log 中 cycle_id 恰好一次且 counts 与 freshness/index/hot/quality reports 一致，completion 报告逐项可复算

2. 确认 stale source 仅报告未摄取、missing 未删除、manifest 未改变，cron/rc/scheduler 未被修改

3. QMD guard/update/embed/verify 与标准状态正确，失败未回滚 vault；最终 impl verdict 无 FAIL

#### 流程控制

- 验收通过：转到 `done`。

- 验收失败：返回 `log_refresh_report`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

<!-- END GENERATED SKILL INSTRUCTIONS -->
