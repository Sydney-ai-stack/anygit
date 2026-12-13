"""Check singleton symbol attributes before allowing a text merge."""

import pytest

from anygit.adapters.ltspice import ADAPTER
from anygit.cli import _merge_bytes


HEADER = b"Version 4\nSHEET 1 880 680\n"
PART = b"SYMBOL res 0 0 R0\nSYMATTR InstName R1\n"
VALUE = b"SYMATTR Value 10k\n"
FIRST = b"SYMATTR SpiceModel ABC\n"
SECOND = b"SYMATTR SpiceModel XYZ\n"


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "delete,wire",
    [(False, False), (False, True), (True, False)],
    ids=["models", "models-wire", "model-deletion"],
)
def test_competing_spice_models_mark_whole_file(
    reverse: bool, delete: bool, wire: bool
) -> None:
    def sheet(attrs: bytes, end: int) -> bytes:
        layout = f"WIRE 0 0 {end} 0\nFLAG 0 0 0\n".encode() if wire else b""
        return HEADER + layout + PART + attrs

    base = sheet(VALUE + SECOND if delete else VALUE, 16)
    ours = sheet(FIRST + VALUE, 32)
    theirs = sheet(VALUE if delete else VALUE + SECOND, 64)
    if reverse:
        ours, theirs = theirs, ours
    result = ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs)))
    conflict, = result.conflicts
    assert (conflict.key, conflict.field) == ("R1", "SpiceModel")
    assert conflict.base == ("XYZ" if delete else None)
    values = ("ABC", None if delete else "XYZ")
    assert (conflict.ours, conflict.theirs) == (values[::-1] if reverse else values)
    data, status = _merge_bytes(ADAPTER, "sheet.asc", base, ours, theirs)
    assert status == 1
    assert data.startswith(b"<<<<<<< ours\n" + ours)
    assert data.endswith(b"=======\n" + theirs + b">>>>>>> theirs\n")


def test_duplicate_spice_model_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate LTspice SpiceModel"):
        ADAPTER.parse(HEADER + PART + FIRST + VALUE + SECOND)


def test_reordered_model_cannot_undo_deletion() -> None:
    base = HEADER + PART + VALUE + SECOND
    deleted = HEADER + PART + VALUE
    moved = HEADER + PART + SECOND + VALUE
    for ours, theirs in [(deleted, moved), (moved, deleted)]:
        data, status = _merge_bytes(ADAPTER, "sheet.asc", base, ours, theirs)
        assert status == 1
        assert b"<<<<<<< ours\n" in data and b">>>>>>> theirs\n" in data


@pytest.mark.parametrize("reverse", [False, True])
def test_truncated_attribute_name_conflicts(reverse: bool) -> None:
    base = HEADER + PART + VALUE + SECOND
    ours = base.replace(b"880", b"900")
    theirs = HEADER + PART + b"SYMATTR Va"
    with pytest.raises(ValueError, match="incomplete LTspice SYMATTR"):
        ADAPTER.parse(theirs)
    if reverse:
        ours, theirs = theirs, ours
    data, status = _merge_bytes(ADAPTER, "sheet.asc", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours\n" in data and b">>>>>>> theirs\n" in data
    assert VALUE + SECOND in data
