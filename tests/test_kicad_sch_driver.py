"""Exercise the KiCad merge driver with concurrent edits to one schematic."""

from __future__ import annotations

from pathlib import Path

from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import run

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"
BASE = FIXTURES / "base.kicad_sch"
OURS = FIXTURES / "r12_value_4k7.kicad_sch"


def _merge(tmp_path: Path, incoming: bytes) -> tuple[int, bytes]:
    ancestor = tmp_path / "base"
    current = tmp_path / "ours"
    other = tmp_path / "theirs"
    ancestor.write_bytes(BASE.read_bytes())
    current.write_bytes(OURS.read_bytes())
    other.write_bytes(incoming)
    status = run(
        [
            "merge-driver",
            "--format",
            "kicad_sch",
            str(ancestor),
            str(current),
            str(other),
            "demo.kicad_sch",
        ]
    )
    return status, current.read_bytes()


def test_driver_copies_symbol_and_library_definition(tmp_path: Path) -> None:
    definition = b'''(symbol "Device:C"
      (property "Reference" "C")
      (property "Value" "C")
      (symbol "C_1_1" (rectangle (start -1 1) (end 1 -1)))
    )'''
    symbol = b'''(symbol
    (lib_id "Device:C")
    (at 15 10 90)
    (unit 1)
    (uuid "77777777-7777-7777-7777-777777777777")
    (property "Reference" "C3" (at 15 12 90))
    (property "Value" "100n" (at 15 8 90))
    (property "Footprint" "Capacitor_SMD:C_0603_1608Metric")
    (property "MPN" "keep me")
    (pin "1" (uuid "88888888-8888-8888-8888-888888888888"))
    (pin "2" (uuid "99999999-9999-9999-9999-999999999999"))
    (instances (project "demo" (path "/" (reference "C3") (unit 1))))
  )'''
    incoming = BASE.read_bytes().replace(
        b"(lib_symbols\n", b"(lib_symbols\n    " + definition + b"\n"
    )
    incoming = incoming.removesuffix(b")\n") + b"  " + symbol + b"\n)\n"

    status, merged = _merge(tmp_path, incoming)

    assert status == 0
    assert merged.count(definition) == 1
    assert merged.count(symbol) == 1
    assert merged.count(b'(lib_id "Device:R")') == 1
    assert b'(property "Value" "4.7k"' in merged
    assert len(ADAPTER.parse(merged).components) == 2


def test_driver_reannotates_symbol_and_instance(tmp_path: Path) -> None:
    incoming = BASE.read_bytes().replace(b'"R12"', b'"R2"')
    status, merged = _merge(tmp_path, incoming)
    assert status == 0
    assert merged == OURS.read_bytes().replace(b'"R12"', b'"R2"')


def test_driver_preserves_wire_edit_or_reports_conflict(tmp_path: Path) -> None:
    incoming = BASE.read_bytes().replace(b"(xy 10 0)", b"(xy 20 0)")
    status, merged = _merge(tmp_path, incoming)
    assert status in (0, 1)
    assert b'(property "Value" "4.7k"' in merged
    if status == 0:
        assert merged == OURS.read_bytes().replace(b"(xy 10 0)", b"(xy 20 0)")
