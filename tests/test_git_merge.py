"""Exercise the CLI as a real Git merge driver, including the legacy %P syntax."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document


class Sheet(Adapter):
    """Component rows followed by comments that are outside the model."""

    id = "test_sheet"

    def parse(self, data: bytes) -> Document:
        if not data:
            raise ValueError("empty sheet")
        document = Document(self.id)
        for line in data.decode().splitlines():
            if line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 3:
                raise ValueError("malformed sheet row")
            key, value, footprint = parts
            document.add(key, {"value": value, "footprint": footprint})
        return document

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        rows = [
            f"{key} {fields['value']} {fields['footprint']}\n".encode()
            for key, fields in document.components.items()
        ]
        for line in (original or b"").splitlines(keepends=True):
            if line.startswith(b"#"):
                rows.append(line)
        return b"".join(rows)


_BASE = b"R12 10k 0805\n# project\n# .op\n"
_OURS = _BASE.replace(b"10k", b"4.7k")


def _git(
    repo: Path, *args: str, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", *args], cwd=repo, check=check, capture_output=True
    )


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Let the child process discover this module's adapter via its usual registry.
    metadata = tmp_path / "sheet-1.dist-info"
    metadata.mkdir()
    (metadata / "entry_points.txt").write_text(
        "[anygit.adapters]\ntest_sheet = test_git_merge:Sheet\n", encoding="utf-8"
    )
    tests = Path(__file__).resolve().parent
    paths = [tests.parent / "src", tests, tmp_path]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, paths)))
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "ours")
    _git(repo, "config", "user.name", "Anygit CI")
    _git(repo, "config", "user.email", "anygit-ci@example.com")
    driver = f"{shlex.quote(sys.executable)} -m anygit merge-driver --format test_sheet"
    _git(repo, "config", "merge.sheet.driver", f"{driver} %O %A %B %P")
    (repo / ".gitattributes").write_text("*.sheet merge=sheet\n", encoding="utf-8")
    return repo


def _diverge(
    sheet: Path, ours: bytes, theirs: bytes, *, base: bytes | None = _BASE
) -> None:
    repo = sheet.parent
    if base is not None:
        sheet.write_bytes(base)
    _git(repo, "add", "--all")
    _git(repo, "commit", "-m", "base")
    _git(repo, "branch", "theirs")
    sheet.write_bytes(ours)
    _git(repo, "add", "--", sheet.name)
    _git(repo, "commit", "-m", "ours")
    _git(repo, "checkout", "theirs")
    sheet.write_bytes(theirs)
    _git(repo, "add", "--", sheet.name)
    _git(repo, "commit", "-m", "theirs")
    _git(repo, "checkout", "ours")


def _merge(
    sheet: Path, ours: bytes, theirs: bytes, *, base: bytes | None = _BASE
) -> subprocess.CompletedProcess[bytes]:
    _diverge(sheet, ours, theirs, base=base)
    return _git(sheet.parent, "merge", "--no-edit", "theirs", check=False)


def test_git_merge_add_add_with_empty_base(repo: Path) -> None:
    sheet = repo / "new.sheet"
    ours = b"R1 10k 0805\n"
    theirs = b"R2 1k 1206\n"
    # Git supplies an empty ancestor, which the sheet parser rejects.
    result = _merge(sheet, ours, theirs, base=None)
    assert result.returncode == 0, result.stderr
    assert sheet.read_bytes() == ours + theirs


def test_git_merge_dash_path_combines_fields_on_same_line(repo: Path) -> None:
    sheet = repo / "-header.sheet"
    result = _merge(sheet, _OURS, _BASE.replace(b"0805", b"1206"))
    assert result.returncode == 0, result.stderr
    assert sheet.read_bytes() == _OURS.replace(b"0805", b"1206")


@pytest.mark.parametrize("reverse", [False, True], ids=["theirs", "ours"])
def test_git_merge_preserves_unmodeled_edit(repo: Path, reverse: bool) -> None:
    sheet = repo / "demo.sheet"
    edited = _BASE.replace(b".op", b".tran 5")
    ours, theirs = (edited, _OURS) if reverse else (_OURS, edited)
    result = _merge(sheet, ours, theirs)
    assert result.returncode == 0, result.stderr
    assert sheet.read_bytes() == _OURS.replace(b".op", b".tran 5")


def test_git_rebase_through_text_fallback(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sheet = repo / "demo.sheet"
    _diverge(sheet, _BASE.replace(b".op", b".tran 5"), _OURS)
    trace = repo.parent / "rebase.trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    result = _git(repo, "rebase", "--merge", "theirs", check=False)
    assert result.returncode == 0, result.stderr
    assert b"git merge-file" in trace.read_bytes()
    assert sheet.read_bytes() == _OURS.replace(b".op", b".tran 5")


def test_git_rebase_can_continue_after_parse_failure(repo: Path) -> None:
    sheet = repo / "demo.sheet"
    _diverge(sheet, b"truncated\n", _OURS)
    result = _git(repo, "rebase", "--merge", "theirs", check=False)
    assert result.returncode == 1, result.stderr
    assert b"<<<<<<< ours" in sheet.read_bytes()

    resolved = _OURS.replace(b".op", b".tran 5")
    sheet.write_bytes(resolved)
    _git(repo, "add", "--", sheet.name)
    _git(repo, "-c", "core.editor=true", "rebase", "--continue")
    assert _git(repo, "show", "HEAD:demo.sheet").stdout == resolved


@pytest.mark.parametrize(
    ("ours", "theirs"),
    [
        pytest.param(_OURS, _BASE.replace(b"10k", b"1k"), id="field-conflict"),
        pytest.param(_OURS, _BASE + b"R12 1k 1206\n", id="duplicate-identity"),
        pytest.param(
            _BASE.replace(b".op", b".tran 4.7k"),
            _BASE.replace(b".op", b".tran 1k"),
            id="unmodeled-conflict",
        ),
    ],
)
def test_git_merge_marks_conflict(repo: Path, ours: bytes, theirs: bytes) -> None:
    sheet = repo / "demo.sheet"
    result = _merge(sheet, ours, theirs)
    assert result.returncode == 1, result.stderr
    assert len(_git(repo, "ls-files", "-u").stdout.splitlines()) == 3
    data = sheet.read_bytes()
    for token in (b"<<<<<<<", b"4.7k", b"=======", b"1k", b">>>>>>>"):
        assert token in data


@pytest.mark.parametrize("reverse", [False, True], ids=["theirs", "ours"])
def test_git_merge_corrupt_input_marks_conflict(repo: Path, reverse: bool) -> None:
    sheet = repo / "demo.sheet"
    corrupt = b"truncated\n"
    ours, theirs = (corrupt, _OURS) if reverse else (_OURS, corrupt)
    result = _merge(sheet, ours, theirs)
    assert result.returncode == 1, result.stderr
    assert b"malformed sheet row" in result.stderr
    assert len(_git(repo, "ls-files", "-u").stdout.splitlines()) == 3
    data = sheet.read_bytes()
    assert b"<<<<<<< ours" in data and b">>>>>>> theirs" in data
    assert ours in data and theirs in data
