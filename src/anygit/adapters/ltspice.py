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

_HEADER = re.compile(r"Version[ \t]+[1-9][0-9]*(?:\.[0-9]+)?")
_SYMBOL = re.compile(r"SYMBOL\s+(\S.*?)\s+(-?\d+)\s+(-?\d+)\s+[RM](?:0|90|180|270)")
_WINDOW = re.compile(r"WINDOW\s+-?\d+\s+-?\d+\s+-?\d+\s+\S+\s+\d+")
_ATTR = re.compile(r"\s*SYMATTR[ \t]+(\S+)[ \t]*(.*)")
_EMPTY_ATTRIBUTES = {
    "Description", "ModelFile", "Prefix", "SpiceLine", "SpiceLine2",
    "SpiceModel", "Tol", "Value", "Value2",
}
_SYMBOL_RECORDS = {"SYMATTR", "WINDOW"}
_BARE_TOL = re.compile(r"\d+(?:\.\d+)?%")
_ASSIGN = re.compile(r"tol[ \t]*=[ \t]*", re.IGNORECASE)
_PARAMETER = re.compile(r"[\w.]+[ \t]*=")
_GRAPHIC = r"\s+\S+(?:\s+-?\d+){4}(?:\s+\d+)?"
_RECORDS = {
    "SHEET": r"(?:\s+\d+){3}",
    "WIRE": r"(?:\s+-?\d+){4}",
    "FLAG": r"(?:\s+-?\d+){2}\s+\S+",
    "IOPIN": r"(?:\s+-?\d+){2}\s+\S+",
    "DATAFLAG": r"(?:\s+-?\d+){2}(?:\s+.+)?",
    "TEXT": r"(?:\s+-?\d+){2}\s+\S+\s+\d+\s+.+",
    "LINE": _GRAPHIC,
    "RECTANGLE": _GRAPHIC,
    "CIRCLE": _GRAPHIC,
    "ARC": r"\s+\S+(?:\s+-?\d+){8}(?:\s+\d+)?",
}


@dataclass(frozen=True)
class _Token:
    line: int
    start: int
    end: int
    # Include the assignment name when removing a parameter.
    assignment: int
    bare_percent: bool = False


_Content = tuple[str, tuple[tuple[str, str], ...]]


@dataclass
class _Symbol:
    key: str
    placement: tuple[str, str, str]  # symbol type, x, y
    lines: list[str]
    tokens: dict[str, _Token]
    attributes: dict[str, str]

    def content(self) -> _Content:
        """Match moved parts independently of WINDOW layout and attribute order."""
        return self.placement[0], tuple(sorted(self.attributes.items()))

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

    def renamed(self, names: dict[str, str]) -> _Sheet:
        """Use the agreed names for both field and source comparisons."""
        records: list[str | _Symbol] = []
        for record in self.records:
            if isinstance(record, _Symbol) and record.key in names:
                lines = record.lines.copy()
                for i, line in enumerate(lines):
                    attr = _ATTR.fullmatch(line)
                    if attr and attr[1] == "InstName":
                        start = attr.start(2)
                        end = start + len(record.key)
                        lines[i] = line[:start] + names[record.key] + line[end:]
                        break
                record = _parse_symbol(lines)
            records.append(record)
        components = {names.get(k, k): v for k, v in self.components.items()}
        return replace(self, components=components, records=records)

    def compatible_sheets(self, ours: _Sheet, theirs: _Sheet) -> bool:
        """Check sheet order and symbol ownership before positional merging."""
        if (
            ours.records == theirs.records
            or self.records in (ours.records, theirs.records)
        ):
            return True
        owners: dict[str, str | None] = {}
        order: list[str] | None = None
        for document in (self, ours, theirs):
            numbers = []
            current = None
            for record in document.records:
                if isinstance(record, _Symbol):
                    if owners.setdefault(record.key, current) != current:
                        return False
                elif _keyword(record) == "SHEET":
                    current = record.split()[1]
                    numbers.append(current)
            if len(numbers) != len(set(numbers)):
                return False
            if order is not None and order != numbers:
                return False
            order = numbers
        return True

    def layout(self, shared: set[str]) -> list[str]:
        # Compare non-symbol records and placement of surviving blocks.
        return [
            f"SYMBOL {s.key}" if isinstance(s, _Symbol) else s
            for s in self.records
            if isinstance(s, str) or s.key in shared
        ]


