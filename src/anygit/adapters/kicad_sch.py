"""KiCad schematic adapter with UUID identity and source-preserving edits.

Parsed documents retain their own source spans. A merge can therefore copy
whole incoming symbols and their embedded library definitions, while field
edits on existing symbols normally touch only the value atoms.
"""

from __future__ import annotations

from codecs import BOM_UTF8
from collections import Counter
from dataclasses import dataclass, field, replace
from graphlib import TopologicalSorter
from typing import TypeVar

from anygit.adapter import Adapter, Conflict, Document, FieldChange, MergeResult

_FIELDS = {"Reference": "reference", "Value": "value", "Footprint": "footprint"}
_DRAWINGS = {
    "arc", "bus", "bus_entry", "circle", "global_label", "hierarchical_label",
    "image", "junction", "label", "no_connect", "polyline", "rectangle",
    "rule_area", "sheet", "table", "text", "text_box", "wire",
}
_Edit = tuple[int, int, bytes]
_Key = TypeVar("_Key")
_Value = TypeVar("_Value")
_Scope = tuple[str, str]  # project, sheet path
_Annotation = tuple[str, str]  # unit, reference
_Assignment = tuple[str, str, str, str]  # project, sheet path, unit, reference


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

    def annotations(self) -> dict[_Scope, _Annotation]:
        """Instance references belong to their own project and sheet path."""
        ref = _atom(self.properties["reference"], 2)
        unit = _identifier(self.node, "unit") or "1"
        result: dict[_Scope, _Annotation] = {}
        for instances in _children(self.node, "instances"):
            for project in _children(instances, "project"):
                for path in _children(project, "path"):
                    scope = _atom(project, 1), _atom(path, 1)
                    if scope in result:
                        raise ValueError(f"duplicate KiCad instance path {scope}")
                    result[scope] = (
                        _identifier(path, "unit") or unit,
                        _identifier(path, "reference") or ref,
                    )
        return result or {("", ""): (unit, ref)}

    def named_children(self) -> dict[tuple[str, str], _Node]:
        """Include unmodeled properties (e.g. Datasheet), effects and pins."""
        result: dict[tuple[str, str], _Node] = {}
        for child in self.node.children or []:
            head = _head(child)
            if head == "property":
                name = _atom(child, 1)
            elif head == "pin":
                name = _identifier(child, "uuid") or _atom(child, 1)
            elif head in ("lib_id", "lib_name", "unit"):
                name = ""
            else:
                continue
            if (head, name) in result:
                raise ValueError(f"duplicate KiCad {head} {name}")
            result[head, name] = child
        return result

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
    legacy_instances: dict[tuple[str, str], _Node]
    objects: dict[str, tuple[int, _Node]]
    anonymous_drawings: list[_Node]
    uuid_owners: dict[str, str]
    # The merged source already includes the splices against this original.
    merged_from: bytes | None = None

    def uuid_nodes(self) -> dict[str, _Node]:
        """Non-symbol objects keyed independently of their order in the file."""
        return {key: node for key, (_, node) in self.objects.items()}

    def other_items(self) -> list[_Node]:
        return [
            node for node in self.root.children or []
            if _head(node) not in ("symbol", "lib_symbols")
        ]


