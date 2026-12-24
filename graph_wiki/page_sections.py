"""Deterministic section extraction for targeted page reads.

The wiki-query fast path no longer needs to open whole pages when a few anchored
sections answer the question. This module parses ATX headings, scores heading
subtrees against the query terms, and returns the best non-overlapping sections
with original file line ranges so citations are exact.

It is read-only and never returns a page outside the resolved content layout.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable

from graph_wiki.frontmatter import frontmatter_block, scalar, tags as frontmatter_tags

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ALNUM_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_+.-]*")
_BLOCKED_PREFIXES = (
    "_raw/",
    "_archives/",
    "_staging/",
    "_readouts/",
    "_meta/",
    ".obsidian/",
)


class SectionError(ValueError):
    """The page or its selector cannot be used under the active contract."""


def term_variants(term: str) -> set[str]:
    """Return the full term plus narrow CJK/alphanumeric fragments for recall."""
    value = (term or "").strip().casefold()
    if not value:
        return set()
    variants = {value}
    for token in _ALNUM_TOKEN_RE.findall(value):
        if len(token) >= 2:
            variants.add(token)
    for run in _CJK_RUN_RE.findall(value):
        for index in range(len(run) - 1):
            variants.add(run[index:index + 2])
    return variants


def _body_start(lines: list[str]) -> int:
    """Return the 0-based index of the first body line (after frontmatter)."""
    if not lines or lines[0].strip() != "---":
        return 0
    for index in range(1, min(len(lines), 2000)):
        if lines[index].strip() == "---":
            return index + 1
    return 0


def _headings(lines: list[str], start: int) -> list[dict[str, Any]]:
    """List ATX headings outside fenced code blocks with 1-based line numbers."""
    found: list[dict[str, Any]] = []
    fence_char: str | None = None
    for index in range(start, len(lines)):
        line = lines[index]
        fence = _FENCE_RE.match(line)
        if fence:
            marker = fence.group(0).strip()[:3]
            if fence_char is None:
                fence_char = marker
            elif fence_char == marker:
                fence_char = None
            continue
        if fence_char is not None:
            continue
        match = _HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        if level == 1:
            # The level-1 heading is the page title, not a section boundary.
            continue
        found.append({
            "level": level,
            "title": match.group(2).strip(),
            "start": index + 1,
        })
    return found


def _sections(lines: list[str], start: int, headings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    total = len(lines)
    first_heading = headings[0]["start"] - 1 if headings else total
    preamble_lines = lines[start:first_heading]
    if any(line.strip() for line in preamble_lines):
        nodes.append({
            "level": 0,
            "title": "",
            "start": start + 1,
            "end": first_heading,
        })
    for index, heading in enumerate(headings):
        end = total
        for later in headings[index + 1:]:
            if later["level"] <= heading["level"]:
                end = later["start"] - 1
                break
        nodes.append({
            "level": heading["level"],
            "title": heading["title"],
            "start": heading["start"],
            "end": max(end, heading["start"]),
        })
    return nodes


def _score(node: dict[str, Any], content: str, terms: Iterable[str], headings: Iterable[str]) -> float:
    lowered = content.casefold()
    title = str(node.get("title") or "").casefold()
    heading_filters = [item.casefold() for item in headings if item.strip()]
    if heading_filters and not any(item in title for item in heading_filters):
        return 0.0
    score = 10.0 if heading_filters else 0.0
    for term in terms:
        term_folded = term.strip().casefold()
        if not term_folded:
            continue
        if term_folded in title:
            score += 8.0
        score += lowered.count(term_folded) * 2.0
        for variant in term_variants(term_folded):
            if variant == term_folded:
                continue
            if variant in title:
                score += 2.0
            score += lowered.count(variant) * 0.5
    return score


def extract_sections(
    text: str,
    *,
    terms: Iterable[str] = (),
    headings: Iterable[str] = (),
    max_sections: int = 3,
) -> dict[str, Any]:
    """Return the best non-overlapping heading subtrees for one page body."""
    lines = text.splitlines()
    body_start = _body_start(lines)
    heading_nodes = _headings(lines, body_start)
    nodes = _sections(lines, body_start, heading_nodes)
    term_list = [str(item) for item in terms if str(item).strip()]
    heading_list = [str(item) for item in headings if str(item).strip()]
    if not term_list and not heading_list:
        raise SectionError("provide at least one --term or --heading")
    scored: list[dict[str, Any]] = []
    for node in nodes:
        content = "\n".join(lines[node["start"] - 1:node["end"]])
        score = _score(node, content, term_list, heading_list)
        if score <= 0:
            continue
        scored.append({
            "heading": node["title"],
            "heading_level": node["level"],
            "start_line": node["start"],
            "end_line": node["end"],
            "score": round(score, 2),
            "text": content,
        })
    scored.sort(key=lambda item: (-item["score"], item["end_line"] - item["start_line"], item["start_line"]))
    selected: list[dict[str, Any]] = []
    for candidate in scored:
        overlaps = any(
            not (candidate["end_line"] < item["start_line"] or candidate["start_line"] > item["end_line"])
            for item in selected
        )
        if overlaps:
            continue
        selected.append(candidate)
        if len(selected) >= max_sections:
            break
    selected.sort(key=lambda item: item["start_line"])
    front = frontmatter_block(text)
    metadata = {
        "title": scalar(front, "title"),
        "category": scalar(front, "category"),
        "summary": scalar(front, "summary"),
        "lifecycle": scalar(front, "lifecycle"),
        "updated": scalar(front, "updated"),
        "tier": scalar(front, "tier"),
        "visibility": scalar(front, "visibility"),
        "tags": frontmatter_tags(front),
    }
    return {
        "metadata": metadata,
        "total_lines": len(lines),
        "terms": term_list,
        "headings": heading_list,
        "selections": selected,
        "matched": bool(selected),
    }


def resolve_page(vault: Path, page: str) -> Path:
    """Resolve one vault-relative content page, rejecting system/raw paths."""
    raw = (page or "").strip()
    if not raw:
        raise SectionError("page path is empty")
    candidate = (vault / raw).resolve()
    try:
        relative = candidate.relative_to(vault.resolve()).as_posix()
    except ValueError as exc:
        raise SectionError(f"page escapes the vault: {page}") from exc
    if any(relative == prefix[:-1] or relative.startswith(prefix) for prefix in _BLOCKED_PREFIXES):
        raise SectionError(f"page is not a compiled content page: {relative}")
    if not candidate.is_file():
        raise SectionError(f"page not found: {relative}")
    return candidate


def sections_for_pages(
    vault: Path,
    pages: Iterable[str],
    *,
    terms: Iterable[str] = (),
    headings: Iterable[str] = (),
    max_sections: int = 3,
) -> dict[str, Any]:
    """Extract anchored sections from one or more content pages."""
    if max_sections < 1 or max_sections > 10:
        raise SectionError("max_sections must be between 1 and 10")
    results: list[dict[str, Any]] = []
    for page in pages:
        path = resolve_page(vault, page)
        relative = path.relative_to(vault.resolve()).as_posix()
        text = path.read_text(encoding="utf-8")
        extracted = extract_sections(text, terms=terms, headings=headings, max_sections=max_sections)
        extracted["page"] = relative
        results.append(extracted)
    return {
        "schema_version": 1,
        "vault": str(vault),
        "terms": [str(item) for item in terms if str(item).strip()],
        "headings": [str(item) for item in headings if str(item).strip()],
        "max_sections": max_sections,
        "pages": results,
    }
