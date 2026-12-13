"""Exercise virtual merge bases through the driver installed by anygit init."""

from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document
from anygit.cli import _UNRESOLVED_BASE, _merge_bytes, _merge_virtual_base, run
from r2_git import git, install_adapter, setup


class Resistor(Adapter):
    """Keep both fields on one line so Git alone cannot merge their edits."""

    id = "resistor"
    extensions = (".res",)

    def parse(self, data: bytes) -> Document:
        key, value, tolerance = data.decode().split()
        return Document(self.id, {key: {"value": value, "tolerance": tolerance}})

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        ((key, fields),) = document.components.items()
        return f"{key} {fields['value']} {fields['tolerance']}\n".encode()


_BASE = b"R1 10k 1%\n"
_A = b"R1 4.7k 1%\n"
_B = b"R1 1k 1%\n"


@pytest.fixture
def sheet(git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    install_adapter(tmp_path, monkeypatch, "test_r2_criss:Resistor")
    setup(git_repo, "demo.res", _BASE)
    return git_repo / "demo.res"


def _commit(sheet: Path, content: bytes, message: str) -> None:
    sheet.write_bytes(content)
    git(sheet.parent, "add", sheet.name)
    git(sheet.parent, "commit", "-m", message)


def _diverge(sheet: Path, b: bytes) -> None:
    git(sheet.parent, "checkout", "-b", "A")
    _commit(sheet, _A, "change value")
    git(sheet.parent, "checkout", "-b", "B", "HEAD^")
    _commit(sheet, b, "other change")


def test_criss_cross_preserves_both_reverts(sheet: Path) -> None:
    repo = sheet.parent
    b = b"R1 10k 5%\n"
    _diverge(sheet, b)
    for tip, side, other, edit, field in (
        ("left", "A", "B", _A, "tolerance"),
        ("right", "B", "A", b, "value"),
    ):
        git(repo, "checkout", "-b", tip, side)
        git(repo, "merge", "--no-edit", other)
        assert sheet.read_bytes() == b"R1 4.7k 5%\n"
        _commit(sheet, edit, f"revert {field}")

    assert len(git(repo, "merge-base", "--all", "left", "right").splitlines()) == 2
    git(repo, "checkout", "left")
    git(repo, "merge", "--no-edit", "right")
    assert sheet.read_bytes() == _BASE


def _resolve_cross_merges(sheet: Path, left: bytes, right: bytes) -> None:
    repo = sheet.parent
    _diverge(sheet, _B)
    for tip, side, other, choice in (
        ("left", "A", "B", left),
        ("right", "B", "A", right),
    ):
        git(repo, "checkout", "-b", tip, side)
        git(repo, "merge", "--no-edit", other, status=1)
        _commit(sheet, choice, "resolve value")

    assert len(git(repo, "merge-base", "--all", "left", "right").splitlines()) == 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("resolution", [_A, b"R1 3k 1%\n"], ids=["choose-A", "manual"])
def test_criss_cross_same_resolution_preserves_later_edit(
    sheet: Path, resolution: bytes, reverse: bool
) -> None:
    repo = sheet.parent
    _resolve_cross_merges(sheet, resolution, resolution)
    git(repo, "checkout", "left")
    edited = resolution.replace(b"1%", b"5%")
    _commit(sheet, edited, "change tolerance after resolving value")
    if reverse:
        git(repo, "checkout", "right")
    git(repo, "merge", "--no-edit", "left" if reverse else "right")
    assert sheet.read_bytes() == edited
    assert not git(repo, "ls-files", "-u")


@pytest.mark.parametrize("left", [_BASE, _A], ids=["revert", "choose-A"])
def test_criss_cross_conflicting_bases_mark_both_resolutions_once(
    sheet: Path, left: bytes
) -> None:
    # A binary virtual base can silently accept just one resolution. When
    # each tip keeps its own value, both candidate merges are clean but differ.
    repo = sheet.parent
    _resolve_cross_merges(sheet, left, _B)
    git(repo, "checkout", "left")
    git(repo, "merge", "--no-edit", "right", status=1)
    assert len(git(repo, "ls-files", "-u").splitlines()) == 3
    result = sheet.read_bytes()
    for token in (b"<<<<<<<", b"=======", b">>>>>>>"):
        assert result.count(token) == 1
    ours, theirs = result.split(b"=======")
    assert left in ours and _B in theirs


def test_virtual_base_read_error_writes_sentinel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("anygit.registry.discover", lambda: [Resistor()])
    Path("ours").write_bytes(_A)
    Path("theirs").write_bytes(_B)
    command = [
        "merge-driver", "--virtual-base", "--format", "resistor", "--",
        "missing-base", "ours", "theirs", "demo.res",
    ]
    assert run(command) == 129
    assert Path("ours").read_bytes() == _UNRESOLVED_BASE


@pytest.mark.parametrize("ours", [_A, _B], ids=["second-conflicts", "first-conflicts"])
def test_trial_conflicts_report_only_unresolved_merge_base(
    ours: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    adapter = Resistor()
    blob, status = _merge_virtual_base(adapter, "demo.res", _BASE, _A, _B, marker_size=7)
    assert status == 1
    # The trial against our own value succeeds. The other has a value conflict.
    _, status = _merge_bytes(adapter, "demo.res", blob, ours, _BASE)
    assert status == 1
    messages = capsys.readouterr().err.splitlines()
    assert len(messages) == 1
    assert "unresolved merge base" in messages[0]


def test_unusable_virtual_bases_require_manual_resolution(
    capsys: pytest.CaptureFixture[str],
) -> None:
    adapter = Resistor()
    blob, status = _merge_virtual_base(adapter, "demo.res", _BASE, _A, _B, marker_size=7)
    assert status == 1
    nested, status = _merge_virtual_base(
        adapter, "demo.res", _BASE, blob, _B, marker_size=7
    )
    assert status == 1
    assert capsys.readouterr().err == ""
    edited = _A.replace(b"1%", b"5%")
    # The intact pair would validate these tips. Neither a truncated pair
    # nor a further unresolved merge is evidence of a common resolution.
    for base in (blob[:-1], nested):
        marked, status = _merge_bytes(adapter, "demo.res", base, edited, _A)
        assert status == 1
        assert "unresolved merge base" in capsys.readouterr().err
        assert marked == b"<<<<<<< ours\n" + edited + b"=======\n" + _A + b">>>>>>> theirs\n"