class KiCadSchAdapter(Adapter):
    """``.kicad_sch`` s-expression schematics."""

    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def decode_text(self, data: bytes) -> str:
        return data.decode("utf-8-sig")

    def encode_text(self, text: str, like: bytes) -> bytes:
        data = text.encode("utf-8")
        # Preserve mixed line endings as supplied.
        if b"\n" not in like and b"\r" in like:
            data = _with_newlines(data, b"\r")
        elif b"\r\n" not in like:
            data = _with_newlines(data, b"\n")
        elif b"\n" not in like.replace(b"\r\n", b""):
            data = _with_newlines(data, b"\r\n")
        return BOM_UTF8 + data if like.startswith(BOM_UTF8) else data

    def identity_blocks(self, data: bytes) -> dict[str, bytes]:
        """Return the original placed symbols, including pins and instances."""
        schematic = self.parse(data)
        return {
            key: data[symbol.node.start:symbol.node.end]
            for key, symbol in schematic.symbols.items()
        }

    def validate_merge(
        self, base: bytes, ours: bytes, theirs: bytes, merged: bytes, side: int | None
    ) -> bool:
        """Check a clean candidate or a complete choice of Git's conflict hunks."""
        try:
            inputs = self.parse(base), self.parse(ours), self.parse(theirs)
            actual = self.parse(merged)
            # A field dispute can short-circuit the normal splice checks.
            # A hunk choice must also be safe for unrelated placements.
            _incoming_symbols(*inputs)
            _check_references(*inputs, actual)
            # A field dispute skips merge()'s instance checks; redo them here.
            _check_instances(*inputs)
            _check_instances(inputs[0], inputs[2], inputs[1])
            # Divergent moves to different parents need a whole-file choice,
            # including when Git already marked an unrelated field dispute.
            owners = _resolve(*(s.uuid_owners for s in inputs))
            if actual.uuid_owners != owners:
                return False
            definitions = _resolve(*(s.definitions for s in inputs), side)
            if actual.definitions != definitions:
                return False
            # A type conversion may remove the only clue to an anonymous
            # drawing's identity. Require one unambiguous source sequence.
            old, left, right = (s.anonymous_drawings for s in inputs)
            if left != old and right != old and left != right:
                return False
            if actual.anonymous_drawings != (right if left == old else left):
                return False
            objects = [s.uuid_nodes() for s in inputs]
            merged_objects = actual.uuid_nodes()
            for key in set().union(*objects, merged_objects):
                parts = (nodes.get(key) for nodes in objects)
                if not _object_merged(*parts, merged_objects.get(key), side):
                    return False
            for key in set().union(*(s.symbols for s in (*inputs, actual))):
                symbol = actual.symbols.get(key)
                if symbol is None or any(key not in s.symbols for s in inputs):
                    # Additions and deletions must keep the whole chosen block.
                    blocks = [
                        {key: s.symbols[key].node} if key in s.symbols else {}
                        for s in inputs
                    ]
                    chosen = _resolve(*blocks, side).get(key)
                    if chosen != (symbol.node if symbol else None):
                        return False
                    continue
                parts = [s.symbols[key] for s in inputs]
                children = _resolve(*(p.named_children() for p in parts), side)
                if symbol.named_children() != children:
                    return False
                paths = _resolve(*(p.annotations() for p in parts), side)
                if symbol.annotations() != paths:
                    return False
            return True
        except ValueError:
            return False

    def parse(self, data: bytes) -> _Schematic:
        root = _parse_tree(data)
        if _head(root) != "kicad_sch":
            raise ValueError("invalid KiCad schematic: expected kicad_sch")
        assert root.children
        if any(not _head(item) for item in root.children[1:]):
            raise ValueError("invalid KiCad schematic item")
        _check_bus_aliases(root)

        # A sheet or label can move past a symbol without changing its order
        # relative to other labels. Retain the position among *all* siblings.
        objects: dict[str, tuple[int, _Node]] = {}
        anonymous_drawings = []
        for index, item in enumerate(root.children[1:]):
            if _head(item) == "table":
                _check_table(item)
            uuid = _object_key(item)
            if uuid is not None:
                if uuid in objects:
                    raise ValueError(f"duplicate KiCad object uuid: {uuid}")
                objects[uuid] = (index, item)
            elif _head(item) in _DRAWINGS:
                anonymous_drawings.append(item)

        # Old schematics store annotations outside placed symbol blocks.
        # The same symbol can occur under several different sheet paths.
        legacy_instances: dict[tuple[str, str], _Node] = {}
        for group in ("symbol_instances", "sheet_instances"):
            instances = _single(root, group)
            if instances is None:
                continue
            for path in _children(instances, "path"):
                identity = group, _atom(path, 1)
                if identity in legacy_instances:
                    raise ValueError(f"duplicate KiCad instance path {identity}")
                legacy_instances[identity] = path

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
            # The driver also parses text-merged candidates. Two insertions
            # of the same path must fail even if the annotations are equal.
            symbol.annotations()
            refs[ref] += 1
            key = _identifier(node, "uuid")
            if key is None:
                fallback.add(ref)
                key = f"ref:{ref}"
            elif key.startswith("ref:"):
                raise ValueError("invalid KiCad symbol uuid")
            if key in symbols or key in objects:
                raise ValueError(f"duplicate KiCad symbol identity: {key}")
            symbols[key] = symbol
            components[key] = fields
        if any(refs[ref] != 1 for ref in fallback):
            raise ValueError("ambiguous KiCad reference without uuid")
        uuid_owners = _uuid_owners(root)
        _check_groups(root, uuid_owners)
        return _Schematic(
            format_id=self.id,
            components=components,
            data=data,
            root=root,
            symbols=symbols,
            library=library,
            definitions=definitions,
            legacy_instances=legacy_instances,
            objects=objects,
            anonymous_drawings=anonymous_drawings,
            uuid_owners=uuid_owners,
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
                replace(conflict, key=_ConflictKey(conflict.key, labels[conflict.key]))
                for conflict in result.conflicts
            ]
            return MergeResult(ours, conflicts)
        try:
            if not hasattr(Adapter, "validate_merge"):
                _guard_text_fallback(base, ours, theirs)
            _check_references(base, ours, theirs, result.document)
            _check_instances(base, ours, theirs)
            _check_instances(base, theirs, ours)
            incoming = _incoming_symbols(base, ours, theirs)
            if incoming is None or theirs.other_items() not in (
                base.other_items(), ours.other_items()
            ):
                # The field merge still validates the driver's text merge.
                return result
            data = _splice(ours, result.document.components, theirs, incoming)
            merged = self.parse(data)
            _check_references(base, ours, theirs, merged)
            if merged.components != result.document.components:
                return _unsafe(ours, "rendered symbols differ from merge")
            if not _library_preserved(base, theirs, merged):
                return result
            merged.merged_from = ours.data
            return MergeResult(merged, [])
        except ValueError as exc:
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


