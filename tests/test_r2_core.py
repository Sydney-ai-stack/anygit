"""Cross-check rendered sources and text resolutions against the input records."""

import pytest

from anygit.adapter import Document
from anygit.cli import _merge_bytes
from test_r2_driver import Sheet


_R1 = b"PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\n"
_R2 = _R1.replace(b"R1", b"R2")
_BASE = _R1 + _R2
_OURS = _BASE.replace(b"10k", b"20k", 1)
_THEIRS = _R1 + _R2.replace(b"ABC", b"DEF")


class Renderer(Sheet):
    def __init__(self, output: bytes):
        self.output = output

    def unmodeled_changes(self, base_bytes: bytes, side_bytes: bytes) -> bool:
        return False

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return self.output


class OnlyFields(Sheet):
    def identity_blocks(self, data: bytes) -> None:
        return None


@pytest.mark.parametrize(
    "theirs,output",
    [
        pytest.param(_THEIRS, _OURS.replace(b"ABC", b"DEF", 1), id="transferred"),
        pytest.param(_THEIRS, _OURS, id="lost"),
        pytest.param(_THEIRS, _R1, id="missing-identity"),
        pytest.param(_R1, _OURS.removesuffix(_R2).replace(b"ABC", b"DEF"), id="invented"),
        pytest.param(
            _BASE.replace(b"ABC", b"DEF", 1), _OURS, id="lost-in-two-sided-edit",
        ),
        pytest.param(
            _BASE.replace(b"ABC", b"DEF", 1),
            _OURS.replace(b"ABC", b"wrong", 1),
            id="corrupt-two-sided-edit",
        ),
    ],
)
def test_render_cannot_change_unmodeled_content(theirs: bytes, output: bytes) -> None:
    # The modeled fields are right, and even a clean text fallback must not
    # hide the renderer's violation of the identity contract.
    merged, status = _merge_bytes(Renderer(output), "x", _BASE, _OURS, theirs)
    assert status == 1
    assert b"<<<<<<< ours" in merged and _OURS in merged and theirs in merged


@pytest.mark.parametrize("codec", ["utf-8", "utf-16-le", "utf-16-be"])
def test_adjacent_lines_in_same_block_can_merge(codec: str) -> None:
    def encode(data: bytes) -> bytes:
        return data.decode().encode(codec)

    # Value and model are adjacent. Git groups them into one hunk but a
    # render with exactly the two independent substitutions is verifiable.
    theirs = _BASE.replace(b"ABC", b"DEF", 1)
    expected = encode(_OURS.replace(b"ABC", b"DEF", 1))
    assert _merge_bytes(
        Renderer(expected), "x", encode(_BASE), encode(_OURS), encode(theirs)
    ) == (expected, 0)


def test_delete_vs_unmodeled_edit_cannot_resurrect_component() -> None:
    # The field merge sees an unchanged component on theirs and a deletion
    # on ours. Dropping their model edit must still conflict.
    merged, status = _merge_bytes(Renderer(_R1), "x", _BASE, _R1, _THEIRS)
    assert status == 1
    assert b"<<<<<<< ours" in merged and _THEIRS in merged


def test_different_additions_with_equal_fields_conflict() -> None:
    theirs = _R1.replace(b"ABC", b"DEF")
    merged, status = _merge_bytes(Renderer(_R1), "x", b"", _R1, theirs)
    assert status == 1
    assert _R1 in merged and theirs in merged


@pytest.mark.parametrize("source", ["base", "ours", "theirs", "merged"])
def test_incomplete_identity_map_conflicts(source: str) -> None:
    expected = _R1.replace(b"10k", b"20k") + _THEIRS.removeprefix(_R1)
    damaged = dict(base=_BASE, ours=_OURS, theirs=_THEIRS, merged=expected)[source]

    class Incomplete(Sheet):
        def identity_blocks(self, data: bytes) -> dict[str, bytes]:
            if data == damaged:
                return {}
            return super().identity_blocks(data)

    merged, status = _merge_bytes(Incomplete(), "x", _BASE, _OURS, _THEIRS)
    assert status == 1
    assert b"<<<<<<< ours" in merged and _THEIRS in merged


def test_reordered_edit_cannot_hide_outside_wire_conflict() -> None:
    base = _BASE + b"WIRE 1\n"
    ours = _R2 + _R1 + b"WIRE 2\n"
    theirs = _BASE.replace(b"ABC", b"DEF", 1) + b"WIRE 3\n"
    merged, status = _merge_bytes(Sheet(), "x", base, ours, theirs)
    assert status == 1
    assert merged.startswith(b"<<<<<<< ours\n" + ours)
    assert merged.endswith(theirs + b">>>>>>> theirs\n")


def test_hidden_field_conflict_without_block_hook() -> None:
    ours = _OURS.replace(b"R2", b"R3")
    theirs = _BASE.replace(b"10k", b"30k")
    merged, status = _merge_bytes(OnlyFields(), "x", _BASE, ours, theirs)
    assert status == 1
    assert merged.startswith(b"<<<<<<< ours\n" + ours)
    assert merged.endswith(theirs + b">>>>>>> theirs\n")


def test_hidden_modeled_edit_outside_conflict_without_block_hook() -> None:
    r3 = _R1.replace(b"R1", b"R3")
    base = _BASE + r3
    ours = _R1.replace(b"10k", b"20k") + r3 + _R2
    theirs = base.replace(b"10k", b"30k", 2)
    merged, status = _merge_bytes(OnlyFields(), "x", base, ours, theirs)
    assert status == 1
    # Resolving the R1 conflict must not accept R2's value on R3.
    assert merged.startswith(b"<<<<<<< ours\n" + ours)
    assert merged.endswith(theirs + b">>>>>>> theirs\n")


def test_failed_block_hook_cannot_leave_partial_hunks() -> None:
    class Unverifiable(Sheet):
        def identity_blocks(self, data: bytes) -> dict[str, bytes]:
            raise ValueError("source spans unavailable")

    ours = _OURS.replace(b"R2", b"R3")
    theirs = _BASE.replace(b"10k", b"30k")
    merged, status = _merge_bytes(Unverifiable(), "x", _BASE, ours, theirs)
    assert status == 1
    assert merged.startswith(b"<<<<<<< ours\n" + ours)
    assert merged.endswith(theirs + b">>>>>>> theirs\n")


def test_disjoint_layout_edits_keep_incoming_block_in_our_encoding() -> None:
    base = _BASE + b"NOTE demo\n"
    ours = (_BASE + "NOTE café\n".encode()).replace(b"\n", b"\r\n")
    theirs = base.replace(b"ABC", b"R\xe9sistor", 1)
    expected = ours.replace(b"ABC", "Résistor".encode(), 1)
    assert _merge_bytes(Sheet(), "x", base, ours, theirs) == (expected, 0)


def test_unrepresentable_text_is_a_visible_conflict() -> None:
    base = _BASE + b"NOTE demo\n"
    ours = _R1.replace(b"ABC", b"R\xe9sistor") + _R2 + b"NOTE demo\n"
    theirs = _BASE + "NOTE 1kΩ\n".encode()
    merged, status = _merge_bytes(Sheet(), "x", base, ours, theirs)
    assert status == 1
    assert merged.startswith(b"<<<<<<< ours\n" + ours.decode("latin-1").encode())
    assert merged.endswith(theirs + b">>>>>>> theirs\n")
