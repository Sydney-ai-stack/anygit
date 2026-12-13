"""Exercise Git's marker width through current and legacy registrations."""

import re
from pathlib import Path

import pytest

from r2_git import git, install_adapter, setup


_PART = b"PART R1\nWINDOW 0\nVALUE 10k\nMODEL ABC\nEND\n"


@pytest.mark.parametrize("reverse", [False, True])
def test_rename_add_conflict_has_distinct_nested_markers(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reverse: bool
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_driver:Sheet")
    base = _PART + _PART.replace(b"R1", b"R5")
    setup(git_repo, "a.toy", base)
    git(git_repo, "branch", "added")
    git(git_repo, "checkout", "-b", "renamed")
    git(git_repo, "mv", "a.toy", "b.toy")
    target = git_repo / "b.toy"
    target.write_bytes(base.replace(b"10k", b"20k", 1))
    git(git_repo, "commit", "-am", "rename and change value")
    git(git_repo, "checkout", "added")
    (git_repo / "a.toy").write_bytes(base.replace(b"10k", b"30k", 1))
    target.write_bytes(_PART.replace(b"R1", b"R3"))
    git(git_repo, "add", "a.toy", "b.toy")
    git(git_repo, "commit", "-m", "edit old path and add new path")

    ours, theirs = ("added", "renamed") if reverse else ("renamed", "added")
    git(git_repo, "checkout", ours)
    git(git_repo, "merge", "--no-edit", theirs, status=1)
    data = target.read_bytes()
    outer, inner = re.findall(rb"(?m)^(<+) ours$", data)
    assert len(outer) != len(inner)
    assert b"VALUE 20k" in data and b"VALUE 30k" in data and b"PART R3" in data
    for width in (len(outer), len(inner)):
        assert b"|" * width + b" base" in data.splitlines()
        assert b"=" * width in data.splitlines()
        assert b">" * width + b" theirs" in data.splitlines()


@pytest.mark.parametrize("legacy", [False, True], ids=["with-L", "without-L"])
@pytest.mark.parametrize("malformed", [False, True], ids=["hunk", "whole-file"])
def test_driver_marker_size_for_git_and_whole_file_conflicts(
    git_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    malformed: bool,
    legacy: bool,
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_r2_driver:Sheet")
    (git_repo / ".gitattributes").write_bytes(b"*.toy conflict-marker-size=11\n")
    sheet = git_repo / "sheet.toy"
    setup(git_repo, sheet.name, _PART)
    if legacy:
        git(
            git_repo, "config", "--local", "merge.anygit-toy_sheet.driver",
            "anygit merge-driver --format toy_sheet -- %O %A %B %P",
        )
    git(git_repo, "checkout", "-b", "theirs")
    sheet.write_bytes(_PART.replace(b"10k", b"30k") + (b"invalid\n" if malformed else b""))
    git(git_repo, "commit", "-am", "theirs")
    git(git_repo, "checkout", "-b", "ours", "HEAD^")
    sheet.write_bytes(_PART.replace(b"10k", b"20k"))
    git(git_repo, "commit", "-am", "ours")
    git(git_repo, "merge", "--no-edit", "theirs", status=1)

    width = 7 if legacy else 11
    marked = sheet.read_bytes()
    assert marked.startswith(b"<" * width) == malformed
    for symbol, label in ((b"<", b" ours"), (b"|", b" base"), (b"=", b""), (b">", b" theirs")):
        assert symbol * width + label in marked.splitlines()
