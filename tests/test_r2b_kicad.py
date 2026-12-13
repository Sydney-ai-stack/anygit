"""Round-2 cross-review regressions: nested object identity and focused hunks."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import _merge_bytes
from r2_git import git, setup

SYMBOL_UUID = "44444444-4444-4444-4444-444444444444"
HEADER = b'''(kicad_sch
  (version 20231120)
  (generator "eeschema")
  (uuid "00000000-0000-0000-0000-000000000001")
  (paper "A4")
  (lib_symbols
    (symbol "Device:R"
      (property "Reference" "R")
      (property "Value" "R")
    )
  )
'''


def _symbol(value: str) -> bytes:
    return f'''  (symbol
    (lib_id "Device:R")
    (at 25.4 25.4 0)
    (unit 1)
    (exclude_from_sim no)
    (in_bom yes)
    (on_board yes)
    (dnp no)
    (uuid "{SYMBOL_UUID}")
    (property "Reference" "R12"
      (at 25.4 22.86 0)
    )
    (property "Value" "{value}"
      (at 25.4 27.94 0)
    )
    (property "Footprint" "Resistor_SMD:R_0805_2012Metric"
      (at 25.4 30.48 0)
    )
    (pin "1"
      (uuid "55555555-5555-5555-5555-555555555555")
    )
    (instances
      (project "demo"
        (path "/"
          (reference "R12")
          (unit 1)
        )
      )
    )
  )
'''.encode()


def _sheet(*items: bytes, value: str = "10k") -> bytes:
    body = b"".join(b"  " + item + b"\n" for item in items)
    return HEADER + body + _symbol(value) + b")\n"


def _assert_whole_conflict(
    base: bytes, ours: bytes, theirs: bytes, *, clash: bool = False
) -> None:
    """Neither merge direction may leave any of the edits outside the markers."""
    if clash:
        # An unrelated field conflict bypasses the usual clean-merge checks.
        value = b'(property "Value" "10k"'
        assert value in base and value in ours and value in theirs
        ours = ours.replace(value, b'(property "Value" "47k"', 1)
        theirs = theirs.replace(value, b'(property "Value" "22k"', 1)
    for source in (base, ours, theirs):
        ADAPTER.parse(source)
    for left, right in ((ours, theirs), (theirs, ours)):
        data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, left, right)
        assert status == 1
        assert data == (
            b"<<<<<<< ours\n" + left + b"||||||| base\n" + base
            + b"=======\n" + right + b">>>>>>> theirs\n"
        )


def _rule_area(n: int, x: int, dnp: str = "no") -> bytes:
    """KiCad keeps a rule area's only UUID inside its polyline."""
    return f'''(rule_area
    (exclude_from_sim no)
    (in_bom yes)
    (on_board yes)
    (dnp {dnp})
    (polyline
      (pts
        (xy {x} 0) (xy {x + 40} 0) (xy {x + 40} 40) (xy {x} 40)
      )
      (stroke
        (width 0)
        (type dash)
      )
      (fill
        (type none)
      )
      (uuid "eeeeeeee-0000-0000-0000-00000000000{n}")
    )
  )'''.encode()


def _table(n: int, text: str, y: int, external: str = "yes") -> bytes:
    """A KiCad table has no UUID of its own, only its cells do."""
    return f'''(table
    (column_count 1)
    (border
      (external {external})
      (header yes)
      (stroke
        (width 0.1524)
        (type solid)
      )
    )
    (column_widths 20)
    (row_heights 5)
    (cells
      (table_cell "{text}"
        (exclude_from_sim no)
        (at 10 {y} 0)
        (size 20 5)
        (margins 0.9 0.9 0.9 0.9)
        (span 1 1)
        (fill
          (type none)
        )
        (effects
          (font
            (size 1.27 1.27)
          )
          (justify left top)
        )
        (uuid "dddddddd-0000-0000-0000-00000000000{n}")
      )
    )
  )'''.encode()


