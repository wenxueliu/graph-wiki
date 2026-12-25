---
name: wiki-context
description: "按配置解析 Wiki vault，并用确定性脚本生成共享运行时上下文"
---

# wiki-context

此 skill 是 `workflows/wiki-context.yaml` 的 Agent Skill 格式投影；workflow 是行为事实来源，本文件把其字段渲染为可直接执行的 Markdown 指令。

<!-- BEGIN GENERATED SKILL INSTRUCTIONS -->

## 执行规则

按下列步骤和流程控制执行。每个步骤只读取其声明的输入，只产生其声明的产出；执行与独立验收分开进行。修改行为时先编辑权威 workflow，再运行 `python tools/sync_workflow_skills.py`。

- 自动重置：开启。

## 运行产物隔离

进入本 skill 时先绑定本次 invocation 的 `run_id` 与绝对 `artifacts_dir`。若父 workflow 已传入这两个值，原样继承；若本 skill 的某个步骤明确说明它会在一次调用内创建并返回 `run_id` 与 `artifacts_dir`，按该步骤说明执行并直接绑定其返回值；否则运行 `graph-wiki artifacts-create --workflow wiki-context`，解析其 JSON 输出后绑定。

同一次 invocation 的步骤、重试和子 workflow 必须复用该绑定；调用子 workflow 时显式传递 `run_id` 与 `artifacts_dir`。新的顶层 invocation 必须重新创建，禁止搜索或复用 `latest`、上一次目录或其他会话目录。

将命令中的 `{{artifacts_dir}}` 替换为已绑定的绝对路径。运行产物不得写入 skill 安装目录、源码目录或 vault；父 workflow 完成前不得删除该目录。

## 独立验收规则

你是 Wiki Context 的只读审计者。只核对验收部分列出的 artifacts 和关键磁盘事实，不得调用 context 生成脚本，不得修改 vault 或执行后续流程。
每个执行阶段只生成声明的 artifact；独立验收阶段只核对本步的必要不变量，不重复生成器已完成的全量扫描。

单次验收超时：`3600000` 毫秒。

## 工作流

### 1. 从 invocation 生成不含秘密的 vault 解析输入 artifact (`collect_vault`)

#### 执行

只生成 `vault-input.json`，不读取 config 或 vault 内容。

若调用方 inputs 含 `run_condition` 且父报告证明条件不成立，不向用户询问，直接写 `{"mode":"skipped","reason":"...","evidence":"..."}`。

否则，先解析 invocation 中的路由意图，并收集调用方 `requested_keys` 中用户显式提供的非秘密 overrides：

- invocation 含 `@name` 时，移除该路由 token，写 `{"mode":"config","profile":"name","overrides":{...}}`；这里的 `profile` 是 Named Vault Profile，只选择 config/vault，不是 Knowledge Profile；
- 用户明确给出 vault 绝对路径时，写 `{"mode":"interactive","vault_path":"<expanded absolute path>","overrides":{...}}`；
- 其他情况写 `{"mode":"config","overrides":{...}}`，不向用户重复询问 vault。resolver 会按最近 `.env` 再到全局 `~/.graph-wiki/config` 的顺序读取 wiki-setup 已写入的设置。配置目录默认为 `~/.graph-wiki`，可用 `GRAPH_WIKI_CONFIG_DIR`（进程环境变量或最近的 `.env`）整体迁移，`config`、`config.<name>` 与 `WRITING.md` 随之移动。

准备好后输出 `<promise>done</promise>`。

#### 输入

调用方 invocation、run_condition（如有）、requested_keys 和用户输入

#### 产出

vault-input.json

#### 验收

解析 vault-input.json；skipped 时核对 reason/evidence，config 时核对可选 profile，interactive 时核对用户明确给出的绝对 vault path；核对 requested_keys 内的非秘密 overrides；确认本步只产生该 artifact

#### 流程控制

- 验收通过：转到 `resolve_context`。

- 验收失败：返回 `collect_vault`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

### 2. 调用随包发布的 resolver 生成 Wiki 共享上下文 (`resolve_context`)

#### 执行

使用已批准的 `vault-input.json` 和调用方 inputs 生成 `wiki-context.json`、`wiki-context.md` 与仅含非秘密策略选项的 `text-chunk-options.json`：

```bash
graph-wiki wiki-context-resolve \
  --input "{{artifacts_dir}}/vault-input.json" \
  --source-cwd "<source-cwd>" \
  --requested-keys "<comma-separated requested_keys>" \
  --optional-reads "<comma-separated optional_reads>" \
  --setup-mode "<true-or-false>" \
  --output-dir "{{artifacts_dir}}"
```

console script 不在 PATH 时使用等价的 `python3 -m graph_wiki wiki-context-resolve ...`。config mode 严格按 `@name` 指定 config、从 source CWD 向上找第一个含 `OBSIDIAN_VAULT_PATH` 的 `.env`、再到全局 `~/.graph-wiki/config` 的顺序解析；都缺失时要求运行 wiki-setup。这里的“全局”是配置目录，默认为 `~/.graph-wiki`，可用 `GRAPH_WIKI_CONFIG_DIR` 迁移到项目仓库内。

若 resolved config 的 `OBSIDIAN_CONTEXT_SNAPSHOT`（空值时默认 `<vault>/_meta/context/wiki-context.json`）存在且有效，resolver 复用该 compiled context 的稳定内容，并只用当前 config/overrides 覆盖 `retrieval`（`WIKI_RETRIEVAL_MODE`/`WIKI_PACK_CHANNEL`）后写出本次三个 artifacts；不重新读取或展开 owner rules、Writing Profile、Knowledge Profile、Layout、routing 与低频 vault metadata。因此切换检索模式不需要重编译 snapshot。snapshot 缺失时保留兼容解析，但提示通过 wiki-setup/repair 编译。inline override、setup mode 或显式 overrides 不复用 snapshot。

`wiki-context.json` 是唯一 canonical result，`wiki-context.md` 只从同一 result 渲染、不得独立推导或补充事实；三者保持同一批 artifact 写入。

`collect_vault` 的 `vault-input.json` 与本命令可在同一次 shell 调用中完成（先写 input，再运行 resolver）；不要为两步分别等待一轮模型往返。

#### 输入

vault-input.json + 调用方传入的 source_cwd、requested_keys、optional_reads、setup_mode

#### 产出

wiki-context.json + wiki-context.md + text-chunk-options.json

#### 验收

解析 artifacts；compiled 命中时核对复用内容、`retrieval` overlay、vault、Pack、version 与编译时间；兼容解析时核对 JSON/Markdown、配置、layout/profile、warnings 与 chunk options 一致；layout 必须 matched 且 hashes 完整；确认本步仅写 artifacts

#### 流程控制

- 验收通过：转到 `done`。

- 验收失败：返回 `collect_vault`。

- 最多连续失败 `3` 次；达到上限后停止并报告阻塞。

<!-- END GENERATED SKILL INSTRUCTIONS -->
