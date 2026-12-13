"""Lossless handling of existing files for all declarative containers."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from anygit.adapter import DuplicateKeyError
from anygit.cli import run
from anygit.declarative import DeclarativeAdapter, Spec


def _archive(xml: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("project/parts.xml", xml)
        archive.writestr("preview.bin", b"\x00\xff")
        archive.comment = b"keep this archive comment"
    return buffer.getvalue()


def _adapter(container: str) -> DeclarativeAdapter:
    return DeclarativeAdapter(
        Spec(
            id="sheet",
            extensions=(".sheet",),
            container=container,
            entity="part",
            identity="ref",
            highlight=("value", "footprint"),
        )
    )


_XML = (
    b'<bom version="3">\n  <!-- vendor information -->\n'
    b'  <part ref="R1" vendor="ACME">\n    <value>100</value>\n'
    b'    <enabled/>\n    <footprint>0805</footprint>\n  </part>\n</bom>'
)


@pytest.mark.parametrize(
    ("container", "source"),
    [
        (
            "json",
            b'{"meta": [true, null], "part": [{"ref": "R1",\n'
            b'  "value": 100,\n  "enabled": false,\n  "footprint": "0805"}]}\n',
        ),
        ("xml", _XML),
        ("zip-xml", _XML),
        (
            "ini",
            b"; comment\r\n[DEFAULT]\r\nvendor = ACME\r\n[R1]\r\n"
            b"value: 100\r\n; keep this\r\nfootprint=0805",
        ),
    ],
    ids=["json", "xml", "zip-xml", "ini"],
)
def test_declarative_preserves_source(
    container: str, source: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter = _adapter(container)
    monkeypatch.setattr("anygit.registry.discover", lambda: [adapter])
    base = source
    ours = source.replace(b"100", b"200")
    theirs = source.replace(b"0805", b"1206")
    if container == "zip-xml":
        base, ours, theirs = _archive(base), _archive(ours), _archive(theirs)

    assert adapter.render(adapter.parse(base), original=base) == base
    with pytest.raises(ValueError, match="diff-only"):
        adapter.render(adapter.parse(ours), original=base)

    assert adapter.writes_merges is False

    def unexpected_render(*args: object, **kwargs: object) -> None:
        pytest.fail("the driver must skip rendering for diff-only adapters")

    monkeypatch.setattr(adapter, "unmodeled_changes", unexpected_render)
    monkeypatch.setattr(adapter, "render", unexpected_render)

    paths = [tmp_path / name for name in ("base", "ours", "theirs")]
    for path, data in zip(paths, (base, ours, theirs)):
        path.write_bytes(data)
    command = ["merge-driver", "--format", "sheet", *map(str, paths), "demo.sheet"]
    code = run(command)
    if container == "zip-xml":
        assert code == 1
        assert paths[1].read_bytes() == ours
    else:
        assert code == 0
        assert paths[1].read_bytes() == ours.replace(b"0805", b"1206")

    # A one-sided edit can always use the incoming file verbatim, even ZIP.
    paths[1].write_bytes(base)
    assert run(command) == 0
    assert paths[1].read_bytes() == theirs


@pytest.mark.parametrize(
    ("container", "source"),
    [
        ("json", b'[{"ref":"R1"},{"ref":"R1"}]'),
        ("json", b'[{"ref":"R1","ref":"R2"}]'),
        ("xml", b'<bom><part ref="R1"/><part ref="R1"/></bom>'),
        ("xml", b'<bom><part ref="R1"><ref>R2</ref></part></bom>'),
        ("zip-xml", _archive(b'<bom><part ref="R1"/><part ref="R1"/></bom>')),
        ("ini", b"[R1]\nvalue=100\n[R1]\nvalue=200\n"),
    ],
    ids=["json", "json-field", "xml", "xml-field", "zip-xml", "ini"],
)
def test_declarative_rejects_duplicate_identities(
    container: str, source: bytes
) -> None:
    with pytest.raises(DuplicateKeyError):
        _adapter(container).parse(source)
