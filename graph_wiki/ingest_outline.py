"""Deterministic section outline for one ingest document.

Before this existed, the parent agent had to read a whole source before it
could decide how many pages it should become and which existing pages each one
merges into. That put a full document read on the critical path of every run,
and it was the largest single block of wall-clock time in a measured ingest.

This module removes the guesswork without pretending to make an editorial
decision:

* it lists the document's **leaf** sections (a section that has no subsection
  of its own) with exact line/byte spans, because a container section's body
  includes its children and would double-count them;
* it ranks existing vault pages against each section, so the parent can see
  which sections already have a home;
* it reports the routing table and the declared page types, so the parent does
  not re-derive them.

It deliberately does **not** claim "this document is N pages". Grouping sections
into pages is editorial judgement, and a token-overlap heuristic that guessed it
was wrong in both directions. The proposal is a reading surface, not a verdict.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from graph_wiki.ingest_brief import (
    CANDIDATE_LIMIT,
    STOP_TOKENS,
    _page_profile,
    _routing,
    _score,
)
from graph_wiki.ingest_documents import (
    load_document,
    read_document_outline,
    read_document_section,
)
from graph_wiki.knowledge_pack import active_knowledge_pack, iter_content_pages
from graph_wiki.page_check import identity_tokens

# A section needs enough distinct vocabulary to be worth ranking.
MIN_SECTION_TOKENS = 3
# Two sections whose distinguishing vocabulary is this similar describe the same
# subject; they are reported as related, never silently merged.
RELATED_RATIO = 0.5

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def _slugify(text: str) -> str:
    """Lowercase ASCII slug safe for the routing ``{slug}`` placeholder."""
    cleaned = _SLUG_RE.sub("-", text.lower()).strip("-")
    return cleaned or "untitled"


def _readable_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the sections that carry text of their own.

    A container's full span covers its children, so listing the container and
    its children as separate units would rank the same prose twice. But a
    container's *introduction* is its own content — it often states the
    section's argument while the subsections carry detail — so a container with
    a non-empty own range is listed too, and reads only its own prose.

    Sections whose own range is empty (a bare heading that introduces nothing)
    are skipped: reading them would return just the heading line.
    """
    readable: list[dict[str, Any]] = []
    for section in sections:
        own_size = section.get("own_size_bytes")
        if own_size is None:
            own_size = section["end_byte"] - section["start_byte"]
        if own_size > 0 or not section.get("has_children"):
            readable.append(section)
    return readable


def build_outline(
    plan_path: Path,
    document_id: str,
    *,
    candidate_limit: int = CANDIDATE_LIMIT,
    min_tokens: int = MIN_SECTION_TOKENS,
) -> dict[str, Any]:
    """Return the section reading surface for one planned document."""
    plan, document = load_document(plan_path, document_id)
    vault = Path(plan["vault_path"]).expanduser().resolve()
    pack = active_knowledge_pack(vault, allow_uninitialized=True)
    routing = _routing(pack)

    profiles = [_page_profile(path, vault) for path in iter_content_pages(vault)]
    all_sections = read_document_outline(plan_path, document_id)
    readable = _readable_sections(all_sections)

    entries: list[dict[str, Any]] = []
    for section in readable:
        heading_path = section["heading_path"]
        # The document H1 is the source title, not a knowledge unit.
        if section["level"] < 2:
            continue
        selector = " > ".join(heading_path)
        try:
            body = read_document_section(plan_path, document_id, selector)
        except Exception as exc:  # noqa: BLE001 - one bad selector must not abort
            entries.append({
                "heading_path": heading_path,
                "selector": selector,
                "error": str(exc),
            })
            continue
        tokens = {
            token
            for token in identity_tokens(body) - STOP_TOKENS
            if not token.isdigit() and len(token) > 2
        }
        candidates: list[dict[str, Any]] = []
        if len(tokens) >= min_tokens:
            scored = []
            for profile in profiles:
                score, shared = _score(tokens, profile)
                if score > 0:
                    scored.append((score, shared, profile))
            scored.sort(key=lambda item: (-item[0], item[2]["path"]))
            candidates = [
                {
                    "path": profile["path"],
                    "title": profile["title"],
                    "score": round(score, 4),
                    "shared_terms": shared,
                }
                for score, shared, profile in scored[:candidate_limit]
            ]
        entries.append({
            "heading_path": heading_path,
            "selector": selector,
            "level": section["level"],
            "start_line": section["start_line"],
            "end_line": section["end_line"],
            "start_byte": section["start_byte"],
            "end_byte": section["own_end_byte"],
            "size_bytes": len(body.encode("utf-8")),
            "has_children": section["has_children"],
            "tokens": tokens,
            "existing_candidates": candidates,
        })

    _annotate_related(entries)
    for entry in entries:
        entry.pop("tokens", None)
    _annotate_coverage(entries, all_sections, document)
    span_coverage = document.pop("_coverage_tally", {})

    return {
        "outline_version": 1,
        "document": {
            "document_id": document_id,
            "source_path": document["source_path"],
            "source_content_hash": document["source_content_hash"],
            "size_bytes": document.get("size_bytes"),
        },
        "knowledge_pack": {
            "name": pack.name,
            "categories": list(pack.categories),
            "routing": routing,
        },
        "existing_page_count": len(profiles),
        "sections": entries,
        "coverage": _coverage(entries, span_coverage),
    }


