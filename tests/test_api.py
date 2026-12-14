"""HTTP tests for the opt-in /api/v1 deterministic API."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from graph_wiki.api import ApiService, build_api_service
from graph_wiki.page_write import page_hash
from graph_wiki.server import make_server

ROOT = Path(__file__).resolve().parents[1]

PAGE_TEMPLATE = """---
title: {title}
category: concepts
tags: [reliability]
summary: {summary}
base_confidence: 0.8
lifecycle: reviewed
lifecycle_changed: 2026-01-01
tier: supporting
sources: [source-a]
created: 2026-01-01
updated: 2026-01-01
provenance:
  extracted: [source-a]
  inferred: []
  ambiguous: []
---
# {title}

{body}
"""


def _page(title: str, summary: str, body: str) -> str:
    return PAGE_TEMPLATE.format(title=title, summary=summary, body=body)


def _write(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _make_vault(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    _write(
        vault / "concepts/rate-limiting.md",
        _page(
            "Rate Limiting",
            "Bounding request rate protects shared capacity.",
            "Token buckets bound bursts and smooth sustained load.",
        ),
    )
    _write(
        vault / "concepts/retry.md",
        _page(
            "Retry Policy",
            "Retries must be bounded and jittered.",
            "Exponential backoff with jitter avoids retry storms.",
        ),
    )
    return vault


def _serve(vault: Path, *, write: bool = False, token: str = ""):
    api = ApiService(vault, write_enabled=write, token=token)
    instance, _service = make_server(
        vault,
        host="127.0.0.1",
        port=0,
        refresh_interval=0.0,
        api=api,
    )
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{instance.server_address[1]}"
    return base, instance, thread


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    return _make_vault(tmp_path)


@pytest.fixture()
def read_server(vault: Path):
    base, instance, thread = _serve(vault)
    try:
        yield base, vault
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def write_server(vault: Path):
    base, instance, thread = _serve(vault, write=True, token="test-token")
    try:
        yield base, vault
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


def _request(
    method: str,
    url: str,
    payload: dict | None = None,
    *,
    token: str | None = None,
    content_type: str = "application/json",
):
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, method=method)
    if payload is not None:
        request.add_header("Content-Type", content_type)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read()
        return error.code, json.loads(raw.decode("utf-8")) if raw else {}


def _get(url: str, token: str | None = None):
    return _request("GET", url, token=token)


def _post(url: str, payload: dict, token: str | None = None, **kwargs):
    return _request("POST", url, payload, token=token, **kwargs)


# -- read routes ----------------------------------------------------------


def test_api_is_off_unless_requested(vault: Path) -> None:
    instance, _service = make_server(
        vault, host="127.0.0.1", port=0, refresh_interval=0.0
    )
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{instance.server_address[1]}"
    try:
        status, payload = _get(base + "/api/v1/health")
        assert status == 404
        assert payload["error"]["code"] == "not_found"
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


def test_health_reports_read_only(read_server) -> None:
    base, _vault = read_server
    status, payload = _get(base + "/api/v1/health")
    assert status == 200
    assert payload["api"] == 1
    assert payload["status"] == "ok"
    assert payload["read"] is True
    assert payload["write"] is False
    assert payload["auth"] == "none"


def test_graph_and_page_aliases(read_server) -> None:
    base, _vault = read_server
    status, graph = _get(base + "/api/v1/graph")
    assert status == 200
    assert graph["stats"]["pages"] == 2

    status, page = _get(base + "/api/v1/page?id=concepts/rate-limiting")
    assert status == 200
    assert page["id"] == "concepts/rate-limiting"
    assert page["content_trust"] == "untrusted_reference_data"


def test_hash_reports_absent_and_present(read_server) -> None:
    base, _vault = read_server
    status, payload = _get(base + "/api/v1/hash?target=concepts/missing.md")
    assert status == 200
    assert payload == {
        "target": "concepts/missing.md",
        "hash": "absent",
        "exists": False,
    }

    status, payload = _get(base + "/api/v1/hash?target=concepts/rate-limiting.md")
    assert status == 200
    assert payload["exists"] is True
    assert payload["hash"].startswith("sha256:")


def test_hash_requires_a_target(read_server) -> None:
    base, _vault = read_server
    status, payload = _get(base + "/api/v1/hash")
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"


def test_query_and_context_pack(read_server) -> None:
    base, _vault = read_server
    status, payload = _post(base + "/api/v1/query", {"question": "rate limiting"})
    assert status == 200
    assert payload["query"] == "rate limiting"
    assert payload["mode"] == "live"
    assert payload["candidates"]

    status, pack = _post(
        base + "/api/v1/context-pack", {"topic": "rate limiting", "budget": 4_000}
    )
    assert status == 200
    assert pack["budget_tokens"] == 4_000
    assert pack["content_trust"] == "untrusted_reference_data"


def test_lint_returns_a_report(read_server) -> None:
    base, _vault = read_server
    status, report = _get(base + "/api/v1/lint")
    assert status == 200
    assert report["status"] in {"pass", "warn", "fail"}
    assert report["stats"]["pages"] == 2


def test_payload_validation_is_strict(read_server) -> None:
    base, _vault = read_server
    status, payload = _post(base + "/api/v1/query", {"question": "x", "typo": 1})
    assert status == 400
    assert "unknown field" in payload["error"]["message"]

    status, payload = _post(base + "/api/v1/query", {"question": ""})
    assert status == 400

    status, payload = _post(base + "/api/v1/context-pack", {"topic": "x", "budget": 1})
    assert status == 400
    assert "budget" in payload["error"]["message"]


def test_unknown_api_route_is_404(read_server) -> None:
    base, _vault = read_server
    status, payload = _get(base + "/api/v1/nope")
    assert status == 404
    assert payload["error"]["code"] == "not_found"


def test_post_requires_json(read_server) -> None:
    base, _vault = read_server
    status, payload = _post(
        base + "/api/v1/query",
        {"question": "x"},
        content_type="text/plain",
    )
    assert status == 415
    assert payload["error"]["code"] == "unsupported_media_type"


# -- controlled writes ----------------------------------------------------


def test_writes_are_disabled_without_the_flag(read_server) -> None:
    base, _vault = read_server
    status, payload = _post(
        base + "/api/v1/pages/write",
        {"target": "concepts/x.md", "content": "x", "expect_hash": "absent"},
    )
    assert status == 403
    assert "writes are disabled" in payload["error"]["message"]


def test_write_requires_a_bearer_token(write_server) -> None:
    base, _vault = write_server
    body = {"target": "concepts/x.md", "content": "x", "expect_hash": "absent"}
    status, _payload = _post(base + "/api/v1/pages/write", body)
    assert status == 403

    status, _payload = _post(base + "/api/v1/pages/write", body, token="wrong")
    assert status == 403

    status, _payload = _get(base + "/api/v1/health")
    assert status == 200  # reads stay open on loopback


def test_page_write_cas_creates_then_conflicts(write_server) -> None:
    base, vault = write_server
    content = _page(
        "Circuit Breaking",
        "A breaker stops calls to a failing dependency.",
        "Open the breaker after consecutive failures.",
    )
    body = {
        "target": "concepts/circuit-breaking.md",
        "content": content,
        "expect_hash": "absent",
    }
    status, result = _post(base + "/api/v1/pages/write", body, token="test-token")
    assert status == 200
    assert result["status"] == "written"
    assert result["created"] is True
    assert (vault / "concepts/circuit-breaking.md").is_file()
    assert page_hash(vault, "concepts/circuit-breaking.md") == result["hash"]

    stale = dict(body)
    stale["content"] = content.replace("Open the breaker", "Close the breaker")
    status, conflict = _post(base + "/api/v1/pages/write", stale, token="test-token")
    assert status == 409
    assert conflict["error"]["code"] == "conflict"


def test_page_write_runs_the_contract_gate(write_server) -> None:
    base, vault = write_server
    status, payload = _post(
        base + "/api/v1/pages/write",
        {
            "target": "concepts/no-frontmatter.md",
            "content": "# no frontmatter\n",
            "expect_hash": "absent",
        },
        token="test-token",
    )
    assert status == 400
    assert "page-check rejected" in payload["error"]["message"]
    assert not (vault / "concepts/no-frontmatter.md").exists()


def test_delete_plans_then_applies(write_server) -> None:
    base, vault = write_server
    status, plan = _post(
        base + "/api/v1/pages/delete",
        {"page": "concepts/retry.md"},
        token="test-token",
    )
    assert status == 200
    assert plan["status"] == "planned"
    assert (vault / "concepts/retry.md").is_file()

    status, applied = _post(
        base + "/api/v1/pages/delete",
        {"page": "concepts/retry.md", "apply": True, "reason": "test"},
        token="test-token",
    )
    assert status == 200
    assert applied["status"] == "ok"
    assert not (vault / "concepts/retry.md").exists()
    assert (vault / "index.md").is_file()


def test_special_write_is_allowlisted(write_server) -> None:
    base, vault = write_server
    status, payload = _post(
        base + "/api/v1/special/write",
        {"target": "notes.md", "content": "x", "expect_hash": "absent"},
        token="test-token",
    )
    assert status == 400

    status, result = _post(
        base + "/api/v1/special/write",
        {"target": "hot.md", "content": "# Hot\n", "expect_hash": "absent"},
        token="test-token",
    )
    assert status == 200
    assert result["status"] == "written"
    assert (vault / "hot.md").read_text(encoding="utf-8") == "# Hot\n"


def test_build_api_service_rejects_whitespace_tokens(tmp_path: Path) -> None:
    vault = _make_vault(tmp_path)
    with pytest.raises(RuntimeError):
        build_api_service(vault, token="bad token")
