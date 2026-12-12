"""Conformance checks for ``anygit test-adapter``.

Fixtures live in ``tests/fixtures/<adapter-id>/`` and use these file stems:

* ``base``: component ``R12`` value ``10k``
* ``ours``: ``R12`` value changed to ``4.7k``; other highlight fields unchanged
* ``theirs``: ``R12`` value still ``10k``; one other field changed
* ``conflict_ours``: ``R12`` value ``4.7k``
* ``conflict_theirs``: ``R12`` value ``1k``

``anygit test-adapter <name>`` checks a lossless semantic round-trip, the
diff line ``R12 value 10k -> 4.7k``, a clean three-way merge, and the real
value conflict. It exits non-zero when any check fails.
"""

from __future__ import annotations

import re
from pathlib import Path

from anygit.adapter import Adapter, MergeResult
from anygit.diffing import format_changes

_REQUIRED = ("base", "ours", "theirs", "conflict_ours", "conflict_theirs")
_ADAPTER_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")


def require_adapter_name(name: str) -> str:
    """Reject path fragments before they are joined onto a fixture directory."""
    if not isinstance(name, str) or _ADAPTER_NAME.fullmatch(name) is None:
        raise ValueError("adapter name must be a lowercase identifier")
    return name


def fixtures_dir(name: str, start: Path | None = None) -> Path:
    """Return ``tests/fixtures/<name>`` by walking parents of ``start``."""
    require_adapter_name(name)
    origin = (start or Path.cwd()).resolve()
    for candidate in (origin, *origin.parents):
        root = (candidate / "tests" / "fixtures").resolve()
        path = (root / name).resolve()
        if path.parent != root:
            raise ValueError("adapter name must be a lowercase identifier")
        if path.is_dir():
            return path
    raise FileNotFoundError(f"no tests/fixtures/{name} directory found from {origin}")


def check_adapter(adapter: Adapter, fixtures: Path) -> list[str]:
    """Return human-readable failures. An empty list means the adapter conforms."""
    errors: list[str] = []
    try:
        files = {stem: _read_stem(fixtures, stem) for stem in _REQUIRED}
    except (OSError, FileNotFoundError, ValueError) as exc:
        return [str(exc)]

    documents = {}
    for stem, data in files.items():
        try:
            document = adapter.parse(data)
            rendered = adapter.render(document, original=data)
            again = adapter.parse(rendered)
        except (OSError, ValueError, UnicodeError, NotImplementedError) as exc:
            errors.append(f"{stem}: round-trip failed: {exc}")
            continue
        if again.components != document.components:
            errors.append(f"{stem}: round-trip changed components")
            continue
        documents[stem] = document

    if any(stem not in documents for stem in _REQUIRED):
        return errors

    base = documents["base"]
    ours = documents["ours"]
    theirs = documents["theirs"]
    located = {
        label: _named_component(document, "R12")
        for label, document in (("base", base), ("ours", ours), ("theirs", theirs))
    }
    if any(item is None for item in located.values()):
        errors.append("fixtures must include component R12")
        return errors
    base_key, base_r12 = located["base"]
    our_key, our_r12 = located["ours"]
    their_key, their_r12 = located["theirs"]
    try:
        diff_text = format_changes(adapter.diff(base, ours))
    except (ValueError, NotImplementedError) as exc:
        errors.append(f"diff failed: {exc}")
        diff_text = ""
    diff_names = {base_key, our_key, "R12"}
    if not any(
        f"{name} {field} 10k -> 4.7k" in diff_text
        for name in diff_names
        for field in ("value", "Value")
    ):
        errors.append("diff: expected 'R12 value 10k -> 4.7k'")

    try:
        merged = adapter.merge(base, ours, theirs)
    except (ValueError, NotImplementedError) as exc:
        errors.append(f"clean merge failed: {exc}")
        merged = None
    if merged is not None:
        if merged.conflicts:
            errors.append("clean merge reported conflicts")
        merged_found = _named_component(merged.document, "R12")
        merged_r12 = {} if merged_found is None else merged_found[1]
        if _field(merged_r12, "value") != "4.7k":
            errors.append("clean merge did not keep value 4.7k")
        their_changes = [
            field
            for field, value in their_r12.items()
            if field.lower() not in _REFERENCE_FIELDS
            and value != base_r12.get(field)
            and our_r12.get(field) == base_r12.get(field)
        ]
        if not any(field.lower() != "value" for field in their_changes):
            errors.append("theirs fixture did not change a field other than value")
        for field in their_changes:
            if merged_r12.get(field) != their_r12[field]:
                errors.append(f"clean merge dropped theirs {field}")
        if adapter.writes_merges:
            errors.extend(_serializer_round_trip(adapter, merged, files["base"]))

    try:
        conflicted = adapter.merge(
            base, documents["conflict_ours"], documents["conflict_theirs"]
        )
    except (ValueError, NotImplementedError) as exc:
        errors.append(f"conflict merge failed: {exc}")
        return errors
    conflict_keys = {base_key, our_key, their_key, "R12"}
    for stem in ("conflict_ours", "conflict_theirs"):
        found = _named_component(documents[stem], "R12")
        if found is not None:
            conflict_keys.add(found[0])
    matched = [
        item
        for item in conflicted.conflicts
        if item.key in conflict_keys
        and item.field.lower() == "value"
        and item.base == "10k"
        and item.ours == "4.7k"
        and item.theirs == "1k"
    ]
    if not matched:
        errors.append(
            "conflict detection missing R12 value base='10k' ours='4.7k' theirs='1k'"
        )
    if adapter.writes_merges:
        errors.extend(_serializer_round_trip(adapter, conflicted, files["base"]))
    return errors


_REFERENCE_FIELDS = frozenset({"reference", "ref", "instname"})


def _named_component(
    document, name: str
) -> tuple[str, dict[str, str]] | None:
    """Find ``name`` by component key or by a reference field.

    KiCad keeps the reference designator in a property and uses a uuid as
    the component key. Line-oriented adapters use the designator as the key.
    """
    if name in document.components:
        return name, document.components[name]
    for key, fields in document.components.items():
        for field, value in fields.items():
            if field.lower() in _REFERENCE_FIELDS and value == name:
                return key, fields
    return None


def _field(fields: dict[str, str], name: str) -> str | None:
    for field, value in fields.items():
        if field.lower() == name.lower():
            return value
    return None


def _serializer_round_trip(
    adapter: Adapter, result: MergeResult, original: bytes
) -> list[str]:
    """Fail when render writes something other than the merged document."""
    try:
        rendered = adapter.render(result.document, original=original)
        parsed = adapter.parse(rendered)
    except (OSError, ValueError, UnicodeError, NotImplementedError) as exc:
        return [f"serializer failed: {exc}"]
    if parsed.components != result.document.components:
        return ["serializer ignored the merged document"]
    return []


def _read_stem(directory: Path, stem: str) -> bytes:
    matches = [
        path
        for path in directory.iterdir()
        if path.is_file() and path.stem == stem and path.name != "PROVENANCE.md"
    ]
    if not matches:
        raise FileNotFoundError(f"missing fixture {stem} in {directory}")
    if len(matches) > 1:
        names = ", ".join(sorted(path.name for path in matches))
        raise ValueError(f"multiple fixtures named {stem}: {names}")
    return matches[0].read_bytes()
