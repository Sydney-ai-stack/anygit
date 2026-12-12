"""KiCad schematic adapter with UUID identity and source-preserving edits.

Parsed documents retain their own source spans. A merge can therefore copy
whole incoming symbols and their embedded library definitions, while field
edits on existing symbols normally touch only the value atoms.
"""

from __future__ import annotations

from codecs import BOM_UTF8
from collections import Counter
from dataclasses import dataclass, field, replace

from anygit.adapter import Adapter, Conflict, Document, FieldChange, MergeResult

_FIELDS = {"Reference": "reference", "Value": "value", "Footprint": "footprint"}
_Edit = tuple[int, int, bytes]


@dataclass(slots=True)
class _Node:
    """Compare s-expressions by content, ignoring whitespace and byte offsets."""

    start: int = field(compare=False)
    end: int = field(compare=False)
    children: list[_Node] | None
    text: str | None
    quoted: bool = False


@dataclass
class _Symbol:
    node: _Node
    properties: dict[str, _Node]
    library_name: str | None

    def fields(self) -> dict[str, str]:
        return {name: _atom(prop, 2) for name, prop in self.properties.items()}

    def layout(self) -> list[_Node]:
        """Everything except the editable atoms, including instance paths."""
        properties = {node.start for node in self.properties.values()}
        return [
            replace(child, children=child.children[:2] + child.children[3:])
            if child.start in properties and child.children
            else child
            for child in self.node.children or []
        ]


@dataclass(kw_only=True)
class _Schematic(Document):
    data: bytes
    root: _Node
    symbols: dict[str, _Symbol]
    library: _Node | None
    definitions: dict[str, _Node]
    # The merged source already includes the splices against this original.
    merged_from: bytes | None = None

    def other_items(self) -> list[_Node]:
        return [
            node for node in self.root.children or []
            if _head(node) not in ("symbol", "lib_symbols")
        ]


class KiCadSchAdapter(Adapter):
    """``.kicad_sch`` s-expression schematics."""

    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def parse(self, data: bytes) -> _Schematic:
        root = _parse_tree(data)
        if _head(root) != "kicad_sch":
            raise ValueError("invalid KiCad schematic: expected kicad_sch")
        assert root.children
        if any(not _head(item) for item in root.children[1:]):
            raise ValueError("invalid KiCad schematic item")

        library = _single(root, "lib_symbols")
        definitions: dict[str, _Node] = {}
        if library is not None:
            for node in (library.children or [])[1:]:
                if _head(node) != "symbol":
                    raise ValueError("invalid KiCad library symbol")
                name = _atom(node, 1)
                if not name or name in definitions:
                    raise ValueError(f"invalid or duplicate KiCad library name: {name}")
                definitions[name] = node

        symbols: dict[str, _Symbol] = {}
        components: dict[str, dict[str, str]] = {}
        fallback: set[str] = set()
        refs: Counter[str] = Counter()
        for node in _children(root, "symbol"):
            lib_id = _identifier(node, "lib_id")
            name = _identifier(node, "lib_name") or lib_id
            symbol = _Symbol(node, _properties(node), name)
            fields = symbol.fields()
            ref = fields.get("reference")
            if not ref or not ref.strip():
                raise ValueError("invalid KiCad symbol: missing Reference")
            refs[ref] += 1
            key = _identifier(node, "uuid")
            if key is None:
                fallback.add(ref)
                key = f"ref:{ref}"
            elif key.startswith("ref:"):
                raise ValueError("invalid KiCad symbol uuid")
            if key in symbols:
                raise ValueError(f"duplicate KiCad symbol identity: {key}")
            symbols[key] = symbol
            components[key] = fields
        if any(refs[ref] != 1 for ref in fallback):
            raise ValueError("ambiguous KiCad reference without uuid")
        return _Schematic(
            format_id=self.id,
            components=components,
            data=data,
            root=root,
            symbols=symbols,
            library=library,
            definitions=definitions,
        )

    def diff(self, before: Document, after: Document) -> list[FieldChange]:
        labels = _labels(before, after)
        changes = [
            replace(change, key=labels[change.key])
            for change in super().diff(before, after)
        ]
        return sorted(changes, key=lambda change: (change.key, change.field))

    def merge(self, base: Document, ours: Document, theirs: Document) -> MergeResult:
        if not (
            isinstance(base, _Schematic)
            and isinstance(ours, _Schematic)
            and isinstance(theirs, _Schematic)
        ):
            return _unsafe(ours, "missing schematic source")
        result = super().merge(base, ours, theirs)
        if result.conflicts:
            labels = _labels(base, theirs, ours)
            conflicts = [
                replace(conflict, key=labels[conflict.key])
                for conflict in result.conflicts
            ]
            return MergeResult(ours, conflicts)
        try:
            incoming = _incoming_symbols(base, ours, theirs)
            data = _splice(ours, result.document.components, theirs, incoming)
            merged = self.parse(data)
            if merged.components != result.document.components:
                return _unsafe(ours, "rendered symbols differ from merge")
            _check_preserved(base, ours, merged)
            _check_preserved(base, theirs, merged)
            merged.merged_from = ours.data
            return MergeResult(merged, [])
        except ValueError as exc:
            # The current driver renders even on conflict. Keep ours intact.
            return _unsafe(ours, str(exc))

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        source = document if isinstance(document, _Schematic) else None
        if source and original in (None, source.data, source.merged_from):
            template = source
        elif original is not None:
            template = self.parse(original)
        else:
            raise ValueError("rendering a KiCad schematic requires source bytes")
        return _splice(template, document.components, source, set())


