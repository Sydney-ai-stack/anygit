"""Write a tier-b adapter skeleton with ``anygit new-adapter``."""

from __future__ import annotations

import re
from pathlib import Path

from anygit.provenance import listed_paths

_NAME = re.compile(r"[a-z][a-z0-9_]*")

_PROVENANCE_HEADER = """# Fixture provenance

Every file under `tests/fixtures/` except this file must be listed below
by its path relative to `tests/fixtures/`. Pytest checks that listing.

Add a row when you add a fixture. Use only files we generate, or files
whose license explicitly allows redistribution. Do not add vendor
samples, company data, or personal data.

| Path | Source | License |
| --- | --- | --- |
"""

_LICENSE = "generated for Anygit tests, no third-party content"


def find_checkout(start: Path | None = None) -> Path:
    """Return the Anygit checkout that contains ``src/anygit/adapters``."""
    origin = (start or Path.cwd()).resolve()
    for candidate in (origin, *origin.parents):
        if (candidate / "src" / "anygit" / "adapters").is_dir():
            return candidate
    raise ValueError("anygit new-adapter must be run from an Anygit checkout")


def new_adapter(name: str, root: Path | None = None) -> list[Path]:
    """Write the module, pytest file, and fixtures for ``name``.

    Existing files are left untouched and :class:`ValueError` is raised.
    """
    if not _NAME.fullmatch(name):
        raise ValueError(
            "adapter name must be a lowercase identifier starting with a letter"
        )
    checkout = find_checkout(root)
    extension = f".{name}"
    fixtures = {
        "base": "R12 footprint=0805 value=10k\n",
        "ours": "R12 footprint=0805 value=4.7k\n",
        "theirs": "R12 footprint=1206 value=10k\n",
        "conflict_ours": "R12 footprint=0805 value=4.7k\n",
        "conflict_theirs": "R12 footprint=0805 value=1k\n",
    }
    planned = _planned(checkout, name, extension, tuple(fixtures))
    existing = [path for path in planned if _occupied(path)]
    if existing:
        joined = ", ".join(str(path.relative_to(checkout)) for path in existing)
        raise ValueError(f"already exists: {joined}")

    module_path, test_path = planned[0], planned[1]
    fixture_paths = planned[2:]
    fixture_paths[0].parent.mkdir(parents=True, exist_ok=True)
    module_path.write_text(_module_source(name, extension), encoding="utf-8")
    test_path.parent.mkdir(parents=True, exist_ok=True)
    test_path.write_text(_test_source(name), encoding="utf-8")
    written = [module_path, test_path]
    relative_rows: list[str] = []
    for path, text in zip(fixture_paths, fixtures.values(), strict=True):
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
        relative_rows.append(f"{name}/{path.name}")
    _record_provenance(checkout, relative_rows)
    provenance = checkout / "tests" / "fixtures" / "PROVENANCE.md"
    if provenance not in written:
        written.append(provenance)
    return written


def _planned(
    checkout: Path, name: str, extension: str, stems: tuple[str, ...]
) -> list[Path]:
    fixture_dir = checkout / "tests" / "fixtures" / name
    return [
        checkout / "src" / "anygit" / "adapters" / f"{name}.py",
        checkout / "tests" / f"test_{name}.py",
        *[fixture_dir / f"{stem}{extension}" for stem in stems],
    ]


def _occupied(path: Path) -> bool:
    """True when a file or symlink is already at ``path`` (links are not followed)."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _class_name(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("_")) + "Adapter"


def _module_source(name: str, extension: str) -> str:
    class_name = _class_name(name)
    return f'''"""Tier-b adapter for {name}.

Replace ``parse`` and ``serialize`` with the real format. Diff, merge,
textconv, and the merge driver stay in core. This skeleton reads and writes
the normalized ``key field=value`` line form so ``anygit test-adapter {name}``
can run immediately.
"""

from __future__ import annotations

from anygit.adapter import Document, ParseSerializeAdapter


class {class_name}(ParseSerializeAdapter):
    id = "{name}"
    extensions = ("{extension}",)

    def parse(self, data: bytes) -> Document:
        components: dict[str, dict[str, str]] = {{}}
        for line in data.decode("utf-8").splitlines():
            if not line.strip():
                continue
            parts = line.split()
            fields: dict[str, str] = {{}}
            for part in parts[1:]:
                field, value = part.split("=", 1)
                fields[field] = value
            components[parts[0]] = fields
        return Document(format_id=self.id, components=components)

    def serialize(self, document: Document, original: bytes | None = None) -> bytes:
        del original
        lines: list[str] = []
        for key in sorted(document.components):
            fields = document.components[key]
            parts = [key]
            for field in sorted(fields):
                parts.append(f"{{field}}={{fields[field]}}")
            lines.append(" ".join(parts))
        if not lines:
            return b""
        return ("\\n".join(lines) + "\\n").encode("utf-8")


ADAPTER = {class_name}()
'''


def _test_source(name: str) -> str:
    return f'''"""Conformance for the {name} adapter."""

from pathlib import Path

from anygit.conformance import check_adapter
from anygit.registry import by_id, reset


def test_{name}_conformance() -> None:
    reset()
    adapter = by_id("{name}")
    assert adapter is not None
    fixtures = Path(__file__).resolve().parent / "fixtures" / "{name}"
    assert check_adapter(adapter, fixtures) == []
'''


def _record_provenance(checkout: Path, relative_paths: list[str]) -> None:
    path = checkout / "tests" / "fixtures" / "PROVENANCE.md"
    if path.exists():
        text = path.read_text(encoding="utf-8")
        if not text.endswith("\n"):
            text += "\n"
    else:
        text = _PROVENANCE_HEADER
    listed = listed_paths(text)
    for relative in relative_paths:
        if relative in listed:
            continue
        text += (
            f"| {relative} | generated by anygit new-adapter | {_LICENSE} |\n"
        )
        listed.add(relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
