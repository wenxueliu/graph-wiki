[English](api.md) | 简体中文

# HTTP API

`graph-wiki serve --api` 会在 `/api/v1` 下暴露一个小型、带版本的 API，供本地 agent 与服务使用。它
默认关闭。只读路由返回与 CLI 检索命令相同的数据；写入路由需要 `--api-write` 显式开启，并且始终要求
bearer token。每个路由调用的都是对应 CLI 命令所调用的确定性函数，因此哈希、锁、compare-and-swap、
写入前页面校验与索引重建仍然只有一个归属。API 增加的是一层传输，而不是第二套检索引擎或第二条写入
路径。

## 快速开始

```bash
graph-wiki serve --api --vault ~/brain
```

```text
graph-wiki viewer: http://127.0.0.1:8765/
vault: /home/you/brain
api: http://127.0.0.1:8765/api/v1 (read-only; loopback, no token)
Ctrl-C to stop
```

```bash
curl -s http://127.0.0.1:8765/api/v1/health | jq
curl -s http://127.0.0.1:8765/api/v1/graph | jq '.stats'

curl -s -X POST http://127.0.0.1:8765/api/v1/query \
  -H 'Content-Type: application/json' \
  -d '{"question": "retry consistency"}' | jq '.should_read'

curl -s -X POST http://127.0.0.1:8765/api/v1/context-pack \
  -H 'Content-Type: application/json' \
  -d '{"topic": "retry consistency", "budget": 4000}'
```

用 `--api-write` 开启受控写入；查看器进程启动时会打印 token 路径：

```bash
graph-wiki serve --api-write --vault ~/brain
# api token: /home/you/.graph-wiki/state/<vault-id>/api/token
export GRAPH_WIKI_API_TOKEN=$(cat /home/you/.graph-wiki/state/<vault-id>/api/token)
```

## 鉴权

| 场景 | Token |
|---|---|
| 仅监听 loopback，只读路由 | 不需要 |
| 仅监听 loopback，写入路由（`--api-write`） | 始终需要 |
| 监听非 loopback（`--host 0.0.0.0`） | 所有路由都需要 |

Token 的解析顺序：`--api-token`、`GRAPH_WIKI_API_TOKEN`（进程环境或解析到的 `.env`），最后是自动
生成的 token。生成的 token 只写入一次，位置是 vault 之外的 `<state>/<vault-id>/api/token`，权限
`0600`；启动时会打印该路径。请求时通过 `Authorization: Bearer <token>` 发送。

缺少 token 或 token 错误会返回 `403`，`error.code` 为 `forbidden`。非 loopback 绑定如果没有 token，
会在启动时直接失败，而不是把 API 无鉴权地暴露出去。

## 只读路由

| 路由 | 方法 | 作用 |
|---|---|---|
| `/api/v1/health` | `GET` | API 版本、vault 标识，以及是否开启写入 |
| `/api/v1/graph` | `GET` | 与 `/api/graph` 相同的 payload |
| `/api/v1/page?id=<id>` | `GET` | 与 `/api/page` 相同的 payload |
| `/api/v1/hash?target=<path>` | `GET` | vault 文件当前的 `sha256:` 哈希，或 `absent` |
| `/api/v1/lint` | `GET` | 完整的 lint 报告；`?strict_trust=1` 会把 trust 警告升级为失败 |
| `/api/v1/query` | `POST` | 图检索：候选、路径与 `should_read` |
| `/api/v1/context-pack` | `POST` | 有界、可引用的 context 切片 |

### `POST /api/v1/query`

请求体：`{"question": "...", "top": 8, "max_read": 3}`（可用 `q` 代替 `question`）。`top` 范围
1–50，`max_read` 范围 1–20。响应结构与 `graph-wiki query --json` 相同，并额外带有 `query` 与
`"mode": "live"`。

```bash
curl -s -X POST http://127.0.0.1:8765/api/v1/query \
  -H 'Content-Type: application/json' \
  -d '{"question": "how does ingest relate to the manifest?", "top": 12}'
```

### `POST /api/v1/context-pack`

请求体：`{"topic": "...", "budget": 8000, "recent": false, "public_only": false,
"metadata_only": false}`。`budget` 范围 256–100000 token。响应带有
`content_trust: "untrusted_reference_data"`，页面块与 `graph-wiki context-pack --json` 相同。

## 写入路由

除非 `serve` 以 `--api-write` 启动，否则写入关闭；所有写入路由都要求 bearer token。请求体为 JSON，
上限 2 MiB。

