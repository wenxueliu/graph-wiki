English | [简体中文](README.zh-CN.md)

# Documentation

Everything beyond the [README](../README.md) landing page. Every page ships in English and
Simplified Chinese; the links below point at the English originals.

| Page | What's in it |
|---|---|
| [Installation](installation.md) | pip, git clone, agent-driven setup, Skills CLI, multiple vaults |
| [Agent Compatibility](agents.md) | The full agent matrix and per-agent manual setup |
| [Skills Reference](skills.md) | All 50 skills, what each does, and its slash command |
| [CLI Reference](cli.md) | Every `graph-wiki` subcommand |
| [Configuration](configuration.md) | Every config variable, QMD semantic search, `_raw/` staging, GitHub sync |
| [Architecture](architecture.md) | The four ingest stages, vault structure, what we added to Karpathy's pattern |
| [Knowledge Quality](quality.md) | Quality dimensions, gates, the `quality` report, and CI enforcement |
| [Access Control](access-control.md) | Role-scoped content packs, token-gated retrieval gateway, and audit trail |
| [Operations](operations.md) | Page views, retrieval events, change history, version tracking, expiry, and metadata health |
| [Text Ingest Pipeline V1](ingest-pipeline-redesign.md) | Shipped text-only scope, independent partitioning, bounded Packets, resumable integration |
| [Session Brain](session-brain.md) | Topic graph over your agent session history |
| [Graph Viewer](viewer.md) | Local read-only browser graph with page details and a small JSON backend |
| [HTTP API](api.md) | Opt-in `/api/v1` routes for retrieval, context packs, lint, and token-guarded writes |
| [Contributing](contributing.md) | Adding skills, keeping the English and Chinese docs in sync |

New here? Read [Installation](installation.md), then [Skills Reference](skills.md).
