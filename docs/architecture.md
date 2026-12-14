English | [简体中文](architecture.zh-CN.md)

# Architecture

The wiki is the artifact. The agent is the maintainer. Obsidian is the viewer.

Transient workflow artifacts are not part of the wiki or an installed skill. Every top-level skill
invocation creates a unique `run_id` and absolute temporary `artifacts_dir`; its steps, retries, and
child workflows share that binding. A later invocation creates a different directory, preventing
context, plans, and reports from being mixed across runs.

Low-frequency Wiki context is compiled separately during setup into the configured persistent
snapshot under the vault metadata area. Runtime artifact directories link to this read-only
snapshot; they do not repeatedly embed the Profile, Layout, routing, owner rules, or Writing
Profile. Dynamic Job, manifest, index, hot-cache, and invocation state remains outside the compiled
snapshot lifecycle.

Skills tell an AI agent how to operate on the vault. Small dependency-free Python helpers handle
the parts that must be deterministic, including hashing, text range planning, and exact range
materialization; extraction and knowledge integration remain agent work.

## Knowledge Packs: Profile versus Layout

Each vault selects one **Knowledge Pack** during setup. A pack deliberately binds two contracts:

- The **Knowledge Profile** (`profile.json`) is semantic. It defines the vault's purpose and scope,
  its durable knowledge types, what extraction retains or omits, what evidence is authoritative,
  which checks establish trust, what makes knowledge stale, and how retrieval should rank evidence.
- The **Vault Layout** (`layout.json`, `routing.json`, and `routing.md`) is physical. It defines live
  content roots, system and skipped areas, path templates, naming placeholders, and deterministic
  page-type-to-path routing.

The distinction matters even though the current release packages them one-to-one. A software
Decision keeps the same meaning and evidence requirements whether it is stored flat under
`decisions/` or nested under a project; conversely, a generic `concepts/` directory does not tell an
agent whether it is compiling scientific evidence, historical interpretation, or software design.

One vault is assumed to serve one knowledge purpose. Setup therefore selects the pack once and
binds the Profile, Layout, and routing hashes in `_meta/knowledge-pack.json`. Ingest does **not** guess a new
domain for every source. It checks the source against the active Profile and follows the Profile's
`ask`, `stage`, or `reject` mismatch action. A source adapter answers only how to read a format; it
does not decide what the vault should remember.

The bundled packs are `default`, `software-knowledge`, and `book-knowledge`. They live in the
top-level `knowledge-packs/` product directory and are installed into the Python package as
`graph_wiki/_data/knowledge-packs/`. Workflows consume them through the shared Pack loader; they
do not own or embed Pack definitions.

## The four stages

Every time you feed the brain, it runs through these:

### 1. Ingest

Text ingest discovers local UTF-8 Markdown, plain-text, and reStructuredText files and offers two
entry points. `wiki-folder-ingest` is the recoverable Job/Packet pipeline. `wiki-ingest` is the
lightweight, skill-only path: a deterministic streaming chunker normalizes every Source File into
Ingest Documents, so a small file produces one document and a large file produces several.
Unsupported formats remain visible and are never silently decoded as text.

### 2. Pull information

Each pending Ingest Document is dispatched by the parent Agent to one fresh `general-purpose`
subagent with only its plan binding and frozen wiki context. The worker materializes exactly one
hash-verified range and treats it as a complete input document. Subagents do not share source bodies
or model context, so the original file size can never overflow a single session. Workers write
disjoint pages in parallel; a write to the same canonical page is serialized by the `page-write`
compare-and-swap described below.

In the recoverable `wiki-folder-ingest` path, small sources use inline integration while larger
ranges are extracted through bounded isolated workers into validated Packets. The durable Job owns
resume, ordering, staged review, and source-level completion.

#### Concurrency and locking

Ingest has one parallel window and one serial tail:

- **Parallel:** context resolution, planning, briefs/outlines, Packet extraction, and page writes
  whose canonical targets differ. These operations are read-only or touch one page each.
- **Serial:** two writers for the same canonical page, the special-file/manifest transaction at the
  end of an ingest, Job planning for one source root, and each `job.json` state transition.

The write boundaries use cross-process advisory locks (`flock` on POSIX, `msvcrt` on Windows), so a
crashed process cannot leave a stale lock behind:

- `page-write` takes a shared vault lock plus a per-page lock, compares the page's current SHA-256
  with the hash the worker read, then runs the page gate and replaces the file. Disjoint pages never
  contend; an exclusive finalize/delete/log-append waits for in-flight page transactions instead of
  indexing a page that is changing. A disagreement is a conflict (exit 3): the worker must re-read
  and merge again.