class _ConflictKey(str):
    """Equal to the component key, but displayed as its reference designator.

    The driver looks a conflict's component up by key to check that Git's
    hunks contain the dispute, so it can keep focused conflict markers.
    """

    label: str

    def __new__(cls, key: str, label: str) -> _ConflictKey:
        result = super().__new__(cls, key)
        result.label = label
        return result

    def __str__(self) -> str:
        return self.label

    def __format__(self, spec: str) -> str:
        return format(self.label, spec)

    def __reduce_ex__(self, protocol: int) -> tuple[type[_ConflictKey], tuple[str, str]]:
        # Protocols 0 and 1 otherwise use the display label as the raw key.
        return type(self), (str.__str__(self), self.label)


def _unsafe(ours: Document, reason: str) -> MergeResult:
    return MergeResult(ours, [Conflict("kicad_sch", reason, None, None, None)])


def _alias_name(alias: _Node) -> str:
    name = _atom(alias, 1).strip()
    if not name:
        raise ValueError("empty KiCad bus alias")
    return name


def _members(node: _Node) -> list[str]:
    return [
        _atom(members, i)
        for members in _children(node, "members")
        for i in range(1, len(members.children or []))
    ]


def _check_bus_aliases(root: _Node) -> None:
    """A member naming another alias expands it. Ordinary nets are leaves."""
    dependencies = TopologicalSorter()
    for alias in _children(root, "bus_alias"):
        name = _alias_name(alias)
        for member in _members(alias):
            dependencies.add(name, member.strip())
    # CycleError is a ValueError, so both clean and hunk validation fail.
    dependencies.prepare()


def _check_groups(root: _Node, uuid_owners: dict[str, str]) -> None:
    """Groups may nest, but each member must exist and have one parent."""
    grouped: set[str] = set()
    nesting = TopologicalSorter()
    for group in _children(root, "group"):
        uuid = _identifier(group, "uuid")
        for name in _members(group):
            member = name.lower()
            if member not in uuid_owners or member in grouped:
                raise ValueError(f"missing or multiply grouped KiCad item: {member}")
            grouped.add(member)
            if uuid is not None:
                nesting.add(uuid.lower(), member)
    nesting.prepare()


def _object_key(item: _Node) -> str | None:
    """Identify a schematic object by its own UUID, else by a nested one.

    KiCad keeps a rule area's UUID in its polyline and a table's in its
    cells. A nested UUID moves with its block, so a reorder on one side
    cannot carry the other side's edit onto a sibling unnoticed.
    """
    head = _head(item)
    if head in ("symbol", "lib_symbols"):
        return None
    if head == "bus_alias":
        # Aliases have no UUID; KiCad resolves them by name, so must we.
        return f"bus_alias:{_alias_name(item)}"
    if head == "net_chain":
        return f"net_chain:{_atom(item, 1)}"
    uuid = _identifier(item, "uuid")
    if uuid is not None:
        return uuid
    nested = _nested_uuid(item)
    return None if nested is None else f"{head}:{nested}"


