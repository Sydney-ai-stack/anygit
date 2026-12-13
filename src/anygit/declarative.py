"""Declarative (tier a) adapters.

A TOML spec names a container, an entity node, an identity field, and the
highlight fields. This projection supports semantic diffs and comparisons
but lacks the source spans needed to update existing files losslessly.
The merge driver falls back to a text merge or reports a binary conflict.

TOML is the preferred spec format (``tomllib``). A small YAML subset is
accepted for the same flat keys and string lists. Drop a ``*.toml`` file in
``anygit.adapters`` and the registry loads it. ``load_spec`` loads any path,
including ``examples/declarative/``.

Spec keys:

* ``id``: adapter id
* ``globs``: patterns such as ``*.parts.json`` (``extensions`` is an alias)
* ``container``: ``xml``, ``json``, ``zip-xml``, or ``ini``
* ``entity``: element tag, JSON array key, or ``section`` for ini
* ``identity``: field that becomes the component key
* ``highlight``: semantic fields (``fields`` is an alias). Omit to keep every
  other scalar field.

For ``ini``, each section name is the component key. ``identity`` names that
role and is not a key inside the section. For ``zip-xml``, the archive holds
one XML document and uses the XML rules.
"""

from __future__ import annotations

import codecs
import configparser
import io
import json
import re
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

from anygit.adapter import Adapter, Document, DuplicateKeyError

_CONTAINERS = frozenset({"xml", "json", "zip-xml", "ini"})
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class Spec:
    id: str
    extensions: tuple[str, ...]
    container: str
    entity: str
    identity: str
    highlight: tuple[str, ...]
    origin: str = ""


class DeclarativeAdapter(Adapter):
    """Tier a adapter built from a :class:`Spec`."""

    tier = "a"
    writes_merges = False

    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        self.id = spec.id
        self.extensions = spec.extensions

    def parse(self, data: bytes) -> Document:
        parser = _PARSERS[self.spec.container]
        return parser(data, self.spec)

    def identity_blocks(self, data: bytes) -> dict[str, bytes] | None:
        if self.spec.container != "json":
            return None
        try:
            return _json_blocks(data, self.spec)
        except RecursionError as exc:
            raise ValueError(f"{self.id}: JSON nested too deeply") from exc

    def validate_merge(
        self, base: bytes, ours: bytes, theirs: bytes, merged: bytes, side: int | None
    ) -> bool:
        if self.spec.container == "json":
            return _json_merge_matches(self.spec, base, ours, theirs, merged, side)
        if self.spec.container in {"xml", "ini"}:
            return _stable_identities(self, base, ours, theirs, merged)
        return True

    def unmodeled_changes(self, base_bytes: bytes, side_bytes: bytes) -> bool:
        """Treat every edit as unsafe for semantic writeback."""
        return base_bytes != side_bytes

    def decode_text(self, data: bytes) -> str | None:
        if self.spec.container != "xml":
            return None
        codec, bom = _xml_encoding(data)
        return data[len(bom):].decode(codec)

    def encode_text(self, text: str, like: bytes) -> bytes:
        if self.spec.container != "xml":
            return super().encode_text(text, like)
        codec, bom = _xml_encoding(like)
        original = like[len(bom):].decode(codec)
        if "\r\n" in original and "\n" not in original.replace("\r\n", ""):
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        # The declaration itself may have come from the other branch.
        # Keep byte order and BOM for wide encodings. The round-trip and
        # XML parser checks reject incompatible declarations in that case.
        if not bom and not codec.startswith("utf-16"):
            codec, _ = _xml_encoding(text.encode("utf-8"))
        return bom + text.encode(codec)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        """Create a new file, or return unchanged source bytes verbatim."""
        if original is not None:
            if self.parse(original).components != document.components:
                raise ValueError(f"{self.id}: declarative adapters are diff-only")
            return original
        renderer = _RENDERERS[self.spec.container]
        return renderer(document, self.spec)


def load_spec(path: str | Path) -> DeclarativeAdapter:
    """Load one TOML or subset-YAML spec and return its adapter."""
    spec_path = Path(path)
    text = spec_path.read_text(encoding="utf-8")
    suffix = spec_path.suffix.lower()
    if suffix == ".toml":
        mapping = tomllib.loads(text)
    elif suffix in {".yaml", ".yml"}:
        mapping = load_yaml_subset(text)
    else:
        raise ValueError(f"{spec_path}: spec must be .toml, .yaml, or .yml")
    if not isinstance(mapping, dict):
        raise ValueError(f"{spec_path}: spec must be a table")
    return DeclarativeAdapter(spec_from_mapping(mapping, origin=str(spec_path)))


