---
name: wiki-finalize-sources
description: "在 exact-hash source 完成门成立时统一更新 special files，并以 manifest-last 原子提交一个或多个来源"
---

# wiki-finalize-sources

此 skill 是 `workflows/wiki-finalize-sources.yaml` 的 Agent Skill 格式投影；workflow 是行为事实来源，本文件把其字段渲染为可直接执行的 Markdown 指令。

<!-- BEGIN GENERATED SKILL INSTRUCTIONS -->

## 执行规则

按下列步骤和流程控制执行。每个步骤只读取其声明的输入，只产生其声明的产出；执行与独立验收分开进行。修改行为时先编辑权威 workflow，再运行 `python tools/sync_workflow_skills.py`。

- 自动重置：开启。

## 运行产物隔离

进入本 skill 时先绑定本次 invocation 的 `run_id` 与绝对 `artifacts_dir`。若父 workflow 已传入这两个值，原样继承；若本 skill 的某个步骤明确说明它会在一次调用内创建并返回 `run_id` 与 `artifacts_dir`，按该步骤说明执行并直接绑定其返回值；否则运行 `graph-wiki artifacts-create --workflow wiki-finalize-sources`，解析其 JSON 输出后绑定。

同一次 invocation 的步骤、重试和子 workflow 必须复用该绑定；调用子 workflow 时显式传递 `run_id` 与 `artifacts_dir`。新的顶层 invocation 必须重新创建，禁止搜索或复用 `latest`、上一次目录或其他会话目录。

将命令中的 `{{artifacts_dir}}` 替换为已绑定的绝对路径。运行产物不得写入 skill 安装目录、源码目录或 vault；父 workflow 完成前不得删除该目录。

## 独立验收规则

你是 Wiki Source Finalization 的事务审计者。只有 live-complete source 才能推进永久 manifest；manifest 必须是最后写入，partial/staged/rejected source 必须安全 no-op。

单次验收超时：`3600000` 毫秒。

## 工作流

### 1. 重算每个候选 source 的 exact-hash live completion (`verify_completion_gate`)

#### 执行

1. 对每个 candidate 重读最新 Job/source/units、Packets、staging decisions、live page reports 和 permanent manifest；不得信任父报告中的缓存计数。
2. eligible 必须同时满足：canonical source 仍对应 exact content hash；全部 planned units 按 source order integrated；所有相关页面 live 且通过页面校验；无 pending/failed/extracting/packet_ready/staged/rejected artifact。
3. 不满足条件的 candidate 标 deferred，保留 Job/Packet/历史 manifest，写 exact reason 与 next action；绝不把 awaiting_review 当 complete。
4. 对 eligible source 计算去重 created/updated/live pages、source metadata、兼容 manifest fields 与预期 stats，先形成唯一 canonical result；`source-finalization-plan.json` 完整承载该 result，Markdown 只从同一 result 渲染、不得独立推导或补充事实，并在同一批 artifact 写入中提交二者。此步骤零写入 vault。

#### 输入

父 workflow 提供的 candidate Jobs/sources/page reports/event type + 最新 vault state

#### 产出

source-finalization-plan.json + source-finalization-plan.md

#### 验收

1. 从磁盘重算 hash、unit order/status、staging 与 live pages，确认 eligible/deferred 和 next action 准确

2. 核对 manifest candidate 保留 unrelated entries/shape/fields，pages 去重且 stats 可复算

3. 解析 finalization plan JSON，逐项核对 Markdown 的 source、eligibility、counts、paths、hash、warnings 与 next action 是同一 canonical result 的准确投影

4. 确认此步骤没有修改 Job、pages、index/log/hot/manifest/QMD

#### 流程控制

- 验收通过：转到 `update_special_files`。

- 验收失败：返回 `verify_completion_gate`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 2. 为 eligible sources 幂等更新并验证 index、log 与 hot (`update_special_files`)

#### 执行

