"""Regression tests for LTspice record preservation and unsafe merges."""

from __future__ import annotations

import codecs

import pytest

from anygit.adapter import Document, MergeResult
from anygit.adapters.ltspice import ADAPTER
from anygit.cli import _merge_bytes

EMPTY = b"Version 4\nSHEET 1 880 680\n"
RESISTOR = (
    b"SYMBOL res -16 48 R0\n"
    b"WINDOW 3 45 76 Left 2\n"
    b"SYMATTR InstName R1\n"
    b"SYMATTR Value 1k\n"
)
BASE = EMPTY + RESISTOR
OURS = BASE.replace(b"1k", b"2k")
SOURCE = (
    b"SYMBOL voltage 240 -32 M90\n"
    b"WINDOW 123 0 0 Left 0\n"
    b"SYMATTR InstName V1\n"
    b"SYMATTR Value PULSE(0 10 0 1n 1n 10u 20u)\n"
    b"SYMATTR SpiceLine Rser=1\n"
)
TEXT = b"TEXT 100 100 Left 2 !.op\n"


def _merge(base: bytes, ours: bytes, theirs: bytes) -> MergeResult:
    return ADAPTER.merge(
        ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n",
        b"Version 4\n",
        b"Version X\n" + RESISTOR,
        b"Version 4 trailing junk\n" + RESISTOR,
        b"Version 4\nSHEET 1 880",
        RESISTOR,
        EMPTY + b"unexpected text\n",
        EMPTY + b"SYMATTR InstName R1\n",
        EMPTY + b"SYMBOL res 12 34 R0\n",
        EMPTY + b"SYMBOL res 12 34 R0\nSYMATTR Value 10k\n",
        EMPTY + b"SYMBOL res 12\nSYMATTR InstName R1\n",
        BASE + b"SYMATTR\n",
        BASE + b"WINDOW 0 10\n",
        BASE + b"WIRE 144 80 240\n",
        BASE + b"SYMATTR SpiceLine tol={bad + expression\n",
        BASE + b"SYMATTR SpiceLine tol=\n",
        BASE + b"SYMATTR SpiceLine tol= temp=10\n",
        BASE + b"\x00",
        BASE.decode().encode("utf-16-le")[:-1],
    ],
)
def test_reject_invalid_schematic(data: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(data)


def test_empty_sheet_with_numeric_version() -> None:
    empty = EMPTY.replace(b"Version 4", b"Version 3")
    document = ADAPTER.parse(empty)
    assert document.components == {}
    assert ADAPTER.render(document) == empty


@pytest.mark.parametrize(
    "extra",
    [
        RESISTOR.replace(b"1k", b"2k"),
        b"SYMATTR InstName R2\n",
        b"SYMATTR Value 2k\n",
        b"SYMATTR Tol 5%\nSYMATTR SpiceLine2 tol=1%\n",
    ],
)
def test_reject_duplicate_identity_or_field(extra: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(BASE + extra)


@pytest.mark.parametrize(
    "other",
    [
        RESISTOR.replace(b"res", b"cap"),
        RESISTOR.replace(b"48 R0", b"64 R90"),
        RESISTOR.replace(b"Value 1k", b"Tol 5%"),
        RESISTOR + b"SYMATTR SpiceModel other\n",
    ],
)
def test_add_add_requires_identical_block(other: bytes) -> None:
    result = _merge(EMPTY, BASE, EMPTY + other)
    assert result.conflicts and result.conflicts[0].key == "R1"
    assert ADAPTER.render(result.document, BASE) == BASE


def test_identical_adds_collapse_once() -> None:
    result = _merge(EMPTY, BASE, BASE)
    assert not result.conflicts
    assert ADAPTER.render(result.document, BASE) == BASE


def test_independent_additions_keep_both_blocks() -> None:
    result = _merge(EMPTY, BASE, EMPTY + SOURCE)
    assert not result.conflicts
    assert ADAPTER.render(result.document, BASE) == BASE + SOURCE


def test_ambiguous_insertion_across_sheets_conflicts() -> None:
    second = b"SHEET 2 880 680\n"
    result = _merge(EMPTY + second, BASE + second, EMPTY + SOURCE + second)
    assert result.conflicts


def test_incoming_rename_keeps_block_order() -> None:
    base = BASE + TEXT
    theirs = base.replace(b"InstName R1", b"InstName R5")
    result = _merge(base, base, theirs)
    assert not result.conflicts
    assert ADAPTER.render(result.document, base) == theirs


def test_delete_modify_keeps_complete_modified_symbol() -> None:
    result = _merge(BASE, EMPTY, OURS)
    assert result.conflicts and result.conflicts[0].field == "value"
    assert ADAPTER.render(result.document, EMPTY) == OURS


def test_no_fabrication_without_source() -> None:
    document = Document("ltspice", {"C1": {"value": "10n"}})
    with pytest.raises(ValueError):
        ADAPTER.render(document, EMPTY)
    empty = ADAPTER.parse(EMPTY)
    assert ADAPTER.merge(empty, empty, document).conflicts


@pytest.mark.parametrize(
    ("encoding", "bom"),
    [
        ("utf-8", b""),
        ("utf-8", codecs.BOM_UTF8),
        ("latin-1", b""),
        ("utf-16-le", b""),
        ("utf-16-le", codecs.BOM_UTF16_LE),
    ],
)
def test_encoding_and_crlf_on_insert(encoding: str, bom: bytes) -> None:
    def encode(data: bytes) -> bytes:
        return bom + data.decode().replace("\n", "\r\n").encode(encoding)

    note = "TEXT 0 0 Left 2 ;1µ\x85".encode()
    base = encode(BASE + note)
    ours = encode(OURS + note)
    theirs = BASE + SOURCE + note
    assert ADAPTER.render(ADAPTER.parse(base), base) == base
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == encode(OURS + SOURCE + note)


def test_mixed_endings_preserved() -> None:
    original = EMPTY.replace(b"\n", b"\r\n") + RESISTOR + TEXT.replace(b"\n", b"\r\n")
    document = ADAPTER.parse(original)
    document.components["R1"]["value"] = "2k"
    assert ADAPTER.render(document, original) == original.replace(b"1k", b"2k")


@pytest.mark.parametrize("target,incoming", [(b"\r\n", b"\n"), (b"\n", b"\r\n")])
def test_insert_mixed_block_uses_target_endings(target: bytes, incoming: bytes) -> None:
    base = BASE.replace(b"\n", target)
    ours = OURS.replace(b"\n", target)
    theirs = base + SOURCE.replace(b"\n", incoming)
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == ours + SOURCE.replace(b"\n", target)


def test_unencodable_symbol_conflicts() -> None:
    ours = OURS + b"TEXT 0 0 Left 2 ;1\xb5\n"
    theirs = BASE + SOURCE + "SYMATTR Description \u03a9\n".encode()
    result = _merge(BASE, ours, theirs)
    assert result.conflicts
    assert ADAPTER.render(result.document, ours) == ours


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"880 680", b"1200 800"),
        (TEXT, b"WIRE 0 0 32 32\n" + TEXT),
        (TEXT, b"FLAG 0 0 VDD\nIOPIN 0 0 In\n" + TEXT),
        (TEXT, b"TEXT 100 100 Left 2 !.tran 1m\n"),
        (b"45 76", b"64 80"),
        (TEXT, b"SYMATTR SpiceModel special\n" + TEXT),
    ],
)
def test_merge_preserves_unmodeled_edit(before: bytes, after: bytes) -> None:
    base = BASE + TEXT
    ours = OURS + TEXT
    theirs = base.replace(before, after)
    result = _merge(base, ours, theirs)
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == ours.replace(before, after)


