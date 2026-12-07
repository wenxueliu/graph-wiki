import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from graph_wiki.event_fields import parse_pair, parse_pairs
from graph_wiki.log_append import (
    LogError,
    append_event,
    escape_value,
    parse_fields,
    render_event,
)


def test_numbers_and_booleans_render_bare_strings_quote():
    line = render_event(
        "CROSS_LINK",
        {"run_id": "abc", "edges_added": 12, "dry_run": False},
        timestamp="2026-12-07T00:00:00Z",
    )
    assert line == '- [2026-12-07T00:00:00Z] CROSS_LINK run_id="abc" edges_added=12 dry_run=false'


def test_bare_fields_stay_unquoted_for_existing_consumers():
    line = render_event(
        "QUERY",
        {
            "query_id": "q-1",
            "query": "why",
            "result_pages": 2,
            "mode": "normal",
            "retrieval": "live",
            "escalated": False,
        },
        timestamp="2026-12-07T00:00:00Z",
        bare_fields=frozenset({"mode", "retrieval"}),
    )
    assert " mode=normal " in line
    assert " retrieval=live " in line
    assert 'mode="normal"' not in line


def test_escaping_round_trips_quotes_and_newlines():
    payload = 'say "hi"\nthen\\stop'
    line = render_event("QUERY", {"query": payload}, timestamp="2026-12-07T00:00:00Z")
    assert "\n" not in line
    assert parse_fields(line)["query"] == payload


def test_escape_leaves_no_double_escaping():
    assert escape_value('a"b\\c') == 'a\\"b\\\\c'
    assert escape_value("x\ny") == "x\\ny"


def test_invalid_event_and_field_names_are_rejected():
    with pytest.raises(LogError):
        render_event("cross link", {})
    with pytest.raises(LogError):
        render_event("CROSS_LINK", {"bad key": "x"})


def test_append_creates_header_when_log_is_absent(tmp_path: Path) -> None:
    log = tmp_path / "log.md"
    result = append_event(log, "INIT", {"vault_path": "/v"}, timestamp="2026-12-07T00:00:00Z")
    assert result["status"] == "appended"
    text = log.read_text(encoding="utf-8")
    assert text.startswith("---\ntitle: Wiki Log\n---")
    assert "# Wiki Log" in text


def test_idempotency_skips_only_the_same_event_and_key(tmp_path: Path) -> None:
    log = tmp_path / "log.md"
    first = append_event(
        log, "CROSS_LINK", {"run_id": "r1", "edges_added": 3}, idempotency_key="run_id"
    )
    assert first["status"] == "appended"

    repeat = append_event(
        log, "CROSS_LINK", {"run_id": "r1", "edges_added": 3}, idempotency_key="run_id"
    )
    assert repeat["status"] == "unchanged"

    other_run = append_event(
        log, "CROSS_LINK", {"run_id": "r2", "edges_added": 3}, idempotency_key="run_id"
    )
    assert other_run["status"] == "appended"

    # A different event reusing the same key value is a genuinely new record.
    other_event = append_event(
        log, "TAG_AUDIT", {"run_id": "r1", "tags_normalized": 2}, idempotency_key="run_id"
    )
    assert other_event["status"] == "appended"
    assert log.read_text(encoding="utf-8").count("run_id=") == 3


def test_key_inside_another_events_text_does_not_suppress_append(tmp_path: Path) -> None:
    log = tmp_path / "log.md"
    append_event(log, "INGEST_DOCUMENT", {"source": 'notes about run_id="r9"'})
    result = append_event(
        log, "CROSS_LINK", {"run_id": "r9", "edges_added": 1}, idempotency_key="run_id"
    )
    assert result["status"] == "appended"


def test_append_preserves_existing_bytes(tmp_path: Path) -> None:
    log = tmp_path / "log.md"
    original = '---\ntitle: Wiki Log\n---\n\n# Wiki Log\n\n- [2020-01-01T00:00:00Z] INIT vault_path="/v"\n'
    log.write_text(original, encoding="utf-8")
    append_event(log, "QUERY", {"query_id": "q-1"}, timestamp="2026-12-07T00:00:00Z")
    text = log.read_text(encoding="utf-8")
    assert text.startswith(original.rstrip("\n") + "\n")


def test_parse_pair_typing() -> None:
    assert parse_pair("n=3") == ("n", 3)
    assert parse_pair("ok=true") == ("ok", True)
    assert parse_pair("s=abc") == ("s", "abc")
    with pytest.raises(LogError):
        parse_pair("novalue")


def test_parse_pairs_rejects_duplicates() -> None:
    with pytest.raises(LogError):
        parse_pairs(["a=1", "a=2"])


ROOT = Path(__file__).resolve().parents[1]


def _cli(*args: str, cwd: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-m", "graph_wiki", *args],
        cwd=cwd, env=env, text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_cli_log_append_is_idempotent(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    args = [
        "log-append", str(vault),
        "--event", "CROSS_LINK",
        "--field", "run_id=r1",
        "--field", "edges_added=5",
        "--idempotency-key", "run_id",
        "--json",
    ]
    first = _cli(*args, cwd=tmp_path)
    second = _cli(*args, cwd=tmp_path)
    assert first["status"] == "appended"
    assert second["status"] == "unchanged"
    assert (vault / "log.md").read_text(encoding="utf-8").count("run_id=") == 1
