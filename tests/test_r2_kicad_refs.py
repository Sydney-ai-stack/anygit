"""KiCad instance annotations and ambiguous legacy symbol identities."""

import pytest

from anygit.adapter import Adapter
from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import _merge_bytes


def _sheet(*parts: str) -> bytes:
    body = "\n  ".join(parts)
    return f'''(kicad_sch
  (lib_symbols (symbol "Device:R"))
  (wire (pts (xy 0 0) (xy 10 0)) (uuid "wire"))
  {body}
)
'''.encode()


def _project(project: str, ref: str, unit: int = 1) -> str:
    return f'''(project "{project}"
        (path "/{project}"
          (reference "{ref}")
          (unit {unit})
        )
      )'''


def _part(
    key: str, first: str, second: str, *, demo_unit: int = 1,
    other_unit: int = 1, swap: bool = False,
) -> str:
    projects = [_project("demo", first, demo_unit), _project("other", second, other_unit)]
    if swap:
        projects.reverse()
    return f'''(symbol
    (lib_id "Device:R")
    (unit {demo_unit})
    (uuid "{key}")
    (property "Reference" "{first}")
    (instances
      {projects[0]}
      {projects[1]}
    )
  )'''


def _require_conflict(
    base: bytes, left: bytes, right: bytes, *, check_coverage: bool = False
) -> None:
    for ours, theirs in ((left, right), (right, left)):
        result = ADAPTER.merge(*(ADAPTER.parse(x) for x in (base, ours, theirs)))
        assert result.conflicts
        data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, ours, theirs)
        assert status == 1
        assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
        # Round-2 core verifies both hunk choices. Neither may silently include
        # two R12s in the second project outside the wire conflict.
        if check_coverage and hasattr(Adapter, "identity_blocks"):
            assert data == (
                b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
                + b"=======\n" + theirs + b">>>>>>> theirs\n"
            )


@pytest.mark.parametrize("wire_conflict", [False, True])
def test_second_project_reference_collision(wire_conflict: bool) -> None:
    base = _sheet(_part("A", "R12", "R22"), _part("B", "R13", "R14"))
    ours = _sheet(_part("A", "R15", "R22"), _part("B", "R13", "R12"))
    theirs = base.replace(b"R22", b"R12")
    if wire_conflict:
        ours = ours.replace(b"xy 10", b"xy 50")
        theirs = theirs.replace(b"xy 10", b"xy 70")
    _require_conflict(base, ours, theirs, check_coverage=wire_conflict)
    # A choice of either wire still leaves the combined second project invalid.
    for side, choice in enumerate((ours, theirs)):
        candidate = ours.replace(b"R22", b"R12")
        if wire_conflict and choice == theirs:
            candidate = candidate.replace(b"xy 50", b"xy 70")
        assert not ADAPTER.validate_merge(base, ours, theirs, candidate, side)


def test_first_project_rename_does_not_change_second_project() -> None:
    base = _sheet(_part("A", "R12", "R22"), _part("B", "R13", "R14"))
    ours = base.replace(b"R12", b"R14")
    theirs = base.replace(b"R22", b"R12")
    expected = _sheet(_part("A", "R14", "R12"), _part("B", "R13", "R14"))
    for left, right in ((ours, theirs), (theirs, ours)):
        assert _merge_bytes(ADAPTER, "demo.kicad_sch", base, left, right) == (expected, 0)


def test_combined_instance_unit_and_reference_collide() -> None:
    second = _part("B", "U2", "U4", other_unit=2)
    base = _sheet(_part("A", "U1", "U3"), second)
    ours = _sheet(_part("A", "U1", "U3", other_unit=2), second)
    theirs = _sheet(_part("A", "U1", "U4"), second)
    # Each tip is valid. Only their combination gives A and B unit 2 of U4.
    _require_conflict(base, ours, theirs)


def test_concurrent_additions_of_same_instance_path() -> None:
    base = _sheet(_part("A", "R12", "R22"))
    demo = _project("demo", "R12").encode()
    path = b'(path "/new" (reference "R14") (unit 1))'
    before = demo.replace(b'(path "/demo"', path + b'\n        (path "/demo"')
    after = demo.replace(
        b'\n      )', b'\n        ' + path.replace(b"R14", b"R15") + b'\n      )'
    )
    ours, theirs = base.replace(demo, before), base.replace(demo, after)
    _require_conflict(base, ours, theirs)


def test_duplicate_instance_path_is_invalid_even_with_identical_annotations() -> None:
    base = _sheet(_part("A", "R12", "R22"))
    project = _project("demo", "R12").encode()
    with pytest.raises(ValueError, match="duplicate KiCad instance path"):
        ADAPTER.parse(base.replace(project, project + b"\n      " + project))


def test_unit_edit_stays_on_reordered_project() -> None:
    second = _part("B", "U2", "U1", other_unit=2)
    base = _sheet(_part("A", "U1", "U1"), second)
    ours = _sheet(_part("A", "U1", "U1", swap=True), second)
    theirs = _sheet(_part("A", "U1", "U1", demo_unit=2), second)
    expected = _sheet(_part("A", "U1", "U1", swap=True, demo_unit=2), second)
    for left, right in ((ours, theirs), (theirs, ours)):
        data, status = _merge_bytes(ADAPTER, "demo.kicad_sch", base, left, right)
        if status == 0:
            assert data == expected
        else:
            assert status == 1 and b"<<<<<<< ours" in data and b">>>>>>> theirs" in data


@pytest.mark.parametrize("delete", [False, True], ids=["divergent-renames", "delete-rename"])
def test_ambiguous_uuid_less_rename(delete: bool) -> None:
    base = _sheet('''(symbol
    (lib_id "Device:R")
    (property "Reference" "R12")
    (pin "1" (uuid "first-pin"))
    (pin "2" (uuid "second-pin"))
    (instances (project "demo" (path "/" (reference "R12") (unit 1))))
  )''')
    left = _sheet() if delete else base.replace(b"R12", b"R15")
    right = base.replace(b"R12", b"R14")
    ours = ADAPTER.render(ADAPTER.parse(left), original=base)
    theirs = ADAPTER.render(ADAPTER.parse(right), original=base)
    _require_conflict(base, ours, theirs)
