"""Tests for deterministic wiki-query preparation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _page(vault: Path, name: str, *, title: str, summary: str, links: list[str] | None = None) -> None:
    path = vault / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"title: {title}",
        "category: concepts",
        "tags: [test]",
        "sources: [manual]",
        "created: 2026-07-01",
        "updated: 2026-07-01",
        f"summary: {summary}",
        "---",
        f"# {title}",
    ]
    for link in links or []:
        lines.append(f"[[{link}]]")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    return subprocess.run(
        [sys.executable, "-m", "graph_wiki.cli", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def make_case(tmp_path: Path):
    vault = tmp_path / "vault"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _page(vault, "concepts/transformer", title="Transformer Architecture", summary="Self-attention model.")
    _page(vault, "concepts/attention", title="Attention Mechanism", summary="Weighted lookup.", links=["transformer"])
    context = {
        "vault_path": str(vault),
        "retrieval": {"mode": "live", "pack_channel": "release"},
        "qmd": {"available": False, "transport": "mcp", "search_mode": "quality"},
        "link_format": "wikilink",
        "owner_rules": {"path": str(vault / "AGENTS.md")},
        "writing_profile": {"path": str(vault / "WRITING.md")},
        "optional_metadata": {
            "active_knowledge_pack": {
                "name": "default",
                "knowledge_profile": {"contract": {"name": "default"}},
            }
        },
    }
    (artifacts / "wiki-context.json").write_text(json.dumps(context), encoding="utf-8")
    return vault, artifacts


def test_prepare_cleans_invocation_and_writes_fast_artifacts(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query @work weighted lookup",
        "--artifacts",
        str(artifacts),
    )
    assert proc.returncode == 0, proc.stderr
    brief = json.loads(proc.stdout)
    profile = json.loads((artifacts / "query-profile.json").read_text(encoding="utf-8"))
    assert profile["profile"] == "fast"
    assert profile["profile_explicit"] is False
    assert profile["question"] == "weighted lookup"
    assert profile["run_id"] == artifacts.name
    assert profile["vault_selector"] == "work"
    assert brief["query_id"] == profile["query_id"]
    assert brief["question"] == "weighted lookup"
    assert brief["query_shape"] == "direct"
    assert brief["vault_scale"] == "small"
    assert brief["mode"] == "normal"
    assert brief["qmd_status"] == "unavailable"
    assert brief["candidate_limit"] == 2
    assert brief["read_budget"] == len(brief["should_read"])
    assert brief["artifacts"]["candidate_evidence"] == str(artifacts / "candidate-evidence.json")
    assert (artifacts / "graph-prepass.json").is_file()
    assert (artifacts / "query-context.md").is_file()
    evidence = json.loads((artifacts / "candidate-evidence.json").read_text(encoding="utf-8"))
    assert evidence["candidate_limit"] == 2
    assert evidence["candidate_count"] <= 2
    assert evidence["retrieval_path"] == "whole_read"
    assert evidence["evidence"], "fast prepare should inline candidate evidence"
    assert evidence["bodies_read"], "inline evidence should be recorded as page reads"
    assert all(item["method"] == "full read" for item in evidence["bodies_read"])
    assert brief["evidence"] == evidence["evidence"]
    assert brief["should_read"] == [page["page"] for page in evidence["evidence"]]
    trace = json.loads((artifacts / "retrieval-trace.json").read_text(encoding="utf-8"))
    assert trace["bodies_read"] == evidence["bodies_read"]
    assert trace["retrieval_path"] == evidence["retrieval_path"]
    assert trace["commands"] and trace["commands"][0]["argv"][1] == "query-prepare"
    context = (artifacts / "query-context.md").read_text(encoding="utf-8")
    for key in (
        "query_id",
        "profile",
        "question",
        "query_shape",
        "vault_scale",
        "retrieval_mode",
        "mode",
        "index_only",
        "filtered",
        "blocked_tags",
        "vault_pages",
        "qmd_status",
    ):
        assert f"{key}:" in context


def test_prepare_inlines_sections_for_long_pages(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    page = vault / "concepts" / "attention.md"
    lines = page.read_text(encoding="utf-8").splitlines()
    lines += ["", "## Weighted lookup"] + [f"weighted lookup detail {i}" for i in range(110)]
    lines += ["", "## Other"] + [f"other detail {i}" for i in range(30)]
    page.write_text("\n".join(lines) + "\n", encoding="utf-8")
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query weighted lookup",
        "--artifacts",
        str(artifacts),
    )
    assert proc.returncode == 0, proc.stderr
    evidence = json.loads((artifacts / "candidate-evidence.json").read_text(encoding="utf-8"))
    attention = next(item for item in evidence["evidence"] if item["page"] == "concepts/attention.md")
    assert attention["read_mode"] == "section"
    assert attention["body_lines"] > 100
    assert any(item["heading"] == "Weighted lookup" for item in attention["selections"])
    trace = json.loads((artifacts / "retrieval-trace.json").read_text(encoding="utf-8"))
    assert any(item["method"] == "section" for item in trace["bodies_read"])


def test_prepare_strict_mode_does_not_write_candidate_evidence(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query --strict attention",
        "--artifacts",
        str(artifacts),
    )
    assert proc.returncode == 0, proc.stderr
    brief = json.loads(proc.stdout)
    profile = json.loads((artifacts / "query-profile.json").read_text(encoding="utf-8"))
    assert profile["profile"] == "strict"
    assert profile["profile_explicit"] is True
    assert brief["question"] == "attention"
    assert not (artifacts / "candidate-evidence.json").exists()
    assert brief["artifacts"]["candidate_evidence"] == ""


def test_prepare_index_only_locks_body_reads_and_records_mode(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query transformer",
        "--artifacts",
        str(artifacts),
        "--mode",
        "index_only",
    )
    assert proc.returncode == 0, proc.stderr
    brief = json.loads(proc.stdout)
    context = (artifacts / "query-context.md").read_text(encoding="utf-8")
    evidence = json.loads((artifacts / "candidate-evidence.json").read_text(encoding="utf-8"))
    assert brief["index_only"] is True
    assert brief["mode"] == "index_only"
    assert "index_only: true" in context
    assert "mode: index_only" in context
    assert evidence["bodies_read"] == []
    assert evidence["next_read_set"] == []


def test_prepare_filtered_mode_removes_blocked_visibility(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    page = vault / "concepts" / "transformer.md"
    page.write_text(
        page.read_text(encoding="utf-8").replace(
            "tags: [test]", "tags: [test, visibility/internal]"
        ).replace("updated: 2026-07-01", "updated: 2026-07-01\nvisibility: internal"),
        encoding="utf-8",
    )
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query transformer",
        "--artifacts",
        str(artifacts),
        "--mode",
        "filtered",
    )
    assert proc.returncode == 0, proc.stderr
    brief = json.loads(proc.stdout)
    prepass = json.loads((artifacts / "graph-prepass.json").read_text(encoding="utf-8"))
    evidence = json.loads((artifacts / "candidate-evidence.json").read_text(encoding="utf-8"))
    assert brief["filtered"] is True
    assert brief["mode"] == "filtered"
    assert "visibility/internal" in brief["blocked_tags"]
    for payload in (brief, prepass, evidence):
        assert "concepts/transformer.md" not in json.dumps(payload, ensure_ascii=False)
    context = (artifacts / "query-context.md").read_text(encoding="utf-8")
    assert "filtered: true" in context
    assert "mode: filtered" in context


def test_prepare_requires_resolved_context(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    (artifacts / "wiki-context.json").unlink()
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query transformer",
        "--artifacts",
        str(artifacts),
    )
    assert proc.returncode == 2
    assert "wiki-context.json" in proc.stderr


def test_prepare_rejects_conflicting_profile_tokens(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path)
    proc = _run(
        tmp_path,
        "query-prepare",
        "--invocation",
        "/wiki-query --strict --fast transformer",
        "--artifacts",
        str(artifacts),
    )
    assert proc.returncode == 2
    assert "conflicting" in proc.stderr


def test_narrow_pages_prefers_the_method_title_for_the_query_intent() -> None:
    from graph_wiki.query_prepare import _intent_terms, _narrow_pages

    candidates = {
        "concepts/a.md": {"title": "CRSI", "summary": ""},
        "references/b.md": {"title": "Harness RSI 方法谱系", "summary": ""},
    }
    terms = _intent_terms(["rsi", "有哪些方法论"])
    assert _narrow_pages(list(candidates), candidates, terms, 1) == ["references/b.md"]