def load_specs_in(directory: str | Path) -> list[DeclarativeAdapter]:
    """Load every public ``*.toml`` spec in ``directory`` (not recursive)."""
    root = Path(directory)
    if not root.is_dir():
        return []
    found: list[DeclarativeAdapter] = []
    for path in sorted(root.glob("*.toml")):
        if path.name.startswith("_"):
            continue
        found.append(load_spec(path))
    return found


def spec_from_mapping(data: dict[str, object], origin: str = "<spec>") -> Spec:
    ident = str(data.get("id", "")).strip()
    if not ident or not _IDENTIFIER.fullmatch(ident):
        raise ValueError(f"{origin}: id must be an identifier")
    container = str(data.get("container", "")).strip().lower()
    if container not in _CONTAINERS:
        raise ValueError(f"{origin}: container must be xml, json, zip-xml, or ini")
    entity = str(data.get("entity", "")).strip()
    identity = str(data.get("identity", "")).strip()
    if not entity or not identity:
        raise ValueError(f"{origin}: entity and identity are required")
    globs = data.get("globs", data.get("extensions", []))
    if isinstance(globs, str):
        globs = [globs]
    if not isinstance(globs, list) or not globs:
        raise ValueError(f"{origin}: globs must be a non-empty list")
    extensions = tuple(_extension_from_glob(str(item)) for item in globs)
    highlight_raw = data.get("highlight", data.get("fields", []))
    if highlight_raw is None:
        highlight_raw = []
    if isinstance(highlight_raw, str):
        highlight_raw = [highlight_raw]
    if not isinstance(highlight_raw, list) or not all(
        isinstance(item, str) for item in highlight_raw
    ):
        raise ValueError(f"{origin}: highlight must be a list of strings")
    return Spec(
        id=ident,
        extensions=extensions,
        container=container,
        entity=entity,
        identity=identity,
        highlight=tuple(highlight_raw),
        origin=origin,
    )


def load_yaml_subset(text: str) -> dict[str, object]:
    """Parse a flat YAML subset: scalars and lists of scalars.

    Nested mappings, anchors, and multiline strings are rejected.
    """
    data: dict[str, object] = {}
    current_key: str | None = None
    for line_number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            stripped = raw.strip()
            if current_key is None or not stripped.startswith("- "):
                raise ValueError(f"line {line_number}: unsupported YAML")
            items = data.get(current_key)
            if not isinstance(items, list):
                raise ValueError(f"line {line_number}: unsupported YAML")
            items.append(_yaml_scalar(stripped[2:].strip()))
            continue
        if ":" not in raw:
            raise ValueError(f"line {line_number}: unsupported YAML")
        key, rest = raw.split(":", 1)
        key = key.strip()
        rest = rest.split(" #", 1)[0].strip()
        if rest == "":
            current_key = key
            data[key] = []
            continue
        current_key = None
        data[key] = _yaml_scalar(rest)
    return data


def _yaml_scalar(token: str) -> object:
    if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
        return token[1:-1]
    if token.startswith("[") and token.endswith("]"):
        inner = token[1:-1].strip()
        if not inner:
            return []
        return [_yaml_scalar(part.strip()) for part in inner.split(",")]
    return token


def _extension_from_glob(pattern: str) -> str:
    text = pattern.strip()
    if text.startswith("*"):
        text = text[1:]
    if not text.startswith("."):
        text = "." + text
    return text


