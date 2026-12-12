"""Fixture provenance listing.

Every file under ``tests/fixtures/`` except ``PROVENANCE.md`` must be named
in that file by its path relative to ``tests/fixtures/``. The name has to
be an exact table-cell match. A longer path that merely contains the file's
path does not count. Adapter tracks add a row when they add fixtures. The
files must be ones we generate, or files whose license explicitly allows
redistribution.
"""

from __future__ import annotations

from pathlib import Path


def listed_paths(text: str) -> set[str]:
    """Return paths named in the first cell of a provenance table row."""
    found: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if not cells:
            continue
        path = cells[0]
        if not path or path.lower() == "path" or set(path) <= {"-", ":"}:
            continue
        found.add(path)
    return found


def unlisted_fixtures(root: Path) -> list[str]:
    """Return fixture paths missing from ``root/PROVENANCE.md``.

    ``root`` is the ``tests/fixtures`` directory. ``PROVENANCE.md`` in that
    directory is the index and is not itself listed. Membership is exact:
    the relative path must be its own table cell.
    """
    if not root.is_dir():
        return []
    provenance = root / "PROVENANCE.md"
    if not provenance.is_file():
        listed: set[str] = set()
    else:
        listed = listed_paths(provenance.read_text(encoding="utf-8"))
    missing: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path == provenance:
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in listed:
            missing.append(relative)
    return missing
