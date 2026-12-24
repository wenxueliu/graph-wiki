"""Tests for anchored Markdown section extraction."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from graph_wiki.page_sections import SectionError, extract_sections, sections_for_pages


PAGE = """---
title: Example Page
category: concept
tags: [test]
summary: A page for section extraction.
lifecycle: draft
updated: 2026-12-24
tier: supporting
---

# Example Page

Intro text with a query word.

## Methods

The methods section explains the approach in detail.

### Deployment

Deployment notes that belong to the methods section.

## Results

Results talk about something else.

```markdown
## Not a real heading
```

## 方法论

这里讨论中文的方法论内容。
"""


def test_extract_sections_prefers_anchored_subtree_and_keeps_line_ranges() -> None:
    result = extract_sections(PAGE, terms=["methods"], max_sections=3)
    headings = [item["heading"] for item in result["selections"]]
    assert "Methods" in headings
    selected = next(item for item in result["selections"] if item["heading"] == "Methods")
    # The subtree includes its child heading and stops before the next sibling.
    assert selected["start_line"] == PAGE.splitlines().index("## Methods") + 1
    assert selected["end_line"] == PAGE.splitlines().index("## Results")
    assert "Deployment notes" in selected["text"]
    assert "Not a real heading" not in selected["text"]
    assert result["metadata"]["lifecycle"] == "draft"
    assert result["metadata"]["updated"] == "2026-12-24"


def test_extract_sections_excludes_level_one_title_and_supports_cjk_fragments() -> None:
    result = extract_sections(PAGE, terms=["有哪些方法论"], max_sections=2)
    headings = [item["heading"] for item in result["selections"]]
    assert "方法论" in headings
    assert "Example Page" not in headings


def test_extract_sections_heading_filter_requires_a_match() -> None:
    result = extract_sections(PAGE, headings=["Result"], max_sections=3)
    assert [item["heading"] for item in result["selections"]] == ["Results"]
    none = extract_sections(PAGE, headings=["no-such-heading"], max_sections=3)
    assert none["selections"] == []


def test_extract_sections_requires_a_selector() -> None:
    import pytest

    with pytest.raises(SectionError):
        extract_sections(PAGE)


def test_sections_for_pages_rejects_raw_and_escape_paths(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "page.md").write_text(PAGE, encoding="utf-8")
    (vault / "_raw").mkdir()
    (vault / "_raw" / "source.md").write_text(PAGE, encoding="utf-8")
    import pytest

    with pytest.raises(SectionError):
        sections_for_pages(vault, ["_raw/source.md"], terms=["methods"])
    with pytest.raises(SectionError):
        sections_for_pages(vault, ["../outside.md"], terms=["methods"])


def test_page_sections_cli_reports_line_ranges(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    (vault / "concepts" / "page.md").write_text(PAGE, encoding="utf-8")
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    proc = subprocess.run(
        [
            sys.executable, "-m", "graph_wiki.cli", "page-sections",
            "concepts/page.md", "--vault", str(vault), "--term", "methods",
            "--max-sections", "2",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["pages"][0]["page"] == "concepts/page.md"
    assert any(item["heading"] == "Methods" for item in data["pages"][0]["selections"])