def _annotate_coverage(
    entries: list[dict[str, Any]],
    all_sections: list[dict[str, Any]],
    document: dict[str, Any],
) -> None:
    """Report how much of the document the listed sections account for.

    Containers contribute only their own prose here. Anything left over is
    prose no selector covers — a preamble before the first subheading, or a
    heading whose body is empty — and the caller should know it exists rather
    than assume the outline is exhaustive.
    """
    covered: list[tuple[int, int]] = []
    for section in all_sections:
        # The document H1 is the source title and is excluded from the
        # proposal, so it does not count as covered content either.
        if section["level"] >= 2:
            covered.append((section["start_byte"], section["own_end_byte"]))
    covered.sort()
    merged: list[tuple[int, int]] = []
    for start, end in covered:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    doc_start = int(document["start_byte"])
    doc_end = int(document["end_byte"])
    tally = 0
    gaps: list[dict[str, int]] = []
    cursor = doc_start
    for start, end in merged:
        if start > cursor:
            gaps.append({"start_byte": cursor, "end_byte": start})
        tally += max(0, min(end, doc_end) - max(start, doc_start))
        cursor = max(cursor, end)
    if cursor < doc_end:
        gaps.append({"start_byte": cursor, "end_byte": doc_end})

    document["_coverage_tally"] = {
        "document_bytes": doc_end - doc_start,
        "covered_bytes": tally,
        "uncovered_bytes": sum(gap["end_byte"] - gap["start_byte"] for gap in gaps),
        "uncovered_ranges": gaps,
    }


def _annotate_related(entries: list[dict[str, Any]]) -> None:
    """Report sections that cover substantially the same subject."""
    for index, entry in enumerate(entries):
        tokens = entry.get("tokens") or set()
        related = []
        for other_index, other in enumerate(entries):
            if other_index == index:
                continue
            other_tokens = other.get("tokens") or set()
            shared = tokens & other_tokens
            union = tokens | other_tokens
            if union and len(shared) / len(union) >= RELATED_RATIO:
                related.append(other["selector"])
        entry["related_sections"] = related


def _coverage(
    entries: list[dict[str, Any]], span_coverage: dict[str, Any]
) -> dict[str, Any]:
    """Combine section statistics with how much of the document they cover."""
    with_home = [
        entry for entry in entries
        if entry.get("existing_candidates")
        and entry["existing_candidates"][0]["score"] >= 0.3
    ]
    result: dict[str, Any] = {
        "sections": len(entries),
        "sections_with_a_likely_existing_page": len(with_home),
        "total_bytes": sum(entry.get("size_bytes") or 0 for entry in entries),
    }
    result.update(span_coverage)
    return result


def render_outline_markdown(outline: dict[str, Any]) -> str:
    """Render the outline as the compact reading surface a parent approves."""
    document = outline["document"]
    coverage = outline["coverage"]
    lines = [
        f"# Ingest outline: `{document['document_id']}`",
        "",
        f"- source: `{document['source_path']}`",
        f"- vault holds {outline['existing_page_count']} pages",
        f"- {coverage['sections']} leaf sections, "
        f"{coverage['total_bytes']} bytes total; "
        f"{coverage['sections_with_a_likely_existing_page']} already have a likely page",
        "",
        "This lists sections, not a page count. Decide the page set yourself, then",
        "hand each worker `--section '<selector>'` so it reads only its own range.",
        "",
        "## Sections",
        "",
    ]
    for entry in outline["sections"]:
        if "error" in entry:
            lines.append(f"- `{entry['selector']}` — unreadable: {entry['error']}")
            continue
        lines.append(
            f"### {entry['selector']} "
            f"({entry['size_bytes']} bytes, lines {entry['start_line']}–{entry['end_line']})"
        )
        if entry["existing_candidates"]:
            for candidate in entry["existing_candidates"][:3]:
                lines.append(
                    f"- candidate `{candidate['path']}` (score {candidate['score']}, "
                    f"shared: {', '.join(candidate['shared_terms']) or '—'})"
                )
        else:
            lines.append("- no existing page matches; this section opens new ground")
        if entry["related_sections"]:
            lines.append(f"- related: {', '.join(entry['related_sections'])}")
        lines.append("")
    return "\n".join(lines)
