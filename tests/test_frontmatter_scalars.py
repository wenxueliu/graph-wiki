"""Regression tests for the shared frontmatter scalar reader.

Two defects motivated these tests:

1. ``finalize.render_index`` and ``ingest_brief`` each carried their own
   single-line scalar regex. When a writer emitted ``summary: >-``, the index
   and the next ingest brief recorded the literal ``>-`` as the summary.
2. ``quality`` parsed every key under ``provenance:`` as a ratio, so the
   ``locators`` evidence list made every properly sourced page "invalid".
"""

from __future__ import annotations

from pathlib import Path

from graph_wiki.finalize import render_index
from graph_wiki.frontmatter import (
    frontmatter_block,
    is_block_scalar,
    scalar,
    tags,
    top_level_keys,
)
from graph_wiki.ingest_brief import build_brief
from graph_wiki.ingest_documents import plan_ingest_documents
from graph_wiki.quality import assess_quality
from graph_wiki.validate import validate_text


FOLDED_PAGE = """---
title: >-
  Agent Memory Stores
category: concept
tags:
  - agent-memory
  - memory-stores
sources:
  - source_path: /tmp/probe.md
    document_id: doc-probe
    source_hash: sha256:00
    heading_path: ["MEMORY"]
    line_range: "1-10"
    byte_range: "0-100"
summary: >-
  A two-store memory contract for scheduled agents that start each run with no
  prior context: read-only preferences, and a read-write state store.
provenance:
  extracted: 0.85
  inferred: 0.15
  ambiguous: 0.0
  locators:
    - source_path: /tmp/probe.md
      document_id: doc-probe
      source_hash: sha256:00
      heading_path: ["MEMORY"]
      line_range: "1-10"
      byte_range: "0-100"
base_confidence: 0.6
lifecycle: draft
lifecycle_changed: 2026-12-08
tier: supporting
created: 2026-12-08
updated: 2026-12-08
---

# Agent Memory Stores

Body.
"""


def test_folded_scalar_returns_value_not_indicator() -> None:
    front = frontmatter_block(FOLDED_PAGE)

    assert scalar(front, "title") == "Agent Memory Stores"
    assert scalar(front, "summary").startswith("A two-store memory contract")
    assert ">-" not in scalar(front, "summary")
    # A folded scalar joins its lines with single spaces.
    assert "\n" not in scalar(front, "summary")


def test_literal_block_scalar_keeps_newlines() -> None:
    front = "note: |\n  first\n  second\n"

    assert scalar(front, "note") == "first\nsecond"


def test_chomping_indicators_are_honoured() -> None:
    assert scalar("v: >-\n  a\n  b\n", "v") == "a b"
    assert scalar("v: >+\n  a\n  b\n", "v").startswith("a b")


def test_nested_mapping_is_not_reported_as_a_value() -> None:
    front = "provenance:\n  extracted: 0.85\n  inferred: 0.15\n"

    assert scalar(front, "provenance") == ""


def test_quoted_and_commented_scalars() -> None:
    front = 'quoted: "a: b"\nplain: value  # trailing note\n'

    assert scalar(front, "quoted") == "a: b"
    assert scalar(front, "plain") == "value"


def test_block_tags_and_inline_tags_agree() -> None:
    block = "tags:\n  - alpha\n  - beta-gamma\n"
    inline = "tags: [alpha, beta-gamma]\n"

    assert tags(block) == ["alpha", "beta-gamma"]
    assert tags(inline) == ["alpha", "beta-gamma"]
    # The list must terminate at the next top-level key.
    assert tags("tags:\n  - alpha\nnext: x\n") == ["alpha"]


def test_is_block_scalar_distinguishes_styles() -> None:
    front = frontmatter_block(FOLDED_PAGE)

    assert is_block_scalar(front, "summary") is True
    assert is_block_scalar(front, "lifecycle") is False


def test_top_level_keys_ignore_nested_block_content() -> None:
    keys = top_level_keys(frontmatter_block(FOLDED_PAGE))

    assert {"title", "summary", "provenance", "locators"}.intersection(keys) == {
        "title",
        "summary",
        "provenance",
    }


def test_index_renders_the_folded_summary_value(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "agent-memory-stores.md").write_text(
        FOLDED_PAGE, encoding="utf-8"
    )

    rendered = render_index(vault, previous="", timestamp="2026-12-08T00:00:00Z")

    assert "A two-store memory contract" in rendered
    assert "— >-" not in rendered


def test_ingest_brief_uses_the_folded_summary(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "agent-memory-stores.md").write_text(
        FOLDED_PAGE, encoding="utf-8"
    )
    source = tmp_path / "source.md"
    source.write_text("# Agent memory stores\n\nText about memory stores.\n", encoding="utf-8")
    plan_path = tmp_path / "plan.json"
    plan = plan_ingest_documents(source, vault)
    plan_path.write_text(__import__("json").dumps(plan), encoding="utf-8")
    document_id = plan["documents"][0]["document_id"]

    brief = build_brief(plan_path, document_id)
    candidates = brief["existing_pages"]["candidates"]

    assert candidates, "the seeded page should rank as a candidate"
    for candidate in candidates:
        assert candidate["summary"] != ">-"


def test_validation_measures_the_effective_summary_length() -> None:
    long_line = "word " * 45
    folded = (
        "---\ntitle: T\ncategory: concept\ntags: [a]\nsources: [x]\n"
        f"summary: >-\n  {long_line.strip()}\n"
        "provenance:\n  extracted: 1.0\n  inferred: 0.0\n  ambiguous: 0.0\n"
        "base_confidence: 0.5\nlifecycle: draft\nlifecycle_changed: 2026-12-08\n"
        "tier: supporting\ncreated: 2026-12-08\nupdated: 2026-12-08\n---\n\nBody.\n"
    )

    report = validate_text(folded, path="concepts/t.md")

    # 45 words folded onto one line exceeds the 200-char budget; the literal
    # ">-" must not be mistaken for a one-character summary.
    assert any("chars (max 200)" in warning for warning in report["warnings"])


def test_quality_does_not_flag_a_page_with_locators(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "agent-memory-stores.md").write_text(
        FOLDED_PAGE, encoding="utf-8"
    )
    (vault / "index.md").write_text(
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n## Concepts\n", encoding="utf-8"
    )

    report = assess_quality(vault)
    traceability = report["dimensions"]["traceability"]["signals"]

    assert traceability["invalid_provenance"] == 0
    assert "traceability" not in report["gate"]["warned_dimensions"]
