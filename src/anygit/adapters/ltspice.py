"""LTspice schematic (``.asc``) adapter.

A component is a ``SYMBOL`` line plus the following lines until the next
``SYMBOL``, ``WIRE``, ``FLAG``, or ``TEXT``. ``SYMATTR InstName`` is the
reference designator. ``SYMATTR Value`` is the ``value`` field. A tolerance
``SYMATTR`` (``Tol``, or ``SpiceLine`` carrying ``tol=``) is the
``tolerance`` field.

Tier b: only ``parse`` and ``serialize`` are format-specific.
:class:`anygit.adapter.ParseSerializeAdapter` supplies ``render``, ``diff``,
and ``merge``.
"""

from __future__ import annotations

import re

from anygit.adapter import Document, ParseSerializeAdapter

_BOUNDARIES = frozenset({"SYMBOL", "WIRE", "FLAG", "TEXT"})
_SYMATTR_RE = re.compile(r"^(SYMATTR\s+)(\S+)(\s*)(.*)$")
_TOL_ASSIGN_RE = re.compile(r"(?i)(\btol=)([^\s]+)")
_BARE_TOL_RE = re.compile(r"\d+(?:\.\d+)?%")


class LtspiceAdapter(ParseSerializeAdapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> Document:
        text, _bom = _decode(data)
        components: dict[str, dict[str, str]] = {}
        for kind, lines in _segment(text.splitlines()):
            if kind != "comp":
                continue
            inst, fields = _fields_from_block(lines)
            if inst:
                components[inst] = fields
        return Document(format_id=self.id, components=components)

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        if original is None:
            return _render_fresh(document)
        return _render_preserving(document, original)


def _decode(data: bytes) -> tuple[str, bytes]:
    bom = b""
    payload = data
    if payload.startswith(b"\xef\xbb\xbf"):
        bom = b"\xef\xbb\xbf"
        payload = payload[3:]
    text = payload.decode("utf-8")
    if text.startswith("\ufeff"):
        bom = b"\xef\xbb\xbf"
        text = text[1:]
    return text, bom


def _keyword(line: str) -> str:
    stripped = line.lstrip()
    if not stripped:
        return ""
    return stripped.split(None, 1)[0]


def _segment(lines: list[str]) -> list[tuple[str, list[str]]]:
    segments: list[tuple[str, list[str]]] = []
    raw: list[str] = []
    index = 0
    while index < len(lines):
        if _keyword(lines[index]) == "SYMBOL":
            if raw:
                segments.append(("raw", raw))
                raw = []
            block = [lines[index]]
            index += 1
            while index < len(lines) and _keyword(lines[index]) not in _BOUNDARIES:
                block.append(lines[index])
                index += 1
            segments.append(("comp", block))
            continue
        raw.append(lines[index])
        index += 1
    if raw:
        segments.append(("raw", raw))
    return segments


def _parse_symattr(line: str) -> tuple[str, str] | None:
    match = _SYMATTR_RE.match(line)
    if match is None:
        return None
    return match.group(2), match.group(4)


def _with_attr_value(line: str, new_value: str) -> str:
    match = _SYMATTR_RE.match(line)
    if match is None:
        return line
    space = match.group(3) or " "
    return f"{match.group(1)}{match.group(2)}{space}{new_value}"


def _tolerance_in_spice_line(value: str) -> str | None:
    match = _TOL_ASSIGN_RE.search(value)
    if match is not None:
        return match.group(2)
    stripped = value.strip()
    if _BARE_TOL_RE.fullmatch(stripped):
        return stripped
    return None


def _spice_line_with_tolerance(value: str, tolerance: str) -> str:
    if _TOL_ASSIGN_RE.search(value):

        def replace(match: re.Match[str]) -> str:
            return f"{match.group(1)}{tolerance}"

        return _TOL_ASSIGN_RE.sub(replace, value, count=1)
    if _BARE_TOL_RE.fullmatch(value.strip()):
        return tolerance
    return value


def _fields_from_block(lines: list[str]) -> tuple[str | None, dict[str, str]]:
    inst: str | None = None
    fields: dict[str, str] = {}
    for line in lines:
        parsed = _parse_symattr(line)
        if parsed is None:
            continue
        name, raw = parsed
        if name == "InstName":
            inst = raw.strip() or None
        elif name == "Value":
            fields["value"] = raw
        elif name == "Tol":
            fields["tolerance"] = raw
        elif name == "SpiceLine":
            tolerance = _tolerance_in_spice_line(raw)
            if tolerance is not None:
                fields["tolerance"] = tolerance
    return inst, fields


def _apply_fields(lines: list[str], fields: dict[str, str]) -> list[str]:
    output: list[str] = []
    saw_value = False
    saw_tolerance = False
    insert_at = len(lines)
    for line in lines:
        parsed = _parse_symattr(line)
        if parsed is None:
            output.append(line)
            continue
        name, raw = parsed
        if name == "InstName":
            output.append(line)
            insert_at = len(output)
            continue
        if name == "Value":
            saw_value = True
            if "value" in fields:
                output.append(_with_attr_value(line, fields["value"]))
            continue
        if name == "Tol":
            saw_tolerance = True
            if "tolerance" in fields:
                output.append(_with_attr_value(line, fields["tolerance"]))
            continue
        if name == "SpiceLine" and _tolerance_in_spice_line(raw) is not None:
            saw_tolerance = True
            if "tolerance" in fields:
                updated = _spice_line_with_tolerance(raw, fields["tolerance"])
                output.append(_with_attr_value(line, updated))
            continue
        output.append(line)
    extra: list[str] = []
    if "value" in fields and not saw_value:
        extra.append(f"SYMATTR Value {fields['value']}")
    if "tolerance" in fields and not saw_tolerance:
        extra.append(f"SYMATTR Tol {fields['tolerance']}")
    if extra:
        output[insert_at:insert_at] = extra
    return output


def _fresh_block(key: str, fields: dict[str, str]) -> list[str]:
    lines = [
        "SYMBOL res 128 112 R0",
        f"SYMATTR InstName {key}",
    ]
    if "value" in fields:
        lines.append(f"SYMATTR Value {fields['value']}")
    if "tolerance" in fields:
        lines.append(f"SYMATTR Tol {fields['tolerance']}")
    return lines


def _render_fresh(document: Document) -> bytes:
    lines = ["Version 4", "SHEET 1 880 680"]
    for key in sorted(document.components):
        lines.extend(_fresh_block(key, document.components[key]))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _render_preserving(document: Document, original: bytes) -> bytes:
    text, bom = _decode(original)
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    trailing_newline = text.endswith("\n") or text == ""
    seen: set[str] = set()
    output: list[str] = []
    for kind, lines in _segment(text.splitlines()):
        if kind != "comp":
            output.extend(lines)
            continue
        inst, _fields = _fields_from_block(lines)
        if not inst:
            output.extend(lines)
            continue
        if inst not in document.components:
            continue
        seen.add(inst)
        output.extend(_apply_fields(lines, document.components[inst]))
    for key in sorted(document.components):
        if key in seen:
            continue
        output.extend(_fresh_block(key, document.components[key]))
    if not output:
        body = ""
    else:
        body = "\n".join(output)
        if trailing_newline:
            body += "\n"
    if newline == b"\r\n":
        body = body.replace("\n", "\r\n")
    return bom + body.encode("utf-8")


ADAPTER = LtspiceAdapter()