class _TextMerge(Document):
    """Expected fields when only the driver can reconcile the source lines."""


class _MixedLineEndings(ValueError):
    """Inserting lines needs the original line endings from both files."""


def _decode(data: bytes) -> tuple[str, str, bytes]:
    for bom, encoding in (
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "utf-8"),
    ):
        if data.startswith(bom):
            return data[len(bom):].decode(encoding), encoding, bom
    # A BOM-less UTF-16 header otherwise looks like UTF-8 with embedded NULs.
    if data[1:2] == b"\0":
        return data.decode("utf-16-le"), "utf-16-le", b""
    if data[:1] == b"\0":
        return data.decode("utf-16-be"), "utf-16-be", b""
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
    symbol = _SYMBOL.fullmatch(lines[0].strip())
    if not symbol:
        raise ValueError("invalid LTspice SYMBOL")
    key = None
    tokens: dict[str, _Token] = {}
    attributes: dict[str, str] = {}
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
        if name in attributes:
            raise ValueError(f"duplicate LTspice {name}")
        # Accept extensions with a payload, but a bare unknown name could
        # be a truncated record such as "SYMATTR Va".
        if not raw.strip() and name not in _EMPTY_ATTRIBUTES:
            raise ValueError(f"incomplete LTspice SYMATTR {name}")
        attributes[name] = raw
        if name in ("SpiceLine", "SpiceLine2"):
            token = _spice_tolerance(line, number, start)
            if token is None:
                continue
        elif name in ("Value", "Tol"):
            end = _field_end(line, start) if raw else start
            token = _Token(number, start, end, start)
        else:
            continue
        field = "value" if name == "Value" else "tolerance"
        if field in tokens:
            raise ValueError(f"duplicate LTspice {field}")
        tokens[field] = token
    if key is None:
        raise ValueError("LTspice SYMBOL missing InstName")
    return _Symbol(key, symbol.groups(), lines, tokens, attributes)


def _apply_fields(symbol: _Symbol, fields: dict[str, str]) -> list[str]:
    lines = symbol.lines.copy()
    for field, token in symbol.tokens.items():
        line = lines[token.line]
        if field in fields:
            value = fields[field]
            if token.start == token.end and value and not line.endswith((" ", "\t")):
                value = " " + value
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


def _renames(base: dict[str, _Symbol], side: dict[str, _Symbol]) -> dict[str, set[str]]:
    """Find potential replacements, including moves into vacated positions
    and swaps reusing an existing name. Neither signal overrides the other.
    """
    arrivals: dict[tuple[str, str, str], set[str]] = {}
    moved: dict[_Content, set[str]] = {}
    for key, symbol in side.items():
        if key in base and base[key].placement == symbol.placement:
            continue
        arrivals.setdefault(symbol.placement, set()).add(key)
        moved.setdefault(symbol.content(), set()).add(key)

    renamed = {}
    for key, symbol in base.items():
        if key in side and side[key].placement == symbol.placement:
            continue
        candidates = arrivals.get(symbol.placement, set()) | moved.get(
            symbol.content(), set()
        )
        if candidates and candidates != {key}:
            renamed[key] = candidates
            if len(candidates) > 1:
                # This alone requires a conflict. Avoid materializing a
                # quadratic number of matches for identical moved parts.
                break
    return renamed


def _competing_additions(
    old: dict[str, _Symbol],
    left: dict[str, _Symbol],
    right: dict[str, _Symbol],
    agreed: dict[str, str],
) -> Conflict | None:
    """A replacement can change both placement and attributes. Compare the
    tips directly when neither signal links a new block to its source.
    """
    lost_left = old.keys() - left.keys()
    lost_right = old.keys() - right.keys()
    shared = (left.keys() & right.keys()).difference(old, agreed.values())
    if shared and lost_left - lost_right and lost_right - lost_left:
        # Different originals disappeared and both tips claimed a new name.
        # Taking the shared addition once could silently drop a component.
        key = min(lost_left - lost_right)
        return Conflict(key, "InstName", key, min(shared), key)

    missing = (lost_left & lost_right) - agreed.keys()
    if missing:
        additions = [left[k] for k in sorted(left.keys() - old.keys() - right.keys())]
        positions = {s.placement: s.key for s in additions}
        contents = {s.content(): s.key for s in additions}
        # Even two different edits can be replacements for the same lost
        # component when both branches introduce another part of its type.
        lost_types = {old[k].placement[0] for k in missing}
        replacements = {
            s.placement[0]: s.key for s in additions if s.placement[0] in lost_types
        }
        for key in sorted(right.keys() - old.keys() - left.keys()):
            symbol = right[key]
            other = (
                positions.get(symbol.placement)
                or contents.get(symbol.content())
                or replacements.get(symbol.placement[0])
            )
            if other:
                source = ", ".join(sorted(missing))
                return Conflict(source, "InstName", source, other, key)
    return None


