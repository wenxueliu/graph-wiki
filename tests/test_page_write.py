from pathlib import Path

import pytest

from graph_wiki.page_write import (
    PageConflict,
    PageWriteError,
    page_hash,
    write_page,
)

PAGE = """---
title: {title}
category: concept
tags: [probe]
sources:
  - source_path: /tmp/probe.md
    document_id: doc-probe
    source_hash: sha256:00
    heading_path: ["Probe"]
    line_range: "1-10"
    byte_range: "0-100"
summary: {summary}
provenance:
  extracted: 1.0
  inferred: 0.0
  ambiguous: 0.0
  locators:
    - source_path: /tmp/probe.md
      document_id: doc-probe
      source_hash: sha256:00
      heading_path: ["Probe"]
      line_range: "1-10"
      byte_range: "0-100"
base_confidence: 0.6
lifecycle: draft
lifecycle_changed: 2026-12-07
tier: supporting
created: 2026-12-07
updated: 2026-12-07
---

# {title}

{body}
"""


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    return vault


def test_page_hash_reports_absent_then_sha256(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    assert page_hash(vault, "concepts/alpha.md") == "absent"

    path = vault / "concepts" / "alpha.md"
    path.write_text("body\n", encoding="utf-8")
    value = page_hash(vault, "concepts/alpha.md")
    assert value.startswith("sha256:")
    assert len(value) == len("sha256:") + 64


def test_write_page_uses_compare_and_swap(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    content = PAGE.format(title="Alpha", summary="alpha summary.", body="first.")
    result = write_page(vault, "concepts/alpha.md", content, expect_hash="absent")
    assert result["status"] == "written"
    assert result["created"] is True
    assert (vault / "concepts" / "alpha.md").read_text(encoding="utf-8") == content

    current = page_hash(vault, "concepts/alpha.md")
    updated = PAGE.format(title="Alpha", summary="alpha summary.", body="second.")
    result = write_page(vault, "concepts/alpha.md", updated, expect_hash=current)
    assert result["created"] is False
    assert result["previous_hash"] == current
    assert "second." in (vault / "concepts" / "alpha.md").read_text(encoding="utf-8")

    with pytest.raises(PageConflict):
        write_page(vault, "concepts/alpha.md", content, expect_hash=current)


def test_write_page_rejects_a_contract_failure_without_writing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    path = vault / "concepts" / "alpha.md"
    path.write_text("original\n", encoding="utf-8")

    with pytest.raises(PageWriteError):
        write_page(
            vault,
            "concepts/alpha.md",
            "---\ntitle: Alpha\n---\n\n# Alpha\n",
            expect_hash=page_hash(vault, "concepts/alpha.md"),
        )
    assert path.read_text(encoding="utf-8") == "original\n"


def test_write_page_rejects_an_unsafe_target(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    with pytest.raises(PageWriteError):
        page_hash(vault, "../outside.md")


def test_maintenance_write_skips_contract_but_stays_locked(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    path = vault / "concepts" / "legacy.md"
    path.write_text("---\ntitle: Legacy\n---\n\nold body\n", encoding="utf-8")
    base = page_hash(vault, "concepts/legacy.md")

    result = write_page(
        vault,
        "concepts/legacy.md",
        "---\ntitle: Legacy\n---\n\nold body plus a link\n",
        expect_hash=base,
        check_contract=False,
    )
    assert result["status"] == "written"
    assert "old body plus a link" in path.read_text(encoding="utf-8")

    with pytest.raises(PageWriteError):
        write_page(
            vault,
            "concepts/new.md",
            "new\n",
            expect_hash="absent",
            check_contract=False,
        )


def test_retry_after_a_successful_but_unreported_write_is_idempotent(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    content = PAGE.format(title="Alpha", summary="alpha summary.", body="first.")
    base = page_hash(vault, "concepts/alpha.md")
    first = write_page(vault, "concepts/alpha.md", content, expect_hash=base)
    assert first["status"] == "written"

    # Simulate a caller that crashed after the write and retries with the old
    # base hash: the body already matches, so this is unchanged, not a conflict.
    retry = write_page(vault, "concepts/alpha.md", content, expect_hash=base)
    assert retry["status"] == "unchanged"
    assert retry["hash"] == first["hash"]
