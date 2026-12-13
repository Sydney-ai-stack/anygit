"""Round-2 checks for attributes, protocol, conformance, and the diff view."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document, FieldChange, ParseSerializeAdapter
from anygit.cli import main
from anygit.conformance import check_adapter, fixtures_dir
from anygit.diffing import format_changes, format_document
from anygit.external import ExternalAdapter
from anygit.repo import init_repository, is_spice_sheet


def _git_bytes(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=False,
        capture_output=True,
    )


def _attr(repo: Path, name: str) -> bytes:
    result = _git_bytes(repo, "check-attr", "diff", "merge", "--", name)
    assert result.returncode == 0
    return result.stdout


def _wired(repo: Path, name: str) -> bool:
    return b"merge: anygit-ltspice" in _attr(repo, name)


def invoke(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            main(argv)
        except SystemExit as exc:
            code = 0 if exc.code is None else int(exc.code)
        else:
            code = 0
    return code, stdout.getvalue(), stderr.getvalue()


class _Spice(Adapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> Document:
        return Document(format_id=self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return original or b""


class _Sheet(Adapter):
    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def parse(self, data: bytes) -> Document:
        components: dict[str, dict[str, str]] = {}
        for line in data.decode("utf-8").splitlines():
            if not line.strip() or line.startswith("WIRE") or line.startswith("in_bom"):
                continue
            parts = line.split()
            fields = {}
            for part in parts[1:]:
                name, value = part.split("=", 1)
                fields[name] = value
            components[parts[0]] = fields
        return Document(format_id=self.id, components=components)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return format_document(document).encode("utf-8")


def _sheet(path: Path, text: str = "Version 4\nSYMATTR InstName R12\n") -> None:
    path.write_text(text, encoding="utf-8")


def test_version_40_is_not_ltspice(tmp_path: Path) -> None:
    path = tmp_path / "forty.asc"
    path.write_text("Version 40\nSHEET 1 1 1\n", encoding="utf-8")
    assert not is_spice_sheet(path)
    real = tmp_path / "amp.asc"
    real.write_text("Version 4 \nSHEET\n", encoding="utf-8")
    assert is_spice_sheet(real)


def test_literal_ltspice_paths_do_not_match_other_files(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Spice()])
    _sheet(git_repo / "my sheet.asc")
    _sheet(git_repo / "[ab].asc")
    _sheet(git_repo / "K*Y?.asc")
    _sheet(git_repo / "amp.asc")
    nested = git_repo / "sub"
    nested.mkdir()
    (nested / "amp.asc").write_text("not a sheet\n", encoding="utf-8")
    (git_repo / "a.asc").write_text("not a sheet\n", encoding="utf-8")
    (git_repo / "KEYS.asc").write_text(
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\n",
        encoding="utf-8",
    )
    (git_repo / "forty.asc").write_text("Version 40\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    assert _wired(git_repo, "my sheet.asc")
    assert _wired(git_repo, "[ab].asc")
    assert not _wired(git_repo, "a.asc")
    assert _wired(git_repo, "K*Y?.asc")
    assert not _wired(git_repo, "KEYS.asc")
    assert _wired(git_repo, "amp.asc")
    assert not _wired(git_repo, "sub/amp.asc")
    assert not _wired(git_repo, "forty.asc")
    text = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert "*.asc" not in text
    again = init_repository(git_repo)
    assert again == 0
    assert (git_repo / ".gitattributes").read_text(encoding="utf-8") == text


def test_non_utf8_name_does_not_truncate_gitattributes(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Spice()])
    original = b"*.bin binary\r\n"
    (git_repo / ".gitattributes").write_bytes(original)
    raw_name = os.path.join(os.fsencode(git_repo), b"bad\xff.asc")
    with open(raw_name, "wb") as handle:
        handle.write(b"Version 4\nSYMATTR InstName R12\n")
    assert init_repository(git_repo) == 0
    written = (git_repo / ".gitattributes").read_bytes()
    assert written.startswith(b"*.bin binary\r\n")
    assert b"\\377" in written
    assert len(written) > len(original)
    assert _wired(git_repo, os.fsdecode(b"bad\xff.asc"))
    assert capsys.readouterr().err == ""


def test_init_keeps_existing_driver_and_warns(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Sheet(), _Spice()])
    _sheet(git_repo / "amp.asc")
    (git_repo / "board.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")
    original = (
        b'"/amp.asc" diff=custom merge=custom\r\n'
        b"*.kicad_sch filter=lfs -merge\r\n"
    )
    (git_repo / ".gitattributes").write_bytes(original)
    assert init_repository(git_repo) == 0
    written = (git_repo / ".gitattributes").read_bytes()
    assert written == original
    err = capsys.readouterr().err
    assert "keeping existing diff or merge attribute" in err
    assert b"anygit-ltspice" not in written
    assert b"anygit-kicad_sch" not in written


def test_diff_view_shows_unmodeled_edits_and_escapes_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Sheet()])
    base = tmp_path / "base.kicad_sch"
    edited = tmp_path / "wire.kicad_sch"
    base.write_text("R12 value=10k\nWIRE 1 2 3 4\n", encoding="utf-8")
    edited.write_text("R12 value=10k\nWIRE 9 9 9 9\n", encoding="utf-8")
    code, out, err = invoke(["diff", str(base), str(edited)])
    assert code == 1
    assert err == ""
    assert out.startswith("unmodeled ")
    assert "->" in out
    code, left, _err = invoke(["textconv", str(base)])
    code_right, right, _err = invoke(["textconv", str(edited)])
    assert code == 0 and code_right == 0
    assert left != right
    assert "R12 value=10k" in left
    ambiguous = format_document(
        Document(format_id="kicad_sch", components={"R12": {"footprint": "A value=B"}})
    )
    separate = format_document(
        Document(
            format_id="kicad_sch",
            components={"R12": {"footprint": "A", "value": "B"}},
        )
    )
    assert ambiguous == "R12 footprint=A\\ value\\=B\n"
    assert separate == "R12 footprint=A value=B\n"
    assert ambiguous != separate
    shown = format_document(
        Document(format_id="kicad_sch", components={"R12": {"value": "a\nb"}})
    )
    assert shown.count("\n") == 1
    assert "\\n" in shown
    text = format_changes(
        [FieldChange(key="R12", field="value", before="a b", after="c=d")]
    )
    assert text == "R12 value a\\ b -> c\\=d\n"


def test_external_rejects_duplicate_json_keys(tmp_path: Path) -> None:
    script = tmp_path / "adapter.py"
    script.write_text(
        "import sys\n"
        "sys.stdout.write(\n"
        '    \'{"version": 1, "ok": true, '
        '"document": {"components": {"R12": {"value": "4.7k"}}}, '
        '"conflicts": [{"key": "R12", "field": "value", "base": "10k", '
        '"ours": "4.7k", "theirs": "1k"}], '
        '"conflicts": []}\'\n'
        ")\n",
        encoding="utf-8",
    )
    adapter = ExternalAdapter("widget", (".widget",), f"{sys.executable} {script}")
    base = Document(format_id="widget", components={"R12": {"value": "10k"}})
    ours = Document(format_id="widget", components={"R12": {"value": "4.7k"}})
    theirs = Document(format_id="widget", components={"R12": {"value": "1k"}})
    with pytest.raises(ValueError, match="duplicate JSON key 'conflicts'"):
        adapter.merge(base, ours, theirs)

    nested = tmp_path / "nested.py"
    nested.write_text(
        "import sys\n"
        "sys.stdout.write(\n"
        '    \'{"version": 1, "ok": true, "document": {"components": '
        '{"R12": {"value": "10k", "value": "1k"}}}}\'\n'
        ")\n",
        encoding="utf-8",
    )
    parser = ExternalAdapter("widget", (".widget",), f"{sys.executable} {nested}")
    with pytest.raises(ValueError, match="duplicate JSON key 'value'"):
        parser.parse(b"R12 value=10k\n")


def _line_adapter(adapter_id: str) -> ParseSerializeAdapter:
    class Lines(ParseSerializeAdapter):
        id = adapter_id
        extensions = (".kicad_sch",) if adapter_id == "kicad_sch" else (".asc",)

        def parse(self, data: bytes) -> Document:
            components: dict[str, dict[str, str]] = {}
            for line in data.decode("utf-8").splitlines():
                if not line.strip() or line.startswith("in_bom"):
                    continue
                parts = line.split()
                fields = {}
                for part in parts[1:]:
                    name, value = part.split("=", 1)
                    fields[name] = value
                components[parts[0]] = fields
            return Document(format_id=self.id, components=components)

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del original
            return format_document(document).encode("utf-8")

    return Lines()


def test_builtin_fixture_names_satisfy_conformance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "proj"
    kicad = root / "tests" / "fixtures" / "kicad"
    ltspice = root / "tests" / "fixtures" / "ltspice"
    kicad.mkdir(parents=True)
    ltspice.mkdir(parents=True)
    shared = {
        "base.kicad_sch": "R12 footprint=0805 value=10k\nR13 value=1\n",
        "r12_value_4k7.kicad_sch": "R12 footprint=0805 value=4.7k\nR13 value=1\n",
        "r12_footprint_0603.kicad_sch": "R12 footprint=0603 value=10k\nR13 value=1\n",
        "r12_value_1k.kicad_sch": "R12 footprint=0805 value=1k\nR13 value=1\n",
    }
    for name, text in shared.items():
        (kicad / name).write_text(text, encoding="utf-8")
    spice = {
        "base.asc": "R12 tolerance=1% value=10k\n",
        "r12_value_4k7.asc": "R12 tolerance=1% value=4.7k\n",
        "r12_tolerance_5.asc": "R12 tolerance=5% value=10k\n",
        "r12_value_1k.asc": "R12 tolerance=1% value=1k\n",
    }
    for name, text in spice.items():
        (ltspice / name).write_text(text, encoding="utf-8")
    monkeypatch.chdir(root)
    assert fixtures_dir("kicad_sch") == kicad.resolve()
    assert fixtures_dir("ltspice") == ltspice.resolve()
    assert check_adapter(_line_adapter("kicad_sch"), kicad) == []
    assert check_adapter(_line_adapter("ltspice"), ltspice) == []


def test_conformance_rejects_destructive_renderers(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    texts = {
        "base": "R12 footprint=0805 value=10k\nin_bom yes\nR13 value=1\n",
        "ours": "R12 footprint=0805 value=4.7k\nin_bom yes\nR13 value=1\n",
        "theirs": "R12 footprint=1206 value=10k\nin_bom yes\nR13 value=1\n",
        "conflict_ours": "R12 footprint=0805 value=4.7k\nin_bom yes\nR13 value=1\n",
        "conflict_theirs": "R12 footprint=0805 value=1k\nin_bom yes\nR13 value=1\n",
    }
    for stem, text in texts.items():
        (fixtures / f"{stem}.demo").write_text(text, encoding="utf-8")

    class Drop(ParseSerializeAdapter):
        id = "drop"
        extensions = (".demo",)

        def parse(self, data: bytes) -> Document:
            return _line_adapter("drop").parse(data)

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del original
            document.components.pop("R13", None)
            return format_document(document).encode("utf-8")

    class Flip(ParseSerializeAdapter):
        id = "flip"
        extensions = (".demo",)

        def parse(self, data: bytes) -> Document:
            return _line_adapter("flip").parse(data)

        def serialize(self, document: Document, original: bytes | None = None) -> bytes:
            del original
            body = format_document(document).encode("utf-8")
            return body + b"in_bom no\n"

    dropped = check_adapter(Drop(), fixtures)
    assert any("mutated" in item or "round-trip changed" in item for item in dropped)
    flipped = check_adapter(Flip(), fixtures)
    assert any("unmodeled" in item for item in flipped)


def test_version_41_and_bomless_utf16be_are_sheets(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Spice()])
    plain = git_repo / "plain.asc"
    plain.write_text("Version 4.1\nSHEET 1 880 680\n", encoding="utf-8")
    wide = git_repo / "wide.asc"
    wide.write_bytes("Version 4.1\nSHEET 1 880 680\n".encode("utf-16-be"))
    decoy = git_repo / "longer.asc"
    decoy.write_text("Version 4.10\nSHEET 1 1 1\n", encoding="utf-8")
    assert is_spice_sheet(plain)
    assert is_spice_sheet(wide)
    assert not is_spice_sheet(decoy)
    assert init_repository(git_repo) == 0
    assert _wired(git_repo, "plain.asc")
    assert _wired(git_repo, "wide.asc")
    assert not _wired(git_repo, "longer.asc")


@pytest.mark.parametrize("detected", [True, False])
def test_init_migrates_old_recursive_drivers_once(
    git_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    detected: bool,
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [_Spice(), _Sheet()])
    if detected:
        _sheet(git_repo / "amp.asc")
        (git_repo / "board.kicad_sch").write_bytes(b"R12 value=10k\n")
    legacy = {"ltspice": "binary", "stale": "anygit-stale"}
    kept = {
        "merge.anygit-kicad_sch.recursive": "text",
        "merge.anygit-kept.recursive": "anygit-ltspice",
        "merge.anygit-user-defined.recursive": "binary",
        "merge.anygitcustom.recursive": "binary",
        "merge.custom.recursive": "binary",
    }
    for ident, old in legacy.items():
        key = f"merge.anygit-{ident}.recursive"
        assert _git_bytes(git_repo, "config", "--local", key, old).returncode == 0
    for key, value in kept.items():
        assert _git_bytes(git_repo, "config", "--local", key, value).returncode == 0

    assert init_repository(git_repo) == 0
    notices = capsys.readouterr().err.splitlines()
    for ident, old in legacy.items():
        key = f"merge.anygit-{ident}.recursive"
        target = f"anygit-virtual-{ident}"
        assert _config(git_repo, key) == target
        assert _config(git_repo, f"merge.{target}.driver") == (
            f"anygit merge-driver --virtual-base --format {ident} -- %O %A %B %P %L"
        )
        assert any(f"migrated {key} from {old} to {target}" in line for line in notices)

    assert init_repository(git_repo) == 0
    assert capsys.readouterr().err == ""
    for key, value in kept.items():
        assert _config(git_repo, key) == value


def test_init_restores_missing_virtual_driver_without_matching_files(git_repo: Path) -> None:
    key = "merge.anygit-parts_xml.recursive"
    target = "anygit-virtual-parts_xml"
    assert _git_bytes(git_repo, "config", "--local", key, target).returncode == 0

    assert init_repository(git_repo) == 0
    assert _config(git_repo, key) == target
    assert _config(git_repo, f"merge.{target}.driver") == (
        "anygit merge-driver --virtual-base --format parts_xml -- %O %A %B %P %L"
    )


def test_merge_driver_registration_passes_marker_size(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from anygit.cli import build_parser

    monkeypatch.setattr("anygit.registry.discover", lambda: [_Sheet()])
    (git_repo / "board.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    command = _config(git_repo, "merge.anygit-kicad_sch.driver")
    assert command == "anygit merge-driver --format kicad_sch -- %O %A %B %P %L"
    args = ["merge-driver", "--format", "kicad_sch", "--", "o", "a", "b", "demo.kicad_sch"]
    parser = build_parser()
    assert parser.parse_args([*args, "14"]).marker_size == 14
    assert parser.parse_args(args).marker_size == 7
    base = tmp_path / "base"
    ours = tmp_path / "ours"
    theirs = tmp_path / "theirs"
    base.write_bytes(b"x\ny\nz\n")
    ours.write_bytes(b"ours\ny\nz\n")
    theirs.write_bytes(b"x\ny\ntheirs\n")
    argv = [
        "merge-driver",
        "--format",
        "missing",
        "--",
        str(base),
        str(ours),
        str(theirs),
        "file",
    ]
    code, _out, err = invoke(argv)
    untouched = ours.read_bytes()
    ours.write_bytes(b"ours\ny\nz\n")
    code_sized, _out, err_sized = invoke([*argv, "7"])
    assert code == 1 and code_sized == 1
    assert "unrecognized" not in err and "unrecognized" not in err_sized
    assert ours.read_bytes() == untouched


def _config(repo: Path, key: str) -> str:
    result = _git_bytes(repo, "config", "--local", "--get", key)
    assert result.returncode == 0
    return result.stdout.decode().strip()


def test_textconv_distinguishes_invalid_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(_Sheet):
        def parse(self, data: bytes) -> Document:
            raise ValueError("bad")

    monkeypatch.setattr("anygit.registry.discover", lambda: [Broken()])
    first = tmp_path / "a.kicad_sch"
    second = tmp_path / "b.kicad_sch"
    first.write_bytes(b"\xff")
    second.write_bytes(b"\xfe")
    _code, left, _err = invoke(["textconv", str(first)])
    _code, right, _err = invoke(["textconv", str(second)])
    assert left != right
    assert hashlib.sha256(left.encode()).hexdigest() != hashlib.sha256(right.encode()).hexdigest()
