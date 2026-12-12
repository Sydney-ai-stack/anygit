"""Anygit command line."""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import tempfile
from copy import deepcopy
from pathlib import Path

from anygit.adapter import Adapter, Conflict, Document, DuplicateKeyError
from anygit.diffing import format_changes, format_document, format_unmodeled
from anygit.registry import by_id, discover, for_path
from anygit.repo import init_repository


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point. Exits with the command status."""
    _configure_stdio()
    try:
        code = run(argv)
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        code = 0
    raise SystemExit(code)


def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(_protect_paths(sys.argv[1:] if argv is None else argv))
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    return int(handler(args))


def _protect_paths(argv: list[str]) -> list[str]:
    """Supply the missing -- in already installed Git driver commands.

    Only rewrite complete invocations. In particular, keep standalone help
    and commands that already include a separator working as usual.
    """
    if not argv:
        return argv
    if argv[0] == "merge-driver":
        if len(argv) == 7 and argv[1] == "--format":
            return [*argv[:3], "--", *argv[3:]]
        if len(argv) == 6 and argv[1].startswith("--format="):
            return [*argv[:2], "--", *argv[2:]]
    if argv[0] == "diff" and len(argv) == 3:
        return ["diff", "--", *argv[1:]]
    if argv[0] == "textconv" and len(argv) == 2 and argv[1] not in ("-h", "--help"):
        return ["textconv", "--", argv[1]]
    return argv


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="anygit",
        description="Anygit — git anything.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init_parser = sub.add_parser(
        "init",
        help="Wire git drivers for engineering files in a repository",
    )
    init_parser.add_argument(
        "path",
        nargs="?",
        default=".",
        help="Repository path (default: .)",
    )
    init_parser.set_defaults(handler=_cmd_init)

    textconv_parser = sub.add_parser(
        "textconv",
        help="Print the normalized text form of a file",
    )
    textconv_parser.add_argument("file", help="File to normalize")
    textconv_parser.set_defaults(handler=_cmd_textconv)

    diff_parser = sub.add_parser(
        "diff",
        help="Print semantic changes between two files",
    )
    diff_parser.add_argument("file_a")
    diff_parser.add_argument("file_b")
    diff_parser.set_defaults(handler=_cmd_diff)

    merge_parser = sub.add_parser(
        "merge-driver",
        help="Three-way merge driver for git (%%O %%A %%B %%P %%L)",
        description=(
            "Exit 0 for a verified merge, 1 for conflicts, or 129 on an I/O "
            "or git merge-file error. Errors leave the current file unchanged."
        ),
    )
    merge_parser.add_argument("--format", required=True, help="Adapter id")
    merge_parser.add_argument("ancestor", help="Merge base (%%O)")
    merge_parser.add_argument("current", help="Ours (%%A); the merge is written here")
    merge_parser.add_argument("other", help="Theirs (%%B)")
    merge_parser.add_argument("pathname", help="Path name in the repository (%%P)")
    merge_parser.add_argument(
        "marker_size",
        nargs="?",
        default=None,
        help="Conflict marker length git substitutes for %%L",
    )
    merge_parser.set_defaults(handler=_cmd_merge)

    adapters_parser = sub.add_parser(
        "adapters",
        help="Print one adapter id per line",
    )
    adapters_parser.set_defaults(handler=_cmd_adapters)

    new_parser = sub.add_parser(
        "new-adapter",
        help="Write a tier-b adapter module, test, and fixtures",
    )
    new_parser.add_argument("name", help="Adapter id, a lowercase identifier")
    new_parser.set_defaults(handler=_cmd_new_adapter)

    test_parser = sub.add_parser(
        "test-adapter",
        help="Run round-trip, diff, and merge checks for an adapter",
    )
    test_parser.add_argument("name", help="Adapter id")
    test_parser.set_defaults(handler=_cmd_test_adapter)
    return parser


def _cmd_init(args: argparse.Namespace) -> int:
    return init_repository(Path(args.path))


def _cmd_textconv(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        adapter = for_path(path)
        if adapter is None:
            raise ValueError(f"no adapter for {path.name}")
        data = path.read_bytes()
        # A projection may reject or hide unresolved conflicts. Keep the
        # competing source lines visible in git diff in either case.
        if b"<<<<<<< ours" in data and b">>>>>>> theirs" in data:
            text = data.decode("utf-8", errors="backslashreplace")
        else:
            text = format_document(adapter.parse(data), source=data)
    except DuplicateKeyError:
        text = data.decode("utf-8", errors="backslashreplace")
    except (OSError, ValueError, UnicodeError) as exc:
        # Git aborts diff and log when textconv exits non-zero. Keep going
        # and fall back to the file bytes.
        _error(str(exc))
        _write_textconv_fallback(path)
        return 0
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


def _write_textconv_fallback(path: Path) -> None:
    try:
        data = path.read_bytes()
    except OSError:
        return
    text = data.decode("utf-8", errors="backslashreplace")
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")


def _cmd_diff(args: argparse.Namespace) -> int:
    path_a = Path(args.file_a)
    path_b = Path(args.file_b)
    adapter = for_path(path_a)
    if adapter is None:
        _error(f"no adapter for {path_a.name}")
        return 2
    try:
        before_bytes = path_a.read_bytes()
        after_bytes = path_b.read_bytes()
        before = adapter.parse(before_bytes)
        after = adapter.parse(after_bytes)
        changes = adapter.diff(before, after)
    except (OSError, ValueError, UnicodeError) as exc:
        _error(str(exc))
        return 2
    text = format_changes(changes)
    if not text and before_bytes != after_bytes:
        text = format_unmodeled(before_bytes, after_bytes)
    if text:
        sys.stdout.write(text)
    return 1 if text else 0


def _cmd_merge(args: argparse.Namespace) -> int:
    """Return 0 for success, 1 for a conflict, 129 for driver failure."""
    current = Path(args.current)
    try:
        adapter = by_id(args.format)
        if adapter is None:
            raise ValueError(f"unknown format {args.format}")
    except (Exception, SystemExit) as exc:
        _merge_message(f"anygit conflict: {args.pathname}: {exc}")
        adapter = None

    try:
        base = Path(args.ancestor).read_bytes()
        ours = current.read_bytes()
        theirs = Path(args.other).read_bytes()
        data, status = _merge_bytes(adapter, args.pathname, base, ours, theirs)
        if data != ours:
            _atomic_write(current, data)
        return status
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Git versions that distinguish fatal errors require a status >128.
        detail = f"{type(exc).__name__}: {exc}"
        _merge_message(f"anygit: {args.pathname}: merge failed: {detail}")
        return 129


def _merge_bytes(
    adapter: Adapter | None, pathname: str, base: bytes, ours: bytes, theirs: bytes
) -> tuple[bytes, int]:
    expected: Document | None = None
    conflict_adapter = None
    if adapter is not None:
        try:
            # Git supplies an empty ancestor when both branches add the file.
            base_doc = (
                _parse_input(adapter, "base", base) if base else Document(adapter.id)
            )
            our_doc = _parse_input(adapter, "ours", ours)
            their_doc = _parse_input(adapter, "theirs", theirs)
            result = adapter.merge(base_doc, our_doc, their_doc)
            if result.conflicts:
                conflict_adapter = adapter
                _write_conflicts(pathname, result.conflicts)
            else:
                expected = result.document
                # Even a binary file can be taken verbatim on a one-sided edit.
                if (ours == theirs or theirs == base) and (
                    our_doc.components == expected.components
                ):
                    return ours, 0
                if ours == base and their_doc.components == expected.components:
                    return theirs, 0
                rendered = _render_merge(
                    adapter, pathname, base, ours, theirs, expected
                )
                if rendered is not None:
                    return rendered, 0
        except (Exception, SystemExit) as exc:
            # A broken plugin must neither abort Git nor signal success via sys.exit(0).
            detail = f"{type(exc).__name__}: {exc}"
            _merge_message(f"anygit: {pathname}: {detail}, trying text merge")

    if any(b"\0" in data for data in (base, ours, theirs)):
        _merge_message(f"anygit conflict: {pathname}: binary file, keeping ours")
        return ours, 1

    merged, conflicted = _text_merge(
        base, ours, theirs, check_resolutions=conflict_adapter
    )
    if conflicted:
        if expected is not None:
            _merge_message(f"anygit conflict: {pathname}: overlapping text edits")
        return merged, 1
    if adapter is not None and expected is not None:
        if _matches(adapter, merged, expected):
            return merged, 0
        _merge_message(f"anygit conflict: {pathname}: text merge failed validation")

    # Disjoint lines can still conflict semantically or introduce duplicates.
    # Show both complete inputs when Git found no hunk to mark.
    return _marked_conflict(base, ours, theirs), 1


def _parse_input(adapter: Adapter, name: str, data: bytes) -> Document:
    try:
        return adapter.parse(data)
    except Exception as exc:
        raise ValueError(f"cannot parse {name}: {exc}") from exc


def _render_merge(
    adapter: Adapter,
    pathname: str,
    base: bytes,
    ours: bytes,
    theirs: bytes,
    expected: Document,
) -> bytes | None:
    if not adapter.writes_merges:
        return None
    if adapter.unmodeled_changes(base, ours) or adapter.unmodeled_changes(base, theirs):
        return None
    # A serializer can mutate its input. Keep the validation target
    # independent of those changes, including nested field mappings.
    try:
        rendered = adapter.render(deepcopy(expected), original=ours)
    except (ValueError, NotImplementedError) as exc:
        _merge_message(f"anygit: {pathname}: render failed: {exc}, trying text merge")
        return None
    if _matches(adapter, rendered, expected):
        return rendered
    _merge_message(
        f"anygit: {pathname}: render did not reproduce merged fields, trying text merge"
    )
    return None


def _matches(adapter: Adapter, data: bytes, expected: Document) -> bool:
    try:
        return adapter.parse(data).components == expected.components
    except (Exception, SystemExit):
        # Invalid generated data is unsafe even when all inputs were valid.
        return False


def _text_merge(
    base: bytes, ours: bytes, theirs: bytes, *, check_resolutions: Adapter | None = None
) -> tuple[bytes, bool]:
    """Run Git on byte snapshots, never on the driver's live files."""
    with tempfile.TemporaryDirectory(prefix="anygit-") as directory:
        for name, data in (("base", base), ("ours", ours), ("theirs", theirs)):
            (Path(directory) / name).write_bytes(data)
        merged, conflicted = _merge_file(directory)
        if conflicted and check_resolutions is not None:
            # An unrelated text hunk can leave two additions of the same
            # component outside the markers in one or both resolutions.
            for option in ("--ours", "--theirs"):
                resolved, _ = _merge_file(directory, option)
                try:
                    check_resolutions.parse(resolved)
                except (Exception, SystemExit):
                    return _marked_conflict(base, ours, theirs), True
        return merged, conflicted