def _match_names(
    old: dict[str, _Symbol], left: dict[str, _Symbol], right: dict[str, _Symbol]
) -> tuple[dict[str, str], list[Conflict]]:
    """Align agreed renames only when each destination has a unique source."""
    if old == left or old == right or left == right:
        return {}, []
    ours, theirs = _renames(old, left), _renames(old, right)
    claims: dict[str, set[str]] = {}
    for names in (ours, theirs):
        for source, targets in names.items():
            for target in targets:
                claims.setdefault(target, set()).add(source)

    conflicts = []
    agreed = {}
    for key in sorted(ours.keys() | theirs.keys()):
        a, b = ours.get(key, set()), theirs.get(key, set())
        # Check collisions even if each original survived on the other tip.
        ambiguous = len(a) > 1 or len(b) > 1 or any(
            len(claims[target]) > 1 for target in a | b
        )
        if not ambiguous:
            if a == b:
                target = next(iter(a))
                if target not in old and key not in left and key not in right:
                    agreed[key] = target
                    continue
            elif not a or not b:
                # A reused destination may itself be the edited reference.
                renamed, other = (left, right) if a else (right, left)
                target = next(iter(a or b))
                if (
                    other.get(key) == old[key]
                    and other.get(target) == old.get(target)
                    and (key not in renamed or target in old)
                ):
                    continue
        left_name = key if key in left else None
        right_name = key if key in right else None
        conflicts.append(
            Conflict(
                key, "InstName", key,
                ", ".join(sorted(a)) if a else left_name,
                ", ".join(sorted(b)) if b else right_name,
            )
        )

    if not conflicts:
        competing = _competing_additions(old, left, right, agreed)
        if competing:
            conflicts.append(competing)
    return agreed, conflicts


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
    if ours.placement[0] != theirs.placement[0]:
        # A different symbol type may no longer accept the edited fields.
        raise ValueError("SYMBOL")
    # An exact reconstruction proves that we can safely replay that side's
    # edits onto the other block, including its unmodeled attributes.
    try:
        if _apply_fields(base, theirs.fields()) == theirs.lines:
            return ours
        if _apply_fields(base, ours.fields()) == ours.lines:
            return theirs
    except ValueError:
        # Removing a field with trailing parameters requires a line merge.
        pass
    return None


def _attribute_conflict(base: _Symbol, ours: _Symbol, theirs: _Symbol) -> Conflict | None:
    """Check singleton assignments by name before falling back to lines."""
    for name in sorted(base.attributes | ours.attributes | theirs.attributes):
        before = base.attributes.get(name)
        left = ours.attributes.get(name)
        right = theirs.attributes.get(name)
        if left == right:
            continue
        if left != before and right != before:
            return Conflict(base.key, name, before, left, right)
        if before is not None and (left is None or right is None):
            # A line merge can resurrect a deletion if the other branch
            # moved the same assignment without changing its value.
            kept = theirs if left is None else ours
            common = base.attributes.keys() & kept.attributes.keys()
            original = [k for k in base.attributes if k in common]
            updated = [k for k in kept.attributes if k in common]
            if original.index(name) != updated.index(name):
                return Conflict(base.key, name, before, left, right)
    return None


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


def _valid_sheet_record(keyword: str, line: str) -> bool:
    if keyword in _RECORDS:
        return re.fullmatch(_RECORDS[keyword], line[len(keyword):]) is not None
    # Preserve extension records with an uppercase keyword and payload.
    # A truncated keyword or an orphaned symbol child is not a record.
    return keyword not in _SYMBOL_RECORDS and bool(
        re.fullmatch(r"[A-Z][A-Z0-9_]*[ \t]+\S.*", line)
    )


