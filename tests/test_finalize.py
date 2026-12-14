import json
from pathlib import Path

import pytest

from graph_wiki.finalize import (
    append_log_event,
    finalize_documents,
    refresh_hot,
    render_index,
)
from graph_wiki.ingest_brief import build_brief, render_brief_markdown
from graph_wiki.ingest_documents import plan_ingest_documents
from graph_wiki.ingest_pipeline import PipelineContractError

PAGE_TEMPLATE = """---
title: {title}
category: concept
tags: [probe]
sources:
  - source_path: {source}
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
    - source_path: {source}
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

Body.
"""


def _vault(tmp_path: Path, *, index: str = "", log: str = "", hot: str = "") -> Path:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    if index:
        (vault / "index.md").write_text(index, encoding="utf-8")
    if log:
        (vault / "log.md").write_text(log, encoding="utf-8")
    if hot:
        (vault / "hot.md").write_text(hot, encoding="utf-8")
    return vault


def _page(vault: Path, name: str, *, title: str, summary: str) -> str:
    target = vault / "concepts" / f"{name}.md"
    target.write_text(
        PAGE_TEMPLATE.format(title=title, summary=summary, source="/tmp/probe.md"),
        encoding="utf-8",
    )
    return f"concepts/{name}.md"


def test_index_preserves_curated_entries_verbatim(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n- [[alpha]] — a hand-written summary nobody should rewrite.\n"
    )
    vault = _vault(tmp_path, index=index)
    _page(vault, "alpha", title="Alpha", summary="generated summary that must not win")

    rendered = render_index(vault, previous=index, timestamp="2026-12-07T00:00:00Z")

    assert "- [[alpha]] — a hand-written summary nobody should rewrite." in rendered
    assert "generated summary that must not win" not in rendered
    assert "Last updated: 2026-12-07T00:00:00Z" in rendered


def test_index_appends_new_page_to_its_section(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n- [[alpha]] — existing.\n\n## Entities\n"
    )
    vault = _vault(tmp_path, index=index)
    _page(vault, "alpha", title="Alpha", summary="existing.")
    _page(vault, "beta", title="Beta", summary="a brand new concept.")

    rendered = render_index(vault, previous=index, timestamp="2026-12-07T00:00:00Z")

    concepts_block = rendered.split("## Concepts", 1)[1].split("## Entities", 1)[0]
    assert "- [[alpha]] — existing." in concepts_block
    assert "- [[beta]] — a brand new concept." in concepts_block


def test_index_drops_entries_whose_page_is_gone(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n- [[alpha]] — existing.\n- [[ghost]] — deleted page.\n"
    )
    vault = _vault(tmp_path, index=index)
    _page(vault, "alpha", title="Alpha", summary="existing.")

    rendered = render_index(vault, previous=index, timestamp="2026-12-07T00:00:00Z")

    assert "ghost" not in rendered


def test_index_omits_special_files_in_uninitialized_vault(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n"
    )
    log = "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n"
    vault = _vault(tmp_path, index=index, log=log)
    _page(vault, "alpha", title="Alpha", summary="existing.")

    rendered = render_index(vault, previous=index, timestamp="2026-12-07T00:00:00Z")

    assert "- [[alpha]] — existing." in rendered
    assert "[[index]]" not in rendered
    assert "[[log]]" not in rendered


def test_index_skips_redirect_stubs(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n- [[alpha]] — existing.\n"
    )
    vault = _vault(tmp_path, index=index)
    _page(vault, "alpha", title="Alpha", summary="existing.")
    (vault / "concepts" / "old-alpha.md").write_text(
        "---\ntitle: Old Alpha\nredirects_to: \"[[concepts/alpha]]\"\n"
        "lifecycle: archived\n---\n\nredirect\n",
        encoding="utf-8",
    )

    rendered = render_index(vault, previous=index, timestamp="2026-12-07T00:00:00Z")

    assert "- [[alpha]] — existing." in rendered
    assert "old-alpha" not in rendered


