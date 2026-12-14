"""Tests for ``graph-wiki delete``: planning, archiving, index, log, redirect."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graph_wiki.cli import build_parser
from graph_wiki.page_delete import DeleteError, delete_page


def _page(path: Path, title: str, body: str, *, summary: str = "A test page.") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "---",
                f"title: {title}",
                "category: concept",
                "tags: [test]",
                "sources: [manual]",
                f"summary: {summary}",
                "lifecycle: reviewed",
                "updated: 2026-01-01",
                "---",
                "",
                body,
            ]
        ),
        encoding="utf-8",
    )


def _vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    _page(vault / "concepts" / "foo.md", "Foo Concept", "Body of foo.")
    _page(
        vault / "concepts" / "bar.md",
        "Bar Concept",
        "Links to [[foo]] and [[concepts/foo|the foo page]].",
    )
    (vault / "index.md").write_text(
        "\n".join(
            [
                "---",
                "title: Wiki Index",
                "---",
                "",
                "# Wiki Index",
                "",
                "*This index is automatically maintained. Last updated: 2026-01-01T00:00:00Z*",
                "",
                "## Concepts",
                "",
                "- [[foo]] — A test page.",
                "- [[bar]] — A test page.",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return vault


def test_parser_exposes_delete_flags() -> None:
    args = build_parser().parse_args(
        ["delete", "concepts/foo", "--vault", "/tmp/vault", "--hard", "--yes", "--json"]
    )
    assert args.func.__name__ == "cmd_delete"
    assert args.page == "concepts/foo"
    assert args.vault == "/tmp/vault"
    assert args.hard is True
    assert args.yes is True
    assert args.json is True


def test_plan_writes_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    before = sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*"))

    report = delete_page(vault, "concepts/foo")

    assert report["status"] == "planned"
    assert report["dry_run"] is True
    assert report["mode"] == "archive"
    assert report["archive"]["path"].endswith("-delete/pages/concepts/foo.md")
    assert report["inbound_links"] == [{"page": "concepts/bar.md", "kind": "wikilink"}]
    assert report["index"]["changed"] is True
    assert sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*")) == before


def test_archive_delete_moves_page_and_updates_tracking(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    report = delete_page(vault, "concepts/foo", apply=True, reason="retired")

    assert report["status"] == "ok"
    assert report["mode"] == "archive"
    assert not (vault / "concepts" / "foo.md").exists()
    archive = vault / report["archive"]["path"]
    assert archive.is_file()
    assert archive.read_text(encoding="utf-8").startswith("---\ntitle: Foo Concept")
    meta = json.loads((vault / report["archive"]["meta"]).read_text(encoding="utf-8"))
    assert meta["page"] == "concepts/foo.md"
    assert meta["reason"] == "retired"
    assert meta["mode"] == "archive"
    assert meta["restore"]["copy_to"] == "concepts/foo.md"

    index = (vault / "index.md").read_text(encoding="utf-8")
    assert "[[foo]]" not in index
    assert "[[bar]]" in index

    log = (vault / "log.md").read_text(encoding="utf-8")
    assert "DELETE_PAGE" in log
    assert 'page="concepts/foo.md"' in log
    assert "mode=\"archive\"" in log


def test_hard_delete_leaves_no_archive(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    report = delete_page(vault, "concepts/foo", hard=True, apply=True)

    assert report["status"] == "ok"
    assert report["mode"] == "hard"
    assert report["archive"] is None
    assert not (vault / "concepts" / "foo.md").exists()
    assert not (vault / "_archives").exists()
    assert "DELETE_PAGE" in (vault / "log.md").read_text(encoding="utf-8")


def test_redirect_keeps_a_stub_and_archives_the_body(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _page(vault / "concepts" / "new-foo.md", "New Foo", "Replacement body.")

    report = delete_page(vault, "concepts/foo", redirect_to="concepts/new-foo", apply=True)

    assert report["status"] == "ok"
    assert report["mode"] == "redirect"
    stub = (vault / "concepts" / "foo.md").read_text(encoding="utf-8")
    assert 'redirects_to: "[[concepts/new-foo]]"' in stub
    assert "lifecycle: archived" in stub
    assert "Body of foo." not in stub
    archived = (vault / report["archive"]["path"]).read_text(encoding="utf-8")
    assert "Body of foo." in archived
    index = (vault / "index.md").read_text(encoding="utf-8")
    assert "[[foo]]" not in index
    assert "[[new-foo]]" in index


def test_index_rebuild_uses_frozen_markdown_link_format(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "index.md").write_text(
        "---\ntitle: Wiki Index\n---\n\n# Wiki Index\n\n## Concepts\n\n- [[foo]] — old\n",
        encoding="utf-8",
    )
    (vault / "_meta" / "context").mkdir(parents=True)
    (vault / "_meta" / "context" / "wiki-context.json").write_text(
        json.dumps({"link_format": "markdown"}),
        encoding="utf-8",
    )

    delete_page(vault, "concepts/foo", apply=True)

    index = (vault / "index.md").read_text(encoding="utf-8")
    assert "[Bar Concept](concepts/bar.md)" in index
    assert "[[bar]]" not in index


def test_refuses_system_files_and_system_areas(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "_raw").mkdir()
    (vault / "_raw" / "source.md").write_text("raw\n", encoding="utf-8")
    (vault / "notes").mkdir()
    (vault / "notes" / "scratch.md").write_text("scratch\n", encoding="utf-8")

    for target in ("index.md", "_raw/source.md", "notes/scratch.md"):
        with pytest.raises(DeleteError):
            delete_page(vault, target)
    assert (vault / "index.md").exists()
    assert (vault / "_raw" / "source.md").exists()


def test_refuses_traversal_absolute_and_missing_pages(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    for target in ("../outside.md", "/etc/passwd", "concepts/missing"):
        with pytest.raises(DeleteError):
            delete_page(vault, target)


def test_refuses_self_redirect_and_redirect_stubs(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _page(vault / "concepts" / "old-foo.md", "Old Foo", "Old body.")
    (vault / "concepts" / "old-foo.md").write_text(
        "\n".join(
            [
                "---",
                "title: Old Foo",
                'redirects_to: "[[concepts/new-foo]]"',
                "lifecycle: archived",
                "---",
                "",
                "redirect",
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(DeleteError):
        delete_page(vault, "concepts/foo", redirect_to="concepts/foo")
    with pytest.raises(DeleteError):
        delete_page(vault, "concepts/bar", redirect_to="concepts/old-foo")


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_refuses_symlinked_page(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n", encoding="utf-8")
    (vault / "concepts" / "link.md").symlink_to(outside)
    with pytest.raises(DeleteError):
        delete_page(vault, "concepts/link")
    assert outside.exists()


def test_failed_log_append_restores_page_and_index(tmp_path: Path, monkeypatch) -> None:
    vault = _vault(tmp_path)
    original_page = (vault / "concepts" / "foo.md").read_text(encoding="utf-8")
    original_index = (vault / "index.md").read_text(encoding="utf-8")

    import graph_wiki.page_delete as module

    def boom(*args, **kwargs):
        raise module.log_append.LogError("log is unavailable")

    monkeypatch.setattr(module.log_append, "append_event", boom)
    report = delete_page(vault, "concepts/foo", apply=True)

    assert report["status"] == "failed"
    assert "log is unavailable" in report["error"]
    assert (vault / "concepts" / "foo.md").read_text(encoding="utf-8") == original_page
    assert (vault / "index.md").read_text(encoding="utf-8") == original_index


def test_cli_end_to_end(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home").mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "graph_wiki.cli",
            "delete",
            "concepts/foo",
            "--vault",
            str(vault),
            "--yes",
            "--json",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "ok"
    assert not (vault / "concepts" / "foo.md").exists()
