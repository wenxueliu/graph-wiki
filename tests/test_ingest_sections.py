"""Tests for section-scoped reads and the deterministic ingest outline.

Both exist to keep a writing worker's input scoped to the section it is writing
about. Before them, every worker re-read the whole document, so the parent had a
full document read on its critical path and every worker paid for the same text.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graph_wiki.ingest_documents import (
    plan_ingest_documents,
    read_document,
    read_document_outline,
    read_document_section,
)
from graph_wiki.ingest_outline import build_outline, render_outline_markdown
from graph_wiki.text_chunker import (
    TextChunkError,
    find_section,
    section_spans,
)

ROOT = Path(__file__).resolve().parents[1]

SOURCE = """# Automation Notes

Intro paragraph.

## Sources

How a scheduled agent reads its inputs.

### Read from where you left off

A bookmark per source beats a fixed window.

### Failed reads

A failed read must be reported, never treated as a quiet day.

## Memory

Two stores: preferences and state.

## Appendix

```bash
# not a heading
echo hi
```
"""


def _plan(tmp_path: Path, source_text: str = SOURCE) -> tuple[Path, str, Path]:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    source = tmp_path / "source.md"
    source.write_text(source_text, encoding="utf-8")
    plan = plan_ingest_documents(source, vault, target_budget=64_000, hard_budget=64_000)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    return plan_path, plan["documents"][0]["document_id"], vault


def test_section_spans_cover_heading_bodies(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text(SOURCE, encoding="utf-8")

    spans = section_spans(source)
    titles = [span.heading_path[-1] for span in spans]

    assert titles == [
        "Automation Notes",
        "Sources",
        "Read from where you left off",
        "Failed reads",
        "Memory",
        "Appendix",
    ]
    # A parent's span must reach into its children; a leaf must stop at the
    # next sibling heading.
    by_title = {span.heading_path[-1]: span for span in spans}
    assert by_title["Sources"].end_byte > by_title["Read from where you left off"].end_byte
    assert by_title["Read from where you left off"].end_byte <= by_title["Failed reads"].start_byte


def test_fenced_hash_is_not_a_heading(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text(SOURCE, encoding="utf-8")

    titles = [span.heading_path[-1] for span in section_spans(source)]

    assert "not a heading" not in titles


def test_find_section_accepts_exact_and_qualified_names(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text(SOURCE, encoding="utf-8")

    exact = find_section(source, "Memory")
    qualified = find_section(source, "Sources > Failed reads")

    assert exact.heading_path[-1] == "Memory"
    assert qualified.heading_path[-1] == "Failed reads"


def test_find_section_rejects_unknown_and_reports_choices(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text(SOURCE, encoding="utf-8")

    with pytest.raises(TextChunkError) as excinfo:
        find_section(source, "Nonexistent")

    assert "no heading matches" in str(excinfo.value)


def test_ambiguous_duplicate_titles_are_reported_not_guessed(tmp_path: Path) -> None:
    duplicated = (
        "# Doc\n\n## A\n\n### Tasks\n\nfirst body text here\n\n"
        "## B\n\n### Tasks\n\nsecond body text here\n"
    )
    source = tmp_path / "source.md"
    source.write_text(duplicated, encoding="utf-8")

    with pytest.raises(TextChunkError) as excinfo:
        find_section(source, "Tasks")

    message = str(excinfo.value)
    assert "ambiguous" in message
    assert "A > Tasks" in message and "B > Tasks" in message


def test_read_document_section_is_smaller_than_the_document(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    whole = read_document(plan_path, document_id)
    section = read_document_section(plan_path, document_id, "Memory")

    assert "Two stores" in section
    assert "bookmark per source" not in section
    assert len(section) < len(whole)


def test_read_document_section_verifies_the_source_hash(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)
    source = tmp_path / "source.md"
    source.write_text(SOURCE + "\ntampered\n", encoding="utf-8")

    with pytest.raises(Exception) as excinfo:
        read_document_section(plan_path, document_id, "Memory")

    assert "hash" in str(excinfo.value).lower()


def test_outline_lists_leaf_sections_and_container_intros(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    outline = build_outline(plan_path, document_id)
    by_selector = {section["selector"]: section for section in outline["sections"]}

    # The leaf subsections are listed.
    assert any("Read from where you left off" in selector for selector in by_selector)
    assert any(selector.endswith("Memory") for selector in by_selector)
    # "Sources" is a container, but its intro ("How a scheduled agent reads its
    # inputs.") is content no other selector covers, so it is listed too.
    container = next(
        (section for selector, section in by_selector.items()
         if selector.endswith(" > Sources")), None
    )
    assert container is not None
    assert container["has_children"] is True
    assert container["size_bytes"] > 0


def test_container_section_reads_only_its_intro(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    own = read_document_section(plan_path, document_id, "Automation Notes > Sources")
    whole = read_document_section(
        plan_path, document_id, "Automation Notes > Sources", include_subsections=True
    )

    assert "How a scheduled agent reads its inputs" in own
    # The intro must not swallow its children.
    assert "bookmark per source" not in own
    assert "bookmark per source" in whole
    assert len(own) < len(whole)


def test_container_and_child_reads_do_not_double_count(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    container = read_document_section(plan_path, document_id, "Automation Notes > Sources")
    child_a = read_document_section(
        plan_path, document_id, "Automation Notes > Sources > Read from where you left off"
    )
    child_b = read_document_section(
        plan_path, document_id, "Automation Notes > Sources > Failed reads"
    )

    # No sentence should be returned by more than one selector.
    assert "How a scheduled agent reads its inputs" not in child_a
    assert "How a scheduled agent reads its inputs" not in child_b
    assert len({container, child_a, child_b}) == 3


def test_outline_coverage_accounts_for_container_intros(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    coverage = build_outline(plan_path, document_id)["coverage"]

    # Every byte below the H1 is reachable through some selector, so the only
    # uncovered prose is the title/preamble above the first H2.
    assert coverage["covered_bytes"] > 0
    assert coverage["covered_bytes"] + coverage["uncovered_bytes"] == coverage["document_bytes"]
    assert coverage["uncovered_bytes"] < coverage["document_bytes"]


def test_outline_reports_spans_and_coverage(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    outline = build_outline(plan_path, document_id)
    sections = outline["sections"]

    assert outline["coverage"]["sections"] == len(sections)
    assert outline["coverage"]["total_bytes"] > 0
    for section in sections:
        assert section["end_byte"] > section["start_byte"]
        assert section["end_line"] >= section["start_line"]
        assert section["selector"]
        assert "error" not in section


def test_outline_is_honest_about_not_deciding_the_page_count(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    markdown = render_outline_markdown(build_outline(plan_path, document_id))

    assert "not a page count" in markdown
    assert "--section" in markdown


def test_outline_ranks_an_existing_page_as_a_candidate(tmp_path: Path) -> None:
    plan_path, document_id, vault = _plan(tmp_path)
    (vault / "concepts" / "incremental-read-cursor.md").write_text(
        "---\n"
        "title: Incremental read cursor\n"
        "category: concept\n"
        "tags: [bookmark, cursor]\n"
        "summary: A bookmark per source beats a fixed window for scheduled reads.\n"
        "provenance:\n"
        "  extracted: 1.0\n"
        "  inferred: 0.0\n"
        "  ambiguous: 0.0\n"
        "---\n\n# Incremental read cursor\n\nA bookmark per source.\n",
        encoding="utf-8",
    )

    outline = build_outline(plan_path, document_id)
    cursor_section = next(
        section for section in outline["sections"]
        if "Read from where you left off" in section["selector"]
    )

    assert cursor_section["existing_candidates"]
    assert cursor_section["existing_candidates"][0]["path"] == "concepts/incremental-read-cursor.md"


def test_read_document_outline_stays_inside_the_document_range(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    sections = read_document_outline(plan_path, document_id)

    assert sections
    for section in sections:
        assert 0 <= section["start_byte"] < section["end_byte"]


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    return subprocess.run(
        [sys.executable, "-m", "graph_wiki", *args],
        cwd=cwd, env=env, text=True, capture_output=True, check=False,
    )


def test_cli_section_read_and_outline(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    section = _run_cli(
        "text-document-read", str(plan_path),
        "--document-id", document_id, "--section", "Memory",
        cwd=tmp_path,
    )
    assert section.returncode == 0, section.stderr
    assert "Two stores" in section.stdout
    assert "bookmark per source" not in section.stdout

    outline = _run_cli(
        "text-document-read", str(plan_path),
        "--document-id", document_id, "--outline",
        cwd=tmp_path,
    )
    assert outline.returncode == 0, outline.stderr
    payload = json.loads(outline.stdout)
    assert payload["sections"]

    proposed = _run_cli(
        "text-ingest-outline", str(plan_path),
        "--document-id", document_id,
        cwd=tmp_path,
    )
    assert proposed.returncode == 0, proposed.stderr
    assert "not a page count" in proposed.stdout


def test_cli_reports_an_unknown_section_without_crashing(tmp_path: Path) -> None:
    plan_path, document_id, _vault = _plan(tmp_path)

    result = _run_cli(
        "text-document-read", str(plan_path),
        "--document-id", document_id, "--section", "Nope",
        cwd=tmp_path,
    )

    assert result.returncode == 1
    assert "no heading matches" in result.stderr
