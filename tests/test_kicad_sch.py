"""KiCad schematic adapter: semantic diff, textconv, and three-way merge."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

import pytest

from anygit import diffing
from anygit.adapter import Document
from anygit.adapters.kicad_sch import ADAPTER

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"
DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo" / "demo.kicad_sch"
BASE = FIXTURES / "base.kicad_sch"
VALUE_4K7 = FIXTURES / "r12_value_4k7.kicad_sch"
VALUE_1K = FIXTURES / "r12_value_1k.kicad_sch"
FOOTPRINT_FILE = FIXTURES / "r12_footprint_0603.kicad_sch"

MARKER = b'(text "marker"'
WIRE_UUID = b"33333333-3333-3333-3333-333333333333"
SYMBOL_UUID = "44444444-4444-4444-4444-444444444444"
DEMO_UUID = "00000000-0000-0000-0000-0000000000dd"
FOOTPRINT_0805 = "Resistor_SMD:R_0805_2012Metric"
FOOTPRINT_0603 = "Resistor_SMD:R_0603_1608Metric"
TEXTCONV_FIELDS = f"footprint={FOOTPRINT_0805} reference=R12 value=10k\n"
REPORTS_UNMODELED = hasattr(diffing, "format_unmodeled")


def _expected_textconv(key: str, path: Path) -> str:
    fields = f"{key} {TEXTCONV_FIELDS}"
    if REPORTS_UNMODELED:
        return fields + f"unmodeled {sha256(path.read_bytes()).hexdigest()}\n"
    return fields


def test_demo_schematic_normalizes() -> None:
    document = ADAPTER.parse(DEMO.read_bytes())
    assert document.components[DEMO_UUID] == {
        "reference": "R12",
        "value": "10k",
        "footprint": FOOTPRINT_0805,
    }
    assert _textconv(DEMO) == _expected_textconv(DEMO_UUID, DEMO)


def test_parse_uses_placed_symbol_uuid_not_library_symbol() -> None:
    document = ADAPTER.parse(BASE.read_bytes())
    assert document.format_id == "kicad_sch"
    assert document.components == {
        SYMBOL_UUID: {"reference": "R12", "value": "10k", "footprint": FOOTPRINT_0805}
    }


def test_textconv_and_semantic_value_diff() -> None:
    changed = VALUE_4K7.read_bytes()
    assert _textconv(BASE) == _expected_textconv(SYMBOL_UUID, BASE)
    diff = _run(["anygit", "diff", str(BASE), str(VALUE_4K7)])
    assert diff.returncode == 1
    assert diff.stdout == "R12 value 10k -> 4.7k\n"
    assert ADAPTER.parse(changed).components[SYMBOL_UUID]["value"] == "4.7k"


def test_uuid_replacement_distinguishes_parts_with_same_ref(tmp_path: Path) -> None:
    uuid_only = tmp_path / "uuid.kicad_sch"
    uuid_only.write_bytes(
        BASE.read_bytes().replace(
            SYMBOL_UUID.encode(), b"99999999-9999-9999-9999-999999999999"
        )
    )
    diff = _run(["anygit", "diff", str(BASE), str(uuid_only)])
    assert diff.returncode == 1
    prefix = r"R12\ " if REPORTS_UNMODELED else "R12 "
    assert f"{prefix}[{SYMBOL_UUID}] value removed 10k" in diff.stdout
    assert f"{prefix}[99999999-9999-9999-9999-999999999999] value added 10k" in diff.stdout


def test_datasheet_edit_is_not_a_field_change(tmp_path: Path) -> None:
    datasheet = tmp_path / "datasheet.kicad_sch"
    datasheet.write_bytes(BASE.read_bytes().replace(b'"~"', b'"https://example.com/r"', 1))

    diff = _run(["anygit", "diff", str(BASE), str(datasheet)])
    assert ADAPTER.diff(
        ADAPTER.parse(BASE.read_bytes()), ADAPTER.parse(datasheet.read_bytes())
    ) == []
    if REPORTS_UNMODELED:
        assert diff.returncode == 1
        before = sha256(BASE.read_bytes()).hexdigest()
        after = sha256(datasheet.read_bytes()).hexdigest()
        assert diff.stdout == f"unmodeled {before} -> {after}\n"
    else:
        assert diff.returncode == 0
        assert diff.stdout == ""


def test_render_preserves_unrelated_sexpr_and_round_trips() -> None:
    original = BASE.read_bytes()
    document = ADAPTER.parse(original)
    assert ADAPTER.render(document, original=original) == original

    document.components[SYMBOL_UUID]["value"] = "4.7k"
    document.components[SYMBOL_UUID]["footprint"] = FOOTPRINT_0603
    rendered = ADAPTER.render(document, original=original)
    assert MARKER in rendered
    assert WIRE_UUID in rendered
    assert SYMBOL_UUID.encode() in rendered
    assert b'(lib_id "Device:R")' in rendered
    assert ADAPTER.parse(rendered).components == document.components

    fresh = ADAPTER.render(document)
    assert ADAPTER.parse(fresh).components == document.components
    assert fresh.startswith(b"(kicad_sch\n")


def test_render_rejects_addition_without_source_block() -> None:
    original = BASE.read_bytes()
    document = ADAPTER.parse(original)
    document.components["new-id"] = {
        "reference": "C3",
        "value": "100n",
        "footprint": "Capacitor_SMD:C_0603_1608Metric",
    }
    with pytest.raises(ValueError, match="source block"):
        ADAPTER.render(document, original=original)
    with pytest.raises(ValueError, match="source bytes"):
        ADAPTER.render(Document("kicad_sch", document.components))


def test_render_drops_only_placed_symbol() -> None:
    original = BASE.read_bytes()
    document = ADAPTER.parse(original)
    document.components.pop(SYMBOL_UUID)
    removed = ADAPTER.render(document, original=original)
    parsed = ADAPTER.parse(removed)
    assert parsed.components == {}
    assert b'(symbol "Device:R"' in removed
    assert MARKER in removed
    assert WIRE_UUID in removed


def test_quoted_value_survives_render_without_original() -> None:
    document = ADAPTER.parse(BASE.read_bytes())
    document.components[SYMBOL_UUID].update(
        value='4.7k "1%"', footprint="Resistor_SMD:R_0805\\Metric"
    )
    rendered = ADAPTER.render(document)
    assert ADAPTER.parse(rendered).components == document.components


def test_clean_merge_takes_value_and_footprint(tmp_path: Path) -> None:
    current = tmp_path / "current.kicad_sch"
    shutil.copyfile(VALUE_4K7, current)
    result = _merge(BASE, current, FOOTPRINT_FILE, "demo.kicad_sch")
    assert result.returncode == 0
    assert result.stderr == ""
    merged = ADAPTER.parse(current.read_bytes())
    assert merged.components == {
        SYMBOL_UUID: {"reference": "R12", "value": "4.7k", "footprint": FOOTPRINT_0603}
    }
    assert MARKER in current.read_bytes()
    assert WIRE_UUID in current.read_bytes()


def test_value_conflict_keeps_ours_and_reports_stderr(tmp_path: Path) -> None:
    current = tmp_path / "current.kicad_sch"
    shutil.copyfile(VALUE_4K7, current)
    result = _merge(BASE, current, VALUE_1K, "demo.kicad_sch")
    assert result.returncode == 1
    assert "anygit conflict: demo.kicad_sch\n" in result.stderr
    assert "R12 value: base='10k' ours='4.7k' theirs='1k'\n" in result.stderr
    merged = current.read_bytes()
    assert b"<<<<<<< ours\n" in merged
    assert b'    (property "Value" "4.7k"\n' in merged
    assert b"||||||| base\n" in merged
    assert b'    (property "Value" "10k"\n' in merged
    assert b"=======\n" in merged
    assert b'    (property "Value" "1k"\n' in merged
    assert b">>>>>>> theirs\n" in merged
    assert merged.count(b"<<<<<<< ours\n") == 1
    assert FOOTPRINT_0805.encode() in merged
    assert MARKER in merged
    assert WIRE_UUID in merged
    with pytest.raises(ValueError):
        ADAPTER.parse(merged)


def test_git_diff_shows_semantic_value_change(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "--local", "user.name", "Anygit CI")
    _git(repo, "config", "--local", "user.email", "anygit-ci@example.com")
    schematic = repo / "demo.kicad_sch"
    shutil.copyfile(BASE, schematic)
    _git(repo, "add", "demo.kicad_sch")
    _git(repo, "commit", "-m", "add schematic")

    init = _run(["anygit", "init", str(repo)])
    assert init.returncode == 0, init.stderr
    attributes = (repo / ".gitattributes").read_text(encoding="utf-8")
    assert "*.kicad_sch diff=anygit-kicad_sch merge=anygit-kicad_sch\n" in attributes
    textconv = _git(repo, "config", "--local", "--get", "diff.anygit-kicad_sch.textconv")
    assert textconv.stdout.strip() == "anygit textconv --"

    text = schematic.read_text(encoding="utf-8")
    assert text.count('"10k"') == 1
    schematic.write_text(text.replace('"10k"', '"4.7k"', 1), encoding="utf-8", newline="\n")

    diff = _git(repo, "diff", "--", "demo.kicad_sch")
    assert "no adapter" not in diff.stderr
    assert diff.stderr == ""
    before = f"{SYMBOL_UUID} footprint={FOOTPRINT_0805} reference=R12 value=10k"
    after = f"{SYMBOL_UUID} footprint={FOOTPRINT_0805} reference=R12 value=4.7k"
    assert before in diff.stdout
    assert after in diff.stdout
    assert "R12" in diff.stdout
    assert "10k" in diff.stdout
    assert "4.7k" in diff.stdout
    assert "value=10k" in diff.stdout
    assert "value=4.7k" in diff.stdout
    assert "(property" not in diff.stdout


def _textconv(path: Path) -> str:
    result = _run(["anygit", "textconv", str(path)])
    assert result.returncode == 0, result.stderr
    return result.stdout


def _merge(
    ancestor: Path, current: Path, other: Path, pathname: str
) -> subprocess.CompletedProcess[str]:
    return _run(
        [
            "anygit",
            "merge-driver",
            "--format",
            "kicad_sch",
            str(ancestor),
            str(current),
            str(other),
            pathname,
        ]
    )


def _run(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=_command_env(),
    )


def _command_env() -> dict[str, str]:
    """PATH that can see ``anygit``, including a user-site install."""
    env = os.environ.copy()
    if shutil.which("anygit", path=env.get("PATH")):
        return env
    extra = [
        str(directory)
        for directory in (
            Path(sys.executable).resolve().parent,
            Path.home() / ".local" / "bin",
        )
        if (directory / "anygit").is_file()
    ]
    if extra:
        env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    return env


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result = _run(["git", *args], cwd=repo)
    assert result.returncode == 0, result.stderr
    return result
