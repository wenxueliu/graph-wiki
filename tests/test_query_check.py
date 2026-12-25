from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / ".skills" / "wiki-query" / "scripts" / "query_check.py"


def load_checker():
    spec = importlib.util.spec_from_file_location("wiki_query_check", CHECKER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _page(vault: Path, name: str, title: str) -> None:
    path = vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join([f"line {i}" for i in range(1, 25)])
    path.write_text(
        "---\n"
        f"title: {title}\n"
        "lifecycle: draft\n"
        "updated: 2026-12-24\n"
        "---\n"
        "# Title\n"
        + body
        + "\n",
        encoding="utf-8",
    )


def make_case(tmp_path: Path, *, profile: str = "fast", include_plan: bool = False, include_evidence: bool = False):
    vault = tmp_path / "vault"
    artifacts = tmp_path / "artifacts"
    _page(vault, "concepts/page-one.md", "Page One")
    _page(vault, "concepts/page-two.md", "Page Two")
    _page(vault, "concepts/page-three.md", "Page Three")
    artifacts.mkdir()
    profile_data = {
        "profile": profile,
        "profile_explicit": profile == "strict",
        "original_invocation": "/wiki-query --strict example question" if profile == "strict" else "/wiki-query example question",
        "vault_selector": None,
        "question": "example question",
        "query_id": "q-0123456789",
        "run_id": artifacts.name,
    }
    (artifacts / "query-profile.json").write_text(json.dumps(profile_data), encoding="utf-8")
    (artifacts / "wiki-context.json").write_text(
        json.dumps({"vault_path": str(vault), "retrieval": {"mode": "live"}, "qmd": {"available": False}}),
        encoding="utf-8",
    )
    (artifacts / "query-context.md").write_text(
        "\n".join(
            [
                "query_id: q-0123456789",
                f"profile: {profile}",
                "question: example question",
                "query_shape: direct",
                "vault_scale: large",
                "retrieval_mode: live",
                "mode: normal",
                "index_only: false",
                "filtered: false",
                "blocked_tags: []",
                "vault_pages: 13",
                "qmd_status: not_run_unconfigured",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (artifacts / "graph-prepass.json").write_text(
        json.dumps(
            {
                "answer_type": "direct",
                "candidates": [
                    {"page": "concepts/page-one.md"},
                    {"page": "concepts/page-two.md"},
                    {"page": "concepts/page-three.md"},
                ],
                "should_read": ["concepts/page-one.md"],
                "path": [],
                "index_only": False,
                "stats": {"indexed_pages": 13, "searchable_pages": 13},
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "candidate-evidence.json").write_text(
        json.dumps(
            {
                "candidates": [{"page": "concepts/page-one.md"}],
                "candidate_count": 1,
                "candidate_limit": 2 if profile == "fast" else 10,
                "retrieval_path": "ladder",
                "qmd": {"status": "not_run_unconfigured", "commands": []},
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "retrieval-trace.json").write_text(
        json.dumps(
            {
                "retrieval_path": "ladder",
                "escalated": False,
                "bodies_read": [{"page": "concepts/page-one.md", "lines": "3-25"}],
                "commands": [],
                "raw_sources_consulted": [],
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "query-answer.md").write_text(
        "Based on the wiki\n\n"
        "The answer cites [[page-one]] L3–L7.\n\n"
        "Pages consulted\n\n"
        "- [[page-one]] — lifecycle: draft, updated 2026-12-24.\n\n"
        "Gaps\n\n- none.\n\n"
        "Source code: not applicable\n",
        encoding="utf-8",
    )
    (artifacts / "answer-validation.md").write_text(
        "- [[page-one]] L3–L7 — claim supported.\n", encoding="utf-8"
    )
    if include_plan:
        (artifacts / "retrieval-plan.md").write_text("- read should_read\n", encoding="utf-8")
    if include_evidence:
        (artifacts / "evidence-pack.md").write_text("[[page-one]] L3–L7\n", encoding="utf-8")
    return vault, artifacts


def test_fast_fixture_is_valid_without_plan_or_evidence(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is True, report["errors"]
    assert report["profile"] == "fast"
    assert report["result_pages"] == 1


def test_strict_fixture_requires_plan_and_evidence(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="strict")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    messages = " ".join(item["message"] for item in report["errors"])
    assert "retrieval-plan.md" in messages
    assert "evidence-pack.md" in messages


def test_strict_fixture_passes_when_full_artifacts_exist(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="strict", include_plan=True, include_evidence=True)
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is True, report["errors"]


def test_invalid_citation_range_is_rejected(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    answer = artifacts / "query-answer.md"
    answer.write_text(answer.read_text(encoding="utf-8").replace("L3–L7", "L3–L900"), encoding="utf-8")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    assert any("outside" in item["message"] for item in report["errors"])


def test_raw_candidate_and_citation_are_rejected(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    prepass = artifacts / "graph-prepass.json"
    data = json.loads(prepass.read_text(encoding="utf-8"))
    data["candidates"][0]["page"] = "_raw/source.md"
    prepass.write_text(json.dumps(data), encoding="utf-8")
    answer = artifacts / "query-answer.md"
    answer.write_text(answer.read_text(encoding="utf-8").replace("[[page-one]]", "[[_raw/source]]"), encoding="utf-8")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    messages = " ".join(item["message"] for item in report["errors"])
    assert "_raw" in messages


def test_fast_body_page_count_dedupes_sections_of_one_page(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    trace = artifacts / "retrieval-trace.json"
    data = json.loads(trace.read_text(encoding="utf-8"))
    data["bodies_read"] = [
        {"page": "concepts/page-one.md", "lines": f"3-{7 + i}", "method": "section"}
        for i in range(6)
    ]
    trace.write_text(json.dumps(data), encoding="utf-8")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is True, report["errors"]


def test_fast_mode_candidate_limit_is_enforced(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    evidence = artifacts / "candidate-evidence.json"
    data = json.loads(evidence.read_text(encoding="utf-8"))
    data["candidate_limit"] = 10
    evidence.write_text(json.dumps(data), encoding="utf-8")
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    assert any("candidate_limit" in item["message"] for item in report["errors"])


def test_direct_index_only_can_use_candidates_without_should_read(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    context = artifacts / "query-context.md"
    context.write_text(
        context.read_text(encoding="utf-8")
        .replace("mode: normal", "mode: index_only")
        .replace("index_only: false", "index_only: true"),
        encoding="utf-8",
    )
    prepass = artifacts / "graph-prepass.json"
    data = json.loads(prepass.read_text(encoding="utf-8"))
    data["should_read"] = []
    data["index_only"] = True
    prepass.write_text(json.dumps(data), encoding="utf-8")
    trace = artifacts / "retrieval-trace.json"
    trace_data = json.loads(trace.read_text(encoding="utf-8"))
    trace_data["bodies_read"] = []
    trace.write_text(json.dumps(trace_data), encoding="utf-8")
    answer = artifacts / "query-answer.md"
    answer.write_text(
        "index-only answer — page bodies not read; facts below are from page summaries\n\n"
        + answer.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is True, report["errors"]


def test_index_only_forbids_body_reads(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    context = artifacts / "query-context.md"
    context.write_text(
        context.read_text(encoding="utf-8").replace("mode: normal", "mode: index_only").replace(
            "index_only: false", "index_only: true"
        ),
        encoding="utf-8",
    )
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    assert any("index-only" in item["message"] for item in report["errors"])


def test_expect_logged_checks_query_id_question_and_page_count(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    (vault / "log.md").write_text(
        '- [2026-12-24T00:00:00Z] QUERY query_id="q-0123456789" '
        f'query="example question" result_pages=1 mode=normal retrieval=live escalated=false '
        f'run_id="{artifacts.name}"\n',
        encoding="utf-8",
    )
    report = load_checker().check_artifacts(vault, artifacts, stage="all", expect_logged=True)
    assert report["ok"] is True, report["errors"]
    (vault / "log.md").write_text(
        '- [2026-12-24T00:00:00Z] QUERY query_id="q-0123456789" '
        f'query="different question" result_pages=9 mode=normal retrieval=live escalated=false '
        f'run_id="{artifacts.name}"\n',
        encoding="utf-8",
    )
    report = load_checker().check_artifacts(vault, artifacts, stage="all", expect_logged=True)
    assert report["ok"] is False
    messages = " ".join(item["message"] for item in report["errors"])
    assert "log question" in messages
    assert "log result_pages" in messages


def test_filtered_mode_rejects_blocked_visibility(tmp_path: Path) -> None:
    vault, artifacts = make_case(tmp_path, profile="fast")
    page = vault / "concepts" / "page-one.md"
    page.write_text(
        page.read_text(encoding="utf-8").replace(
            "lifecycle: draft",
            "lifecycle: draft\nvisibility: internal\ntags: [visibility/internal]",
        ),
        encoding="utf-8",
    )
    context = artifacts / "query-context.md"
    context.write_text(
        context.read_text(encoding="utf-8")
        .replace("mode: normal", "mode: filtered")
        .replace("filtered: false", "filtered: true")
        .replace("blocked_tags: []", "blocked_tags: visibility/internal,visibility/pii"),
        encoding="utf-8",
    )
    report = load_checker().check_artifacts(vault, artifacts, stage="all")
    assert report["ok"] is False
    messages = " ".join(item["message"] for item in report["errors"])
    assert "blocked visibility" in messages


def test_workflow_contract_has_fast_default_and_deterministic_check() -> None:
    workflow = (ROOT / "workflows" / "wiki-query.yaml").read_text(encoding="utf-8")
    for marker in (
        "默认 `profile=fast`",
        "--strict",
        "strict 模式",
        "scripts/query_check.py",
        "deterministic_check",
        "query-profile.json",
        "不写 `retrieval-plan.md`",
        "不写 `evidence-pack.md`",
    ):
        assert marker in workflow, marker
    assert CHECKER.is_file()
