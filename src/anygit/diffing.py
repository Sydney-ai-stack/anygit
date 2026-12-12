"""Text forms of semantic changes and normalized documents."""

from __future__ import annotations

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
    if before is not None and after is not None:
        return f"{change.key} {change.field} {before} -> {after}"
    if before is None:
        return f"{change.key} {change.field} added {after}"
    return f"{change.key} {change.field} removed {before}"


def format_document(document: Document) -> str:
    """Normalized textconv form.

    One component per line, keys sorted, fields sorted, UTF-8 text with a
    trailing newline when there is at least one component.
    """
    lines: list[str] = []
    for key in sorted(document.components):
        fields = document.components[key]
        parts = [key]
        for field in sorted(fields):
            parts.append(f"{field}={fields[field]}")
        lines.append(" ".join(parts))
    if not lines:
        return ""
    return "\n".join(lines) + "\n"
