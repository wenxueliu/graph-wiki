"""Locked compare-and-swap writes for shared non-page files.

``hot.md``, ``index.md``, the controlled taxonomy, and ``.manifest.json`` are
vault-wide files that maintenance workflows read, edit, and replace. They are
not pages, so ``page-write`` would wrongly apply the page contract, but they
still need the same protection: a read-modify-write without a lock can silently
drop another run's update.

``special-write`` therefore uses the vault write lock (the same lock finalize
holds), verifies the caller's base hash, and replaces the file atomically.
Conflicts are reported exactly like page conflicts: re-read the file and merge
again; never retry the stale content.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from graph_wiki.locks import vault_lock
from graph_wiki.page_write import (
    ABSENT,
    PageConflict,
    PageWriteError,
    _atomic_replace,
    content_hash,
    file_hash,
    normalise_file,
    normalise_hash,
)

_ALLOWED = re.compile(
    r"^(hot\.md|index\.md|_meta/taxonomy[^/]*\.md|\.manifest\.json)$"
)


def _allowed(relative: str) -> bool:
    return bool(_ALLOWED.match(relative))


def write_special(
    vault: str | Path,
    target: str,
    content: str,
    *,
    expect_hash: str,
    timeout: float | None = None,
) -> dict[str, Any]:
    """Replace one allowed shared file only if its base hash matches."""
    root = Path(vault).expanduser().resolve()
    relative = normalise_file(target)
    if not _allowed(relative):
        raise PageWriteError(
            "special-write only accepts hot.md, index.md, "
            "_meta/taxonomy*.md, or .manifest.json"
        )
    if relative == ".manifest.json":
        try:
            value = json.loads(content)
        except ValueError as exc:
            raise PageWriteError(f".manifest.json content is not valid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise PageWriteError(".manifest.json content must be a JSON object")
    expected = normalise_hash(expect_hash)
    with vault_lock(root, purpose=f"special-write {relative}"):
        actual = file_hash(root, relative)
        if actual != expected:
            if actual == content_hash(content):
                return {
                    "status": "unchanged",
                    "vault": str(root),
                    "target": relative,
                    "created": False,
                    "previous_hash": actual,
                    "hash": actual,
                }
            raise PageConflict(relative, expected, actual)
        _atomic_replace(root / relative, content)
        written_hash = file_hash(root, relative)
    return {
        "status": "written",
        "vault": str(root),
        "target": relative,
        "created": actual == ABSENT,
        "previous_hash": actual,
        "hash": written_hash,
    }
