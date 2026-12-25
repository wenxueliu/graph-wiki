"""Deterministic preparation for a live ``wiki-query`` invocation.

The fast query workflow spends most of its wall time in model/tool round trips,
not in the CLI. This module folds the mechanical part of steps 2 and 3 into one
call: clean the invocation, derive the stable query id, run the GraphRAG
pre-pass (before any page body is opened), choose the shape/scale constants and
write the pre-answer artifacts and inline the candidate evidence. The agent still
does the semantic work: scope, premise judgement and writing the answer.

It is deliberately read-only with respect to the vault. All writes go to the
invocation-scoped artifacts directory.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

from graph_wiki.frontmatter import frontmatter_block, scalar, tags as frontmatter_tags
from graph_wiki.graphrag import query as graph_query
from graph_wiki.page_sections import evidence_for_pages, term_variants
from graph_wiki.query_log import query_id as stable_query_id

_ROUTE_RE = re.compile(r"^\s*/?wiki[-_]query\b\s*", re.IGNORECASE)
_SELECTOR_RE = re.compile(r"^\s*@([\w.-]+)\s+")
_PROFILE_RE = re.compile(r"^\s*--(strict|fast)\b\s*", re.IGNORECASE)
_BLOCKED_TAG_RE = re.compile(r"visibility/[A-Za-z0-9_-]+", re.IGNORECASE)
DEFAULT_BLOCKED_TAGS = ("visibility/internal", "visibility/pii")
FAST_CANDIDATE_LIMIT = 2
FAST_EVIDENCE_SECTIONS = 5
FAST_WHOLE_PAGE_BODY_LINES = 100


class QueryPrepareError(ValueError):
    """The invocation cannot be prepared without changing the contract."""


def parse_invocation(invocation: str) -> dict[str, Any]:
    """Split a user invocation into question, profile and optional vault selector.

    Only leading routing/profile/selector tokens are removed. Whitespace in the
    remainder is collapsed so the value written to ``query-profile.json`` is
    the same string every consumer (graph query, log and query id) sees.
    """
    text = (invocation or "").strip()
    if not text:
        raise QueryPrepareError("invocation is empty")
    rest = text
    selector = None
    profiles: list[str] = []
    while True:
        match = _ROUTE_RE.match(rest)
        if match:
            rest = rest[match.end():]
            continue
        match = _SELECTOR_RE.match(rest)
        if match and selector is None:
            selector = match.group(1)
            rest = rest[match.end():]
            continue
        match = _PROFILE_RE.match(rest)
        if match:
            profiles.append(match.group(1).lower())
            rest = rest[match.end():]
            continue
        break
    if len(set(profiles)) > 1:
        raise QueryPrepareError("invocation contains conflicting --fast/--strict tokens")
    question = " ".join(rest.split())
    if not question:
        raise QueryPrepareError("question is empty after removing routing tokens")
    return {
        "question": question,
        "profile": profiles[0] if profiles else "fast",
        "profile_explicit": bool(profiles),
        "vault_selector": selector,
    }


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _atomic_write_json(path: Path, value: Any) -> None:
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _load_context(artifacts: Path) -> dict[str, Any]:
    path = artifacts / "wiki-context.json"
    if not path.is_file():
        raise QueryPrepareError(
            f"missing {path}; run the wiki-context resolver before query-prepare"
        )
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QueryPrepareError(f"cannot read {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise QueryPrepareError(f"{path} must contain a JSON object")
    return value


def _context_vault(context: dict[str, Any], override: str | None) -> Path:
    raw = str(context.get("vault_path") or "").strip()
    if not raw:
        raise QueryPrepareError("wiki-context.json has no vault_path")
    vault = Path(raw).expanduser().resolve()
    if override:
        requested = Path(override).expanduser().resolve()
        if requested != vault:
            raise QueryPrepareError(
                f"vault {requested} does not match the resolved context vault {vault}"
            )
    return vault


def _parse_blocked_tags(value: str | None, *, filtered: bool) -> list[str]:
    if value is None:
        return list(DEFAULT_BLOCKED_TAGS) if filtered else []
    tags = [item.strip() for item in value.replace(";", ",").split(",") if item.strip()]
    if filtered and not tags:
        return list(DEFAULT_BLOCKED_TAGS)
    invalid = [tag for tag in tags if not _BLOCKED_TAG_RE.fullmatch(tag)]
    if invalid:
        raise QueryPrepareError(f"invalid blocked tag(s): {', '.join(invalid)}")
    return tags


def _candidate_entry(candidate: dict[str, Any]) -> dict[str, Any]:
    return {
        "page": candidate.get("page", ""),
        "title": candidate.get("title", ""),
        "score": candidate.get("score", 0.0),
        "summary": candidate.get("summary", ""),
        "tier": candidate.get("tier", ""),
    }


_CJK_LATIN_BOUNDARY = re.compile(
    r"(?<=[\u3400-\u4dbf\u4e00-\u9fff])(?=[A-Za-z0-9])"
    r"|(?<=[A-Za-z0-9])(?=[\u3400-\u4dbf\u4e00-\u9fff])"
)


def _graph_query_question(question: str) -> str:
    """Separate adjacent CJK and Latin/digit runs for term-based retrieval.

    The GraphRAG prepass splits its query into whitespace-delimited terms. A
    mixed query such as ``开发多agent`` otherwise becomes one opaque term and
    misses English title/tag matches for ``agent``. This only affects search
    terms; the stored question and query id keep the user's original text.
    """
    return _CJK_LATIN_BOUNDARY.sub(" ", question)


def _intent_terms(query_terms: Iterable[str]) -> list[str]:
    """Expand query terms with the CJK/alphanumeric fragments used for sections."""
    seen: set[str] = set()
    joined: list[str] = []
    for value in query_terms:
        for term in [str(value), *sorted(term_variants(str(value)))]:
            folded = term.strip().casefold()
            if folded and folded not in seen:
                seen.add(folded)
                joined.append(folded)
    return joined


def _intent_score(candidate: dict[str, Any], terms: Iterable[str]) -> float:
    title = str(candidate.get("title") or "").casefold()
    summary = str(candidate.get("summary") or "").casefold()
    score = 0.0
    for term in terms:
        if term in title:
            score += 3.0
        if term in summary:
            score += 1.0
    return score


def _narrow_pages(
    pages: list[str],
    candidate_map: dict[str, dict[str, Any]],
    terms: Iterable[str],
    limit: int,
) -> list[str]:
    """Keep at most *limit* pages, ordered by query-term coverage of metadata."""
    ranked = sorted(
        enumerate(pages),
        key=lambda pair: (
            -_intent_score(candidate_map.get(pair[1], {}), terms),
            pair[0],
        ),
    )
    return [page for _, page in ranked[:limit]]


def _evidence_bodies(evidence_pages: list[dict[str, Any]]) -> list[dict[str, str]]:
    bodies: list[dict[str, str]] = []
    for page in evidence_pages:
        for selection in page.get("selections") or []:
            bodies.append({
                "page": str(page.get("page") or ""),
                "lines": f"L{selection['start_line']}-L{selection['end_line']}",
                "method": "full read" if page.get("read_mode") == "full" else "section",
            })
    return bodies


def _trace_argv(
    *,
    invocation: str | None,
    raw_original: str,
    artifacts: Path,
    vault_override: str | None,
    profile_override: str | None,
    query_shape_override: str | None,
    mode_override: str | None,
    index_only_override: bool,
    filtered_override: bool,
    blocked_tags_value: str | None,
) -> list[str]:
    argv = ["graph-wiki", "query-prepare"]
    if invocation is not None:
        argv += ["--invocation", raw_original]
    else:
        argv.append(raw_original)
    argv += ["--artifacts", str(artifacts)]
    if vault_override:
        argv += ["--vault", vault_override]
    if profile_override:
        argv += ["--profile", profile_override]
    if query_shape_override:
        argv += ["--query-shape", query_shape_override]
    if mode_override:
        argv += ["--mode", mode_override]
    if blocked_tags_value is not None:
        argv += ["--blocked-tags", blocked_tags_value]
    if index_only_override:
        argv.append("--index-only")
    if filtered_override:
        argv.append("--filtered")
    return argv


def _trace_payload(
    *,
    argv: list[str],
    retrieval_path: str,
    evidence_pages: list[dict[str, Any]],
    pages_read: int,
    qmd_status: str,
) -> dict[str, Any]:
    return {
        "retrieval_path": retrieval_path,
        "escalated": False,
        "commands": [
            {
                "argv": argv,
                "purpose": "GraphRAG pre-pass and inline evidence extraction",
                "exit": 0,
            }
        ],
        "files_scanned": pages_read,
        "hits": sum(len(page.get("selections") or []) for page in evidence_pages),
        "bodies_read": _evidence_bodies(evidence_pages),
        "raw_sources_consulted": [],
        "qmd": {"status": qmd_status, "ran": False},
        "notes": (
            "fast profile: query-prepare extracted inline evidence; the agent made no "
            "page-body reads."
        ),
    }


_VISIBILITY_TAG_RE = re.compile(r"visibility/([A-Za-z0-9_-]+)", re.IGNORECASE)


def _visibility_labels(path: Path) -> set[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return set()
    front = frontmatter_block(text)
    labels: set[str] = set()
    visibility = scalar(front, "visibility").strip().casefold()
    if visibility:
        labels.add(visibility)
    for tag in frontmatter_tags(front):
        match = _VISIBILITY_TAG_RE.fullmatch(tag.strip())
        if match:
            labels.add(match.group(1).casefold())
    return labels


def _filter_blocked(prepass: dict[str, Any], vault: Path, blocked: list[str]) -> None:
    """Drop blocked-visibility pages from every candidate/path projection."""
    blocked_set = {
        item.split("/", 1)[1].casefold() if "/" in item else item.casefold()
        for item in blocked
    }

    def allowed(page: str) -> bool:
        if not page:
            return False
        candidate = (vault / page).resolve()
        try:
            candidate.relative_to(vault.resolve())
        except ValueError:
            return False
        if not candidate.is_file():
            return False
        return not (_visibility_labels(candidate) & blocked_set)

    def keep_pages(values: Any) -> list[str]:
        return [str(item) for item in values or [] if allowed(str(item))]

    candidates = keep_pages(
        [item.get("page") for item in prepass.get("candidates") or [] if isinstance(item, dict)]
    )
    candidate_set = set(candidates)
    prepass["candidates"] = [
        item for item in prepass.get("candidates") or []
        if isinstance(item, dict) and str(item.get("page")) in candidate_set
    ]
    should_read = keep_pages(prepass.get("should_read"))
    prepass["should_read"] = should_read
    original_path = [str(item) for item in prepass.get("path") or []]
    path = keep_pages(original_path)
    prepass["path"] = path
    if len(path) != len(original_path):
        prepass["path_length"] = max(len(path) - 1, 0) if path else None
    allowed_pages = candidate_set | set(should_read) | set(path)
    prepass["path_edges"] = [
        edge for edge in prepass.get("path_edges") or []
        if isinstance(edge, dict)
        and all(
            not edge.get(key) or str(edge.get(key)) in allowed_pages
            for key in ("source_page", "target_page", "asserted_source_page", "asserted_target_page")
        )
    ]
    prepass["god_nodes_relevant"] = keep_pages(prepass.get("god_nodes_relevant"))


def _shape_from_prepass(prepass: dict[str, Any]) -> str:
    if str(prepass.get("answer_type", "")).strip().lower() == "gap":
        return "gap"
    if not prepass.get("candidates"):
        return "gap"
    return "direct"


def _retrieval_path(shape: str, scale: str) -> str:
    if shape in {"gap", "premise_false"}:
        return "coverage_scan"
    return "whole_read" if scale == "small" else "ladder"


def _render_query_context(
    *,
    profile: str,
    query_id: str,
    question: str,
    query_shape: str,
    scale: str,
    retrieval_mode: str,
    mode: str,
    index_only: bool,
    filtered: bool,
    blocked_tags: list[str],
    vault_pages: int,
    qmd_status: str,
    answer_type: str,
    retrieval_path: str,
    candidate_limit: int,
    read_budget: int,
    knowledge_profile: str,
    extras: Iterable[tuple[str, str]] = (),
) -> str:
    lines = [
        f"query_id: {query_id}",
        f"profile: {profile}",
        f"question: {question}",
        f"query_shape: {query_shape}",
        f"vault_scale: {scale}",
        f"retrieval_mode: {retrieval_mode}",
        f"mode: {mode}",
        f"index_only: {'true' if index_only else 'false'}",
        f"filtered: {'true' if filtered else 'false'}",
        f"blocked_tags: {', '.join(blocked_tags)}",
        f"vault_pages: {vault_pages}",
        f"qmd_status: {qmd_status}",
        "",
        f"- answer_type: {answer_type}",
        f"- retrieval_path: {retrieval_path}",
        f"- candidate_limit: {candidate_limit}",
        f"- read_budget: {read_budget}",
        f"- knowledge_profile: {knowledge_profile}",
    ]
    for key, value in extras:
        lines.append(f"- {key}: {value}")
    lines.append("")
    return "\n".join(lines)


def prepare_query(
    *,
    invocation: str | None = None,
    question: str | None = None,
    artifacts: Path,
    vault_override: str | None = None,
    profile_override: str | None = None,
    query_shape_override: str | None = None,
    mode_override: str | None = None,
    index_only_override: bool = False,
    filtered_override: bool = False,
    blocked_tags_value: str | None = None,
    top: int = 8,
    max_read: int = 3,
) -> dict[str, Any]:
    """Prepare one live query invocation and return a compact agent brief.

    ``invocation`` is the raw user invocation; ``question`` is accepted for
    callers that already stripped the routing tokens. Both go through the same
    deterministic cleaner, so a retry produces the same question and query id.
    """
    if invocation is None and question is None:
        raise QueryPrepareError("provide an invocation or a question")
    if invocation is not None and question is not None:
        raise QueryPrepareError("provide either --invocation or a question, not both")
    parsed = parse_invocation(invocation if invocation is not None else question or "")
    raw_original = invocation if invocation is not None else question or ""
    profile = (profile_override or parsed["profile"]).strip().lower()
    if profile not in {"fast", "strict"}:
        raise QueryPrepareError(f"invalid profile: {profile}")
    explicit = parsed["profile_explicit"] or profile_override is not None

    artifacts = Path(artifacts).expanduser().resolve()
    if not artifacts.is_dir():
        raise QueryPrepareError(f"artifacts directory does not exist: {artifacts}")
    context = _load_context(artifacts)
    vault = _context_vault(context, vault_override)
    if not vault.is_dir():
        raise QueryPrepareError(f"vault not found: {vault}")

    retrieval = context.get("retrieval") or {}
    retrieval_mode = str(retrieval.get("mode") or "live").strip().lower()
    if retrieval_mode != "live":
        raise QueryPrepareError(
            "query-prepare handles live retrieval only; "
            "pinned retrieval keeps the pack-search path"
        )
    pack_channel = str(retrieval.get("pack_channel") or "")
    qmd = context.get("qmd") or {}
    qmd_available = bool(qmd.get("available"))
    qmd_status = "configured_not_run" if qmd_available else "unavailable"

    clean_question = parsed["question"]
    identifier = stable_query_id(clean_question)
    prepass = graph_query(
        vault, _graph_query_question(clean_question), top_n=top, max_should_read=max_read
    )
    shape = (query_shape_override or _shape_from_prepass(prepass)).strip().lower()
    if shape not in {"direct", "gap", "premise_false"}:
        raise QueryPrepareError(f"invalid query shape: {shape}")
    stats = prepass.get("stats") or {}
    vault_pages = int(stats.get("indexed_pages") or 0)
    candidate_count = len(prepass.get("candidates") or [])
    scale = "small" if (vault_pages <= 12 or candidate_count <= 2) else "large"

    graph_index_only = bool(prepass.get("index_only"))
    index_only = bool(index_only_override or mode_override == "index_only" or graph_index_only)
    filtered = bool(filtered_override or mode_override == "filtered")
    if mode_override == "index_only":
        index_only = True
    elif mode_override == "filtered":
        filtered = True
    mode = mode_override or ("index_only" if index_only else "filtered" if filtered else "normal")
    if mode not in {"normal", "index_only", "filtered"}:
        raise QueryPrepareError(f"invalid query mode: {mode}")
    blocked_tags = _parse_blocked_tags(blocked_tags_value, filtered=filtered)
    if filtered:
        _filter_blocked(prepass, vault, blocked_tags)
        candidate_count = len(prepass.get("candidates") or [])
        scale = "small" if (vault_pages <= 12 or candidate_count <= 2) else "large"
        if query_shape_override is None and not prepass.get("candidates"):
            shape = "gap"

    retrieval_path = _retrieval_path(shape, scale)
    candidate_limit = FAST_CANDIDATE_LIMIT if profile == "fast" else 10
    should_read = [str(item) for item in prepass.get("should_read") or []]
    candidate_map = {
        str(item.get("page")): _candidate_entry(item)
        for item in prepass.get("candidates") or []
        if item.get("page")
    }
    evidence_terms = _intent_terms(stats.get("query_terms") or [clean_question])
    if profile == "fast":
        candidate_pool = should_read if should_read else [
            str(item.get("page")) for item in prepass.get("candidates") or [] if item.get("page")
        ]
        evidence_pages = _narrow_pages(candidate_pool, candidate_map, evidence_terms, candidate_limit)
        brief_should_read = [] if index_only else evidence_pages
    else:
        evidence_pages = []
        brief_should_read = should_read
    if index_only or shape in {"gap", "premise_false"}:
        read_budget = 0
    elif profile == "fast":
        read_budget = len(evidence_pages)
    elif scale == "small":
        read_budget = len(should_read)
    else:
        read_budget = 2

    profile_payload = {
        "profile": profile,
        "profile_explicit": explicit,
        "original_invocation": raw_original,
        "vault_selector": parsed["vault_selector"],
        "question": clean_question,
        "query_id": identifier,
        "run_id": artifacts.name,
    }
    _atomic_write_json(artifacts / "query-profile.json", profile_payload)
    _atomic_write_json(artifacts / "graph-prepass.json", prepass)
    context_extras = [
        ("retrieval_mode", retrieval_mode),
        ("pack_channel", pack_channel or "release"),
        ("qmd_transport", str(qmd.get("transport") or "")),
        ("qmd_search_mode", str(qmd.get("search_mode") or "")),
        ("vault", str(vault)),
    ]
    active_pack = (context.get("optional_metadata") or {}).get("active_knowledge_pack") or {}
    knowledge_profile = str(
        ((active_pack.get("knowledge_profile") or {}).get("contract") or {}).get("name")
        or active_pack.get("name")
        or "unknown"
    )
    _atomic_write_text(
        artifacts / "query-context.md",
        _render_query_context(
            profile=profile,
            query_id=identifier,
            question=clean_question,
            query_shape=shape,
            scale=scale,
            retrieval_mode=retrieval_mode,
            mode=mode,
            index_only=index_only,
            filtered=filtered,
            blocked_tags=blocked_tags,
            vault_pages=vault_pages,
            qmd_status=qmd_status,
            answer_type=str(prepass.get("answer_type") or ""),
            retrieval_path=retrieval_path,
            candidate_limit=candidate_limit,
            read_budget=read_budget,
            knowledge_profile=knowledge_profile,
            extras=context_extras,
        ),
    )

    inline_evidence: list[dict[str, Any]] = []
    if (
        profile == "fast"
        and shape == "direct"
        and not index_only
        and evidence_pages
    ):
        extracted = evidence_for_pages(
            vault,
            evidence_pages,
            terms=evidence_terms,
            max_sections=FAST_EVIDENCE_SECTIONS,
            whole_page_body_lines=FAST_WHOLE_PAGE_BODY_LINES,
        )
        inline_evidence = extracted["pages"]
    bodies = _evidence_bodies(inline_evidence)
    trace_written = False
    if profile == "fast" and shape == "direct":
        trace = _trace_payload(
            argv=_trace_argv(
                invocation=invocation,
                raw_original=raw_original,
                artifacts=artifacts,
                vault_override=vault_override,
                profile_override=profile_override,
                query_shape_override=query_shape_override,
                mode_override=mode_override,
                index_only_override=index_only_override,
                filtered_override=filtered_override,
                blocked_tags_value=blocked_tags_value,
            ),
            retrieval_path=retrieval_path,
            evidence_pages=inline_evidence,
            pages_read=len(evidence_pages),
            qmd_status=qmd_status,
        )
        _atomic_write_json(artifacts / "retrieval-trace.json", trace)
        trace_written = True
    if profile == "fast":
        chosen_pages = evidence_pages
        candidates = [
            candidate_map.get(page)
            or {"page": page, "title": "", "score": 0.0, "summary": "", "tier": ""}
            for page in chosen_pages
        ]
        candidate_evidence = {
            "candidates": candidates,
            "candidate_count": len(candidates),
            "candidate_limit": candidate_limit,
            "retrieval_path": retrieval_path,
            "vault_pages": vault_pages,
            "qmd": {"status": qmd_status, "ran": False},
            "evidence_terms": evidence_terms,
            "evidence": inline_evidence,
            "next_read_set": [] if (index_only or inline_evidence) else evidence_pages[:read_budget],
            "bodies_read": bodies,
        }
        _atomic_write_json(artifacts / "candidate-evidence.json", candidate_evidence)

    # Point at policy files instead of repeating them; fast evidence is inline
    # on purpose so the agent needs no additional page-body round trip.
    owner_rules_path = str((context.get("owner_rules") or {}).get("path") or "")
    writing_profile_path = str((context.get("writing_profile") or {}).get("path") or "")
    brief = {
        "schema_version": 1,
        "query_id": identifier,
        "profile": profile,
        "question": clean_question,
        "original_invocation": raw_original,
        "vault_selector": parsed["vault_selector"],
        "vault": str(vault),
        "retrieval_mode": retrieval_mode,
        "pack_channel": pack_channel or "release",
        "query_shape": shape,
        "vault_scale": scale,
        "vault_pages": vault_pages,
        "mode": mode,
        "index_only": index_only,
        "filtered": filtered,
        "blocked_tags": blocked_tags,
        "qmd_status": qmd_status,
        "answer_type": str(prepass.get("answer_type") or ""),
        "query_terms": list(stats.get("query_terms") or []),
        "evidence_terms": evidence_terms,
        "should_read": brief_should_read,
        "read_budget": read_budget,
        "candidate_limit": candidate_limit,
        "candidates": (
            candidates
            if profile == "fast"
            else [
                _candidate_entry(item) for item in prepass.get("candidates") or []
            ][:candidate_limit]
        ),
        "evidence": inline_evidence,
        "path": prepass.get("path") or [],
        "path_length": prepass.get("path_length"),
        "path_edges": prepass.get("path_edges") or [],
        "knowledge_profile": knowledge_profile,
        "owner_rules_path": owner_rules_path,
        "writing_profile_path": writing_profile_path,
        "artifacts": {
            "query_profile": str(artifacts / "query-profile.json"),
            "query_context": str(artifacts / "query-context.md"),
            "graph_prepass": str(artifacts / "graph-prepass.json"),
            "candidate_evidence": (
                str(artifacts / "candidate-evidence.json")
                if profile == "fast"
                else ""
            ),
            "retrieval_trace": (
                str(artifacts / "retrieval-trace.json")
                if trace_written
                else ""
            ),
        },
    }
    _atomic_write_json(artifacts / "query-brief.json", brief)
    brief["artifacts"]["query_brief"] = str(artifacts / "query-brief.json")
    return brief
