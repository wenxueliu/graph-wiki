"""Deterministic identity and format validation for ``QUERY`` log lines.

``wiki-query`` appends one ``QUERY`` line per answered invocation. That line is
written by an agent, so two properties cannot be left to prose:

* the question id must be a pure function of the question, so a retry reuses the
  same id instead of appending a duplicate; and
* the line must stay parseable, so the audit trail survives hand-written escaping.

A re-ask of the same question is a new invocation, so the line also carries the
invocation's ``run_id`` (the artifacts directory name). Retries reuse the run id;
distinct runs may answer the same question with different evidence and each gets
one line. Both live here, next to no vault state, so the workflow check can verify
them without re-running the producer.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from pathlib import Path

# ``/wiki-query``, ``wiki-query``, ``/wiki_query`` at the start of a question string.
_ROUTING_PREFIX = re.compile(r"^\s*/?wiki[-_]query\b\s*", re.IGNORECASE)
# An inline vault selector (``@work``) only chooses a config; it is not part of the question.
_INLINE_PROFILE = re.compile(r"^@[\w.-]+\s*")

QUERY_LINE = re.compile(
    r'^- \[(?P<timestamp>[^\]]+)\] QUERY '
    r'query_id="(?P<query_id>[^"]+)" '
    r'query="(?P<query>(?:\\.|[^"\\])*)" '
    r"result_pages=(?P<result_pages>\d+) "
    r"mode=(?P<mode>[a-z_]+) "
    r"retrieval=(?P<retrieval>[a-z]+) "
    r"escalated=(?P<escalated>true|false)"
    r'(?: pack_id="(?P<pack_id>[^"]+)" version=(?P<version>\d+))?'
    r'(?: run_id="(?P<run_id>[^"]+)")?'
    r"\s*$"
)

MODES = frozenset({"normal", "index_only", "filtered"})
RETRIEVALS = frozenset({"live", "pinned"})


def normalize_question(question: str) -> str:
    """Return the routing-free, whitespace-collapsed form used to derive the id."""
    text = unicodedata.normalize("NFKC", question or "")
    text = _ROUTING_PREFIX.sub("", text, count=1)
    text = _INLINE_PROFILE.sub("", text, count=1)
    text = " ".join(text.split()).casefold()
    if not text:
        raise ValueError("question is empty after normalization")
    return text


def query_id(question: str) -> str:
    """Stable id for one question: ``q-`` plus 10 hex chars, no run id or timestamp."""
    digest = hashlib.sha256(normalize_question(question).encode("utf-8")).hexdigest()
    return f"q-{digest[:10]}"


def _unescape(value: str) -> str:
    return value.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def parse_query_line(line: str) -> dict[str, str] | None:
    """Parse one log line into fields, or ``None`` when it is not a QUERY line."""
    match = QUERY_LINE.match(line)
    if not match:
        return None
    fields = {key: (value or "") for key, value in match.groupdict().items()}
    fields["query"] = _unescape(fields["query"])
    return fields


def check_query_log(vault: str | Path, *, verify_ids: bool = False) -> dict[str, object]:
    """Validate every ``QUERY`` line in ``<vault>/log.md`` and its archives.

    Format and uniqueness are always checked. ``verify_ids`` additionally recomputes
    each id from its question, which flags lines written with a drifting id scheme.

    Finished months live in ``_meta/log/<YYYY-MM>.md``; they are scanned too so a
    query_id duplicated across a roll is still detected.
    """
    vault = Path(vault)
    path = vault / "log.md"
    errors: list[dict[str, object]] = []
    warnings: list[dict[str, object]] = []
    entries: list[dict[str, object]] = []

    if not path.exists():
        return {
            "ok": False,
            "log": str(path),
            "entries": 0,
            "errors": [{"line": 0, "message": "log.md not found"}],
            "warnings": [],
        }

    from graph_wiki.log_append import iter_log_files

    seen: dict[str, int] = {}
    scanned: list[dict[str, object]] = []
    for source in iter_log_files(vault):
        for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
            if " QUERY " not in line:
                continue
            scanned.append({"file": source.name, "line": number, "text": line})
    for item in scanned:
        source_name = str(item["file"])
        number = int(item["line"])
        line = str(item["text"])
        locator = f"{source_name}:{number}"
        fields = parse_query_line(line)
        if fields is None:
            errors.append({"line": number, "message": f"malformed QUERY line in {locator}"})
            continue
        if fields["mode"] not in MODES:
            errors.append(
                {"line": number, "message": f"unknown mode: {fields['mode']}"}
            )
        if fields["retrieval"] not in RETRIEVALS:
            errors.append(
                {"line": number, "message": f"unknown retrieval: {fields['retrieval']}"}
            )
        query = fields["query"]
        if not query.strip():
            errors.append({"line": number, "message": "empty query text"})
        if verify_ids:
            try:
                expected = query_id(query)
            except ValueError as exc:
                errors.append({"line": number, "message": str(exc)})
            else:
                if expected != fields["query_id"]:
                    errors.append(
                        {
                            "line": number,
                            "message": (
                                f"query_id does not match the question "
                                f"(expected {expected}, found {fields['query_id']})"
                            ),
                        }
                    )
        if fields["retrieval"] == "pinned" and not fields["pack_id"]:
            warnings.append(
                {"line": number, "message": "pinned retrieval without pack_id/version"}
            )
        if fields["retrieval"] == "live" and fields["pack_id"]:
            warnings.append(
                {"line": number, "message": "live retrieval carries pack_id/version"}
            )
        identity = (fields["query_id"], fields.get("run_id", ""))
        first = seen.get(identity)
        if first is not None:
            errors.append(
                {
                    "line": number,
                    "message": (
                        "duplicate QUERY entry for the same query_id and run_id "
                        f"(first seen on {first})"
                    ),
                }
            )
        else:
            seen[identity] = locator
        entries.append(
            {
                "line": number,
                "query_id": fields["query_id"],
                "run_id": fields.get("run_id", ""),
                "result_pages": int(fields["result_pages"]),
                "mode": fields["mode"],
                "retrieval": fields["retrieval"],
                "escalated": fields["escalated"] == "true",
            }
        )

    return {
        "ok": not errors,
        "log": str(path),
        "entries": len(entries),
        "errors": errors,
        "warnings": warnings,
    }
