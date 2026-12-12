"""KiCad schematic (``.kicad_sch``) adapter.

Identity is the reference designator on ``property "Reference"``, not a
symbol UUID. Semantic fields are ``value`` and ``footprint``. ``diff`` and
``merge`` use the shared field-level rules. ``render`` splices those fields
back into ``original`` when it is provided, and leaves every other
s-expression byte in place.
"""

from __future__ import annotations

from anygit.adapter import Adapter, Document


class KiCadSchAdapter(Adapter):
    """``.kicad_sch`` s-expression schematics."""

    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def parse(self, data: bytes) -> Document:
        root = _parse_tree(data)
        if _head(root) != "kicad_sch":
            raise ValueError("invalid KiCad schematic: expected kicad_sch")
        components: dict[str, dict[str, str]] = {}
        for symbol in _placed_symbols(root):
            props = _properties(symbol)
            reference = props.get("Reference")
            if reference is None:
                continue
            fields: dict[str, str] = {}
            value = props.get("Value")
            footprint = props.get("Footprint")
            if value is not None:
                fields["value"] = value.value.text or ""
            if footprint is not None:
                fields["footprint"] = footprint.value.text or ""
            components[reference.value.text or ""] = fields
        return Document(format_id=self.id, components=components)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        if original is None:
            return _emit(document)
        root = _parse_tree(original)
        if _head(root) != "kicad_sch":
            raise ValueError("invalid KiCad schematic: expected kicad_sch")
        edits: list[tuple[int, int, bytes]] = []
        seen: set[str] = set()
        for symbol in _placed_symbols(root):
            props = _properties(symbol)
            reference = props.get("Reference")
            if reference is None:
                continue
            key = reference.value.text or ""
            seen.add(key)
            fields = document.components.get(key)
            if fields is None:
                edits.append((symbol.start, symbol.end, b""))
                continue
            _edit_property(edits, symbol, props, "Value", "value", fields)
            _edit_property(edits, symbol, props, "Footprint", "footprint", fields)
        missing = [
            key for key in sorted(document.components) if key not in seen
        ]
        if missing:
            block = b"".join(
                _symbol_bytes(key, document.components[key]) for key in missing
            )
            edits.append((root.end - 1, root.end - 1, block))
        return _apply(original, edits)


ADAPTER = KiCadSchAdapter()


class _Node:
    """One s-expression list or atom, with its span in the source bytes."""

    __slots__ = ("start", "end", "children", "text")

    def __init__(
        self,
        start: int,
        end: int,
        children: list[_Node] | None,
        text: str | None,
    ) -> None:
        self.start = start
        self.end = end
        self.children = children
        self.text = text


class _Property:
    """A ``(property NAME VALUE ...)`` list and its value atom."""

    __slots__ = ("owner", "value")

    def __init__(self, owner: _Node, value: _Node) -> None:
        self.owner = owner
        self.value = value


def _parse_tree(data: bytes) -> _Node:
    length = len(data)
    index = 0

    def skip_ws() -> None:
        nonlocal index
        while index < length and data[index] in b" \t\r\n":
            index += 1

    def parse_node() -> _Node:
        nonlocal index
        skip_ws()
        if index >= length:
            raise ValueError("invalid KiCad schematic: unexpected end")
        if data[index] == ord("("):
            start = index
            index += 1
            children: list[_Node] = []
            while True:
                skip_ws()
                if index >= length:
                    raise ValueError("invalid KiCad schematic: unclosed list")
                if data[index] == ord(")"):
                    index += 1
                    return _Node(start, index, children, None)
                children.append(parse_node())
        if data[index] == ord('"'):
            return _parse_string(data, index)

        start = index
        while index < length and data[index] not in b" \t\r\n()\"":
            index += 1
        if start == index:
            raise ValueError(
                f"invalid KiCad schematic: unexpected byte {data[index]!r}"
            )
        text = data[start:index].decode("utf-8")
        return _Node(start, index, None, text)

    def _parse_string(source: bytes, start: int) -> _Node:
        nonlocal index
        index = start + 1
        chars = bytearray()
        while index < length:
            current = source[index]
            if current == ord("\\"):
                index += 1
                if index >= length:
                    raise ValueError("invalid KiCad schematic: truncated string")
                escaped = source[index]
                if escaped == ord("n"):
                    chars.extend(b"\n")
                elif escaped == ord("r"):
                    chars.extend(b"\r")
                elif escaped == ord("t"):
                    chars.extend(b"\t")
                else:
                    chars.append(escaped)
                index += 1
                continue
            if current == ord('"'):
                index += 1
                text = chars.decode("utf-8")
                return _Node(start, index, None, text)
            chars.append(current)
            index += 1
        raise ValueError("invalid KiCad schematic: unclosed string")

    skip_ws()
    if index >= length:
        raise ValueError("invalid KiCad schematic: empty file")
    root = parse_node()
    skip_ws()
    if index != length:
        raise ValueError("invalid KiCad schematic: trailing data")
    return root


