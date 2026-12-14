---
name: wiki-delete
description: "删除单个 Wiki 知识页面：默认先归档到 _archives/ 再移除，重建 index.md 并追加 DELETE_PAGE 日志；可选硬删除或保留 redirect stub。Use when the user says 删除页面、删掉这篇 wiki、移除这个文档、清理过期页面、delete wiki page、remove a vault page、archive and delete this page、/wiki-delete."
---

# wiki-delete

安全删除 **一个 live 知识页面**，并让 `index.md`、`log.md` 和 `_archives/` 保持一致。删除是破坏性操作，本 skill 先用 CLI 生成精确计划，经用户确认后才执行。

## 边界

- 只处理 active Knowledge Pack `content_roots` 内的 live 页面（如 `concepts/`、`entities/`、`projects/`）。
- 不删源文件（`_raw/`、`_staging/` 等系统区）、不删 `index.md`/`log.md`/`AGENTS.md`/`.manifest.json`，不碰 `.obsidian/`、`.env`、`_meta/`。
- 整库清空/重建用 `wiki-rebuild`；合并重复页用 `wiki-dedup`；源文件缺失只报告用 `wiki-status`，都不要走本 skill。
- 不自动改写入链，不手工编辑 `.manifest.json`（它保留 ingest 历史）。

## 模式

| 模式 | 行为 | 可恢复 |
|---|---|---|
| `archive`（默认） | 原页复制到 `_archives/<timestamp>-delete/pages/<path>`，写 `delete-meta.json`（sha256/reason/restore 提示），再移除 live 页 | 是，归档副本即恢复源 |
| `hard` | 直接 unlink，不写归档 | 否，只有用户明确要求永久删除时才用 |
| `redirect` | 先归档原正文，再把旧路径改写成 `redirects_to` + `lifecycle: archived` 的 redirect stub | 是，归档保存原正文 |

## 执行步骤

### 1. 解析 vault（`resolve_context`）

调用 `wiki-context` skill，取得 `wiki-context.json`，使用其中的 canonical vault 绝对路径。若解析失败或 vault 不可读，停止并报告，不要猜测路径。

### 2. 生成删除计划（`inspect_and_plan`）

先用页面路径调用 CLI，**不要加 `--yes`**：

```bash
graph-wiki delete <vault-relative-page> --vault "<canonical vault>" --json --pretty
```

读取计划并核对：

- `page` / `node_id` / `title` 是否就是用户指的那一页（标题或摘要有歧义时先读页面正文确认）；
- `mode` 是否符合预期（默认 `archive`）；
- `archive.path` 与 `archive.sha256`；
- `inbound_links`（哪些页面还链向它，删除后可能断链）；
- `index.entry`（将删除的 index 行）；
- 若用户要求 `--redirect-to`，确认目标页存在、不是 redirect stub、且不是自己。

CLI 在缺少 `--yes` 时只打印计划，退出码为 0，不写任何文件。

### 3. 人工确认门（`confirm`）

把计划用紧凑摘要展示给用户：页面标题、路径、删除模式、归档位置、入链数量与页面列表、index 行。

- 必须得到用户的明确确认（yes / 确认删除 / 同意执行）才能进入下一步。
- 用户未指定模式时默认 `archive`，不要擅自选 `hard`。
- `hard` 只能在用户明确说出“永久删除/不可恢复/直接删掉”后使用。
- 入链较多且用户希望保留可点击性时，建议 `--redirect-to` 到一个 canonical 页面。
- 用户拒绝或改变主意时，停止；不执行任何写入。

### 4. 执行删除（`apply`）

按已确认的模式执行，`--reason` 写清楚原因（它会进入归档 metadata 和日志）：

```bash
graph-wiki delete <page> --vault "<vault>" --yes --json --reason "<reason>"
graph-wiki delete <page> --vault "<vault>" --yes --hard --json --reason "<reason>"
graph-wiki delete <page> --vault "<vault>" --yes --redirect-to <canonical-page> --json --reason "<reason>"
```

解析 JSON 的 `status`：

- `ok`：继续验收；
- `failed`：不要宣称成功，按“失败处理”执行。

### 5. 验收（`verify`）

逐项核对实际磁盘状态与报告一致：

1. `archive`：live 页已不存在；归档页存在且大小/sha256 与计划一致；`delete-meta.json` 的 `page`、`reason`、`mode` 正确。
2. `hard`：live 页已不存在，且没有为本页新建 `_archives/` 目录。
3. `redirect`：旧路径仍存在，frontmatter 含 `redirects_to: "[[<target>]]"`、`lifecycle: archived`，正文已替换为一句重定向说明；归档中保留原正文。
4. `index.md` 不再出现该页条目，其他条目原样保留。
5. `log.md` 新增且仅新增一条 `DELETE_PAGE`，字段与操作一致。
6. 报告 `restore_errors` 为空（失败路径才会出现）。

### 6. 汇报（`report`）

向用户报告：删除的页面、模式、归档位置（可恢复路径）、日志事件、受影响的入链页面。若存在断链且未使用 redirect，建议对相关页面运行 `cross-linker` 或 `wiki-lint-consolidate`，不要把改写入链当作本 skill 的自动步骤。

## 失败处理

- `status=failed` 时，页面和 `index.md` 已尝试回滚；报告 `error` 与 `restore_errors`，不要重复执行同一操作。
- 若回滚也失败，明确列出仍不一致的文件，并指向归档副本作为恢复源；不要编辑 `_archives/` 内容。
- `hard` 模式在 unlink 之后才失败时，页面无法恢复：如实报告“页面已删除但 index/log 收尾失败”，不要建议重试删除。
- 任何情况下都不要用 `rm -rf`、文件管理器式批量删除或脚本递归清理作为补救。

## 恢复（人工）

需要恢复 `archive`/`redirect` 删除的页面时：

1. 按 `delete-meta.json` 的 `restore.from` 把归档页复制回 `restore.copy_to`；
2. 运行一次 ingest/维护流程（如 `wiki-ingest` 的 finalize 或 `daily-update`）让 `index.md` 重新登记该页；
3. 用 `graph-wiki lint` 确认链接与结构恢复。

## 验收清单

- [ ] 只删除目标页，未触碰系统文件、`_archives/`、`.obsidian/`、`.env` 或源文件
- [ ] 模式与用户确认一致，`hard` 有明确的永久删除授权
- [ ] 归档副本与报告 sha256 一致，`delete-meta.json` 字段完整
- [ ] `index.md` 无目标页条目，其他条目未被重写
- [ ] `log.md` 恰好新增一条 `DELETE_PAGE`
- [ ] redirect 模式下 stub 与目标页正确，原正文在归档中
- [ ] 失败/部分失败被如实报告，没有把未完成说成成功
