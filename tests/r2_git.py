"""Run the configured Git driver with an adapter supplied by a test module."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def install_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entrypoint: str
) -> None:
    metadata = tmp_path / "toy-1.dist-info"
    metadata.mkdir()
    (metadata / "entry_points.txt").write_text(
        f"[anygit.adapters]\ntoy = {entrypoint}\n", encoding="utf-8"
    )
    tests = Path(__file__).resolve().parent
    paths = [tests.parent / "src", tests, tmp_path]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(map(str, paths)))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)


def git(repo: Path, *args: str, status: int = 0) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert result.returncode == status, result.stdout + result.stderr
    return result.stdout


def setup(repo: Path, path: str, base: bytes) -> None:
    (repo / path).write_bytes(base)
    subprocess.run([sys.executable, "-m", "anygit", "init"], cwd=repo, check=True)
    assert "merge: anygit-" in git(repo, "check-attr", "merge", "--", path)
    git(repo, "add", ".gitattributes", path)
    git(repo, "commit", "-m", "base")


def merge(
    repo: Path, path: str, base: bytes, ours: bytes, theirs: bytes, *, status: int
) -> bytes:
    setup(repo, path, base)
    sheet = repo / path
    git(repo, "checkout", "-b", "theirs")
    sheet.write_bytes(theirs)
    git(repo, "commit", "-am", "theirs")
    git(repo, "checkout", "-b", "ours", "HEAD^")
    sheet.write_bytes(ours)
    git(repo, "commit", "-am", "ours")
    git(repo, "merge", "--no-edit", "theirs", status=status)
    assert len(git(repo, "ls-files", "-u").splitlines()) == (3 if status else 0)
    return sheet.read_bytes()
