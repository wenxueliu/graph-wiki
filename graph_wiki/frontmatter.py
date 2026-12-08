"""One frontmatter scalar reader shared by every consumer.

The vault format is a small, deliberately boring YAML subset: a top-level
``key: value`` mapping whose values are plain scalars, quoted scalars, inline
lists, or block scalars. Several modules previously carried their own regular
expression for the scalar case, and they drifted: ``title``/``summary`` written
as a folded block (``>-``) read back as the literal ``>-`` in the index, in the
next ingest brief, and in validation, because only the first line was examined.

This module answers the shape question once. It does not attempt to be a YAML
parser; it covers exactly the constructs the vault templates produce and
returns a predictable string for everything else.
"""

from __future__ import annotations

import re

FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
TOP_FIELD_RE = re.compile(r"^([A-Za-z_][\w-]*):(.*)$")

# Block scalar indicators: optional chomping (``-`` keeps nothing, ``+`` keeps
# everything) and an optional explicit indentation digit.
_BLOCK_INDICATOR_RE = re.compile(r"^([|>])([+-]?)(\d?)$")
_TAG_ITEM_RE = re.compile(r"^\s*-\s*(.+?)\s*$", re.MULTILINE)


def frontmatter_block(text: str) -> str:
    """Return the text between the leading ``---`` fences, or ``""``."""
    match = FRONTMATTER_RE.match(text)
    return match.group(1) if match else ""


def _strip_comment(value: str) -> str:
    return value.split(" #", 1)[0].strip()


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _block_lines(lines: list[str], start: int) -> tuple[list[str], int]:
    """Collect the indented block following line *start*.

    Returns the raw (still indented) lines and the index of the first line
    after the block. Blank lines inside the block are kept because a folded
    scalar turns them into paragraph breaks.
    """
    collected: list[str] = []
    index = start
    while index < len(lines):
        line = lines[index]
        if line.strip() == "":
            collected.append("")
            index += 1
            continue
        if line[:1] in {" ", "\t"}:
            collected.append(line)
            index += 1
            continue
        break
    # Trailing blank lines belong to the next field's spacing, not the value.
    while collected and collected[-1] == "":
        collected.pop()
    return collected, index


def _render_block(indicator: str, chomp: str, raw: list[str]) -> str:
    """Fold or literal-join block scalar lines the way YAML would."""
    if not raw:
        return ""
    indents = [len(line) - len(line.lstrip()) for line in raw if line.strip()]
    indent = min(indents) if indents else 0
    stripped = [line[indent:] if len(line) >= indent else "" for line in raw]

    if indicator == "|":
        text = "\n".join(stripped)
    else:  # ">" folded
        parts: list[str] = []
        buffer: list[str] = []
        for line in stripped:
            if line == "":
                if buffer:
                    parts.append(" ".join(buffer))
                    buffer = []
                parts.append("")
            else:
                buffer.append(line.strip())
        if buffer:
            parts.append(" ".join(buffer))
        # Collapse runs of blank markers into single paragraph breaks.
        out: list[str] = []
        for part in parts:
            if part == "" and out and out[-1] == "":
                continue
            out.append(part)
        text = "\n".join(out)

    if chomp == "-":
        return text.rstrip("\n")
    if chomp == "+":
        return text + "\n"
    return text.rstrip("\n")


def scalar(front: str, key: str) -> str:
    """Return the effective string value of top-level *key*.

    Handles plain scalars, single/double quoted scalars, trailing ``#``
    comments, and ``|``/``>`` block scalars with chomping indicators. Returns
    ``""`` when the key is absent or has an empty value.
    """
    lines = front.splitlines()
    pattern = re.compile(rf"^{re.escape(key)}:[ \t]*(.*)$")
    for index, line in enumerate(lines):
        match = pattern.match(line)
        if not match:
            continue
        inline = match.group(1).strip()

        indicator = _BLOCK_INDICATOR_RE.match(inline)
        if indicator:
            raw, _ = _block_lines(lines, index + 1)
            return _render_block(
                indicator.group(1), indicator.group(2), raw
            )

        # An indicator followed by a comment is still an indicator.
        without_comment = inline.split(" #", 1)[0].strip()
        indicator = _BLOCK_INDICATOR_RE.match(without_comment)
        if indicator:
            raw, _ = _block_lines(lines, index + 1)
            return _render_block(
                indicator.group(1), indicator.group(2), raw
            )

        if inline:
            return _unquote(_strip_comment(inline))

        # A bare ``key:`` followed by indented lines is a nested mapping or a
        # list in every vault template, never an implicit block scalar. Folding
        # it would return YAML source instead of a value, so report "unknown".
        return ""
    return ""


def is_block_scalar(front: str, key: str) -> bool:
    """True when *key* uses a multi-line block scalar rather than one line."""
    pattern = re.compile(rf"^{re.escape(key)}:[ \t]*(.*)$", re.MULTILINE)
    match = pattern.search(front)
    if not match:
        return False
    inline = match.group(1).strip()
    return bool(_BLOCK_INDICATOR_RE.match(inline.split(" #", 1)[0].strip()))


def tags(front: str) -> list[str]:
    """Return the tag list from inline or block list form."""
    inline = re.search(r"^tags:[ \t]*\[([^\]]*)\]", front, re.MULTILINE)
    if inline:
        return [
            item.strip().strip("'\"")
            for item in inline.group(1).split(",")
            if item.strip()
        ]
    block = re.search(
        r"^tags:[ \t]*\n((?:[ \t]*-\s*.+\n?)+)", front, re.MULTILINE
    )
    if block:
        return [
            match.group(1).strip().strip("'\"")
            for match in _TAG_ITEM_RE.finditer(block.group(1))
        ]
    return []


def top_level_keys(front: str) -> set[str]:
    """Return the set of top-level keys, ignoring nested block content."""
    keys: set[str] = set()
    for line in front.splitlines():
        if not line or line[:1] in {" ", "\t", "-", "#"}:
            continue
        match = TOP_FIELD_RE.match(line)
        if match:
            keys.add(match.group(1))
    return keys