def _as_str(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    return str(value)


def _selected_fields(spec: Spec, values: dict[str, str]) -> dict[str, str]:
    names = spec.highlight or tuple(
        name for name in values if name != spec.identity
    )
    return {name: values[name] for name in names if name in values and name != spec.identity}


def _json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject ambiguous keys before json.loads can discard an identity."""
    values = {}
    for key, value in pairs:
        if key in values:
            raise DuplicateKeyError(key)
        values[key] = value
    return values


def _parse_json(data: bytes, spec: Spec) -> Document:
    try:
        payload = json.loads(data.decode("utf-8"), object_pairs_hook=_json_object)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{spec.id}: invalid JSON: {exc}") from exc
    if isinstance(payload, list):
        nodes = payload
    elif isinstance(payload, dict) and isinstance(payload.get(spec.entity), list):
        nodes = payload[spec.entity]
    else:
        raise ValueError(f"{spec.id}: JSON must contain a '{spec.entity}' array")
    document = Document(spec.id)
    for node in nodes:
        if not isinstance(node, dict):
            raise ValueError(f"{spec.id}: entity is not an object")
        if spec.identity not in node or node[spec.identity] is None:
            raise ValueError(f"{spec.id}: missing {spec.identity}")
        key = _as_str(node[spec.identity])
        scalars = {
            str(name): _as_str(value)
            for name, value in node.items()
            if name != spec.identity and value is not None and not isinstance(value, (dict, list))
        }
        document.add(key, _selected_fields(spec, scalars))
    return document


def _json_blocks(data: bytes, spec: Spec) -> dict[str, bytes]:
    """Return exact object spans, including fields outside the projection."""
    # Validate the entire input first, including duplicate keys and identities.
    # raw_decode then gives the source offsets without reserializing objects.
    document = _parse_json(data, spec)
    text = data.decode("utf-8")
    decoder = json.JSONDecoder()

    def next_token(pos: int) -> int:
        while text[pos] in " \t\r\n,:":
            pos += 1
        return pos

    pos = next_token(0)
    if text[pos] == "{":
        # Skip unrelated top-level members, even if they contain other arrays.
        pos += 1
        while True:
            name, pos = decoder.raw_decode(text, next_token(pos))
            pos = next_token(pos)
            if name == spec.entity:
                break
            _, pos = decoder.raw_decode(text, pos)

    pos += 1  # Opening bracket of the entity array.
    blocks = {}
    for key in document.components:  # parse order is array order
        start = next_token(pos)
        _, pos = decoder.raw_decode(text, start)
        blocks[key] = text[start:pos].encode("utf-8")
    return blocks


def _json_merge_matches(
    spec: Spec, base: bytes, ours: bytes, theirs: bytes, merged: bytes, side: int | None
) -> bool:
    """Check every JSON member by path, independently of the line alignment."""
    missing = object()  # A deleted member differs from a JSON null.

    def number(token: str) -> tuple[str]:
        # Keep exact numbers distinct from booleans (True == 1 in Python)
        # and from each other even when float conversion would lose precision.
        return (token,)

    def tree(data: bytes) -> object:
        if not data:
            return missing
        payload = json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_json_object,
            parse_int=number,
            parse_float=number,
            parse_constant=number,
        )
        if isinstance(payload, dict):
            nodes = payload.pop(spec.entity)
            metadata = payload
        else:
            nodes = payload
            metadata = None
        # The entity array has known identities. Track its order separately
        # so an edit follows its entity even when the other side moves it.
        entities = {node[spec.identity]: node for node in nodes}
        return {"metadata": metadata, "entities": entities, "order": list(entities)}

    def matches(old: object, left: object, right: object, actual: object) -> bool:
        if left == right or right == old:
            return actual == left
        if left == old:
            return actual == right
        if (
            isinstance(old, dict)
            and isinstance(left, dict)
            and isinstance(right, dict)
            and isinstance(actual, dict)
        ):
            versions = old, left, right, actual
            return all(
                matches(*(value.get(key, missing) for value in versions))
                for key in old.keys() | left.keys() | right.keys() | actual.keys()
            )
        # Other arrays have no stable identities. Never infer their changes
        # by position when both sides edited them.
        return side is not None and actual == (left, right)[side]

    return matches(tree(base), tree(ours), tree(theirs), tree(merged))


def _render_json(document: Document, spec: Spec) -> bytes:
    items: list[dict[str, str]] = []
    for key in sorted(document.components):
        item = {spec.identity: key}
        for field in sorted(document.components[key]):
            item[field] = document.components[key][field]
        items.append(item)
    text = json.dumps({spec.entity: items}, indent=2, ensure_ascii=False) + "\n"
    return text.encode("utf-8")


def _stable_identities(
    adapter: DeclarativeAdapter, base: bytes, ours: bytes, theirs: bytes, merged: bytes
) -> bool:
    """Preserve component order and verify XML additions beyond highlighted fields."""
    if not base:
        return False
    inputs = base, ours, theirs, merged
    orders = [adapter.parse(data).components for data in inputs]
    before, left, right, actual = orders
    if list(before) == list(left) == list(right) == list(actual):
        return True
    if adapter.spec.container != "xml":
        return False

    from anygit.cli import _merge_lines

    # Each branch may insert components. Never accept a reorder, rename
    # or deletion, even if Git preserved every highlighted field.
    for branch in (left, right):
        if [key for key in branch if key in before] != list(before):
            return False
        if [key for key in actual if key in branch] != list(branch):
            return False

    # Git can align an existing component's hidden lines with an insertion.
    # Compare complete elements by identity, retaining comments and
    # processing instructions but ignoring indentation between siblings.
    def elements(data: bytes, order: dict[str, dict[str, str]]) -> dict[str, bytes]:
        parser = ElementTree.XMLParser(
            target=ElementTree.TreeBuilder(insert_comments=True, insert_pis=True)
        )
        root = ElementTree.fromstring(data, parser=parser)
        blocks = {}
        for key, node in zip(order, root.iter(adapter.spec.entity), strict=True):
            if node.tail and node.tail.isspace():
                node.tail = None
            blocks[key] = ElementTree.tostring(node, encoding="utf-8")
        return blocks

    old, a, b, result = (elements(data, order) for data, order in zip(inputs, orders))
    expected = {}
    for key in a.keys() | b.keys():
        if a.get(key) == b.get(key) or b.get(key) == old.get(key):
            expected[key] = a[key]
        elif a.get(key) == old.get(key):
            expected[key] = b[key]
        else:
            if key not in old:  # Different additions have no common element.
                return False
            element = _merge_lines(old[key], a[key], b[key])
            if element is None:
                return False
            expected[key] = element
    return result == expected


def _xml_encoding(data: bytes) -> tuple[str, bytes]:
    """Read each XML source in its own encoding before combining lines."""
    for codec, bom in (
        ("utf-16-le", codecs.BOM_UTF16_LE),
        ("utf-16-be", codecs.BOM_UTF16_BE),
    ):
        if data.startswith(bom):
            return codec, bom
    if b"\0" in data[:2]:
        return ("utf-16-be" if data.startswith(b"\0") else "utf-16-le"), b""

    bom = codecs.BOM_UTF8 if data.startswith(codecs.BOM_UTF8) else b""
    declaration = re.match(
        br"""<\?xml\s+[^?]*?\bencoding\s*=\s*["']([A-Za-z][\w.-]*)["']""",
        data[len(bom):],
    )
    if not declaration:
        return "utf-8", bom
    name = declaration[1].decode("ascii")
    try:
        codec = codecs.lookup(name).name
    except LookupError as exc:
        raise ValueError(f"unknown XML encoding {name}") from exc
    if (bom and codec != "utf-8") or not (
        codec in {"utf-8", "ascii"} or codec.startswith(("iso8859-", "cp125"))
    ):
        raise ValueError(f"unsupported XML encoding {name}")
    return codec, bom


def _parse_xml(data: bytes, spec: Spec) -> Document:
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise ValueError(f"{spec.id}: invalid XML: {exc}") from exc
    document = Document(spec.id)
    for element in root.iter(spec.entity):
        values = {str(name): str(value) for name, value in element.attrib.items()}
        for child in list(element):
            if child.tag in values:
                if child.tag == spec.identity:
                    raise DuplicateKeyError(spec.identity)
                continue
            text = (child.text or "").strip()
            if text:
                values[str(child.tag)] = text
        if spec.identity not in values:
            raise ValueError(f"{spec.id}: missing {spec.identity}")
        key = values[spec.identity]
        document.add(key, _selected_fields(spec, values))
    return document


def _render_xml(document: Document, spec: Spec) -> bytes:
    root = ElementTree.Element("document")
    for key in sorted(document.components):
        element = ElementTree.SubElement(root, spec.entity)
        element.set(spec.identity, key)
        for field in sorted(document.components[key]):
            element.set(field, document.components[key][field])
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


def _parse_zip_xml(data: bytes, spec: Spec) -> Document:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
            if not names:
                raise ValueError(f"{spec.id}: zip contains no XML")
            payload = archive.read(names[0])
    except zipfile.BadZipFile as exc:
        raise ValueError(f"{spec.id}: invalid zip: {exc}") from exc
    return _parse_xml(payload, spec)


def _render_zip_xml(document: Document, spec: Spec) -> bytes:
    payload = _render_xml(document, spec)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("content.xml", payload)
    return buffer.getvalue()


def _ini_parser() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    return parser


def _parse_ini(data: bytes, spec: Spec) -> Document:
    parser = _ini_parser()
    try:
        parser.read_string(data.decode("utf-8"))
    except configparser.DuplicateSectionError as exc:
        raise DuplicateKeyError(exc.section) from exc
    except (UnicodeError, configparser.Error) as exc:
        raise ValueError(f"{spec.id}: invalid ini: {exc}") from exc
    document = Document(spec.id)
    for section in parser.sections():
        values = {key: parser.get(section, key) for key in parser[section]}
        document.add(section, _selected_fields(spec, values))
    return document


def _render_ini(document: Document, spec: Spec) -> bytes:
    del spec
    parser = _ini_parser()
    for key in sorted(document.components):
        parser[key] = {
            field: document.components[key][field]
            for field in sorted(document.components[key])
        }
    buffer = io.StringIO()
    parser.write(buffer)
    return buffer.getvalue().encode("utf-8")


_PARSERS = {
    "json": _parse_json,
    "xml": _parse_xml,
    "zip-xml": _parse_zip_xml,
    "ini": _parse_ini,
}
_RENDERERS = {
    "json": _render_json,
    "xml": _render_xml,
    "zip-xml": _render_zip_xml,
    "ini": _render_ini,
}
