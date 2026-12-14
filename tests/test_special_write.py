from pathlib import Path

import pytest

from graph_wiki.page_write import (
    PageConflict,
    PageWriteError,
    file_hash,
    page_hash,
)
from graph_wiki.special_write import write_special


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    (vault / "_meta").mkdir(parents=True)
    return vault


def test_special_write_uses_compare_and_swap(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    hot = vault / "hot.md"
    hot.write_text("---\ntitle: Hot Cache\n---\n\nold\n", encoding="utf-8")
    base = page_hash(vault, "hot.md")

    result = write_special(
        vault,
        "hot.md",
        "---\ntitle: Hot Cache\n---\n\nnew\n",
        expect_hash=base,
    )
    assert result["status"] == "written"
    assert "new" in hot.read_text(encoding="utf-8")

    with pytest.raises(PageConflict):
        write_special(
            vault,
            "hot.md",
            "---\ntitle: Hot Cache\n---\n\nstale\n",
            expect_hash=base,
        )


def test_special_write_accepts_taxonomy_and_rejects_pages(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    taxonomy = vault / "_meta" / "taxonomy.md"
    taxonomy.write_text("# Taxonomy\n", encoding="utf-8")

    result = write_special(
        vault,
        "_meta/taxonomy.md",
        "# Taxonomy\n\n- new-tag\n",
        expect_hash=page_hash(vault, "_meta/taxonomy.md"),
    )
    assert result["status"] == "written"

    with pytest.raises(PageWriteError):
        write_special(
            vault,
            "concepts/alpha.md",
            "# Alpha\n",
            expect_hash="absent",
        )


def test_special_write_retry_is_idempotent(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    hot = vault / "hot.md"
    hot.write_text("old\n", encoding="utf-8")
    base = page_hash(vault, "hot.md")
    content = "new\n"
    assert write_special(vault, "hot.md", content, expect_hash=base)["status"] == "written"
    retry = write_special(vault, "hot.md", content, expect_hash=base)
    assert retry["status"] == "unchanged"


def test_special_write_covers_index_and_manifest(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    index = vault / "index.md"
    index.write_text("# Index\n", encoding="utf-8")
    write_special(
        vault,
        "index.md",
        "# Index\n\n- [[alpha]]\n",
        expect_hash=page_hash(vault, "index.md"),
    )
    assert "[[alpha]]" in index.read_text(encoding="utf-8")

    manifest = vault / ".manifest.json"
    manifest.write_text("{}\n", encoding="utf-8")
    result = write_special(
        vault,
        ".manifest.json",
        '{"version": 1, "sources": []}\n',
        expect_hash=file_hash(vault, ".manifest.json"),
    )
    assert result["status"] == "written"
    assert manifest.read_text(encoding="utf-8").startswith('{"version"')


def test_special_write_rejects_invalid_manifest_json(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / ".manifest.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(PageWriteError):
        write_special(
            vault,
            ".manifest.json",
            "{not json",
            expect_hash=file_hash(vault, ".manifest.json"),
        )
