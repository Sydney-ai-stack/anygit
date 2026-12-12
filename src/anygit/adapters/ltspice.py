"""LTspice schematic (".asc") adapter.

Only InstName, value and tolerance participate in field diffs. Keep the
source records on each document so a merge can also reconcile the sheet
layout and copy complete symbols, including attributes we don't interpret.
"""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass, replace
from itertools import zip_longest

from anygit.adapter import Conflict, Document, MergeResult, ParseSerializeAdapter

_HEADER = re.compile(r"Version[ \t]+[1-9][0-9]*")
_SYMBOL = re.compile(r"SYMBOL\s+\S.*?\s+-?\d+\s+-?\d+\s+[RM](?:0|90|180|270)")
_WINDOW = re.compile(r"WINDOW\s+-?\d+\s+-?\d+\s+-?\d+\s+\S+\s+\d+")
_ATTR = re.compile(r"\s*SYMATTR[ \t]+(\S+)[ \t]+(\S.*)")
_SYMBOL_RECORDS = {"SYMATTR", "WINDOW"}
_BARE_TOL = re.compile(r"\d+(?:\.\d+)?%")
_ASSIGN = re.compile(r"tol[ \t]*=[ \t]*", re.IGNORECASE)
_PARAMETER = re.compile(r"[\w.]+[ \t]*=")
_RECORDS = re.compile(
    r"SHEET(?:\s+\d+){3}"
    r"|WIRE(?:\s+-?\d+){4}"
    r"|(?:FLAG|IOPIN)(?:\s+-?\d+){2}\s+\S+"
    r"|DATAFLAG(?:\s+-?\d+){2}(?:\s+.+)?"
    r"|TEXT(?:\s+-?\d+){2}\s+\S+\s+\d+\s+.+"
    r"|(?:LINE|RECTANGLE|CIRCLE)\s+\S+(?:\s+-?\d+){4}(?:\s+\d+)?"
    r"|ARC\s+\S+(?:\s+-?\d+){8}(?:\s+\d+)?"
)


@dataclass(frozen=True)
class _Token:
    line: int
    start: int
    end: int
    # Include the assignment name when removing a parameter.
    assignment: int
    bare_percent: bool = False


@dataclass
class _Symbol:
    key: str
    lines: list[str]
    tokens: dict[str, _Token]

    def fields(self) -> dict[str, str]:
        return {
            field: self.lines[token.line][token.start:token.end]
            for field, token in self.tokens.items()
        }


@dataclass(kw_only=True)
class _Sheet(Document):
    # The driver's original bytes for which these records are the template.
    original: bytes
    encoding: str
    bom: bytes
    endings: list[str]
    records: list[str | _Symbol]

    def symbols(self) -> dict[str, _Symbol]:
        return {s.key: s for s in self.records if isinstance(s, _Symbol)}

    def layout(self, shared: set[str]) -> list[str]:
        # Compare non-symbol records and placement of surviving blocks.
        return [
            f"SYMBOL {s.key}" if isinstance(s, _Symbol) else s
            for s in self.records
            if isinstance(s, str) or s.key in shared
        ]


def _decode(data: bytes) -> tuple[str, str, bytes]:
    for bom, encoding in (
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "utf-8"),
    ):
        if data.startswith(bom):
            return data[len(bom):].decode(encoding), encoding, bom
    # A BOM-less UTF-16 header otherwise looks like UTF-8 with embedded NULs.
    if data.startswith(b"V\0"):
        return data.decode("utf-16-le"), "utf-16-le", b""
    try:
        return data.decode("utf-8"), "utf-8", b""
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1", b""


def _token_end(line: str, start: int) -> int:
    """Find an entire parameter, respecting quotes and nested expressions."""
    stack: list[str] = []
    quote = ""
    index = start
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\":
                index += 1
            elif char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char in "{(":
            stack.append("}" if char == "{" else ")")
        elif char in "})":
            if not stack or stack.pop() != char:
                raise ValueError("unbalanced LTspice expression")
        elif not stack and char in " \t,":
            break
        index += 1
    if quote or stack or index == start:
        raise ValueError("incomplete LTspice expression")
    return index


def _field_end(line: str, start: int) -> int:
    """Keep spaced operators and function calls together as a single field."""
    operators = "+-*/^=<>?:&|"
    end = _token_end(line, start)
    while end < len(line):
        following = end
        while following < len(line) and line[following] in " \t":
            following += 1
        if following == len(line) or line[following] == ",":
            break
        if line[end - 1] not in operators and line[following] not in operators + "(":
            break
        if _PARAMETER.match(line, following):
            raise ValueError("incomplete LTspice expression")
        end = _token_end(line, following)
    return end


