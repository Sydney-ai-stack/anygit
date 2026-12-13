"""Exercise the KiCad merge driver with concurrent edits to one schematic."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import run

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"
BASE = FIXTURES / "base.kicad_sch"
OURS = FIXTURES / "r12_value_4k7.kicad_sch"


def _merge(tmp_path: Path, ours: bytes, incoming: bytes) -> tuple[int, bytes]:
    ancestor = tmp_path / "base"
    current = tmp_path / "ours"
    other = tmp_path / "theirs"
    ancestor.write_bytes(BASE.read_bytes())
    current.write_bytes(ours)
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

    status, merged = _merge(tmp_path, OURS.read_bytes(), incoming)

    assert status == 0
    assert merged.count(definition) == 1
    assert merged.count(symbol) == 1
    assert merged.count(b'(lib_id "Device:R")') == 1
    assert b'(property "Value" "4.7k"' in merged
    assert len(ADAPTER.parse(merged).components) == 2


def test_driver_reannotates_symbol_and_instance(tmp_path: Path) -> None:
    incoming = BASE.read_bytes().replace(b'"R12"', b'"R2"')
    status, merged = _merge(tmp_path, OURS.read_bytes(), incoming)
    assert status == 0
    assert merged == OURS.read_bytes().replace(b'"R12"', b'"R2"')


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param(b"(xy 10 0)", b"(xy 20 0)", id="wire"),
        pytest.param(b'"Value" "R"', b'"Value" "Resistor"', id="library"),
        pytest.param(
            b"  (symbol\n",
            b'  (wire (pts (xy 5 0) (xy 5 10)))\n'
            b'  (symbol (lib_id "Device:R") (at 5 10 0)\n'
            b'    (uuid "77777777-7777-7777-7777-777777777777")\n'
            b'    (property "Reference" "R13") (property "Value" "1k"))\n'
            b'  (symbol\n',
            id="symbol-and-wire",
        ),
    ],
)
def test_driver_preserves_value_and_schematic_edit(
    tmp_path: Path, old: bytes, new: bytes
) -> None:
    value = OURS.read_bytes()
    edited = BASE.read_bytes().replace(old, new)
    expected = value.replace(old, new)
    assert _merge(tmp_path, value, edited) == (0, expected)
    assert _merge(tmp_path, edited, value) == (0, expected)


def test_driver_combines_independent_symbol_layout_edits(tmp_path: Path) -> None:
    base = BASE.read_bytes()
    moved = base.replace(b"(at 25.4 25.4 0)", b"(at 30 25.4 0)")
    flagged = base.replace(b"(dnp no)", b"(dnp yes)")
    expected = moved.replace(b"(dnp no)", b"(dnp yes)")
    assert _merge(tmp_path, moved, flagged) == (0, expected)
    assert _merge(tmp_path, flagged, moved) == (0, expected)


def test_git_rebase_replays_wire_move_over_value_change(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=git_repo, check=True)

    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    sheet = git_repo / "demo.kicad_sch"
    sheet.write_bytes(BASE.read_bytes())
    assert run(["init", str(git_repo)]) == 0
    git("add", "--all")
    git("commit", "-m", "base")
    sheet.write_bytes(OURS.read_bytes())
    git("commit", "-am", "change value")
    git("branch", "value")
    git("checkout", "-b", "wire", "HEAD^")
    sheet.write_bytes(BASE.read_bytes().replace(b"(xy 10 0)", b"(xy 20 0)"))
    git("commit", "-am", "move wire")

    trace = git_repo.parent / "rebase.trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    git("rebase", "--merge", "value")
    assert b"merge-driver" in trace.read_bytes()
    assert sheet.read_bytes() == OURS.read_bytes().replace(b"(xy 10 0)", b"(xy 20 0)")
