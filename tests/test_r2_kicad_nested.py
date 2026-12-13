"""A shared effects block must follow the named KiCad property it belongs to."""

import pytest

from anygit.adapters.kicad_sch import ADAPTER
from anygit.cli import _merge_bytes


def _sheet(order: str = "RVFD", edit: str = "") -> bytes:
    properties = {
        "R": ("Reference", "R12", "22.86"),
        "V": ("Value", "10k", "27.94"),
        "F": ("Footprint", "R_0805", "30.48"),
        "D": ("Datasheet", "~", "0"),
    }
    lines = [
        "(kicad_sch",
        '  (lib_symbols (symbol "Device:R"))',
        '  (symbol (lib_id "Device:R")',
        '    (uuid "resistor")',
    ]
    for key in order:
        name, value, y = properties[key]
        size = "1.30" if edit == key == "V" else "1.27"
        lines.extend([
            f'    (property "{name}" "{value}"',
            f"      (at 25.4 {y} 0)",
            "      (effects",
            "        (font",
            f"          (size {size} {size})",
            "        )",
        ])
        if key in "FD":
            lines.append("        (hide no)" if key == edit else "        (hide yes)")
        lines.extend(["      )", "    )"])
    lines.extend(['    (pin "1" (uuid "pin-one"))', "  )", ")", ""])
    return "\n".join(lines).encode()


@pytest.mark.parametrize(
    ("order", "edit"),
    [
        pytest.param("RFDV", "F", id="move-value-unhide-footprint"),
        pytest.param("RVDF", "F", id="swap-footprint-datasheet"),
        pytest.param("VFDR", "V", id="move-reference-resize-value"),
    ],
)
def test_reordered_property_effects_stay_with_name(order: str, edit: str) -> None:
    base, moved, edited = _sheet(), _sheet(order), _sheet(edit=edit)
    expected = _sheet(order, edit)
    for ours, theirs in ((moved, edited), (edited, moved)):
        data, status = _merge_bytes(ADAPTER, "nested.kicad_sch", base, ours, theirs)
        if status == 0:
            assert data == expected
        else:
            # An unverifiable positional merge must expose the complete choices.
            assert status == 1
            assert data == (
                b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
                + b"=======\n" + theirs + b">>>>>>> theirs\n"
            )


def test_independent_property_effects_merge_in_place() -> None:
    base = _sheet()
    resized, shown = _sheet(edit="V"), _sheet(edit="F")
    expected = resized.replace(b"(hide yes)", b"(hide no)", 1)
    for ours, theirs in ((resized, shown), (shown, resized)):
        assert _merge_bytes(ADAPTER, "nested.kicad_sch", base, ours, theirs) == (
            expected, 0
        )


@pytest.mark.parametrize("side", [None, 0, 1], ids=["clean", "ours", "theirs"])
def test_validate_merge_checks_property_effects_by_name(side: int | None) -> None:
    base = _sheet()
    moved = _sheet("RFDV")
    edited = _sheet(edit="F")
    correct = _sheet("RFDV", edit="F")
    wrong = _sheet("RFDV", edit="D")
    # Both candidates have the same UUID and modeled field values. Only the
    # nested effects distinguish the requested unhide from a Datasheet edit.
    assert ADAPTER.parse(correct).components == ADAPTER.parse(wrong).components
    for ours, theirs in ((moved, edited), (edited, moved)):
        assert ADAPTER.validate_merge(base, ours, theirs, correct, side)
        assert not ADAPTER.validate_merge(base, ours, theirs, wrong, side)