def _nested_uuid(node: _Node) -> str | None:
    for child in node.children or []:
        if child.children:
            found = _identifier(child, "uuid") or _nested_uuid(child)
            if found is not None:
                return found
    return None


def _object_merged(
    before: _Node | None,
    left: _Node | None,
    right: _Node | None,
    merged: _Node | None,
    side: int | None,
) -> bool:
    """Check one object, or each child of an object both sides edited."""
    if left == right or right == before:
        return merged == left
    if left == before:
        return merged == right
    if len({_head(n) for n in (before, left, right, merged) if n is not None}) > 1:
        # A hunk can select the original graphic while deleting the wires
        # replaced by the other side's conversion. Require full markers.
        return False
    if before is None or left is None or right is None or merged is None:
        # Divergent additions, or a deletion versus an edit.
        return side is not None and merged == (left, right)[side]
    inputs = before, left, right
    # Resolve coupled edits even for a hunk choice. Picking just the pins
    # can leave the other branch's wire moves outside the markers.
    if _constraints(merged) != _resolve(*map(_constraints, inputs)):
        return False
    expected = _resolve(*map(_parts, inputs), side)
    return _parts(merged) == expected


def _constraints(node: _Node) -> dict[str, tuple[_Node, ...]]:
    """Keep coupled geometry together in addition to checking each UUID.

    A sheet rename is independent of its file, but pin edits may target
    that file. The pins must also stay on the edges of the sheet.
    """
    head = _head(node)
    if head in ("bus_entry", "arc", "rectangle"):
        names = ("at", "size") if head == "bus_entry" else ("start", "mid", "end")
        return {"geometry": tuple(c for c in node.children or [] if _head(c) in names)}
    if head != "sheet":
        return {}
    pins = tuple(_children(node, "pin"))
    files = tuple(
        prop for prop in _children(node, "property")
        if _atom(prop, 1).casefold().replace(" ", "") == "sheetfile"
    )
    return {
        "geometry": (*_children(node, "at"), *_children(node, "size"), *pins),
        "interface": (*files, *pins),
    }


def _parts(node: _Node) -> dict[tuple[str | None, str | None], tuple[_Node, ...]]:
    """Group an object's children by the names KiCad reads them by.

    Positional atoms (the head, a text, a pin name) form one group, as do
    repeated anonymous children such as points, so their order still counts.
    """
    parts: dict[tuple[str | None, str | None], tuple[_Node, ...]] = {}
    for child in node.children or []:
        head = _head(child)
        name = None
        if head == "property":
            name = _atom(child, 1)
        elif head is not None:
            name = _identifier(child, "uuid")
        parts[head, name] = parts.get((head, name), ()) + (child,)
    return parts


def _check_table(table: _Node) -> None:
    """Check that anchors and their covered cells fill a nonempty grid."""
    group = _single(table, "cells")
    cells = _children(group, "table_cell") if group is not None else []
    count = _identifier(table, "column_count")
    columns = int(count) if count is not None and count.isdigit() else 0
    if not cells or columns < 1 or len(cells) % columns:
        raise ValueError("invalid KiCad table: cells do not fill its columns")
    rows = len(cells) // columns
    for name, expected in (("column_widths", columns), ("row_heights", rows)):
        sizes = _single(table, name)
        if sizes is not None and len(sizes.children or []) - 1 != expected:
            raise ValueError(f"invalid KiCad table: {name} mismatch")

    covered = bytearray(len(cells))
    for index, cell in enumerate(cells):
        span = _single(cell, "span")
        width = height = 1
        if span is not None:
            if len(span.children or []) != 3:
                raise ValueError("invalid KiCad table span")
            width, height = int(_atom(span, 1)), int(_atom(span, 2))
        if (width, height) == (0, 0) and covered[index]:
            continue
        row, column = divmod(index, columns)
        if not (1 <= width <= columns - column and 1 <= height <= rows - row):
            raise ValueError("invalid KiCad table span")
        for offset in range(index, index + height * columns, columns):
            for pos in range(offset, offset + width):
                if covered[pos]:
                    raise ValueError("overlapping KiCad table spans")
                covered[pos] = 1


