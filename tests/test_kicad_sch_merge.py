"""Regression coverage for identity, dependencies, and unmodeled merge edits."""

from __future__ import annotations

import pytest

from anygit.adapter import MergeResult
from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import _merge_bytes

FIRST = "11111111-1111-1111-1111-111111111111"
SECOND = "22222222-2222-2222-2222-222222222222"
LIBRARY = b'(lib_symbols (symbol "Device:R" (property "Value" "R")))'
CAPACITOR = b'(symbol "Device:C" (property "Value" "C"))'


def _sheet(*items: bytes) -> bytes:
    return b"(kicad_sch\n  " + b"\n  ".join(items) + b"\n)\n"


def _symbol(uuid: str, ref: str, value: str = "10k") -> bytes:
    return (
        f'(symbol (lib_id "Device:R") (at 5 10 0) (uuid "{uuid}") '
        f'(property "Reference" "{ref}") (property "Value" "{value}") '
        f'(instances (project "demo" (path "/" (reference "{ref}")))))'
    ).encode()


def _merge(base: bytes, ours: bytes, theirs: bytes) -> MergeResult:
    return ADAPTER.merge(ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs))


def test_swap_references_keeps_edits_on_original_uuids() -> None:
    base = _sheet(LIBRARY, _symbol(FIRST, "R1"), _symbol(SECOND, "R2"))
    ours = _sheet(LIBRARY, _symbol(FIRST, "R2"), _symbol(SECOND, "R1"))
    theirs = base.replace(b'"10k"', b'"1k"', 1)
    expected = ours.replace(b'"10k"', b'"1k"', 1)
    for left, right in ((ours, theirs), (theirs, ours)):
        merged = _merge(base, left, right)
        assert not merged.conflicts
        assert ADAPTER.render(merged.document, original=left) == expected
    changes = ADAPTER.diff(ADAPTER.parse(base), ADAPTER.parse(ours))
    assert sorted((item.field, item.before, item.after) for item in changes) == [
        ("reference", "R1", "R2"),
        ("reference", "R2", "R1"),
    ]


def test_render_renames_matching_instance_only() -> None:
    original = _sheet(LIBRARY, _symbol(FIRST, "R1"), _symbol(SECOND, "R1"))
    document = ADAPTER.parse(original)
    document.components[FIRST]["reference"] = "R2"
    assert ADAPTER.render(document) == _sheet(
        LIBRARY, _symbol(FIRST, "R2"), _symbol(SECOND, "R1")
    )


@pytest.mark.parametrize("ref", ["R?", "#PWR?", "#PWR01"])
def test_duplicate_references_round_trip_and_merge_independently(ref: str) -> None:
    base = _sheet(LIBRARY, _symbol(FIRST, ref, "GND"), _symbol(SECOND, ref, "+3V3"))
    assert ADAPTER.render(ADAPTER.parse(base), original=base) == base
    ours = base.replace(b"GND", b"VSS")
    theirs = base.replace(b"+3V3", b"+5V")
    merged = _merge(base, ours, theirs)
    assert not merged.conflicts
    assert ADAPTER.render(merged.document, original=ours) == ours.replace(b"+3V3", b"+5V")
    (change,) = ADAPTER.diff(ADAPTER.parse(base), ADAPTER.parse(theirs))
    assert ref in change.key and SECOND in change.key


def test_concurrent_additions_with_same_assigned_reference_conflict() -> None:
    first = _symbol(FIRST, "R1")
    second = _symbol(SECOND, "R1").replace(b"(at 5", b"(at 15")
    result = _merge(_sheet(LIBRARY), _sheet(LIBRARY, first), _sheet(LIBRARY, second))
    assert result.conflicts


def test_concurrent_unannotated_additions_keep_both_blocks() -> None:
    first = _symbol(FIRST, "R?")
    second = _symbol(SECOND, "R?").replace(b"(at 5", b"(at 15")
    ours = _sheet(LIBRARY, first)
    result = _merge(_sheet(LIBRARY), ours, _sheet(LIBRARY, second))
    assert not result.conflicts
    assert set(result.document.components) == {FIRST, SECOND}
    assert ADAPTER.render(result.document, original=ours) == _sheet(LIBRARY, first, second)


def test_different_additions_with_same_uuid_conflict() -> None:
    ours = _sheet(LIBRARY, _symbol(FIRST, "R1"))
    theirs = ours.replace(b"(at 5", b"(at 15")
    result = _merge(_sheet(LIBRARY), ours, theirs)
    assert result.conflicts
    assert ADAPTER.render(result.document, original=ours) == ours


def test_uuid_less_move_and_edit_cannot_be_matched_safely() -> None:
    part = _symbol(FIRST, "R1").replace(f'(uuid "{FIRST}")'.encode(), b"")
    base = _sheet(LIBRARY, part)
    moved = base.replace(b"(at 5", b"(at 15")
    edited = base.replace(b"10k", b"1k")
    for ours, theirs in ((moved, edited), (edited, moved)):
        assert _merge(base, ours, theirs).conflicts