- The finalize transaction (rebuild `index.md`, append `log.md`, refresh `hot.md`, commit
  `.manifest.json`) holds one vault write lock for the whole read-modify-write sequence, so the
  second finalize re-reads the first one's result instead of overwriting its snapshot.
- Job planning holds a per-source-root plan lock; unit advancement and staged review decisions hold
  a per-Job lock.
- Maintenance workflows use the same primitives: `cross-linker`, `tag-taxonomy`, `wiki-dedup`,
  `wiki-synthesize`, `wiki-update`, and `daily-update` page edits go through `page-write`
  (`--maintenance` for legacy pages), while `hot.md`, `index.md`, taxonomy, and `.manifest.json`
  go through `special-write`. `log-append` is already locked, and the manifest remains the last
  write in dedup/update transactions.
- Lock files live under `_meta/.locks/` (plus one `.job-state.lock` per Job) and carry diagnostic
  metadata, but correctness comes from the OS lock, not the metadata.

The concurrency contract is normative:

- **No model calls under a lock.** Page composition, extraction, synthesis, and merge decisions
  happen before the locked commit; a lock only covers a deterministic file transaction.
- **No lock outlives a command.** Locks are acquired and released inside one CLI invocation. No
  workflow holds a lease across steps, model calls, or a human approval gate.
- **Every shared read-modify-write uses the owning CLI.** Direct edits of pages or special files
  bypass the contract; the worker and maintenance skills call `page-write`, `special-write`,
  `log-append`, and the Job state commands instead.
- **A conflict is never auto-resolved.** Exit `3` requires re-reading the current file, recomputing,
  and merging again; stale content is never retried.
- **The manifest is last.** A transaction may leave a recoverable partial state (page/index/log
  updated, manifest not yet committed), but it must never claim completion before the manifest.
- **Multi-step atomicity needs a batch CLI.** If a workflow requires all-or-nothing across several
  steps, put the deterministic apply into one command rather than adding a cross-command lock.

Each page also gets a 1–2 sentence `summary:` in its frontmatter at write time — later queries use this to preview pages without opening them. Queries hide `archived`/`sunset` pages and rank `draft`, `disputed`, and `deprecated` knowledge below settled pages, so disagreement stays visible without dominating results.

### 3. Merge

The lightweight worker directly merges new knowledge against existing canonical pages; contradictions and exact
source/document locators are retained. It applies the active Knowledge Profile before routing.
Ingest Document boundaries never become Wiki page boundaries. After page and special-file
validation, one atomic manifest record marks that document complete; failures leave no record and
are retried naturally. The recoverable path performs the equivalent merge through
`wiki-packet-integrate` and finalizes complete sources through `wiki-finalize-sources`.

### 4. Schema

The framework-wide provenance and tracking envelope is shared, while domain-specific knowledge
types and required fields come from the active Knowledge Pack. The agent maintains coherence:
categories stay consistent, wikilinks point to real pages, and the index reflects what's actually
there. Changing a vault to a different Pack is a content-aware migration, not an automatic schema
expansion during ingest.

`wiki-ingest` creates no Job, unit state machine, Packet, extraction dump, or durable worker
directory; `.manifest.json` itself is its completion ledger. `wiki-folder-ingest` intentionally
retains durable Jobs and Packets for interruption-safe resume and staged review.

## The loop

1. Agent resolves the vault path (`@name` → `.env` → `config` in the config directory; default `~/.graph-wiki`, or `<project>/.graph-wiki` when the project `.env` comes from the shipped template)
2. Agent reads `.manifest.json` to know what's already been done
3. Agent loads the active Knowledge Profile and Vault Layout from the bound Knowledge Pack
4. Agent reads the relevant skill for instructions
5. Agent uses its built-in tools to do the work
6. The selected skill runs either parent-dispatched Ingest Document subagents or Job-bound range workers
7. The selected completion boundary commits either one validated document or one complete source
8. Output is standard Obsidian-compatible markdown with frontmatter and `[[wikilinks]]`

## Content packs and retrieval indexes

The vault is the write model. A **Content Pack** is an immutable read model built
from one committed vault state: `manifest.json`, `inventory.jsonl`, `edges.jsonl`,
and a content-addressed body store under `<config-dir>/packs/<vault-id>/vN/`.
`pack_id` hashes page content, the active Knowledge Pack contract, visibility
filters, and the freshness policy. It excludes timestamps and retrieval indexes,
so rebuilding unchanged knowledge is a no-op and the content id is stable.