def test_divergent_directives_conflict() -> None:
    base = BASE + TEXT
    ours = base.replace(b".op", b".tran 1m")
    theirs = base.replace(b".op", b".tran 5m")
    result = _merge(base, ours, theirs)
    # Directives are outside the field model. Only the driver's text merge
    # can resolve them, and neither edit may disappear on a direct render.
    assert not result.conflicts
    with pytest.raises(ValueError):
        ADAPTER.render(result.document, ours)
    data, status = _merge_bytes(ADAPTER, "demo.asc", base, ours, theirs)
    assert status == 1
    assert b"<<<<<<< ours\nTEXT 100 100 Left 2 !.tran 1m" in data
    assert b"TEXT 100 100 Left 2 !.tran 5m\n>>>>>>> theirs" in data


def test_symbol_move_preserves_value_edit() -> None:
    moved = BASE.replace(b"48 R0", b"64 R180")
    result = _merge(BASE, OURS, moved)
    assert not result.conflicts
    assert ADAPTER.render(result.document, OURS) == moved.replace(b"1k", b"2k")


def test_symbol_move_vs_delete_conflicts() -> None:
    moved = BASE.replace(b"48 R0", b"64 R180")
    result = _merge(BASE, EMPTY, moved)
    assert result.conflicts
    assert ADAPTER.render(result.document, EMPTY) == EMPTY


def test_delete_symbol_preserves_graphics() -> None:
    graphics = b"LINE Normal 0 0 32 32\nDATAFLAG 32 32\n"
    base = BASE + graphics
    ours = base + TEXT
    result = _merge(base, ours, EMPTY + graphics)
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == EMPTY + graphics + TEXT