def test_index_exclude_omits_live_page_by_slug(tmp_path: Path) -> None:
    index = (
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n"
        "*This index is automatically maintained. Last updated: 2020-01-01T00:00:00Z*\n\n"
        "## Concepts\n\n- [[alpha]] — existing.\n"
    )
    vault = _vault(tmp_path, index=index)
    _page(vault, "alpha", title="Alpha", summary="existing.")

    rendered = render_index(
        vault,
        previous=index,
        timestamp="2026-12-07T00:00:00Z",
        exclude={"alpha"},
    )

    assert "- [[alpha]]" not in rendered


def test_log_event_is_appended_once_per_document() -> None:
    base = "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n"
    once, changed = append_log_event(
        base,
        document_id="doc-abc",
        source_path="/tmp/source.md",
        created=["concepts/a.md"],
        updated=[],
        timestamp="2026-12-07T00:00:00Z",
    )
    assert changed
    assert once.count("doc-abc") == 1
    assert "created=\"concepts/a.md\"" in once

    twice, changed_again = append_log_event(
        once,
        document_id="doc-abc",
        source_path="/tmp/source.md",
        created=["concepts/a.md"],
        updated=[],
        timestamp="2026-12-08T00:00:00Z",
    )
    assert changed_again is False
    assert twice == once


def test_hot_refresh_bumps_only_the_timestamp() -> None:
    hot = (
        "---\ntitle: Hot Cache\nupdated: 2020-01-01T00:00:00Z\n---\n\n# Hot Cache\n\n"
        "## Recent Activity\n\n- [2020-01-01T00:00:00Z] INIT — created\n\n"
        "## Active Threads\n\n- hand-written thread prose.\n\n"
        "## Key Takeaways\n\n- hand-written takeaway.\n"
    )
    updated, changed = refresh_hot(hot, timestamp="2026-12-07T00:00:00Z")
    assert changed
    assert "updated: 2026-12-07T00:00:00Z" in updated
    # Editorial prose and the existing activity history survive untouched.
    assert "- hand-written thread prose." in updated
    assert "- hand-written takeaway." in updated
    assert "- [2020-01-01T00:00:00Z] INIT — created" in updated

    # Ingest must not grow Recent Activity: that section is a bounded, curated
    # view owned by daily-update, and duplicate bullets were never read back.
    assert "INGEST_DOCUMENT" not in updated


def test_hot_refresh_is_idempotent_on_the_same_timestamp() -> None:
    hot = "---\ntitle: Hot Cache\nupdated: 2020-01-01T00:00:00Z\n---\n\n# Hot Cache\n"
    once, _ = refresh_hot(hot, timestamp="2026-12-07T00:00:00Z")
    again, changed = refresh_hot(once, timestamp="2026-12-07T00:00:00Z")
    assert changed is False
    assert again == once