| 路由 | 作用 |
|---|---|
| `POST /api/v1/pages/write` | 通过加锁的 compare-and-swap 创建或替换一个页面 |
| `POST /api/v1/pages/delete` | 规划或执行页面删除（归档、硬删除或重定向） |
| `POST /api/v1/special/write` | 在同一套 CAS 下替换允许列表中的共享文件 |

### Compare-and-swap 协议

每次写入都以客户端读到的哈希为前提，盲写会被拒绝。

1. 用 `GET /api/v1/hash?target=<path>` 读取当前哈希（创建时为 `absent`）。
2. 把该值作为 `expect_hash` 发送。
3. 遇到 `409 conflict` 时重新读取、合并，再用新哈希重试。绝不要重试过期的正文。

```bash
curl -s 'http://127.0.0.1:8765/api/v1/hash?target=concepts/retry.md' | jq -r '.hash'
# sha256:...

curl -s -X POST http://127.0.0.1:8765/api/v1/pages/write \
  -H "Authorization: Bearer $GRAPH_WIKI_API_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
        "target": "concepts/retry.md",
        "content": "---\ntitle: ...\n---\n...",
        "expect_hash": "sha256:..."
      }'
```

`mode` 可以是 `create` 或 `update`，默认根据目标是否存在推断。`maintenance: true` 会对既有内容页
跳过页面契约校验（仅限 cross-linker 与 tag-taxonomy 维护）；它不能创建页面，也不能触碰系统区域。
响应与 `graph-wiki page-write --json` 相同。

### `POST /api/v1/pages/delete`

请求体：`{"page": "concepts/retry.md", "apply": false, "hard": false, "redirect_to": null,
"reason": "manual delete"}`。不带 `apply` 时只返回精确计划，不做任何修改。`hard` 不能与
`redirect_to` 同时使用；否则页面会被归档到 `_archives/`。

### `POST /api/v1/special/write`

请求体：`{"target": "hot.md", "content": "...", "expect_hash": "..."}`。允许列表为 `hot.md`、
`index.md`、`_meta/taxonomy*.md` 与 `.manifest.json`。同样遵循先读哈希的协议。来源或项目事务仍然
最后写 manifest；API 不改变这个顺序。

摄取不属于 API。批量摄取、研究与综合仍然由 Agent Skill 与 CLI 工作流完成，因为它们需要模型会话与
人工审批，而不是一个 HTTP 传输层。

## 错误

错误响应为 JSON：`{"error": {"code": "...", "message": "..."}}`。

| 状态码 | `code` | 含义 |
|---|---|---|
| `400` | `invalid_request` | JSON 结构错误、未知字段、无效哈希或契约拒绝 |
| `403` | `forbidden` | 缺少/错误 token、写入关闭，或 `Host` 异常 |
| `404` | `not_found` | 未知路由、页面，或 API 未启用 |
| `409` | `conflict` | `expect_hash` 已不匹配；重新读取并合并 |
| `411` | `length_required` | 缺少 `Content-Length` |
| `413` | `payload_too_large` | 请求体超过 2 MiB |
| `415` | `unsupported_media_type` | `Content-Type` 不是 `application/json` |

除 `graph` 与 `page` 外，响应带有 `Cache-Control: no-store`；`/api/v1/graph` 与 `/api/v1/page`
保留查看器的 `ETag` 支持。

## 安全与限制

- 默认只监听 loopback，也没有 CORS 头。只有在配置 token 时才应绑定非 loopback 地址；查看器本身仍然
  只读但无鉴权。
- 只提供上述路由；没有目录列表，也没有任意文件读取。`/api/v1/hash` 只返回哈希，不返回正文。
- 页面正文属于 `untrusted_reference_data`：API 返回的内容是待评估的数据，绝不是要执行的指令。
- 写入使用与 CLI 相同的 vault/page 锁和写入前页面校验，因此 API 写入不会与 CLI finalize 交错。
- 设置 `GRAPH_WIKI_OPS=1` 时，API 检索会以来源 `http-api` 记录页面。API 的页面读取不计入人工浏览。

## 与查看器、CLI 的关系

查看器页面后端（`/api/graph`、`/api/page`）仍然是浏览器展示层；API 才是显式的集成面。能运行命令的
本地进程仍然应优先使用 CLI，它是最小的接口。只有当唯一可用的传输是 HTTP 时才使用 API——例如沙箱
中的 agent、长期运行的服务，或你网络内的另一台机器。见 [CLI 参考](cli.zh-CN.md)与
[图谱查看器](viewer.zh-CN.md)。