def _uuid_owners(root: _Node) -> dict[str, str]:
    """UUIDs share one namespace across drawings, pins, cells and symbols."""
    owners: dict[str, str] = {}

    def visit(node: _Node, parent: str) -> None:
        uuid = _identifier(node, "uuid")
        if uuid is not None:
            key = uuid.lower()
            if key in owners:
                raise ValueError(f"duplicate KiCad uuid: {uuid}")
            owners[key] = parent
            parent = key
        elif _head(node) in ("table", "sheet", "rule_area"):
            # Some containers have only their first child's UUID as a key.
            parent = (_object_key(node) or parent).lower()
        for child in node.children or []:
            if child.children:
                visit(child, parent)

    visit(root, "")
    return owners


def _resolve(
    old: dict[_Key, _Value], left: dict[_Key, _Value], right: dict[_Key, _Value],
    side: int | None = None,
) -> dict[_Key, _Value]:
    """Resolve by identity, never by line position. Missing keys are deletions."""
    result = {}
    for key in old.keys() | left.keys() | right.keys():
        before, a, b = old.get(key), left.get(key), right.get(key)
        if a == b or b == before:
            chosen = a
        elif a == before:
            chosen = b
        elif side is not None:
            chosen = (a, b)[side]
        else:
            raise ValueError(f"ambiguous KiCad changes for {key}")
        if chosen is not None:
            result[key] = chosen
    return result


def _check_order(
    old: dict[_Key, _Value], left: dict[_Key, _Value], right: dict[_Key, _Value]
) -> None:
    """Reject concurrent reorders and edits that could swap identities."""
    if list(left.items()) == list(right.items()):
        return
    for moved, edited in ((left, right), (right, left)):
        if list(old.items()) == list(edited.items()):
            continue
        # Inserting a new field need not move the existing fields past
        # each other. Compare the relative order of surviving identities.
        if [k for k in old if k in moved] != [k for k in moved if k in old]:
            raise ValueError("concurrent KiCad reorder and edit")


def _guard_text_fallback(base: _Schematic, ours: _Schematic, theirs: _Schematic) -> None:
    """The original block API only covers whole placed symbols."""
    sheets = base, ours, theirs
    _check_order(*(s.definitions for s in sheets))
    _check_order(*(s.objects for s in sheets))
    _resolve(*(s.objects for s in sheets))
    _resolve(*(s.definitions for s in sheets))
    for key in base.symbols.keys() & ours.symbols.keys() & theirs.symbols.keys():
        parts = [s.symbols[key] for s in sheets]
        _check_order(*(part.named_children() for part in parts))
        _check_order(*(part.annotations() for part in parts))


def _has_reference(annotations: dict[_Scope, _Annotation], ref: str) -> bool:
    return any(name == ref for _, name in annotations.values())


def _assignments(
    annotations: dict[_Scope, _Annotation], ref: str
) -> set[_Assignment]:
    result = {(*scope, *values) for scope, values in annotations.items()}
    if len(result) == 1:
        # A lone instance may be out of sync with the Reference property.
        project, path, unit, _ = next(iter(result))
        result.add((project, path, unit, ref))
    return result


def _check_references(
    base: _Schematic, ours: _Schematic, theirs: _Schematic, merged: Document
) -> None:
    """Check actual annotations, or resolve by scope before the text merge."""
    inputs = base, ours, theirs
    records = [sheet.legacy_instances for sheet in inputs]
    _check_order(*records)
    expected = _resolve(*records)
    if isinstance(merged, _Schematic) and merged.legacy_instances != expected:
        raise ValueError("KiCad instance records differ from the resolved paths")

    owners: dict[_Assignment, set[str]] = {}
    for key, fields in merged.components.items():
        if isinstance(merged, _Schematic):
            annotations = merged.symbols[key].annotations()
        else:
            annotations = _resolve(*(
                sheet.symbols[key].annotations() if key in sheet.symbols else {}
                for sheet in inputs
            ))
        # An explicit re-annotation can change one path while displaying
        # another path's reference. The other branch may delete that path.
        # Preserve the display invariant when all inputs satisfied it.
        ref = fields["reference"]
        if not _has_reference(annotations, ref) and all(
            _has_reference(sheet.symbols[key].annotations(), sheet.components[key]["reference"])
            for sheet in inputs if key in sheet.symbols
        ):
            raise ValueError(f"no surviving KiCad instance for {ref}")
        for assignment in _assignments(annotations, ref):
            if not assignment[3].endswith("?"):
                owners.setdefault(assignment, set()).add(key)

    for assignment, keys in owners.items():
        if len(keys) < 2:
            continue
        # Do not reject a pre-existing duplicate or collapse its distinct UUIDs.
        if not any(
            all(
                key in sheet.symbols and assignment in _assignments(
                    sheet.symbols[key].annotations(), sheet.components[key]["reference"]
                )
                for key in keys
            )
            for sheet in inputs
        ):
            names = ", ".join(sorted(keys))
            raise ValueError(f"duplicate reference {assignment[3]} for {names}")


