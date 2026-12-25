from __future__ import annotations

from pathlib import Path

import pytest

from graph_wiki.query_log import (
    check_query_log,
    normalize_question,
    parse_query_line,
    query_id,
)


def _line(question: str, *, run_id: str = "run-1", **overrides: str) -> str:
    fields = {
        "query_id": query_id(question),
        "query": question,
        "result_pages": "2",
        "mode": "normal",
        "retrieval": "live",
        "escalated": "false",
        "run_id": run_id,
    }
    fields.update(overrides)
    line = (
        f'- [2026-12-04T00:00:00Z] QUERY query_id="{fields["query_id"]}" '
        f'query="{fields["query"]}" result_pages={fields["result_pages"]} '
        f'mode={fields["mode"]} retrieval={fields["retrieval"]} '
        f"escalated={fields['escalated']}"
    )
    if fields.get("run_id"):
        line += f' run_id="{fields["run_id"]}"'
    return line


def _write_log(vault: Path, *lines: str) -> Path:
    vault.mkdir(parents=True, exist_ok=True)
    log = vault / "log.md"
    body = "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n\n" + "\n".join(lines) + "\n"
    log.write_text(body, encoding="utf-8")
    return log


def test_query_id_is_stable_and_hex_shaped() -> None:
    first = query_id("巴菲特什么时候去世的？")
    second = query_id("巴菲特什么时候去世的？")
    assert first == second
    assert first.startswith("q-")
    assert len(first) == 12
    int(first[2:], 16)


def test_query_id_strips_routing_and_inline_profile() -> None:
    plain = query_id("claude video 的执行流程")
    assert query_id("/wiki-query claude video 的执行流程") == plain
    assert query_id("wiki-query @work claude video 的执行流程") == plain


def test_query_id_normalizes_whitespace_and_case() -> None:
    assert query_id("  Foo   Bar  ") == query_id("foo bar")
    assert normalize_question("　Foo\u00a0Bar　") == "foo bar"


def test_query_id_rejects_empty_question() -> None:
    with pytest.raises(ValueError):
        query_id("/wiki-query  ")


def test_parse_query_line_handles_escaped_quote() -> None:
    line = _line("what is a \\\"cue\\\" frame?")
    fields = parse_query_line(line)
    assert fields is not None
    assert fields["query"] == 'what is a "cue" frame?'
    assert fields["escalated"] == "false"
    assert fields["run_id"] == "run-1"
    assert parse_query_line("- [x] INGEST_DOCUMENT source=foo") is None


def test_check_query_log_accepts_valid_line(tmp_path: Path) -> None:
    _write_log(tmp_path, _line("claude video 的执行流程"))
    report = check_query_log(tmp_path, verify_ids=True)
    assert report["ok"] is True
    assert report["entries"] == 1
    assert report["errors"] == []


def test_check_query_log_flags_duplicates(tmp_path: Path) -> None:
    question = "巴菲特什么时候去世的？"
    _write_log(tmp_path, _line(question), _line(question))
    report = check_query_log(tmp_path)
    assert report["ok"] is False
    assert any("duplicate QUERY entry" in item["message"] for item in report["errors"])


def test_check_query_log_allows_same_question_with_new_run(tmp_path: Path) -> None:
    question = "巴菲特什么时候去世的？"
    _write_log(
        tmp_path,
        _line(question, run_id="run-1"),
        _line(question, run_id="run-2", result_pages="3"),
    )
    report = check_query_log(tmp_path, verify_ids=True)
    assert report["ok"] is True, report["errors"]
    assert report["entries"] == 2


def test_check_query_log_flags_malformed_line(tmp_path: Path) -> None:
    _write_log(
        tmp_path,
        '- [2026-12-04T00:00:00Z] QUERY query_id="q-1234567890" '
        'query="x" result_pages=1 mode=normal retrieval=live',
    )
    report = check_query_log(tmp_path)
    assert report["ok"] is False
    assert any("malformed" in item["message"] for item in report["errors"])


def test_check_query_log_verify_ids_detects_drift(tmp_path: Path) -> None:
    _write_log(tmp_path, _line("a question", query_id="q-0000000000"))
    assert check_query_log(tmp_path)["ok"] is True
    report = check_query_log(tmp_path, verify_ids=True)
    assert report["ok"] is False
    assert any("does not match" in item["message"] for item in report["errors"])


def test_check_query_log_pinned_requires_pack_fields(tmp_path: Path) -> None:
    _write_log(tmp_path, _line("q", retrieval="pinned", mode="normal"))
    report = check_query_log(tmp_path)
    assert report["ok"] is True
    assert report["warnings"]
    assert any("pack_id" in item["message"] for item in report["warnings"])


def test_check_query_log_reports_unknown_enum(tmp_path: Path) -> None:
    _write_log(tmp_path, _line("q", mode="quick"))
    report = check_query_log(tmp_path)
    assert report["ok"] is False
    assert any("unknown mode" in item["message"] for item in report["errors"])


def test_check_query_log_missing_file(tmp_path: Path) -> None:
    report = check_query_log(tmp_path)
    assert report["ok"] is False
    assert report["entries"] == 0


def test_wiki_query_workflow_declares_shape_scale_and_log_contract() -> None:
    """The three design decisions must stay in the workflow, not only in the skill."""
    workflow = (
        Path(__file__).resolve().parents[1] / "workflows" / "wiki-query.yaml"
    ).read_text(encoding="utf-8")
    for marker in (
        "query_shape",
        "premise_false",
        "vault_scale",
        "whole-read",
        "coverage scan",
        "graph-wiki query-id",
        "graph-wiki query-log-check",
        "outside-wiki knowledge (not evidence)",
    ):
        assert marker in workflow, marker
