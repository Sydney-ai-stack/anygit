"""Regression tests for cache and schematic-object identity in the text merge."""

import pytest

from anygit.adapter import Adapter
from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import _merge_bytes


def _schematic(*items: bytes) -> bytes:
    return b"(kicad_sch\n  " + b"\n  ".join(items) + b"\n)\n"


def _check_merge(
    base: bytes, ours: bytes, theirs: bytes, *safe_results: bytes
) -> None:
    for left, right in ((ours, theirs), (theirs, ours)):
        data, status = _merge_bytes(ADAPTER, "test.kicad_sch", base, left, right)
        if status == 0:
            assert data in safe_results
        else:
            assert status == 1
            assert data == (
                b"<<<<<<< ours\n" + left + b"||||||| base\n" + base
                + b"=======\n" + right + b">>>>>>> theirs\n"
            )


def _definition(kind: str, pin: int = 2) -> bytes:
    return f'''(symbol "Device:{kind}"
      (property "Reference" "{kind}")
      (symbol "{kind}_1_1"
        (pin passive line (at 0 1 270) (number "1"))
        (pin passive line (at 0 -1 90)
          (number "{pin}"))
      )
    )'''.encode()


def _placement(ref: str, pin: int = 2) -> bytes:
    return f'''(symbol
    (lib_id "Device:{ref[0]}")
    (uuid "part-{ref}")
    (property "Reference" "{ref}")
    (pin "1" (uuid "first-{ref}"))
    (pin "{pin}" (uuid "second-{ref}"))
  )'''.encode()


def _circuit(order: str, pin: int = 2, *extra: bytes) -> bytes:
    definitions = [_definition(k, pin if k == "R" else 2) for k in order]
    library = b"(lib_symbols\n    " + b"\n    ".join(definitions) + b"\n  )"
    return _schematic(library, _placement("R12", pin), _placement("C12"), *extra)


def test_pin_renumbering_stays_on_reordered_library_definition() -> None:
    _check_merge(_circuit("RC"), _circuit("CR"), _circuit("RC", 3), _circuit("CR", 3))


def test_validate_clean_cache_by_library_name() -> None:
    base, swapped, edited = _circuit("RC"), _circuit("CR"), _circuit("RC", 3)
    correct = _circuit("CR", 3)
    wrong = correct.replace(_definition("R", 3), _definition("R")).replace(
        _definition("C"), _definition("C", 3)
    )
    for left, right in ((swapped, edited), (edited, swapped)):
        assert ADAPTER.validate_merge(base, left, right, correct, None)
        assert not ADAPTER.validate_merge(base, left, right, wrong, None)


def test_pin_renumbering_conflicts_with_placement_using_old_cache() -> None:
    added = _circuit("RC", 2, _placement("R13"))
    _check_merge(_circuit("RC"), added, _circuit("RC", 3))
    stale = _circuit("RC", 3, _placement("R13"))
    for side in (None, 0, 1):
        assert not ADAPTER.validate_merge(_circuit("RC"), added, _circuit("RC", 3), stale, side)


def test_pin_renumbering_conflicts_with_new_pin_on_existing_placement() -> None:
    added = _circuit("RC")
    base = added.replace(b'    (pin "2" (uuid "second-R12"))\n', b"")
    updated = base.replace(_definition("R"), _definition("R", 3))
    _check_merge(base, added, updated)


def test_lib_name_change_conflicts_with_footprint_for_previous_variant() -> None:
    base = _schematic(
        b'(lib_symbols (symbol "Part_1" (property "Footprint" "DIP"))'
        b' (symbol "Part_2" (property "Footprint" "SOIC")))',
        b'(symbol\n    (lib_name "Part_1")\n    (lib_id "Part")\n    (uuid "u")\n'
        b'    (property "Reference" "U12")\n    (property "Footprint" ""))',
    )
    _check_merge(
        base, base.replace(b'lib_name "Part_1"', b'lib_name "Part_2"'),
        base.replace(b'Footprint" ""', b'Footprint" "DIP"'),
    )


LABEL_A = b'''(global_label "NET_A"
    (shape input)
    (at 0 0 0)
    (effects (font (size 1.27 1.27)))
    (uuid "first")
  )'''
