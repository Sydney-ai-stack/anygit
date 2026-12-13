"""Regression cases for LTspice component identity and layout merges."""

import codecs
from pathlib import Path

import pytest

from anygit.adapter import Adapter, MergeResult
from anygit.adapters.ltspice import ADAPTER
from test_ltspice import _merge_driver


HEADER = b"Version 4\nSHEET 1 880 680\n"
R1 = b"SYMBOL res 0 0 R0\nSYMATTR InstName R1\nSYMATTR Value 10k\n"
MODEL = b"SYMATTR Description part\nSYMATTR SpiceModel ABC\n"
FIRST = R1 + MODEL
SECOND = FIRST.replace(b"res 0", b"res 100").replace(b"R1", b"R2")


def _merge(base: bytes, ours: bytes, theirs: bytes) -> MergeResult:
    return ADAPTER.merge(*map(ADAPTER.parse, (base, ours, theirs)))


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "other", [R1.replace(b"R1", b"R2"), b""], ids=["rename", "delete"]
)
def test_competing_rename_conflicts(
    tmp_path: Path, reverse: bool, other: bytes
) -> None:
    base = HEADER + R1
    ours = HEADER + other
    theirs = base.replace(b"R1", b"R3")
    if reverse:
        ours, theirs = theirs, ours
    result = _merge(base, ours, theirs)
    assert any(c.key == "R1" and c.field == "InstName" for c in result.conflicts)
    proc, data = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 1, proc.stderr
    assert b"<<<<<<<" in data and b">>>>>>>" in data


def test_rename_with_other_edits_still_conflicts() -> None:
    base = HEADER + FIRST
    ours = base.replace(b"R1", b"R2").replace(b"10k", b"22k") + b"WIRE 0 0 16 0\n"
    theirs = base.replace(b"R1", b"R3").replace(b"ABC", b"DEF") + b"FLAG 0 0 0\n"
    assert any(c.key == "R1" for c in _merge(base, ours, theirs).conflicts)


@pytest.mark.parametrize("delete", [False, True])
def test_moved_rename_matches_remaining_records(delete: bool) -> None:
    base = HEADER + FIRST
    ours = HEADER if delete else base.replace(b"R1", b"R2").replace(b"0 0", b"16 0")
    theirs = base.replace(b"R1", b"R3").replace(b"0 0", b"32 0")
    assert _merge(base, ours, theirs).conflicts
    # Different locations and different models indicate independent additions.
    assert not _merge(base, HEADER, theirs.replace(b"ABC", b"DEF")).conflicts


def test_rename_conflict_keeps_other_field_diagnostics() -> None:
    base = HEADER + FIRST + SECOND
    ours = base.replace(b"10k", b"20k", 1).replace(b"R2", b"R3")
    theirs = base.replace(b"10k", b"30k")
    conflicts = _merge(base, ours, theirs).conflicts
    assert {("R1", "value"), ("R2", "InstName")} <= {
        (c.key, c.field) for c in conflicts
    }


def test_matching_renames_and_independent_edit() -> None:
    base = HEADER + FIRST + SECOND
    renamed = base.replace(b"R1", b"R3")
    edited = base.replace(SECOND, SECOND.replace(b"10k", b"12k"))
    for ours in (edited, edited.replace(b"R1", b"R3")):
        result = _merge(base, ours, renamed)
        assert not result.conflicts
        assert ADAPTER.render(result.document, ours) == edited.replace(b"R1", b"R3")


def test_swapped_names_do_not_redirect_an_edit() -> None:
    base = HEADER + FIRST + SECOND
    swapped = HEADER + FIRST.replace(b"R1", b"R2") + SECOND.replace(b"R2", b"R1")
    edited = base.replace(b"10k", b"22k", 1)
    assert _merge(base, swapped, edited).conflicts


@pytest.mark.parametrize(
    "encoding,bom",
    [("utf-8", codecs.BOM_UTF8), ("latin-1", b""), ("utf-16-be", codecs.BOM_UTF16_BE)],
)
def test_identity_blocks_are_exact_source_bytes(encoding: str, bom: bytes) -> None:
    window = "  WINDOW 3 45 76 Left 2\r\n"
    first = FIRST.decode().replace("SYMATTR", window + "SYMATTR", 1)
    first = first.replace("ABC", "café  ")
    second = SECOND.decode().replace("\n", "\r\n").rstrip()
    text = HEADER.decode() + first + "WIRE 0 0 16 0\n\n" + second
    data = bom + text.encode(encoding)
    blocks = ADAPTER.identity_blocks(data)
    assert blocks.keys() == ADAPTER.parse(data).components.keys()
    assert blocks == {"R1": first.encode(encoding), "R2": second.encode(encoding)}