def test_finalize_commits_manifest_last_and_validates_pages(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text("# Source\n\nbody\n", encoding="utf-8")
    vault = _vault(tmp_path)
    broken = vault / "concepts" / "broken.md"
    broken.write_text("---\ntitle: Broken\n---\n\n# Broken\n", encoding="utf-8")

    plan = plan_ingest_documents(source, vault)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    document_id = plan["documents"][0]["document_id"]

    with pytest.raises(PipelineContractError):
        finalize_documents(
            plan_path, document_id,
            pages_created=["concepts/broken.md"],
            timestamp="2026-12-07T00:00:00Z",
        )
    assert not (vault / ".manifest.json").exists()

    good = _page(vault, "good", title="Good", summary="a valid page.")
    result = finalize_documents(
        plan_path, document_id, pages_created=[good], timestamp="2026-12-07T00:00:00Z"
    )

    assert result["status"] == "complete"
    assert result["special_files"]["log"] == "appended"
    stored = json.loads((vault / ".manifest.json").read_text(encoding="utf-8"))
    assert stored["ingest_documents"][document_id]["status"] == "complete"


def test_brief_ranks_overlapping_pages_and_exposes_routing(tmp_path: Path) -> None:
    source = tmp_path / "source.md"
    source.write_text(
        "# Sandbox isolation\n\nSandbox isolation keeps each coding agent in its own VM.\n",
        encoding="utf-8",
    )
    vault = _vault(tmp_path)
    _page(
        vault,
        "agent-sandbox",
        title="Agent sandbox isolation",
        summary="Sandbox isolation for coding agent execution.",
    )
    _page(
        vault,
        "cooking",
        title="Cooking notes",
        summary="Unrelated material about bread.",
    )

    plan = plan_ingest_documents(source, vault)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    brief = build_brief(plan_path, plan["documents"][0]["document_id"])

    paths = [item["path"] for item in brief["existing_pages"]["candidates"]]
    assert "concepts/agent-sandbox.md" in paths
    assert paths.index("concepts/agent-sandbox.md") < (
        paths.index("concepts/cooking.md") if "concepts/cooking.md" in paths else len(paths)
    )
    assert brief["routing"]["routes"]["concept"] == "concepts/{slug}.md"
    assert brief["budget"]["max_exploratory_tool_calls"] == 3
    markdown = render_brief_markdown(brief)
    assert "## Existing pages to merge into" in markdown
    assert "concepts/agent-sandbox.md" in markdown


def _grepped_page(
    vault: Path,
    directory: str,
    name: str,
    *,
    title: str,
    category: str,
    locator_lines: list[str],
) -> str:
    """Write a page whose locator block is spelled exactly as given."""
    locator = "\n".join(f"      {line}" for line in locator_lines)
    target = vault / directory / f"{name}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"""---
title: {title}
category: {category}
tags: [probe]
sources:
  - source_path: /tmp/probe.md
    document_id: doc-probe
    source_hash: sha256:00
    heading_path: ["Probe"]
    line_range: "1-10"
    byte_range: "0-100"
summary: A probe page for {category}.
provenance:
  extracted: 1.0
  inferred: 0.0
  ambiguous: 0.0
  locators:
    - source_path: /tmp/probe.md
{locator}
base_confidence: 0.6
lifecycle: draft
lifecycle_changed: 2026-12-07
tier: supporting
created: 2026-12-07
updated: 2026-12-07
---

# {title}

Body.
""",
        encoding="utf-8",
    )
    return f"{directory}/{name}.md"


def _brief_for(tmp_path: Path, vault: Path) -> dict:
    source = tmp_path / "source.md"
    source.write_text("# Probe\n\nA probe source about sandbox isolation.\n", encoding="utf-8")
    plan = plan_ingest_documents(source, vault)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    return build_brief(plan_path, plan["documents"][0]["document_id"])


def test_brief_samples_one_page_per_declared_type(tmp_path: Path) -> None:
    """A Layout root is plural; a page's ``category`` is the page type.

    Comparing the two directly matched only ``synthesis``, so a writer was
    shown one sample shape instead of one per type and invented the rest.
    """
    vault = _vault(tmp_path)
    _page(vault, "alpha", title="Alpha", summary="A concept page.")
    entity = vault / "entities" / "beta.md"
    entity.parent.mkdir(parents=True)
    entity.write_text(
        (vault / "concepts" / "alpha.md").read_text(encoding="utf-8")
        .replace("title: Alpha", "title: Beta")
        .replace("category: concept", "category: entity"),
        encoding="utf-8",
    )
    reference = vault / "references" / "gamma.md"
    reference.parent.mkdir(parents=True)
    reference.write_text(
        (vault / "concepts" / "alpha.md").read_text(encoding="utf-8")
        .replace("title: Alpha", "title: Gamma")
        .replace("category: concept", "category: reference"),
        encoding="utf-8",
    )

    brief = _brief_for(tmp_path, vault)

    samples = brief["schema_example"]
    assert "concepts" in samples
    assert "entities" in samples, "plural root 'entities' must still match category 'entity'"
    assert "references" in samples


def test_brief_reports_the_locator_convention_vault_uses(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _grepped_page(
        vault, "concepts", "integer-range",
        title="Integer Range",
        category="concept",
        locator_lines=["start_line: 1", "end_line: 2", "start_byte: 0", "end_byte: 9"],
    )
    _grepped_page(
        vault, "concepts", "integer-range-two",
        title="Integer Range Two",
        category="concept",
        locator_lines=["start_line: 3", "end_line: 4", "start_byte: 10", "end_byte: 19"],
    )
    _grepped_page(
        vault, "concepts", "string-range",
        title="String Range",
        category="concept",
        locator_lines=['line_range: "1-2"', 'byte_range: "0-9"'],
    )

    brief = _brief_for(tmp_path, vault)

    convention = brief["locator_convention"]
    assert "start_line" in convention["keys"]
    assert "line_range" not in convention["keys"], "the dominant shape must win"
    assert convention["conflicting_shapes"] == 1
    assert "## Source locator convention in this vault" in render_brief_markdown(brief)


def test_brief_sample_does_not_contradict_the_stated_convention(tmp_path: Path) -> None:
    """The sample is copied verbatim, so it must use the convention above it."""
    vault = _vault(tmp_path)
    _grepped_page(
        vault, "concepts", "old-style",
        title="Old Style",
        category="concept",
        locator_lines=['line_range: "1-2"', 'byte_range: "0-9"'],
    )
    _grepped_page(
        vault, "concepts", "new-style-a",
        title="New Style A",
        category="concept",
        locator_lines=["start_line: 1", "end_line: 2", "start_byte: 0", "end_byte: 9"],
    )
    _grepped_page(
        vault, "concepts", "new-style-b",
        title="New Style B",
        category="concept",
        locator_lines=["start_line: 3", "end_line: 4", "start_byte: 10", "end_byte: 19"],
    )

    brief = _brief_for(tmp_path, vault)

    conventional = frozenset(brief["locator_convention"]["keys"])
    sample = brief["schema_example"]["concepts"]
    assert frozenset(sample["locator_keys"]) == conventional
    assert "old-style" not in sample["path"]


def test_brief_renders_actual_frontmatter_not_just_body(tmp_path: Path) -> None:
    """The body excerpt has no frontmatter, so it could not teach the schema."""
    vault = _vault(tmp_path)
    _page(vault, "alpha", title="Alpha", summary="A concept page about sandbox isolation.")

    brief = _brief_for(tmp_path, vault)
    markdown = render_brief_markdown(brief)

    assert "```yaml" in markdown
    assert "category: concept" in markdown
    assert "lifecycle_changed:" in markdown


def test_brief_stays_well_formed_when_no_locator_convention_exists(tmp_path: Path) -> None:
    """A vault with no provenance locators must not render a glued heading."""
    vault = _vault(tmp_path)
    bare = vault / "concepts" / "bare.md"
    bare.write_text(
        """---
title: Bare
category: concept
tags: [probe]
sources: []
summary: No locators here.
provenance:
  extracted: 1.0
  inferred: 0.0
  ambiguous: 0.0
base_confidence: 0.5
lifecycle: draft
lifecycle_changed: 2026-12-07
tier: supporting
created: 2026-12-07
updated: 2026-12-07
---

# Bare

Body.
""",
        encoding="utf-8",
    )

    brief = _brief_for(tmp_path, vault)

    assert brief["locator_convention"]["keys"] == []
    markdown = render_brief_markdown(brief)
    lines = markdown.splitlines()
    in_fence = False
    for index, line in enumerate(lines):
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if line.startswith("## ") and index > 0 and not in_fence:
            assert not lines[index - 1].strip(), f"heading glued: {line}"
    assert markdown.count("```") % 2 == 0, "unbalanced code fences"
    assert "## Page shape to imitate" in markdown
