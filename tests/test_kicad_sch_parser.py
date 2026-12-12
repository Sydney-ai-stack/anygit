"""KiCad string parsing, symbol validation, and source byte preservation."""

from __future__ import annotations

from codecs import BOM_UTF8

import pytest

from anygit.adapters.kicad_sch import ADAPTER

UUID = "44444444-4444-4444-4444-444444444444"
PROPERTIES = b'(property "Reference" "R1") (property "Value" "10k")'
SYMBOL = (
    b'(symbol (lib_id "Device:R") (at 10 20 0)\n'
    b'    (uuid "44444444-4444-4444-4444-444444444444")\n'
    b"    " + PROPERTIES + b")"
)
SCHEMATIC = (
    b'(kicad_sch\n  (lib_symbols (symbol "Device:R" (property "Value" "R")))\n'
    b"  " + SYMBOL + b"\n)"
)


def test_string_escapes_decode_and_round_trip_after_edit() -> None:
    encoded = rb'\x32k\040\"1%\"\\path\n\101\xC2\xB5'
    expected = '2k "1%"\\path\nAµ'
    original = SCHEMATIC.replace(b"10k", encoded)
    document = ADAPTER.parse(original)
    assert document.components[UUID]["value"] == expected
    assert ADAPTER.render(document, original=original) == original

    document.components[UUID]["value"] += "!"
    rendered = ADAPTER.render(document, original=original)
    assert ADAPTER.parse(rendered).components[UUID]["value"] == expected + "!"
    assert rendered.count(b"\n") == original.count(b"\n")


def test_numeric_escapes_in_incoming_value_merge_as_bytes() -> None:
    ours = SCHEMATIC.replace(b"R1", b"R2")
    theirs = SCHEMATIC.replace(b"10k", rb"\x32\153")
    result = ADAPTER.merge(
        ADAPTER.parse(SCHEMATIC), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )
    assert not result.conflicts
    assert ADAPTER.render(result.document, original=ours) == ours.replace(b"10k", b"2k")


@pytest.mark.parametrize("encoded", [rb"\x4", rb"\xG2", rb"\777", rb"\q"])
def test_malformed_or_unsupported_escapes_are_rejected(encoded: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(SCHEMATIC.replace(b"10k", encoded))


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"(kicad_sch",
        b"(kicad_sch broken)",
        b'(kicad_sch (text "unfinished))',
        b"(kicad_sch) (kicad_sch)",
        b'(kicad_sch (lib_symbols (symbol "a") (symbol "a")))',
        SCHEMATIC.replace(UUID.encode(), b""),
        SCHEMATIC.replace(b"(uuid", b'(uuid "other") (uuid'),
    ],
)
def test_malformed_schematic_raises_value_error(data: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(data)


def test_deep_nesting_raises_value_error() -> None:
    nested = b"(kicad_sch " + b"(x " * 2000 + b")" * 2001
    with pytest.raises(ValueError):
        ADAPTER.parse(nested)


def test_bom_and_crlf_survive_property_edits_and_insertion() -> None:
    original = BOM_UTF8 + SCHEMATIC.replace(b"\n", b"\r\n")
    document = ADAPTER.parse(original)
    assert ADAPTER.render(document, original=original) == original
    document.components[UUID].update(value="4.7k", footprint="R_0603")
    rendered = ADAPTER.render(document, original=original)
    assert rendered.startswith(BOM_UTF8)
    assert rendered.endswith(b"\r\n)")
    assert b"\n" not in rendered.replace(b"\r\n", b"")
    assert ADAPTER.parse(rendered).components == document.components


def test_inserted_symbol_uses_ours_crlf() -> None:
    base = BOM_UTF8 + SCHEMATIC.replace(b"\n", b"\r\n")
    ours = base.replace(b"10k", b"4.7k")
    incoming = SYMBOL.replace(UUID.encode(), b"88888888-8888-8888-8888-888888888888")
    incoming = incoming.replace(b"R1", b"C2").replace(b"10 20", b"30 40")
    incoming = incoming.replace(b"Device:R", b"Device:C")
    definition = b'(symbol "Device:C"\n      (property "Value" "C"))'
    theirs = SCHEMATIC.replace(b"(lib_symbols", b"(lib_symbols " + definition)
    theirs = theirs[:-1] + b"  " + incoming + b"\n)"
    result = ADAPTER.merge(
        ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )
    assert not result.conflicts
    rendered = ADAPTER.render(result.document, original=ours)
    assert rendered.startswith(BOM_UTF8)
    assert definition.replace(b"\n", b"\r\n") in rendered
    assert incoming.replace(b"\n", b"\r\n") in rendered
    assert b'"4.7k"' in rendered
    assert b"\n" not in rendered.replace(b"\r\n", b"")


@pytest.mark.parametrize(
    "properties",
    [
        b'(property "Value" "10k")',
        b'(property "Reference")',
        b'(property "Reference" "")',
        b'(property "Reference" (at 0 0 0))',
        b'(property "Reference" "R1") (property "Value")',
        b'(property "Reference" "R1") (property "Reference" "R2")',
        b'(property "Reference" "R1") (property "Value" "1k") (property "Value" "2k")',
    ],
)
def test_malformed_symbol_properties_raise_value_error(properties: bytes) -> None:
    with pytest.raises(ValueError):
        ADAPTER.parse(SCHEMATIC.replace(PROPERTIES, properties))


def test_duplicate_symbol_uuid_is_rejected_even_with_different_references() -> None:
    duplicate = SYMBOL.replace(b"R1", b"R2")
    with pytest.raises(ValueError):
        ADAPTER.parse(SCHEMATIC[:-1] + duplicate + b")")


def test_uuid_fallback_requires_unique_reference() -> None:
    no_uuid = SYMBOL.replace(b'(uuid "' + UUID.encode() + b'")', b"")
    original = SCHEMATIC.replace(SYMBOL, no_uuid)
    document = ADAPTER.parse(original)
    assert len(document.components) == 1
    fields = next(iter(document.components.values()))
    fields["value"] = "1k"
    assert ADAPTER.render(document, original=original) == original.replace(b"10k", b"1k")

    for duplicate in (SYMBOL, no_uuid):
        with pytest.raises(ValueError):
            ADAPTER.parse(original[:-1] + duplicate + b")")
