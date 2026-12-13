"""LTspice adapter: semantic diff, clean three-way merge, and a real conflict."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from anygit.adapters.ltspice import ADAPTER
from anygit.registry import by_id, reset

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "ltspice"
BASE = FIXTURES / "base.asc"
VALUE_4K7 = FIXTURES / "r12_value_4k7.asc"
TOLERANCE_5 = FIXTURES / "r12_tolerance_5.asc"
VALUE_1K = FIXTURES / "r12_value_1k.asc"

CONFLICT_LINE = "R12 value: base='10k' ours='4.7k' theirs='1k'"


def _env(tmp_path: Path) -> dict[str, str]:
    """Isolated git config, with ``anygit`` on ``PATH`` for textconv."""
    env = os.environ.copy()
    global_config = tmp_path / "gitconfig"
    global_config.write_text("", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    launcher = bin_dir / "anygit"
    launcher.write_text(
        "#!/bin/sh\n"
        f"exec {shlex.quote(sys.executable)} -m anygit \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    src = Path(__file__).resolve().parents[1] / "src"
    env["GIT_CONFIG_GLOBAL"] = str(global_config)
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    env["GIT_PAGER"] = "cat"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(src) + os.pathsep + env.get("PYTHONPATH", "")
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    return env


def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_adapter_is_registered() -> None:
    reset()
    adapter = by_id("ltspice")
    assert adapter is not None
    assert adapter.id == "ltspice"
    assert adapter.tier == "b"
    assert adapter.extensions == (".asc",)
    assert adapter is ADAPTER


def test_parse_base_fixture() -> None:
    document = ADAPTER.parse(BASE.read_bytes())
    assert document.format_id == "ltspice"
    assert document.components == {"R12": {"value": "10k", "tolerance": "1%"}}


def test_tol_attribute_and_bare_spice_line() -> None:
    tol = (
        b"Version 4\n"
        b"SYMBOL res 0 0 R0\n"
        b"SYMATTR InstName R1\n"
        b"SYMATTR Value 1k\n"
        b"SYMATTR Tol 5%\n"
    )
    assert ADAPTER.parse(tol).components["R1"]["tolerance"] == "5%"
    bare = tol.replace(b"SYMATTR Tol 5%", b"SYMATTR SpiceLine 5%")
    assert ADAPTER.parse(bare).components["R1"]["tolerance"] == "5%"


def test_render_preserves_unrelated_bytes() -> None:
    original = BASE.read_bytes()
    assert ADAPTER.render(ADAPTER.parse(original), original=original) == original


def test_fresh_render_round_trip() -> None:
    document = ADAPTER.parse(BASE.read_bytes())
    rendered = ADAPTER.render(document)
    assert rendered.startswith(b"Version 4\n")
    assert b"SYMATTR InstName R12\n" in rendered
    assert ADAPTER.parse(rendered).components == document.components


def test_symbol_position_is_not_semantic() -> None:
    original = BASE.read_bytes()
    moved = original.replace(b"SYMBOL res 128 112 R0", b"SYMBOL res 200 240 R90")
    assert moved != original
    assert ADAPTER.diff(ADAPTER.parse(original), ADAPTER.parse(moved)) == []


def test_semantic_diff_and_field_merge() -> None:
    base = ADAPTER.parse(BASE.read_bytes())
    ours = ADAPTER.parse(VALUE_4K7.read_bytes())
    theirs = ADAPTER.parse(TOLERANCE_5.read_bytes())
    changes = ADAPTER.diff(base, ours)
    assert [(item.key, item.field, item.before, item.after) for item in changes] == [
        ("R12", "value", "10k", "4.7k")
    ]
    merged = ADAPTER.merge(base, ours, theirs)
    assert merged.conflicts == []
    assert merged.document.components["R12"] == {"value": "4.7k", "tolerance": "5%"}

    conflict = ADAPTER.merge(base, ours, ADAPTER.parse(VALUE_1K.read_bytes()))
    assert len(conflict.conflicts) == 1
    item = conflict.conflicts[0]
    assert (item.key, item.field, item.base, item.ours, item.theirs) == (
        "R12",
        "value",
        "10k",
        "4.7k",
        "1k",
    )
    assert conflict.document.components["R12"]["value"] == "4.7k"
    assert conflict.document.components["R12"]["tolerance"] == "1%"


def test_anygit_diff_prints_value_change(tmp_path: Path) -> None:
    proc = _run(["anygit", "diff", str(BASE), str(VALUE_4K7)], env=_env(tmp_path))
    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == "R12 value 10k -> 4.7k\n"


def _merge_driver(
    tmp_path: Path, base: bytes, ours: bytes, theirs: bytes
) -> tuple[subprocess.CompletedProcess[str], bytes]:
    ancestor = tmp_path / "base.asc"
    current = tmp_path / "ours.asc"
    other = tmp_path / "theirs.asc"
    ancestor.write_bytes(base)
    current.write_bytes(ours)
    other.write_bytes(theirs)
    proc = _run(
        [
            "anygit",
            "merge-driver",
            "--format",
            "ltspice",
            str(ancestor),
            str(current),
            str(other),
            "demo.asc",
        ],
        env=_env(tmp_path),
    )
    return proc, current.read_bytes()


def test_clean_merge_driver(tmp_path: Path) -> None:
    proc, output = _merge_driver(
        tmp_path, BASE.read_bytes(), VALUE_4K7.read_bytes(), TOLERANCE_5.read_bytes()
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == ""
    merged = ADAPTER.parse(output)
    assert merged.components["R12"] == {"value": "4.7k", "tolerance": "5%"}
    text = output.decode("utf-8")
    assert "WIRE 144 128 144 80" in text
    assert "SYMATTR Value 4.7k" in text
    assert "tol=5%" in text
    assert "!.op" in text


def test_merge_driver_reports_value_conflict(tmp_path: Path) -> None:
    proc, output = _merge_driver(
        tmp_path, BASE.read_bytes(), VALUE_4K7.read_bytes(), VALUE_1K.read_bytes()
    )
    assert proc.returncode == 1, proc.stderr
    assert proc.stderr == f"anygit conflict: demo.asc\n{CONFLICT_LINE}\n"
    text = output.decode("utf-8")
    assert "<<<<<<< ours\nSYMATTR Value 4.7k\n" in text
    assert "||||||| base\nSYMATTR Value 10k\n" in text
    assert "=======\nSYMATTR Value 1k\n>>>>>>> theirs\n" in text
    assert "SYMATTR SpiceLine tol=1%\n" in text
    assert "SYMATTR InstName R12\n" in text


def test_merge_driver_copies_incoming_symbol(tmp_path: Path) -> None:
    base = BASE.read_bytes()
    ours = VALUE_4K7.read_bytes()
    capacitor = (
        b"SYMBOL cap 416 80 R90\n"
        b"WINDOW 0 32 32 VBottom 2\n"
        b"WINDOW 3 40 32 VTop 2\n"
        b"SYMATTR InstName C1\n"
        b"SYMATTR Value   100n\n"
        b"SYMATTR SpiceModel C0G\n"
        b"SYMATTR SpiceLine Rser=10m tol=5%\n"
    )
    proc, output = _merge_driver(tmp_path, base, ours, base + capacitor)
    assert proc.returncode == 0, proc.stderr
    assert output == ours + capacitor


def test_merge_driver_preserves_tran(tmp_path: Path) -> None:
    base = BASE.read_bytes()
    ours = VALUE_4K7.read_bytes()
    theirs = base.replace(b"!.op", b"!.tran 1m")
    proc, output = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 0, proc.stderr
    assert output == ours.replace(b"!.op", b"!.tran 1m")


def test_merge_driver_rejects_truncated_symbol(tmp_path: Path) -> None:
    base = BASE.read_bytes()
    ours = base.replace(b"!.op", b"!.tran 1m")
    theirs = base.split(b"WINDOW", 1)[0]
    proc, output = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 1, proc.stderr
    assert "cannot parse theirs" in proc.stderr
    assert "missing InstName" in proc.stderr
    if output.startswith(b"<<<<<<< ours\n"):
        # A driver without a valid projection can only verify the full inputs.
        assert output == (
            b"<<<<<<< ours\n" + ours + b"||||||| base\n" + base
            + b"=======\n" + theirs + b">>>>>>> theirs\n"
        )
        return
    text = output.decode("utf-8")
    assert text.startswith("Version 4\n")
    assert "<<<<<<< ours\n" in text
    assert "!.tran 1m\n" in text
    assert ">>>>>>> theirs\n" in text
    theirs_section = text.split("=======\n", 1)[1].split(">>>>>>> theirs", 1)[0]
    assert "SYMATTR InstName" not in theirs_section
    assert "SYMBOL" not in theirs_section


@pytest.mark.parametrize(
    "bom,value", [(b"", "4.7k"), (b"", "2µ"), (b"\xff\xfe", "2µ")]
)
def test_merge_driver_preserves_utf16le(tmp_path: Path, bom: bytes, value: str) -> None:
    text = BASE.read_text(encoding="utf-8").replace("\n", "\r\n")
    base = bom + text.encode("utf-16-le")
    edited = text.replace("10k", value)
    ours = bom + edited.encode("utf-16-le")
    theirs = bom + text.replace("tol=1%", "tol=5%").encode("utf-16-le")
    proc, output = _merge_driver(tmp_path, base, ours, theirs)
    assert proc.returncode == 0, proc.stderr
    assert output == bom + edited.replace("tol=1%", "tol=5%").encode("utf-16-le")


def test_git_diff_shows_semantic_value_change(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    env = _env(tmp_path)
    sheet = repo / "demo.asc"
    sheet.write_bytes(BASE.read_bytes())

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        proc = _run(["git", *args], cwd=repo, env=env)
        assert proc.returncode == 0, proc.stderr
        return proc

    git("init")
    git("config", "--local", "user.name", "Anygit CI")
    git("config", "--local", "user.email", "anygit-ci@example.com")
    git("config", "--local", "core.autocrlf", "false")
    git("add", "demo.asc")
    git("commit", "-m", "Add base LTspice sheet")

    init = _run(["anygit", "init", str(repo)], env=env)
    assert init.returncode == 0, init.stderr
    attributes = git("check-attr", "diff", "merge", "--", "demo.asc", "other.asc")
    assert attributes.stdout.splitlines() == [
        "demo.asc: diff: anygit-ltspice",
        "demo.asc: merge: anygit-ltspice",
        "other.asc: diff: unspecified",
        "other.asc: merge: unspecified",
    ]
    driver = git("config", "--local", "--get", "diff.anygit-ltspice.textconv")
    assert driver.stdout.strip() == "anygit textconv --"
    merge_driver = git("config", "--local", "--get", "merge.anygit-ltspice.driver")
    assert merge_driver.stdout.strip() == (
        "anygit merge-driver --format ltspice -- %O %A %B %P %L"
    )

    sheet.write_bytes(VALUE_4K7.read_bytes())
    diff = _run(["git", "--no-pager", "diff"], cwd=repo, env=env)
    assert diff.returncode == 0, diff.stderr
    output = diff.stdout
    assert "R12" in output, output
    assert "10k" in output, output
    assert "4.7k" in output, output
    assert "value=10k" in output, output
    assert "value=4.7k" in output, output
