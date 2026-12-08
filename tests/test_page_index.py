"""The page index is a cache: it may change speed, never results."""

import json
from pathlib import Path

from graph_wiki.knowledge_pack import active_knowledge_pack
from graph_wiki.page_check import check_page, page_identity
from graph_wiki.page_index import (
    INDEX_RELATIVE_PATH,
    index_path,
    iter_identities,
    iter_page_files,
    load_index,
    resolve_identities,
    write_index,
)

PAGE = """---
title: {title}
category: concept
tags: [probe]
sources: []
summary: {summary}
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

# {title}

Body.
"""


def _vault(tmp_path: Path, count: int = 5) -> Path:
    vault = tmp_path / "vault"
    (vault / "concepts").mkdir(parents=True)
    for index in range(count):
        (vault / "concepts" / f"page{index}.md").write_text(
            PAGE.format(title=f"Page {index}", summary=f"Summary {index}."),
            encoding="utf-8",
        )
    return vault


def _uncached(vault: Path) -> list[dict]:
    """The spelling the index replaced, kept here as the oracle."""
    pack = active_knowledge_pack(vault)
    out = []
    for relative in iter_page_files(vault, pack.content_roots, pack.skip_dirs):
        text = (vault / relative).read_text(encoding="utf-8", errors="replace")
        stem = relative.rsplit("/", 1)[-1][:-3]
        identity = page_identity(text, fallback_title=stem)
        identity["path"] = relative
        out.append(identity)
    return sorted(out, key=lambda item: item["path"])


def test_cold_index_matches_uncached_scan(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    assert sorted(iter_identities(vault, pack), key=lambda i: i["path"]) == _uncached(vault)


def test_warm_index_matches_uncached_scan(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    iter_identities(vault, pack)
    assert sorted(iter_identities(vault, pack), key=lambda i: i["path"]) == _uncached(vault)


def test_edited_page_is_detected(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    iter_identities(vault, pack)

    target = vault / "concepts" / "page2.md"
    target.write_text(
        PAGE.format(title="Renamed", summary="Different."), encoding="utf-8"
    )

    titles = {item["path"]: item["title"] for item in iter_identities(vault, pack)}
    assert titles["concepts/page2.md"] == "Renamed"


def test_deleted_page_is_dropped(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    iter_identities(vault, pack)

    (vault / "concepts" / "page1.md").unlink()

    paths = {item["path"] for item in iter_identities(vault, pack)}
    assert "concepts/page1.md" not in paths


def test_new_page_is_added(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    iter_identities(vault, pack)

    (vault / "concepts" / "added.md").write_text(
        PAGE.format(title="Added", summary="New."), encoding="utf-8"
    )

    paths = {item["path"] for item in iter_identities(vault, pack)}
    assert "concepts/added.md" in paths


def test_corrupt_index_falls_back_to_full_scan(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    expected = _uncached(vault)

    index_path(vault).parent.mkdir(parents=True, exist_ok=True)
    index_path(vault).write_text("{not json", encoding="utf-8")

    assert sorted(iter_identities(vault, pack), key=lambda i: i["path"]) == expected


def test_wrong_version_index_falls_back(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    expected = _uncached(vault)

    index_path(vault).parent.mkdir(parents=True, exist_ok=True)
    index_path(vault).write_text(
        json.dumps({"version": 999, "pages": {"concepts/page0.md": {}}}),
        encoding="utf-8",
    )

    assert load_index(vault)["pages"] == {}
    assert sorted(iter_identities(vault, pack), key=lambda i: i["path"]) == expected


def test_index_from_another_vault_is_ignored(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    expected = _uncached(vault)

    index_path(vault).parent.mkdir(parents=True, exist_ok=True)
    index_path(vault).write_text(
        json.dumps(
            {"version": 1, "vault": "/somewhere/else", "pages": {"concepts/page0.md": {}}}
        ),
        encoding="utf-8",
    )

    assert load_index(vault)["pages"] == {}
    assert sorted(iter_identities(vault, pack), key=lambda i: i["path"]) == expected


def test_unwritable_vault_still_returns_identities(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)

    # A file where the index directory belongs makes the write impossible.
    (vault / "_meta").write_text("not a directory", encoding="utf-8")

    assert len(iter_identities(vault, pack)) == 5


def test_check_page_result_identical_with_and_without_index(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    candidate = PAGE.format(title="Page 2", summary="Collides with an existing title.")

    first = check_page(vault, target="concepts/new.md", content=candidate, mode="create")
    second = check_page(vault, target="concepts/new.md", content=candidate, mode="create")
    third = check_page(vault, target="concepts/new.md", content=candidate, mode="create")

    assert first == second == third
    assert first["status"] == "warn"
    assert any(
        item["path"] == "concepts/page2.md"
        for item in first["findings"]["duplicate_titles"]
    )


def test_index_path_lives_outside_content_roots(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    assert not any(
        str(INDEX_RELATIVE_PATH).startswith(root) for root in pack.content_roots
    )
    iter_identities(vault, pack)
    assert "pages.json" not in " ".join(
        iter_page_files(vault, pack.content_roots, pack.skip_dirs)
    )


def test_write_index_reports_failure_without_raising(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "_meta").write_text("not a directory", encoding="utf-8")
    assert write_index(vault, {"version": 1, "pages": {}}) is False


def test_resolve_identities_accepts_preset_cache(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    pack = active_knowledge_pack(vault)
    first, index = resolve_identities(
        vault,
        roots=pack.content_roots,
        skip_dirs=pack.skip_dirs,
        parse=lambda text, stem: page_identity(text, fallback_title=stem),
    )
    second, _ = resolve_identities(
        vault,
        roots=pack.content_roots,
        skip_dirs=pack.skip_dirs,
        parse=lambda text, stem: page_identity(text, fallback_title=stem),
        cached_pages=index["pages"],
    )
    assert first == second