1. 若 eligible_count=0，写明确 no-op 的 `special-files-report.md` 并保持所有 vault 文件字节不变。
2. 从实际 live diff 更新 index.md，每页恰好一次，移除本事务制造的重复但保留 unrelated entries 和 owner 格式。
3. 以父 workflow event_type/run_id 幂等追加一条 parseable log event；重试只校验已有同 id 事件，不重复追加。
4. 刷新约 500 字 hot.md，保留 `# Hot Cache`、updated、Recent Activity、Active Threads、Key Takeaways、Flagged Contradictions 与最近 3 次 operations；不得把 staged/deferred 内容写成 live。
5. 所有文件通过 candidate + validation + temporary sibling + atomic replacement 更新。验证 changed pages 与三个 special files；失败时不得继续 manifest commit。
6. 先形成唯一 canonical report result；`special-files-report.json` 完整承载 before/after、eligible/deferred sources、events、validation 和写入顺序，Markdown 只从同一 result 渲染、不得独立推导或补充事实，并在同一批 artifact 写入中提交二者。

#### 输入

source-finalization-plan + 最新 index/log/hot + 父 workflow event type/run id

#### 产出

已验证的 index/log/hot（eligible 时）+ special-files-report

#### 验收

1. 从 live pages 重算 index 与 counts，确认每页一次、deferred/staged 不进入 live tracking、unrelated 内容保留

2. 核对 log run_id 恰好一次、hot 章节/最近三次/约500字及事实一致性

3. 解析 special-files report JSON，逐项核对 Markdown 的 sources、events、counts、validation、warnings 与 write order 是同一 canonical result 的准确投影

4. 验证 candidate/atomic 顺序；任何 special-file failure 都未推进 manifest

#### 流程控制

- 验收通过：转到 `commit_manifest`。

- 验收失败：返回 `update_special_files`。

- 最多连续失败 `4` 次；达到上限后停止并报告阻塞。

### 3. 最后原子提交 manifest 并验证 completeness (`commit_manifest`)

#### 执行

1. 若 eligible_count=0，保持 manifest/Job 状态不变并生成 no-op report。
2. 重读最新 manifest，保留其 list/dict 兼容形态、unrelated entries 和未知字段；合并 eligible source entries，重算 stats。先验证 candidate JSON、pages、index/log/hot 和 source/page counts。
3. 使用同目录 temporary sibling + fsync/atomic replacement 写 `.manifest.json`；它必须是本事务最后一个永久 vault write。
4. 对每个 eligible source 运行 `graph-wiki verify <source>` 或 package `verify_completeness`；修复 missing_entry/empty_pages/phantom_pages 后才把 source/Job 标 complete。验证失败保留可重试状态，不虚报完成。
5. 只有 live Markdown 实际变化且 QMD wiki collection 已配置时，在 manifest commit 后运行 update/必要 embed，并用 ls/get 验证；QMD 失败记录 warning，不回滚 source of truth。
6. 先形成唯一 canonical report result；`source-finalization-report.json` 完整承载逐 source 的 committed/deferred、pages、special files、manifest locator、verify、QMD、warnings 与 next action，Markdown 只从同一 result 渲染、不得独立推导或补充事实，并在同一批 artifact 写入中提交二者。事实一致后输出 `<promise>done</promise>`。

#### 输入

finalization plan + special-files report + 最新 manifest/Jobs + QMD config

#### 产出

manifest-last commit（eligible 时）+ source-finalization-report

#### 验收

1. 复核 manifest shape/entries/stats/pages/hash、atomic replacement 和 last-write 顺序；deferred source 无永久推进

2. 重跑 verify/completeness，确认 eligible source/Job 仅在全部校验后 complete，失败状态可安全重试

3. 核对 QMD guard/update/embed/verification、最终报告和磁盘事实；解析 finalization report JSON，逐项核对 Markdown 的 source 状态、pages、manifest locator、verify、QMD、warnings 与 next action 是同一 canonical result 的准确投影；重试不会重复 index/log/hot/manifest 内容

#### 流程控制

- 验收通过：转到 `done`。

- 验收失败：返回 `commit_manifest`。

- 最多连续失败 `5` 次；达到上限后停止并报告阻塞。

<!-- END GENERATED SKILL INSTRUCTIONS -->