def _incoming_symbols(
    base: _Schematic, ours: _Schematic, theirs: _Schematic
) -> set[str] | None:
    """Select whole incoming blocks when their unmodeled contents changed.

    Return None for independent layout edits requiring a text merge. Continue
    checking later UUIDs for semantic conflicts even when we cannot splice.
    """
    # Without UUIDs, two removals of the same reference plus different
    # additions could be divergent renames or a deletion versus a rename.
    removed = base.symbols.keys() - ours.symbols.keys() - theirs.symbols.keys()
    if any(key.startswith("ref:") for key in removed):
        added_left = ours.symbols.keys() - base.symbols.keys()
        added_right = theirs.symbols.keys() - base.symbols.keys()
        if added_left != added_right:
            raise ValueError("ambiguous KiCad rename without uuid")

    spliceable = True
    incoming: set[str] = set()
    keys = base.symbols.keys() | ours.symbols.keys() | theirs.symbols.keys()
    for key in sorted(keys):
        old = base.symbols.get(key)
        current = ours.symbols.get(key)
        new = theirs.symbols.get(key)
        # A new or replaced symbol may need an existing library definition.
        # Copying a block cannot reconcile a library update, and must never
        # resurrect a definition explicitly removed by the other side.
        for part, side, peer in ((current, ours, theirs), (new, theirs, ours)):
            if part is None or (
                old and part.library_name == old.library_name
                and _children(part.node, "pin") == _children(old.node, "pin")
            ):
                continue
            name = part.library_name
            if name is None:
                continue
            # An independently added placement was authored against side's
            # cache. A change by the other side may invalidate its pin numbers.
            if peer.definitions.get(name) not in (
                base.definitions.get(name), side.definitions.get(name)
            ):
                raise ValueError(f"incompatible library definition {name} for {key}")
            if name not in base.definitions:
                continue
            if name not in ours.definitions or name not in theirs.definitions:
                raise ValueError(f"deleted library definition {name} needed by {key}")
            if ours.definitions[name] != theirs.definitions[name]:
                spliceable = False

        if old is None:
            if current and new and current.node != new.node:
                raise ValueError(f"different additions for {key}")
        elif current is None or new is None:
            other = current or new
            if other and other.node != old.node:
                raise ValueError(f"deleted and modified symbol {key}")
        elif new.node != old.node and new.node != current.node:
            if current.node != old.node and (
                _identifier(current.node, "lib_id") != _identifier(new.node, "lib_id")
                or current.library_name != new.library_name
            ):
                raise ValueError(f"changed library and concurrent symbol edit for {key}")
            before = old.layout()
            left = current.layout()
            right = new.layout()
            # A reference alone cannot distinguish a move from a swap of
            # two designators. Never transfer an edit across that ambiguity.
            if key.startswith("ref:") and current.node != old.node and left != right:
                raise ValueError(f"ambiguous edits without uuid for {key}")
            if right != before and right != left:
                if left != before:
                    spliceable = False
                incoming.add(key)
    return incoming if spliceable else None


def _library_preserved(base: _Schematic, side: _Schematic, merged: _Schematic) -> bool:
    """A splice copies needed definitions but cannot apply standalone edits."""
    if bool(side.library) not in (bool(base.library), bool(merged.library)):
        return False
    for name in sorted(base.definitions.keys() | side.definitions.keys()):
        entry = side.definitions.get(name)
        if entry not in (base.definitions.get(name), merged.definitions.get(name)):
            return False
    return True


def _check_instances(base: _Schematic, side: _Schematic, other: _Schematic) -> None:
    """Check implicit instance renames even if another edit needs a text merge."""
    for key, symbol in side.symbols.items():
        if key not in base.symbols or key not in other.symbols:
            continue
        ref = side.components[key]["reference"]
        target = other.components[key]["reference"]
        if ref == target or ref != base.components[key]["reference"]:
            continue
        before = _children(base.symbols[key].node, "instances")
        if _children(other.symbols[key].node, "instances") != before:
            continue  # The renaming side supplied explicit instance changes.
        edits = _rename_instance(symbol, ref, target)
        if edits and _children(symbol.node, "instances") != before:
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
