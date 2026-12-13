"""CLI help, init wiring, textconv, diff, and the merge driver."""

from __future__ import annotations

import hashlib
import io
import os
import pkgutil
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

import anygit.adapters as adapters_package
from anygit.adapter import Adapter, Document
from anygit.cli import main
from anygit.diffing import format_document
from anygit.registry import discover
from anygit.repo import init_repository


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _parse_sheet(data: bytes, format_id: str) -> Document:
    components: dict[str, dict[str, str]] = {}
    for line in data.decode("utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split()
        fields = {}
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
        return _parse_sheet(data, self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return format_document(document).encode("utf-8")


class SpiceAdapter(Adapter):
    id = "ltspice"
    extensions = (".asc",)

    def parse(self, data: bytes) -> Document:
        return _parse_sheet(data, self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        return format_document(document).encode("utf-8")


def invoke(argv: list[str]) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            main(argv)
        except SystemExit as exc:
            code = 0 if exc.code is None else int(exc.code)
        else:
            code = 0
    return code, stdout.getvalue(), stderr.getvalue()


def test_cli_help_lists_commands() -> None:
    code, out, err = invoke(["--help"])
    assert code == 0
    assert err == ""
    for name in (
        "init",
        "textconv",
        "diff",
        "merge-driver",
        "adapters",
        "new-adapter",
        "test-adapter",
    ):
        assert name in out
    assert "Anygit" in out


def test_module_help() -> None:
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
    result = subprocess.run(
        [sys.executable, "-m", "anygit", "--help"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert result.returncode == 0
    assert "merge-driver" in result.stdout


def test_usage_error_exits_2() -> None:
    code, _out, err = invoke(["diff"])
    assert code == 2
    assert err


def test_adapters_skips_template() -> None:
    code, out, _err = invoke(["adapters"])
    assert code == 0
    lines = [line for line in out.splitlines() if line]
    assert "example" not in lines
    assert all(" " not in line for line in lines)
    public = [
        module.name
        for module in pkgutil.iter_modules(adapters_package.__path__)
        if not module.name.startswith("_")
    ]
    if not public:
        assert lines == []


def test_init_without_adapters_leaves_no_anygit_attributes(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [])
    (git_repo / "board.kicad_sch").write_text("(kicad_sch)\n", encoding="utf-8")
    (git_repo / "amp.asc").write_text("Version 4\nSYMATTR InstName R12\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    assert init_repository(git_repo) == 0
    assert not (git_repo / ".gitattributes").exists()
    assert _anygit_config(git_repo) == []


def test_init_wires_detected_adapters_and_is_idempotent(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "anygit.registry.discover",
        lambda: [SheetAdapter(), SpiceAdapter()],
    )
    (git_repo / "nested").mkdir()
    (git_repo / "nested" / "board.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")
    (git_repo / "amp.asc").write_text(
        "Version 4\nSYMBOL\nSYMATTR InstName R12\nSYMATTR Value 10k\n",
        encoding="utf-8",
    )
    (git_repo / ".git" / "hidden.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")

    assert init_repository(git_repo) == 0
    attributes = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert attributes == (
        '"/amp.asc" diff=anygit-ltspice merge=anygit-ltspice\n'
        "*.kicad_sch diff=anygit-kicad_sch merge=anygit-kicad_sch\n"
    )
    assert "*.asc" not in attributes
    assert _config(git_repo, "diff.anygit-kicad_sch.textconv") == "anygit textconv --"
    assert _config(git_repo, "diff.anygit-kicad_sch.cachetextconv") == "true"
    assert _config(git_repo, "merge.anygit-kicad_sch.name") == "Anygit kicad_sch merge"
    assert _config(git_repo, "merge.anygit-kicad_sch.driver") == (
        "anygit merge-driver --format kicad_sch -- %O %A %B %P %L"
    )
    assert _config(git_repo, "merge.anygit-kicad_sch.recursive") == "anygit-virtual-kicad_sch"
    assert _config(git_repo, "merge.anygit-virtual-kicad_sch.driver") == (
        "anygit merge-driver --virtual-base --format kicad_sch -- %O %A %B %P %L"
    )
    assert _config(git_repo, "diff.anygit-ltspice.textconv") == "anygit textconv --"
    assert _config(git_repo, "diff.anygit-ltspice.cachetextconv") == "true"
    assert _config(git_repo, "merge.anygit-ltspice.name") == "Anygit ltspice merge"
    assert _config(git_repo, "merge.anygit-ltspice.driver") == (
        "anygit merge-driver --format ltspice -- %O %A %B %P %L"
    )
    assert _config(git_repo, "merge.anygit-ltspice.recursive") == "anygit-virtual-ltspice"
    assert _config(git_repo, "merge.anygit-virtual-ltspice.driver") == (
        "anygit merge-driver --virtual-base --format ltspice -- %O %A %B %P %L"
    )

    first_attributes = (git_repo / ".gitattributes").read_bytes()
    first_config = _anygit_config(git_repo)
    assert init_repository(git_repo) == 0
    assert (git_repo / ".gitattributes").read_bytes() == first_attributes
    assert _anygit_config(git_repo) == first_config
    assert attributes.count("*.kicad_sch") == 1
    assert attributes.count("amp.asc") == 1
    assert "*.asc" not in attributes


def test_init_updates_existing_attribute_line(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SheetAdapter()])
    (git_repo / "board.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")
    (git_repo / ".gitattributes").write_text(
        "# keep\n"
        "*.bin binary\n"
        "*.kicad_sch filter=lfs eol=lf -text\n"
        "*.kicad_sch diff=again\n",
        encoding="utf-8",
    )
    assert init_repository(git_repo) == 0
    assert (git_repo / ".gitattributes").read_text(encoding="utf-8") == (
        "# keep\n"
        "*.bin binary\n"
        "*.kicad_sch filter=lfs eol=lf -text diff=anygit-kicad_sch merge=anygit-kicad_sch\n"
        "*.kicad_sch diff=again\n"
    )


def test_init_skips_asc_that_is_not_ltspice(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SpiceAdapter()])
    (git_repo / "notes.asc").write_text("this is a plain text note\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    assert not (git_repo / ".gitattributes").exists()
    assert _anygit_config(git_repo) == []


def test_init_wires_asc_that_contains_symattr_without_version(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SpiceAdapter()])
    (git_repo / "amp.asc").write_text("SYMBOL\nSYMATTR InstName R12\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    text = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert text == '"/amp.asc" diff=anygit-ltspice merge=anygit-ltspice\n'
    assert "*.asc" not in text


def test_init_wires_when_one_asc_qualifies(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SpiceAdapter()])
    (git_repo / "notes.asc").write_text("plain\n", encoding="utf-8")
    (git_repo / "amp.asc").write_text("Version 4\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    text = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert "notes.asc" not in text
    assert "*.asc" not in text
    assert '"/amp.asc" diff=anygit-ltspice merge=anygit-ltspice\n' in text


def test_init_creates_a_repository(tmp_path: Path) -> None:
    path = tmp_path / "fresh"
    path.mkdir()
    code, _out, err = invoke(["init", str(path)])
    assert code == 0
    assert err == ""
    assert (path / ".git").is_dir()
    assert not (path / ".gitattributes").exists()


def test_init_inside_existing_repo_does_not_nest(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [])
    nested = git_repo / "sub"
    nested.mkdir()
    assert init_repository(nested) == 0
    assert not (nested / ".git").exists()


def test_init_missing_path_exits_2(tmp_path: Path) -> None:
    code, _out, err = invoke(["init", str(tmp_path / "missing")])
    assert code == 2
    assert "does not exist" in err


def test_textconv_diff_and_merge_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SheetAdapter()])
    base = tmp_path / "base.kicad_sch"
    ours = tmp_path / "ours.kicad_sch"
    theirs = tmp_path / "theirs.kicad_sch"
    base.write_text("R12 footprint=Old value=10k\n", encoding="utf-8")
    ours.write_text("R12 footprint=Old value=4.7k\n", encoding="utf-8")
    theirs.write_text("R12 footprint=New value=10k\n", encoding="utf-8")

    code, out, err = invoke(["textconv", str(base)])
    assert code == 0
    assert err == ""
    digest = hashlib.sha256(base.read_bytes()).hexdigest()
    assert out == f"R12 footprint=Old value=10k\nunmodeled {digest}\n"

    code, out, err = invoke(["diff", str(base), str(ours)])
    assert code == 1
    assert err == ""
    assert out == "R12 value 10k -> 4.7k\n"

    same = tmp_path / "same.kicad_sch"
    same.write_text("R12 footprint=Old value=10k\n", encoding="utf-8")
    code, out, err = invoke(["diff", str(base), str(same)])
    assert code == 0
    assert out == ""
    assert err == ""

    code, out, err = invoke(
        [
            "merge-driver",
            "--format",
            "kicad_sch",
            str(base),
            str(ours),
            str(theirs),
            "demo.kicad_sch",
        ]
    )
    assert code == 0
    assert err == ""
    assert out == ""
    assert ours.read_text(encoding="utf-8") == "R12 footprint=New value=4.7k\n"

    conflict_ours = tmp_path / "conflict-ours.kicad_sch"
    conflict_theirs = tmp_path / "conflict-theirs.kicad_sch"
    conflict_ours.write_text("R12 value=4.7k\n", encoding="utf-8")
    conflict_theirs.write_text("R12 value=1k\n", encoding="utf-8")
    code, out, err = invoke(
        [
            "merge-driver",
            "--format",
            "kicad_sch",
            str(base),
            str(conflict_ours),
            str(conflict_theirs),
            "demo.kicad_sch",
        ]
    )
    assert code == 1
    assert out == ""
    assert "anygit conflict: demo.kicad_sch" in err
    assert "R12 value: base='10k' ours='4.7k' theirs='1k'" in err
    assert "value=4.7k" in conflict_ours.read_text(encoding="utf-8")


def test_diff_unknown_extension_exits_2(tmp_path: Path) -> None:
    path = tmp_path / "note.txt"
    path.write_text("hello\n", encoding="utf-8")
    code, _out, err = invoke(["diff", str(path), str(path)])
    assert code == 2
    assert "no adapter" in err


def test_merge_unknown_format_marks_conflict(tmp_path: Path) -> None:
    # Git can combine these lines, but no adapter can validate the result.
    (tmp_path / "a").write_bytes(b"x\ny\nz\n")
    (tmp_path / "b").write_bytes(b"ours\ny\nz\n")
    (tmp_path / "c").write_bytes(b"x\ny\ntheirs\n")
    code, _out, err = invoke(
        [
            "merge-driver",
            "--format",
            "missing",
            str(tmp_path / "a"),
            str(tmp_path / "b"),
            str(tmp_path / "c"),
            "file",
        ]
    )
    assert code == 1
    assert "unknown format" in err
    assert (tmp_path / "b").read_bytes() == (
        b"<<<<<<< ours\nours\ny\nz\n||||||| base\nx\ny\nz\n"
        b"=======\nx\ny\ntheirs\n>>>>>>> theirs\n"
    )


def test_textconv_parse_error_does_not_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken(SheetAdapter):
        def parse(self, data: bytes):
            raise ValueError("not a schematic")

    monkeypatch.setattr("anygit.registry.discover", lambda: [Broken()])
    path = tmp_path / "board.kicad_sch"
    path.write_text("nope\n", encoding="utf-8")
    code, out, err = invoke(["textconv", str(path)])
    assert code == 0
    assert "not a schematic" in err
    assert out == "nope\n"
    assert path.read_text(encoding="utf-8") == "nope\n"


def test_textconv_without_adapter_does_not_abort(tmp_path: Path) -> None:
    path = tmp_path / "note.txt"
    path.write_text("hello\n", encoding="utf-8")
    code, out, err = invoke(["textconv", str(path)])
    assert code == 0
    assert out == "hello\n"
    assert "no adapter" in err


def test_init_does_not_follow_gitattributes_symlink(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SheetAdapter()])
    target = git_repo / "kept-attrs"
    target.write_text("*.bin binary\n", encoding="utf-8")
    (git_repo / ".gitattributes").symlink_to("kept-attrs")
    (git_repo / "board.kicad_sch").write_text("R12 value=10k\n", encoding="utf-8")
    assert init_repository(git_repo) == 2
    assert target.read_text(encoding="utf-8") == "*.bin binary\n"
    assert (git_repo / ".gitattributes").is_symlink()
    assert _anygit_config(git_repo) == []


def test_init_skips_non_regular_files(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SheetAdapter()])
    os.mkfifo(git_repo / "pipe.kicad_sch")
    (git_repo / "link.kicad_sch").symlink_to("missing.kicad_sch")
    assert init_repository(git_repo) == 0
    assert not (git_repo / ".gitattributes").exists()


def test_init_wires_ltspice_per_path_and_leaves_pgp_keys(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("anygit.registry.discover", lambda: [SpiceAdapter()])
    (git_repo / "KEYS.asc").write_text(
        "-----BEGIN PGP PUBLIC KEY BLOCK-----\n",
        encoding="utf-8",
    )
    nested = git_repo / "sheets"
    nested.mkdir()
    (nested / "amp.asc").write_text("Version 4\nSHEET\n", encoding="utf-8")
    (git_repo / "my sheet.asc").write_text("Version 4\n", encoding="utf-8")
    assert init_repository(git_repo) == 0
    text = (git_repo / ".gitattributes").read_text(encoding="utf-8")
    assert "KEYS.asc" not in text
    assert "*.asc" not in text
    assert '"/sheets/amp.asc" diff=anygit-ltspice merge=anygit-ltspice\n' in text
    assert '"/my sheet.asc" diff=anygit-ltspice merge=anygit-ltspice\n' in text
    again = text
    assert init_repository(git_repo) == 0
    assert (git_repo / ".gitattributes").read_text(encoding="utf-8") == again


def test_configure_refuses_unsafe_adapter_id(git_repo: Path) -> None:
    from anygit.repo import GitError, configure_adapter

    class Evil(Adapter):
        id = "evil;id"
        extensions = (".evil",)

        def parse(self, data: bytes) -> Document:
            raise NotImplementedError

        def render(self, document: Document, original: bytes | None = None) -> bytes:
            raise NotImplementedError

    with pytest.raises(GitError, match="unsafe"):
        configure_adapter(git_repo, Evil())
    listed = git(git_repo, "config", "--local", "--list").stdout
    assert "evil;id" not in listed


def test_git_diff_and_log_survive_textconv_failure(git_repo: Path) -> None:
    env = os.environ.copy()
    home_bin = Path.home() / ".local" / "bin"
    if (home_bin / "anygit").is_file():
        env["PATH"] = str(home_bin) + os.pathsep + env.get("PATH", "")
    env["GIT_PAGER"] = "cat"
    (git_repo / ".gitattributes").write_text("*.txt diff=anygit-txt\n", encoding="utf-8")
    git(git_repo, "config", "--local", "diff.anygit-txt.textconv", "anygit textconv --")
    git(git_repo, "config", "--local", "diff.anygit-txt.cachetextconv", "false")
    note = git_repo / "note.txt"
    note.write_text("hello\n", encoding="utf-8")
    git(git_repo, "add", "note.txt", ".gitattributes")
    git(git_repo, "commit", "-m", "add note")
    note.write_text("hello world\n", encoding="utf-8")
    diff = subprocess.run(
        ["git", "diff", "--no-color"],
        cwd=git_repo,
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert diff.returncode == 0, diff.stderr
    assert "hello world" in diff.stdout
    git(git_repo, "add", "note.txt")
    git(git_repo, "commit", "-m", "edit note")
    log = subprocess.run(
        ["git", "log", "-p", "-1", "--no-color"],
        cwd=git_repo,
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )
    assert log.returncode == 0, log.stderr
    assert "hello world" in log.stdout


def test_real_discover_does_not_include_template() -> None:
    assert all(adapter.id != "example" for adapter in discover())


def _config(repo: Path, key: str) -> str:
    return git(repo, "config", "--local", "--get", key).stdout.strip()


def _anygit_config(repo: Path) -> list[str]:
    listed = git(repo, "config", "--local", "--list").stdout.splitlines()
    return sorted(
        line
        for line in listed
        if line.startswith("diff.anygit-") or line.startswith("merge.anygit-")
    )
