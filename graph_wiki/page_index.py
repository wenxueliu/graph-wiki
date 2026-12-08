"""Content-addressed page-identity index for the read-only gates.

``page-check`` has to compare a planned page against every page already in the
vault. Reading and re-parsing each page's frontmatter on every call is what made
the gate quadratic: at 2000 pages a single check took ~1.0 s, and most of that
was path arithmetic plus re-parsing text that had not changed.

This module keeps the parsed identity of each page on disk, keyed by the cheap
stat pair ``(mtime_ns, size)``, and reuses it when the pair still matches. A
changed page is re-parsed; a page that disappeared is dropped. Nothing else
changes: the caller still performs the same comparisons on the same fields.

Design constraints, in priority order:

1. **The index is a cache, never a source of truth.** Any read error, version
   mismatch, malformed entry, or unexpected structure falls back to a full
   scan. A missing or corrupt index costs speed, never correctness.
2. **Staleness is bounded by the stat pair.** ``(mtime_ns, size)`` is the same
   signal ``.manifest.json`` and the chunker already trust for change detection
   in this codebase. An entry whose pair matches is reused verbatim.
3. **A failed write is not a failed command.** If the index cannot be written
   (read-only vault, permissions), the computed identities are still returned
   and the command succeeds.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Iterable

INDEX_VERSION = 1
INDEX_RELATIVE_PATH = Path("_meta") / "index" / "pages.json"

# Identity fields ``page_check`` compares. Kept explicit so a schema change
# invalidates old entries instead of silently comparing a missing field.
_IDENTITY_KEYS = ("title", "aliases", "tags", "summary", "category")


def index_path(vault: Path) -> Path:
    """Return the index location for *vault*."""
    return Path(vault) / INDEX_RELATIVE_PATH


def _empty_index(vault: Path) -> dict[str, Any]:
    return {
        "version": INDEX_VERSION,
        "vault": str(Path(vault).resolve()),
        "pages": {},
    }


def load_index(vault: Path) -> dict[str, Any]:
    """Read the index, or return an empty one when it is absent or unusable.

    Every failure mode is non-fatal by design: a damaged cache must degrade to
    the full-scan path, not break the command that needed it.
    """
    path = index_path(vault)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return _empty_index(vault)
    if not isinstance(raw, dict):
        return _empty_index(vault)
    if raw.get("version") != INDEX_VERSION:
        return _empty_index(vault)
    pages = raw.get("pages")
    if not isinstance(pages, dict):
        return _empty_index(vault)
    # A vault path recorded under a different root means the file was copied
    # between vaults; its relative keys may no longer mean the same thing.
    if raw.get("vault") not in (None, str(Path(vault).resolve())):
        return _empty_index(vault)
    usable: dict[str, dict[str, Any]] = {}
    for relative, entry in pages.items():
        if not isinstance(relative, str) or not isinstance(entry, dict):
            continue
        mtime_ns = entry.get("mtime_ns")
        size = entry.get("size")
        identity = entry.get("identity")
        if not isinstance(mtime_ns, int) or not isinstance(size, int):
            continue
        if not isinstance(identity, dict):
            continue
        if any(key not in identity for key in _IDENTITY_KEYS):
            continue
        usable[relative] = entry
    return {
        "version": INDEX_VERSION,
        "vault": str(Path(vault).resolve()),
        "pages": usable,
    }


def write_index(vault: Path, index: dict[str, Any]) -> bool:
    """Atomically persist *index*. Returns False when it could not be written.

    A vault that is read-only, or whose ``_meta`` is missing, must still allow
    every read-only gate to run. The caller ignores the result on purpose.
    """
    path = index_path(vault)
    payload = {
        "version": INDEX_VERSION,
        "vault": str(Path(vault).resolve()),
        "pages": index.get("pages", {}),
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Serialise once, then write in a single call: json.dump() into a text
        # handle emits per-token writes and measured ~4x slower than this on a
        # 2000-page index.
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n"
        fd, temporary = tempfile.mkstemp(
            prefix=f".{path.name}-", suffix=".tmp", dir=path.parent
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
            os.replace(temporary, path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except OSError:
        return False
    return True


def iter_identities(vault: Path, pack: Any, *, refresh: bool = False) -> list[dict[str, Any]]:
    """Return every content page's identity, refreshing the on-disk cache.

    The parse callable is imported lazily from ``page_check`` to keep the
    dependency one-way: ``page_check`` owns the page schema, this module owns
    the cache. A vault that cannot be written still returns identities.

    The index is rewritten only when its contents actually changed. A warm read
    with no edits must not pay to re-serialise and re-replace the whole file.
    """
    from graph_wiki.page_check import page_identity

    previous = {} if refresh else load_index(vault)["pages"]
    identities, index = resolve_identities(
        vault,
        roots=pack.content_roots,
        skip_dirs=pack.skip_dirs,
        parse=lambda text, stem: page_identity(text, fallback_title=stem),
        refresh=refresh,
        cached_pages=previous,
    )
    if index["pages"] != previous:
        write_index(vault, index)
    return identities


def iter_page_files(vault: Path, roots: Iterable[str], skip_dirs: Iterable[str]) -> Iterable[str]:
    """Yield vault-relative POSIX paths of Markdown pages under *roots*.

    ``os.walk`` + string slicing rather than ``Path.rglob`` + ``Path.relative_to``
    or ``os.path.relpath``: on 2000 pages the pathlib spelling measured ~152 ms
    and ``relpath`` ~10.5 ms, against ~1.3 ms for slicing the known base prefix
    off each directory path. All three produce the same strings.
    """
    base = str(vault)
    prefix_len = len(base.rstrip(os.sep)) + 1
    skipped = set(skip_dirs)
    for root_name in roots:
        root = os.path.join(base, root_name)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in skipped]
            relative_dir = dirpath[prefix_len:].replace(os.sep, "/")
            for filename in filenames:
                if not filename.endswith(".md"):
                    continue
                yield f"{relative_dir}/{filename}" if relative_dir else filename


def resolve_identities(
    vault: Path,
    *,
    roots: Iterable[str],
    skip_dirs: Iterable[str],
    parse: Callable[[str, str], dict[str, Any]],
    refresh: bool = False,
    cached_pages: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return every page's identity, reusing cached entries where still valid.

    ``parse(text, fallback_title)`` performs the actual frontmatter read and is
    supplied by the caller, so this module never owns the page schema.

    ``cached_pages`` lets a caller that already loaded the index avoid a second
    parse of the same file.

    Returns ``(identities, index)``. Each identity carries its vault-relative
    ``path`` exactly as the uncached scan did.
    """
    if cached_pages is None:
        cached_pages = {} if refresh else load_index(vault)["pages"]

    identities: list[dict[str, Any]] = []
    next_pages: dict[str, Any] = {}
    base = str(vault)
    # ``iter_page_files`` yields POSIX-style relative paths, so the stem is a
    # plain string operation. Building a Path per page to ask for it measured
    # ~15% of the warm path on a 2000-page vault.
    cached_lookup = cached_pages.get

    for relative in iter_page_files(vault, roots, skip_dirs):
        full = os.path.join(base, relative)
        try:
            stat = os.stat(full)
        except OSError:
            # Vanished between listing and stat: the uncached scan would not
            # have seen it either, so skipping preserves behaviour.
            continue
        mtime_ns, size = stat.st_mtime_ns, stat.st_size

        entry = cached_lookup(relative)
        if (
            entry is not None
            and entry.get("mtime_ns") == mtime_ns
            and entry.get("size") == size
            and isinstance(entry.get("identity"), dict)
        ):
            identity = dict(entry["identity"])
        else:
            try:
                with open(full, "r", encoding="utf-8", errors="replace") as handle:
                    text = handle.read()
            except OSError:
                continue
            stem = relative.rsplit("/", 1)[-1]
            if stem.endswith(".md"):
                stem = stem[:-3]
            identity = parse(text, stem)

        identity["path"] = relative
        identities.append(identity)
        next_pages[relative] = {
            "mtime_ns": mtime_ns,
            "size": size,
            "identity": {key: identity.get(key) for key in _IDENTITY_KEYS},
        }

    return identities, {"version": INDEX_VERSION, "pages": next_pages}