def _spice_tolerance(line: str, number: int, start: int) -> _Token | None:
    value = line[start:].rstrip()
    if _BARE_TOL.fullmatch(value):
        return _Token(number, start, start + len(value), start, bare_percent=True)
    found = None
    while start < len(line):
        if line[start] in " \t,":
            start += 1
            continue
        match = _ASSIGN.match(line, start)
        if match:
            if found:
                raise ValueError("duplicate LTspice tolerance")
            if _PARAMETER.match(line, match.end()) or line.startswith("=", match.end()):
                raise ValueError("missing LTspice tolerance")
            end = _field_end(line, match.end())
            found = _Token(number, match.end(), end, start)
        else:
            end = _token_end(line, start)
        start = end
    return found


def _parse_symbol(lines: list[str]) -> _Symbol:
    if not _SYMBOL.fullmatch(lines[0].strip()):
        raise ValueError("invalid LTspice SYMBOL")
    key = None
    tokens: dict[str, _Token] = {}
    for number, line in enumerate(lines[1:], 1):
        if _WINDOW.fullmatch(line.strip()):
            continue
        match = _ATTR.fullmatch(line)
        if not match:
            raise ValueError("invalid LTspice WINDOW or SYMATTR")
        name, raw = match.groups()
        start = match.start(2)
        if name == "InstName":
            if key is not None or len(raw.split()) != 1:
                raise ValueError("invalid or duplicate LTspice InstName")
            key = raw.strip()
            continue
        if name in ("SpiceLine", "SpiceLine2"):
            token = _spice_tolerance(line, number, start)
            if token is None:
                continue
        elif name in ("Value", "Tol"):
            token = _Token(number, start, _field_end(line, start), start)
        else:
            continue
        field = "value" if name == "Value" else "tolerance"
        if field in tokens:
            raise ValueError(f"duplicate LTspice {field}")
        tokens[field] = token
    if key is None:
        raise ValueError("LTspice SYMBOL missing InstName")
    return _Symbol(key, lines, tokens)


def _apply_fields(symbol: _Symbol, fields: dict[str, str]) -> list[str]:
    lines = symbol.lines.copy()
    for field, token in symbol.tokens.items():
        line = lines[token.line]
        if field in fields:
            value = fields[field]
            if token.bare_percent and not _BARE_TOL.fullmatch(value):
                value = "tol=" + value
            lines[token.line] = line[:token.start] + value + line[token.end:]
        else:
            attr = _ATTR.fullmatch(line)
            assert attr is not None
            before = line[attr.start(2):token.assignment]
            after = line[token.end:]
            if not (before + after).strip():
                lines[token.line] = ""
            elif attr[1] in ("SpiceLine", "SpiceLine2"):
                if after.strip():
                    after = after.lstrip(" \t,")
                else:
                    before = before.rstrip(" \t,")
                lines[token.line] = line[:attr.start(2)] + before + after
            else:
                raise ValueError("cannot remove a field with trailing parameters")
    for field, name in (("value", "Value"), ("tolerance", "Tol")):
        if field in fields and field not in symbol.tokens:
            lines.append(f"SYMATTR {name} {fields[field]}")
    return [line for line in lines if line]


def _symbol_template(
    base: _Symbol | None, ours: _Symbol | None, theirs: _Symbol | None
) -> _Symbol | None:
    """Select a complete block onto which the merged fields can be spliced."""
    if ours == theirs or theirs == base:
        return ours
    if ours == base:
        return theirs
    if base is None:
        raise ValueError("add/add")
    if ours is None or theirs is None:
        # The shared merge retains the modified component and reports the
        # field conflict. A purely structural edit is invisible to it.
        modified = ours or theirs
        if modified is not None and modified.fields() != base.fields():
            return modified
        raise ValueError("delete/modify")
    if ours.lines[0] != theirs.lines[0]:
        # A move or re-annotation may have reassigned the reference.
        raise ValueError("SYMBOL")
    # An exact reconstruction proves that we can safely replay that side's
    # edits onto the other block, including its unmodeled attributes.
    if _apply_fields(base, theirs.fields()) == theirs.lines:
        return ours
    if _apply_fields(base, ours.fields()) == ours.lines:
        return theirs
    raise ValueError("attributes")


def _record_conflict(
    key: str, field: str, base: list[str], ours: list[str], theirs: list[str]
) -> Conflict:
    """Show the first differing record in the driver's diagnostic."""
    for before, left, right in zip_longest(base, ours, theirs):
        if left != right:
            return Conflict(key, field, before, left, right)
    return Conflict(key, field, None, None, None)


def _keyword(line: str) -> str:
    words = line.split(maxsplit=1)
    return words[0] if words else ""


