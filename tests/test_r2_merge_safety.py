"""Regression cases for encoding changes and unverifiable conflict coverage."""

import re
from pathlib import Path
from xml.etree import ElementTree

import pytest

from anygit.adapter import Adapter, Document
from anygit.cli import _merge_bytes
from anygit.declarative import DeclarativeAdapter, Spec
from r2_git import install_adapter, merge
from test_r2_driver import Sheet


XML = DeclarativeAdapter(
    Spec("xmlparts", (".parts.xml",), "xml", "part", "ref", ("value",))
)
_PART = "PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\n"


@pytest.mark.parametrize("reverse", [False, True])
def test_xml_merge_respects_changed_declaration(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_merge_safety:XML")
    base = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n<parts>\n<part ref="R1">\n'
        b"<value>10k</value>\n<id>123</id>\n<note>demo</note>\n</part>\n</parts>\n"
    )
    changed = base.replace(b"UTF-8", b"ISO-8859-1").replace(b"10k", b"20k")
    note = base.replace(b"demo", "café".encode())
    ours, theirs = (note, changed) if reverse else (changed, note)
    data = merge(git_repo, "bom.parts.xml", base, ours, theirs, status=0)
    assert data == changed.replace(b"demo", b"caf\xe9")
    assert ElementTree.fromstring(data).findtext("part/note") == "café"


def test_xml_unrepresentable_note_remains_visible() -> None:
    base = (
        b"<?xml version='1.0' encoding='utf-8'?>\n<parts>\n"
        b'<part ref="R1" value="10k"/>\n<note>demo</note>\n</parts>\n'
    )
    ours = base.replace(b"utf-8", b"ISO-8859-1")
    theirs = base.replace(b"demo", "1kΩ".encode())
    marked, status = _merge_bytes(XML, "bom.parts.xml", base, ours, theirs)
    assert status == 1
    assert marked.startswith(b"<<<<<<< ours\n" + ours)
    assert marked.endswith(theirs + b">>>>>>> theirs\n")


class RenderSheet(Sheet):
    unmodeled_changes = Adapter.unmodeled_changes

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        assert original is not None
        text = re.sub(
            r"PART (\w+)\nWINDOW 0\nVALUE (\w+)",
            lambda m: m[0].removesuffix(m[2]) + document.components[m[1]]["value"],
            self.decode_text(original),
        )
        return self.encode_text(text, like=original)


def test_renderer_cannot_change_autodetected_encoding(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_merge_safety:RenderSheet")
    first = _PART.replace("10k", "café")
    second = first.replace("R1", "R2")
    note = "NOTE CAFÉ\u00a0100\n"
    base = (first + second + note).encode("latin-1")
    ours = (first.replace("café", "20k") + second + note).encode("latin-1")
    theirs = (first + second.replace("café", "30k") + note).encode("latin-1")
    # With both values ASCII, C9 A0 in the untouched note looks like UTF-8.
    marked = merge(git_repo, "sheet.toy", base, ours, theirs, status=1)
    assert marked.startswith(b"<<<<<<< ours\n" + ours)
    assert marked.endswith(theirs + b">>>>>>> theirs\n")
    assert Sheet().decode_text(marked).count(note) == 3


@pytest.mark.parametrize("missing_adapter", [False, True])
def test_unverified_rename_conflict_marks_entire_file(missing_adapter: bool) -> None:
    base = (_PART + _PART.replace("R1", "R5")).encode()
    ours = base.replace(b"10k", b"20k", 1).replace(b"R5", b"R6")
    theirs = base.replace(b"10k", b"30k")
    if not missing_adapter:
        theirs += _PART.replace("R1", "R7").encode() * 2
    marked, status = _merge_bytes(
        None if missing_adapter else Sheet(), "sheet.toy", base, ours, theirs
    )
    assert status == 1
    assert marked == (
        b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
        + b"=======\n" + theirs + b">>>>>>> theirs\n"
    )


@pytest.mark.parametrize("in_block", [False, True])
def test_discarded_unicode_does_not_need_to_fit_output_encoding(in_block: bool) -> None:
    base = _PART + (
        _PART.replace("R1", "R2").replace("ABC", "1kΩ") if in_block else "NOTE 1kΩ\n"
    )
    ours = base.replace("1kΩ", "café")
    theirs = base.replace("10k", "20k", 1)
    result = _merge_bytes(
        Sheet(), "sheet.toy", base.encode(), ours.encode("latin-1"), theirs.encode()
    )
    assert result == (ours.replace("10k", "20k", 1).encode("latin-1"), 0)