ADAPTER = KiCadSchAdapter()


def _labels(*documents: Document) -> dict[str, str]:
    """Use short display names unless different UUIDs share a designator."""
    labels: dict[str, str] = {}
    identities: dict[str, set[str]] = {}
    for document in documents:
        for key, fields in document.components.items():
            ref = fields.get("reference", key)
            labels[key] = ref
            identities.setdefault(ref, set()).add(key)
    return {
        key: ref if len(identities[ref]) == 1 else f"{ref} [{key}]"
        for key, ref in labels.items()
    }


def _unsafe(ours: Document, reason: str) -> MergeResult:
    return MergeResult(ours, [Conflict("kicad_sch", reason, None, None, None)])


def _incoming_symbols(
    base: _Schematic, ours: _Schematic, theirs: _Schematic
) -> set[str]:
    """Select whole incoming blocks when their unmodeled contents changed.

    Root items stay in our template. Library additions are checked separately
    when copying the symbols that need them. Anything else must already be
    represented in ours or the caller needs a text merge.
    """
    if theirs.other_items() not in (base.other_items(), ours.other_items()):
        raise ValueError("unmerged schematic items")
    incoming: set[str] = set()
    for key in sorted(base.symbols.keys() | theirs.symbols.keys()):
        old = base.symbols.get(key)
        current = ours.symbols.get(key)
        new = theirs.symbols.get(key)
        if old is None:
            assert new is not None
            if current is not None and current.node != new.node:
                raise ValueError(f"different additions for {key}")
        elif current is None or new is None:
            other = current or new
            if other and other.node != old.node:
                raise ValueError(f"deleted and modified symbol {key}")
        elif new.node != old.node and new.node != current.node:
            before = old.layout()
            left = current.layout()
            right = new.layout()
            # A reference alone cannot distinguish a move from a swap of
            # two designators. Never transfer an edit across that ambiguity.
            if key.startswith("ref:") and current.node != old.node and left != right:
                raise ValueError(f"ambiguous edits without uuid for {key}")
            if right != before and right != left:
                if left != before:
                    raise ValueError(f"conflicting symbol layout for {key}")
                incoming.add(key)
    return incoming


def _check_preserved(base: _Schematic, side: _Schematic, merged: _Schematic) -> None:
    """Verify that implicit library and instance edits respect explicit changes."""
    if bool(side.library) not in (bool(base.library), bool(merged.library)):
        raise ValueError("unmerged lib_symbols section")
    for name in sorted(base.definitions.keys() | side.definitions.keys()):
        entry = side.definitions.get(name)
        if entry != base.definitions.get(name) and entry != merged.definitions.get(name):
            raise ValueError(f"unmerged library definition {name}")

    for key, symbol in side.symbols.items():
        if key not in base.symbols or key not in merged.symbols:
            continue
        if _atom(symbol.properties["reference"], 2) == merged.components[key]["reference"]:
            continue
        instances = _children(symbol.node, "instances")
        before = _children(base.symbols[key].node, "instances")
        after = _children(merged.symbols[key].node, "instances")
        if instances not in (before, after):
            raise ValueError(f"conflicting instance re-annotation for {key}")


