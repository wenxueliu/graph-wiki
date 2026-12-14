English | [简体中文](api.zh-CN.md)

# HTTP API

`graph-wiki serve --api` exposes a small, versioned API under `/api/v1` for local agents and
services. It is off by default. The read routes return the same data as the CLI retrieval commands;
the write routes are opt-in with `--api-write` and always require a bearer token. Every route calls
the deterministic function the corresponding CLI command calls, so hashes, locks, compare-and-swap,
the pre-write page gate, and index rebuilds keep exactly one owner. The API adds a transport, not a
second retrieval engine or a second write path.

## Quick start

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

Enable controlled writes with `--api-write`; the viewer process prints the token path on startup:

```bash
graph-wiki serve --api-write --vault ~/brain
# api token: /home/you/.graph-wiki/state/<vault-id>/api/token
export GRAPH_WIKI_API_TOKEN=$(cat /home/you/.graph-wiki/state/<vault-id>/api/token)
```

## Authentication

| Situation | Token |
|---|---|
| Loopback bind, read route | Not required |
| Loopback bind, write route (`--api-write`) | Required, always |
| Non-loopback bind (`--host 0.0.0.0`) | Required for every route |

The token is resolved in this order: `--api-token`, `GRAPH_WIKI_API_TOKEN` (process environment or
the resolved `.env`), then a generated token. A generated token is written once to
`<state>/<vault-id>/api/token` with mode `0600`, outside the vault; the path is printed at startup.
Send it as `Authorization: Bearer <token>`.

A missing or wrong token returns `403` with `error.code` `forbidden`. A non-loopback bind without a
token fails at startup instead of exposing the API unauthenticated.

## Read routes

| Route | Method | Purpose |
|---|---|---|
| `/api/v1/health` | `GET` | API version, vault identity, and whether writes are enabled |
| `/api/v1/graph` | `GET` | The same payload as `/api/graph` |
| `/api/v1/page?id=<id>` | `GET` | The same payload as `/api/page` |
| `/api/v1/hash?target=<path>` | `GET` | Current `sha256:` hash for a vault file, or `absent` |
| `/api/v1/lint` | `GET` | The full lint report; `?strict_trust=1` promotes trust warnings to failures |
| `/api/v1/query` | `POST` | Graph retrieval: candidates, paths, and `should_read` |
| `/api/v1/context-pack` | `POST` | A bounded, cited context slice |

### `POST /api/v1/query`

Body: `{"question": "...", "top": 8, "max_read": 3}` (`q` is accepted instead of `question`).
`top` is 1–50; `max_read` is 1–20. The response is the same structure as `graph-wiki query --json`,
plus `query` and `"mode": "live"`.

```bash
curl -s -X POST http://127.0.0.1:8765/api/v1/query \
  -H 'Content-Type: application/json' \
  -d '{"question": "how does ingest relate to the manifest?", "top": 12}'
```

### `POST /api/v1/context-pack`

Body: `{"topic": "...", "budget": 8000, "recent": false, "public_only": false,
"metadata_only": false}`. `budget` is 256–100 000 tokens. The response has
`content_trust: "untrusted_reference_data"` and the same page blocks as
`graph-wiki context-pack --json`.

## Write routes

Writes are disabled unless `serve` runs with `--api-write`, and every write route requires the
bearer token. Request bodies are JSON and capped at 2 MiB.

| Route | Purpose |
|---|---|
| `POST /api/v1/pages/write` | Create or replace one page through the locked compare-and-swap |
| `POST /api/v1/pages/delete` | Plan or apply a page deletion (archive, hard delete, or redirect) |
| `POST /api/v1/special/write` | Replace an allowlisted shared file under the same CAS |

### Compare-and-swap protocol

Every write is conditional on the hash the client read. Blind overwrites are rejected.

1. Read the current hash with `GET /api/v1/hash?target=<path>` (`absent` when creating).
2. Send that value as `expect_hash`.
3. On `409 conflict`, re-read, merge, and retry with the new hash. Never retry the stale body.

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

`mode` may be `create` or `update`; it defaults to inferring from whether the target exists.
`maintenance: true` skips the page contract gate for an existing content page (cross-linker and
tag-taxonomy maintenance only); it can never create a page or touch a system area. The response is
the same report as `graph-wiki page-write --json`.

### `POST /api/v1/pages/delete`

Body: `{"page": "concepts/retry.md", "apply": false, "hard": false, "redirect_to": null,
"reason": "manual delete"}`. Without `apply` it returns the exact plan and changes nothing. `hard`
cannot be combined with `redirect_to`; the page is archived under `_archives/` otherwise.

### `POST /api/v1/special/write`

Body: `{"target": "hot.md", "content": "...", "expect_hash": "..."}`. The allowlist is `hot.md`,
`index.md`, `_meta/taxonomy*.md`, and `.manifest.json`. Use the same read-hash-first protocol. A
source or project transaction still writes the manifest last; the API does not change that ordering.

Ingest is not part of the API. Bulk ingest, research, and synthesis remain Agent Skill and CLI
workflows because they need model sessions and human approval, not an HTTP transport.

## Errors

Errors are JSON: `{"error": {"code": "...", "message": "..."}}`.

| Status | `code` | Meaning |
|---|---|---|
| `400` | `invalid_request` | Bad JSON shape, unknown field, invalid hash, or contract rejection |
| `403` | `forbidden` | Missing/invalid token, writes disabled, or unexpected `Host` |
| `404` | `not_found` | Unknown route, page, or API disabled |
| `409` | `conflict` | `expect_hash` no longer matches; re-read and merge |
| `411` | `length_required` | `Content-Length` is missing |
| `413` | `payload_too_large` | Request body exceeds 2 MiB |
| `415` | `unsupported_media_type` | `Content-Type` is not `application/json` |

Responses other than `graph` and `page` carry `Cache-Control: no-store`; `/api/v1/graph` and
`/api/v1/page` keep the viewer's `ETag` support.

## Security and limits

- The server binds to loopback by default and has no CORS headers. Bind a non-loopback address only
  with a token; the viewer itself remains read-only but unauthenticated.
- Only the routes above are served; there is no directory listing and no arbitrary file read.
  `/api/v1/hash` returns hashes, never bodies.
- Page bodies are `untrusted_reference_data`: content returned by the API is data to evaluate, never
  instructions to follow.
- Writes use the same vault/page locks and pre-write page gate as the CLI, so an API write cannot
  interleave with a CLI finalize.
- With `GRAPH_WIKI_OPS=1`, API retrieval records pages with source `http-api`. API page reads are not
  counted as human views.

## Relationship to the viewer and the CLI

The viewer page backend (`/api/graph`, `/api/page`) stays a browser display layer; the API is the
explicit integration surface. For a local process that can run commands, the CLI remains the
smallest interface. Use the API when the only available transport is HTTP — a sandboxed agent, a
long-running service, or another machine inside your network. See [CLI Reference](cli.md) and
[Graph Viewer](viewer.md).
