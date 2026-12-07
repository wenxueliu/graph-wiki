"""Shared helpers for rendering structured log events from the CLI.

Kept apart from ``log_append`` so the CLI can translate ``key=value`` arguments
into typed values (integers, booleans) without the storage layer knowing about
command-line syntax.
"""

from __future__ import annotations

from typing import Any

from graph_wiki.log_append import LogError


def parse_pair(raw: str) -> tuple[str, Any]:
    """Parse one ``key=value`` CLI argument into a typed field.

    ``true``/``false`` become booleans and digit-only values become integers, so
    the rendered line matches the shapes existing consumers parse.
    """
    key, separator, value = raw.partition("=")
    key = key.strip()
    if not separator or not key:
        raise LogError(f"expected key=value, got: {raw!r}")
    text = value.strip()
    if text.lower() in {"true", "false"}:
        return key, text.lower() == "true"
    if text.isdigit():
        return key, int(text)
    return key, text


def parse_pairs(raw_pairs: list[str] | None) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for raw in raw_pairs or []:
        key, value = parse_pair(raw)
        if key in fields:
            raise LogError(f"duplicate field: {key!r}")
        fields[key] = value
    return fields
