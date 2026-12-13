"""LTspice text fallback across source encodings (H8 and M1)."""

import codecs
from pathlib import Path

import pytest

from anygit.adapter import Adapter
from anygit.adapters.ltspice import ADAPTER
from test_ltspice import _merge_driver


SHEET = (
    "Version 4\nSHEET 1 880 680\n"
    "SYMBOL res 0 0 R0\nSYMATTR InstName R1\nSYMATTR Value 10k\n"
    "SYMATTR SpiceModel Model1\nWIRE 0 0 16 0\nTEXT 0 16 Left 2 ;note\n"
)
UTF16 = [
    ("utf-16-le", codecs.BOM_UTF16_LE),
    ("utf-16-le", b""),
    ("utf-16-be", codecs.BOM_UTF16_BE),
    ("utf-16-be", b""),
]
needs_core = pytest.mark.skipif(
    not hasattr(Adapter, "identity_blocks"), reason="needs core round-2"
)


@pytest.mark.parametrize(
    "encoding,bom",
    [*UTF16, ("utf-8", b""), ("utf-8", codecs.BOM_UTF8), ("latin-1", b"")],
)
def test_text_codec_preserves_encoding_bom_and_crlf(encoding: str, bom: bytes) -> None:
    text = SHEET.replace("Model1", "Résistor")
    data = bom + text.replace("\n", "\r\n").encode(encoding)
    decoded = ADAPTER.decode_text(data)
    assert decoded.replace("\r\n", "\n") == text
    assert ADAPTER.encode_text(decoded, like=data) == data
    assert ADAPTER.encode_text(text, like=data) == data
    assert ADAPTER.render(ADAPTER.parse(data)) == data


def test_mixed_encoding_text_is_transcoded_without_replacement() -> None:
    utf8 = SHEET.replace("Model1", "Résistor").encode()
    latin1 = SHEET.replace("note", "café").encode("latin-1")
    assert ADAPTER.encode_text(ADAPTER.decode_text(latin1), like=utf8) == (
        SHEET.replace("note", "café").encode()
    )
    with pytest.raises(ValueError):
        ADAPTER.encode_text(SHEET.replace("note", "10Ω"), like=latin1)


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_endings_wire_insertion(tmp_path: Path, reverse: bool) -> None:
    header = b"Version 4\r\nSHEET 1 880 680\r\n"
    symbol = b"SYMBOL res 0 0 R0\nSYMATTR InstName R1\nSYMATTR Value 1k\n"
    wire = b"WIRE 64 0 64 16\n"
    base = header + symbol
    edited = symbol.replace(b"1k", b"2k")
    ours, theirs = header + edited, header + wire + symbol
    if reverse:
        ours, theirs = theirs, ours
    proc, output = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 0, proc.stderr
    assert output == header + wire + edited


@needs_core
@pytest.mark.parametrize("encoding", ["utf-8", "latin-1"])
def test_driver_merges_utf8_model_and_latin1_comment(
    tmp_path: Path, encoding: str
) -> None:
    model = SHEET.replace("Model1", "Résistor")
    ours = model.encode()
    theirs = SHEET.replace("note", "café").encode("latin-1")
    if encoding == "latin-1":
        ours, theirs = theirs, ours
    proc, output = _merge_driver(tmp_path, SHEET.encode(), ours, theirs)
    assert proc.returncode == 0, proc.stderr
    assert output == model.replace("note", "café").encode(encoding)


@needs_core
@pytest.mark.parametrize("encoding,bom", UTF16)
def test_driver_merges_utf16_value_and_comment(
    tmp_path: Path, encoding: str, bom: bytes
) -> None:
    def encode(text: str) -> bytes:
        return bom + text.replace("\n", "\r\n").encode(encoding)

    ours = SHEET.replace("10k", "2µ")
    theirs = SHEET.replace("note", "café")
    proc, output = _merge_driver(tmp_path, encode(SHEET), encode(ours), encode(theirs))
    assert proc.returncode == 0, proc.stderr
    assert output == encode(ours.replace("note", "café"))


@needs_core
def test_driver_writes_utf16_conflict_markers(tmp_path: Path) -> None:
    def encode(comment: str) -> bytes:
        text = SHEET.replace("note", comment).replace("\n", "\r\n")
        return codecs.BOM_UTF16_LE + text.encode("utf-16-le")

    proc, output = _merge_driver(
        tmp_path, encode("note"), encode("café"), encode("10Ω")
    )
    assert proc.returncode == 1, proc.stderr
    assert output.startswith(codecs.BOM_UTF16_LE)
    text = output.decode("utf-16")
    assert "\n" not in text.replace("\r\n", "")
    assert text.index("<<<<<<<") < text.index(";café") < text.index("=======")
    assert text.index("=======") < text.index(";10Ω") < text.index(">>>>>>>")
