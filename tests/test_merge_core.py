"""Merge safety at the adapter and driver boundaries."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

import pytest

from anygit.adapter import (
    Conflict,
    Document,
    DuplicateKeyError,
    MergeResult,
    ParseSerializeAdapter,
)
from anygit.cli import main, run
from anygit.diffing import format_document


class Rows(ParseSerializeAdapter):
    """A deliberately lossy serializer that ignores comments."""

    id = "rows"
    extensions = (".rows",)

    def parse(self, data: bytes) -> Document:
        document = Document(self.id)
        for line in data.decode().splitlines():
            if line.startswith("#"):
                continue
            key, *fields = line.split()
            document.add(key, dict(field.split("=", 1) for field in fields))
        return document

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        return format_document(document).encode()


_BASE = b"R1 size=S value=1\n"
_OURS = _BASE.replace(b"1\n", b"2\n")
_THEIRS = _BASE.replace(b"size=S", b"size=L")
_MERGED = _THEIRS.replace(b"1\n", b"2\n")
_DRIVER = ["merge-driver", "--format", "rows", "base", "ours", "theirs", "board.rows"]


@pytest.fixture
def rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rows:
    adapter = Rows()
    monkeypatch.setattr("anygit.registry.discover", lambda: [adapter])
    monkeypatch.chdir(tmp_path)
    Path("base").write_bytes(_BASE)
    Path("ours").write_bytes(_OURS)
    Path("theirs").write_bytes(_THEIRS)
    return adapter


def test_document_rejects_repeat_even_if_identical() -> None:
    document = Document("rows")
    document.add("R?", {})
    with pytest.raises(DuplicateKeyError) as error:
        document.add("R?", {})
    assert error.value.key == "R?"
    assert document.components == {"R?": {}}


def test_independent_adds_cannot_create_a_hybrid(rows: Rows) -> None:
    ours = b"C1 value=1u\n"
    theirs = b"C1 size=L\n"
    result = rows.merge(Document(rows.id), rows.parse(ours), rows.parse(theirs))
    assert result.document == rows.parse(ours)
    assert result.conflicts == [
        Conflict("C1", "size", None, None, "L"),
        Conflict("C1", "value", None, "1u", None),
    ]
    Path("base").write_bytes(b"")
    Path("ours").write_bytes(ours)
    Path("theirs").write_bytes(theirs)
    assert run(_DRIVER) == 1
    assert b"<<<<<<< ours" in Path("ours").read_bytes()


@pytest.mark.parametrize("side", ["base", "ours", "theirs"])
def test_duplicate_input_forces_conflict(
    rows: Rows, side: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = Path(side)
    path.write_bytes(path.read_bytes() + b"R1 value=extra\n")
    assert run(_DRIVER) == 1
    assert f"{side}: duplicate key 'R1'" in capsys.readouterr().err
    assert b"<<<<<<< ours" in Path("ours").read_bytes()


def test_unmodeled_edit_on_ours_survives_lossy_serializer(rows: Rows) -> None:
    # A field edit and an unmodeled edit can coexist on the same side.
    base = _BASE + b"R2\nR3 value=3\n"
    ours = _BASE + b"R2\nR3 value=4\n# new note"
    Path("base").write_bytes(base)
    Path("ours").write_bytes(ours)
    Path("theirs").write_bytes(_THEIRS + b"R2\nR3 value=3\n")
    assert rows.unmodeled_changes(base, ours)
    assert not rows.unmodeled_changes(base, Path("theirs").read_bytes())
    assert run(_DRIVER) == 0
    assert Path("ours").read_bytes() == _THEIRS + b"R2\nR3 value=4\n# new note"


def test_pure_comment_deletion_is_unmodeled(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The serializer drops the note at value=1 and preserves it at value=2.
    # Reproducing theirs from the base therefore succeeds by accident.
    note = b"# old note\n"
    base = _BASE + b"R2\n" + note
    theirs = _BASE + b"R2\n"
    Path("base").write_bytes(base)
    Path("ours").write_bytes(_OURS + b"R2\n" + note)
    Path("theirs").write_bytes(theirs)
    serialize = rows.serialize

    def lossy(document: Document, original: bytes | None = None) -> bytes:
        data = serialize(document)
        if data.startswith(_OURS) and original and original.endswith(note):
            return data + note
        return data

    monkeypatch.setattr(rows, "serialize", lossy)
    assert rows.render(rows.parse(theirs), original=base) == theirs
    assert rows.unmodeled_changes(base, theirs)
    assert run(_DRIVER) == 0
    assert Path("ours").read_bytes() == _OURS + b"R2\n"


def test_driver_respects_unmodeled_changes_override(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = []

    def unsafe(base_bytes: bytes, side_bytes: bytes) -> bool:
        checked.append((base_bytes, side_bytes))
        return side_bytes == _THEIRS

    monkeypatch.setattr(rows, "unmodeled_changes", unsafe)
    assert run(_DRIVER) == 1
    assert checked == [(_BASE, _OURS), (_BASE, _THEIRS)]
    assert b"<<<<<<< ours" in Path("ours").read_bytes()


@pytest.mark.parametrize("error", [ValueError, NotImplementedError])
@pytest.mark.parametrize("stage", ["check", "final"])
def test_render_failure_falls_back_to_text(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, error: type[Exception], stage: str
) -> None:
    base = _BASE + b"R2\n"
    ours = _OURS + b"R2\n"
    addition = b"R9 value=9\n"
    Path("base").write_bytes(base)
    Path("ours").write_bytes(ours)
    Path("theirs").write_bytes(base + addition)
    rejected_original = base if stage == "check" else ours

    def render(document: Document, original: bytes | None = None) -> bytes:
        if "R9" in document.components and original == rejected_original:
            raise error("cannot place R9")
        return rows.serialize(document, original)

    monkeypatch.setattr(rows, "render", render)
    assert rows.unmodeled_changes(base, base + addition) == (stage == "check")
    assert run(_DRIVER) == 0
    assert Path("ours").read_bytes() == ours + addition


def test_renderer_cannot_invent_new_component(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = _BASE + b"R2\n"
    ours = _OURS + b"R2\n"
    addition = b"# capacitor at (10, 20)\nC1 value=1u\n"
    Path("base").write_bytes(base)
    Path("ours").write_bytes(ours)
    Path("theirs").write_bytes(base + addition)

    def invent(document: Document, original: bytes | None = None) -> bytes:
        data = rows.serialize(document, original)
        return data.replace(b"C1 ", b"# resistor at (0, 0)\nC1 ")

    monkeypatch.setattr(rows, "render", invent)
    assert rows.unmodeled_changes(base, base + addition)
    assert run(_DRIVER) == 0
    assert Path("ours").read_bytes() == ours + addition


@pytest.mark.parametrize("side", ["ours", "theirs"])
def test_one_sided_merge_ignores_document_metadata(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    class VersionedDocument(Document):
        pass

    parse = rows.parse

    def versioned(data: bytes) -> Document:
        return VersionedDocument("rows-v2", parse(data).components)

    monkeypatch.setattr(rows, "parse", versioned)
    # A binary file can only succeed via the verbatim one-sided path.
    for name in ("base", "ours", "theirs"):
        Path(name).write_bytes(_BASE + b"#\0\n")
    changed = _OURS + b"#\0\n"
    Path(side).write_bytes(changed)
    assert run(_DRIVER) == 0
    assert Path("ours").read_bytes() == changed


@pytest.mark.parametrize("bad", [_OURS, b"malformed row", b"R1\nR1\n", None])
def test_driver_reparses_rendered_merge(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, bad: bytes | None
) -> None:
    serialize = rows.serialize

    def broken(document: Document, original: bytes | None = None) -> bytes:
        if original == _OURS:
            if bad is not None:
                return bad
            document.components["R1"].pop("size")
        return serialize(document, original)

    monkeypatch.setattr(rows, "serialize", broken)
    assert run(_DRIVER) == 1
    merged = Path("ours").read_bytes()
    assert b"<<<<<<< ours" in merged and b">>>>>>> theirs" in merged
    assert _OURS in merged and _THEIRS in merged


def test_clean_text_merge_cannot_introduce_duplicates(rows: Rows) -> None:
    # Git can apply both insertions, but they introduce the same reference.
    Path("ours").write_bytes(b"R2\n" + _BASE)
    Path("theirs").write_bytes(_BASE + b"R2\n")
    assert run(_DRIVER) == 1
    data = Path("ours").read_bytes()
    assert data.count(b"R2\n") == 2
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data


@pytest.mark.parametrize("error", [RuntimeError("bad result"), SystemExit(0)])
def test_text_validation_exception_marks_conflict(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    Path("base").write_bytes(_BASE + b"R2\n")
    Path("ours").write_bytes(_OURS + b"R2\n")
    Path("theirs").write_bytes(_BASE + b"R2\n# note\n")
    parse = rows.parse

    def reject_merged(data: bytes) -> Document:
        if data == _OURS + b"R2\n# note\n":
            raise error
        return parse(data)

    monkeypatch.setattr(rows, "parse", reject_merged)
    assert run(_DRIVER) == 1
    assert b"<<<<<<< ours" in Path("ours").read_bytes()


def test_semantic_conflict_survives_clean_text_merge(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    Path("base").write_bytes(_BASE + b"# separator\n")
    Path("ours").write_bytes(_OURS + b"# separator\n")
    Path("theirs").write_bytes(_BASE + b"# separator\n# incompatible\n")

    def conflict(base: Document, ours: Document, theirs: Document) -> MergeResult:
        return MergeResult(ours, [Conflict("R1", "value", "1", "2", None)])

    monkeypatch.setattr(rows, "merge", conflict)
    assert run(_DRIVER) == 1
    data = Path("ours").read_bytes()
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
    assert _OURS in data and b"# incompatible" in data


@pytest.mark.parametrize("reverse", [False, True], ids=["ours", "theirs"])
def test_component_conflict_outside_markers_marks_whole_file(
    rows: Rows, reverse: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    base = b"# header\n" + _BASE
    ours = b"R5 value=1k\n# left\n" + _BASE
    theirs = b"# right\n" + _BASE + b"R5 value=2k\n"
    if reverse:
        ours, theirs = theirs, ours
    Path("base").write_bytes(base)
    Path("ours").write_bytes(ours)
    Path("theirs").write_bytes(theirs)
    assert run(_DRIVER) == 1
    assert "R5 value" in capsys.readouterr().err
    assert Path("ours").read_bytes() == (
        b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
        + b"=======\n" + theirs + b">>>>>>> theirs\n"
    )


def test_component_conflict_keeps_parseable_text_hunks(rows: Rows) -> None:
    for name, value in (("base", b"1"), ("ours", b"2"), ("theirs", b"3")):
        Path(name).write_bytes(b"R1 value=" + value + b"\nR2\n")
    assert run(_DRIVER) == 1
    assert Path("ours").read_bytes().endswith(b">>>>>>> theirs\nR2\n")


def test_multiple_text_conflicts_return_one(rows: Rows) -> None:
    for side in ("base", "ours", "theirs"):
        edit = f"# {side}\n".encode()
        Path(side).write_bytes(edit + _BASE + edit)
    assert run(_DRIVER) == 1
    assert Path("ours").read_bytes().count(b"<<<<<<< ours") == 2


@pytest.mark.parametrize(
    ("method", "error"),
    [
        ("parse", ValueError("bad row")),
        ("parse", SystemExit(0)),
        ("merge", RuntimeError("plugin failure")),
        ("unmodeled_changes", RuntimeError("hook failure")),
    ],
)
def test_adapter_exception_marks_conflict(
    rows: Rows,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    method: str,
    error: BaseException,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(rows, method, broken)
    assert run(_DRIVER) == 1
    assert Path("ours").read_bytes() == (
        b"<<<<<<< ours\n" + _OURS + b"||||||| base\n" + _BASE
        + b"=======\n" + _THEIRS + b">>>>>>> theirs\n"
    )
    diagnostic = capsys.readouterr().err
    assert "board.rows" in diagnostic and str(error) in diagnostic


def test_read_failure_preserves_ours(rows: Rows) -> None:
    Path("base").unlink()
    assert run(_DRIVER) == 129
    assert Path("ours").read_bytes() == _OURS


@pytest.mark.parametrize("option", ["--diff3", "--ours", "--theirs"])
def test_text_merge_failure_preserves_ours(
    rows: Rows,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    option: str,
) -> None:
    Path("theirs").write_bytes(_BASE.replace(b"1\n", b"3\n"))
    original_run = subprocess.run

    def failed(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if option in args:
            return subprocess.CompletedProcess(args, 255, b"partial", b"I/O error")
        return original_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", failed)
    assert run(_DRIVER) == 129
    assert Path("ours").read_bytes() == _OURS
    assert "git merge-file failed" in capsys.readouterr().err


@pytest.mark.parametrize("fail", [False, True])
def test_merge_replaces_atomically(
    rows: Rows, monkeypatch: pytest.MonkeyPatch, fail: bool
) -> None:
    current = Path("ours")
    current.chmod(0o751)
    mode = stat.S_IMODE(current.stat().st_mode)
    replace = os.replace
    calls = []

    def checked_replace(src: str, dst: Path) -> None:
        calls.append((Path(src), dst))
        if fail:
            raise OSError("replace failed")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", checked_replace)
    assert run(_DRIVER) == (129 if fail else 0)
    [(temporary, destination)] = calls
    assert temporary.resolve().parent == current.resolve().parent
    assert destination == current and not temporary.exists()
    assert current.read_bytes() == (_OURS if fail else _MERGED)
    assert stat.S_IMODE(current.stat().st_mode) == mode


def test_broken_stderr_cannot_turn_conflict_into_success(
    rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    class BrokenPipe:
        def write(self, text: str) -> None:
            raise BrokenPipeError

    Path("theirs").write_bytes(_BASE.replace(b"1\n", b"3\n"))
    monkeypatch.setattr("sys.stderr", BrokenPipe())
    with pytest.raises(SystemExit) as exit_info:
        main(_DRIVER)
    assert exit_info.value.code == 1
    assert b"<<<<<<< ours" in Path("ours").read_bytes()


@pytest.mark.parametrize(
    "options", [["--format", "rows"], ["--format=rows"], ["--format", "rows", "--"]]
)
def test_dash_paths_are_positional(rows: Rows, options: list[str]) -> None:
    Path("-h").write_bytes(_BASE)
    Path("--format").write_bytes(_OURS)
    Path("-board").write_bytes(_THEIRS)
    code = run(["merge-driver", *options, "-h", "--format", "-board", "--help"])
    assert code == 0
    assert Path("--format").read_bytes() == _MERGED


def test_diff_and_textconv_dash_paths(
    rows: Rows, capsys: pytest.CaptureFixture[str]
) -> None:
    Path("-header.rows").write_bytes(_BASE)
    Path("--help.rows").write_bytes(_OURS)
    assert run(["textconv", "-header.rows"]) == 0
    digest = hashlib.sha256(_BASE).hexdigest()
    assert capsys.readouterr().out == f"{_BASE.decode()}unmodeled {digest}\n"
    assert run(["diff", "-header.rows", "--help.rows"]) == 1
    assert capsys.readouterr().out == "R1 value 1 -> 2\n"


def test_textconv_shows_markers_and_duplicate_rows(
    rows: Rows, capsys: pytest.CaptureFixture[str]
) -> None:
    Path("theirs").write_bytes(_THEIRS + b"R1 value=extra\n")
    assert run(_DRIVER) == 1
    for name in ("ours", "theirs"):
        data = Path(name).read_bytes()
        Path("demo.rows").write_bytes(data)
        assert run(["textconv", "demo.rows"]) == 0
        assert capsys.readouterr().out == data.decode()
