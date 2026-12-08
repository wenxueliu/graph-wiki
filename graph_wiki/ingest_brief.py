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

from graph_wiki.frontmatter import FRONTMATTER_RE
from graph_wiki.frontmatter import scalar as frontmatter_scalar
from graph_wiki.frontmatter import tags as frontmatter_tags
from graph_wiki.ingest_documents import load_document, read_document
from graph_wiki.knowledge_pack import (
    active_knowledge_pack,
    iter_content_pages,
)
from graph_wiki.page_check import identity_tokens

CANDIDATE_LIMIT = 8
VOCABULARY_LIMIT = 40
BODY_EXCERPT_LINES = 12
# Sub-keys a source locator may carry. Used only to report which convention the
# vault already uses, never to reject a locator.
LOCATOR_SUBKEYS = frozenset(
    {
        "source_path", "source", "document_id", "source_hash",
        "heading_path", "line_range", "byte_range",
        "start_line", "end_line", "start_byte", "end_byte",
    }
)
# Canonical report order for a locator's keys, so a rendered convention reads
# like the block a writer has to produce.
LOCATOR_SUBKEYS_ORDER = (
    "source_path", "source", "document_id", "source_hash",
    "heading_path", "start_line", "end_line", "start_byte", "end_byte",
    "line_range", "byte_range",
)
LOCATOR_CONVENTION_LIMIT = 3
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


