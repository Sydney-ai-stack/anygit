"""Text forms of semantic changes and normalized documents."""

from __future__ import annotations

import hashlib

from anygit.adapter import Document, FieldChange


def format_changes(changes: list[FieldChange]) -> str:
    """Join change lines sorted by ``(key, field)``.

    * both sides non-None and different: ``{key} {field} {before} -> {after}``
    * before is None: ``{key} {field} added {after}``
    * after is None: ``{key} {field} removed {before}``

    Returns an empty string when there is nothing to report. Otherwise the
    result ends with a newline.
    """
    lines: list[str] = []
    ordered = sorted(changes, key=lambda item: (item.key, item.field))
    for change in ordered:
        line = _format_change(change)
        if line is not None:
            lines.append(line)
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _format_change(change: FieldChange) -> str | None:
    before = change.before
    after = change.after
    if before == after:
        return None
    key = _escape(change.key)
    field = _escape(change.field)
    if before is not None and after is not None:
        return f"{key} {field} {_escape(before)} -> {_escape(after)}"
    if before is None:
        return f"{key} {field} added {_escape(after or '')}"
    return f"{key} {field} removed {_escape(before)}"


def format_document(document: Document, source: bytes | None = None) -> str:
    """Normalized textconv form.

    One component per line, keys sorted, fields sorted. Values are escaped
    so a space or ``=`` cannot look like another field. When ``source`` is
    given, a digest of those bytes is included so a change the adapter does
    not model still shows up in the diff.
    """
    lines: list[str] = []
    for key in sorted(document.components):
        fields = document.components[key]
        parts = [_escape(key)]
        for field in sorted(fields):
            parts.append(f"{_escape(field)}={_escape(fields[field])}")
        lines.append(" ".join(parts))
    if source is not None:
        lines.append("unmodeled " + hashlib.sha256(source).hexdigest())
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def format_unmodeled(before: bytes, after: bytes) -> str:
    """A one-line diff when the bytes changed and no field did."""
    if before == after:
        return ""
    left = hashlib.sha256(before).hexdigest()
    right = hashlib.sha256(after).hexdigest()
    return f"unmodeled {left} -> {right}\n"


def _escape(value: str) -> str:
    parts: list[str] = []
    for char in value:
        if char == "\\":
            parts.append("\\\\")
        elif char == "\n":
            parts.append("\\n")
        elif char == "\r":
            parts.append("\\r")
        elif char == "\t":
            parts.append("\\t")
        elif char == " ":
            parts.append("\\ ")
        elif char == "=":
            parts.append("\\=")
        elif ord(char) < 32 or char == "\x7f":
            parts.append(f"\\x{ord(char):02x}")
        else:
            parts.append(char)
    return "".join(parts)
