"""Deterministic finalization of one integrated ingest document.

The tail of an ingest used to be hand-edited: an agent rewrote ``index.md``,
appended a ``log.md`` event, bumped ``hot.md``, and only then committed the
manifest. That work is mechanical, so it belongs in code:

1. rebuild ``index.md`` from live pages, preserving the owner's existing entry
   order and leaving unknown sections byte-identical;
2. append exactly one idempotent ``log.md`` event, keyed by document id;
3. refresh only the mechanical parts of ``hot.md`` — the ``updated`` field and
   one Recent Activity bullet. Prose such as Active Threads and Key Takeaways
   is editorial judgement and is never generated here;
4. validate every produced page, then commit the manifest last.

Nothing in this module calls a model. Every write is an atomic replacement.
"""

from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Collection

from graph_wiki.frontmatter import frontmatter_block
from graph_wiki.frontmatter import scalar as frontmatter_scalar
from graph_wiki.ingest_documents import commit_document, load_document
from graph_wiki.log_append import LogError, parse_fields, render_event
from graph_wiki.ingest_pipeline import PipelineContractError
from graph_wiki.locks import vault_lock
from graph_wiki.knowledge_pack import active_knowledge_pack, iter_content_pages
from graph_wiki.validate import validate_text

INDEX_LAST_UPDATED_RE = re.compile(
    r"^\*This index is automatically maintained\. Last updated: .*?\*$", re.MULTILINE
)
HOT_UPDATED_RE = re.compile(r"^updated:.*$", re.MULTILINE)
SECTION_RE = re.compile(r"^## (.+)$", re.MULTILINE)
INDEX_ENTRY_RE = re.compile(r"^- \[\[([^\]]+)\]\]")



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


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _page_meta(vault: Path, *, system_paths: frozenset[str] = frozenset()) -> dict[str, dict[str, str]]:
    """Return ``{vault-relative path: {title, summary, slug, section}}``.

    ``system_paths`` keeps special files such as ``index.md`` and ``log.md``
    out of the inventory when the vault is uninitialized and the Markdown scan
    cannot rely on content roots.
    """
    meta: dict[str, dict[str, str]] = {}
    for path in iter_content_pages(vault):
        relative = path.relative_to(vault).as_posix()
        if relative in system_paths:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.startswith("---"):
            continue
        front = frontmatter_block(text)
        if frontmatter_scalar(front, "redirects_to"):
            # Redirect stubs keep a path resolvable; they are not content nodes.
            continue
        title = frontmatter_scalar(front, "title") or path.stem
        summary = frontmatter_scalar(front, "summary")
        meta[relative] = {
            "title": title,
            "summary": summary,
            "slug": path.stem,
            "section": relative.split("/", 1)[0] if "/" in relative else "",
        }
    return meta


def _section_title(section: str) -> str:
    return section.replace("-", " ").replace("_", " ").title()


def _index_line(entry: dict[str, str], *, link_format: str) -> str:
    if link_format == "markdown":
        label = f"[{entry['title']}]({entry['path']})"
    else:
        label = f"[[{entry['slug']}]]"
    summary = entry.get("summary", "").strip()
    if summary:
        return f"- {label} — {summary}"
    return f"- {label}"