def _merge_file(directory: str, resolution: str | None = None) -> tuple[bytes, bool]:
    command = ["git", "merge-file", "-p", "--diff3"]
    if resolution is not None:
        command.append(resolution)
    result = subprocess.run(
        [*command, "ours", "base", "theirs"],
        cwd=directory,
        capture_output=True,
        check=False,
    )
    # merge-file returns a conflict count capped at 127, or an error.
    if result.returncode == 0:
        return result.stdout, False
    if (
        resolution is None
        and 1 <= result.returncode <= 127
        and b"<<<<<<< ours" in result.stdout
    ):
        return result.stdout, True
    detail = result.stderr.decode("utf-8", errors="replace").strip()
    raise ValueError(f"git merge-file failed ({result.returncode}): {detail}")


def _marked_conflict(base: bytes, ours: bytes, theirs: bytes) -> bytes:
    def lines(data: bytes) -> bytes:
        return data + b"\n" if data and not data.endswith(b"\n") else data

    return (
        b"<<<<<<< ours\n" + lines(ours)
        + b"||||||| base\n" + lines(base)
        + b"=======\n" + lines(theirs)
        + b">>>>>>> theirs\n"
    )


def _atomic_write(path: Path, data: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temporary:
            temporary.write(data)
        os.chmod(temporary.name, mode)
        os.replace(temporary.name, path)
    except BaseException:
        Path(temporary.name).unlink(missing_ok=True)
        raise


def _cmd_adapters(_args: argparse.Namespace) -> int:
    ids = sorted({adapter.id for adapter in discover()})
    if ids:
        sys.stdout.write("\n".join(ids) + "\n")
    return 0


def _cmd_new_adapter(args: argparse.Namespace) -> int:
    from anygit.scaffold import new_adapter

    try:
        written = new_adapter(args.name)
    except (OSError, ValueError) as exc:
        _error(str(exc))
        return 2
    for path in written:
        sys.stdout.write(f"{path}\n")
    return 0


def _cmd_test_adapter(args: argparse.Namespace) -> int:
    from anygit.conformance import check_adapter, fixtures_dir, require_adapter_name

    try:
        require_adapter_name(args.name)
        adapter = _resolve_adapter(args.name)
        fixtures = fixtures_dir(args.name)
        failures = check_adapter(adapter, fixtures)
    except (OSError, ValueError, LookupError, FileNotFoundError) as exc:
        _error(str(exc))
        return 2
    if failures:
        for failure in failures:
            _error(failure)
        return 1
    sys.stdout.write(f"anygit: {args.name} conforms\n")
    return 0


def _resolve_adapter(name: str):
    import importlib.util

    from anygit.conformance import require_adapter_name
    from anygit.registry import reset

    require_adapter_name(name)
    reset()
    adapter = by_id(name)
    if adapter is not None:
        return adapter
    for candidate in (Path.cwd(), *Path.cwd().parents):
        adapters_dir = candidate / "src" / "anygit" / "adapters"
        module_path = adapters_dir / f"{name}.py"
        if module_path.resolve().parent != adapters_dir.resolve():
            raise ValueError("adapter name must be a lowercase identifier")
        if not module_path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(
            f"anygit_external_adapter_{name}", module_path
        )
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        loaded = getattr(module, "ADAPTER", None)
        if loaded is None:
            raise LookupError(f"no adapter named {name}")
        return loaded
    raise LookupError(f"no adapter named {name}")


def _write_conflicts(pathname: str, conflicts: list[Conflict]) -> None:
    ordered = sorted(conflicts, key=lambda item: (item.key, item.field))
    lines = [f"anygit conflict: {pathname}"]
    lines.extend(_format_conflict(item) for item in ordered)
    _merge_message("\n".join(lines))


def _merge_message(message: str) -> None:
    try:
        sys.stderr.write(message + "\n")
    except (OSError, ValueError):
        # main treats a broken display pipe as success. A driver must keep
        # reporting its actual status even when the diagnostic cannot be read.
        pass


def _format_conflict(conflict: Conflict) -> str:
    return (
        f"{conflict.key} {conflict.field}: "
        f"base={_quote(conflict.base)} "
        f"ours={_quote(conflict.ours)} "
        f"theirs={_quote(conflict.theirs)}"
    )


def _quote(value: str | None) -> str:
    if value is None:
        return "None"
    return "'" + value + "'"


def _error(message: str) -> None:
    print(f"anygit: {message}", file=sys.stderr)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", newline="\n")
        except (OSError, ValueError):
            continue