LABEL_B = LABEL_A.replace(b"at 0", b"at 20").replace(b"first", b"second")
WIRE = b'''(wire
    (pts
      (xy 0 0)
      (xy 10 0)
    )
    (uuid "wire")
  )'''


@pytest.mark.parametrize("wire_conflict", [False, True])
def test_net_rename_stays_on_reordered_label_uuid(wire_conflict: bool) -> None:
    base = _schematic(LABEL_A, LABEL_B, WIRE)
    renamed = LABEL_A.replace(b"NET_A", b"NET_B")
    ours = _schematic(LABEL_B, LABEL_A, WIRE)
    theirs = _schematic(renamed, LABEL_B, WIRE)
    if not wire_conflict:
        _check_merge(base, ours, theirs, _schematic(LABEL_B, renamed, WIRE))
        return

    ours = ours.replace(b"xy 10", b"xy 15")
    theirs = theirs.replace(b"xy 10", b"xy 17")
    if hasattr(Adapter, "identity_blocks"):
        # A wire-only hunk would leave NET_B on the wrong label in both choices.
        _check_merge(base, ours, theirs)
    else:
        # The pre-round-2 core checks only parseability of hunk resolutions.
        for left, right in ((ours, theirs), (theirs, ours)):
            result = ADAPTER.merge(*(ADAPTER.parse(s) for s in (base, left, right)))
            assert result.conflicts
            data, status = _merge_bytes(ADAPTER, "test.kicad_sch", base, left, right)
            assert status == 1 and b"<<<<<<< ours" in data and b">>>>>>> theirs" in data


def test_reordering_near_stationary_label_keeps_rename_on_uuid() -> None:
    a, b, c, d = [
        LABEL_A.replace(b"at 0", f"at {i}".encode()).replace(b"first", str(i).encode())
        for i in range(4)
    ]
    # D stays fourth, but Git can align its first line with the moved A.
    renamed = d.replace(b"NET_A", b"NET_B")
    _check_merge(
        _schematic(a, b, c, d), _schematic(b, c, a, d),
        _schematic(a, b, c, renamed), _schematic(b, c, a, renamed),
    )


@pytest.mark.parametrize("side", [0, 1])
def test_validate_net_rename_in_wire_conflict_resolution(side: int) -> None:
    base = _schematic(LABEL_A, LABEL_B, WIRE)
    wires = WIRE.replace(b"xy 10", b"xy 15"), WIRE.replace(b"xy 10", b"xy 17")
    renamed = LABEL_A.replace(b"NET_A", b"NET_B")
    ours = _schematic(LABEL_B, LABEL_A, wires[0])
    theirs = _schematic(renamed, LABEL_B, wires[1])
    correct = _schematic(LABEL_B, renamed, wires[side])
    wrong = _schematic(LABEL_B.replace(b"NET_A", b"NET_B"), LABEL_A, wires[side])
    assert ADAPTER.validate_merge(base, ours, theirs, correct, side)
    assert not ADAPTER.validate_merge(base, ours, theirs, wrong, side)
    assert not ADAPTER.validate_merge(base, ours, theirs, correct, 1 - side)


SHEET = b'''(sheet
    (at 50 50)
    (size 25 25)
    (uuid "power")
    (property "Sheetname" "Power")
    (property "Sheetfile" "Power.kicad_sch")
  )'''
TEXT = b'''(text "marker"
    (at 10 10 0)
    (effects (font (size 1.27 1.27)))
    (uuid "text")
  )'''


def test_concurrent_insertions_keep_one_sheet_per_uuid() -> None:
    base = _schematic(TEXT, WIRE)
    left = _schematic(SHEET, TEXT, WIRE)
    right = _schematic(TEXT, WIRE, SHEET)
    _check_merge(base, left, right, left, right)


def test_reordering_does_not_resurrect_deleted_sheet() -> None:
    base = _schematic(SHEET, TEXT, WIRE)
    deleted = _schematic(TEXT, WIRE)
    _check_merge(base, _schematic(TEXT, WIRE, SHEET), deleted, deleted)
