"""A line merge may put an unmodeled JSON edit under the wrong member."""

import json
from pathlib import Path

import pytest

from anygit.cli import _merge_bytes
from anygit.declarative import DeclarativeAdapter, Spec
from r2_git import install_adapter, merge


PARTS = DeclarativeAdapter(
    Spec("parts", (".parts.json",), "json", "parts", "ref", ("value",))
)


@pytest.mark.parametrize("location", ["object", "scalar", "metadata", "array"])
def test_git_json_reorder_cannot_move_member_edit(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, location: str
) -> None:
    install_adapter(tmp_path, monkeypatch, "test_json_member_merge:PARTS")

    def sheet(first: str, second: str) -> bytes:
        if location == "scalar":
            return (
                '[{"ref":"R1", "value":"10k",\n'
                f'  "{first}":\n\n    true,\n\n  "{second}":\n\n    true\n'
                '}]\n'
            ).encode()
        settings = {
            name: {"format": "bool", "enabled": True} for name in (first, second)
        }
        part = {"ref": "R1", "value": "10k"}
        data = {"parts": [part]}
        if location == "metadata":
            data["settings"] = settings
        elif location == "array":
            part["settings"] = [
                {"name": name, **values} for name, values in settings.items()
            ]
        else:
            part.update(settings)
        return (json.dumps(data, indent=2) + "\n").encode()

    base = sheet("simulation", "production")
    ours = sheet("production", "simulation")
    theirs = base.replace(b"true", b"false", 1)
    # A positional line merge disables production instead of simulation.
    data = merge(git_repo, "bom.parts.json", base, ours, theirs, status=1)
    assert data.startswith(b"<<<<<<< ours\n" + ours)
    assert data.endswith(b"=======\n" + theirs + b">>>>>>> theirs\n")


def test_json_disjoint_nested_edits_merge_by_member() -> None:
    base = (
        b'[{"ref":"R1","settings":{\n'
        b'  "simulation": true,\n'
        b'  "format": "bool",\n'
        b'  "production": true\n'
        b'}}]\n'
    )
    ours = base.replace(b"true,", b"false,")
    theirs = base.replace(b"true\n", b"false\n")
    assert _merge_bytes(PARTS, "bom.parts.json", base, ours, theirs) == (
        base.replace(b"true", b"false"), 0
    )