`graph-wiki pack build` adds one or more **Retrieval Indexes** under
`indexes/<engine>/`:

- `sqlite` — standard-library FTS5 with word + CJK bigram tokens.
- `sqlite-simple` — FTS5 with the simple tokenizer (Latin words + CJK unigrams).
- `zvec` — optional native BM25 with Jieba segmentation.

Each index records the `content_pack_id` it was built from and carries its own
`index_id`; changing engines or tokenizers rebuilds the sidecar without creating
a new knowledge version. Indexes are opened read-only.

`pack verify` recomputes the content id and every body hash with the standard
library only. `pack materialize` writes a read-only page tree for grep, and
`pack eval` replays a JSON query set to compare recall@k, MRR, nDCG, and latency
across engines. A Content Pack is not a Knowledge Pack: the latter is the domain
contract, the former is a release artifact derived from a vault.

## Two retrieval paths

Both paths coexist. Neither replaces the other, and neither is deprecated: choosing one is the
operator's call, and the question being asked is the usual guide. The default is
`WIKI_RETRIEVAL_MODE=live`; setting it to `pinned` makes the pinned path the default for
`wiki-query` and `graph-wiki query`. See [Retrieval mode](configuration.md#retrieval-mode).

| | Live path | Pinned path |
|---|---|---|
| Question | What does the wiki know now? | What does one released version contain, and can it be found? |
| Source | the live vault (`OBSIDIAN_VAULT_PATH`) | an immutable Content Pack (`pack_id` or channel) |
| Entry point | `wiki-query`; `graph-wiki query`, `context-pack`, `graph-query`, `graph-analyse` | `graph-wiki query --mode pinned`, `pack search`, `pack materialize` + grep, `pack diff` |
| Output | a cited answer, candidates, `should_read`, graph path | ranked pages or chunks with `pack_id` and `index_id` |
| Changes with the vault | yes | no — fixed until a new pack is built |
| Index | index/frontmatter + grep, optional QMD | pack index sidecars (`sqlite`, `sqlite-simple`, `zvec`) |
| Writes | one `QUERY` log entry | none |

Use the live path when the question is about current knowledge, or when the answer needs citations,
trust annotations, visibility filtering, or graph traversal. Use the pinned path when the result must
be reproducible: release review, version diffing, retrieval benchmarks, or a snapshot handed to a
downstream consumer.

Do not present pinned results as current knowledge. Report the `pack_id`/version with them, and run
`pack status` to detect drift between the channel pack and the live vault. QMD belongs to the live
path only; it never participates in a pack index or `pack_id`. The release gate stays deterministic
(`lint`, `quality`, `trust-check`, `pack verify`, `pack eval`); `wiki-query` is an agent workflow,
not a gate.

## Vault structure

This is the `default` Knowledge Pack layout. Other Packs provide different content roots; runtime
workflows enumerate the active Layout instead of assuming these directory names.

```
$OBSIDIAN_VAULT_PATH/
├── index.md                # Master index — every page, always current
├── log.md                  # Chronological activity log
├── hot.md                  # ~500-word semantic snapshot of recent activity
├── .manifest.json          # Ingest ledger: path, timestamps, pages produced
├── _meta/
│   ├── knowledge-pack.json # Active Pack identity and contract hashes
│   ├── taxonomy.md         # Controlled tag vocabulary
│   ├── ingest-jobs/        # Durable wiki-folder-ingest Jobs and bounded Packets
│   └── *.base              # Obsidian Bases dashboard definitions
├── _insights.md            # Graph analysis: hubs, bridges, dead ends
├── _raw/                   # Staging — drop rough notes, next ingest promotes them
├── _staging/               # Review queue when WIKI_STAGED_WRITES=true
├── _archives/              # Timestamped snapshots for rebuild/restore
├── _readouts/              # Narrative readouts from wiki-narrate
├── concepts/               # Abstract ideas, patterns, mental models
├── entities/               # Concrete things — people, tools, libraries, companies
├── skills/                 # How-to knowledge, techniques, procedures
├── references/             # Factual lookups — specs, APIs, configs
├── synthesis/              # Cross-cutting analysis connecting multiple concepts
├── journal/                # Time-bound entries — daily logs, session notes
└── projects/
    └── <project-name>.md   # One page per project, synced via wiki-update
```

Knowledge that's project-specific goes under `projects/`. Knowledge that's general goes in the global category directories. Both are cross-referenced with `[[wikilinks]]`.

Every page carries required frontmatter: `title`, `category`, `tags`, `sources`, `created`, `updated`.

Typed relationships use the 24 Penfield standard types (`part_of`, `causes`, `implements`,
`contradicts`, `supersedes`, and so on). Five legacy aliases — `uses`, `related_to`, `derived_from`,
`extends`, `replaces` — remain accepted for existing vaults, so the effective allowlist is 29 types;
owners can extend it further from the resolved vault config. One directional edge is normalized by
`(source, target, type)` and may be read from the framework's nested `relationships:` block, a
Wikilink Types top-level key such as `supports:`, or an inline alias such as
`[[Target|Target @supports]]`. New ingest/update writes keep all three projections synchronized;
query and graph consumers deduplicate them into one edge, while lint reports mismatches.

`hot.md` deserves a mention — it's a running semantic snapshot every write skill updates, so the next session picks up where the last one left off without crawling the whole vault.

## Core principles

- **Compile, don't retrieve.** The wiki is pre-compiled knowledge. Update existing pages — don't append or duplicate.
- **Track everything.** `.manifest.json` after ingesting; `index.md`, `log.md`, and `hot.md` after any write.
- **Connect with `[[wikilinks]]`.** This is what makes it a knowledge graph rather than a folder of files.
- **Frontmatter is required.** Every page, every time.
- **Single source of truth.** Visibility tags shape how content surfaces — they never duplicate or separate it.

## What we added on top of Karpathy's pattern

The [original gist](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) is the seed: compile knowledge once into interconnected markdown and keep it current, instead of asking an LLM the same questions repeatedly or running RAG every time. Here's what got built around it.

- **Delta tracking.** A manifest tracks every source file ingested. Come back later and it computes the delta, processing only what's new or changed. You're not re-ingesting your document library every time.

- **Project-based organization.** Knowledge is filed under projects when project-specific, globally when not. Both cross-referenced. Ten codebases, ten spaces in the vault.

- **Archive and rebuild.** When the wiki drifts too far from its sources, archive the whole thing (timestamped snapshot, nothing lost) and rebuild. Or restore any previous archive.

- **Context-bounded text ingest.** Markdown, text, and reStructuredText sources are deterministically
  partitioned into exact byte ranges. Agent histories retain dedicated ingest skills; other formats
  wait for explicit structure providers instead of unsafe generic fallbacks.

- **Cross-agent targeted search.** `/wiki-agent codex "rust ownership"` from inside Claude Code finds your Codex sessions on that topic, extracts the relevant blobs, distills them into pages, and returns a synthesized answer. Topic-first, not session-first. Each agent has its own extraction strategy. Pair with `/memory-bridge diff` to see what each tool uniquely contributed.

- **Audit and lint.** Orphaned pages, broken wikilinks, stale content, contradictions, missing frontmatter — plus a dashboard of what's ingested vs. pending.

- **Quality gate.** `graph-wiki quality` aggregates structure, provenance, trust, coverage,
  freshness, review SLAs, and contradiction/duplicate registers into one read-only report, with
  `--strict`, `--require-trust-ledger`, and daily delta modes for CI.

- **Identity resolution.** `wiki-dedup` finds pages covering the same concept under different names ("RSC" vs. "React Server Components") and merges them.

- **Optional cross-linking.** After ingest completes, run the cross-linker separately to scan for unlinked mentions and weave them into the graph; it is not part of the ingest Job completion boundary.

- **Tag taxonomy.** A controlled vocabulary in `_meta/taxonomy.md`, with a skill that audits and normalizes tags vault-wide.

- **Provenance tracking.** Every claim is tagged: extracted (default), `^[inferred]` (LLM synthesis), or `^[ambiguous]` (sources disagree). A `provenance:` block in frontmatter summarizes the mix per page, and `wiki-lint` flags pages drifting into mostly speculation. You can always tell what your wiki knows from what it guessed.

- **Trust ledger.** `graph-wiki trust-record` / `trust-check` record and validate human-approved confidence reviews against material fingerprints, so CI can gate on "a person actually checked this."

- **Explicit extension points.** PDF structure providers and multimodal/structured-data pipelines
  are deferred; unsupported inputs are reported with their detected kind and reason.

- **Wiki insights.** `wiki-status` can analyze the shape of the vault itself: top hubs, bridge pages (nodes whose removal would partition the graph), tag cluster cohesion, scored surprising connections, a graph delta since last run, and questions the structure is uniquely positioned to answer. Output goes to `_insights.md`.

- **Graph export and import.** `wiki-export` turns the wikilink graph into `graph.json`, `graph.graphml` (Gephi/yEd), `cypher.txt` (Neo4j), a self-contained interactive `graph.html`, or an OKF bundle. `wiki-import` reads any of it back.
- **Local graph viewer.** `graph-wiki serve` starts a read-only local server that renders the same page/relationship index as an interactive browser graph, with search, category/tag filters, and page details. The page owns a small `/api/graph` + `/api/page` backend; AI retrieval stays on the existing zvec/CLI path. See [Graph Viewer](viewer.md).

- **Tiered retrieval.** `wiki-query` reads titles, tags, and summaries first, opening page bodies only when the cheap pass can't answer. Say "quick answer" to force index-only mode. Query cost stays roughly flat from 20 pages to 2000.

- **Session brain.** A topic graph over your raw agent session history, so you can find the session where something happened. See [Session Brain](session-brain.md).

- **Staged writes.** Set `WIKI_STAGED_WRITES=true` and LLM-written pages queue in `_staging/` for review before landing in the live vault.

## Open Knowledge Format

The vault format is structurally conformant with [OKF v0.1](https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md) — markdown with YAML frontmatter, category subfolders, reserved `index.md`/`log.md`.

`wiki-export` (OKF mode) and `wiki-import` are the bridge: they translate between native frontmatter (`title`/`category`/`tags`/`sources`/`created`/`updated` + `summary`) and OKF (`type`/`title`/`description`/`resource`/`tags`/`timestamp`), making vaults exchangeable with any OKF tool.

The OKF round-trip is lossless. The `graph.json` round-trip is not — it carries structure, not page bodies.

## Repo layout

```
graph-wiki/
├── .skills/                             # ← Canonical skill definitions (source of truth)
│   └── <skill-name>/SKILL.md            #   50 skills — see docs/skills.md
│
├── knowledge-packs/                     # Bundled Profile + Layout packs (default, book-knowledge, software-knowledge)
├── workflows/                           # Behavioural source of truth for workflow-backed skills
│   ├── <name>.yaml                      #   22 workflows
│   ├── scripts/                         # Deterministic helpers the workflows call
│   └── templates/wiki-setup/            # Vault scaffold templates (index, log, hot, manifest, WRITING)
├── graph_wiki/                       # Python package — CLI, setup, sync, session brain
├── scripts/                             # Standalone helpers (daily-update, manifest, wiki-notify)
├── tools/                               # sync_workflow_skills.py, check_readme_sync.py
├── tests/                               # pytest suite
├── example/                             # Sample project (design, book) consuming a Knowledge Pack
├── extensions/brain-capture/            # Zero-build Chrome capture extension
│
├── CLAUDE.md                            # Bootstrap → Claude Code / Kilocode (→ AGENTS.md)
├── GEMINI.md                            # Bootstrap → Gemini CLI (→ AGENTS.md)
├── AGENTS.md                            # Bootstrap → Codex, OpenCode, Aider, Droid, Trae, Hermes, OpenClaw
├── .hermes.md                           # Bootstrap → Hermes (symlink → AGENTS.md)
├── .cursor/rules/graph-wiki.mdc      # Always-on → Cursor (alwaysApply: true)
├── .windsurf/rules/graph-wiki.md     # Always-on → Windsurf
├── .kiro/steering/graph-wiki.md      # Always-on → Kiro (inclusion: always)
├── .agent/rules/graph-wiki.md        # Always-on → Google Antigravity
├── .agent/workflows/graph-wiki.md    # Slash-command registry → Antigravity
├── .github/copilot-instructions.md      # Always-on → GitHub Copilot (VS Code Chat)
│
├── .claude/skills/   → symlinks to .skills/*   (created by setup)
├── .cursor/skills/   → symlinks to .skills/*
├── .windsurf/skills/ → symlinks to .skills/*
├── .agents/skills/   → symlinks to .skills/*
├── .pi/skills/       → symlinks to .skills/*
├── .cac/skills/      → symlinks to .skills/*   (CodeAgent)
├── .kiro/skills/     → symlinks to .skills/*
│
├── setup.py                             # One-command agent setup (cross-platform)
├── .env.example                         # Configuration template
└── docs/                                # You are here
```

Project-local symlink targets created by setup are listed in [Installation → What `python3 setup.py` wires up](installation.md#what-python3-setuppy-wires-up).

For the full pattern — three-layer architecture, page templates, project organization — read [`.skills/llm-wiki/SKILL.md`](../.skills/llm-wiki/SKILL.md).
