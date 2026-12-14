English | [简体中文](configuration.zh-CN.md)

# Configuration

## How config is resolved

The **config directory** holds `config` (the active vault), named profiles (`config.<name>`), and
`WRITING.md`. It defaults to `~/.graph-wiki`, but the shipped `.env.example` sets
`GRAPH_WIKI_CONFIG_DIR=.graph-wiki`, so setup-created projects keep it in-tree. That override
is read from the process environment first, then from the nearest `.env` walking up to `$HOME`; a
relative value resolves against the directory containing that `.env`. Relocating the directory moves
all three files together.

Skills resolve the vault path in this order:

0. **Inline vault override (`@name`)** — an `@<name>` token anywhere in a request resolves `<config-dir>/config.<name>` directly, overriding everything below, **for that request only**.
1. **Walk up from CWD** — look for a `.env` in the current directory, then each parent, up to `$HOME`. Stop at the first one containing `OBSIDIAN_VAULT_PATH`. An empty value there stops resolution and is treated as unconfigured; it never falls through to the config directory.
2. **Config file** — `<config-dir>/config`.
3. **Prompt setup** — if neither exists, you'll be told to run setup.

After resolving, skills also read `$OBSIDIAN_VAULT_PATH/AGENTS.md` if it exists. That's where you put owner-specific conventions — domain vocabulary, ingest preferences, writing style, project scoping — which override framework defaults for every skill.

Both the config file and `.env` use the same `KEY=value` format. Start from [`.env.example`](../.env.example).

### Keeping configuration inside a project

A project can be fully self-contained: put the vault path and a relative config directory in its
`.env`, and nothing is read from or written to your home directory. This is the default for a
`.env` created by setup, because the shipped `.env.example` sets
`GRAPH_WIKI_CONFIG_DIR=.graph-wiki`.

```bash
# <project>/.env
OBSIDIAN_VAULT_PATH=/absolute/path/to/vault
GRAPH_WIKI_CONFIG_DIR=.graph-wiki
```

```bash
cd /path/to/project
graph-wiki setup --vault /absolute/path/to/vault   # writes <project>/.graph-wiki/config
graph-wiki context-pack authentication            # finds the same project .env
```

Every vault-aware command uses the same order: `query`, `context-pack`, `lint`, `trust-record`,
`trust-check`, `validate`, `verify`, `doctor`, and `sync`. `@name` profiles resolve inside the
relocated directory too, so `config.work` next to the project `.env` is what
`--vault @work` reads.

## Local graph viewer and HTTP API

