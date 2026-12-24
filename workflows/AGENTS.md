# Workflow Authoring Rules

本文件适用于 `workflows/` 下的 workflow、辅助脚本和模板。公共 Knowledge Pack 位于
`knowledge-packs/`，不属于 workflow 资源。

## Workflow 与 Skill 同步

顶层 `workflows/<name>.yaml` 是运行行为的唯一事实来源，并且必须存在对应的
`.skills/<name>/SKILL.md`。同步器必须把 workflow 的字段完整、确定性地渲染为可直接执行的
Agent Skill Markdown 指令，不得把 YAML 原文交给 agent 在运行时解释；workflow 仍是行为事实来源。

修改任何顶层 workflow 后运行：

```bash
python tools/sync_workflow_skills.py
python tools/sync_workflow_skills.py --check
```

同步器只重写同名 `SKILL.md`，保留 skill 目录中的 `references/`、`scripts/` 与其他资源。
workflow 可用顶层 `references:` 声明按需读取的 reference 文件（`name.md: |` 块）；同步器按同一份
workflow 生成 `.skills/<name>/references/<name>.md` 并校验，主 `SKILL.md` 只列路径，不内联内容。
典型用法是把只供 strict/人工分支使用的长规则放在 reference 里，避免默认 fast 路径加载。

## 共享状态的写入边界

workflow 的 `do` 不得直接编辑共享状态；必须调用拥有该事务的确定性 CLI：

- 页面：读取前 `graph-wiki page-hash`，写入走 `graph-wiki page-write`；维护流程修改既有内容页时
  才允许 `--maintenance`，且不得用它创建页面或写 special/system 文件。
- 共享文件：`graph-wiki file-hash` + `graph-wiki special-write`；`index.md`、`hot.md`、
  taxonomy 与 `.manifest.json` 都走这条路径，manifest 必须是事务的最后一个永久写。
- 日志：`graph-wiki log-append`，必须带稳定 idempotency key；不得手写 `log.md`。
- Job 状态：使用 unit-advance / stage-decision 命令；不得手写 `job.json`。
- 锁只在一个命令内持有；禁止跨命令、跨模型调用或跨人工门持有 lease。跨命令一致性依赖 CAS 与
  幂等重试，不依赖 workflow 级锁。
- 冲突退出码 `3` 时必须重读、重算、重新归并；退出码 `2` 表示 contract/path 拒绝。
- 需要多步全有或全无时，新增确定性批量 CLI，不要用长租约锁。

## Step 单一职责

每个 step 只负责生成一种明确的目标状态或一组内聚 artifacts。若一个 step 同时处理彼此可以独立执行、失败或回滚的事项，必须拆分。

例如，config、Writing Profile、layout、core files、Stop hook、Git sync、QMD collection 和 QMD refresh 应分别属于不同 step。为本次生成动作记录 report，与生成目标状态属于同一职责。

## 运行产物隔离

每个顶层 workflow 必须声明 `artifacts_dir: invocation`。该声明要求每次顶层 invocation 创建唯一
`run_id` 和系统临时目录中的绝对 `artifacts_dir`；同一次执行的步骤、重试和子 workflow 继承同一
绑定，新的顶层执行必须创建新绑定。禁止把运行 artifacts 写入 skill 安装目录、源码目录或 vault，
也禁止通过 `latest` 或目录扫描复用其他 invocation。命令中的 `{{artifacts_dir}}` 是运行时绑定，
不是相对 skill 路径。

## `do` 是 Producer

`do` 只生成该 step 在 `output` 中声明的状态或 artifacts：

- 只读取 `input` 中声明的输入。
- 执行本 step 唯一职责所需的创建、更新或外部动作。
- 写出目标及对应 report。
- 可以采用原子写、missing-only、create-only 等生成策略。
- 不得在 `do` 中执行验收、校验、审计或通过/失败判定。
- 不得在 `do` 中重算 hash 来证明自己的输出正确。
- 不得调用 doctor、lint 或同一个生成器作为 verifier。
- 不得根据校验结果顺手修复其他职责的状态；需要修复时回到拥有该状态的 Producer step。

生成器内部可以保留防止路径逃逸、破坏性覆盖或非法输入的 fail-closed 安全护栏；这些护栏不替代 workflow 的独立 `check`。

## `check` 是 Verifier

每个包含本地 `do` 的 step 必须提供 `check` 或 `check_voting`，负责必要的独立验收：

- 独立读取声明的输入、输出和磁盘事实。
- 校验 schema、类型、路径、权限、完整性和副作用边界。
- 需要时独立重算 hash、inventory、routing 或 diff。
- 核对 output/report 与实际状态一致。
- 不得通过再次运行同一个生成器来证明生成结果正确。
- 失败时返回拥有该状态的 Producer step；无法定位单一责任时回到 plan step 重新规划。

调用子 workflow 的 delegation step 可以不重复子 workflow 的 check，但子 workflow 自身必须遵守本文件。

## 编写检查

提交 workflow 变更前确认：

1. step 的 `desc` 能用一个动词描述。
2. `do` 只产生 `output`，不包含“验证、校验、检查、核对、审计、重算”等 verifier 行为。
3. 每个本地 `do` 都有对应 `check` 或 `check_voting`。
4. 可独立失败或回滚的动作已经拆成不同 step。
5. 所有 `on_pass` / `on_fail` 都指向已声明 step 或 `done`。
6. 最终 completion step 只渲染交付 artifact；doctor 和最终对账位于其 check。
