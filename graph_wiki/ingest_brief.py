"""Deterministic pre-write brief for one ingest document.

An ingest used to spend most of its exploratory turns rediscovering things the
vault already knows deterministically: which existing pages overlap the source,
what the routing table maps each page type to, what a valid page looks like,
and which tags are actually in use. This module answers all four in one call so
the writing agent starts from a brief instead of a scavenger hunt.

Everything here is read-only and model-free.
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from graph_wiki.ingest_documents import load_document, read_document
from graph_wiki.knowledge_pack import (
    active_knowledge_pack,
    iter_content_pages,
)
from graph_wiki.page_check import identity_tokens

CANDIDATE_LIMIT = 8
VOCABULARY_LIMIT = 40
BODY_EXCERPT_LINES = 12
STOP_TOKENS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "have", "has",
        "are", "was", "were", "not", "but", "you", "your", "its", "they",
        "on", "in", "at", "to", "of", "is", "it", "as", "or", "by", "be",
        "an", "we", "our", "can", "how", "what", "when", "who", "will",
        "一个", "这个", "可以", "我们", "他们", "没有", "不是", "以及", "通过",
    }
)
DIGIT_RE = re.compile(r"^\d+$")

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n?", re.DOTALL)
_TAGS_INLINE_RE = re.compile(r"^tags:\s*\[([^\]]*)\]", re.MULTILINE)
_TAGS_BLOCK_RE = re.compile(r"^tags:\s*\n((?:\s*-\s*.+\n)+)", re.MULTILINE)
_TAG_ITEM_RE = re.compile(r"^\s*-\s*(.+?)\s*$", re.MULTILINE)


def _front_scalar(front: str, key: str) -> str:
    match = re.search(rf"^{re.escape(key)}:[ \t]*(.*)$", front, re.MULTILINE)
    if not match:
        return ""
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1]
    return value.strip()


def _tags(front: str) -> list[str]:
    inline = _TAGS_INLINE_RE.search(front)
    if inline:
        return [item.strip().strip("'\"") for item in inline.group(1).split(",") if item.strip()]
    block = _TAGS_BLOCK_RE.search(front)
    if block:
        return [match.group(1).strip().strip("'\"") for match in _TAG_ITEM_RE.finditer(block.group(1))]
    return []


def _page_profile(path: Path, vault: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    match = _FRONTMATTER_RE.match(text)
    front = match.group(1) if match else ""
    body = text[match.end():] if match else text
    return {
        "path": path.relative_to(vault).as_posix(),
        "slug": path.stem,
        "title": _front_scalar(front, "title") or path.stem,
        "summary": _front_scalar(front, "summary"),
        "category": _front_scalar(front, "category"),
        "tags": _tags(front),
        "headings": [
            line.lstrip("#").strip()
            for line in body.splitlines()
            if line.startswith("## ")
        ][:6],
        "excerpt": "\n".join(
            line for line in body.splitlines() if line.strip()
        )[:600],
    }


def _score(source_tokens: set[str], page: dict[str, Any]) -> tuple[float, list[str]]:
    page_tokens = identity_tokens(" ".join(
        [page["title"], page["summary"], " ".join(page["tags"]), " ".join(page["headings"])]
    ))
    shared = {
        token
        for token in (source_tokens & page_tokens) - STOP_TOKENS
        if not DIGIT_RE.match(token)
    }
    if not source_tokens or not page_tokens:
        return 0.0, []
    coverage = len(shared) / len(source_tokens - STOP_TOKENS)
    precision = len(shared) / len(page_tokens - STOP_TOKENS)
    score = 0.7 * coverage + 0.3 * precision
    markers = sorted(shared, key=lambda token: (-len(token), token))[:6]
    return round(score, 4), markers


def build_brief(
    plan_path: Path,
    document_id: str,
    *,
    candidate_limit: int = CANDIDATE_LIMIT,
    vocabulary_limit: int = VOCABULARY_LIMIT,
) -> dict[str, Any]:
    """Return the deterministic brief for one planned document."""
    plan, document = load_document(plan_path, document_id)
    vault = Path(plan["vault_path"]).expanduser().resolve()
    pack = active_knowledge_pack(vault, allow_uninitialized=True)

    text = read_document(plan_path, document_id)
    source_tokens = identity_tokens(text[:20_000])

    profiles = [_page_profile(path, vault) for path in iter_content_pages(vault)]
    scored: list[dict[str, Any]] = []
    for profile in profiles:
        score, shared = _score(source_tokens, profile)
        if score <= 0:
            continue
        scored.append({
            **profile,
            "score": score,
            "shared_terms": shared,
        })
    scored.sort(key=lambda item: (-item["score"], item["path"]))
    candidates = scored[:candidate_limit]

    routing = _routing(pack)
    tag_counts = Counter(tag for profile in profiles for tag in profile["tags"])
    category_counts = Counter(profile["category"] for profile in profiles if profile["category"])

    return {
        "brief_version": 1,
        "document": {
            "document_id": document_id,
            "source_path": document["source_path"],
            "source_content_hash": document["source_content_hash"],
            "heading_path": document.get("heading_path", []),
            "start_line": document["start_line"],
            "end_line": document["end_line"],
            "size_bytes": document.get("size_bytes"),
        },
        "knowledge_pack": {
            "name": pack.name,
            "categories": list(pack.categories),
            "content_roots": list(pack.content_roots),
        },
        "routing": routing,
        "existing_pages": {
            "total": len(profiles),
            "candidates": [
                {
                    "path": item["path"],
                    "title": item["title"],
                    "summary": item["summary"],
                    "category": item["category"],
                    "tags": item["tags"],
                    "headings": item["headings"],
                    "score": item["score"],
                    "shared_terms": item["shared_terms"],
                }
                for item in candidates
            ],
        },
        "schema_example": _schema_example(pack.categories, profiles),
        "vocabulary": {
            "tags": [
                {"tag": tag, "count": count}
                for tag, count in tag_counts.most_common(vocabulary_limit)
            ],
            "categories": [
                {"category": name, "count": count}
                for name, count in category_counts.most_common()
            ],
        },
        "budget": {
            "max_exploratory_tool_calls": 3,
            "note": (
                "Candidates, routing, schema and vocabulary are already resolved here. "
                "Do not grep the vault or read more pages to rediscover them."
            ),
        },
    }


def _routing(pack: Any) -> dict[str, Any]:
    rules = getattr(pack, "routing", None) or {}
    if not isinstance(rules, dict):
        return {"routes": {}, "fallback": ""}
    return {
        "routes": dict(rules.get("routes", {})),
        "fallback": rules.get("fallback", ""),
        "allowed_placeholders": list(rules.get("allowed_placeholders", [])),
    }


def _schema_example(categories: list[str], profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick a real page per category as the concrete shape to imitate."""
    example: dict[str, Any] = {}
    for category in categories:
        match = next(
            (profile for profile in profiles if profile["category"] == category),
            None,
        )
        if match is None:
            continue
        example[category] = {
            "path": match["path"],
            "title": match["title"],
            "tags": match["tags"],
            "excerpt": match["excerpt"],
        }
    return example


