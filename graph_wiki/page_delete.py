"""Delete one live knowledge page without losing its history.

``graph-wiki delete`` is the deterministic shell around removing a page from a
Graph Wiki: it archives the page, rebuilds ``index.md``, optionally replaces
the page with a redirect stub, and appends one ``DELETE_PAGE`` event to
``log.md``. Editorial judgement — whether a page should disappear, and where
its inbound links should point — belongs to the ``wiki-delete`` skill; every
write here is mechanical and reversible until ``--hard`` is used.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from graph_wiki import log_append
from graph_wiki.finalize import INDEX_ENTRY_RE, render_index
from graph_wiki.frontmatter import scalar as frontmatter_scalar
from graph_wiki.locks import vault_lock
from graph_wiki.knowledge_pack import (
    KnowledgePack,
    active_knowledge_pack,
    iter_content_pages,
)
from graph_wiki.relationships import (
    body_wikilink_targets,
    split_frontmatter,
    strip_code_content,
)

ARCHIVE_ROOT = "_archives"
ARCHIVE_SUFFIX = "delete"
REDIRECT_KEY = "redirects_to"
_MD_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+?\.md)(?:#[^)]*)?\)")


class DeleteError(ValueError):
    """A page delete was rejected before touching the vault."""


@dataclass(frozen=True)
class Target:
    """One resolved, validated live page."""

    vault: Path
    relative: str
    path: Path
    node_id: str
    slug: str
    title: str
    text: str
    pack: KnowledgePack


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")


def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _relative(vault: Path, path: Path) -> str:
    return path.relative_to(vault).as_posix()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        with open(fd, "w", encoding="utf-8") as stream:  # type: ignore[arg-type]
            stream.write(text)
            stream.flush()
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_page(page: str) -> str:
    """Return the vault-relative ``.md`` path for a page argument.

    Accepts ``concepts/foo``, ``concepts/foo.md``, and ``[[concepts/foo]]`` /
    ``[[concepts/foo|label]]`` forms. Rejects absolute paths and any ``..``
    traversal; containment is re-checked after resolution.
    """
    raw = page.strip()
    if raw.startswith("[[") and raw.endswith("]]"):
        raw = raw[2:-2]
    raw = raw.split("|", 1)[0].split("#", 1)[0].strip()
    if not raw:
        raise DeleteError("page is empty")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise DeleteError("page must be a vault-relative path, not an absolute path")
    parts = [part for part in candidate.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise DeleteError("page must stay inside the vault")
    relative = "/".join(parts)
    if not relative.lower().endswith(".md"):
        relative += ".md"
    return relative


def _is_redirect_stub(vault: Path, path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    front, _ = split_frontmatter(text)
    return bool(frontmatter_scalar(front, REDIRECT_KEY))


def resolve_target(vault: Path, page: str) -> Target:
    """Resolve and validate one deletable live page.

    Refuses system files, system areas, pages outside the active Pack's
    content roots, symlinks, absolute paths, and ``..`` traversal.
    """
    vault = Path(vault).resolve()
    if not vault.is_dir():
        raise DeleteError(f"vault not found: {vault}")
    relative = normalize_page(page)
    path = vault / relative
    if path.is_symlink():
        raise DeleteError(f"refusing to delete a symlinked page: {relative}")
    resolved = path.resolve()
    if resolved == vault or vault not in resolved.parents:
        raise DeleteError(f"page escapes the vault: {relative}")
    if not path.is_file():
        raise DeleteError(f"page not found: {relative}")

    pack = active_knowledge_pack(vault, allow_uninitialized=True)
    if relative in pack.system_paths:
        raise DeleteError(f"refusing to delete a system file: {relative}")
    top = relative.split("/", 1)[0]
    if top in pack.system_dirs or top in pack.skip_dirs:
        raise DeleteError(f"refusing to delete inside a system area: {relative}")
    if top not in pack.content_roots:
        raise DeleteError(
            f"refusing to delete {relative}: it is not inside a live content root "
            f"({', '.join(pack.content_roots)})"
        )

    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise DeleteError(f"page is not valid UTF-8: {relative}") from exc
    front, _ = split_frontmatter(text)
    title = frontmatter_scalar(front, "title") or Path(relative).stem
    return Target(
        vault=vault,
        relative=relative,
        path=path,
        node_id=relative[: -len(".md")],
        slug=Path(relative).stem,
        title=title,
        text=text,
        pack=pack,
    )


def _markdown_target_matches(raw: str, source: Path, target: Target) -> bool:
    raw = raw.split("#", 1)[0].strip()
    if not raw.endswith(".md"):
        return False
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate.resolve() == target.path
    return (source.parent / candidate).resolve() == target.path


def find_inbound_links(target: Target) -> list[dict[str, str]]:
    """Return pages whose body links to ``target``, outside code blocks.

    Wikilinks are matched by slug (the graph's identity rule); Markdown links
    are matched by resolving them relative to the linking page.
    """
    inbound: list[dict[str, str]] = []
    for path in iter_content_pages(target.vault):
        if path == target.path:
            continue
        relative = _relative(target.vault, path)
        if relative in target.pack.system_paths:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        _, body = split_frontmatter(text)
        body = strip_code_content(body)
        kind = ""
        if target.slug in body_wikilink_targets(body):
            kind = "wikilink"
        elif any(_markdown_target_matches(raw, path, target) for raw in _MD_LINK_RE.findall(body)):
            kind = "markdown"
        if kind:
            inbound.append({"page": _relative(target.vault, path), "kind": kind})
    return sorted(inbound, key=lambda item: item["page"])


def _archive_root(vault: Path) -> Path:
    base = vault / ARCHIVE_ROOT / f"{_utc_stamp()}-{ARCHIVE_SUFFIX}"
    candidate = base
    counter = 2
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{counter}")
        counter += 1
    return candidate


def _reset_value(front: str, key: str, value: str) -> str:
    lines = front.splitlines()
    pattern = re.compile(rf"^{re.escape(key)}\s*:")
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{key}: {value}"
            return "\n".join(lines)
    lines.append(f"{key}: {value}")
    return "\n".join(lines)


def _redirect_text(target: Target, redirect_node: str, day: str) -> str:
    front, _ = split_frontmatter(target.text)
    front = front.strip("\n")
    if not front:
        front = "\n".join(
            [
                f"title: {json.dumps(target.title)}",
                "tags: []",
                f'{REDIRECT_KEY}: "[[{redirect_node}]]"',
                "lifecycle: archived",
                f"updated: {day}",
            ]
        )
    else:
        front = _reset_value(front, REDIRECT_KEY, f'"[[{redirect_node}]]"')
        front = _reset_value(front, "lifecycle", "archived")
        front = _reset_value(front, "updated", day)
    body = (
        f"This page was deleted on {day}. It redirects to [[{redirect_node}]].\n"
    )
    return f"---\n{front}\n---\n\n{body}"


def _vault_link_format(vault: Path) -> str:
    """Read the frozen link format from the vault's context snapshot."""
    snapshot = vault / "_meta" / "context" / "wiki-context.json"
    try:
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "wikilink"
    value = payload.get("link_format")
    return value if value in {"wikilink", "markdown"} else "wikilink"


def _index_entry(index_text: str, slug: str) -> str | None:
    for line in index_text.splitlines():
        match = INDEX_ENTRY_RE.match(line)
        if match and match.group(1) == slug:
            return line
    return None


def _render_index(
    vault: Path,
    *,
    exclude: set[str],
    link_format: str,
) -> tuple[str, str]:
    """Return ``(previous_index_text, rebuilt_index_text)`` without writing."""
    index_path = vault / "index.md"
    try:
        previous = index_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        previous = ""
    rebuilt = render_index(
        vault,
        previous=previous,
        link_format=link_format,
        exclude=exclude,
    )
    return previous, rebuilt


def _write_archive(
    target: Target,
    root: Path,
    *,
    mode: str,
    reason: str,
) -> dict[str, Any]:
    page_destination = root / "pages" / target.relative
    page_destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(target.path, page_destination)
    except OSError:
        shutil.rmtree(root, ignore_errors=True)
        raise
    digest = _sha256(page_destination)
    meta = {
        "version": 1,
        "deleted_at": log_append.now_stamp(),
        "mode": mode,
        "reason": reason,
        "vault": str(target.vault),
        "page": target.relative,
        "node_id": target.node_id,
        "title": target.title,
        "sha256": f"sha256:{digest}",
        "size_bytes": page_destination.stat().st_size,
        "restore": {
            "copy_to": target.relative,
            "from": _relative(target.vault, page_destination),
            "note": "copy the archived page back, then rebuild index.md with the next ingest or maintenance pass",
        },
    }
    meta_path = root / "delete-meta.json"
    _atomic_write(meta_path, json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return {
        "dir": _relative(target.vault, root),
        "path": _relative(target.vault, page_destination),
        "meta": _relative(target.vault, meta_path),
        "sha256": f"sha256:{digest}",
    }


def _restore(
    target: Target,
    original: str,
    original_index: str | None,
) -> list[str]:
    """Best-effort rollback of a failed delete; returns any restore errors."""
    errors: list[str] = []
    try:
        _atomic_write(target.path, original)
    except OSError as exc:
        errors.append(f"cannot restore page {target.relative}: {exc}")
    index_path = target.vault / "index.md"
    try:
        if original_index is None:
            index_path.unlink(missing_ok=True)
        else:
            _atomic_write(index_path, original_index)
    except OSError as exc:
        errors.append(f"cannot restore index.md: {exc}")
    return errors


def delete_page(
    vault: Path,
    page: str,
    *,
    hard: bool = False,
    redirect_to: str | None = None,
    reason: str = "manual delete",
    apply: bool = False,
    link_format: str | None = None,
) -> dict[str, Any]:
    """Plan or apply the deletion of one live page.

    ``apply=False`` (the default) returns the exact plan without writing.
    ``hard=True`` permanently unlinks instead of archiving, and cannot be
    combined with ``redirect_to``.
    """
    if hard and redirect_to:
        raise DeleteError("--hard cannot be combined with --redirect-to")
    target = resolve_target(vault, page)
    if link_format not in {"wikilink", "markdown"}:
        link_format = _vault_link_format(target.vault)
    mode = "hard" if hard else ("redirect" if redirect_to else "archive")

    redirect_node: str | None = None
    if redirect_to:
        redirect_target = resolve_target(target.vault, redirect_to)
        if redirect_target.path == target.path:
            raise DeleteError("redirect target must differ from the deleted page")
        if _is_redirect_stub(target.vault, redirect_target.path):
            raise DeleteError(
                f"redirect target is itself a redirect stub: {redirect_target.relative}"
            )
        redirect_node = redirect_target.node_id

    inbound = find_inbound_links(target)
    archive_root = _archive_root(target.vault) if mode != "hard" else None
    previous_index, rebuilt_index = _render_index(
        target.vault,
        exclude={target.slug},
        link_format=link_format,
    )

    report: dict[str, Any] = {
        "status": "planned",
        "vault": str(target.vault),
        "page": target.relative,
        "node_id": target.node_id,
        "title": target.title,
        "mode": mode,
        "reason": reason,
        "archive": (
            {
                "dir": _relative(target.vault, archive_root),
                "path": _relative(
                    target.vault, archive_root / "pages" / target.relative
                ),
                "meta": _relative(target.vault, archive_root / "delete-meta.json"),
                "sha256": f"sha256:{_sha256(target.path)}",
            }
            if archive_root is not None
            else None
        ),
        "redirect_to": redirect_node,
        "inbound_links": inbound,
        "index": {
            "path": "index.md",
            "entry": _index_entry(previous_index, target.slug),
            "changed": rebuilt_index != previous_index,
        },
        "log": {
            "path": "log.md",
            "line": log_append.render_event(
                "DELETE_PAGE",
                {
                    "page": target.relative,
                    "node": target.node_id,
                    "mode": mode,
                    "archive": (
                        _relative(target.vault, archive_root / "pages" / target.relative)
                        if archive_root is not None
                        else None
                    ),
                    "reason": reason,
                },
            ),
        },
    }
    if not apply:
        report["dry_run"] = True
        return report

    original = target.text
    archive: dict[str, Any] | None = None
    with vault_lock(target.vault, purpose=f"delete {target.relative}"):
        # Rebuild the index while holding the writer lock: the pre-lock snapshot
        # may predate another finalize, and writing it back would drop entries.
        previous_index, rebuilt_index = _render_index(
            target.vault,
            exclude={target.slug},
            link_format=link_format,
        )
        report["index"] = {
            "path": "index.md",
            "entry": _index_entry(previous_index, target.slug),
            "changed": rebuilt_index != previous_index,
        }
        original_index = previous_index if (target.vault / "index.md").is_file() else None
        try:
            if archive_root is not None:
                archive = _write_archive(target, archive_root, mode=mode, reason=reason)
            if mode == "redirect":
                _atomic_write(target.path, _redirect_text(target, redirect_node or "", _utc_day()))
            else:
                target.path.unlink()
            if rebuilt_index != previous_index:
                _atomic_write(target.vault / "index.md", rebuilt_index)
            log_path = target.vault / "log.md"
            fields = {
                "page": target.relative,
                "node": target.node_id,
                "mode": mode,
                "archive": archive["path"] if archive else None,
                "reason": reason,
            }
            log_result = log_append.append_event(
                log_path, "DELETE_PAGE", fields, lock_held=True
            )
        except (OSError, log_append.LogError) as exc:
            restore_errors = _restore(target, original, original_index)
            report.update(
                status="failed",
                error=str(exc),
                restore_errors=restore_errors,
            )
            if archive is not None:
                report["archive"] = archive
            return report

    report.update(
        status="ok",
        dry_run=False,
        archive=archive,
        index={
            "path": "index.md",
            "entry": _index_entry(previous_index, target.slug),
            "changed": rebuilt_index != previous_index,
        },
        log={
            "path": "log.md",
            "line": log_result["line"],
            "status": log_result["status"],
        },
    )
    return report
