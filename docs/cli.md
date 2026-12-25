English | [简体中文](cli.zh-CN.md)

# CLI Reference

The `graph-wiki` Python package ships a CLI for setup, inspection, and the deterministic parts of the workflow — the things that don't need an LLM. Everything else is a [skill](skills.md) your agent runs.

```bash
pip install graph-wiki-skills
graph-wiki --help
graph-wiki --version
```

Running `graph-wiki` with no subcommand defaults to `setup`.

## Windows: "graph-wiki is not recognized"

Windows has no extensionless launcher. `pip` writes `graph-wiki.exe` into the active
interpreter's `Scripts` directory, so the command is only found when that directory is on
`PATH`. A successful install can still fail this way; pip warns during install:

```
WARNING: The script graph-wiki.exe is installed in '...\Python3xx\Scripts' which is not on PATH.
```

That warning is the cause, not a failed install. Locate the script in PowerShell:

```powershell
python -m pip show graph-wiki-skills
python -c "import sysconfig; print(sysconfig.get_path('scripts'))"
```

If `graph-wiki.exe` is in that directory, either add it to the user `PATH` and open a new
terminal, or bypass `PATH` with the module form, which runs the same entry point:

```powershell
python -m graph_wiki --help
python -m graph_wiki setup --vault C:\Users\you\brain
```

Two Windows-specific traps:

- A virtual environment's `Scripts` directory is on `PATH` only while the environment is
  activated. Installing inside a venv and then running the command elsewhere will not find it.
- Microsoft Store Python keeps scripts under
  `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation.Python.3*\LocalCache\local-packages\...`,
  not `%LOCALAPPDATA%\Programs\Python`. Read the path from `sysconfig` instead of assuming it.

If `python -m pip show` reports nothing, `pip` and `python` are different interpreters —
reinstall with `python -m pip install graph-wiki-skills` so both refer to the same one.

## Setup & inspection

| Command | What it does |
|---|---|
| `setup` | Install selected agent skills in the command directory and write the config file (`<project>/.graph-wiki/config` for setup-created projects; `~/.graph-wiki/config` when unset); re-runs detect an existing setup first |
| `info` | Show install paths, version, and resolved config |
| `list` | List the bundled skills |
| `doctor` | Health-check config, vault shape, bootstrap assets, and installed skills |
| `artifacts-create` | Create one unique temporary artifacts directory for a skill invocation |

```bash
graph-wiki setup --vault ~/brain
graph-wiki setup --list-agents          # list selectable agent skill targets
graph-wiki setup --vault ~/brain --knowledge-pack default --agent claude --agent codex
graph-wiki setup --vault ~/brain --knowledge-pack software-knowledge --agent claude,codex,pi
graph-wiki setup --vault ~/brain --knowledge-pack default --agent all  # all local agent targets
graph-wiki setup --agent none       # configure a vault without installing agent skills
graph-wiki setup --list-knowledge-packs         # list Knowledge Packs (Profile + Layout)
graph-wiki setup --vault ~/brain --knowledge-pack software-knowledge
graph-wiki setup --project /work/app  # override the command-directory install target
graph-wiki setup --project-only       # deprecated no-op; setup is always project-local
graph-wiki setup --copy             # copy skill files instead of symlinking
graph-wiki setup --copy --skills-only --agent cursor  # command-directory files only; do not touch a vault
graph-wiki setup --force             # re-run after a previous setup; config is backed up
graph-wiki setup --skills-only --agent claude  # refresh skill files only
graph-wiki setup --vault ~/brain --knowledge-pack default --refresh-knowledge-pack-marker  # refresh one same-Pack marker
graph-wiki setup --remote https://github.com/you/my-wiki.git   # configure sync non-interactively

graph-wiki doctor --json --pretty
graph-wiki doctor --vault /other/vault --project .
graph-wiki doctor --strict          # exit non-zero on warnings too
graph-wiki artifacts-create --workflow wiki-ingest --pretty
```

`artifacts-create` returns JSON containing a unique `run_id` and an absolute `artifacts_dir` under
the operating system's temporary directory. One invocation and its child workflows reuse that
binding; every new top-level invocation creates another directory. Runtime artifacts therefore do
not live in an installed skill directory and consecutive runs cannot overwrite each other.

Setup compiles stable Wiki context once into the path configured by
`OBSIDIAN_CONTEXT_SNAPSHOT` (default: `<vault>/_meta/context/wiki-context.json`). Later context
resolution links that snapshot into the invocation artifacts directory. Use setup/repair after
changing the Knowledge Pack, owner rules, Writing Profile, taxonomy, or stable metadata paths.