def test_multi_sheet_rename_requires_explicit_instance_changes() -> None:
    path = b'(path "/" (reference "R1"))'
    symbol = _symbol(FIRST, "R1").replace(
        path, path + b' (path "/other" (reference "R3"))'
    )
    base = _sheet(LIBRARY, symbol)
    ours = base.replace(b"10k", b"1k")
    ambiguous = base.replace(b'"R1"', b'"R2"', 1)
    assert _merge(base, ours, ambiguous).conflicts
    explicit = base.replace(b'"R1"', b'"R2"')
    result = _merge(base, ours, explicit)
    assert not result.conflicts
    assert ADAPTER.render(result.document, original=ours) == explicit.replace(b"10k", b"1k")


def test_rename_cannot_overwrite_explicit_instance_edit() -> None:
    edited = _sheet(LIBRARY, _symbol(FIRST, "R1"))
    base = edited.replace(b'(reference "R1")', b'(reference "R7")')
    renamed = base.replace(b'"R1"', b'"R2"')
    for ours, theirs in ((edited, renamed), (renamed, edited)):
        result = _merge(base, ours, theirs)
        assert result.conflicts
        assert ADAPTER.render(result.document, original=ours) == ours


def test_incoming_library_created_once_for_two_symbols() -> None:
    base = _sheet(b'(paper "A4")')
    first = _symbol(FIRST, "C1").replace(b"Device:R", b"Device:C")
    second = _symbol(SECOND, "C2").replace(b"Device:R", b"Device:C")
    theirs = _sheet(b'(paper "A4")', b"(lib_symbols " + CAPACITOR + b")", first, second)
    result = _merge(base, base, theirs)
    assert not result.conflicts
    rendered = ADAPTER.render(result.document, original=base)
    assert rendered.count(CAPACITOR) == 1
    assert rendered.index(CAPACITOR) < rendered.index(first) < rendered.index(second)


@pytest.mark.parametrize("reason", ["missing", "incompatible", "deleted", "inherited"])
def test_unavailable_or_incompatible_library_conflicts(reason: str) -> None:
    base = ours = _sheet(b"(lib_symbols)")
    library = LIBRARY
    if reason == "missing":
        library = b"(lib_symbols)"
    elif reason == "incompatible":
        ours = _sheet(LIBRARY.replace(b'"R"', b'"different"'))
    elif reason == "deleted":
        base = _sheet(LIBRARY)
    else:
        library = LIBRARY.replace(b'(property', b'(extends "Parent") (property')
    result = _merge(base, ours, _sheet(library, _symbol(FIRST, "R1")))
    assert result.conflicts
    assert ADAPTER.render(result.document, original=ours) == ours


@pytest.mark.parametrize(
    "extra",
    [
        b'(wire (pts (xy 0 0) (xy 20 0)))',
        b'(junction (at 10 0))',
        b'(label "VCC" (at 0 0 0))',
        b'(text "important" (at 0 0 0))',
        b'(rectangle (start 1 1) (end 5 5))',
        b'(sheet (at 0 0) (size 10 10))',
    ],
)
def test_unmodeled_items_use_text_merge(extra: bytes) -> None:
    symbol = _symbol(FIRST, "R1")
    # Keep the insertion separate from the value edit in Git's line merge.
    base = _sheet(LIBRARY, symbol, b'(paper "A4")')
    ours = base.replace(b"10k", b"1k")
    theirs = _sheet(LIBRARY, symbol, b'(paper "A4")', extra)
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    assert result.document.components == ADAPTER.parse(ours).components
    assert ADAPTER.unmodeled_changes(base, theirs)
    data, status = _merge_bytes(ADAPTER, "test.kicad_sch", base, ours, theirs)
    assert status == 0
    assert data == theirs.replace(b"10k", b"1k")
    # In the reverse direction our template already contains the item.
    reverse = _merge(base, theirs, ours)
    assert not reverse.conflicts
    assert ADAPTER.render(reverse.document, original=theirs) == theirs.replace(b"10k", b"1k")


def test_standalone_library_edit_uses_text_merge() -> None:
    base = _sheet(LIBRARY)
    theirs = _sheet(LIBRARY[:-1] + b" " + CAPACITOR + b")")
    assert ADAPTER.unmodeled_changes(base, theirs)
    assert not _merge(base, base, theirs).conflicts


def test_symbol_metadata_survives_independent_field_edit() -> None:
    base = _sheet(LIBRARY, _symbol(FIRST, "R1"))
    ours = base.replace(b"10k", b"1k")
    theirs = base.replace(b"(at 5", b'(dnp yes) (property "MPN" "123") (at 15')
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    assert ADAPTER.render(result.document, original=ours) == theirs.replace(b"10k", b"1k")


def test_delete_versus_move_conflicts_in_both_directions() -> None:
    base = _sheet(LIBRARY, _symbol(FIRST, "R1"))
    deleted = _sheet(LIBRARY)
    moved = base.replace(b"(at 5", b"(at 15")
    for ours, theirs in ((deleted, moved), (moved, deleted)):
        result = _merge(base, ours, theirs)
        assert result.conflicts
        assert ADAPTER.render(result.document, original=ours) == ours


def test_incompatible_symbol_metadata_conflicts() -> None:
    base = _sheet(LIBRARY, _symbol(FIRST, "R1"))
    ours = base.replace(b"(at 5", b"(at 15")
    theirs = base.replace(b"(at 5", b"(at 25")
    assert not _merge(base, ours, theirs).conflicts
    data, status = _merge_bytes(ADAPTER, "test.kicad_sch", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
    assert b"(at 15" in data and b"(at 25" in data
