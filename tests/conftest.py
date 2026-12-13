"""Shared fixtures for core tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture(autouse=True)
def _reset_adapter_registry():
    """Keep discovery from leaking external adapters across tests."""
    from anygit.registry import reset

    reset()
    yield
    reset()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A temporary repository with a local identity and no global config writes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "--local", "user.name", "Anygit CI")
    _git(repo, "config", "--local", "user.email", "anygit-ci@example.com")
    return repo
