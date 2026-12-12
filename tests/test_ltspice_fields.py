"""LTspice field edits preserve neighboring parameters and expressions."""

from __future__ import annotations

import pytest

from anygit.adapters.ltspice import ADAPTER

SYMBOL = (
    b"Version 4\nSHEET 1 880 680\n"
    b"SYMBOL res 0 0 R0\nSYMATTR InstName R1\n"
)
WITH_VALUE = SYMBOL + b"SYMATTR Value 10k\nSYMATTR "


@pytest.mark.parametrize("attribute", [b"SpiceLine", b"SpiceLine2"])
def test_edit_tolerance_token(attribute: bytes) -> None:
    params = b' label="not tol=1"\tToL={a + b}  pwr=0.25\t\n'
    original = WITH_VALUE + attribute + params
    document = ADAPTER.parse(original)
    assert document.components["R1"]["tolerance"] == "{a + b}"
    document.components["R1"]["tolerance"] = "{c + d}"
    expected = original.replace(b"{a + b}", b"{c + d}")
    assert ADAPTER.render(document, original) == expected


@pytest.mark.parametrize("attribute", [b"SpiceLine", b"SpiceLine2"])
def test_remove_tolerance_token(attribute: bytes) -> None:
    original = WITH_VALUE + attribute + b" pwr=0.25 tol=1% temp=10\t tc=0\n"
    document = ADAPTER.parse(original)
    del document.components["R1"]["tolerance"]
    rendered = ADAPTER.render(document, original)
    assert rendered in (
        original.replace(b"tol=1% ", b""),
        original.replace(b"tol=1%", b""),
    )
    assert ADAPTER.parse(rendered).components == document.components


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (b"SpiceLine 1%", b"SpiceLine tol=0.05"),
        (b"SpiceLine2 pwr=0.25", b"SpiceLine2 pwr=0.25 tol=5%"),
        (b"SpiceLine tol=1% temp=10", b"SpiceLine temp=10"),
        (b'SpiceLine tol="a + b" tc=0', b'SpiceLine tol="c + d" tc=0'),
        (b"SpiceLine tol={a + b}", b"SpiceLine tol={c + d}"),
        (b"SpiceLine tol = {a + {b * c}} pwr=1", b"SpiceLine tol = 1% pwr=1"),
    ],
)
def test_merge_tolerance_preserves_spice_line(before: bytes, after: bytes) -> None:
    base = WITH_VALUE + before + b"\n"
    ours = base.replace(b"10k", b"4.7k")
    theirs = base.replace(before, after)
    result = ADAPTER.merge(
        ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )
    assert not result.conflicts
    rendered = ADAPTER.render(result.document, ours)
    assert rendered == ours.replace(before, after)
    assert ADAPTER.parse(rendered).components == result.document.components


@pytest.mark.parametrize("value", [b"10k", b"{a + b}", b"PULSE (0 5 0 1n 1n 1u 5u)"])
def test_edit_value_token(value: bytes) -> None:
    original = SYMBOL + b"SYMATTR Value  " + value + b"\t tc=0  pwr=0.25\n"
    document = ADAPTER.parse(original)
    document.components["R1"]["value"] = "4.7k"
    assert ADAPTER.render(document, original) == original.replace(value, b"4.7k")


@pytest.mark.parametrize("prefix", [b"SpiceLine tol=", b"Value V="])
def test_divergent_expression_edits_conflict(prefix: bytes) -> None:
    base = SYMBOL + b"SYMATTR " + prefix + b"1 + 2 tc=0\n"
    ours = base.replace(b"1 + 2", b"3 + 2")
    theirs = base.replace(b"1 + 2", b"1 + 4")
    result = ADAPTER.merge(
        ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )
    assert result.conflicts
    assert ADAPTER.render(result.document, ours) == ours


def test_merge_value_and_trailing_parameter() -> None:
    base = SYMBOL + b"SYMATTR Value 10k\t tc=0  pwr=0.25\n"
    ours = base.replace(b"tc=0", b"tc=1")
    theirs = base.replace(b"10k", b"4.7k")
    result = ADAPTER.merge(
        ADAPTER.parse(base), ADAPTER.parse(ours), ADAPTER.parse(theirs)
    )
    assert not result.conflicts
    assert ADAPTER.render(result.document, ours) == ours.replace(b"10k", b"4.7k")