def _splice(
    template: _Schematic,
    components: dict[str, dict[str, str]],
    donor: _Schematic | None,
    incoming: set[str],
) -> bytes:
    edits: list[_Edit] = []
    newline = b"\r\n" if b"\r\n" in template.data else b"\n"
    for key, symbol in template.symbols.items():
        fields = components.get(key)
        if fields is None:
            edits.append((symbol.node.start, symbol.node.end, b""))
        elif key not in incoming:
            edits.extend(_field_edits(symbol, fields, newline))

    missing = components.keys() - template.symbols.keys()
    if missing or incoming:
        if not incoming.issubset(components):
            raise ValueError("deleted and modified KiCad symbol")
        required = missing | incoming
        if donor is None or not required.issubset(donor.symbols):
            raise ValueError("cannot create a KiCad symbol without its source block")
        _copy_definitions(template, donor, required, edits, newline)
        additions = []
        for key, symbol in donor.symbols.items():
            if key not in required:
                continue
            node = symbol.node
            block = donor.data[node.start:node.end]
            changes = _field_edits(symbol, components[key], newline)
            if changes:
                relative = [(a - node.start, b - node.start, v) for a, b, v in changes]
                block = _apply(block, relative)
            block = _with_newlines(block, newline)
            if key in incoming:
                old = template.symbols[key].node
                edits.append((old.start, old.end, block))
            else:
                additions.append(block)
        if additions:
            edits.append(_insert(template.root, additions, newline, b"  "))
    return _apply(template.data, edits)


def _copy_definitions(
    template: _Schematic,
    donor: _Schematic,
    keys: set[str],
    edits: list[_Edit],
    newline: bytes,
) -> None:
    needed: set[str] = set()
    for key in sorted(keys):
        name = donor.symbols[key].library_name
        if key in template.symbols and template.symbols[key].library_name == name:
            continue
        if name is None:
            raise ValueError(f"missing library id for {key}")
        needed.add(name)

    copied: set[str] = set()
    for name in sorted(needed):
        existing = template.definitions.get(name)
        source = donor.definitions.get(name)
        definition = existing or source
        if definition is None:
            raise ValueError(f"missing library definition {name}")
        if _single(definition, "extends") is not None:
            raise ValueError(f"unsupported inherited library definition {name}")
        if existing is None:
            copied.add(name)
        elif source is not None and existing != source:
            raise ValueError(f"incompatible library definition {name}")

    if not copied:
        return
    blocks = []
    for name, definition in donor.definitions.items():
        if name in copied:
            block = donor.data[definition.start:definition.end]
            blocks.append(_with_newlines(block, newline))
    if template.library is not None:
        edits.append(_insert(template.library, blocks, newline, b"    "))
    else:
        body = (newline + b"    ").join(blocks)
        group = b"(lib_symbols" + newline + b"    " + body + newline + b"  )"
        if template.symbols:
            pos = next(iter(template.symbols.values())).node.start
            edits.append((pos, pos, group + newline + b"  "))
        else:
            edits.append(_insert(template.root, [group], newline, b"  "))


def _insert(parent: _Node, blocks: list[bytes], newline: bytes, indent: bytes) -> _Edit:
    assert parent.children
    start = parent.children[-1].end
    return start, start, b"".join(newline + indent + block for block in blocks)


def _with_newlines(data: bytes, newline: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\n", newline)


def _field_edits(
    symbol: _Symbol, fields: dict[str, str], newline: bytes
) -> list[_Edit]:
    if not fields.get("reference"):
        raise ValueError("missing KiCad symbol reference")
    edits: list[_Edit] = []
    for name, field_name in _FIELDS.items():
        prop = symbol.properties.get(field_name)
        value = fields.get(field_name)
        if prop is None:
            if value is not None:
                block = b'(property "' + name.encode() + b'" ' + _quote(value) + b')'
                edits.append(_insert(symbol.node, [block], newline, b"    "))
        elif value is None:
            edits.append((prop.start, prop.end, b""))
        elif _atom(prop, 2) != value:
            assert prop.children
            atom = prop.children[2]
            edits.append((atom.start, atom.end, _quote(value)))
            if field_name == "reference":
                edits.extend(_rename_instance(symbol, atom.text, value))
    return edits


def _rename_instance(symbol: _Symbol, old: str | None, new: str) -> list[_Edit]:
    """Keep a single matching instance in sync without guessing a sheet path."""
    references = [
        ref
        for instances in _children(symbol.node, "instances")
        for project in _children(instances, "project")
        for path in _children(project, "path")
        for ref in _children(path, "reference")
    ]
    if any(_atom(ref, 1) == old for ref in references):
        if len(references) != 1:
            raise ValueError("ambiguous KiCad instance re-annotation")
        assert references[0].children
        atom = references[0].children[1]
        return [(atom.start, atom.end, _quote(new))]
    return []


def _apply(data: bytes, edits: list[_Edit]) -> bytes:
    if not edits:
        return data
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
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\0", "\\x00")
    )
    return ('"' + escaped + '"').encode("utf-8")


