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
"""

from __future__ import annotations

import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOG_FILENAME = "log.md"
HEADER = "---\ntitle: Wiki Log\n---\n\n# Wiki Log\n"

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


def append_event(
    log_path: Path,
    event: str,
    fields: dict[str, Any],
    *,
    idempotency_key: str | None = None,
    timestamp: str | None = None,
    bare_fields: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Append one event atomically, unless ``idempotency_key`` is already recorded.

    The idempotency check parses existing ``key="value"`` fields rather than
    grepping raw lines, so a key that appears inside another event's free text
    cannot mask a real duplicate.
    """
    log_path = Path(log_path)
    line = render_event(event, fields, timestamp=timestamp, bare_fields=bare_fields)
    previous = _read(log_path)

    if idempotency_key is not None and _key_recorded(
        previous, idempotency_key, fields, event=event
    ):
        return {
            "log": str(log_path),
            "event": event.strip().upper(),
            "status": "unchanged",
            "line": line,
        }

    body = previous.rstrip("\n")
    text = (body + "\n" + line + "\n") if body else (HEADER + "\n" + line + "\n")
    _write_atomic(log_path, text)
    return {
        "log": str(log_path),
        "event": event.strip().upper(),
        "status": "appended",
        "line": line,
    }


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
