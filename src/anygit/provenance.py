"""Fixture provenance listing.

Every file under ``tests/fixtures/`` except ``PROVENANCE.md`` must be named
in that file by its path relative to ``tests/fixtures/``. Adapter tracks add
a row when they add fixtures. The files must be ones we generate, or files
whose license explicitly allows redistribution.
"""

from __future__ import annotations

from pathlib import Path


def unlisted_fixtures(root: Path) -> list[str]:
    """Return fixture paths missing from ``root/PROVENANCE.md``.

    ``root`` is the ``tests/fixtures`` directory. ``PROVENANCE.md`` in that
    directory is the index and is not itself listed.
    """
    if not root.is_dir():
        return []
    provenance = root / "PROVENANCE.md"
    if not provenance.is_file():
        listed_text = ""
    else:
        listed_text = provenance.read_text(encoding="utf-8")
    missing: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        if path == provenance:
            continue
        relative = path.relative_to(root).as_posix()
        if relative not in listed_text:
            missing.append(relative)
    return missing