def _head(node: _Node) -> str | None:
    if not node.children or node.children[0].quoted:
        return None
    return node.children[0].text


def _children(node: _Node, head: str) -> list[_Node]:
    return [child for child in node.children or [] if _head(child) == head]


def _single(node: _Node, head: str) -> _Node | None:
    children = _children(node, head)
    if len(children) > 1:
        raise ValueError(f"duplicate KiCad {head}")
    return children[0] if children else None


def _atom(node: _Node, index: int) -> str:
    parts = node.children
    if not parts or len(parts) <= index or parts[index].text is None:
        raise ValueError(f"invalid KiCad {_head(node)}")
    return parts[index].text


def _identifier(node: _Node, name: str) -> str | None:
    child = _single(node, name)
    if child is None:
        return None
    value = _atom(child, 1)
    if not value.strip() or not child.children or len(child.children) != 2:
        raise ValueError(f"invalid KiCad {name}")
    return value


def _properties(symbol: _Node) -> dict[str, _Node]:
    found: dict[str, _Node] = {}
    for child in _children(symbol, "property"):
        name = _atom(child, 1)
        _atom(child, 2)
        if name in _FIELDS:
            key = _FIELDS[name]
            if key in found:
                raise ValueError(f"duplicate KiCad property {name}")
            found[key] = child
    return found


_ESCAPES = {
    ord("n"): ord("\n"),
    ord("r"): ord("\r"),
    ord("t"): ord("\t"),
    ord('"'): ord('"'),
    ord("\\"): ord("\\"),
}
_OCTAL = b"01234567"
_HEX = b"0123456789abcdefABCDEF"


def _parse_string(data: bytes, start: int) -> _Node:
    index = start + 1
    chars = bytearray()
    while index < len(data):
        current = data[index]
        index += 1
        if current == ord('"'):
            return _Node(start, index, None, chars.decode("utf-8"), quoted=True)
        if current != ord("\\"):
            chars.append(current)
            continue
        if index == len(data):
            raise ValueError("invalid KiCad schematic: truncated escape")
        escaped = data[index]
        if escaped in _ESCAPES:
            chars.append(_ESCAPES[escaped])
            index += 1
        elif escaped == ord("x"):
            digits = data[index + 1:index + 3]
            if len(digits) != 2 or any(c not in _HEX for c in digits):
                raise ValueError("invalid KiCad hexadecimal escape")
            chars.append(int(digits, 16))
            index += 3
        elif escaped in _OCTAL:
            first = index
            while index < min(len(data), first + 3) and data[index] in _OCTAL:
                index += 1
            chars.append(int(data[first:index], 8))
        else:
            raise ValueError("unsupported KiCad string escape")
    raise ValueError("invalid KiCad schematic: unclosed string")


def _parse_tree(data: bytes) -> _Node:
    # Keep byte offsets relative to the original, including the BOM.
    index = len(BOM_UTF8) if data.startswith(BOM_UTF8) else 0
    length = len(data)
    if b"\0" in data:
        raise ValueError("invalid KiCad schematic: NUL byte")

    def skip_ws() -> None:
        nonlocal index
        while index < length and data[index] in b" \t\r\n":
            index += 1

    def parse_node(depth: int) -> _Node:
        nonlocal index
        if depth > 128:
            raise ValueError("invalid KiCad schematic: nesting too deep")
        start = index
        if data[index] == ord("("):
            index += 1
            children: list[_Node] = []
            while True:
                skip_ws()
                if index >= length:
                    raise ValueError("invalid KiCad schematic: unclosed list")
                if data[index] == ord(")"):
                    index += 1
                    return _Node(start, index, children, None)
                children.append(parse_node(depth + 1))
        if data[index] == ord('"'):
            string = _parse_string(data, index)
            index = string.end
            return string
        while index < length and data[index] not in b" \t\r\n()\"":
            index += 1
        if start == index:
            raise ValueError(
                f"invalid KiCad schematic: unexpected byte {data[index]!r}"
            )
        return _Node(start, index, None, data[start:index].decode("utf-8"))

    skip_ws()
    if index >= length:
        raise ValueError("invalid KiCad schematic: empty file")
    root = parse_node(0)
    skip_ws()
    if index != length:
        raise ValueError("invalid KiCad schematic: trailing data")
    return root
