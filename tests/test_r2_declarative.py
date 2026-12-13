"""Source identity checks for declarative merges."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from anygit.declarative import DeclarativeAdapter, Spec
from r2_git import install_adapter, merge


PARTS = DeclarativeAdapter(
    Spec("parts", (".parts.json",), "json", "parts", "ref", ("value",))
)
XML = DeclarativeAdapter(
    Spec("xmlparts", (".parts.xml",), "xml", "part", "ref", ("value",))
)


@pytest.mark.parametrize("wrapped", [True, False])
def test_json_identity_blocks_keep_exact_source(wrapped: bool) -> None:
    first = b'{"ref": "R\\u0031",\r\n   "hidden": [{"label": "}],\\\""}]}'
    second = '{"ref":2,"value":1.00, "name": "résistor"}'.encode()
    data = b" \n[ " + first + b",\t" + second + b" ]\n"
    if wrapped:
        data = (
            b'{"meta":{"parts":[{"ref":"wrong"}]}, "p\\u0061rts" :'
            + data
            + b', "version":3}'
        )
    assert PARTS.identity_blocks(data) == {"R1": first, "2": second}


@pytest.mark.parametrize(
    "data",
    [
        b'[{"ref":"R1"},{"ref":"R1"}]',
        b'[{"ref":"R1","ref":"R2"}]',
        b'{"parts":[{"ref":"R1"}],"other":',
        b'{"parts":[{"value":10}]}',
    ],
)
def test_json_identity_blocks_reject_invalid_input(data: bytes) -> None:
    with pytest.raises(ValueError):
        PARTS.identity_blocks(data)


def test_git_json_reorder_cannot_move_unmodeled_edit(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_declarative:PARTS")

    def sheet(*refs: str) -> bytes:
        parts = [{"ref": ref, "value": "10k", "export": True} for ref in refs]
        return (json.dumps({"parts": parts}, indent=2) + "\n").encode()

    base = sheet("R1", "R2")
    ours = sheet("R2", "R1")
    theirs = base.replace(b"true", b"false", 1)
    # Git alone cleanly sets export=false on the first row, now R2.
    data = merge(git_repo, "bom.parts.json", base, ours, theirs, status=1)
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
    assert ours in data and theirs in data


@pytest.mark.parametrize("reverse", [False, True])
def test_git_xml_add_and_edit(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_declarative:XML")
    first = b'<part ref="R1">\n<value>10k</value>\n<export>yes</export>\n</part>\n'
    second = first.replace(b"R1", b"R2").replace(b"10k", b"1k")
    third = first.replace(b"R1", b"R3").replace(b"10k", b"2k")
    base = b"<bom>\n" + first + second + b"</bom>\n"
    added = base.replace(b"</bom>", third + b"</bom>")
    edited = base.replace(b"10k", b"22k")
    ours, theirs = (edited, added) if reverse else (added, edited)
    data = merge(git_repo, "bom.parts.xml", base, ours, theirs, status=0)
    assert data == added.replace(b"10k", b"22k")


@pytest.mark.parametrize("reverse", [False, True])
def test_git_xml_add_with_disjoint_edits_to_same_part(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_declarative:XML")
    part = (
        b'<part ref="R1">\n<value>10k</value>\n<tolerance>1%</tolerance>\n'
        b"<export>yes</export>\n</part>\n"
    )
    second = part.replace(b"R1", b"R2").replace(b"10k", b"1k")
    third = part.replace(b"R1", b"R3").replace(b"10k", b"2k")
    base = b"<bom>\n" + part + second + b"</bom>\n"
    added = base.replace(b"10k", b"22k").replace(b"</bom>", third + b"</bom>")
    hidden = base.replace(b"yes", b"no", 1)
    ours, theirs = (hidden, added) if reverse else (added, hidden)
    data = merge(git_repo, "bom.parts.xml", base, ours, theirs, status=0)
    assert data == added.replace(b"yes", b"no", 1)


def test_git_xml_add_cannot_inherit_unmodeled_edit(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_declarative:XML")
    part = (
        b'<part ref="R1">\n<value>1k</value>\n<export>yes</export>\n'
        b"<other>foo</other>\n</part>\n"
    )
    base = b"<bom>\n" + part + b"</bom>\n"
    ours = base.replace(part, part.replace(b"1k", b"2k") + part.replace(b"R1", b"R2"))
    theirs = base.replace(b"yes", b"no")
    # Git can apply R1's export change to R2, despite preserving R1's position.
    data = merge(git_repo, "bom.parts.xml", base, ours, theirs, status=1)
    assert ours in data and theirs in data


def test_git_xml_concurrent_reorders_conflict(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_declarative:XML")

    def sheet(order: str) -> bytes:
        parts = "".join(
            f'<part ref="R{ref}">\n<value>1k</value>\n</part>\n' for ref in order
        )
        return f"<bom>\n{parts}</bom>\n".encode()

    base, ours, theirs = sheet("1234"), sheet("2134"), sheet("1243")
    data = merge(git_repo, "bom.parts.xml", base, ours, theirs, status=1)
    assert ours in data and theirs in data
