"""Git merges of a sheet whose MODEL and WIRE lines are outside the field model."""

import codecs
import re
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document
from r2_git import install_adapter, merge


def _encoding(data: bytes) -> tuple[str, bytes]:
    for codec, bom in (
        ("utf-16-le", codecs.BOM_UTF16_LE),
        ("utf-16-be", codecs.BOM_UTF16_BE),
    ):
        if data.startswith(bom):
            return codec, bom
    if b"\0" in data[:2]:
        return ("utf-16-be" if data.startswith(b"\0") else "utf-16-le"), b""
    try:
        data.decode("utf-8")
        return "utf-8", b""
    except UnicodeDecodeError:
        return "latin-1", b""


class Sheet(Adapter):
    id = "toy_sheet"
    extensions = (".toy",)
    record = re.compile(
        r"PART (\w+)\r?\nWINDOW 0\r?\nVALUE (\w+)\r?\nMODEL .*\nEND\r?\n"
        r"|(?:WIRE|NOTE) .*\n"
    )

    def decode_text(self, data: bytes) -> str:
        codec, bom = _encoding(data)
        return data[len(bom):].decode(codec)

    def encode_text(self, text: str, like: bytes) -> bytes:
        codec, bom = _encoding(like)
        if "\r\n" in self.decode_text(like):
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        return bom + text.encode(codec)

    def _read(self, data: bytes) -> tuple[Document, dict[str, bytes]]:
        doc = Document(self.id)
        blocks = {}
        codec, _ = _encoding(data)
        text = self.decode_text(data)
        pos = 0
        while pos < len(text):
            match = self.record.match(text, pos)
            if not match:
                raise ValueError("malformed sheet")
            key, value = match.groups()
            if key:
                doc.add(key, {"value": value})
                blocks[key] = match[0].encode(codec)
            pos = match.end()
        return doc, blocks

    def parse(self, data: bytes) -> Document:
        return self._read(data)[0]

    def identity_blocks(self, data: bytes) -> dict[str, bytes]:
        return self._read(data)[1]

    def unmodeled_changes(self, base_bytes: bytes, side_bytes: bytes) -> bool:
        # The field merge is still meaningful when we cannot splice the edits.
        return True


@pytest.fixture
def repo(git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    install_adapter(tmp_path, monkeypatch, "test_r2_driver:Sheet")
    return git_repo


_PART = "PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\n"
_BASE = _PART + "WIRE 1\nNOTE demo\n"
_PATH = "demo.toy"


def test_reordered_parts_cannot_transfer_model(repo: Path) -> None:
    # A clean line merge puts DEF on R2, but both projected values still match.
    other = _PART.replace("R1", "R2")
    base = (_PART + other).encode()
    ours = (other + _PART).encode()
    theirs = base.replace(b"ABC", b"DEF", 1)
    marked = merge(repo, _PATH, base, ours, theirs, status=1)
    assert b"<<<<<<< ours" in marked and b">>>>>>> theirs" in marked
    assert ours in marked and theirs in marked


def test_rename_conflict_is_marked_alongside_value_conflict(repo: Path) -> None:
    # Git only marks R1, producing R6 at 30k in both automatic resolutions.
    base = (_PART + _PART.replace("R1", "R5")).encode()
    ours = base.replace(b"10k", b"20k", 1).replace(b"R5", b"R6")
    theirs = base.replace(b"10k", b"30k")
    marked = merge(repo, _PATH, base, ours, theirs, status=1)
    assert marked == (
        b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
        + b"=======\n" + theirs + b">>>>>>> theirs\n"
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_disjoint_value_and_wire_edits_merge_cleanly(repo: Path, reverse: bool) -> None:
    base = _BASE.encode()
    value = base.replace(b"10k", b"20k")
    wire = base.replace(b"WIRE 1", b"WIRE 2")
    ours, theirs = (wire, value) if reverse else (value, wire)
    result = merge(repo, _PATH, base, ours, theirs, status=0)
    assert result == wire.replace(b"10k", b"20k")


@pytest.mark.parametrize(
    "our_codec,their_codec", [("utf-8", "latin-1"), ("latin-1", "utf-8")]
)
def test_mixed_encodings_preserve_model_and_note(
    repo: Path, our_codec: str, their_codec: str
) -> None:
    ours = _BASE.replace("ABC", "Résistor")
    theirs = _BASE.replace("demo", "café")
    result = merge(
        repo,
        _PATH,
        _BASE.encode(),
        ours.encode(our_codec),
        theirs.encode(their_codec),
        status=0,
    )
    assert result == ours.replace("demo", "café").encode(our_codec)


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
@pytest.mark.parametrize("with_bom", [True, False])
@pytest.mark.parametrize("conflict", [False, True])
def test_utf16_wire_edits(
    repo: Path, codec: str, with_bom: bool, conflict: bool
) -> None:
    def encoded(text: str) -> bytes:
        prefix = "\ufeff" if with_bom else ""
        return (prefix + text.replace("\n", "\r\n")).encode(codec)

    ours = _BASE.replace("10k", "20k")
    if conflict:
        ours = _BASE.replace("WIRE 1", "WIRE 2")
    theirs = _BASE.replace("WIRE 1", "WIRE 3")
    result = merge(
        repo, _PATH, encoded(_BASE), encoded(ours), encoded(theirs),
        status=int(conflict),
    )
    if conflict:
        text = result.decode(codec)
        assert text.startswith("\ufeff") == with_bom
        assert "<<<<<<< ours\r\n" in text and ">>>>>>> theirs\r\n" in text
        assert "WIRE 2\r\n" in text and "WIRE 3\r\n" in text
        assert "\n" not in text.replace("\r\n", "")
    else:
        assert result == encoded(theirs.replace("10k", "20k"))
