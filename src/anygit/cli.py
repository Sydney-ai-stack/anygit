"""Anygit command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from anygit.adapter import Conflict
from anygit.diffing import format_changes, format_document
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
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    return int(handler(args))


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
        help="Three-way merge driver for git (%%O %%A %%B %%P)",
    )
    merge_parser.add_argument("--format", required=True, help="Adapter id")
    merge_parser.add_argument("ancestor", help="Merge base (%%O)")
    merge_parser.add_argument("current", help="Ours (%%A); the merge is written here")
    merge_parser.add_argument("other", help="Theirs (%%B)")
    merge_parser.add_argument("pathname", help="Path name in the repository (%%P)")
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
        document = adapter.parse(path.read_bytes())
    except (OSError, ValueError, UnicodeError) as exc:
        # Git aborts diff and log when textconv exits non-zero. Keep going
        # and fall back to the file bytes.
        _error(str(exc))
        _write_textconv_fallback(path)
        return 0
    sys.stdout.write(format_document(document))
    return 0


def _write_textconv_fallback(path: Path) -> None:
    try:
        data = path.read_bytes()
    except OSError:
        return
    text = data.decode("utf-8", errors="replace")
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
        before = adapter.parse(path_a.read_bytes())
        after = adapter.parse(path_b.read_bytes())
        changes = adapter.diff(before, after)
    except (OSError, ValueError, UnicodeError) as exc:
        _error(str(exc))
        return 2
    text = format_changes(changes)
    if text:
        sys.stdout.write(text)
    return 1 if changes else 0


def _cmd_merge(args: argparse.Namespace) -> int:
    adapter = by_id(args.format)
    if adapter is None:
        _error(f"unknown format {args.format}")
        return 2
    current = Path(args.current)
    try:
        original = current.read_bytes()
        base = adapter.parse(Path(args.ancestor).read_bytes())
        ours = adapter.parse(original)
        theirs = adapter.parse(Path(args.other).read_bytes())
        result = adapter.merge(base, ours, theirs)
        rendered = adapter.render(result.document, original=original)
        current.write_bytes(rendered)
    except (OSError, ValueError, UnicodeError) as exc:
        _error(str(exc))
        return 2
    if result.conflicts:
        _write_conflicts(args.pathname, result.conflicts)
        return 1
    return 0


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
    sys.stderr.write("\n".join(lines) + "\n")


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
