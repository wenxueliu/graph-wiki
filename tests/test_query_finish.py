"""Tests for the single-command query commit boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from graph_wiki.query_log import query_id


def _page(vault: Path, name: str, title: str) -> None:
    path = vault / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"line {i}" for i in range(1, 25))
    path.write_text(
        "---\n"
        f"title: {title}\n"
        "lifecycle: draft\n"
        "updated: 2026-12-24\n"
        "tags: [test]\n"
        "---\n"
        "# Title\n"
        + body
        + "\n",
        encoding="utf-8",
    )


def _run(tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HOME"] = str(tmp_path / "home")
    return subprocess.run(
        [sys.executable, "-m", "graph_wiki.cli", *args],
        capture_output=True,
        text=True,
        env=env,
    )


def make_case(tmp_path: Path, *, answer: bool = True):
    vault = tmp_path / "vault"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    _page(vault, "concepts/page-one.md", "Page One")
    (vault / "log.md").write_text(
        "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n\n", encoding="utf-8"
    )
    question = "example question"
    identifier = query_id(question)
    (artifacts / "wiki-context.json").write_text(
        json.dumps({"vault_path": str(vault), "retrieval": {"mode": "live"}, "qmd": {"available": False}}),
        encoding="utf-8",
    )
    (artifacts / "query-profile.json").write_text(
        json.dumps(
            {
                "profile": "fast",
                "profile_explicit": False,
                "original_invocation": f"/wiki-query {question}",
                "vault_selector": None,
                "question": question,
                "query_id": identifier,
                "run_id": artifacts.name,
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "query-context.md").write_text(
        "\n".join(
            [
                f"query_id: {identifier}",
                "profile: fast",
                f"question: {question}",
                "query_shape: direct",
                "vault_scale: small",
                "retrieval_mode: live",
                "mode: normal",
                "index_only: false",
                "filtered: false",
                "blocked_tags: []",
                "vault_pages: 3",
                "qmd_status: unavailable",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (artifacts / "graph-prepass.json").write_text(
        json.dumps(
            {
                "answer_type": "direct",
                "candidates": [{"page": "concepts/page-one.md"}],
                "should_read": ["concepts/page-one.md"],
                "path": [],
                "index_only": False,
                "stats": {"indexed_pages": 3},
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "candidate-evidence.json").write_text(
        json.dumps(
            {
                "candidates": [{"page": "concepts/page-one.md"}],
                "candidate_count": 1,
                "candidate_limit": 2,
                "retrieval_path": "whole_read",
                "qmd": {"status": "unavailable"},
            }
        ),
        encoding="utf-8",
    )
    (artifacts / "retrieval-trace.json").write_text(
        json.dumps(
            {
                "retrieval_path": "whole_read",
                "escalated": False,
                "bodies_read": [{"page": "concepts/page-one.md", "lines": "L3-L25"}],
                "commands": [],
                "raw_sources_consulted": [],
            }
        ),
        encoding="utf-8",
    )
    if answer:
        (artifacts / "query-answer.md").write_text(
            "Based on the wiki\n\n"
            "The answer cites [[page-one]] L3-L7.\n\n"
            "## Pages consulted\n\n"
            "- [[page-one]] — lifecycle: draft, updated 2026-12-24.\n\n"
            "## Gaps\n\n- none.\n\n"
            "Source code: not applicable\n",
            encoding="utf-8",
        )
    (artifacts / "answer-validation.md").write_text(
        "- [[page-one]] L3-L7 — claim supported.\n", encoding="utf-8"
    )
    return vault, artifacts, identifier


def test_finish_commits_once_and_is_idempotent(tmp_path: Path) -> None:
    vault, artifacts, identifier = make_case(tmp_path)
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    assert result["status"] == "committed"
    assert result["result_pages"] == 1
    assert result["log"]["status"] == "appended"
    assert result["log"]["locator"].startswith("log.md:")
    assert (artifacts / "query-check.json").is_file()
    assert (artifacts / "query-log-check.json").is_file()
    completion = (artifacts / "query-completion.md").read_text(encoding="utf-8")
    assert "query_id:" in completion
    assert "query-check.json: ok=True" in completion
    assert "query-log-check: ok=True" in completion
    assert "log append status: appended" in completion
    log_text = (vault / "log.md").read_text(encoding="utf-8")
    assert log_text.count('QUERY query_id="' + identifier) == 1

    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 0, proc.stderr
    again = json.loads(proc.stdout)
    assert again["ok"] is True
    assert again["log"]["status"] == "unchanged"
    assert (vault / "log.md").read_text(encoding="utf-8").count('QUERY query_id="' + identifier) == 1


def test_finish_regenerates_fast_answer_validation(tmp_path: Path) -> None:
    vault, artifacts, _identifier = make_case(tmp_path)
    validation = artifacts / "answer-validation.md"
    validation.unlink()
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    text = validation.read_text(encoding="utf-8")
    assert "auto-generated" in text
    assert "[[page-one]]" in text
    assert "lifecycle: draft" in text
    assert "updated: 2026-12-24" in text


def test_finish_refuses_to_append_when_artifact_check_fails(tmp_path: Path) -> None:
    vault, artifacts, _identifier = make_case(tmp_path, answer=False)
    before = (vault / "log.md").read_text(encoding="utf-8")
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 1
    result = json.loads(proc.stdout)
    assert result["ok"] is False
    assert result["status"] == "check_failed"
    assert (vault / "log.md").read_text(encoding="utf-8") == before


def test_finish_reports_existing_log_mismatch_without_duplicating(tmp_path: Path) -> None:
    vault, artifacts, identifier = make_case(tmp_path)
    (vault / "log.md").write_text(
        f'- [2026-12-24T00:00:00Z] QUERY query_id="{identifier}" '
        f'query="example question" result_pages=9 mode=normal retrieval=live escalated=false '
        f'run_id="{artifacts.name}"\n',
        encoding="utf-8",
    )
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 2
    assert "differs" in proc.stderr
    text = (vault / "log.md").read_text(encoding="utf-8")
    assert text.count('QUERY query_id="' + identifier) == 1


def test_finish_appends_new_run_for_same_question(tmp_path: Path) -> None:
    vault, artifacts, identifier = make_case(tmp_path)
    (vault / "log.md").write_text(
        f'- [2026-12-24T00:00:00Z] QUERY query_id="{identifier}" '
        'query="example question" result_pages=9 mode=normal retrieval=live escalated=false '
        'run_id="previous-run"\n',
        encoding="utf-8",
    )
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    assert result["log"]["status"] == "appended"
    text = (vault / "log.md").read_text(encoding="utf-8")
    assert text.count('QUERY query_id="' + identifier) == 2
    assert f'run_id="{artifacts.name}"' in text
    check = _run(tmp_path, "query-log-check", "--vault", str(vault), "--verify-ids")
    assert check.returncode == 0, check.stderr


def test_finish_appends_new_run_after_legacy_line_without_run_id(tmp_path: Path) -> None:
    vault, artifacts, identifier = make_case(tmp_path)
    (vault / "log.md").write_text(
        f'- [2026-12-24T00:00:00Z] QUERY query_id="{identifier}" '
        'query="example question" result_pages=9 mode=normal retrieval=live escalated=false\n',
        encoding="utf-8",
    )
    proc = _run(tmp_path, "query-finish", "--vault", str(vault), "--artifacts", str(artifacts))
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["ok"] is True
    assert result["log"]["status"] == "appended"
    text = (vault / "log.md").read_text(encoding="utf-8")
    assert text.count('QUERY query_id="' + identifier) == 2
    assert f'run_id="{artifacts.name}"' in text
    check = _run(tmp_path, "query-log-check", "--vault", str(vault), "--verify-ids")
    assert check.returncode == 0, check.stderr