class LtspiceAdapter(ParseSerializeAdapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> _Sheet:
        text, encoding, bom = _decode(data)
        if "\x00" in text or re.search(r"\r(?!\n)", text):
            raise ValueError("invalid LTspice text")
        # Compare records without line terminators. splitlines() would also
        # split on characters such as U+0085 that can occur in labels.
        endings = re.findall(r"\r?\n", text)
        lines = re.split(r"\r?\n", text)
        if lines[-1] == "":
            lines.pop()
        else:
            endings.append("")
        if not lines or not _HEADER.fullmatch(lines[0].rstrip()):
            raise ValueError("missing or invalid LTspice Version header")

        records: list[str | _Symbol] = [lines[0]]
        components: dict[str, dict[str, str]] = {}
        sheet = False
        index = 1
        while index < len(lines):
            start = index
            line = lines[start].strip()
            index += 1
            if _keyword(line) == "SYMBOL":
                while index < len(lines) and _keyword(lines[index]) in _SYMBOL_RECORDS:
                    index += 1
                symbol = _parse_symbol(lines[start:index])
                if symbol.key in components:
                    raise ValueError(f"duplicate LTspice InstName {symbol.key}")
                components[symbol.key] = symbol.fields()
                records.append(symbol)
            else:
                if line and not _RECORDS.fullmatch(line):
                    raise ValueError(f"invalid LTspice record on line {index}")
                if line.startswith("SHEET"):
                    sheet = True
                records.append(lines[start])
        if not sheet and not components:
            raise ValueError("incomplete LTspice schematic")
        return _Sheet(
            format_id=self.id,
            components=components,
            original=data,
            encoding=encoding,
            bom=bom,
            endings=endings,
            records=records,
        )

    def merge(
        self, base: Document, ours: Document, theirs: Document
    ) -> MergeResult:
        def unsafe(reason: str) -> MergeResult:
            return MergeResult(ours, [Conflict("sheet", reason, None, None, None)])

        if not (
            isinstance(base, _Sheet)
            and isinstance(ours, _Sheet)
            and isinstance(theirs, _Sheet)
        ):
            return unsafe("missing source")

        old, left, right = base.symbols(), ours.symbols(), theirs.symbols()
        shared = old.keys() & left.keys() & right.keys()
        before = base.layout(shared)
        our_layout = ours.layout(shared)
        their_layout = theirs.layout(shared)
        layout = ours
        if their_layout != before and their_layout != our_layout:
            if our_layout != before:
                conflict = _record_conflict(
                    "sheet", "layout", before, our_layout, their_layout
                )
                return MergeResult(ours, [conflict])
            layout = theirs
        elif their_layout == our_layout and left.keys() <= old.keys():
            # With no local additions, keep incoming insertion points even
            # when a deletion and an addition together rename a component.
            layout = theirs

        result = super().merge(base, ours, theirs)
        blocks = {}
        for key in left | right:
            try:
                block = _symbol_template(old.get(key), left.get(key), right.get(key))
            except ValueError as exc:
                conflict = _record_conflict(
                    key,
                    str(exc),
                    old[key].lines if key in old else [],
                    left[key].lines if key in left else [],
                    right[key].lines if key in right else [],
                )
                return MergeResult(ours, [conflict])
            if block is not None:
                blocks[key] = block

        records: list[str | _Symbol] = []
        for record in layout.records:
            if isinstance(record, str):
                records.append(record)
            elif record.key in blocks:
                records.append(blocks.pop(record.key))
        # An addition from the other layout has no insertion point here.
        # Appending is safe only if it cannot put it on a different sheet.
        if blocks and sum(
            isinstance(r, str) and _keyword(r) == "SHEET" for r in records
        ) > 1:
            return unsafe("ambiguous sheet for added symbol")
        records.extend(blocks.values())
        merged = replace(ours, components=result.document.components, records=records)
        try:
            checked = self.parse(self.serialize(merged))
        except ValueError as exc:
            return unsafe(str(exc))
        if checked.components != merged.components:
            return unsafe("inconsistent merge")
        result.document = replace(checked, original=ours.original)
        return result

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        if isinstance(document, _Sheet) and original in (None, document.original):
            sheet = document
        elif original is not None:
            sheet = self.parse(original)
        else:
            raise ValueError("no LTspice source records")
        output = []
        remaining = dict(document.components)
        for record in sheet.records:
            if isinstance(record, str):
                output.append(record)
            elif record.key in remaining:
                output.extend(_apply_fields(record, remaining.pop(record.key)))
        if remaining:
            sources = document.symbols() if isinstance(document, _Sheet) else {}
            for key, fields in remaining.items():
                if key not in sources:
                    raise ValueError(f"missing LTspice SYMBOL for {key}")
                output.extend(_apply_fields(sources[key], fields))
        endings = sheet.endings
        if len(output) == len(endings):
            body = "".join(line + end for line, end in zip(output, endings))
        else:
            if any(end != endings[0] for end in endings if end):
                raise ValueError("ambiguous LTspice line endings after resizing")
            body = endings[0].join(output) + endings[-1]
        return sheet.bom + body.encode(sheet.encoding)


ADAPTER = LtspiceAdapter()
