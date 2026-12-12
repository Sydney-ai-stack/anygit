"""Shared fixtures for core tests."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from anygit.adapter import Adapter, Document


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A temporary repository with a local identity and no global config writes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "--local", "user.name", "Anygit CI")
    git(repo, "config", "--local", "user.email", "anygit-ci@example.com")
    return repo


def parse_sheet(data: bytes, format_id: str) -> Document:
    """Parse the normalized ``key field=value`` text form used by core tests."""
    components: dict[str, dict[str, str]] = {}
    text = data.decode("utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        fields: dict[str, str] = {}
        for part in parts[1:]:
            name, value = part.split("=", 1)
            fields[name] = value
        components[parts[0]] = fields
    return Document(format_id=format_id, components=components)


class SheetAdapter(Adapter):
    """In-memory adapter whose files are the normalized text form."""

    id = "kicad_sch"
    extensions = (".kicad_sch",)

    def parse(self, data: bytes) -> Document:
        return parse_sheet(data, self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        from anygit.diffing import format_document

        return format_document(document).encode("utf-8")


class SpiceAdapter(Adapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> Document:
        return parse_sheet(data, self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        from anygit.diffing import format_document

        return format_document(document).encode("utf-8")
