"""Concurrent edits must stay on their original LTspice sheet."""

import pytest

from anygit.adapters.ltspice import ADAPTER
from anygit.cli import _merge_bytes


HEADER = b"Version 4\n"
FIRST = b"SHEET 1 880 680\nTEXT 16 0 Left 2 ;hello\nWIRE 0 0 16 0\nFLAG 0 0 0\n"
SECOND = FIRST.replace(b"SHEET 1", b"SHEET 2")
PART = b"SYMBOL res 16 32 R0\nSYMATTR InstName R1\nSYMATTR Value 10k\n"


@pytest.mark.parametrize("reverse", [False, True])
def test_sheet_reorder_cannot_redirect_wire_and_symbol(reverse: bool) -> None:
    base = HEADER + FIRST + SECOND
    ours = HEADER + SECOND + FIRST
    theirs = base.replace(b"WIRE 0 0 16 0\n", b"WIRE 0 0 32 0\n" + PART, 1)
    if reverse:
        ours, theirs = theirs, ours
    result = ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs)))
    assert any(c.field == "ambiguous sheet membership" for c in result.conflicts)
    data, status = _merge_bytes(ADAPTER, "s.asc", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data


def test_same_symbol_added_to_different_sheets_conflicts() -> None:
    base = HEADER + FIRST + SECOND
    ours = HEADER + FIRST + PART + SECOND
    theirs = base + PART
    assert ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs))).conflicts


def test_one_sided_sheet_reorder_is_preserved() -> None:
    base = HEADER + FIRST + SECOND
    reordered = HEADER + SECOND + FIRST
    assert _merge_bytes(ADAPTER, "s.asc", base, base, reordered) == (reordered, 0)
