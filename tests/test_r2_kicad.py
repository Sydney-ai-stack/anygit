"""KiCad source identity, reference assignment and library replacement."""

from codecs import BOM_UTF8
from pathlib import Path

import pytest

from anygit.adapter import Adapter, MergeResult
from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import run


def _symbol(key: str, ref: str, x: int) -> bytes:
    return f'''(symbol
    (lib_id "Device:R")
    (at {x} 10 0)
    (unit 1)
    (exclude_from_sim no)
    (in_bom yes)
    (on_board yes)
    (dnp no)
    (uuid "{key}")
    (property "Reference" "{ref}")
    (property "Value" "10k"
      (at {x} 15 0))
    (property "Footprint" "")
    (pin "1" (uuid "pin-{key}"))
    (instances (project "demo" (path "/" (reference "{ref}") (unit 1))))
  )'''.encode()


def _sheet(*symbols: bytes) -> bytes:
    return (
        b'(kicad_sch\n  (lib_symbols (symbol "Device:R") (symbol "Device:C"))\n'
        b'  (wire (pts (xy 0 0) (xy 10 0)))\n  ' + b"\n  ".join(symbols) + b"\n)\n"
    )


R12 = _symbol("first", "R12", 10)
R13 = _symbol("second", "R13", 20)
BASE = _sheet(R12, R13)
SWAPPED = _sheet(R13, R12)
EXCLUDED = R12.replace(b"(in_bom yes)", b"(in_bom no)")
CAPACITOR = R12.replace(b"Device:R", b"Device:C").replace(b"R12", b"C12").replace(
    b"10k", b"100n"
)


def _merge(base: bytes, ours: bytes, theirs: bytes) -> MergeResult:
    return ADAPTER.merge(*(ADAPTER.parse(data) for data in (base, ours, theirs)))


def _driver(tmp_path: Path, ours: bytes, theirs: bytes) -> tuple[int, bytes]:
    ancestor, current, other = (tmp_path / name for name in ("base", "ours", "theirs"))
    ancestor.write_bytes(BASE)
    current.write_bytes(ours)
    other.write_bytes(theirs)
    status = run(
        [
            "merge-driver", "--format", "kicad_sch", "--",
            str(ancestor), str(current), str(other), "demo.kicad_sch",
        ]
    )
    return status, current.read_bytes()


def test_identity_blocks_preserve_exact_placed_symbol_bytes() -> None:
    first = R12.replace(b"10k", rb"\0610k").replace(b"\n", b"\r\n")
    second = R13.replace(b'(uuid "second")', b"")
    data = BOM_UTF8 + _sheet(first, second)
    blocks = ADAPTER.identity_blocks(data)
    assert blocks == {"first": first, "ref:R13": second}
    assert blocks.keys() == ADAPTER.parse(data).components.keys()


@pytest.mark.parametrize("data", [b"", BASE[:-3], _sheet(R12, R12), b"(other)"])
def test_identity_blocks_reject_invalid_sources(data: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.identity_blocks(data)


@pytest.mark.parametrize("bom", [b"", BOM_UTF8])
@pytest.mark.parametrize("newline", [b"\n", b"\r\n", b"\r"])
def test_text_codec_preserves_utf8_bom_and_newlines(bom: bytes, newline: bytes) -> None:
    source = bom + BASE.replace(b"\n", newline)
    text = ADAPTER.decode_text(source)
    assert text == source.removeprefix(bom).decode()
    assert ADAPTER.encode_text(text, like=source) == source
    edited = BASE.decode().replace("10k", "10kΩ").replace("\n", "\r\n")
    expected = source.replace(b"10k", "10kΩ".encode())
    assert ADAPTER.encode_text(edited, like=source) == expected
    assert ADAPTER.encode_text(edited.replace("\r\n", "\n"), like=source) == expected


def test_text_codec_rejects_invalid_utf8_and_unrepresentable_text() -> None:
    with pytest.raises(ValueError):
        ADAPTER.decode_text(b"\xff")
    with pytest.raises(ValueError):
        ADAPTER.encode_text("\ud800", like=BASE)


@pytest.mark.skipif(not hasattr(Adapter, "identity_blocks"), reason="needs core round-2")
def test_text_fallback_keeps_ours_bom_and_crlf(tmp_path: Path) -> None:
    ours = BOM_UTF8 + BASE.replace(b"10k", "10kΩ".encode()).replace(b"\n", b"\r\n")
    theirs = BASE.replace(b"xy 10", b"xy 20")
    assert _driver(tmp_path, ours, theirs) == (0, ours.replace(b"xy 10", b"xy 20"))


def test_reorder_keeps_bom_edit_on_its_uuid() -> None:
    edited = _sheet(EXCLUDED, R13)
    for ours, theirs in ((SWAPPED, edited), (edited, SWAPPED)):
        result = _merge(BASE, ours, theirs)
        assert not result.conflicts
        data = ADAPTER.render(result.document, original=ours)
        assert ADAPTER.identity_blocks(data) == {"first": EXCLUDED, "second": R13}


@pytest.mark.skipif(not hasattr(Adapter, "identity_blocks"), reason="needs core round-2")
def test_driver_rejects_bom_edit_on_wrong_uuid(tmp_path: Path) -> None:
    edited = _sheet(EXCLUDED, R13)
    for ours, theirs in ((SWAPPED, edited), (edited, SWAPPED)):
        status, data = _driver(tmp_path, ours, theirs)
        assert status == 1
        assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        pytest.param(
            BASE.replace(b"R12", b"R14"), BASE.replace(b"R13", b"R14"),
            id="reference-collision",
        ),
        pytest.param(
            _sheet(CAPACITOR, R13),
            BASE.replace(b'Footprint" ""', b'Footprint" "R_0805"', 1),
            id="lib-id-vs-footprint",
        ),
    ],
)
def test_incompatible_symbol_edits_conflict(
    tmp_path: Path, ours: bytes, theirs: bytes
) -> None:
    for left, right in ((ours, theirs), (theirs, ours)):
        result = _merge(BASE, left, right)
        assert result.conflicts
        assert ADAPTER.render(result.document, original=left) == left
        status, data = _driver(tmp_path, left, right)
        assert status == 1
        assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
        # A separate wire edit must not hide the semantic conflict.
        assert _merge(BASE, left, right.replace(b"xy 10", b"xy 20")).conflicts


