"""Locked compare-and-swap writes for one live knowledge page.

Parallel ingest workers are only safe when two different pages are being
written. Two workers that resolve to the *same* canonical page must not both
read the old body and then replace it: the second write would silently discard
the first merge. ``page-write`` closes that gap with a small transaction:

1. acquire the per-page lock (disjoint pages never contend);
2. re-read the target and compare its SHA-256 with the hash the worker read;
3. run the existing ``page-check`` contract/duplicate gate;
4. replace the page atomically.

Maintenance commands (cross-linking, tag normalization) edit pages that may
predate the current contract. They pass ``check_contract=False``: the write is
still locked and compare-and-swapped, but the schema gate is skipped so a
legacy page does not become uneditable. Creating a page never skips the gate.

A mismatched hash is a conflict, not a retry: the worker must re-read the new
body and merge again. ``page-hash`` is the read half of that protocol.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from graph_wiki.locks import page_lock, vault_lock
from graph_wiki.page_check import check_page

ABSENT = "absent"

# Maintenance edits may not create pages or touch special/system files.
_MAINTENANCE_FORBIDDEN_ROOTS = frozenset(
    {"_meta", "_raw", "_archives", "_staging", ".obsidian"}
)
_MAINTENANCE_FORBIDDEN_STEMS = frozenset({"index", "log", "hot", "_insights"})


class PageWriteError(ValueError):
    """A page write was rejected before the target changed."""


class PageConflict(PageWriteError):
    """The target changed after the worker read it."""

    def __init__(self, relative: str, expected: str, actual: str) -> None:
        self.relative = relative
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"{relative} changed since it was read "
            f"(expected {expected}, found {actual}); re-read and merge again"
        )


def normalise_target(target: str) -> str:
    """Return a safe vault-relative Markdown path for *target*."""
    raw = target.strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2]
    raw = raw.split("|", 1)[0].split("#", 1)[0].strip()
    candidate = Path(raw)
    if not raw:
        raise PageWriteError("page target is empty")
    if candidate.is_absolute():
        raise PageWriteError("page target must be vault-relative")
    parts = [part for part in candidate.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise PageWriteError("page target must stay inside the vault")
    relative = "/".join(parts)
    if not relative.lower().endswith(".md"):
        raise PageWriteError("page target must end with .md")
    return relative


def normalise_hash(value: str) -> str:
    raw = value.strip()
    if not raw:
        raise PageWriteError("expected hash must not be empty")
    if raw.lower() == ABSENT:
        return ABSENT
    digest = raw.split(":", 1)[1] if ":" in raw else raw
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest.lower()):
        raise PageWriteError("expected hash must be 'absent' or a SHA-256 hex digest")
    return f"sha256:{digest.lower()}"


def content_hash(text: str) -> str:
    """Return the SHA-256 a page/special file would have with *text*."""
    return f"sha256:{hashlib.sha256(text.encode('utf-8')).hexdigest()}"


def normalise_file(target: str) -> str:
    """Return a safe vault-relative path for a special JSON/Markdown file."""
    raw = target.strip()
    candidate = Path(raw)
    if not raw:
        raise PageWriteError("file target is empty")
    if candidate.is_absolute():
        raise PageWriteError("file target must be vault-relative")
    parts = [part for part in candidate.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise PageWriteError("file target must stay inside the vault")
    return "/".join(parts)


def file_hash(vault: str | Path, target: str) -> str:
    """Return ``sha256:<hex>`` for any vault file, or ``absent`` when missing."""
    root = Path(vault).expanduser().resolve()
    relative = normalise_file(target)
    path = root / relative
    if not path.is_file():
        return ABSENT
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return f"sha256:{digest.hexdigest()}"


def page_hash(vault: str | Path, target: str) -> str:
    """Return ``sha256:<hex>`` for a live page, or ``absent`` when it is missing."""
    normalise_target(target)
    return file_hash(vault, target)


def _atomic_replace(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def write_page(
    vault: str | Path,
    target: str,
    content: str,
    *,
    expect_hash: str,
    mode: str | None = None,
    check_contract: bool = True,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Write one page only if it still matches *expect_hash*.

    ``expect_hash`` is required so a lost update is impossible: pass the value
    returned by :func:`page_hash` before the worker read the page, or
    ``"absent"`` when the worker is creating it. ``check_contract=False`` is
    only for maintenance edits of an existing content page.
    """
    root = Path(vault).expanduser().resolve()
    relative = normalise_target(target)
    expected = normalise_hash(expect_hash)
    if not check_contract:
        _require_maintenance_target(relative, expected)
    # Shared vault lock: disjoint page writers still run together, but a
    # finalize/delete/log-append (exclusive) cannot interleave with the page
    # transaction. The per-page lock then serializes writers of the same page.
    with vault_lock(root, shared=True, purpose=f"page-write {relative}"):
        with page_lock(root, relative, timeout=timeout, purpose=f"page-write {relative}"):
            actual = page_hash(root, relative)
            if actual != expected:
                desired = content_hash(content)
                if actual == desired:
                    # A previous attempt wrote this exact body but crashed
                    # before reporting it; the retry is a no-op, not a conflict.
                    return {
                        "status": "unchanged",
                        "vault": str(root),
                        "target": relative,
                        "created": False,
                        "previous_hash": actual,
                        "hash": actual,
                        "page_check": {"status": "skipped"},
                    }
                raise PageConflict(relative, expected, actual)
            if check_contract:
                report = check_page(root, target=relative, content=content, mode=mode)
                if report.get("hard_failures"):
                    raise PageWriteError(
                        "page-check rejected the write: "
                        + ", ".join(str(item) for item in report["hard_failures"])
                    )
            else:
                report = {"status": "skipped", "findings": {}}
            path = root / relative
            _atomic_replace(path, content)
            written_hash = page_hash(root, relative)
    return {
        "status": "written",
        "vault": str(root),
        "target": relative,
        "created": actual == ABSENT,
        "previous_hash": actual,
        "hash": written_hash,
        "page_check": {
            "status": report.get("status"),
            "recommendation": report.get("recommendation"),
            "duplicate_titles": report.get("findings", {}).get("duplicate_titles", []),
            "alias_collisions": report.get("findings", {}).get("alias_collisions", []),
            "similar_pages": report.get("findings", {}).get("similar_pages", []),
        },
    }


def _require_maintenance_target(relative: str, expected: str) -> None:
    """Reject writes where skipping the contract gate would be unsafe."""
    if expected == ABSENT:
        raise PageWriteError(
            "maintenance writes cannot create a page; use the normal contract gate"
        )
    parts = relative.split("/")
    if parts[0] in _MAINTENANCE_FORBIDDEN_ROOTS:
        raise PageWriteError("maintenance writes may not touch system areas")
    if Path(relative).stem.lower() in _MAINTENANCE_FORBIDDEN_STEMS:
        raise PageWriteError("maintenance writes may not touch special files")
