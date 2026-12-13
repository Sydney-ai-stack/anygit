"""Follow-up checks for recursive merge, UTF-16 sheets, and conformance."""

from __future__ import annotations

import subprocess
from pathlib import Path

from anygit.adapter import Adapter, Document, ParseSerializeAdapter
from anygit.conformance import check_adapter
from anygit.diffing import format_document
from anygit.repo import init_repository, is_spice_sheet


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


class _Spice(Adapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> Document:
        return Document(format_id=self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return original or b""


def test_utf16_header_counts_as_ltspice(tmp_path: Path) -> None:
    sheet = "Version 4\nSYMBOL\nSYMATTR InstName R12\n"
    encoded = tmp_path / "bom.asc"
    encoded.write_bytes(sheet.encode("utf-16"))
    bare = tmp_path / "bare.asc"
    bare.write_bytes(sheet.encode("utf-16-le"))
    note = tmp_path / "KEYS.asc"
    note.write_text("-----BEGIN PGP PUBLIC KEY BLOCK-----\n", encoding="utf-8")
    assert is_spice_sheet(encoded)
    assert is_spice_sheet(bare)
    assert not is_spice_sheet(note)


def test_init_wires_utf16_sheet_and_recursive_driver(
    git_repo: Path, monkeypatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Spice()])
    (git_repo / "amp.asc").write_bytes(
        "Version 4\nSYMBOL\nSYMATTR InstName R12\n".encode("utf-16")
    )
    (git_repo / "KEYS.asc").write_text(
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\n",
        encoding="utf-8",
    )
    assert init_repository(git_repo) == 0
    text = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert '"/amp.asc" diff=anygit-ltspice merge=anygit-ltspice' in text
    assert "KEYS.asc" not in text
    assert "*.asc" not in text
    assert _git(git_repo, "config", "--local", "--get", "merge.anygit-ltspice.recursive") == (
        "anygit-virtual-ltspice"
    )


def _line_components(data: bytes) -> dict[str, dict[str, str]]:
    components: dict[str, dict[str, str]] = {}
    for line in data.decode("utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        fields = {}
        for part in parts[1:]:
            name, value = part.split("=", 1)
            fields[name] = value
        components[parts[0]] = fields
    return components


class _DiffOnly(ParseSerializeAdapter):
    id = "sheet"
    extensions = (".sheet",)
    writes_merges = False

    def parse(self, data: bytes) -> Document:
        return Document(format_id=self.id, components=_line_components(data))

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        if original is not None:
            parsed = _line_components(original)
            if parsed != document.components:
                raise ValueError("diff-only")
            return original
        return format_document(document).encode("utf-8")


def test_conformance_skips_merge_write_when_disabled(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    texts = {
        "base": "R12 footprint=0805 value=10k\n",
        "ours": "R12 footprint=0805 value=4.7k\n",
        "theirs": "R12 footprint=1206 value=10k\n",
        "conflict_ours": "R12 footprint=0805 value=4.7k\n",
        "conflict_theirs": "R12 footprint=0805 value=1k\n",
    }
    for stem, text in texts.items():
        (fixtures / f"{stem}.sheet").write_text(text, encoding="utf-8")
    assert check_adapter(_DiffOnly(), fixtures) == []


_UUID = "11111111-1111-1111-1111-111111111111"


class _UuidSheet(Adapter):
    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def parse(self, data: bytes) -> Document:
        return Document(format_id=self.id, components=_line_components(data))

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return format_document(document).encode("utf-8")


def test_conformance_finds_r12_when_the_key_is_a_uuid(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    texts = {
        "base": f"{_UUID} Reference=R12 footprint=0805 value=10k\n",
        "ours": f"{_UUID} Reference=R12 footprint=0805 value=4.7k\n",
        "theirs": f"{_UUID} Reference=R12 footprint=1206 value=10k\n",
        "conflict_ours": f"{_UUID} Reference=R12 footprint=0805 value=4.7k\n",
        "conflict_theirs": f"{_UUID} Reference=R12 footprint=0805 value=1k\n",
    }
    for stem, text in texts.items():
        (fixtures / f"{stem}.kicad_sch").write_text(text, encoding="utf-8")
    assert check_adapter(_UuidSheet(), fixtures) == []
