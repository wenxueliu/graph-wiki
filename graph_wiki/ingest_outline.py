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


def _leaf_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the sections that contain no subsection of their own.

    A container's byte span covers its children, so treating it as a unit would
    rank the same prose twice and make every container look like a better page
    candidate than its own subsections.
    """
    leaves: list[dict[str, Any]] = []
    for position, section in enumerate(sections):
        path = tuple(section["heading_path"])
        has_child = any(
            len(tuple(other["heading_path"])) > len(path)
            and tuple(other["heading_path"])[: len(path)] == path
            for other in sections[position + 1 :]
        )
        if not has_child:
            leaves.append(section)
    return leaves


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
    leaves = _leaf_sections(all_sections)

    entries: list[dict[str, Any]] = []
    for section in leaves:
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
            "end_byte": section["end_byte"],
            "size_bytes": len(body.encode("utf-8")),
            "tokens": tokens,
            "existing_candidates": candidates,
        })

    _annotate_related(entries)
    for entry in entries:
        entry.pop("tokens", None)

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
        "coverage": _coverage(entries),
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


def _coverage(entries: list[dict[str, Any]]) -> dict[str, Any]:
    with_home = [
        entry for entry in entries
        if entry.get("existing_candidates")
        and entry["existing_candidates"][0]["score"] >= 0.3
    ]
    return {
        "sections": len(entries),
        "sections_with_a_likely_existing_page": len(with_home),
        "total_bytes": sum(entry.get("size_bytes") or 0 for entry in entries),
    }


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
