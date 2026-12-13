"""Textconv should make decoded conflict lines visible in Git."""

from pathlib import Path

import pytest

from anygit.cli import run
from r2_git import git, install_adapter, merge
from test_r2_driver import Sheet


def test_git_diff_shows_utf16_conflict(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_driver:Sheet")
    base = "PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\nWIRE 1\n"
    ours = base.replace("WIRE 1", "WIRE 2")
    theirs = base.replace("WIRE 1", "WIRE 3")
    merge(
        git_repo,
        "sheet.toy",
        base.encode("utf-16"),
        ours.encode("utf-16"),
        theirs.encode("utf-16"),
        status=1,
    )
    diff = git(git_repo, "diff")
    assert "<<<<<<< ours" in diff and ">>>>>>> theirs" in diff
    assert "WIRE 2" in diff and "WIRE 3" in diff
    assert "\x00" not in diff


@pytest.mark.parametrize(
    "source",
    [
        "malformed sheet Ω\n",
        "PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\n" * 2,
    ],
    ids=["parse-error", "duplicate"],
)
def test_textconv_decodes_invalid_utf16_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [Sheet()])
    path = tmp_path / "sheet.toy"
    path.write_bytes(source.encode("utf-16"))
    assert run(["textconv", str(path)]) == 0
    assert capsys.readouterr().out == source


def test_textconv_detects_utf16_markers_before_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = Sheet()
    monkeypatch.setattr("anygit.registry.discover", lambda: [sheet])
    monkeypatch.setattr(sheet, "parse", lambda data: pytest.fail("unexpected parse"))
    path = tmp_path / "sheet.toy"
    source = "<<<<<<<<< ours\nWIRE 2\n=========\nWIRE 3\n>>>>>>>>> theirs\n"
    path.write_bytes(source.encode("utf-16"))
    assert run(["textconv", str(path)]) == 0
    assert capsys.readouterr().out == source