class LtspiceAdapter(ParseSerializeAdapter):
    id = "ltspice"
    extensions = (".asc",)

    def decode_text(self, data: bytes) -> str:
        return _decode(data)[0]

    def encode_text(self, text: str, like: bytes) -> bytes:
        """Encode merged text in the encoding, BOM and line endings of like.

        like is ours' file, so the merge result always keeps ours' line
        endings. A line-ending conversion made only on theirs (for example
        LF to CRLF) is therefore not carried into the result; the merge
        still succeeds with every other change applied. Convert line endings
        in a separate commit, or with the .gitattributes eol attribute, when
        that matters.
        """
        original, encoding, bom = _decode(like)
        # Git operates on LF for uniform files. Leave mixed endings intact.
        if "\r\n" not in original:
            text = text.replace("\r\n", "\n")
        elif "\n" not in original.replace("\r\n", ""):
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return bom + text.encode(encoding)

    def identity_blocks(self, data: bytes) -> dict[str, bytes]:
        sheet = self.parse(data)
        endings = iter(sheet.endings)
        blocks = {}
        for record in sheet.records:
            if isinstance(record, str):
                next(endings)
            else:
                block = "".join(line + next(endings) for line in record.lines)
                blocks[record.key] = block.encode(sheet.encoding)
        return blocks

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
            keyword = _keyword(line)
            if keyword == "SYMBOL":
                while index < len(lines) and _keyword(lines[index]) in _SYMBOL_RECORDS:
                    index += 1
                symbol = _parse_symbol(lines[start:index])
                if symbol.key in components:
                    raise ValueError(f"duplicate LTspice InstName {symbol.key}")
                components[symbol.key] = symbol.fields()
                records.append(symbol)
            else:
                if line and not _valid_sheet_record(keyword, line):
                    raise ValueError(f"invalid LTspice record on line {index}")
                if keyword == "SHEET":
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
        agreed, conflicts = _match_names(old, left, right)
        if agreed:
            base = base.renamed(agreed)
            old = base.symbols()
        result = super().merge(base, ours, theirs)
        if conflicts:
            return MergeResult(ours, result.conflicts + conflicts)

        # Repeated records on different sheets can give Git a clean match
        # in the wrong section, even when the symbol bytes match exactly.
        if not base.compatible_sheets(ours, theirs):
            return unsafe("ambiguous sheet membership")

        shared = old.keys() & left.keys() & right.keys()
        before = base.layout(shared)
        our_layout = ours.layout(shared)
        their_layout = theirs.layout(shared)
        layout = ours
        needs_text = False
        if their_layout != before and their_layout != our_layout:
            if our_layout != before:
                needs_text = True
            else:
                layout = theirs
        elif their_layout == our_layout and left.keys() <= old.keys():
            # With no local additions, keep incoming insertion points even
            # when a deletion and an addition together rename a component.
            layout = theirs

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
            elif key in result.document.components:
                if key in shared:
                    conflict = _attribute_conflict(old[key], left[key], right[key])
                    if conflict:
                        return MergeResult(ours, result.conflicts + [conflict])
                needs_text = True

        # Check every symbol for identity conflicts before deferring layout
        # or attribute changes. A projection alone cannot be rendered safely.
        if needs_text:
            result.document = _TextMerge(self.id, result.document.components)
            return result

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
        except _MixedLineEndings:
            # The driver can verify a line merge without guessing which
            # terminators to attach to inserted or removed records.
            result.document = _TextMerge(self.id, result.document.components)
            return result
        except ValueError as exc:
            return unsafe(str(exc))
        if checked.components != merged.components:
            return unsafe("inconsistent merge")
        result.document = replace(checked, original=ours.original)
        return result

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        if isinstance(document, _TextMerge):
            raise ValueError("LTspice source records require a text merge")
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
                raise _MixedLineEndings("ambiguous LTspice line endings after resizing")
            body = endings[0].join(output) + endings[-1]
        return sheet.bom + body.encode(sheet.encoding)


ADAPTER = LtspiceAdapter()