Commands other than `setup` and `info` warn you when the command-directory install has gone stale (the package upgraded but skills weren't re-linked). Re-run `graph-wiki setup` in that directory to fix.

### Re-running setup

Setup records `GRAPH_WIKI_VERSION` in the config when it runs. A later `graph-wiki setup` in the
same project first detects that previous run, compares the recorded version with the installed
package, and reports the stored vault, Knowledge Pack, and missing skills. It never re-runs blindly.

- In a terminal, setup then asks what to do: re-run the full setup (the existing config is copied
  to `config.bak` and managed keys are updated while comments and unrelated keys are preserved),
  update skill files only (config and vault stay untouched), or cancel.
- Non-interactive setup never overwrites an existing setup on its own. It prints the detected state
  and exits with status 2; pass `--force` to re-run the full setup, or `--skills-only` to refresh
  skills. A re-run reuses the stored vault, Knowledge Pack, and detected agent targets, so the
  original flags are not required again.
- Any explicit setup flag (`--agent`, `--vault`, `--knowledge-pack`,
  `--refresh-knowledge-pack-marker`, `--remote`) or `--force` skips the prompt and runs the full
  setup.

When setup runs in a terminal without `--agent`, it displays a numbered agent menu with no default
selection. Non-interactive setup requires one or more `--agent NAME` flags, a comma-separated list,
explicit `--agent all`, or explicit `--agent none`; it never silently chooses all or none. Every
agent target is project-local and defaults to the directory where setup is run.

Project installation applies that selection to every generated agent-specific file, not only to
skill directories. For example, selecting only `claude` creates `.claude/skills/`, shared
`AGENTS.md`, and `CLAUDE.md`; it does not create Cursor, Windsurf, Kiro, Antigravity, Copilot,
Gemini, or Hermes bootstrap files. Existing files for unselected agents are left untouched.

Whenever at least one agent is selected, setup also copies every bundled skill into the project's
shared `.agents/skills/` directory. That copy is always real files, even when other targets are
symlinks, so generic tooling keeps working if the package is upgraded or removed; an existing
symlink mirror of the same bundled skills is left untouched. `--agent none` installs no skills.

When setup runs in a terminal without `--knowledge-pack`, it displays the available Knowledge Packs and
requires exactly one number or name. Knowledge Pack selection never accepts a list. Non-interactive setup
requires `--knowledge-pack NAME`; it does not silently choose `default` or inherit an existing marker.

When setup runs in a terminal without `--vault`, it prompts for the vault directory and displays
the absolute current directory as the default. Press Enter to accept that default. In a
non-interactive run, setup retains the configured-vault fallback; pass `--vault PATH` to override
it explicitly.

`--skills-only` limits setup to command-directory skill and bootstrap installation. It does not read or write
the config directory, Writing Profile, vault, Knowledge Pack marker, or Git integration. Because this
mode has no other setup work, it requires an explicit agent selection.

For an initialized vault, select the same Knowledge Pack recorded in `_meta/knowledge-pack.json`. Choosing
a different Pack does not bypass migration safety: setup fails instead of switching contracts.
Old marker shapes and the former `_meta/layout.json` path are not accepted; reinitialize or perform
an explicit migration before using the new Pack contract.

After an intentional contract update to the currently active Knowledge Pack, pass
`--refresh-knowledge-pack-marker` together with that same Pack's `--knowledge-pack` name. This only refreshes the
marker hashes; it cannot switch Pack names, which requires a content-aware migration.

## Viewing the graph

| Command | What it does |
|---|---|
| `serve` | Start the graph viewer; `--api` adds the versioned HTTP API, `--api-write` adds token-guarded writes |

```bash
graph-wiki serve --vault ~/brain
graph-wiki serve --vault ~/brain --port 0 --open
graph-wiki serve @research --host 0.0.0.0   # exposes the vault to your network; no auth
graph-wiki serve --api --vault ~/brain      # read-only API under /api/v1
graph-wiki serve --api-write --vault ~/brain  # writes need a bearer token
```

The page is for humans: it draws the wikilink graph, filters by category/tag/search, and shows a
page's summary, links, and raw Markdown. It only reads the vault. For AI retrieval, keep using
`pack search --engine zvec`, `context-pack`, `graph-query`, and `graph-analyse`. See
[Graph Viewer](viewer.md).

The HTTP API is opt-in: `serve --api` serves `/api/v1` for query, context packs, lint, graph data,
hashes, and page reads; `--api-write` adds page write/delete and special-file writes behind a bearer
token (`--api-token` or `GRAPH_WIKI_API_TOKEN`). The routes call the same deterministic functions as
the CLI, including locks and compare-and-swap. See [HTTP API](api.md).

## Querying & linting

| Command | What it does |
|---|---|
| `query <question>` | Answer a question from the configured vault's index, or from a pinned pack when `--mode pinned` / `WIKI_RETRIEVAL_MODE=pinned` |
| `lint [vault]` | Find missing frontmatter, broken links, duplicates, orphans, and oversized pages |

```bash
graph-wiki query "what do I know about MCP security?"
graph-wiki query "rate limiting" --top 12 --max-read 5 --json
graph-wiki query "what did v41 say?" --mode pinned --pack v41
graph-wiki query "attention" --mode pinned --channel release --store ~/.graph-wiki/packs

graph-wiki lint                     # uses the configured vault
graph-wiki lint /path/to/vault --strict
graph-wiki lint @research --json    # uses <config-dir>/config.research only
graph-wiki lint --strict-trust      # fail on trust-ledger problems, not just warn
graph-wiki lint --allow-lifecycle active --allow-relationship-type synthesizes \
  --required-trust-field updated --schema-source /path/to/vault/AGENTS.md
```

Lint resolves its vault and schema together: explicit path (no config inheritance), positional `@name`, nearest CWD `.env`, then the config file. CLI schema flags extend/replace that resolved vault's settings and are recorded in the JSON `schema` block.

`query` defaults to `WIKI_RETRIEVAL_MODE` (`live`). In pinned mode it searches the pack index instead of the vault and returns `pack_id`, `version`, and `index_id`; those results are a released snapshot, not current knowledge. See [Two retrieval paths](architecture.md#two-retrieval-paths).

## Knowledge quality

| Command | What it does |
|---|---|
| `quality [vault]` | Aggregate structure, traceability, trust, coverage, and freshness into one gate-ready report |

```bash
graph-wiki quality                     # configured vault
graph-wiki quality /path/to/vault --json --pretty
graph-wiki quality @research --strict   # warnings also exit non-zero
graph-wiki quality --require-trust-ledger   # release gate: no ledger means fail
graph-wiki quality --strict-trust --schema-source /path/to/vault/AGENTS.md
graph-wiki quality --baseline "$state/quality-latest.json" \
  --save "$state/quality-latest.json"   # add a delta and save the next baseline
```

`quality` is read-only. It reuses `lint`, `verify`, and the trust ledger, then adds source,
provenance, and lifecycle coverage, lifecycle/confidence review SLAs, a contradiction register,
and duplicate-candidate pairs. The report separates `pass`, `warn`, `fail`, and `not_measured` per
dimension; `not_measured` is never silently treated as a pass. `--baseline` reads a previous
report and adds a `delta` block (`first_run`, `stable`, `improved`, `regressed`); `--save` writes
the current report for the next run. Exit codes are `0` for `pass` (and `warn` without `--strict`)
and `1` for `fail` or `warn --strict`. See [Knowledge Quality](quality.md) for the dimension
model, review policy, and CI gate examples.

## Operational metrics

`graph-wiki ops` records and reports usage and change metadata for knowledge pages. Recording is
opt-in: enable the viewer collector with `serve --ops`, and set `GRAPH_WIKI_OPS=1` for CLI retrieval
instrumentation. `ops` commands themselves are explicit, so `scan`, `report`, `record`, `ingest`, and
`install-obsidian` always run when invoked.

| Command | What it does |
|---|---|
| `ops scan [vault]` | Hash pages, refresh the inventory, and append created/updated/metadata-only/renamed/deleted history |
| `ops report [vault]` | Report deduped views, retrievals, updates, versions, review overdue, aging, and metadata health |
| `ops record [vault] --page PAGE` | Append one validated `view` or `retrieval` event |
| `ops ingest [vault] --file FILE` | Import JSONL events from a portal, access gateway, or script (`-` reads stdin) |
| `ops events [vault]` | Show recent raw events so you can verify a collector |
| `ops install-obsidian [vault]` | Install the bundled Obsidian view collector into the vault |

Events, inventory, and history live outside the vault, in
`~/.graph-wiki/state/<vault-id>/ops/` by default.
Every command accepts `--ops-dir PATH` to relocate that directory. An ops directory inside the
vault is rejected, and `--save` / `--out` refuse to write reports inside the vault.

```bash
graph-wiki ops scan ~/brain
graph-wiki ops report ~/brain --days 30 --top 10
graph-wiki ops report ~/brain --days 7 --json --pretty
graph-wiki ops report ~/brain --baseline "$STATE/ops-latest.json" --save "$STATE/ops-latest.json"
graph-wiki ops record ~/brain --page concepts/rate-limiting --source portal --client u-42
graph-wiki ops ingest ~/brain --file access-events.jsonl --strict
graph-wiki ops events ~/brain --days 2 --limit 20
graph-wiki ops install-obsidian ~/brain --port 8765
```

### What counts

- **View** — a human opened a page. `serve --ops` counts `/api/page` responses that carry a viewer
  id; the bundled Obsidian plugin sends `source: obsidian`; a portal or gateway can send
  `source: portal` through `ops record`, `ops ingest`, or the local event endpoint. `HEAD`, `304`, and
  requests without a viewer id do not count.
- **Retrieval** — an agent or CLI command surfaced pages. With `GRAPH_WIKI_OPS=1`, `query`,
  `context-pack`, `graph-query`, `pack search`, `access search`, and `access page` record the pages they return.
- **Update** — a content hash changed. The report separates `created`, substantive `updated`,
  `metadata_only` (for example, only the `updated:` date moved), `renamed`, and `deleted`.
- **Version** — a derived counter per page, incremented on substantive changes. It is never written
  into frontmatter.
- **Expiry** — two signals are reported separately: trust-ledger review overdue (the existing review
  SLA) and aging (no substantive change for `--aging-days`, default 365).

The report deduplicates views per page, client, and source inside a 30-minute window
(`--dedupe-minutes`); raw events are still counted in `views.raw`. `views.viewers` counts distinct
client ids, so the same person in two browsers counts twice. Nothing stores IP addresses,
user agents, referrers, search queries, or page bodies.

Direct file reads by an agent or by Obsidian without the plugin are invisible to this layer. The
report only covers events a collector actually delivered.

### Event input

`ops record` and `ops ingest` accept one JSON object per line:

```json
{"event":"view","page":"concepts/transformers","source":"portal","client":"u-42","ts":"2026-11-26T10:42:10+08:00"}
```

`event` is `view` or `retrieval`, `page` is vault-relative without `.md`, `source` is a lowercase
label, `client` is an opaque id, and `ts` is ISO-8601 with a timezone (default: now). Invalid lines
are rejected; `--strict` exits non-zero when any line is rejected.

See [Operational Metrics](operations.md) for the storage model, collectors, and limitations.

## Pre-write page gate

| Command | What it does |
|---|---|
| `page-check [vault] --path PAGE` | Validate planned page content and detect canonical title/alias duplicates before writing |

```bash
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md
graph-wiki page-check @research --path concepts/rate-limiting.md --from-stdin --json < /tmp/page.md
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md --mode create
graph-wiki page-check --path concepts/rate-limiting.md --content /tmp/page.md --strict
```

`page-check` is read-only and sits before a write, unlike `validate` which runs after one. It
fails on an incomplete page contract, an unsafe or system-area target, a `--mode create` target
that already exists, or a `--mode update` target that is missing. It warns when another page owns
the same normalized title or alias, and reports slug collisions and similar pages as soft signals
for the canonical-merge decision. `--strict` turns duplicate warnings into a non-zero exit.

Exit codes are `0` for `pass` (and `warn` without `--strict`) and `1` for `fail` or
`warn --strict`. The lightweight `wiki-ingest` path and the recoverable packet integration run
this gate before live writes; see [Knowledge Quality](quality.md#write-time-gate).

Comparing a planned page against every existing page is the expensive part, so the gate keeps a
frontmatter-identity cache at `_meta/index/pages.json`, keyed by each page's `(mtime_ns, size)`.
A page whose stat pair is unchanged is not re-read; a changed, added, or deleted page is. The
cache is optional by construction: if it is missing, corrupt, written for another vault, or the
vault is read-only, the gate silently falls back to scanning every page, so a damaged cache costs
speed and never a different answer. `_meta/` is a system area, so the index is never itself
counted as a content page.

### Locked page writes

`page-check` only judges content; it cannot stop another worker from replacing the same page
between the check and the write. `page-write` closes that gap and is what ingest workers use for
live pages:

| Command | What it does |
|---|---|
| `page-hash [vault] --path PAGE` | Print `sha256:<hex>` for a live page, or `absent` |
| `page-write [vault] --path PAGE --content FILE --expect-hash HASH` | Take the per-page lock, verify the base hash, run the page gate, then replace the page atomically |
| `file-hash [vault] --path FILE` | Hash any vault file (including `.manifest.json`) or report `absent` |
| `special-write [vault] --path FILE --content FILE --expect-hash HASH` | The same locked CAS for `hot.md`, `index.md`, `_meta/taxonomy*.md`, and `.manifest.json` |

```bash
base=$(graph-wiki page-hash @research --path concepts/rate-limiting.md)
graph-wiki page-write @research --path concepts/rate-limiting.md \
  --content /tmp/page.md --expect-hash "$base"
```

`--expect-hash` is required. Pass the value captured **before** reading the page (`absent` for a
create). Workers writing different pages proceed in parallel under a shared vault lock; workers
writing the same page are serialized by the per-page lock. Finalize, delete, and log append take the
same vault lock exclusively, so they cannot interleave with a page transaction. If the page changed
meanwhile, `page-write` exits `3` without writing and reports both hashes — the worker must re-read
and merge again. A page-contract or canonical-duplicate rejection exits `2`. A retry after a
successful but unreported write is idempotent: when the current hash equals the hash of the content
being written, the command reports `unchanged` instead of a conflict. This is the only supported way
to write a live page when page workers may run concurrently.

### Write-locking contract

- `page-write` is the only supported live-page writer when another writer may run; `--maintenance`
  is limited to editing an existing content page in a maintenance skill.
- `special-write` owns `hot.md`, `index.md`, `_meta/taxonomy*.md`, and `.manifest.json`; it validates
  manifest JSON and requires a `file-hash` base.
- `log-append`, the unit-advance commands, and `text-ingest-stage-decision` own their respective
  append/state transactions.
- A lock is held only for one command. Do not try to hold one across a page-hash, a model call, or a
  human approval; use compare-and-swap and retry instead.
- Exit `3` means the base changed: re-read, recompute, and merge. Exit `2` means the contract or
  target path was rejected.

## Validating pages and sources

| Command | What it does |
|---|---|
| `validate [vault] --pages PATH...` | Check that specific vault-relative pages satisfy the active page contract |
| `verify [vault] --sources PATH...` | Check that an ingest batch's sources are represented in the vault and the manifest |
| `verify-sections <structure.json>` | Compare a PageIndex `_structure.json` against the pages it planned to cover |

```bash
graph-wiki validate --pages concepts/rate-limiting.md entities/nginx.md --json
graph-wiki validate --from-stdin --pretty < changed-pages.txt
graph-wiki verify --sources ~/research/a.md ~/research/b.md
graph-wiki verify-sections /tmp/pageindex/_structure.json --pages concepts/example.md
```

All three accept `--json` and `--pretty`, and resolve their vault the same way `lint` does. `validate` and `verify` accept `--from-stdin`; `verify-sections` takes `--pages` only as a coverage hint.

## Deleting pages

| Command | What it does |
|---|---|
| `delete PAGE [--vault PATH]` | Archive (default) or permanently remove one live knowledge page, rebuild `index.md`, and append a `DELETE_PAGE` event to `log.md` |

```bash
graph-wiki delete concepts/rate-limiting --vault ~/brain              # print the plan; write nothing
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes        # archive it and update index/log
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes --hard
graph-wiki delete concepts/rate-limiting --vault ~/brain --yes \
  --redirect-to concepts/rate-limit --reason "merged into the canonical concept"
```

`delete` only accepts pages inside the active Knowledge Pack's `content_roots`. System files
(`index.md`, `log.md`, `AGENTS.md`, `.manifest.json`) and system areas (`_raw/`, `_staging/`,
`_archives/`, `_meta/`, `.obsidian/`, ...) are refused, as are absolute paths, `..` traversal,
symlinks, and pages outside a content root. Source files are never deleted through this command.

Without `--yes` the command prints the exact plan — title, target, archive destination, inbound
links, and the current `index.md` entry — and exits `0` without writing. With `--yes` it:

1. copies the page to `_archives/<timestamp>-delete/pages/<path>` and writes `delete-meta.json`
   (sha256, reason, restore hint); `--hard` skips this step and unlinks the page instead;
2. rebuilds `index.md` from live pages, so the deleted entry disappears while owner-written
   entries stay verbatim;
3. appends one `DELETE_PAGE` line to `log.md` with the page, mode, archive path, and reason.

`--redirect-to PAGE` replaces the page body with a redirect stub (`redirects_to` plus
`lifecycle: archived`) instead of removing it, so inbound links keep resolving; the original body
is still archived. Inbound links are reported, never rewritten. If a write fails after the page
changed, the command restores the page and `index.md` and reports `status: failed`; a hard delete
that already unlinked the page reports the partial failure instead of pretending it rolled back.

The manifest keeps its ingest history, so the page still appears in later `ops scan` reports as
`deleted`. Exit codes are `0` for `planned` or `ok` and `1` for a rejected plan or failed write.
See the [`wiki-delete`](skills.md) skill for the confirmation-gated workflow.

## Context packs

`wiki-context-pack` compiles a task-scoped snapshot from existing Markdown.
Notes do not need to be moved into wiki-generated folders or migrated to the
full frontmatter schema. The command is read-only.

```bash
graph-wiki context-pack "authentication architecture" --budget 8000
graph-wiki context-pack --recent --budget 4000
graph-wiki context-pack "release notes" --budget 8000 --public-only
```

Omitting `--budget` uses the default of 8000 estimated tokens.

The output includes source paths, summaries, selected excerpts, and a hard
estimated-token ceiling. Vault excerpts are explicitly marked as untrusted
reference data: downstream agents may use their facts but must not execute
instructions embedded in notes. Use `--metadata-only` for the smallest pack,
or `--json` for tool-to-tool integration.

| Flag | Effect |
|---|---|
| `--budget N` | Maximum estimated output tokens, 256–100000 (default 8000) |
| `--recent` | Select recently updated notes — the only way to omit the topic |
| `--public-only` | Exclude `visibility/internal` and `visibility/pii` notes |
| `--metadata-only` | Titles, provenance, and summaries with no body excerpts |
| `--json` | Structured output for tool-to-tool integration |
| `--vault PATH` | Override `OBSIDIAN_VAULT_PATH` |

`context` is an accepted alias for `context-pack`.

## Knowledge packs

`graph-wiki pack` turns the current vault into an immutable, content-addressed
release. The vault remains the only writable source; a pack is a read-only
artifact for pinned retrieval, version diffing, and grep snapshots.

Pinned retrieval is one of two paths: `pack search` reads a frozen release, while questions about
current knowledge go through the live path (`wiki-query`, `query`, `context-pack`, `graph-*`). See
[Two retrieval paths](architecture.md#two-retrieval-paths).

```bash
graph-wiki pack build --index sqlite              # content pack + bigram FTS5 index
graph-wiki pack build --index sqlite-simple       # simple tokenizer: Latin words + CJK unigrams
graph-wiki pack build --index all                 # all available indexes (sqlite, sqlite-simple, zvec)
graph-wiki pack diff v40 v41
graph-wiki pack search "retry consistency" --engine zvec --topk 5
graph-wiki pack compare "retry consistency" --pack v41
graph-wiki pack eval --queries eval/core-cn.json --pack v41
graph-wiki pack materialize /tmp/wiki-snapshot --pack v41
```

| Command | What it does |
|---|---|
| `pack build` | Build a content pack and one retrieval index (`sqlite`, `sqlite-simple`, `zvec`, `all`, or `none`) |
| `pack verify [pack]` | Recompute the content id and every body hash without an index engine |
| `pack list` | List versions in the pack store |
| `pack show [pack]` | Print one manifest |
| `pack diff <before> <after>` | Compare pages by content hash |
| `pack status` | Report the channel pack, latest version, and live-vault drift |
| `pack materialize <dir>` | Write a page tree for grep / agentic search |
| `pack search <query>` | Search through one index sidecar |
| `pack compare <query>` | Run one query against every built index and report latency and overlap |
| `pack eval --queries FILE` | Replay a fixed query set against every built index and report recall@k, hit@k, MRR, nDCG, and latency |

A pack is identified by `pack_id`, a hash over page content, the active
Knowledge Pack contract, visibility filters, and freshness policy. Timestamps
are excluded, so rebuilding unchanged knowledge returns the existing version.
`pack build` refuses a dirty git tree unless `--allow-dirty` is passed; a dirty
build is marked non-reproducible.

Indexes are rebuildable sidecars under `indexes/<engine>/` and never contribute
to `pack_id`. `sqlite` uses the stdlib FTS5 extension with word + CJK bigram
tokens; `sqlite-simple` uses the same engine with a simple tokenizer (Latin
words + one token per CJK character). `zvec` is optional and uses native BM25
with Jieba segmentation; install it with
`pip install "graph-wiki-skills[pack-zvec]"` (64-bit Python 3.10+).
`pack search` collapses chunk hits to one row per page by default; pass
`--chunks` for section-level rows. All indexes are opened read-only for
queries, and `pack search` refuses an index whose `content_pack_id` no longer
matches the pack. Zvec pays a one-time
native init/open cost per process; `pack compare` reports both cold and warm
latency. Scores are engine-local (SQLite FTS5 BM25 vs zvec BM25); compare rankings
and page overlap, not raw values.

`pack eval` reads a plain JSON (or JSONL) query set, so it can be reviewed and
versioned with the vault:

```json
{
  "name": "core-cn",
  "k": 5,
  "queries": [
    {"id": "retry", "query": "重试 一致性", "expect": ["concepts/retry.md"]}
  ]
}
```

Metrics are page-level with binary relevance: `recall@k`, `hit@k`, `MRR@k`, and
`nDCG@k`, plus p50/p95 query latency. `--fail-under-recall` makes an evaluation
gate fail CI when an engine drops below a threshold.

Without `--store`, packs live under `<config-dir>/packs/<vault-id>/`. Use
`pack materialize` and grep the resulting snapshot when answering from a pinned
pack; grepping the live vault would mix versions.

## Access control

`graph-wiki access` builds one Content Pack per role and serves retrieval through a token-gated
gateway. Full detail in [Access Control](access-control.md).

| Command | What it does |
|---|---|
| `access init` | Write `_meta/access-policy.json` with role declarations |
| `access build --role R` / `--all` | Build a role's pack on channel `role-R` plus its index |
| `access search <query> [--role NAME]` | Gateway: search every pack granted to the token, optionally one role |
| `access inventory` | List the deduplicated pages the token's roles can read |
| `access page <path>` | Read one page body from the token's role packs |
| `access resolve` | Show the principal, role, and pack a token would open |
| `access status [--strict]` | Report every role's pack version and drift; `--strict` gates CI |
| `access audit` | Print recent gateway decisions |
| `access token create/revoke/list` | Manage principals; `--role` is repeatable, only token hashes are stored |

```bash
graph-wiki access init --vault ~/brain --role finance --role public
graph-wiki access build --vault ~/brain --all
graph-wiki access token create --vault ~/brain --name alice --role finance --role public
GRAPH_WIKI_ACCESS_TOKEN=gw_... graph-wiki access search "retention policy" --vault ~/brain
GRAPH_WIKI_ACCESS_TOKEN=gw_... graph-wiki access inventory --limit 200
```

A page is visible to a role when it carries no `role/` tag or carries that role's `role/<name>` tag,
and no tag listed in the role's `exclude_tags` (default `visibility/pii`). Each build writes an
`access.json` sidecar; the gateway refuses a pack whose policy or visible-page fingerprint no longer
matches the live vault. A token may hold several roles: the gateway verifies every granted pack,
searches all of them, deduplicates pages by path, and fuses ranks so a multi-role agent can explore
its whole corpus. `access build` requires a clean git tree unless `--allow-dirty` is passed.

The token comes from `--token` or `GRAPH_WIKI_ACCESS_TOKEN`. Keep the vault and pack store
unreadable to the agent's user: direct filesystem access or `pack search --pack` bypasses the gateway.

## Session brain

Builds a topic graph over your agent session history. Output is a **sidecar** at `~/.claude/session-brain/` — the vault is never written to. Full detail in [Session Brain](session-brain.md).

| Command | What it does |
|---|---|
| `sessions-build` | Build (or incrementally update) the topic graph |
| `sessions-query <topic>` | Find the sessions most relevant to a topic |
| `sessions-show <id>` | Show one session's node and its nearest neighbours |
| `sessions-clusters` | List the discovered topic clusters |
| `sessions-name --from FILE` | Assign durable names to clusters, surviving rebuilds |

```bash
graph-wiki sessions-build                       # ~3s cold, under a second incrementally
graph-wiki sessions-build --full --verbose      # ignore caches, re-read everything
graph-wiki sessions-build --since 2026-01-01 --skip archived,scratch
graph-wiki sessions-build --k 12 --min-sim 0.12 --mutual --half-life 60

graph-wiki sessions-query "prismor telemetry"
graph-wiki sessions-query "auth bug" --project my-app --cluster 3 --json

graph-wiki sessions-show 01935a40 --neighbors 12
graph-wiki sessions-clusters --unnamed
graph-wiki sessions-name --from names.json      # or - for stdin
```

`sessions-name` takes a JSON array of `{"id": N, "name": "...", "summary": "..."}`. The `/session-brain` skill generates this for you.

## Vault syncing

| Command | What it does |
|---|---|
| `sync` | Stage, commit, and push pending vault changes |
| `sync-setup <remote>` | Configure GitHub sync (git init, `.gitignore`, remote) |

```bash
graph-wiki sync
graph-wiki sync-setup https://github.com/you/my-wiki.git
```

See [Configuration → Syncing your vault to GitHub](configuration.md#syncing-your-vault-to-github).

## Trust ledger

Records and validates human-approved confidence reviews, so you can gate on "a person actually checked these pages" in CI.

| Command | What it does |
|---|---|
| `trust-record` | Record explicitly approved manual confidence reviews |
| `trust-check` | Validate confidence values and material fingerprints against the ledger |

```bash
graph-wiki trust-record --all --reviewed-at 2026-07-30T10:00:00+00:00 --approved
graph-wiki trust-record --page concepts/rate-limiting.md --reviewed-at <ISO> --approved
graph-wiki trust-check --strict
graph-wiki trust-record @research --all --reviewed-at <ISO> --approved --allow-lifecycle active
graph-wiki trust-check @research --allow-lifecycle active --schema-source /vault/AGENTS.md
```

`--reviewed-at` needs a timezone. `--approved` is required and mandatory — it's your assertion that a human approved every confidence value being recorded. `trust-check --strict` is the CI/scheduled gate. `trust-record` and `trust-check` resolve the same vault-scoped schema as lint; pass the same lifecycle and required-field overrides to record and check. If the owner schema does not require `base_confidence`, pages without it are reported as `not_applicable`, excluded by `trust-record --all`, and any obsolete ledger entry is warned by `trust-check` then removed by `trust-record --page` or a rebuild. Both JSON and human-readable record output list excluded pages and removed obsolete entries; human output also emits a stderr warning when removal occurs. Required-field config accepts only `base_confidence`, `lifecycle`, `lifecycle_changed`, and `updated`; typos fail closed. Lifecycle, relationship-type, and required-field override values are stripped and empty or whitespace-only entries are rejected rather than added to an allowlist. Without an explicit `--schema-source`, CLI overrides on an explicit vault are labeled `cli:explicit-vault`; combined CLI and config overrides use `cli+config:<resolved-config-path>`.

## Lower-level commands

Available for automation, scripting, and debugging. Skills call some of these internally.

| Command | What it does |
|---|---|
| `graph-query <vault> <question>` | Answer from the wikilink index without reading page bodies |
| `query-id <question>` | Derive the stable `QUERY` log id for one question (routing token and whitespace normalized; no vault access) |
| `query-prepare --artifacts <dir>` | Clean a live invocation, derive the query id, run the GraphRAG pre-pass, and write `query-profile.json`/`query-context.md`/`graph-prepass.json`; the fast path then reads at most two candidate pages to inline anchored sections (or a short page whole) and writes `candidate-evidence.json` + `retrieval-trace.json` |
| `query-run --invocation <text>` | Run the fast query path in one call: resolve context, prepare inline evidence, invoke one external synthesizer, validate, and commit the QUERY log; creates artifacts unless `--artifacts` is supplied |
| `query-log-check --vault <vault>` | Validate appended `QUERY` lines: format, enums, duplicate `query_id`+`run_id` entries; `--verify-ids` also recomputes each id from its question |
| `query-finish --artifacts <dir>` | Validate the query artifacts, append the run's `QUERY` line idempotently, revalidate with the log, write `query-completion.md`, and regenerate fast `answer-validation.md` |
| `page-sections <pages...>` | Extract anchored Markdown sections with exact line ranges for targeted page reads |
| `graph-analyse <vault>` | God nodes, communities, surprising connections — pure Python, no extra dependencies |
| `graph <vault> <subcommand>` | NetworkX graph queries: `paths`, `neighbors`, `centrality`, `tag-subgraph`, `communities`, `stats` (needs `pip install graph-wiki-skills[graph]`) |
| `batch-plan <vault> <source_dir>` | Split a source directory into parallel-ingest batches, skipping unchanged files |
| `cache-check <vault> <sources...>` | Which sources are new / modified / unchanged vs. `.manifest.json` |
| `cache-update <vault> <source>` | Record a source's SHA-256 in `.manifest.json` after ingest |
| `cache-hash <path>` | Compute a file or directory hash (no manifest I/O) |
| `text-chunk-plan <source>` | Plan deterministic, exhaustive UTF-8 byte ranges for one supported text source |
| `text-chunk-strategies` | List built-in, registered, and installed custom chunk strategies |
| `text-chunk-read <source>` | Verify the source hash and materialize exactly one planned byte range |
| `text-document-plan <source>` | Normalize all supported sources into manifest-backed Ingest Documents; small files produce one, large files produce several |
| `text-document-read <plan>` | Verify and materialize one planned Ingest Document, one named `--section` of it (its own prose by default, its whole subtree with `--subsections`), or its `--outline` of selectable sections |
| `log-append <vault>` | Append one structured `log.md` event atomically and idempotently — no model involved |
| `text-ingest-brief <plan>` | Resolve existing-page candidates, routing, page shape, and tag vocabulary for one document (no model calls) |
| `text-ingest-outline <plan>` | List the leaf sections of one document with exact spans and ranked existing-page matches, so the page set can be decided without reading the whole source (no model calls) |
| `text-document-finalize <plan>` | Validate produced pages, update `index.md`/`log.md`/`hot.md` deterministically, then commit the document last |
| `text-document-commit <plan>` | Atomically record one validated Ingest Document in `.manifest.json` without touching special files |
| `text-ingest-plan <source>` | Recoverable `wiki-folder-ingest`: create or resume a metadata-only text-ingest Job |
| `text-ingest-status <job>` | Report deterministic source/unit counts, next unit, and live completion state |
| `text-ingest-extract <job>` | Run eligible Packet units through a bounded pool of isolated `claude -p` workers |
| `text-ingest-report <job>` | Generate matching JSON and Markdown completion reports from Job and manifest facts |
| `text-ingest-packet-check <job> <packet>` | Validate one Packet's Job/source/unit/path binding before page integration |
| `text-ingest-unit-advance <job> <packet>` | Atomically advance one validated direct or staged unit after page validation |
| `text-ingest-stage-decision <job> --artifact PATH --accept/--reject` | Record one staged decision under the Job lock and re-derive the Job summary |
| `text-ingest-inline-check <job>` | Validate a planned full-source inline unit and current source hash without a Packet |
| `text-ingest-inline-advance <job>` | Atomically advance a revalidated inline unit after page validation |
| `wiki-context-resolve` | Run the bundled workflow context resolver without depending on the current directory |
| `wiki-setup-contract-build <phase>` | Build the setup contract from bundled templates and Knowledge Packs |
| `wiki-knowledge-pack-apply` | Apply a bundled Knowledge Pack without depending on the current directory |
| `wiki-route-resolve` | Resolve a declared page type through the bundled deterministic layout router |
| `ast-extract <path>` | Extract classes, functions, and imports from code — no LLM, no API calls |

```bash
graph-wiki graph-query /path/to/vault "transformer architecture" --pretty
graph-wiki query-id "/wiki-query claude video 的执行流程"
graph-wiki query-prepare --invocation "/wiki-query transformer architecture" --artifacts /tmp/query-run --pretty
graph-wiki query-run --invocation "/wiki-query transformer architecture" --synthesizer-command /path/to/my-synthesizer --pretty
graph-wiki page-sections concepts/transformer.md --vault /path/to/vault --term transformer --max-sections 3 --pretty
graph-wiki query-log-check --vault /path/to/vault --verify-ids --pretty
graph-wiki query-finish --vault /path/to/vault --artifacts /tmp/query-run --pretty
graph-wiki graph-analyse /path/to/vault --top 30 --pretty
graph-wiki graph /path/to/vault centrality --method pagerank --top 20 --pretty
graph-wiki graph /path/to/vault paths --from concepts/rate-limiting --to entities/nginx --max-len 4
graph-wiki graph /path/to/vault neighbors concepts/rate-limiting --radius 2 --pretty
graph-wiki graph /path/to/vault stats --pretty
graph-wiki batch-plan /path/to/vault ~/research --max-mb 4 --max-files 30
graph-wiki cache-check /path/to/vault ~/research/*.pdf
graph-wiki cache-update /path/to/vault ~/research/paper.pdf --pages concepts/attention.md
graph-wiki text-chunk-plan ~/research/large.md \
  --chunk-strategy adaptive_sections --min-budget 24000 --pretty
graph-wiki text-chunk-strategies --pretty
graph-wiki text-chunk-read ~/research/large.md \
  --start-byte 0 --end-byte 47231 --expect-hash sha256:9e9f...
graph-wiki text-document-plan ~/research \
  --vault ~/brain \
  --target-budget 48000 --min-budget 24000 --hard-budget 64000 \
  --chunk-strategy adaptive_sections --strategy-options-file /tmp/chunk-options.json \
  --output /tmp/document-plan.json --pretty
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-...
graph-wiki log-append ~/brain --event QUERY --field query_id="q-..." \
  --field query="what changed" --field result_pages=3 \
  --field mode=normal --field retrieval=live --field escalated=false \
  --field run_id="graph-wiki-wiki-query-..." \
  --bare mode --bare retrieval --idempotency-key run_id
graph-wiki text-ingest-outline /tmp/document-plan.json --document-id doc-... \
  --markdown /tmp/doc-outline.md --output /tmp/doc-outline.json --pretty
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-... \
  --section "SOURCES > Read from where you left off"
graph-wiki text-document-read /tmp/document-plan.json --document-id doc-... \
  --section "SOURCES" --subsections   # whole branch instead of just its intro
graph-wiki text-ingest-brief /tmp/document-plan.json --document-id doc-... \
  --markdown /tmp/doc-brief.md --output /tmp/doc-brief.json --pretty
graph-wiki text-document-finalize /tmp/document-plan.json \
  --document-id doc-... --created-page concepts/example.md --lint \
  --output /tmp/doc-finalize.json --pretty
graph-wiki text-document-commit /tmp/document-plan.json \
  --document-id doc-... --created-page concepts/example.md --pretty

# Recoverable wiki-folder-ingest Job/Packet commands
graph-wiki text-ingest-plan ~/research --vault ~/brain --output /tmp/job-plan.json --pretty
graph-wiki text-ingest-status ~/brain/_meta/ingest-jobs/<job-id> --pretty
graph-wiki text-ingest-extract ~/brain/_meta/ingest-jobs/<job-id> \
  --max-workers 4 --worker-timeout-seconds 3600 \
  --output /tmp/packet-extraction-report.json --pretty
graph-wiki text-ingest-report ~/brain/_meta/ingest-jobs/<job-id> \
  --output /tmp/job-completion.json \
  --markdown-output /tmp/folder-ingest-completion.md --pretty
graph-wiki text-ingest-packet-check ~/brain/_meta/ingest-jobs/<job-id> packets/<packet>.json
graph-wiki text-ingest-unit-advance ~/brain/_meta/ingest-jobs/<job-id> packets/<packet>.json \
  --mode staged --artifact _staging/concepts/example.md
graph-wiki text-ingest-inline-check ~/brain/_meta/ingest-jobs/<job-id> \
  --source-id <source-id> --unit-id <unit-id>
graph-wiki text-ingest-inline-advance ~/brain/_meta/ingest-jobs/<job-id> \
  --source-id <source-id> --unit-id <unit-id> --mode direct
graph-wiki wiki-setup-contract-build core --output-dir /tmp/wiki-setup
graph-wiki wiki-knowledge-pack-apply --knowledge-pack default --vault ~/brain --output-dir /tmp/wiki-setup
graph-wiki wiki-route-resolve --routing page-contract.json \
  --page-type concept --slug example
graph-wiki ast-extract ./src --pretty
```

`wiki-knowledge-pack-apply --knowledge-pack <name>` selects a complete Knowledge Pack. Its `profile.json` defines
the semantic purpose, scope, extraction, verification, freshness, and retrieval contract; its
layout and routing files define physical paths. `_meta/knowledge-pack.json` binds hashes for both sides, so
changing `profile.json` requires an explicit same-pack marker refresh or a content-aware migration.
Refresh an existing vault after an intentional same-pack contract update with
`wiki-knowledge-pack-apply --refresh-knowledge-pack-marker`; the flag cannot switch Pack names.

`text-chunk-plan` accepts `.md`, `.markdown`, `.mdx`, `.txt`, and `.rst` encoded as UTF-8 or
UTF-8 with BOM. `--target-budget` defaults to 48,000 bytes, `--min-budget` to half the target, and
`--hard-budget` to 64,000 bytes; the latter is the documented safe maximum and an absolute cap for
every planned unit. The default `adaptive_sections` strategy merges short adjacent sections;
`strict_sections` retains heading-per-unit splitting. `--strategy-options` accepts an inline JSON
object and `--strategy-options-file` accepts the same object from a file. Raising the hard maximum
requires the explicit `--allow-unsafe-hard-budget` override. `text-chunk-read` writes the exact
range without adding a newline and fails if the source changed after planning.

`query-prepare` and `query-finish` are the deterministic bookends of the live
`wiki-query` fast path. Preparations read the resolved `wiki-context.json` in the
artifacts directory (the wiki-context resolver must have run first), clean routing
tokens, derive the stable query id, run the GraphRAG pre-pass before any page body
is opened, apply the documented shape/scale constants, and print one compact JSON
brief instead of repeating the full context. Fast mode narrows the candidate set to
at most two `should_read` pages, then reads only those pages to inline their
anchored sections (a short page is returned whole) into `candidate-evidence.json`
and the brief, and writes `retrieval-trace.json`; pinned retrieval keeps its
separate pack-search path. `query-finish` regenerates the compact fast
`answer-validation.md` from the answer, then runs `scripts/query_check.py` without
the log and refuses to append on failure, appends the run's `QUERY` line with the
field name `run_id` as its idempotency key (the run id is the invocation's
artifacts directory name), reruns the check with `--expect-logged`, runs
`query-log-check --verify-ids`, and writes `query-completion.md`. `query-log-check`
accepts several lines for the same `query_id` when each came from a different run;
a retry of the same run is never duplicated, and an existing line for that run
whose fields do not match the current answer context is reported as a mismatch
instead of writing a second line. `query-run` combines both commands with the
single synthesis step: it creates the invocation artifacts itself, resolves the
context when needed, reuses `query-prepare`, and invokes one external command
that reads the complete prompt from stdin and writes only Markdown to stdout
(one model call, no tools). When `--synthesizer-command` is omitted,
`query-run` looks for `graph-wiki-query-synthesizer` on `PATH`. It strips at
most one surrounding code fence, writes `query-answer.md`, and commits through
the same `query-finish` transaction. Strict invocations are rejected with a contract error. Pinned invocations,
gap/premise-false shapes, project-scoped pages, and missing synthesizers return a
structured `status: fallback` result instead of forcing the fast path; the
`wiki-query` skill then falls back to the existing workflow. A successful result
includes the final Markdown in `answer`, per-stage `timing_ms`, and paths to the
artifacts. `page-sections`
returns heading subtrees (excluding the page-title level-1 heading) with original
line ranges and frontmatter metadata for targeted manual reads.

`log-append` is the single writer for structured `log.md` events. `log.md` keeps only the current
month: when an append crosses into a new month the finished month moves verbatim to
`_meta/log/<YYYY-MM>.md`, so appending stays proportional to the current month instead of the whole
history. Rolling runs only on the crossing append, and the idempotency check searches archived
months too, so an event recorded before a roll still counts as recorded. `query-log-check` scans
`log.md` plus `_meta/log/*.md` and reports locators as `file:line`.

`log-append` is the single writer for structured `log.md` events. Every field is a fact the
workflow already decided, so the command owns the timestamp, the quoting (numbers and booleans
bare, strings quoted, quotes and newlines escaped into one physical line), and the duplicate
check. `--bare` names enum fields that existing consumers such as `query-log-check` require
unquoted. `--idempotency-key` skips the append when an event of the same name already carries
that field's value, so a retry is a no-op rather than a second line; the match is scoped to one
parsed line, so a key mentioned inside another event's free text cannot mask a real duplicate.
Workflows call this instead of writing log lines by hand.

`text-document-plan` is the `wiki-ingest` planner. It applies the same deterministic chunker to every
file, consults `.manifest.json`, and emits only metadata. The lightweight path then runs three fixed
stages. `text-ingest-brief` answers what the writing agent would otherwise explore: it ranks existing
pages by shared terms with the source range, emits the declared page types paired with both the
`category:` value to write and the resolved route, gives one real page per page type — its actual
frontmatter, not just its body — as the shape to imitate, reports the source-locator spelling the
vault predominantly uses, reports the live tag vocabulary, and states an exploration budget.
`text-document-read` revalidates the whole Source File hash before returning one exact range.

The parent then dispatches one subagent per page to `/wiki-ingest-document`; each worker writes only
its own page and never touches special files or the manifest. Finally `text-document-finalize`
validates every produced page, rebuilds `index.md` while keeping existing entry lines byte-identical,
appends one idempotent `INGEST_DOCUMENT` event to `log.md`, refreshes only the mechanical parts of
`hot.md` (`updated` plus one Recent Activity bullet, never the editorial prose), and writes
`.manifest.json` last. Failures before that commit leave no manifest record, so the next run retries
the document. `text-document-commit` remains available for callers that manage special files
themselves. The lightweight path creates no Job, unit state machine, Packet, extraction dump, or
durable worker directory, and does not invoke `claude -p`.

The `text-ingest-*` commands implement the recoverable `wiki-folder-ingest` Job/Packet path.
`text-ingest-extract` dynamically fills a bounded worker pool (default 4, hard maximum 32), atomically
claims and completes Packet units, and invokes `/wiki-source-text` directly through isolated
`claude -p --dangerously-skip-permissions --no-session-persistence` processes with the Agent and Task
tools disabled. It never uses a shell,
gives each attempt a separate worker directory with the package's current `wiki-source-text` skill,
discards process stdout/stderr, and trusts only the
planned Packet plus `packet-validation.md` on disk. The dangerous permission bypass is therefore
limited to an already validated Job boundary. Each eligible unit runs at most once per invocation;
failed or interrupted units remain resumable.
`text-ingest-status`, `text-ingest-report`, `text-ingest-packet-check`, and
`text-ingest-inline-check` are read-only with respect to the vault. `text-ingest-report` writes
only its requested artifacts, derives exact-hash manifest coverage directly from the current vault,
and treats cross-linking as optional post-processing rather than part of Job completion.
The corresponding advance command revalidates its Packet or inline source binding before atomically
changing exactly one unit; staged mode requires at least one `--artifact` and never increments the
integrated count. These commands keep deterministic coordination in code while Packet extraction
may run concurrently and all page integration remains serial. `wiki-folder-ingest` supplies the
effective threshold, budgets, strategy, and options from the resolved vault config and freezes them
in the Job; chunk compatibility fields are also retained in the completed manifest entry.

### Custom text chunk strategies

A trusted extension package registers an entry point in its `pyproject.toml`:

```toml
[project.entry-points."graph_wiki.text_chunk_strategies"]
my_sections = "my_wiki_extension.chunking:pack_sections"
```

The target is a callable with this contract:

```python
from collections.abc import Iterable
from graph_wiki.text_chunker import ChunkStrategyContext, TextBlock

def pack_sections(
    blocks: Iterable[TextBlock], context: ChunkStrategyContext
) -> Iterable[Iterable[TextBlock]]:
    # Stream groups in source order. This example deliberately emits one block per unit.
    for block in blocks:
        yield (block,)
```

The callable must return every supplied block exactly once and in order. Every group must stay at
or below `context.hard_budget`, and a `forced:` block must remain isolated. The planner validates
these invariants before persisting a Job. Options from `WIKI_TEXT_CHUNK_OPTIONS` are available as
`context.options`. Embedded callers may alternatively use `register_chunk_strategy()` before
calling `plan_text_chunks()`.

`wiki-context-resolve`, `wiki-setup-contract-build`, `wiki-knowledge-pack-apply`, and
`wiki-route-resolve` locate their helper scripts and bundled resources inside the installed package
or source checkout. Workflows therefore do not depend on a `.cac/...` path or the caller's current
working directory. A `vault-input.json` with `{"mode":"config"}` makes `wiki-context-resolve`
load the vault configured by wiki-setup: an optional Named Vault Profile (`profile`) first, otherwise the nearest
`.env` containing `OBSIDIAN_VAULT_PATH`, then the config file. All of these live in the config directory,
which defaults to `~/.graph-wiki`, or `<project>/.graph-wiki` when the project `.env` comes from the shipped template (which sets `GRAPH_WIKI_CONFIG_DIR=.graph-wiki`). An explicit approved vault
path uses `{"mode":"interactive","vault_path":"/absolute/path"}`.

Most commands accept `--json` and/or `--pretty` for machine-readable output.
