"""Deterministic appends to the vault's append-only ``log.md``.

Every workflow that records a durable event writes one line into ``log.md``. The
line is a pure function of structured facts the workflow already decided, so
none of it needs a model: the timestamp, the field escaping, and the
"already recorded?" check are all mechanical.

Letting prose drive those three things has a real cost. A trace of one ingest
run showed the model reading the whole log, failing an ``edit`` because the
anchor text did not match, then inspecting trailing bytes with ``od -c`` before
patching the newline with a Python one-liner — four steps, about nineteen
seconds, to append one fixed-format line.

The writer here is generic on purpose. Events differ in their fields but not in
their shape: ``- [<timestamp>] <EVENT> key="value" key=number ...``.

``log.md`` keeps only the current month. When an append crosses into a new
month, the finished month moves to ``_meta/log/<YYYY-MM>.md`` and ``log.md``
starts fresh. Appending therefore stays O(current month) instead of O(all
history): at the measured ~350 bytes per event, an unbounded single file would
reach megabytes in a busy vault, and every append rewrote all of it.

Rolling happens only on the crossing append, so the ordinary path still reads
and writes exactly one small file. Readers that need history glob
``_meta/log/*.md`` in addition to ``log.md``; see :func:`iter_log_files`.
"""

from __future__ import annotations

import re
import tempfile
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from graph_wiki.locks import vault_lock

LOG_FILENAME = "log.md"
ARCHIVE_DIR = Path("_meta") / "log"
# Ends with the blank line that separates the heading from the first event.
HEADER = "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n\n"

# Event names are the durable vocabulary other skills and audits rely on.
KNOWN_EVENTS = frozenset(
    {
        "INIT",
        "INGEST_DOCUMENT",
        "QUERY",
        "CROSS_LINK",
        "TAG_AUDIT",
        "TAG_NORMALIZE",
        "DAILY-UPDATE",
        "DELETE_PAGE",
        "DEDUP",
        "WIKI_SYNTHESIZE",
        "WIKI_UPDATE",
    }
)

_EVENT_RE = re.compile(r"^(?P<name>[A-Z][A-Z0-9_-]*)$")
_FIELD_RE = re.compile(r"^(?P<key>[A-Za-z_][A-Za-z0-9_]*)$")


class LogError(ValueError):
    """A log append was rejected before touching the vault."""


def escape_value(value: str) -> str:
    """Make one value safe inside a quoted log field.

    Backslash first, so the escapes added for the quote and newline are not
    themselves re-escaped. Newlines collapse to ``\\n`` because the whole log
    remains line-oriented and one event must stay one line.
    """
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


def format_field(key: str, value: Any, *, bare: bool = False) -> str:
    """Render one ``key=value`` pair.

    Numbers and booleans are always bare. Strings are quoted unless ``bare=True``;
    existing consumers such as the strict ``QUERY_LINE`` pattern require enum
    fields (``mode``, ``retrieval``) to stay unquoted, so callers name them
    explicitly rather than relying on a guess.
    """
    if isinstance(value, bool):
        return f"{key}={str(value).lower()}"
    if isinstance(value, int):
        return f"{key}={value}"
    text = str(value)
    if bare and " " not in text:
        return f"{key}={text}"
    return f'{key}="{escape_value(text)}"'


def render_event(
    event: str,
    fields: dict[str, Any],
    *,
    timestamp: str | None = None,
    bare_fields: frozenset[str] = frozenset(),
) -> str:
    """Render one complete log line without trailing newline."""
    name = event.strip().upper()
    if not _EVENT_RE.match(name):
        raise LogError(f"invalid event name: {event!r}")
    if name not in KNOWN_EVENTS:
        raise LogError(
            f"unknown event {name!r}; add it to KNOWN_EVENTS if it is a new durable event. "
            f"Known: {', '.join(sorted(KNOWN_EVENTS))}"
        )
    stamp = timestamp or now_stamp()
    parts: list[str] = [f"- [{stamp}] {name}"]
    for key, value in fields.items():
        if not _FIELD_RE.match(key):
            raise LogError(f"invalid field name: {key!r}")
        if value is None:
            continue
        parts.append(format_field(key, value, bare=key in bare_fields))
    return " ".join(parts)


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_LINE_MONTH_RE = re.compile(r"^- \[(?P<ts>\d{4}-\d{2})")


def _line_month(line: str) -> str | None:
    match = _LINE_MONTH_RE.match(line)
    return match.group("ts") if match else None


def split_by_month(text: str) -> tuple[str, dict[str, list[str]]]:
    """Split log text into (preamble, {YYYY-MM: [lines]}), preserving order.

    Lines before the first dated event (frontmatter, heading) form the preamble
    and are kept so a rebuilt current log stays valid.
    """
    preamble: list[str] = []
    months: dict[str, list[str]] = {}
    seen_event = False
    for line in text.splitlines():
        month = _line_month(line) if line.startswith("- [") else None
        if month is None:
            # Keep blank lines so the heading keeps its separating newline.
            if not seen_event:
                preamble.append(line)
            continue
        seen_event = True
        months.setdefault(month, []).append(line)
    # Collapse trailing blanks to exactly one so the heading keeps a blank line
    # before the first event when the file is rebuilt.
    while preamble and not preamble[-1].strip():
        preamble.pop()
    if not preamble:
        return "", months
    return "\n".join(preamble) + "\n", months


def iter_log_files(vault: Path) -> list[Path]:
    """Return the current log plus every archived month, newest archive first."""
    vault = Path(vault)
    files: list[Path] = []
    current = vault / LOG_FILENAME
    if current.is_file():
        files.append(current)
    archive = vault / ARCHIVE_DIR
    if archive.is_dir():
        files.extend(sorted(archive.glob("*.md"), reverse=True))
    return files