@pytest.mark.parametrize(
    ("old", "new"),
    [(b"unit 1", b"unit 2"), (b'path "/"', b'path "/other"'), (b"demo", b"other")],
)
def test_same_reference_in_distinct_scopes_is_valid(old: bytes, new: bytes) -> None:
    base = _sheet(R12, R13.replace(old, new))
    result = _merge(base, base.replace(b"R12", b"R14"), base.replace(b"R13", b"R14"))
    assert not result.conflicts


def test_instance_only_reference_collision() -> None:
    ours = BASE.replace(b'reference "R12"', b'reference "R14"')
    theirs = BASE.replace(b'reference "R13"', b'reference "R14"')
    assert _merge(BASE, ours, theirs).conflicts


def test_unit_change_and_rename_create_a_collision() -> None:
    base = _sheet(R12, R13.replace(b"unit 1", b"unit 2"))
    units = base.replace(b"unit 1", b"unit 2")
    renamed = base.replace(b"R12", b"R13")
    for left, right in ((units, renamed), (renamed, units)):
        assert _merge(base, left, right).conflicts


def test_preexisting_collision_on_one_side_is_not_created_by_merge() -> None:
    annotated = BASE.replace(b"R12", b"R14").replace(b"R13", b"R14")
    edited = BASE.replace(b"10k", b"22k", 1)
    assert not _merge(BASE, annotated, edited).conflicts


def test_wire_change_does_not_mask_inconsistent_instance_rename() -> None:
    base = BASE.replace(b'reference "R12"', b'reference "R7"')
    renamed = base.replace(b'"R12"', b'"R2"').replace(b"xy 10", b"xy 20")
    assert _merge(base, BASE, renamed).conflicts


def test_lib_id_change_with_cached_lib_name_and_unmodeled_edit() -> None:
    base = BASE.replace(b"(lib_id", b'(lib_name "Device:R") (lib_id')
    changed = base.replace(b'lib_id "Device:R"', b'lib_id "Device:C"', 1)
    flagged = base.replace(b"in_bom yes", b"in_bom no", 1)
    assert _merge(base, changed, flagged).conflicts


def test_lib_id_change_and_edit_to_another_uuid_merge() -> None:
    replaced = _sheet(CAPACITOR, R13)
    edited = _sheet(R12, R13.replace(b"10k", b"22k"))
    for ours, theirs in ((replaced, edited), (edited, replaced)):
        result = _merge(BASE, ours, theirs)
        assert not result.conflicts
        rendered = ADAPTER.render(result.document, original=ours)
        assert rendered == replaced.replace(b"10k", b"22k")


def test_symbol_addition_with_updated_library_uses_text_merge(tmp_path: Path) -> None:
    edited = BASE.replace(b"10k", b"22k", 1)
    added = _sheet(R12, R13, _symbol("third", "R15", 30)).replace(
        b'(symbol "Device:R")', b'(symbol "Device:R" (property "Value" "R"))'
    )
    expected = added.replace(b"10k", b"22k", 1)
    assert _driver(tmp_path, edited, added) == (0, expected)
    assert _driver(tmp_path, added, edited) == (0, expected)