def _page_profile(path: Path, vault: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    match = FRONTMATTER_RE.match(text)
    front = match.group(1) if match else ""
    body = text[match.end():] if match else text
    return {
        "path": path.relative_to(vault).as_posix(),
        "slug": path.stem,
        "title": frontmatter_scalar(front, "title") or path.stem,
        "summary": frontmatter_scalar(front, "summary"),
        "category": frontmatter_scalar(front, "category"),
        "tags": frontmatter_tags(front),
        "frontmatter": front.strip(),
        "locator_keys": _locator_keys(front),
        "headings": [
            line.lstrip("#").strip()
            for line in body.splitlines()
            if line.startswith("## ")
        ][:6],
        "excerpt": "\n".join(
            line for line in body.splitlines() if line.strip()
        )[:600],
    }


def _locator_keys(front: str) -> list[str]:
    """Return the source-locator sub-keys a page actually uses, in order.

    The vault drifted between two spellings — a ``line_range``/``byte_range``
    pair of strings and separate ``start_line``/``end_line``/``start_byte``/
    ``end_byte`` integers — because nothing ever showed a writer the shape in
    use. Reporting it lets the brief state one convention instead of leaving
    each worker to invent its own.

    Locator sub-keys appear both as list-item openers (``- source_path: ...``)
    and as nested continuation lines (``start_line: 7``), so both shapes count.
    Only the ``provenance`` block is read: it is the evidence list the page
    contract defines, and a duplicated ``sources:`` header block must not vote
    twice for whichever spelling it happens to use.
    """
    keys: list[str] = []
    in_provenance = False
    for line in front.splitlines():
        if line.startswith("provenance:"):
            in_provenance = True
            continue
        if in_provenance and line and not line.startswith((" ", "\t")):
            break
        if not in_provenance:
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            stripped = stripped[2:].strip()
        key = stripped.split(":", 1)[0].strip()
        if key in LOCATOR_SUBKEYS and key not in keys:
            keys.append(key)
    return keys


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
    locator_convention = _locator_convention(profiles)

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
        "schema_example": _schema_example(
            pack.categories,
            profiles,
            tuple(locator_convention.get("keys") or ()),
        ),
        "page_types": _page_types(pack, profiles),
        "locator_convention": locator_convention,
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


def _page_types(pack: Any, profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Pair each routable page type with the directory it lands in.

    Routing keys are page types (``concept``); ``pack.categories`` are Layout
    directory names (``concepts``). A writer that has only one of the two has
    to guess the other, so resolve the pairs here once.
    """
    routes = _routing(pack).get("routes", {})
    observed = Counter(
        profile["category"] for profile in profiles if profile["category"]
    )
    pairs: list[dict[str, Any]] = []
    for page_type in routes:
        if page_type.startswith("project_") and page_type != "project_overview":
            continue
        pairs.append(
            {
                "page_type": page_type,
                "target": routes[page_type],
                "category_value": page_type,
                "pages_in_vault": observed.get(page_type, 0),
            }
        )
    return pairs


def _locator_convention(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Report the source-locator spelling the vault predominantly uses.

    Two spellings exist in the wild (``line_range``/``byte_range`` strings and
    ``start_line``/``end_line``/``start_byte``/``end_byte`` integers). Reporting
    the dominant one turns an implicit convention into an explicit instruction,
    so parallel workers do not each invent a different shape.

    Grouping is order-insensitive: key order is presentation, and voting on it
    would split one convention into several and elect a rarer shape.
    """
    shapes = Counter(
        frozenset(profile["locator_keys"]) for profile in profiles if profile["locator_keys"]
    )
    if not shapes:
        return {"keys": [], "pages": 0, "examples": [], "conflicting_shapes": 0}
    dominant, count = shapes.most_common(1)[0]
    keys = [key for key in LOCATOR_SUBKEYS_ORDER if key in dominant]
    examples = [
        profile["path"] for profile in profiles if frozenset(profile["locator_keys"]) == dominant
    ][:LOCATOR_CONVENTION_LIMIT]
    return {
        "keys": keys,
        "pages": count,
        "examples": examples,
        "conflicting_shapes": len(shapes) - 1,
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


def _schema_example(
    categories: list[str],
    profiles: list[dict[str, Any]],
    conventional_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Pick a real page per page type as the concrete shape to imitate.

    ``categories`` are Layout directory names (``concepts``, ``references``);
    a page's ``category`` frontmatter is the page-type name (``concept``,
    ``reference``). Matching one against the other directly silently drops
    every multi-word spelling except the ones where the two happen to be
    identical (``synthesis``), so a writer is shown one sample shape instead
    of one per type. Normalise both sides to a stem before comparing.

    When ``conventional_keys`` is given, a page whose locator uses that shape
    wins over an equally good match: the sample is the one place a writer
    copies byte-for-byte, so it must not contradict the convention stated
    above it.
    """
    example: dict[str, Any] = {}
    for category in categories:
        stem = _category_stem(category)
        matches = [
            profile
            for profile in profiles
            if _category_stem(profile["category"]) == stem
        ]
        if not matches:
            continue
        match = next(
            (
                profile
                for profile in matches
                if conventional_keys
                and frozenset(profile["locator_keys"]) == frozenset(conventional_keys)
            ),
            matches[0],
        )
        example[category] = {
            "path": match["path"],
            "title": match["title"],
            "tags": match["tags"],
            "frontmatter": match["frontmatter"],
            "excerpt": match["excerpt"],
            "locator_keys": match["locator_keys"],
        }
    return example


def _category_stem(category: str) -> str:
    """Normalise a directory name or page-type name to one comparable stem.

    Only comparison matters, so the result need not be a real word: both sides
    pass through the same rule, and ``synthesis`` reducing to ``synthesi`` is
    still a match. The ``-ies`` case is the one that breaks a plain trailing-``s``
    strip (``entities`` would become ``entitie`` and miss ``entity``).
    """
    value = (category or "").strip().casefold()
    if value.endswith("ies") and len(value) > 3:
        return value[:-3] + "y"
    return value.removesuffix("s")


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
        "## Routing (page type → path, and the `category:` value to write)",
        "",
        "| page type | `category:` value | target path |",
        "|---|---|---|",
    ]
    routes = brief["routing"].get("routes", {})
    if routes:
        page_types = brief.get("page_types") or []
        rendered_types = {item["page_type"] for item in page_types}
        for item in page_types:
            lines.append(
                f"| `{item['page_type']}` | `{item['category_value']}` | "
                f"`{item['target']}` |"
            )
        for name, template in routes.items():
            if name not in rendered_types:
                lines.append(f"| `{name}` | `{name}` | `{template}` |")
        lines.append("")
        lines.append(
            f"Fallback: `{brief['routing'].get('fallback')}`. "
            f"Placeholders: {', '.join(brief['routing'].get('allowed_placeholders', [])) or 'none'}."
        )
        lines.append("")
        lines.append(
            "The `category:` frontmatter value is the page type; the directory is the "
            "plural Layout root. They are not interchangeable — never write "
            "`category: concepts`."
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
    conventional = (brief.get("locator_convention") or {}).get("keys") or []
    if conventional:
        lines += [
            "",
            "## Source locator convention in this vault",
            "",
            "Write locators with these keys: "
            + ", ".join(f"`{key}`" for key in conventional)
            + f" — used by {brief['locator_convention']['pages']} page(s), e.g. "
            + ", ".join(f"`{path}`" for path in brief["locator_convention"]["examples"])
            + ".",
            "",
        ]
        if brief["locator_convention"].get("conflicting_shapes"):
            lines += [
                "Older pages use a different spelling; follow the convention above for new "
                "pages rather than copying whichever page you happened to open.",
                "",
            ]
    if example:
        lines += [
            "",
            "## Page shape to imitate (one real page per type)",
            "",
            "The block below is the page's **actual frontmatter**, copied verbatim from a "
            "live page — match its field order and nesting, then fill in your own values.",
            "",
        ]
        for category, sample in example.items():
            lines += [
                f"### {category} — `{sample['path']}`",
                f"title: {sample['title']}  |  tags: {', '.join(sample['tags']) or '—'}",
                "",
                "```yaml",
                sample["frontmatter"].strip(),
                "```",
                "",
                "Body opening:",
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