def roll_finished_months(vault: Path, *, current_month: str) -> list[str]:
    """Move every month older than ``current_month`` into the archive.

    Returns the archived month labels. Idempotent: an already-archived month is
    replaced rather than duplicated, so a retry cannot lose or double history.
    """
    vault = Path(vault)
    log_path = vault / LOG_FILENAME
    try:
        text = log_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    preamble, months = split_by_month(text)
    stale = [month for month in months if month < current_month]
    if not stale:
        return []
    archive = vault / ARCHIVE_DIR
    archive.mkdir(parents=True, exist_ok=True)
    for month in stale:
        target = archive / f"{month}.md"
        existing = ""
        if target.is_file():
            existing = target.read_text(encoding="utf-8")
        _etext, existing_months = split_by_month(existing) if existing else ("", {})
        merged = list(dict.fromkeys([*existing_months.get(month, []), *months[month]]))
        body = f"---\ntitle: Wiki Log {month}\n---\n\n# Wiki Log {month}\n\n" + "\n".join(merged) + "\n"
        _write_atomic(target, body)
        del months[month]
    remaining = [line for month in sorted(months) for line in months[month]]
    # ``split_by_month`` already returns a preamble ending in one blank line;
    # ``HEADER`` carries it too, so joining must not add another.
    head = (preamble.rstrip("\n") + "\n\n") if preamble else HEADER
    if remaining:
        _write_atomic(log_path, head + "\n".join(remaining) + "\n")
    else:
        _write_atomic(log_path, head)
    return stale


def append_event(
    log_path: Path,
    event: str,
    fields: dict[str, Any],
    *,
    idempotency_key: str | None = None,
    timestamp: str | None = None,
    bare_fields: frozenset[str] = frozenset(),
    lock_held: bool = False,
) -> dict[str, Any]:
    """Append one event atomically, unless ``idempotency_key`` is already recorded.

    The idempotency check parses existing ``key="value"`` fields rather than
    grepping raw lines, so a key that appears inside another event's free text
    cannot mask a real duplicate. Archived months are searched too, so an event
    recorded before a roll still counts as recorded.
    """
    log_path = Path(log_path)
    line = render_event(event, fields, timestamp=timestamp, bare_fields=bare_fields)
    event_name = event.strip().upper()
    stamp = line.split("] ", 1)[0].removeprefix("- [")
    month = stamp[:7]

    vault = log_path.parent
    lock = nullcontext() if lock_held else vault_lock(
        vault, purpose=f"log {event_name}"
    )
    with lock:
        roll_finished_months(vault, current_month=month)
        previous = _read(log_path)

        if idempotency_key is not None and _recorded_anywhere(
            vault, log_path, previous, event_name, idempotency_key, fields
        ):
            return {
                "log": str(log_path),
                "event": event_name,
                "status": "unchanged",
                "line": line,
            }

        if not previous.strip():
            text = HEADER + line + "\n"
        else:
            # Keep the separator blank line after the heading: when the last line
            # is the heading (a freshly rolled log), re-emit the empty line too.
            body = previous.rstrip("\n")
            separator = "\n\n" if body.rsplit("\n", 1)[-1].startswith("#") else "\n"
            text = body + separator + line + "\n"
        _write_atomic(log_path, text)
    return {
        "log": str(log_path),
        "event": event_name,
        "status": "appended",
        "line": line,
    }


def _recorded_anywhere(
    vault: Path,
    log_path: Path,
    current: str,
    event: str,
    key: str,
    fields: dict[str, Any],
) -> bool:
    """Check the live log and every archived month for a matching event."""
    if _key_recorded(current, key, fields, event=event):
        return True
    archive = vault / ARCHIVE_DIR
    if not archive.is_dir():
        return False
    for path in sorted(archive.glob("*.md")):
        if path == log_path:
            continue
        if _key_recorded(_read(path), key, fields, event=event):
            return True
    return False


def _key_recorded(
    previous: str,
    key: str,
    fields: dict[str, Any],
    *,
    event: str | None = None,
) -> bool:
    """True when an existing event of the same name already carries this key value.

    Scoped to a single parsed line: a matching ``key="value"`` somewhere else in
    the log (or on a different event) must not suppress a genuinely new event.
    """
    raw = fields.get(key)
    if raw is None:
        return False
    if isinstance(raw, bool):
        expected = str(raw).lower()
    elif isinstance(raw, int):
        expected = str(raw)
    else:
        expected = str(raw)
    for line in previous.splitlines():
        if not line.startswith("- ["):
            continue
        try:
            parsed = parse_fields(line)
        except LogError:
            continue
        if event is not None and parsed.get("event") != event.strip().upper():
            continue
        if parsed.get(key) == expected:
            return True
    return False


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _write_atomic(path: Path, text: str) -> None:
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


def parse_fields(line: str) -> dict[str, str]:
    """Parse one log line into ``{field: value}`` for post-checks and audits."""
    match = re.match(r"^- \[(?P<timestamp>[^\]]+)\] (?P<event>[A-Z][A-Z0-9_-]*)\s*(?P<rest>.*)$", line)
    if match is None:
        raise LogError(f"not a log line: {line!r}")
    fields: dict[str, str] = {"timestamp": match.group("timestamp"), "event": match.group("event")}
    rest = match.group("rest")
    for key, value in re.findall(
        r'([A-Za-z_][A-Za-z0-9_]*)=("(?:\\.|[^"\\])*"|[^\s]+)', rest
    ):
        fields[key] = _unescape(value[1:-1]) if value.startswith('"') else value
    return fields


def _unescape(value: str) -> str:
    return (
        value.replace('\\n', "\n")
        .replace('\\"', '"')
        .replace("\\\\", "\\")
    )