def _hierarchical_sheet(name: str = "Power", file: str = "power.kicad_sch") -> bytes:
    return f'''(sheet
    (at 100 50)
    (size 20 10)
    (fields_autoplaced yes)
    (stroke
      (width 0.1524)
      (type solid)
    )
    (fill
      (color 0 0 0 0.0000)
    )
    (uuid "ffffffff-0000-0000-0000-000000000001")
    (property "Sheetname" "{name}"
      (at 100 49 0)
    )
    (property "Sheetfile" "{file}"
      (at 100 61 0)
    )
    (instances
      (project "demo"
        (path "/"
          (page "2")
        )
      )
    )
  )'''.encode()


@pytest.fixture
def driver_repo(git_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run Git's configured driver against this checkout's sources."""
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    return git_repo


def _git_merge(
    repo: Path, base: bytes, ours: bytes, theirs: bytes
) -> tuple[int, str, bytes]:
    """Merge with real Git, returning its status, stderr and the worktree file."""
    path = "demo.kicad_sch"
    setup(repo, path, base)
    sheet = repo / path
    git(repo, "checkout", "-b", "theirs")
    sheet.write_bytes(theirs)
    git(repo, "commit", "-am", "theirs")
    git(repo, "checkout", "-b", "ours", "HEAD^")
    sheet.write_bytes(ours)
    git(repo, "commit", "-am", "ours")
    result = subprocess.run(
        ["git", "merge", "--no-edit", "theirs"], cwd=repo, capture_output=True, text=True
    )
    unmerged = git(repo, "ls-files", "-u").splitlines()
    assert len(unmerged) == (3 if result.returncode else 0), result.stderr
    return result.returncode, result.stderr, sheet.read_bytes()


def _git_merge_file(base: bytes, ours: bytes, theirs: bytes, tmp_path: Path) -> bytes:
    paths = []
    for name, data in (("o", ours), ("b", base), ("t", theirs)):
        (tmp_path / name).write_bytes(data)
        paths.append(str(tmp_path / name))
    result = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True)
    assert result.returncode == 0, "plain Git must merge these cleanly"
    return result.stdout


# N1: rule areas and tables carry their UUIDs in nested children.

RULE_BASE = _sheet(_rule_area(1, 10), _rule_area(2, 100))
RULE_SWAPPED = _sheet(_rule_area(2, 100), _rule_area(1, 10))
RULE_DNP = _sheet(_rule_area(1, 10, dnp="yes"), _rule_area(2, 100))
RULE_CORRECT = _sheet(_rule_area(2, 100), _rule_area(1, 10, dnp="yes"))

TABLE_BASE = _sheet(_table(1, "Assembly notes", 10), _table(2, "Test notes", 20))
TABLE_SWAPPED = _sheet(_table(2, "Test notes", 20), _table(1, "Assembly notes", 10))
TABLE_EDITED = _sheet(
    _table(1, "Assembly notes", 10, external="no"), _table(2, "Test notes", 20)
)
TABLE_CORRECT = _sheet(
    _table(2, "Test notes", 20), _table(1, "Assembly notes", 10, external="no")
)

SWAP_CASES = [
    pytest.param(RULE_BASE, RULE_SWAPPED, RULE_DNP, RULE_CORRECT, id="rule_area"),
    pytest.param(TABLE_BASE, TABLE_SWAPPED, TABLE_EDITED, TABLE_CORRECT, id="table"),
]


@pytest.mark.parametrize(("base", "swapped", "edited", "correct"), SWAP_CASES)
def test_reorder_cannot_carry_an_edit_to_a_sibling_object(
    base: bytes, swapped: bytes, edited: bytes, correct: bytes, tmp_path: Path
) -> None:
    # Plain Git applies the edit to whichever block now comes first.
    wrong = _git_merge_file(base, swapped, edited, tmp_path)
    assert wrong != correct
    for left, right in ((swapped, edited), (edited, swapped)):
        assert ADAPTER.validate_merge(base, left, right, correct, None)
        assert not ADAPTER.validate_merge(base, left, right, wrong, None)
        data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, left, right)
        assert status == 1 or data == correct


@pytest.mark.parametrize(("base", "swapped", "edited", "correct"), SWAP_CASES)
@pytest.mark.parametrize("swap_ours", [True, False], ids=["ours-swaps", "theirs-swaps"])
def test_git_merge_reorder_plus_edit_conflicts_or_lands_correctly(
    driver_repo: Path,
    base: bytes,
    swapped: bytes,
    edited: bytes,
    correct: bytes,
    swap_ours: bool,
) -> None:
    ours, theirs = (swapped, edited) if swap_ours else (edited, swapped)
    status, _, merged = _git_merge(driver_repo, base, ours, theirs)
    assert status == 1 or merged == correct
    assert status == 1  # The adapter does not splice object moves today.


def test_rule_areas_track_their_nested_uuid() -> None:
    objects = ADAPTER.parse(RULE_BASE).uuid_nodes()
    assert {key for key in objects if key.startswith("rule_area:")} == {
        "rule_area:eeeeeeee-0000-0000-0000-000000000001",
        "rule_area:eeeeeeee-0000-0000-0000-000000000002",
    }
    tables = ADAPTER.parse(TABLE_BASE).uuid_nodes()
    assert {key for key in tables if key.startswith("table:")} == {
        "table:dddddddd-0000-0000-0000-000000000001",
        "table:dddddddd-0000-0000-0000-000000000002",
    }


def test_edits_to_different_rule_areas_still_merge(driver_repo: Path) -> None:
    moved = _sheet(_rule_area(1, 10), _rule_area(2, 110))
    expected = _sheet(_rule_area(1, 10, dnp="yes"), _rule_area(2, 110))
    assert _git_merge(driver_repo, RULE_BASE, moved, RULE_DNP)[::2] == (0, expected)


def test_disjoint_edits_inside_one_rule_area_still_merge(tmp_path: Path) -> None:
    moved = _sheet(_rule_area(1, 20), _rule_area(2, 100))
    expected = _sheet(_rule_area(1, 20, dnp="yes"), _rule_area(2, 100))
    assert _git_merge_file(RULE_BASE, moved, RULE_DNP, tmp_path) == expected
    for left, right in ((moved, RULE_DNP), (RULE_DNP, moved)):
        assert _merge_bytes(ADAPTER, "demo.kicad_sch", RULE_BASE, left, right) == (
            expected, 0
        )


# N5: one side renames a sheet, the other changes its file name.


def test_sheet_name_and_file_edits_merge_like_git(
    driver_repo: Path, tmp_path: Path
) -> None:
    base = _sheet(_hierarchical_sheet())
    renamed = _sheet(_hierarchical_sheet(name="PSU"))
    refiled = _sheet(_hierarchical_sheet(file="psu.kicad_sch"))
    expected = _sheet(_hierarchical_sheet(name="PSU", file="psu.kicad_sch"))
    assert _git_merge_file(base, renamed, refiled, tmp_path) == expected
    assert _merge_bytes(ADAPTER, "demo.kicad_sch", base, refiled, renamed) == (
        expected, 0
    )
    assert _git_merge(driver_repo, base, renamed, refiled)[::2] == (0, expected)


def test_same_sheet_property_clash_still_conflicts() -> None:
    base = _sheet(_hierarchical_sheet())
    ours = _sheet(_hierarchical_sheet(name="PSU"))
    theirs = _sheet(_hierarchical_sheet(name="Supply"))
    wrong = _sheet(_hierarchical_sheet(name="PSU", file="psu.kicad_sch"))
    assert not ADAPTER.validate_merge(base, ours, theirs, ours, None)
    assert ADAPTER.validate_merge(base, ours, theirs, ours, 0)
    assert ADAPTER.validate_merge(base, ours, theirs, theirs, 1)
    assert not ADAPTER.validate_merge(base, ours, theirs, wrong, 0)
    data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, ours, theirs)
    assert status == 1
    assert data.count(b"<<<<<<< ours\n") == 1
    assert b'"PSU"' in data and b'"Supply"' in data


def _wired_sheet(vin: int, vout: int) -> bytes:
    # Git puts adjacent pin lines in one hunk but merges both wires separately.
    pins = (
        f'    (pin "VIN" input (at 100 {vin} 180) (uuid "in"))\n'
        f'    (pin "VOUT" output (at 120 {vout} 0) (uuid "out"))\n'
    ).encode()
    sheet = _hierarchical_sheet().replace(b"    (instances", pins + b"    (instances")
    return _sheet(
        f'(wire\n    (pts (xy 80 {vin}) (xy 100 {vin}))\n    (uuid "w1"))'.encode(),
        f'(wire\n    (pts (xy 120 {vout}) (xy 140 {vout}))\n    (uuid "w2"))'.encode(),
        sheet,
    )


@pytest.mark.parametrize("clash", [False, True])
def test_sheet_pin_moves_keep_both_wires_inside_markers(clash: bool) -> None:
    base = _wired_sheet(55, 57)
    ours, theirs = _wired_sheet(56, 57), _wired_sheet(55, 58)
    # The two Git hunk choices both contain the two wire moves.
    wrong = ours.replace(b"(xy 120 57) (xy 140 57)", b"(xy 120 58) (xy 140 58)")
    assert not ADAPTER.validate_merge(base, ours, theirs, wrong, 0)
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("clash", [False, True])
def test_type_change_keeps_deleted_route_inside_markers(clash: bool) -> None:
    graphic = b'(polyline\n    (pts (xy 80 55) (xy 100 55))\n    (uuid "graphic"))'
    label = b'(label "VIN" (at 80 55 180) (uuid "start"))'
    route = (
        b'(wire (pts (xy 80 55) (xy 90 55)) (uuid "w1"))',
        b'(wire (pts (xy 90 55) (xy 100 55)) (uuid "w2"))',
    )
    base = _sheet(graphic, label, *route)
    ours = _sheet(graphic.replace(b"polyline", b"wire"), label)
    edited = graphic.replace(b"(xy 100 55)", b"(xy 100 55) (xy 100 49)")
    theirs = _sheet(edited, label, *route)
    # Choosing the graphic alone cannot restore the removed route.
    assert not ADAPTER.validate_merge(base, ours, theirs, _sheet(edited, label), 1)
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("clash", [False, True])
def test_sheet_file_change_conflicts_with_pin_rename(clash: bool) -> None:
    base = _wired_sheet(55, 57)
    ours = base.replace(b"power.kicad_sch", b"audio.kicad_sch")
    theirs = base.replace(b'"VOUT"', b'"SOUT"')
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("case", ["wire", "text"])
def test_type_change_without_drawing_uuid(case: str) -> None:
    if case == "wire":
        base = _sheet(b"(polyline\n    (pts\n      (xy 0 0)\n      (xy 10 0)))")
        ours = base.replace(b"(polyline", b"(wire")
        theirs = base.replace(b"(xy 10 0)", b"(xy 10 0) (xy 10 10)")
    else:
        base = _sheet(b'(label "CORE"\n    (at 10 20 0)\n  )')
        ours = base.replace(b"(label", b"(text")
        theirs = base.replace(
            b"(at 10 20 0)", b'(at 10 20 0)\n    (property "Netclass" "Power")'
        )
    _assert_whole_conflict(base, ours, theirs)


@pytest.mark.parametrize(
    ("shape", "first", "last", "moved_first", "moved_last"),
    [
        ("bus_entry", "at 50 20", "size 2 2", "at 50 24", "size -2 2"),
        ("arc", "start 10 10", "end 30 10", "start 10 20", "end 30 20"),
        ("rectangle", "start 10 10", "end 30 30", "start 20 20", "end 20 20"),
    ],
)
def test_geometry_must_come_from_one_side(
    shape: str, first: str, last: str, moved_first: str, moved_last: str
) -> None:
    def drawing(start: str, end: str) -> bytes:
        middle = "mid 20 20" if shape == "arc" else "stroke (width 0)"
        return _sheet(
            f'({shape}\n    ({start})\n    ({middle})\n    ({end})\n    (uuid "shape"))'.encode()
        )

    _assert_whole_conflict(
        drawing(first, last), drawing(moved_first, last), drawing(first, moved_last)
    )


def test_net_chain_reorder_cannot_transfer_net_class() -> None:
    data = b'(net_chain "DATA"\n    (nets "D0" "D1")\n    (net_class "Default")\n  )'
    ctrl = data.replace(b"DATA", b"CTRL").replace(b"D0", b"CLK").replace(b"D1", b"RST")
    base = _sheet(data, ctrl)
    ours = _sheet(ctrl, data)
    theirs = _sheet(data.replace(b"Default", b"Fast"), ctrl)
    _assert_whole_conflict(base, ours, theirs)


# N2: one field clash keeps Git's focused hunk instead of whole-file markers.


def _focused(current: str, other: str) -> bytes:
    hunk = (
        f'<<<<<<< ours\n    (property "Value" "{current}"\n'
        '||||||| base\n    (property "Value" "10k"\n'
        f'=======\n    (property "Value" "{other}"\n>>>>>>> theirs\n'
    ).encode()
    line = f'    (property "Value" "{current}"\n'.encode()
    return _sheet(value=current).replace(line, hunk)


@pytest.mark.parametrize(("current", "other"), [("2k2", "4k7"), ("4k7", "2k2")])
def test_single_value_clash_keeps_a_focused_hunk(
    driver_repo: Path, current: str, other: str
) -> None:
    base = _sheet()
    status, stderr, merged = _git_merge(
        driver_repo, base, _sheet(value=current), _sheet(value=other)
    )
    assert status == 1
    assert merged == _focused(current, other)
    assert merged.count(b"<<<<<<<") == 1
    assert len(merged.splitlines()) == len(base.splitlines()) + 6
    assert f"R12 value: base='10k' ours='{current}' theirs='{other}'" in stderr


def test_value_clash_in_process_keeps_a_focused_hunk() -> None:
    base, ours, theirs = _sheet(), _sheet(value="2k2"), _sheet(value="4k7")
    data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, ours, theirs)
    assert (data, status) == (_focused("2k2", "4k7"), 1)


def test_conflict_key_is_the_uuid_but_displays_the_reference() -> None:
    result = ADAPTER.merge(
        *(ADAPTER.parse(data) for data in (_sheet(), _sheet(value="2k2"), _sheet(value="4k7")))
    )
    (conflict,) = result.conflicts
    assert conflict.key == SYMBOL_UUID
    assert hash(conflict.key) == hash(SYMBOL_UUID)
    assert f"{conflict.key} {conflict.field}" == "R12 value"
    assert str(conflict.key) == "R12"


@pytest.mark.parametrize("protocol", [0, 1])
def test_conflict_key_preserves_uuid_with_legacy_pickle(protocol: int) -> None:
    import pickle

    result = ADAPTER.merge(
        *(ADAPTER.parse(data) for data in (_sheet(), _sheet(value="2k2"), _sheet(value="4k7")))
    )
    (conflict,) = result.conflicts
    key = pickle.loads(pickle.dumps(conflict.key, protocol=protocol))
    assert {SYMBOL_UUID: "found"}[key] == "found"
    assert str(key) == "R12"


@pytest.mark.parametrize("clash", [False, True], ids=["clean-text", "value-clash"])
@pytest.mark.parametrize("case", ["trim", "cycle"])
def test_bus_alias_collision_or_cycle_marks_whole_file(case: str, clash: bool) -> None:
    data = b'(bus_alias "DATA"\n    (members "D0" "D1")\n  )'
    ctrl = b'(bus_alias "CTRL"\n    (members "CLK" "RESET")\n  )'
    base = _sheet(data, ctrl)
    if case == "trim":
        left = data.replace(b'"DATA"', b'"BUS"')
        right = ctrl.replace(b'"CTRL"', b'"BUS "')
    else:
        left = data.replace(b'"D1"', b'"D1" "CTRL"')
        right = ctrl.replace(b'"RESET"', b'"RESET" "DATA"')
    with pytest.raises(ValueError):
        ADAPTER.parse(_sheet(left, right))
    _assert_whole_conflict(base, _sheet(left, ctrl), _sheet(data, right), clash=clash)


@pytest.mark.parametrize("case", ["cycle", "duplicate", "missing"])
@pytest.mark.parametrize("clash", [False, True])
def test_invalid_group_membership_marks_whole_file(case: str, clash: bool) -> None:
    free = b'(label "Free" (uuid "free"))'
    first = b'(label "First" (uuid "first"))'
    second = b'(label "Second" (uuid "second"))'
    a = b'(group "A" (uuid "a")\n    (members "first")\n  )'
    b = b'(group "B" (uuid "b")\n    (members "second")\n  )'
    base = _sheet(free, first, second, a, b)
    if case == "cycle":
        ours = base.replace(b'members "first"', b'members "first" "B"')
        theirs = base.replace(b'members "second"', b'members "second" "a"')
    else:
        ours = base.replace(b'members "first"', b'members "first" "free"')
        theirs = (
            base.replace(b'members "second"', b'members "second" "FREE"')
            if case == "duplicate" else _sheet(first, second, a, b)
        )
    _assert_whole_conflict(base, ours, theirs, clash=clash)


# Round-2b review: unsafe combinations must conflict, never merge cleanly.

R2B = Path(__file__).resolve().parent / "r2b_kicad_inputs"  # review repro triples
R2B_CASES = [
    pytest.param("wire_clash", id="type-change-polyline-to-wire"),
    pytest.param("label", id="type-change-label-to-text"),
    pytest.param("pin_resize", id="sheet-resize-vs-pin-move"),
    pytest.param("pin_resize_clash", id="sheet-resize-vs-pin-move-with-value-clash"),
    pytest.param("pin_overlap", id="sheet-pins-coincide"),
    pytest.param("refs_clash", id="instances-checked-when-a-value-clashes"),
    pytest.param("refs", id="instances-removed-vs-displayed"),
    pytest.param("alias_clash", id="bus-alias-reorder-plus-edit"),
    pytest.param("table_dup", id="table-cell-moved-to-two-tables"),
    pytest.param("table_shape", id="table-dimensions-direct-uuid"),
    pytest.param("table_shape_nested", id="table-dimensions-nested-uuid"),
]


@pytest.mark.parametrize("case", R2B_CASES)
@pytest.mark.parametrize("reverse", [False, True], ids=["ours-theirs", "theirs-ours"])
def test_r2b_unsafe_merges_conflict_with_markers(
    driver_repo: Path, case: str, reverse: bool
) -> None:
    base, ours, theirs = ((R2B / case / n).read_bytes() for n in ("base", "ours", "theirs"))
    if reverse:
        ours, theirs = theirs, ours
    status, _, merged = _git_merge(driver_repo, base, ours, theirs)
    assert status == 1
    # Conservative: the whole file is marked, so nothing unsafe sits outside.
    assert merged == (
        b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
        + b"=======\n" + theirs + b">>>>>>> theirs\n"
    )


@pytest.mark.parametrize("case", ["refs", "refs_clash"])
def test_explicit_rename_must_keep_displayed_instance(case: str) -> None:
    base, ours, theirs = ((R2B / case / n).read_bytes() for n in ("base", "ours", "theirs"))
    # Display demo2's R14 while explicitly renaming demo's R13 to R15.
    # Removing demo2 on the other branch would leave only R15.
    ours = ours.replace(b'(reference "R13")', b'(reference "R15")')
    _assert_whole_conflict(base, ours, theirs)


@pytest.mark.parametrize("clash", [False, True], ids=["clean-text", "value-clash"])
def test_legacy_instance_reorder_and_value_edit_conflict(clash: bool) -> None:
    # Two occurrences of the same child symbol need the entire path as key.
    first = b'''    (path "/sheet1/symbol"
      (reference "R13")
      (unit 1)
      (value "10k")
      (footprint "")
    )
'''
    second = first.replace(b"sheet1", b"sheet2").replace(b"R13", b"R14")
    records = b"(symbol_instances\n" + first + second + b"  )"
    base = _sheet(records)
    swapped = records.replace(first + second, second + first)
    edited = records.replace(b"10k", b"47k", 1)
    _assert_whole_conflict(base, _sheet(swapped), _sheet(edited), clash=clash)


@pytest.mark.parametrize("case", ["table_shape", "table_shape_nested"])
@pytest.mark.parametrize("clash", [False, True])
def test_table_span_must_fit_merged_dimensions(case: str, clash: bool) -> None:
    base = (R2B / case / "base").read_bytes()
    ours = base.replace(b"column_count 1", b"column_count 2").replace(
        b"column_widths 20", b"column_widths 20 20"
    ).replace(b"row_heights 5 5", b"row_heights 5")
    theirs = base.replace(b"span 1 1", b"span 1 2", 1).replace(b"span 1 1", b"span 0 0")
    ADAPTER.parse(ours)
    ADAPTER.parse(theirs)
    with pytest.raises(ValueError):  # Overlapping anchors
        ADAPTER.parse(theirs.replace(b"span 0 0", b"span 1 1"))
    with pytest.raises(ValueError):  # Uncovered placeholder
        ADAPTER.parse(theirs.replace(b"span 1 2", b"span 1 1"))
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("clash", [False, True])
def test_deleting_opposite_rows_cannot_empty_anonymous_table(clash: bool) -> None:
    base = _sheet(b'''(table (column_count 1)
    (row_heights
      5

      6
    )
    (cells
      (table_cell "A")

      (table_cell "B")
    )
  )''')
    ours = base.replace(b"      5\n", b"").replace(b'      (table_cell "A")\n', b"")
    theirs = base.replace(b"      6\n", b"").replace(b'      (table_cell "B")\n', b"")
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("clash", [False, True])
def test_cell_uuid_moves_to_different_tables_ignore_case(clash: bool) -> None:
    base, ours, theirs = (
        (R2B / "table_dup" / n).read_bytes() for n in ("base", "ours", "theirs")
    )
    uuid = b"dddddddd-0000-0000-0000-000000000004"
    theirs = theirs.replace(uuid, uuid.upper())
    duplicate = _git_merge_file_text("table_dup").replace(uuid, uuid.upper(), 1)
    with pytest.raises(ValueError):
        ADAPTER.parse(duplicate)
    _assert_whole_conflict(base, ours, theirs, clash=clash)


@pytest.mark.parametrize("clash", [False, True])
def test_same_pin_cannot_move_to_two_sheets(clash: bool) -> None:
    def with_pin(owner: str) -> bytes:
        sheets = []
        for name in ("power", "audio", "clock"):
            pin = '    (pin "VOUT" output (uuid "pin-id"))\n' if name == owner else ""
            sheets.append(f'(sheet (uuid "{name}")\n{pin}  )'.encode())
        return _sheet(*sheets)

    _assert_whole_conflict(
        with_pin("power"), with_pin("audio"), with_pin("clock"), clash=clash
    )


@pytest.mark.parametrize("clash", [False, True])
def test_cell_and_text_cannot_share_a_uuid(clash: bool) -> None:
    cell = _table(1, "Notes", 10)
    text = b'(text_box "Notes" (uuid "dddddddd-0000-0000-0000-000000000001"))'
    with pytest.raises(ValueError):
        ADAPTER.parse(_sheet(cell, text))
    separator = _table(2, "Other", 30)
    _assert_whole_conflict(
        _sheet(separator), _sheet(cell, separator), _sheet(separator, text), clash=clash
    )


def test_r2b_parse_rejects_duplicate_cells_and_bad_table_shape() -> None:
    for case in ("table_dup", "table_shape"):
        merged = _git_merge_file_text(case)
        with pytest.raises(ValueError):
            ADAPTER.parse(merged)


def _git_merge_file_text(case: str) -> bytes:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        paths = []
        for name in ("ours", "base", "theirs"):
            (Path(tmp) / name).write_bytes((R2B / case / name).read_bytes())
            paths.append(str(Path(tmp) / name))
        result = subprocess.run(["git", "merge-file", "-p", *paths], capture_output=True)
        assert result.returncode == 0
        return result.stdout


def test_r2b_conflict_key_survives_copy_pickle_and_asdict() -> None:
    import copy
    import dataclasses
    import pickle

    result = ADAPTER.merge(
        *(ADAPTER.parse(data) for data in (_sheet(), _sheet(value="2k2"), _sheet(value="4k7")))
    )
    (conflict,) = result.conflicts
    for clone in (
        copy.copy(conflict),
        copy.deepcopy(conflict),
        pickle.loads(pickle.dumps(conflict)),
    ):
        assert clone.key == SYMBOL_UUID and str(clone.key) == "R12"
    assert dataclasses.asdict(conflict)["key"] == SYMBOL_UUID