def render_index(
    vault: Path,
    *,
    previous: str,
    link_format: str = "wikilink",
    timestamp: str | None = None,
    exclude: Collection[str] = (),
) -> str:
    """Rebuild ``index.md`` from live pages, preserving prior entries verbatim.

    An entry that already exists keeps its exact line, so owner-curated
    summaries are never regenerated. New pages get a generated line; entries
    whose page is gone are dropped. Section order and any owner-added section
    survive byte-for-byte. ``exclude`` omits live pages by slug, which lets a
    caller rebuild the index as if those pages were already gone.
    """
    pack = active_knowledge_pack(vault, allow_uninitialized=True)
    meta = _page_meta(vault, system_paths=pack.system_paths)
    live_by_slug = {
        entry["slug"]: relative
        for relative, entry in meta.items()
        if entry["slug"] not in exclude
    }

    # Preserve the existing skeleton: everything up to the first "## " heading,
    # then one ordered block per section.
    preamble = ""
    sections: list[tuple[str, list[str]]] = []
    if previous:
        preamble_lines: list[str] = []
        current: list[str] | None = None
        current_title = ""
        for line in previous.splitlines():
            heading = SECTION_RE.match(line)
            if heading:
                if current is not None:
                    sections.append((current_title, current))
                current_title = heading.group(1)
                current = []
                continue
            if current is None:
                preamble_lines.append(line)
            else:
                current.append(line)
        if current is not None:
            sections.append((current_title, current))
        preamble = "\n".join(preamble_lines).rstrip("\n")

    covered: set[str] = set()
    rebuilt: list[tuple[str, list[str]]] = []
    for title, body in sections:
        entries: list[str] = []
        for line in body:
            if not line.strip():
                continue
            match = INDEX_ENTRY_RE.match(line)
            if match:
                slug = match.group(1)
                if slug in live_by_slug:
                    entries.append(line)
                    covered.add(live_by_slug[slug])
                continue
            entries.append(line)
        rebuilt.append((title, entries))

    # Append pages that are live but absent from the previous index.
    order_titles = [title for title, _ in rebuilt]
    known_titles = [title for title in (_section_title(cat) for cat in pack.categories)]
    for relative, entry in sorted(meta.items()):
        if relative in covered or entry["slug"] in exclude:
            continue
        title = _section_title(entry["section"]) if entry["section"] else "Other"
        line = _index_line({**entry, "path": relative}, link_format=link_format)
        if title in order_titles:
            position = order_titles.index(title)
            rebuilt[position][1].append(line)
        else:
            rebuilt.append((title, [line]))
            order_titles.append(title)

    if not rebuilt:
        rebuilt = [(title, []) for title in known_titles]

    stamp = timestamp or _timestamp()
    updated_preamble = INDEX_LAST_UPDATED_RE.sub(
        f"*This index is automatically maintained. Last updated: {stamp}*",
        preamble,
        count=1,
    )
    if updated_preamble == preamble and "automatically maintained" not in preamble:
        updated_preamble = (
            preamble + f"\n\n*This index is automatically maintained. Last updated: {stamp}*"
        )

    chunks = [updated_preamble.rstrip("\n")]
    for title, entries in rebuilt:
        body = "\n".join(entries).strip("\n")
        chunks.append(f"## {title}\n\n{body}" if body else f"## {title}")
    return "\n\n".join(chunks).rstrip("\n") + "\n"


def append_log_event(
    previous: str,
    *,
    document_id: str,
    source_path: str,
    created: list[str],
    updated: list[str],
    timestamp: str | None = None,
) -> tuple[str, bool]:
    """Append one ``INGEST_DOCUMENT`` event unless it is already recorded.

    Delegates rendering and escaping to :mod:`graph_wiki.log_append`, so ingest
    and the standalone ``log-append`` command cannot drift apart. Only the
    already-read text is handled here, which keeps the caller's atomic write in
    charge of the vault.
    """
    if _document_recorded(previous, document_id):
        return previous, False
    line = render_event(
        "INGEST_DOCUMENT",
        {
            "document_id": document_id,
            "source": source_path,
            "created": ",".join(created),
            "updated": ",".join(updated),
        },
        timestamp=timestamp or _timestamp(),
    )
    body = previous.rstrip("\n")
    if not body:
        body = "---\ntitle: Wiki Log\n---\n\n# Wiki Log"
    return f"{body}\n{line}\n", True


def _document_recorded(previous: str, document_id: str) -> bool:
    """True when an INGEST_DOCUMENT line already names this document."""
    for line in previous.splitlines():
        if "INGEST_DOCUMENT" not in line:
            continue
        try:
            if parse_fields(line).get("document_id") == document_id:
                return True
        except LogError:
            continue
    return False


def refresh_hot(
    previous: str,
    *,
    timestamp: str | None = None,
) -> tuple[str, bool]:
    """Bump only the ``updated`` field of ``hot.md``.

    Ingest deliberately does not append a Recent Activity bullet. That section
    duplicated what ``log.md`` already records, was never read back by anything,
    and grew without bound: measured at ~200 bytes per event, a busy vault would
    carry megabytes of prose that only a human ever sees. ``daily-update``
    rebuilds Recent Activity from ``log.md`` on its own schedule, which is the
    right owner for a bounded, curated window.

    Editorial sections (Active Threads, Key Takeaways, Flagged Contradictions)
    are always left exactly as they are.
    """
    stamp = timestamp or _timestamp()
    if not previous:
        return (
            "---\ntitle: Hot Cache\nupdated: " + stamp + "\n---\n\n# Hot Cache\n\n"
            "*A ~500-word semantic snapshot of recent activity.*\n\n"
            "## Recent Activity\n\n*Rebuilt by daily-update from log.md.*\n\n"
            "## Active Threads\n\n*None yet.*\n\n"
            "## Key Takeaways\n\n*None yet.*\n\n"
            "## Flagged Contradictions\n\n*None yet.*\n",
            True,
        )
    if not HOT_UPDATED_RE.search(previous):
        body = previous.rstrip("\n")
        return f"{body}\n\nupdated: {stamp}\n", True
    updated = HOT_UPDATED_RE.sub(f"updated: {stamp}", previous, count=1)
    return updated, updated != previous


