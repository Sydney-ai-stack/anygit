"""Ambiguous identities after moves, reference reuse and concurrent renames."""

import pytest

from anygit.adapter import Adapter
from anygit.adapters.ltspice import ADAPTER
from anygit.cli import _merge_bytes


HEADER = b"Version 4\nSHEET 1 880 680\n"


def _resistor(ref: int, x: int, value: int = 1, model: str = "") -> bytes:
    block = (
        f"SYMBOL res {x} 0 R0\nSYMATTR InstName R{ref}\nSYMATTR Value {value}k\n"
    )
    if model:
        block += (
            f"SYMATTR Description part\nSYMATTR SpiceModel {model}\n"
            "SYMATTR SpiceLine tol=1%\n"
        )
    return block.encode()


def _assert_conflict(
    reverse: bool, base: bytes, ours: bytes, theirs: bytes, *, source: str | None = None
) -> bytes:
    if reverse:
        ours, theirs = theirs, ours
    result = ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs)))
    assert any(
        c.field == "InstName" and (source is None or c.key == source)
        for c in result.conflicts
    )
    output, status = _merge_bytes(ADAPTER, "s.asc", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours" in output and b">>>>>>> theirs" in output
    return output


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("value", [1, 2])
def test_two_sources_claim_same_destination(reverse: bool, value: int) -> None:
    a, b, c = _resistor(1, 0), _resistor(2, 128), _resistor(3, 256, value)
    _assert_conflict(reverse, HEADER + a + b, HEADER + b + c, HEADER + a + c)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("x,value", [(128, 2), (256, 2), (128, 3), (256, 3)])
def test_competing_moved_and_edited_renames(reverse: bool, x: int, value: int) -> None:
    _assert_conflict(
        reverse,
        HEADER + _resistor(1, 0),
        HEADER + _resistor(2, 128, 2),
        HEADER + _resistor(3, x, value),
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_delete_vs_rename_into_vacated_position(reverse: bool, changed: bool) -> None:
    wire = b"WIRE 64 0 64 16\n"
    b = _resistor(2, 128, 2)
    _assert_conflict(
        reverse,
        HEADER + _resistor(1, 0) + wire + b,
        HEADER + wire + b,
        HEADER + wire + _resistor(2, 256, 4 if changed else 2)
        + _resistor(3, 128, 3 if changed else 1),
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "wire,window",
    [(False, False), (True, False), (False, True)],
    ids=["swap", "swap-wire", "swap-window"],
)
def test_moved_swap_cannot_redirect_value(
    reverse: bool, wire: bool, window: bool
) -> None:
    def header(end: int) -> bytes:
        if wire:
            return HEADER + f"WIRE 0 0 {end} 0\nFLAG 0 0 0\n".encode()
        return HEADER

    pair = _resistor(1, 0, 10, "AAA") + _resistor(2, 128, 10, "BBB")
    base = header(16) + pair
    ours = header(32) + _resistor(1, 128, 10, "BBB") + _resistor(2, 16, 10, "AAA")
    if window:
        # A window change must not hide the component's other attributes.
        ours += b"WINDOW 0 45 45 Left 2\n"
    theirs = header(64) + pair.replace(b"10k", b"15k", 1)
    output = _assert_conflict(reverse, base, ours, theirs, source="R1")
    # The round-2 driver checks whether Git's hunks cover semantic conflicts.
    if wire and hasattr(Adapter, "identity_blocks"):
        assert output.startswith(b"<<<<<<< ours\n")
        assert ours in output and theirs in output


@pytest.mark.parametrize("reverse", [False, True])
def test_agreed_rename_with_one_model_edit(reverse: bool) -> None:
    base = HEADER + _resistor(1, 0, 10) + b"SYMATTR SpiceModel XYZ\n"
    renamed = base.replace(b"R1", b"R2")
    edited = renamed.replace(b"XYZ", b"ABC")
    ours, theirs = (edited, renamed) if reverse else (renamed, edited)
    result = ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs)))
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == edited


@pytest.mark.parametrize("reverse", [False, True])
def test_malformed_ancestor_cannot_verify_rename_coverage(reverse: bool) -> None:
    first = _resistor(1, 0, 10)
    second = _resistor(5, 100, 10).replace(
        b"SYMATTR Value", b"WINDOW 0 45 40 Left 2\nSYMATTR Value"
    )
    valid = HEADER + first + second
    base = valid.replace(b"SYMATTR InstName R1", b"WINDOW 0\nSYMATTR InstName R1")
    ours = valid.replace(b"10k", b"20k", 1).replace(b"R5", b"R6")
    theirs = valid.replace(b"10k", b"30k")
    if reverse:
        ours, theirs = theirs, ours
    with pytest.raises(ValueError):
        ADAPTER.identity_blocks(base)
    output, status = _merge_bytes(ADAPTER, "s.asc", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours" in output and b">>>>>>> theirs" in output
    # The hardened core handles parse failures before calling adapter.merge.
    if hasattr(Adapter, "validate_merge"):
        assert output.startswith(b"<<<<<<< ours\n" + ours)
        assert output.endswith(b"=======\n" + theirs + b">>>>>>> theirs\n")
