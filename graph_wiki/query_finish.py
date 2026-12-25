"""Commit one answered ``wiki-query`` invocation.

``query-finish`` is the single write boundary for the final phase: it verifies
the artifacts, appends the invocation's ``QUERY`` line idempotently by the
invocation's ``run_id`` field, reruns the deterministic check with the log, and
renders ``query-completion.md``. Fast mode also regenerates
``answer-validation.md`` from the answer and cited page frontmatter. The
pre-append checks are fail-closed guards; the workflow still has its own
independent verification step.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from graph_wiki.frontmatter import frontmatter_block, scalar
from graph_wiki.log_append import append_event, iter_log_files
from graph_wiki.query_log import MODES, RETRIEVALS, check_query_log, parse_query_line, query_id as stable_query_id

_BARE_FIELDS = frozenset({"mode", "retrieval"})
_KV_RE = re.compile(r"^\s*(?:[-*]\s*)?([A-Za-z_][A-Za-z0-9_-]*):\s*(.*)$")
_CONTENT_ROOTS = (
    "concepts", "entities", "skills", "references", "synthesis", "journal", "projects"
)
_LINK_RE = re.compile(r"\[\[([^\[\]]+?)\]\]")
_LOCATOR_TAIL_RE = re.compile(
    r"(?:\s*,\s*|\s+)(?:L\s*\d+(?:\s*[-–]\s*L?\s*\d+)?)"
    r"(?:\s*,\s*L?\s*\d+(?:\s*[-–]\s*L?\s*\d+)?)*"
)


class QueryFinishError(ValueError):
    """The finish transaction cannot proceed without human reconciliation."""


def _bundled_check_script() -> Path:
    package = Path(__file__).resolve().parent
    for base in (package / "_data" / "skills", package.parent / ".skills"):
        candidate = base / "wiki-query" / "scripts" / "query_check.py"
        if candidate.is_file():
            return candidate
    raise QueryFinishError(
        "cannot locate wiki-query/scripts/query_check.py; pass --check-script"
    )


def _load_json(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise QueryFinishError(f"missing {label}: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QueryFinishError(f"cannot read {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise QueryFinishError(f"{label} must contain a JSON object")
    return value


def _parse_kv(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        match = _KV_RE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values.setdefault(key, value)
    return values


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _write_json(path: Path, value: Any) -> None:
    _write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _citation_rows(answer: str, index: dict[str, Path]) -> list[str]:
    rows: list[str] = []
    for line_number, line in enumerate(answer.splitlines(), 1):
        matches = list(_LINK_RE.finditer(line))
        if not matches:
            continue
        claim = _LINK_RE.sub(lambda match: match.group(1).split("|", 1)[-1], line).strip()
        claim = claim.replace("|", "\\|")
        if len(claim) > 160:
            claim = claim[:157] + "..."
        for match in matches:
            raw = match.group(1)
            target = raw.split("|", 1)[0].split("#", 1)[0].strip()
            tail = line[match.end():]
            locator = _LOCATOR_TAIL_RE.match(tail)
            citation = f"[[{raw}]]{locator.group(0) if locator else ''}"
            page = index.get(target.casefold())
            trust = "trust: unknown"
            if page is not None:
                front = frontmatter_block(page.read_text(encoding="utf-8"))
                parts = []
                lifecycle = scalar(front, "lifecycle")
                updated = scalar(front, "updated")
                confidence = scalar(front, "base_confidence")
                if lifecycle:
                    parts.append(f"lifecycle: {lifecycle}")
                if updated:
                    parts.append(f"updated: {updated}")
                if confidence:
                    parts.append(f"base_confidence: {confidence}")
                trust = "; ".join(parts) or trust
            rows.append(f"| {line_number} | {claim} | {citation} | {trust} |")
    return rows


def _page_index(vault: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for root in _CONTENT_ROOTS:
        directory = vault / root
        if not directory.is_dir():
            continue
        for path in sorted(directory.rglob("*.md")):
            if not path.is_file():
                continue
            relative = path.relative_to(vault).with_suffix("").as_posix()
            front = frontmatter_block(path.read_text(encoding="utf-8"))
            title = scalar(front, "title").strip()
            for candidate in (path.stem, relative, title):
                key = candidate.strip().casefold()
                if key:
                    index.setdefault(key, path)
    return index


def _write_fast_validation(vault: Path, artifacts: Path, profile: dict[str, Any]) -> None:
    """Regenerate the compact fast answer-validation table from query-answer.md."""
    answer_path = artifacts / "query-answer.md"
    if not answer_path.is_file():
        return
    answer = answer_path.read_text(encoding="utf-8")
    rows = _citation_rows(answer, _page_index(vault))
    outside = "outside-wiki knowledge (not evidence)" in answer.casefold()
    lines = [
        "# Answer validation (fast, auto-generated by query-finish)",
        "",
        f"query_id: {profile.get('query_id', '')}",
        "profile: fast",
        f"outside_wiki_claim: {'true' if outside else 'false'}",
        "",
        "Generated from query-answer.md citations and the cited page frontmatter; "
        "fast mode has no independent semantic audit.",
        "",
        "| Answer line | Claim | Citation | Trust |",
        "|---|---|---|---|",
        *rows,
        "",
    ]
    _write_text(artifacts / "answer-validation.md", "\n".join(lines))


def _run_checker(
    script: Path,
    vault: Path,
    artifacts: Path,
    *,
    expect_logged: bool,
) -> tuple[int, dict[str, Any], str]:
    argv = [
        sys.executable,
        str(script),
        "--vault", str(vault),
        "--artifacts", str(artifacts),
        "--stage", "all",
        "--json",
    ]
    if expect_logged:
        argv.append("--expect-logged")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise QueryFinishError(f"cannot run query_check.py: {exc}") from exc
    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise QueryFinishError(
            f"query_check.py returned invalid JSON (exit {proc.returncode}): {exc}; "
            f"stderr: {proc.stderr.strip()[:500]}"
        ) from exc
    if not isinstance(report, dict):
        raise QueryFinishError("query_check.py must return a JSON object")
    return proc.returncode, report, proc.stderr


def _query_entries(
    vault: Path, identifier: str, run_id: str | None = None
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for source in iter_log_files(vault):
        for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
            if " QUERY " not in line:
                continue
            fields = parse_query_line(line)
            if fields is None or fields.get("query_id") != identifier:
                continue
            if run_id is not None and fields.get("run_id", "") != run_id:
                continue
            found.append({
                "file": source.relative_to(vault).as_posix(),
                "line": number,
                "fields": fields,
                "text": line,
            })
    return found


def _log_difference(
    entry: dict[str, str],
    *,
    question: str,
    result_pages: int,
    mode: str,
    retrieval: str,
    escalated: bool,
    pack_id: str | None,
    version: int | None,
    run_id: str,
) -> list[str]:
    differences: list[str] = []
    expected = {
        "query": question,
        "result_pages": str(result_pages),
        "mode": mode,
        "retrieval": retrieval,
        "escalated": "true" if escalated else "false",
        "run_id": run_id,
    }
    if retrieval == "pinned":
        expected["pack_id"] = pack_id or ""
        expected["version"] = "" if version is None else str(version)
    for key, value in expected.items():
        actual = entry.get(key, "")
        if actual != value:
            differences.append(f"{key}: existing {actual!r}, current {value!r}")
    return differences


def _section(text: str, title: str) -> str:
    lines = text.splitlines()
    start = None
    pattern = re.compile(rf"^#*\s*{re.escape(title)}\s*$", re.IGNORECASE)
    for index, line in enumerate(lines):
        if pattern.match(line.strip()):
            start = index + 1
            break
    if start is None:
        return ""
    end = len(lines)
    for index in range(start, len(lines)):
        if re.match(r"^#+\s+", lines[index]) or re.match(
            r"^\s*(Pages consulted|Gaps|Source code:)\s*$", lines[index], re.IGNORECASE
        ):
            end = index
            break
    return "\n".join(lines[start:end]).strip()


def _completion_text(
    *,
    profile: dict[str, Any],
    context: dict[str, str],
    trace: dict[str, Any],
    report: dict[str, Any],
    log_report: dict[str, Any],
    log_result: dict[str, Any],
    entry: dict[str, Any] | None,
    answer: str,
    artifacts: Path,
    pack_id: str | None = None,
    version: int | None = None,
) -> str:
    question = str(profile.get("question", ""))
    result_pages = report.get("result_pages")
    pages = report.get("pages") or []
    mode = context.get("mode", "")
    retrieval = context.get("retrieval_mode", "")
    retrieval_path = trace.get("retrieval_path", "")
    escalated = "true" if trace.get("escalated") else "false"
    log_locator = (
        f"{entry['file']}:{entry['line']}" if entry is not None else "not found"
    )
    pack_status = (
        f"{retrieval} {pack_id} version={version}"
        if retrieval == "pinned"
        else f"{retrieval}; no pack (pack_channel={context.get('pack_channel', '')})"
    )
    stored_line = entry["text"] if entry is not None else str(log_result.get("line", ""))
    gaps = _section(answer, "Gaps") or "See query-answer.md"
    lines = [
        "# Query Completion",
        "",
        f"- query_id: {profile.get('query_id', '')}",
        f"- question: {question}",
        f"- profile: {profile.get('profile', '')}",
        f"- answer: {artifacts / 'query-answer.md'}",
        f"- retrieval_mode: {retrieval}",
        f"- retrieval_path: {retrieval_path}",
        f"- pages_consulted: {result_pages}",
        f"- cited_pages: {', '.join(str(item) for item in pages) or 'none'}",
        f"- mode: {mode}; index_only: {context.get('index_only', '')}; filtered: {context.get('filtered', '')}",
        f"- escalated: {escalated}",
        f"- graph status: graph-prepass present ({context.get('answer_type', '')})",
        f"- qmd status: {context.get('qmd_status', '')}",
        f"- pack status: {pack_status}",
        f"- query-check.json: ok={report.get('ok')}, errors={len(report.get('errors') or [])}, "
        f"warnings={len(report.get('warnings') or [])}, result_pages={result_pages}",
        f"- query-log-check: ok={log_report.get('ok')}, entries={log_report.get('entries')}, "
        f"errors={len(log_report.get('errors') or [])}",
        f"- log locator: {log_locator}",
        f"- log append status: {log_result.get('status', '')}",
        f"- log line: {stored_line}",
        "- read-only audit: artifacts and log.md are the only writes performed by this query; "
        "no page, index, hot, manifest, QMD or pack write was performed",
        "",
        "## Gaps",
        "",
        gaps,
        "",
    ]
    return "\n".join(lines)


def finish_query(
    vault: Path,
    artifacts: Path,
    *,
    check_script: Path | None = None,
    pack_id: str | None = None,
    version: int | None = None,
    mode_override: str | None = None,
    retrieval_override: str | None = None,
    escalated_override: bool | None = None,
) -> dict[str, Any]:
    """Validate, append the invocation's QUERY line, verify it, and write completion."""
    vault = Path(vault).expanduser().resolve()
    artifacts = Path(artifacts).expanduser().resolve()
    if not vault.is_dir():
        raise QueryFinishError(f"vault not found: {vault}")
    if not artifacts.is_dir():
        raise QueryFinishError(f"artifacts directory not found: {artifacts}")
    profile = _load_json(artifacts / "query-profile.json", "query-profile.json")
    question = str(profile.get("question", "")).strip()
    identifier = str(profile.get("query_id", ""))
    run_id = str(profile.get("run_id") or artifacts.name)
    if not question:
        raise QueryFinishError("query-profile.json has no question")
    expected_identifier = stable_query_id(question)
    if identifier != expected_identifier:
        raise QueryFinishError(
            f"query_id {identifier!r} does not match the question (expected {expected_identifier!r})"
        )
    context_path = artifacts / "query-context.md"
    if not context_path.is_file():
        raise QueryFinishError(f"missing query-context.md: {context_path}")
    context = _parse_kv(context_path.read_text(encoding="utf-8"))
    trace = _load_json(artifacts / "retrieval-trace.json", "retrieval-trace.json")
    mode = (mode_override or context.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise QueryFinishError(f"invalid or missing mode in query-context.md: {mode!r}")
    retrieval = (retrieval_override or context.get("retrieval_mode") or "").strip().lower()
    if retrieval not in RETRIEVALS:
        raise QueryFinishError(f"invalid or missing retrieval_mode in query-context.md: {retrieval!r}")
    escalated = (
        bool(escalated_override)
        if escalated_override is not None
        else bool(trace.get("escalated"))
    )
    if retrieval == "pinned":
        pack_id = pack_id or context.get("pack_id")
        if pack_id is None and version is None:
            raise QueryFinishError(
                "pinned retrieval requires --pack-id and --version on query-finish"
            )
        if version is None:
            raw_version = context.get("version", "")
            if not raw_version.isdigit():
                raise QueryFinishError("pinned retrieval requires a numeric --version")
            version = int(raw_version)
        if not pack_id:
            raise QueryFinishError("pinned retrieval requires --pack-id")
    else:
        pack_id = None
        version = None

    if str(profile.get("profile", "")).lower() == "fast":
        _write_fast_validation(vault, artifacts, profile)

    script = Path(check_script).expanduser().resolve() if check_script else _bundled_check_script()
    if not script.is_file():
        raise QueryFinishError(f"check script not found: {script}")

    pre_exit, pre_report, _pre_stderr = _run_checker(script, vault, artifacts, expect_logged=False)
    if not pre_report.get("ok"):
        _write_json(artifacts / "query-check.json", pre_report)
        return {
            "ok": False,
            "status": "check_failed",
            "query_id": identifier,
            "question": question,
            "errors": pre_report.get("errors", []),
            "warnings": pre_report.get("warnings", []),
            "checks": {"artifacts": {"ok": pre_report.get("ok"), "exit_code": pre_exit}},
        }
    if pre_report.get("query_id") != identifier or pre_report.get("question") != question:
        raise QueryFinishError("query_check.py identity does not match query-profile.json")
    result_pages = int(pre_report.get("result_pages") or 0)

    log_pre = check_query_log(vault, verify_ids=True)
    if not log_pre.get("ok"):
        _write_json(artifacts / "query-log-check.json", log_pre)
        return {
            "ok": False,
            "status": "log_check_failed",
            "query_id": identifier,
            "question": question,
            "errors": log_pre.get("errors", []),
            "warnings": log_pre.get("warnings", []),
            "checks": {"log": {"ok": log_pre.get("ok")}},
        }
    existing = _query_entries(vault, identifier, run_id)
    if len(existing) > 1:
        _write_json(artifacts / "query-log-check.json", log_pre)
        raise QueryFinishError(
            f"log already has {len(existing)} QUERY entries for {identifier} "
            f"run {run_id}; repair the duplicate before finishing"
        )
    if existing:
        differences = _log_difference(
            existing[0]["fields"],
            question=question,
            result_pages=result_pages,
            mode=mode,
            retrieval=retrieval,
            escalated=escalated,
            pack_id=pack_id,
            version=version,
            run_id=run_id,
        )
        if differences:
            _write_json(artifacts / "query-log-check.json", log_pre)
            raise QueryFinishError(
                "existing QUERY entry for this deterministic id and run differs from the "
                "current answer context: " + "; ".join(differences) + ". Reconcile the "
                "answer or the log before finishing."
            )

    fields: dict[str, Any] = {
        "query_id": identifier,
        "query": question,
        "result_pages": result_pages,
        "mode": mode,
        "retrieval": retrieval,
        "escalated": escalated,
    }
    if retrieval == "pinned":
        fields["pack_id"] = pack_id
        fields["version"] = version
    fields["run_id"] = run_id
    log_result = append_event(
        vault / "log.md",
        "QUERY",
        fields,
        idempotency_key="run_id",
        bare_fields=_BARE_FIELDS,
    )

    final_exit, final_report, _final_stderr = _run_checker(
        script, vault, artifacts, expect_logged=True
    )
    _write_json(artifacts / "query-check.json", final_report)
    log_report = check_query_log(vault, verify_ids=True)
    _write_json(artifacts / "query-log-check.json", log_report)
    if not final_report.get("ok") or not log_report.get("ok"):
        return {
            "ok": False,
            "status": "final_check_failed",
            "query_id": identifier,
            "question": question,
            "log": log_result,
            "errors": final_report.get("errors", []) + log_report.get("errors", []),
            "warnings": final_report.get("warnings", []) + log_report.get("warnings", []),
            "checks": {
                "artifacts": {"ok": final_report.get("ok"), "exit_code": final_exit},
                "log": {"ok": log_report.get("ok")},
            },
            "artifacts": {
                "query_check": str(artifacts / "query-check.json"),
                "query_log_check": str(artifacts / "query-log-check.json"),
            },
        }

    entries = _query_entries(vault, identifier, run_id)
    entry = entries[0] if entries else None
    answer = (artifacts / "query-answer.md").read_text(encoding="utf-8")
    completion = _completion_text(
        profile=profile,
        context=context,
        trace=trace,
        report=final_report,
        log_report=log_report,
        log_result=log_result,
        entry=entry,
        answer=answer,
        artifacts=artifacts,
        pack_id=pack_id,
        version=version,
    )
    completion_path = artifacts / "query-completion.md"
    _write_text(completion_path, completion)
    return {
        "ok": True,
        "status": "committed",
        "query_id": identifier,
        "question": question,
        "profile": profile.get("profile", ""),
        "result_pages": final_report.get("result_pages"),
        "pages": final_report.get("pages", []),
        "log": {
            "status": log_result.get("status"),
            "line": entry["text"] if entry is not None else log_result.get("line"),
            "locator": f"{entry['file']}:{entry['line']}" if entry is not None else "",
        },
        "checks": {
            "artifacts": {
                "ok": final_report.get("ok"),
                "exit_code": final_exit,
                "errors": final_report.get("errors", []),
                "warnings": final_report.get("warnings", []),
            },
            "log": {
                "ok": log_report.get("ok"),
                "errors": log_report.get("errors", []),
                "warnings": log_report.get("warnings", []),
            },
        },
        "artifacts": {
            "query_check": str(artifacts / "query-check.json"),
            "query_log_check": str(artifacts / "query-log-check.json"),
            "query_completion": str(completion_path),
        },
    }
