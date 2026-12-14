import json
import multiprocessing
from pathlib import Path

import pytest

from graph_wiki.finalize import finalize_documents
from graph_wiki.ingest_documents import plan_ingest_documents
from graph_wiki.log_append import append_event

CTX = multiprocessing.get_context("fork") if hasattr(multiprocessing, "get_context") else None
PAGE = """---
title: {title}
category: concept
tags: [probe]
sources:
  - source_path: /tmp/probe.md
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
    - source_path: /tmp/probe.md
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


def _write_page(vault: Path, name: str, title: str) -> str:
    target = vault / "concepts" / f"{name}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        PAGE.format(title=title, summary=f"{title} summary."), encoding="utf-8"
    )
    return f"concepts/{name}.md"


def _run_finalize(plan_path, document_id, page, start) -> None:
    start.wait(10)
    finalize_documents(Path(plan_path), document_id, pages_created=[page])


def _append_one(log_path, index, start) -> None:
    start.wait(10)
    append_event(
        Path(log_path),
        "INGEST_DOCUMENT",
        {"document_id": f"doc-{index}"},
        idempotency_key="document_id",
        timestamp=f"2026-12-07T00:00:{index:02d}Z",
    )


def test_concurrent_finalize_keeps_both_manifest_entries_and_log_events(
    tmp_path: Path,
) -> None:
    if CTX is None or not hasattr(CTX, "Process"):
        pytest.skip("multiprocessing not available")
    sources = tmp_path / "sources"
    sources.mkdir()
    (sources / "alpha.md").write_text("# Alpha\n\nalpha body\n", encoding="utf-8")
    (sources / "beta.md").write_text("# Beta\n\nbeta body\n", encoding="utf-8")
    vault = tmp_path / "vault"
    vault.mkdir()
    alpha = _write_page(vault, "alpha", "Alpha")
    beta = _write_page(vault, "beta", "Beta")

    plan = plan_ingest_documents(sources, vault)
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan), encoding="utf-8")
    ids = {
        Path(item["source_path"]).name: item["document_id"]
        for item in plan["documents"]
    }

    start = CTX.Event()
    processes = [
        CTX.Process(
            target=_run_finalize,
            args=(str(plan_path), ids[name], page, start),
        )
        for name, page in (("alpha.md", alpha), ("beta.md", beta))
    ]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(15)
        assert process.exitcode == 0

    stored = json.loads((vault / ".manifest.json").read_text(encoding="utf-8"))
    assert set(stored["ingest_documents"]) == set(ids.values())
    log = (vault / "log.md").read_text(encoding="utf-8")
    assert log.count("INGEST_DOCUMENT") == 2
    index = (vault / "index.md").read_text(encoding="utf-8")
    assert "[[alpha]]" in index
    assert "[[beta]]" in index


def test_concurrent_log_appends_lose_no_event(tmp_path: Path) -> None:
    if CTX is None or not hasattr(CTX, "Process"):
        pytest.skip("multiprocessing not available")
    vault = tmp_path / "vault"
    vault.mkdir()
    log_path = vault / "log.md"
    count = 8
    start = CTX.Event()
    processes = [
        CTX.Process(target=_append_one, args=(str(log_path), index, start))
        for index in range(count)
    ]
    for process in processes:
        process.start()
    start.set()
    for process in processes:
        process.join(15)
        assert process.exitcode == 0

    text = log_path.read_text(encoding="utf-8")
    for index in range(count):
        assert f'document_id="doc-{index}"' in text