def _head(node: _Node) -> str | None:
    if not node.children:
        return None
    first = node.children[0]
    if first.children is not None:
        return None
    return first.text


def _placed_symbols(root: _Node) -> list[_Node]:
    """Symbol instances that are direct children of the schematic.

    Library symbols live under ``lib_symbols`` and are not components.
    Their reference text is the designator prefix (``R``), not ``R12``.
    """
    if root.children is None:
        return []
    symbols: list[_Node] = []
    for child in root.children:
        if child.children is not None and _head(child) == "symbol":
            symbols.append(child)
    return symbols


def _properties(symbol: _Node) -> dict[str, _Property]:
    found: dict[str, _Property] = {}
    if symbol.children is None:
        return found
    for child in symbol.children:
        if child.children is None or _head(child) != "property":
            continue
        parts = child.children
        if len(parts) < 3:
            continue
        name = parts[1]
        value = parts[2]
        if (
            name.children is not None
            or value.children is not None
            or name.text is None
            or value.text is None
        ):
            continue
        found[name.text] = _Property(child, value)
    return found


def _edit_property(
    edits: list[tuple[int, int, bytes]],
    symbol: _Node,
    props: dict[str, _Property],
    kicad_name: str,
    field: str,
    fields: dict[str, str],
) -> None:
    current = props.get(kicad_name)
    if field not in fields:
        if current is not None:
            edits.append((current.owner.start, current.owner.end, b""))
        return
    if current is None:
        insert = b"\n" + _property_bytes(kicad_name, fields[field], "    ")
        edits.append((symbol.end - 1, symbol.end - 1, insert))
        return
    if current.value.text != fields[field]:
        edits.append((current.value.start, current.value.end, _quote(fields[field])))


def _apply(data: bytes, edits: list[tuple[int, int, bytes]]) -> bytes:
    ordered = sorted(edits, key=lambda item: (item[0], item[1]))
    out = bytearray()
    cursor = 0
    for start, end, replacement in ordered:
        if start < cursor or end < start or end > len(data):
            raise ValueError("invalid KiCad schematic: overlapping edit")
        out.extend(data[cursor:start])
        out.extend(replacement)
        cursor = end
    out.extend(data[cursor:])
    return bytes(out)


def _quote(value: str) -> bytes:
    return _quote_text(value).encode("utf-8")


def _quote_text(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return '"' + escaped + '"'


def _property_bytes(name: str, value: str, indent: str) -> bytes:
    text = (
        f'{indent}(property "{name}" {_quote_text(value)}\n'
        f"{indent}  (effects (font (size 1.27 1.27)))\n"
        f"{indent})"
    )
    return text.encode("utf-8")


def _symbol_bytes(reference: str, fields: dict[str, str]) -> bytes:
    lines = [
        "  (symbol",
        '    (lib_id "Device:R")',
        "    (at 0 0 0)",
        "    (unit 1)",
        f'    (property "Reference" {_quote_text(reference)}',
        "      (effects (font (size 1.27 1.27)))",
        "    )",
    ]
    text = "\n".join(lines)
    chunks = ["\n" + text + "\n"]
    if "value" in fields:
        chunks.append(_property_bytes("Value", fields["value"], "    ").decode("utf-8"))
        chunks.append("\n")
    if "footprint" in fields:
        chunks.append(
            _property_bytes("Footprint", fields["footprint"], "    ").decode("utf-8")
        )
        chunks.append("\n")
    chunks.append("  )")
    return "".join(chunks).encode("utf-8")


def _emit(document: Document) -> bytes:
    parts = [
        "(kicad_sch",
        "  (version 20231120)",
        '  (generator "anygit")',
        '  (uuid "00000000-0000-0000-0000-000000000001")',
        '  (paper "A4")',
        "  (lib_symbols)",
    ]
    body = "\n".join(parts).encode("utf-8")
    symbols = b"".join(
        _symbol_bytes(key, document.components[key])
        for key in sorted(document.components)
    )
    return body + symbols + b"\n)\n"