def finalize_documents(
    plan_path: Path,
    document_id: str,
    *,
    pages_created: list[str] | None = None,
    pages_updated: list[str] | None = None,
    run_lint: bool = False,
    timestamp: str | None = None,
    lock_held: bool = False,
) -> dict[str, Any]:
    """Finalize one integrated ingest document and commit it last.

    The whole special-file transaction (validate pages, rebuild index, append
    log, refresh hot, commit manifest) runs under the vault write lock. That is
    what makes two concurrent finalizes loss-free: the second one re-reads the
    first one's index/log/manifest instead of overwriting its snapshot.
    ``lock_held`` is for an enclosing transaction that already owns the lock.
    """
    plan, document = load_document(plan_path, document_id)
    vault = Path(plan["vault_path"]).expanduser().resolve()
    if lock_held:
        return _finalize_documents(
            plan_path, document_id, document, vault,
            pages_created=pages_created,
            pages_updated=pages_updated,
            run_lint=run_lint,
            timestamp=timestamp,
        )
    with vault_lock(vault, purpose=f"finalize {document_id}"):
        return _finalize_documents(
            plan_path, document_id, document, vault,
            pages_created=pages_created,
            pages_updated=pages_updated,
            run_lint=run_lint,
            timestamp=timestamp,
        )


def _finalize_documents(
    plan_path: Path,
    document_id: str,
    document: dict[str, Any],
    vault: Path,
    *,
    pages_created: list[str] | None = None,
    pages_updated: list[str] | None = None,
    run_lint: bool = False,
    timestamp: str | None = None,
) -> dict[str, Any]:
    created = list(dict.fromkeys(pages_created or []))
    updated = list(dict.fromkeys(pages_updated or []))
    pages = list(dict.fromkeys(created + updated))

    contract_failures: list[dict[str, str]] = []
    for relative in pages:
        target = (vault / relative).resolve()
        try:
            target.relative_to(vault)
        except ValueError as exc:
            raise PipelineContractError(f"page escapes the vault: {relative}") from exc
        if not target.is_file():
            raise PipelineContractError(f"page does not exist: {relative}")
        report = validate_text(target.read_text(encoding="utf-8"), path=relative)
        if not report.get("ok", False):
            contract_failures.append({
                "page": relative,
                "missing": ",".join(report.get("missing", [])),
                "error": str(report.get("error", "")),
            })
    if contract_failures:
        raise PipelineContractError(
            "pages failed contract validation: "
            + json.dumps(contract_failures, ensure_ascii=False)
        )

    context = _context_link_format(vault)
    stamp = timestamp or _timestamp()

    index_path = vault / "index.md"
    new_index = render_index(
        vault, previous=_read(index_path), link_format=context, timestamp=stamp
    )
    old_index = _read(index_path)
    if new_index != old_index:
        _atomic_write(index_path, new_index)

    log_path = vault / "log.md"
    old_log = _read(log_path)
    new_log, log_changed = append_log_event(
        old_log,
        document_id=document_id,
        source_path=str(document["source_path"]),
        created=created,
        updated=updated,
        timestamp=stamp,
    )
    if log_changed:
        _atomic_write(log_path, new_log)

    hot_path = vault / "hot.md"
    old_hot = _read(hot_path)
    new_hot, hot_changed = refresh_hot(old_hot, timestamp=stamp)
    if hot_changed:
        _atomic_write(hot_path, new_hot)

    commit = commit_document(
        plan_path,
        document_id,
        pages_created=created,
        pages_updated=updated,
        lock_held=True,
    )

    result: dict[str, Any] = {
        "document_id": document_id,
        "status": "complete",
        "vault": str(vault),
        "pages_created": created,
        "pages_updated": updated,
        "special_files": {
            "index": "updated" if new_index != old_index else "unchanged",
            "log": "appended" if log_changed else "unchanged",
            "hot": "updated" if hot_changed else "unchanged",
        },
        "commit": commit,
    }
    if run_lint:
        from graph_wiki.lint import lint_vault

        report = lint_vault(vault)
        findings = report.get("findings", {})
        result["lint"] = {
            "status": report.get("status"),
            "failures": {
                name: len(items)
                for name, items in findings.items()
                if items and name != "confidence_ledger_errors"
            },
        }
    return result


def _context_link_format(vault: Path) -> str:
    snapshot = vault / "_meta" / "context" / "wiki-context.json"
    try:
        payload = json.loads(snapshot.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "wikilink"
    value = payload.get("link_format")
    return value if value in {"wikilink", "markdown"} else "wikilink"