def render_brief_markdown(brief: dict[str, Any]) -> str:
    """Render the brief as compact Markdown the writing agent reads first."""
    document = brief["document"]
    lines: list[str] = [
        f"# Ingest brief: `{document['document_id']}`",
        "",
        f"- source: `{document['source_path']}`",
        f"- lines {document['start_line']}–{document['end_line']}"
        f" ({document.get('size_bytes') or '?'} bytes)",
        f"- pack: `{brief['knowledge_pack']['name']}`"
        f" — roots: {', '.join(f'`{root}`' for root in brief['knowledge_pack']['content_roots'])}",
        "",
        "## Routing (declared page types)",
        "",
    ]
    routes = brief["routing"].get("routes", {})
    if routes:
        for name, template in routes.items():
            lines.append(f"- `{name}` → `{template}`")
        lines.append("")
        lines.append(
            f"Fallback: `{brief['routing'].get('fallback')}`. "
            f"Placeholders: {', '.join(brief['routing'].get('allowed_placeholders', [])) or 'none'}."
        )
    else:
        lines.append("*No routing rules resolved.*")

    candidates = brief["existing_pages"]["candidates"]
    lines += [
        "",
        "## Existing pages to merge into (ranked)",
        "",
        f"Vault holds {brief['existing_pages']['total']} pages. Top candidates by shared terms:",
        "",
    ]
    if not candidates:
        lines.append("*No overlapping page found — this ingest opens a new cluster.*")
    for candidate in candidates:
        terms = ", ".join(candidate["shared_terms"]) or "—"
        lines.append(
            f"- `{candidate['path']}` — {candidate['title']} "
            f"(score {candidate['score']}, shared: {terms})"
        )
        if candidate["summary"]:
            lines.append(f"  - {candidate['summary']}")
        if candidate["headings"]:
            lines.append(f"  - sections: {' · '.join(candidate['headings'])}")

    example = brief["schema_example"]
    if example:
        lines += ["", "## Page shape to imitate (one real page per category)", ""]
        for category, sample in example.items():
            lines += [
                f"### {category} — `{sample['path']}`",
                f"title: {sample['title']}  |  tags: {', '.join(sample['tags']) or '—'}",
                "",
                "```markdown",
                sample["excerpt"].strip(),
                "```",
                "",
            ]

    vocabulary = brief["vocabulary"]
    if vocabulary["tags"]:
        lines += [
            "## Controlled vocabulary (reuse these tags where they fit)",
            "",
            " · ".join(f"{item['tag']} ({item['count']})" for item in vocabulary["tags"]),
            "",
        ]

    budget = brief["budget"]
    lines += [
        "## Exploration budget",
        "",
        f"At most **{budget['max_exploratory_tool_calls']}** exploratory tool calls before writing. "
        "Candidates, routing, page shape and vocabulary are already answered here.",
        "",
    ]
    return "\n".join(lines)