`graph-wiki serve` uses the same vault resolution as every other command (`--vault`, `@name`, the
nearest `.env`, then the config directory). The viewer itself needs no environment variables. Bind
address and port are per-invocation flags; see [Graph Viewer](viewer.md#quick-start).

The HTTP API is off unless `serve` runs with `--api`. `GRAPH_WIKI_API_TOKEN` supplies the bearer
token used for writes (`--api-write`) and for every route when the bind is non-loopback;
`--api-token` overrides it. When neither is set, `serve` generates the token once under
`~/.graph-wiki/state/<vault-id>/api/token` (mode 0600) and prints the path. See [HTTP API](api.md).

## Knowledge Packs and vault layouts

A Knowledge Pack is selected during setup and its stable binding is recorded as
`OBSIDIAN_KNOWLEDGE_PACK` in the resolved config. Each bundled pack under
`knowledge-packs/<name>/` contains a semantic `profile.json` plus the physical
`layout.json`, `routing.json`, `routing.md`, schema, terminology policy, rules, and vault template.

The Knowledge Profile defines purpose, scope, knowledge types, extraction policy, evidence checks,
freshness triggers, and retrieval priorities. The Vault Layout defines content roots, system areas,
path templates, and deterministic page routing. They are separate concepts but are shipped
one-to-one in the current version so a single setup choice produces a complete domain contract.

Setup records Profile, Layout, and routing integrity hashes in
`$OBSIDIAN_VAULT_PATH/_meta/knowledge-pack.json`. That marker travels with the vault and is the source of
truth for the active Knowledge Pack. Setup/repair reloads the named bundled contract and fails
closed when any recorded hash is stale; normal runs consume the resulting verified snapshot.
The compiled context exposes this contract as `optional_metadata.active_knowledge_pack`; downstream
skills do not reopen Pack files or reconstruct that value independently.

Setup also compiles the low-frequency context into
`$OBSIDIAN_VAULT_PATH/_meta/context/wiki-context.json`, or the absolute path selected by
`OBSIDIAN_CONTEXT_SNAPSHOT`. Normal workflows reuse that snapshot instead of expanding owner
rules, Writing Profile, Profile, Layout, routing, and stable metadata on every invocation. Run
setup/repair after intentionally changing any of those inputs.

Use `graph-wiki setup --list-knowledge-packs` to inspect available Knowledge Packs and select one during
setup with `--knowledge-pack`. One vault is assumed to serve
one knowledge purpose, so ingest checks source compatibility against the fixed Profile rather than
auto-detecting and switching domains. Changing an existing vault to another Pack requires a
content-aware migration; editing `.env`, renaming directories, or changing the marker by hand is
not a supported switch mechanism.

The bundled Knowledge Packs are:

- `default`: general-purpose concepts, entities, skills, references, and projects.
- `software-knowledge`: software-domain entities with explicit architecture and operations types.
- `book-knowledge`: books, authors, arguments, literary elements, and dated reading notes. It is
  optimized for book/text ingestion and does not provide software project routes.

Do not confuse a Knowledge Profile with either of these existing uses of “profile”:

- A **Named Vault Profile** such as `config.work` selects a vault via `@work`.
- The global **Writing Profile** in `WRITING.md` controls language and style only.

Neither changes what the active Knowledge Profile considers durable or authoritative.

## Global wiki writing profile

Setup creates `WRITING.md` in the config directory (`<project>/.graph-wiki` for setup-created projects; `~/.graph-wiki` when unset) on every platform. It never overwrites an existing
profile.
Use it for writing preferences shared across projects, for example:

```markdown
## Language

Write in Chinese. Keep technical identifiers in their original form.

## Tone and Voice

Be concise, direct, and practical.

## Avoid

Avoid filler, repetition, and unsupported claims.
```

Precedence is framework invariants and task requirements, then project `AGENTS.md`, vault
`AGENTS.md`, and finally global `WRITING.md`. The profile affects only newly drafted or rewritten
natural-language wiki content. It cannot change schema, provenance, JSON, structured logs, patches,
or pass-through source text. Missing, empty, or unreadable profiles do not block an operation.

The deterministic `lint`, `trust-record`, and `trust-check` commands use the same vault-scoped resolution: an explicit path uses no unrelated config, `@name` reads only `<config-dir>/config.<name>`, otherwise the nearest CWD `.env` wins before the config file. Schema settings are read from that same resolved config only, so one vault's lifecycle extensions cannot leak into another vault.

## Core

| Variable | What it does | Default |
|---|---|---|
| `OBSIDIAN_VAULT_PATH` | **Required.** Absolute path to your vault | — |
| `GRAPH_WIKI_CONFIG_DIR` | Relocates `config`, `config.<name>`, and `WRITING.md`. Environment or nearest `.env`; relative values resolve against that `.env` | `~/.graph-wiki`; shipped `.env.example` sets `.graph-wiki` |
| `GRAPH_WIKI_LOCK_TIMEOUT_SECONDS` | How long a writer waits for a vault, page, plan, or Job lock before failing | `120` |
| `GRAPH_WIKI_REPO` | Where this repo is cloned (set by setup; used for skill/asset lookups) | *auto* |
| `OBSIDIAN_SOURCES_DIR` | Comma-separated source directories to ingest documents from | *(empty)* |
| `OBSIDIAN_MAX_PAGES_PER_INGEST` | Max pages created or updated per ingest | `15` |
| `OBSIDIAN_LINK_FORMAT` | `wikilink` → `[[concepts/foo]]`, or `markdown` → `` [text](path.md) ``. Affects future writes only — existing content is never migrated | `wikilink` |
| `GRAPH_WIKI_API_TOKEN` | Bearer token for the `serve --api` HTTP API. Required for writes and for any non-loopback bind; `--api-token` overrides it | *(generated under the state directory)* |
| `LINT_SCHEDULE` | Health-check frequency: `daily` \| `weekly` \| `manual` | `weekly` |

### Stable compiled context

These variables are present in `.env.example`. Setup fills them when it creates a project `.env`;
empty values use the defaults below. They store names and absolute paths, not multiline rule or
routing content.

| Variable | What it does | Default |
|---|---|---|
| `OBSIDIAN_KNOWLEDGE_PACK` | Active atomic Profile/Layout/Routing pack | Name in `_meta/knowledge-pack.json` |
| `OBSIDIAN_OWNER_RULES_PATH` | Owner rules compiled into context | `<vault>/AGENTS.md` |
| `OBSIDIAN_WRITING_PROFILE_PATH` | Writing Profile compiled into context | `<config-dir>/WRITING.md` |
| `OBSIDIAN_VAULT_METADATA_DIR` | Stable vault metadata and Knowledge Pack marker root | `<vault>/_meta` |
| `OBSIDIAN_TAXONOMY_PATH` | Controlled taxonomy source | `<metadata-dir>/taxonomy.md` |
| `OBSIDIAN_CONTEXT_SNAPSHOT` | Persistent compiled context JSON | `<metadata-dir>/context/wiki-context.json` |

The manifest, index, hot cache, logs, ingest Jobs, current CWD, and inline overrides remain dynamic
runtime state. They are not treated as immutable merely because the stable context is compiled.

Local git repo clones work in `OBSIDIAN_SOURCES_DIR` (public or private, any host). Clone locally, then add the path. Repo directories are auto-detected via a `.git` folder and enumerated with `git ls-files`, so whatever the repo's own `.gitignore` excludes — `node_modules`, build output, venvs, secrets — is skipped automatically rather than relying on a hardcoded skip-list.

## History ingest

| Variable | What it does | Default |
|---|---|---|
| `CLAUDE_HISTORY_PATH` | Where to find Claude data | *auto-discovers from `~/.claude`* |
| `CODEX_HISTORY_PATH` | Where to find Codex data | `~/.codex` |
| `HERMES_HOME` | Hermes home for `/hermes-history-ingest` bulk ingest and `/wiki-agent hermes` topic-targeted ingest (`HERMES_HISTORY_PATH` is a legacy fallback) | `~/.hermes` |
| `OPENCLAW_HISTORY_PATH` | Where to find OpenClaw data | `~/.openclaw` |
| `COPILOT_HISTORY_PATH` | Where to find Copilot CLI data | `~/.copilot/session-state` |
| `PI_HISTORY_PATH` | Where to find Pi sessions | `~/.pi/agent/sessions` |
| `WIKI_SKIP_PROJECTS` | Comma-separated substrings; project dirs matching any are skipped during scan, delta, and manifest steps. e.g. `archived,scratch,sandbox` | *(empty)* |
| `WIKI_SESSION_BRAIN_DIR` | Where the session-brain sidecar is written | `~/.claude/session-brain` |

## Staged writes & trust

| Variable | What it does | Default |
|---|---|---|
| `WIKI_STAGED_WRITES` | When `true`, LLM-written pages land in `_staging/` for human review instead of the live vault. Promote them with `/wiki-stage-commit` | `false` — direct writes |
| `GRAPH_WIKI_OPS` | Enables operational event recording: viewer page views and CLI retrieval events. `serve --ops` also enables the viewer collector explicitly; `--no-ops` overrides this value. Explicit `graph-wiki ops` commands ignore the switch | `0` (off) |
| `GRAPH_WIKI_OPS_AGING_DAYS` | A page with no substantive change for this many days is reported as aging | `365` |
| `OBSIDIAN_TRUST_STRICT` | When `1`, `graph-wiki lint` treats missing trust fields, ledger errors, stale reviews, and score mismatches as failures rather than warnings. Same as `lint --strict-trust` | *(unset)* |
| `OBSIDIAN_ALLOWED_LIFECYCLES` | Comma-separated lifecycle extensions for this resolved vault | *(framework defaults only)* |
| `OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES` | Comma-separated relationship-type extensions for this resolved vault | *(framework defaults only)* |
| `OBSIDIAN_REQUIRED_TRUST_FIELDS` | Comma-separated effective required trust fields. Allowed values: `base_confidence`, `lifecycle`, `lifecycle_changed`, `updated`; unknown values fail closed | `base_confidence,lifecycle` for lint; also `updated` for standalone trust commands |
| `OBSIDIAN_SCHEMA_SOURCE` | Owner authority locator emitted in machine reports | `config:<resolved-config-path>` when overrides exist |

Schema resolution precedence is CLI flags > resolved environment/config values > framework defaults. Lifecycle and relationship-type extension lists are additive to framework defaults; CLI required-field values replace environment requiredness. CLI-only schema overrides use a `cli:<context>` source label rather than claiming a config-file provenance. If CLI and resolved config both contribute overrides, reports use `cli+config:<resolved-config-path>` unless `--schema-source` or `OBSIDIAN_SCHEMA_SOURCE` supplies the owner authority explicitly.

The four schema variables are `OBSIDIAN_ALLOWED_LIFECYCLES`, `OBSIDIAN_ALLOWED_RELATIONSHIP_TYPES`, `OBSIDIAN_REQUIRED_TRUST_FIELDS`, and `OBSIDIAN_SCHEMA_SOURCE`. When any is present, its value and every comma-separated entry must be non-empty after trimming whitespace. Empty values, repeated commas, and trailing commas fail closed with exit 1; remove the variable entirely to use framework defaults. The distributable `.env.example` documents safe commented examples for all four.

Staged pages aren't visible in Obsidian's graph until promoted. `wiki-status` lists pending staged
writes first when this mode is on. For text-ingest Jobs, staged units remain `awaiting_review` and
do not increase `units_integrated` or advance the permanent source manifest until every required
artifact is accepted and live. The `_staging/` directory is created at setup even when the mode is
off.

## Vault Skill Factory

`vault-skill-factory` turns mature curated pages into portable Agent Skills. Generated skills land in a **review directory** — never auto-installed, never written into `.skills/`.

| Variable | What it does | Default |
|---|---|---|
| `SKILL_FACTORY_OUTPUT_DIR` | Where generated skills are written | `<vault>/_generated-skills` |
| `SKILL_FACTORY_MATURITY` | Which lifecycle states count as mature enough to harvest (pages with `tier: core` also qualify) | `reviewed,verified` |

## Text ingest extraction and chunking

Text ingest V1 uses dependency-free UTF-8 byte budgets rather than a model-specific tokenizer.
`wiki-folder-ingest` resolves these values from the target vault's config and records the effective
values in each durable Job. A changed budget creates a new plan instead of resuming an incompatible
incomplete Job.

| Variable | What it does | Default |
|---|---|---|
| `WIKI_FOLDER_INGEST_MAX_EXTRACTION_WORKERS` | Maximum concurrent isolated unit-to-Packet extraction workers per Job; the host may impose a lower limit | `4` |
| `WIKI_TEXT_DIRECT_EXTRACT_MAX_BYTES` | Complete sources at or below this size use serial inline extraction/integration without a Packet file; `0` disables | smaller of `16000` and the hard maximum |
| `WIKI_TEXT_CHUNK_TARGET_BYTES` | Preferred UTF-8 byte size for each planned text unit | `48000` |
| `WIKI_TEXT_CHUNK_MIN_BYTES` | Minimum accumulated size before a heading becomes a preferred split point | half the target (`24000` by default) |
| `WIKI_TEXT_CHUNK_HARD_MAX_BYTES` | Absolute UTF-8 byte cap for each planned text unit | `64000` |
| `WIKI_TEXT_CHUNK_STRATEGY` | `adaptive_sections`, `strict_sections`, or an installed custom strategy name | `adaptive_sections` |
| `WIKI_TEXT_CHUNK_OPTIONS` | JSON object passed to the selected strategy | `{}` |

The three budgets must be positive integers, minimum ≤ target ≤ hard maximum, and the workflow hard
maximum cannot exceed 64,000 bytes. The direct-extraction threshold must be a non-negative integer
no larger than the hard maximum. Inline sources retain one logical unit for provenance, staged
review, resumability, and finalization, but do not create a Packet file. `adaptive_sections` merges adjacent short sections until the
minimum is reached and may merge a small tail above target when it remains within the hard maximum.
`strict_sections` preserves the legacy behavior where every heading-path change ends a unit. For
direct CLI use, the corresponding flags override command defaults per invocation.

Custom strategy names come from trusted installed Python packages using the
`graph_wiki.text_chunk_strategies` entry-point group. Selecting one executes that package's code;
do not configure an untrusted extension.

Extraction concurrency applies across packet units in the whole Job, including multiple units from
the same source document. Workers write distinct Packet files and never mutate shared wiki state. Completed Packets
are buffered and integrated serially in stable source/unit order, so increasing this value speeds up
extraction without making page writes concurrent.

PageIndex is not a V1 dependency. A future PDF pipeline may use it only as a structure provider
behind the local hard-budget splitter; PDFs remain explicitly unsupported until that pipeline exists.

## Retrieval mode

`WIKI_RETRIEVAL_MODE` chooses which path answers a query. It is read at runtime, so switching does
not require re-running setup or recompiling the context snapshot.

| Value | Behavior |
|---|---|
| `live` *(default)* | Answer from the current vault: GraphRAG/index, optional QMD, bounded body reads, typed graph. Every citation points at the live wiki. |
| `pinned` | Answer from the immutable Content Pack resolved from `WIKI_PACK_CHANNEL` (default `release`). Answers carry `pack_id`/version and are marked as not current knowledge. Fails closed when no pack exists. |

```env
WIKI_RETRIEVAL_MODE=live
WIKI_PACK_CHANNEL=release
```

Pinned retrieval needs a built pack (`graph-wiki pack build --index sqlite`). To query one version
instead of the channel, pass `--pack v41` (or a pack id/directory) to
`graph-wiki query --mode pinned`. See [Two retrieval paths](architecture.md#two-retrieval-paths).

## QMD semantic search (optional)

By default, `wiki-folder-ingest` and `wiki-query` use Grep/Glob — fully functional, no extra setup. If your vault grows large or you want concept-level matches across your sources, plug in [QMD](https://github.com/tobi/qmd), either through MCP or by letting the agent call the local `qmd` CLI.

QMD serves the live path only. Pinned retrieval over a Content Pack uses the pack's own index sidecars (`sqlite`, `sqlite-simple`, `zvec`); see [Two retrieval paths](architecture.md#two-retrieval-paths).

| Variable | What it does | Default |
|---|---|---|
| `QMD_WIKI_COLLECTION` | Collection indexing your compiled wiki pages — used by `wiki-query` | *(empty — disabled)* |
| `QMD_PAPERS_COLLECTION` | Collection indexing your raw source documents — used by the text-ingest pipeline | *(empty — disabled)* |
| `QMD_TRANSPORT` | `mcp` (agent-configured MCP server) or `cli` (local `qmd` binary) | `mcp` |
| `QMD_CLI_SEARCH_MODE` | `quality` (rerank, best relevance), `balanced` (`--no-rerank`), or `fast` (semantic only) | `quality` |
| `QMD_CLI` | Override the `qmd` binary path if it isn't on `PATH` | `qmd` |

**Setup:**

```bash
qmd collection add /path/to/vault --name my-wiki
qmd collection add /path/to/sources --name papers
```

```env
QMD_WIKI_COLLECTION=my-wiki
QMD_PAPERS_COLLECTION=papers
QMD_TRANSPORT=mcp
QMD_CLI_SEARCH_MODE=quality
```

> **The two collections must stay disjoint.** `wiki-query` treats them as separate layers — compiled knowledge vs. raw staging — and cites them separately. Since `OBSIDIAN_VAULT_PATH` contains `_raw/`, a plain `qmd collection add <vault>` merges the two layers and makes superseded drafts retrievable and citable as though they were compiled pages.
>
> QMD has no `--ignore` flag, so scope the collection by editing `~/.config/qmd/index.yml`:
>
> ```yaml
> collections:
>   my-wiki:
>     path: /path/to/vault
>     pattern: "**/*.md"
>     ignore:
>       - "_raw/**"
>       - "log.md"
> ```
>
> Then run `qmd update`.

**What changes when it's on:**

- `wiki-query` runs a semantic pass (lex+vec) against your wiki collection before falling back to Grep — finds conceptually related pages even when the exact terms don't match.
- `wiki-folder-ingest` coordinates Packet or inline transport integration against your papers collection before writing a new page — surfacing related sources, spotting contradictions, and deciding whether to create a new page or merge into an existing one.

Both degrade gracefully: with the collection names unset, they skip the QMD step silently and use Grep.

## `_raw/` staging directory

`_raw/` is a staging area inside your vault for unprocessed UTF-8 text captures. Drop supported text
files there and the next `wiki-folder-ingest` run processes them; after complete
integration, originals move to `_raw/_archived/` so they are preserved without being processed twice.

The fastest way to feed it during a live coding session:

```text
/wiki-capture --quick
```

It scans the current conversation, extracts bugs and gotchas, and writes structured draft files in under 60 seconds — no subagents, no manifest writes.

To promote everything waiting there:

```text
/wiki-folder-ingest promote my raw pages
```

The directory is created automatically by the selected workflow layout during `wiki-setup`.

### Browser capture extension

This repo includes a zero-build Chrome extension at [`extensions/brain-capture/`](../extensions/brain-capture/) for saving web pages and selected text straight into `_raw/`.

1. Open `chrome://extensions`
2. Enable **Developer mode**
3. Click **Load unpacked**
4. Select `extensions/brain-capture`

To find your configured `_raw` folder from a clone of this repo:

```bash
awk -F= '/^OBSIDIAN_VAULT_PATH=/{print $2 "/_raw"; exit}' "$(git rev-parse --show-toplevel)/.env"
```

## Syncing your vault to GitHub

Your vault is a directory of plain markdown files — push it to a private GitHub repo and you get version history, backup, and cross-device sync for free. `graph-wiki setup` offers to configure this during install; `python3 setup.py` delegates to it, so pip and source installs share one implementation (`graph_wiki/sync.py`) and an identical flow.

**What setup does:**

1. `git init` your vault if it isn't already a repo
2. Creates a `.gitignore` excluding Obsidian workspace/cache files
3. Sets the remote you supply — the vault's own `git remote`, not a config file, is the source of truth for whether sync is configured, so it can't drift
4. Optionally adds a `wiki-sync` shell alias
5. Optionally installs an hourly cron job

**Run a sync at any time:**

```bash
wiki-sync            # alias added by setup
graph-wiki sync   # or call it directly
```

Each run stages all changes, commits as `sync 2026-07-30 14:00`, and pushes.

**Configure it later, or by hand:**

```bash
graph-wiki sync-setup https://github.com/you/my-wiki.git
# or:
cd /path/to/your/vault
git init
git remote add origin https://github.com/you/my-wiki.git
```

**Hourly auto-sync via cron:**

```
0 * * * * graph-wiki sync --vault /path/to/your/vault >> ~/.graph-wiki/sync.log 2>&1
```

> Keep the repo **private** if your vault contains personal notes. Nothing is sent to any third-party service — your vault lives on your machines and in your GitHub account only.

## Visibility tags (optional)

Pages can carry a `visibility/` tag marking their intended reach. This is **entirely optional** — untagged pages behave exactly as they always have. The system stays single-vault, single source of truth.

| Tag | Meaning |
|---|---|
| *(none)* | Same as `visibility/public` — visible in all modes |
| `visibility/public` | Explicitly public |
| `visibility/internal` | Team-only — excluded in filtered mode |
| `visibility/pii` | Sensitive — excluded in filtered mode |

**Filtered mode** is opt-in, triggered by phrases like "public only", "user-facing answer", "no internal content", or "as a user would see it" in a query. Default mode shows everything.

`visibility/` tags are **system tags** — they don't count toward the 5-tag limit and are listed separately from domain/type tags in the taxonomy.
