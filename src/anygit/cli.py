"""Anygit command line."""

from __future__ import annotations

import argparse
import os
import re
import stat
import struct
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, suppress
from copy import deepcopy
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING

from anygit.adapter import Adapter, Conflict, Document, DuplicateKeyError
from anygit.diffing import format_changes, format_document, format_unmodeled
from anygit.registry import by_id, discover, for_path
from anygit.repo import init_repository

if TYPE_CHECKING:
    from anygit.adapter import MergeResult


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
            "or git merge-file error. Errors leave the current file unchanged "
            "unless --virtual-base is set, in which case the driver tries to "
            "mark the base as unresolved. "
            "When two merge bases conflict, both must yield identical verified "
            "results. Nested unresolved bases require manual resolution."
        ),
    )
    merge_parser.add_argument("--format", required=True, help="Adapter id")
    merge_parser.add_argument(
        "--virtual-base", action="store_true", help="Merge two common ancestors for Git"
    )
    merge_parser.add_argument("ancestor", help="Merge base (%%O)")
    merge_parser.add_argument("current", help="Ours (%%A); the merge is written here")
    merge_parser.add_argument("other", help="Theirs (%%B)")
    merge_parser.add_argument("pathname", help="Path name in the repository (%%P)")
    merge_parser.add_argument(
        "marker_size",
        nargs="?",
        type=int,
        default=7,
        help="Git conflict marker width (%%L, default 7 for older registrations)",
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
        data = path.read_bytes()
    except OSError as exc:
        _error(str(exc))
        return 0

    text = None
    try:
        adapter = for_path(path)
        if adapter is None:
            raise ValueError(f"no adapter for {path.name}")
        # A projection may reject or hide unresolved conflicts. Keep the
        # decoded source for both marked files and failed projections.
        text = adapter.decode_text(data)
        if not _has_markers(data if text is None else text.encode("utf-8")):
            text = format_document(adapter.parse(data), source=data)
    except DuplicateKeyError:
        pass
    except (Exception, SystemExit) as exc:
        # Git aborts diff and log when textconv exits non-zero.
        _error(str(exc))
    if text is None:
        text = data.decode("utf-8", errors="backslashreplace")
    sys.stdout.write(text)
    if text and not text.endswith("\n"):
        sys.stdout.write("\n")
    return 0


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


# Git consumes the recursive driver's output even on exit 1. Returning either
# tip would make a later revert look unchanged. Preserve both candidates in
# a distinct blob, length-prefixed to support binary and UTF-16 files.
_UNRESOLVED_BASE = b"\0anygit unresolved virtual merge base\0"
_BASE_LENGTHS = struct.Struct(">QQ")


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
        merge = _merge_virtual_base if args.virtual_base else _merge_bytes
        data, status = merge(
            adapter, args.pathname, base, ours, theirs, marker_size=args.marker_size
        )
        if data != ours:
            _atomic_write(current, data)
        return status
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        # Older Git may use the recursive driver's output even on a fatal error.
        if args.virtual_base:
            with suppress(OSError, ValueError):
                _atomic_write(current, _UNRESOLVED_BASE)
        # Git versions that distinguish fatal errors require a status >128.
        detail = f"{type(exc).__name__}: {exc}"
        _merge_message(f"anygit: {args.pathname}: merge failed: {detail}")
        return 129


def _merge_virtual_base(
    adapter: Adapter | None,
    pathname: str,
    base: bytes,
    ours: bytes,
    theirs: bytes,
    *,
    marker_size: int,
) -> tuple[bytes, int]:
    if any(data.startswith(_UNRESOLVED_BASE) for data in (base, ours, theirs)):
        # Never discard an earlier dispute or recursively nest candidates.
        return _UNRESOLVED_BASE, 1
    # A dispute between ancestors need not be a conflict between the tips.
    # Only the final merge should report conflicts. Fatal errors still escape.
    with redirect_stderr(StringIO()):
        data, status = _merge_bytes(
            adapter, pathname, base, ours, theirs, marker_size=marker_size
        )
    if status == 0:
        return data, 0
    lengths = _BASE_LENGTHS.pack(len(ours), len(theirs))
    return b"".join((_UNRESOLVED_BASE, lengths, ours, theirs)), 1


def _base_candidates(blob: bytes) -> tuple[bytes, bytes] | None:
    """Reject truncated, nested or legacy sentinel-only virtual bases."""
    start = len(_UNRESOLVED_BASE) + _BASE_LENGTHS.size
    if len(blob) < start:
        return None
    left, right = _BASE_LENGTHS.unpack_from(blob, len(_UNRESOLVED_BASE))
    if start + left + right != len(blob):
        return None
    candidates = blob[start : start + left], blob[start + left :]
    if any(data.startswith(_UNRESOLVED_BASE) for data in candidates):
        return None
    return candidates


def _has_markers(data: bytes) -> bool:
    return bool(
        re.search(rb"(?m)^<+ ours\r?$", data)
        and re.search(rb"(?m)^>+ theirs\r?$", data)
    )


def _merge_bytes(
    adapter: Adapter | None,
    pathname: str,
    base: bytes,
    ours: bytes,
    theirs: bytes,
    *,
    marker_size: int = 7,
) -> tuple[bytes, int]:
    if marker_size < 1:
        raise ValueError("marker size must be positive")
    unresolved = base.startswith(_UNRESOLVED_BASE)
    if unresolved:
        # If the cross merges agreed on a resolution, independent later
        # edits can be verified against either base. A single clean merge
        # is insufficient: opposing reverts can give two different answers.
        candidates = _base_candidates(base)
        if candidates is not None:
            first, second = candidates
            with redirect_stderr(StringIO()):
                result, status = _merge_bytes(
                    adapter, pathname, first, ours, theirs, marker_size=marker_size
                )
                if status == 0 and (result, 0) == _merge_bytes(
                    adapter, pathname, second, ours, theirs, marker_size=marker_size
                ):
                    return result, 0

    # Keep the sentinel out of adapter decoding and out of user-visible hunks.
    inputs = b"" if unresolved else base, ours, theirs
    try:
        text = _MergeText.decode(adapter, inputs, marker_size)
    except (Exception, SystemExit) as exc:
        _merge_message(f"anygit conflict: {pathname}: cannot decode input: {exc}")
        if any(b"\0" in data for data in inputs):
            return ours, 1
        return _marked_conflict(None if unresolved else base, ours, theirs, marker_size), 1

    # Also recognize markers left by older recursive driver configurations.
    if unresolved or _has_markers(text.inputs[0]):
        _merge_message(
            f"anygit conflict: {pathname}: unresolved merge base, "
            "cannot verify a common resolution"
        )
        return text.conflict(pathname, omit_base=True)

    if adapter is None or any(_has_markers(side) for side in text.inputs[1:]):
        return text.conflict(pathname)

    try:
        # Git supplies an empty ancestor when both branches add the file.
        base_doc = _parse_input(adapter, "base", base) if base else Document(adapter.id)
        our_doc = _parse_input(adapter, "ours", ours)
        their_doc = _parse_input(adapter, "theirs", theirs)
    except (Exception, SystemExit) as exc:
        # Without a projection we cannot verify edits outside a Git hunk.
        _merge_message(f"anygit conflict: {pathname}: {exc}")
        return text.conflict(pathname)

    try:
        result = adapter.merge(base_doc, our_doc, their_doc)
        if result.conflicts:
            _write_conflicts(pathname, result.conflicts)
        else:
            # Even a binary file can be taken verbatim on a one-sided edit.
            expected = result.document.components
            if (ours == theirs or theirs == base) and our_doc.components == expected:
                return ours, 0
            if ours == base and their_doc.components == expected:
                return theirs, 0

        blocks = _merge_blocks(adapter, inputs, (base_doc, our_doc, their_doc))
        checks = _MergeChecks(adapter, result, (our_doc, their_doc), blocks, text, inputs)
        if not result.conflicts:
            rendered = _render_merge(checks, pathname, base, ours, theirs)
            if rendered is not None:
                return rendered, 0
    except _MergeFileError:
        raise
    except (Exception, SystemExit) as exc:
        # A broken plugin must neither signal success via sys.exit(0) nor
        # leave an unverified semantic choice outside a partial text hunk.
        _merge_message(f"anygit conflict: {pathname}: {type(exc).__name__}: {exc}")
        return text.conflict(pathname)

    return _text_fallback(pathname, text, checks)


def _text_fallback(
    pathname: str, text: _MergeText, checks: _MergeChecks
) -> tuple[bytes, int]:
    if any(b"\0" in data for data in text.inputs):
        _merge_message(f"anygit conflict: {pathname}: binary file, keeping ours")
        return text.original, 1

    merged, conflicted = _text_merge(*text.inputs, checks=checks)
    try:
        encoded = text.encode(merged, verify=not conflicted)
    except (Exception, SystemExit) as exc:
        _merge_message(f"anygit conflict: {pathname}: cannot encode merge: {exc}")
        return text.conflict(pathname)
    if conflicted:
        if not checks.result.conflicts:
            _merge_message(f"anygit conflict: {pathname}: overlapping text edits")
        return encoded, 1
    if not checks.result.conflicts:
        if checks.blocks_match(encoded) and _matches(
            checks.adapter, encoded, checks.result.document
        ):
            return encoded, 0
        _merge_message(f"anygit conflict: {pathname}: text merge failed validation")

    # Disjoint lines can still conflict semantically or introduce duplicates.
    return text.conflict(pathname)


@dataclass
class _MergeText:
    """Snapshots for Git, with an optional conversion back to our encoding."""

    inputs: tuple[bytes, bytes, bytes]
    adapter: Adapter | None
    original: bytes
    marker_size: int

    @classmethod
    def decode(
        cls, adapter: Adapter | None, inputs: tuple[bytes, bytes, bytes], marker_size: int
    ) -> _MergeText:
        if adapter is None:
            return cls(inputs, None, inputs[1], marker_size)
        decoded = [adapter.decode_text(data) if data else None for data in inputs]
        # Merge uniform LF and CRLF files as lines, leaving mixed endings
        # alone. The codec restores our line endings on the way out.
        if decoded[1] is not None and all(
            s is None or "\r\n" not in s or "\n" not in s.replace("\r\n", "")
            for s in decoded
        ):
            decoded = [
                s.replace("\r\n", "\n") if s is not None else None for s in decoded
            ]
        base, ours, theirs = (
            data if text is None else text.encode("utf-8")
            for data, text in zip(inputs, decoded)
        )
        encoder = adapter if decoded[1] is not None else None
        return cls((base, ours, theirs), encoder, inputs[1], marker_size)

    def encode(self, data: bytes, *, verify: bool = True) -> bytes:
        if self.adapter is None:
            return data
        text = data.decode("utf-8")
        encoded = self.adapter.encode_text(text, like=self.original)
        # Some byte sequences are valid in two encodings. A subsequent
        # read must not reinterpret text (including unmodeled comments).
        if verify:
            decoded = self.adapter.decode_text(encoded)
            if decoded is None or (
                decoded.replace("\r\n", "\n") != text.replace("\r\n", "\n")
            ):
                raise ValueError("merged text did not round-trip")
        return encoded

    def verify_rendered(self, data: bytes) -> None:
        """A fresh read must reproduce the renderer's bytes in our encoding."""
        if self.adapter is None:
            return
        decoded = self.adapter.decode_text(data)
        if decoded is None or self.adapter.encode_text(decoded, like=self.original) != data:
            raise ValueError("rendered text did not round-trip in the original encoding")

    def conflict(self, pathname: str, *, omit_base: bool = False) -> tuple[bytes, int]:
        base, ours, theirs = self.inputs
        if any(b"\0" in data for data in self.inputs):
            return self.original, 1
        marked = _marked_conflict(None if omit_base else base, ours, theirs, self.marker_size)
        try:
            return self.encode(marked, verify=False), 1
        except (Exception, SystemExit) as exc:
            # Ours may be a restricted charset. Keep both complete sides
            # visible in UTF-8 instead of discarding unrepresentable text.
            _merge_message(f"anygit conflict: {pathname}: using UTF-8 markers: {exc}")
            return marked, 1


def _parse_input(adapter: Adapter, name: str, data: bytes) -> Document:
    try:
        return adapter.parse(data)
    except Exception as exc:
        raise ValueError(f"cannot parse {name}: {exc}") from exc


_Blocks = dict[str, bytes]


def _identity_blocks(adapter: Adapter, data: bytes) -> _Blocks | None:
    """Compare decoded blocks without encoding discarded content like ours."""
    blocks = adapter.identity_blocks(data)
    if not blocks:
        return blocks
    if not all(isinstance(block, bytes) for block in blocks.values()):
        raise ValueError("invalid identity block")
    decoded = adapter.decode_text(data)
    if decoded is None:
        return blocks
    # Decode the whole source, since individual spans may lack the BOM or
    # other evidence of the encoding. Only trust an equivalent UTF-8 view.
    if "\n" not in decoded.replace("\r\n", ""):
        decoded = decoded.replace("\r\n", "\n")
    normalized = decoded.encode("utf-8")
    if normalized == data:
        return blocks
    if (
        adapter.decode_text(normalized) != decoded
        or adapter.parse(normalized).components != adapter.parse(data).components
    ):
        raise ValueError("transcoding changed component data")
    converted = adapter.identity_blocks(normalized)
    if converted is None or converted.keys() != blocks.keys():
        raise ValueError("transcoding changed component identities")
    return converted


def _merge_blocks(
    adapter: Adapter,
    inputs: tuple[bytes, bytes, bytes],
    documents: tuple[Document, Document, Document],
) -> tuple[_Blocks, _Blocks] | None:
    """Build both valid resolutions. They coincide for a clean block merge."""
    sources = [
        _identity_blocks(adapter, data) if data or index != 0 else None
        for index, data in enumerate(inputs)
    ]
    if all(blocks is None for blocks in sources):
        return None
    if not inputs[0]:
        sources[0] = {}  # Both sides added the file.
    for blocks, doc in zip(sources, documents):
        if blocks is None or blocks.keys() != doc.components.keys():
            raise ValueError("identity blocks do not match parsed components")

    old, left, right = sources
    assert old is not None and left is not None and right is not None
    resolutions: tuple[_Blocks, _Blocks] = ({}, {})
    for key in old.keys() | left.keys() | right.keys():
        before, a, b = old.get(key), left.get(key), right.get(key)
        if a == b or b == before:
            merged = a
        elif a == before:
            merged = b
        else:
            # Divergent additions and delete/modify have no three blocks
            # to merge. A resolution must retain that side's exact choice.
            merged = None
            if before is not None and a is not None and b is not None:
                merged = _merge_lines(before, a, b)
            if merged is None:
                if a is not None:
                    resolutions[0][key] = a
                if b is not None:
                    resolutions[1][key] = b
                continue
        if merged is not None:
            resolutions[0][key] = resolutions[1][key] = merged
    return resolutions


def _merge_lines(base: bytes, ours: bytes, theirs: bytes) -> bytes | None:
    if any(b"\0" in data for data in (base, ours, theirs)):
        return None
    # Git groups adjacent changed lines into one hunk. A renderer can merge
    # adjacent fields (e.g. value and tolerance) if each line is unambiguous.
    old, left, right = (data.split(b"\n") for data in (base, ours, theirs))
    if len(old) == len(left) == len(right):
        lines = []
        for before, a, b in zip(old, left, right):
            if a == b or b == before:
                lines.append(a)
            elif a == before:
                lines.append(b)
            else:
                break
        else:
            return b"\n".join(lines)
    try:
        merged, conflict = _text_merge(base, ours, theirs)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise _MergeFileError(str(exc)) from exc
    return None if conflict else merged


@dataclass
class _MergeChecks:
    adapter: Adapter
    result: MergeResult
    sides: tuple[Document, Document]
    blocks: tuple[_Blocks, _Blocks] | None
    text: _MergeText
    inputs: tuple[bytes, bytes, bytes]

    def blocks_match(self, data: bytes, side: int | None = None) -> bool:
        try:
            if not self.adapter.validate_merge(*self.inputs, data, side):
                return False
            if self.blocks is None:
                return True
            actual = _identity_blocks(self.adapter, data)
            if side is None:
                return self.blocks[0] == actual == self.blocks[1]
            return self.blocks[side] == actual
        except (Exception, SystemExit):
            return False

    def covers_conflicts(self, data: bytes, side: int) -> bool:
        """Choosing each hunk's side must resolve every dispute that way."""
        fields = self.sides[side].components
        encoded = self.text.encode(data)
        expected = self.result.document.components.copy()
        for conflict in self.result.conflicts:
            key = conflict.key
            values = tuple(
                doc.components.get(key, {}).get(conflict.field) for doc in self.sides
            )
            if values != (conflict.ours, conflict.theirs) or values[0] == values[1]:
                # An adapter-specific conflict without a verifiable field choice.
                return False
            if key in fields:
                expected[key] = fields[key]
            else:
                expected.pop(key, None)
        return (
            self.adapter.parse(encoded).components == expected
            and self.blocks_match(encoded, side)
        )


def _render_merge(
    checks: _MergeChecks, pathname: str, base: bytes, ours: bytes, theirs: bytes
) -> bytes | None:
    adapter = checks.adapter
    expected = checks.result.document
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
    checks.text.verify_rendered(rendered)
    if not checks.blocks_match(rendered):
        raise ValueError("rendered component blocks conflict with the source edits")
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


class _MergeFileError(ValueError):
    """An operational Git error during block validation must abort the merge."""


def _text_merge(
    base: bytes, ours: bytes, theirs: bytes, *, checks: _MergeChecks | None = None
) -> tuple[bytes, bool]:
    """Run Git on byte snapshots, never on the driver's live files."""
    with tempfile.TemporaryDirectory(prefix="anygit-") as directory:
        for name, data in (("base", base), ("ours", ours), ("theirs", theirs)):
            (Path(directory) / name).write_bytes(data)
        marker_size = checks.text.marker_size if checks else 7
        merged, conflicted = _merge_file(directory, marker_size)
        if conflicted and checks is not None:
            for side, option in enumerate(("--ours", "--theirs")):
                resolved, _ = _merge_file(directory, marker_size, option)
                try:
                    if checks.covers_conflicts(resolved, side):
                        continue
                except (Exception, SystemExit):
                    pass
                return _marked_conflict(base, ours, theirs, marker_size), True
        return merged, conflicted


def _merge_file(
    directory: str, marker_size: int, resolution: str | None = None
) -> tuple[bytes, bool]:
    command = ["git", "merge-file", "-p", "--diff3", f"--marker-size={marker_size}"]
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
        and b"<" * marker_size + b" ours" in result.stdout
    ):
        return result.stdout, True
    detail = result.stderr.decode("utf-8", errors="replace").strip()
    raise ValueError(f"git merge-file failed ({result.returncode}): {detail}")


def _marked_conflict(
    base: bytes | None, ours: bytes, theirs: bytes, marker_size: int
) -> bytes:
    # Installed commands without %L can receive a previously marked tip
    # in a rename/add collision. Give the outer hunk a distinct width.
    used = {
        len(marker)
        for data in (ours, theirs)
        for marker in re.findall(rb"(?m)^(<+) ours\r?$", data)
    }
    while marker_size in used:
        marker_size += 2

    def lines(data: bytes) -> bytes:
        return data + b"\n" if data and not data.endswith(b"\n") else data

    return (
        b"<" * marker_size + b" ours\n" + lines(ours)
        + (b"|" * marker_size + b" base\n" + lines(base) if base is not None else b"")
        + b"=" * marker_size + b"\n" + lines(theirs)
        + b">" * marker_size + b" theirs\n"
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