@pytest.mark.parametrize(
    "data", [b"", HEADER + R1 + R1, HEADER + b"SYMBOL res 0 0 R0\n"]
)
def test_identity_blocks_reject_invalid_source(data: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.identity_blocks(data)


@pytest.mark.parametrize("reverse", [False, True])
def test_reorder_keeps_spice_model_with_its_instname(reverse: bool) -> None:
    base = HEADER + FIRST + SECOND
    ours = HEADER + SECOND + FIRST
    theirs = HEADER + FIRST + SECOND.replace(b"ABC", b"DEF")
    if reverse:
        ours, theirs = theirs, ours
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    data = ADAPTER.render(result.document, ours)
    assert data == HEADER + SECOND.replace(b"ABC", b"DEF") + FIRST
    # A positional merge can have identical fields with the wrong model.
    wrong = HEADER + SECOND + FIRST.replace(b"ABC", b"DEF")
    assert ADAPTER.parse(wrong).components == result.document.components
    assert ADAPTER.identity_blocks(wrong) != ADAPTER.identity_blocks(data)


@pytest.mark.skipif(
    not hasattr(Adapter, "identity_blocks"), reason="needs core round-2"
)
def test_driver_rejects_misdirected_spice_model(tmp_path: Path) -> None:
    base = HEADER + FIRST + SECOND
    ours = HEADER + SECOND + FIRST
    theirs = HEADER + FIRST + SECOND.replace(b"ABC", b"DEF")
    proc, data = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 1, proc.stderr
    assert b"<<<<<<<" in data and b">>>>>>>" in data


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "records,old1,new1,old2,new2",
    [
        (
            b"WIRE 0 0 0 16\nFLAG 0 0 0\nWIRE 32 0 32 16\n",
            b"0 16", b"0 24", b"32 16", b"32 48",
        ),
        (
            b"TEXT 0 0 Left 2 !.op\nFLAG 0 0 0\nTEXT 32 0 Left 2 ;note\n",
            b".op", b".tran 1m", b"note", b"info",
        ),
        (FIRST, b"res 0 0", b"res 32 0", b"10k", b"22k"),
        (FIRST, b"res 0 0", b"res 32 0", b"ABC", b"DEF"),
        (
            FIRST.replace(b"10k", b"10k tc=0"),
            b"SYMATTR Value 10k tc=0\n", b"", b"ABC", b"DEF",
        ),
    ],
    ids=["wire", "text", "move-value", "move-model", "remove-value-edit-model"],
)
def test_driver_merges_independent_edits(
    tmp_path: Path,
    reverse: bool,
    records: bytes,
    old1: bytes,
    new1: bytes,
    old2: bytes,
    new2: bytes,
) -> None:
    base = HEADER + records
    ours, theirs = base.replace(old1, new1), base.replace(old2, new2)
    expected = ours.replace(old2, new2)
    if reverse:
        ours, theirs = theirs, ours
    assert not _merge(base, ours, theirs).conflicts
    proc, data = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 0, proc.stderr
    assert data == expected


def test_layout_fallback_preserves_field_conflicts() -> None:
    base = HEADER + R1
    ours = base.replace(b"10k", b"20k") + b"WIRE 0 0 32 0\n"
    theirs = base.replace(b"10k", b"30k") + b"TEXT 0 0 Left 2 !.op\n"
    result = _merge(base, ours, theirs)
    assert [(c.key, c.field) for c in result.conflicts] == [("R1", "value")]


@pytest.mark.parametrize(
    "data",
    [
        HEADER.replace(b"4\n", b"4.1\n") + R1,
        HEADER + R1 + b"  BUSTAP 0 32 16 32  \nFUTURE_RECORD 1 x\n",
        HEADER + R1 + b"SYMATTR SpiceLine\nSYMATTR SpiceModel   \n",
    ],
    ids=["minor-version", "unknown-record", "empty-attribute"],
)
def test_extended_sheet_round_trip(data: bytes) -> None:
    document = ADAPTER.parse(data)
    assert ADAPTER.render(document) == data
    document.components["R1"]["value"] = "2k"
    updated = ADAPTER.render(document)
    assert updated == data.replace(b"10k", b"2k")
    assert ADAPTER.parse(updated).components == document.components


def test_fill_empty_fields_in_place() -> None:
    data = HEADER + R1.replace(b" 10k", b"") + b"SYMATTR Tol\t  \n"
    document = ADAPTER.parse(data)
    assert ADAPTER.render(document) == data
    document.components["R1"].update(value="2k", tolerance="5%")
    assert ADAPTER.render(document) == (
        HEADER + R1.replace(b"10k", b"2k") + b"SYMATTR Tol\t  5%\n"
    )


@pytest.mark.parametrize(
    "records",
    [
        R1.replace(b"R1", b" "),
        R1 + b"WINDOW 0",
        R1 + b"WIRE 0",
        R1 + b"SYMBO",
        R1 + b"SYMBOL res",
    ],
)
def test_extensions_do_not_hide_invalid_records(records: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(HEADER + records + b"\n")
