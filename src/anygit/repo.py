"""Wire ``.gitattributes`` and repo-local git config for detected files."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from anygit import registry
from anygit.adapter import Adapter
from anygit.registry import (
    attribute_pattern,
    canonical_extension,
    path_matches,
    valid_adapter_id,
)


class GitError(RuntimeError):
    """Git is missing or a git command failed."""


# Each virtual ancestor must be merged with the same adapter as the file.
RECURSIVE_DRIVER = "anygit-virtual-{ident}"


@dataclass(frozen=True)
class WiredAdapter:
    adapter: Adapter
    patterns: tuple[str, ...]


def init_repository(path: Path) -> int:
    """Scan ``path``, then write attributes and local git config.

    Creates the git repository when ``path`` is not already inside one.
    Idempotent: a second run does not duplicate attribute lines. When no
    format adapter matches, ``.gitattributes`` is left absent (or untouched
    if it already exists). Existing recursive drivers can still be upgraded.
    """
    if not path.exists():
        _error(f"path does not exist: {path}")
        return 2
    if not path.is_dir():
        _error(f"not a directory: {path}")
        return 2
    try:
        if not is_git_repo(path):
            git(path, ["init"])
        token = registry.push_lookup_root(path)
        try:
            wired = detect(path)
        finally:
            registry.pop_lookup_root(token)
        drivers: dict[str, str] = {}
        for item in wired:
            if not valid_adapter_id(item.adapter.id):
                raise GitError(f"refusing unsafe adapter id {item.adapter.id!r}")
            driver = f"anygit-{item.adapter.id}"
            for pattern in item.patterns:
                drivers[pattern] = driver
        update_gitattributes(path, drivers)
        for item in wired:
            configure_adapter(path, item.adapter)
        _migrate_recursive_drivers(path, wired)
    except (GitError, OSError) as exc:
        _error(str(exc))
        return 2
    for item in wired:
        print(f"anygit: wired {item.adapter.id}")
    return 0


def detect(root: Path) -> list[WiredAdapter]:
    """Adapters that have at least one qualifying file under ``root``.

    ``.git`` is skipped. Non-regular files are skipped. An ``.asc`` file
    counts only when its first line is ``Version 4`` or ``Version 4.1``, or
    the file contains ``SYMATTR``. UTF-16 sheets count with or without a
    BOM, including big-endian text that has no BOM. It is then wired by a
    quoted path anchored at the
    repository root, so glob characters and a nested copy of the same name
    do not match. A repo-wide ``*.asc`` pattern is never written.
    """
    adapters = registry.discover()
    hits: dict[str, set[str]] = {adapter.id: set() for adapter in adapters}
    by_adapter = {adapter.id: adapter for adapter in adapters}
    for file_path in iter_files(root):
        for adapter in adapters:
            for extension in adapter.extensions:
                if not path_matches(file_path.name, extension):
                    continue
                if canonical_extension(extension).lower() == ".asc":
                    if not is_spice_sheet(file_path):
                        continue
                    pattern = _literal_attr_pattern(_relative_bytes(root, file_path))
                else:
                    pattern = attribute_pattern(extension)
                hits[adapter.id].add(pattern)
    wired: list[WiredAdapter] = []
    for adapter_id in sorted(hits):
        patterns = hits[adapter_id]
        if not patterns:
            continue
        wired.append(
            WiredAdapter(adapter=by_adapter[adapter_id], patterns=tuple(sorted(patterns)))
        )
    return wired


def iter_files(root: Path):
    """Yield regular files under ``root``, pruning every ``.git`` directory.

    Symlinks, fifos, and other non-regular files are skipped and not followed.
    """
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            path = Path(dirpath) / name
            if _is_regular(path):
                yield path


def is_spice_sheet(path: Path) -> bool:
    """True when an ``.asc`` file looks like an LTspice sheet."""
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    text = _decode_sheet(raw)
    return _is_version_4(text) or "SYMATTR" in text


def _is_version_4(text: str) -> bool:
    """True for a ``Version 4`` or ``Version 4.1`` header, not ``Version 40``."""
    if not text:
        return False
    line = text.splitlines()[0].rstrip(" \t")
    return line in {"Version 4", "Version 4.1"}


def _decode_sheet(raw: bytes) -> str:
    """Decode a sheet that may be UTF-8 or UTF-16, with or without a BOM."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = raw.decode("utf-16")
        except UnicodeError:
            text = raw.decode("utf-8", errors="replace")
    elif _looks_utf16_le(raw):
        try:
            text = raw.decode("utf-16-le")
        except UnicodeError:
            text = raw.decode("utf-8", errors="replace")
    elif _looks_utf16_be(raw):
        try:
            text = raw.decode("utf-16-be")
        except UnicodeError:
            text = raw.decode("utf-8", errors="replace")
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _looks_utf16_le(raw: bytes) -> bool:
    return _utf16_nuls_on(raw, odd=True)


def _looks_utf16_be(raw: bytes) -> bool:
    """BOM-less UTF-16BE keeps NULs on the even bytes of ASCII text."""
    return _utf16_nuls_on(raw, odd=False)


def _utf16_nuls_on(raw: bytes, *, odd: bool) -> bool:
    sample = raw[:64]
    sample = sample[: len(sample) - (len(sample) % 2)]
    if len(sample) < 8:
        return False
    side = sample[1::2] if odd else sample[0::2]
    return side.count(0) >= (len(side) * 3) // 4


def update_gitattributes(root: Path, drivers: dict[str, str]) -> None:
    """Set ``diff`` and ``merge`` for each pattern.

    ``drivers`` maps a pattern such as ``*.kicad_sch`` to a driver name.
    Only those two attributes are changed. ``filter=lfs``, ``eol``, and
    every other attribute stay on the line. Unrelated lines are preserved.
    A symlinked ``.gitattributes`` is refused and not followed. An empty
    map does not create a file.
    """
    if not drivers:
        return
    path = root / ".gitattributes"
    if path.is_symlink():
        raise GitError("refusing to follow a symlinked .gitattributes")
    if path.exists() and not path.is_file():
        raise GitError(".gitattributes is not a regular file")
    raw = path.read_bytes() if path.exists() else b""
    existing = raw.decode("utf-8", errors="surrogateescape").splitlines()
    seen: set[str] = set()
    output: list[str] = []
    for line in existing:
        pattern = _pattern_token(line)
        if pattern is not None and pattern in drivers:
            updated, owned = _apply_driver(line, drivers[pattern])
            if owned:
                _warn(f"keeping existing diff or merge attribute for {pattern}")
                output.append(line)
            else:
                output.append(updated)
            seen.add(pattern)
            continue
        output.append(line)
    for pattern in sorted(drivers):
        if pattern not in seen:
            name = drivers[pattern]
            output.append(f"{pattern} diff={name} merge={name}")
    newline = _attribute_newline(raw)
    payload = newline.join(
        line.encode("utf-8", errors="surrogateescape") for line in output
    )
    if output:
        payload += newline
    _atomic_write(path, payload)


def configure_adapter(root: Path, adapter: Adapter) -> None:
    """Repo-local textconv and merge driver for ``adapter.id``.

    The adapter id is interpolated into a command git later runs through a
    shell, so anything that is not a shell-safe identifier is refused.
    ``--`` protects the filenames Git appends and ``%L`` supplies the marker
    width. Recursive drivers are configured separately so init can also
    migrate adapters without matching files. Textconv is read-only.
    """
    ident = adapter.id
    if not valid_adapter_id(ident):
        raise GitError(f"refusing unsafe adapter id {ident!r}")
    driver = f"anygit-{ident}"
    git(root, ["config", "--local", f"diff.{driver}.textconv", "anygit textconv --"])
    git(root, ["config", "--local", f"diff.{driver}.cachetextconv", "true"])
    git(root, ["config", "--local", f"merge.{driver}.name", f"Anygit {ident} merge"])
    git(
        root,
        [
            "config",
            "--local",
            f"merge.{driver}.driver",
            f"anygit merge-driver --format {ident} -- %O %A %B %P %L",
        ],
    )


def _migrate_recursive_drivers(root: Path, wired: list[WiredAdapter]) -> None:
    """Install virtual-base drivers and upgrade only Anygit's old defaults."""
    existing = _recursive_drivers(root)
    detected = {item.adapter.id for item in wired}
    for ident in sorted(detected | existing.keys()):
        driver = f"anygit-{ident}"
        key = f"merge.{driver}.recursive"
        target = RECURSIVE_DRIVER.format(ident=ident)
        previous = existing.get(ident)
        # Older versions selected the normal driver itself, then "binary".
        # Respect a user's explicit choice even for a detected adapter.
        if previous not in (None, driver, "binary", target):
            continue
        driver_key = f"merge.{target}.driver"
        if previous == target and ident not in detected:
            result = subprocess.run(
                ["git", "config", "--local", "--get", driver_key],
                cwd=root,
                check=False,
                capture_output=True,
            )
            if result.returncode == 0:
                continue
            if result.returncode != 1:
                raise GitError(f"git config --local --get {driver_key} failed")
        git(
            root,
            [
                "config",
                "--local",
                driver_key,
                f"anygit merge-driver --virtual-base --format {ident} -- %O %A %B %P %L",
            ],
        )
        if previous != target:
            git(root, ["config", "--local", key, target])
            if previous is not None:
                _warn(f"migrated {key} from {previous} to {target}")


def _recursive_drivers(root: Path) -> dict[str, str]:
    pattern = r"^merge\.anygit-.*\.recursive$"
    try:
        result = subprocess.run(
            ["git", "config", "--local", "--null", "--get-regexp", pattern],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed") from exc
    if result.returncode == 1:
        return {}
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        message = "git config --get-regexp failed"
        if detail:
            message = f"{message}: {detail}"
        raise GitError(message)
    rows: dict[str, str] = {}
    for entry in result.stdout.split("\0"):
        key, _, value = entry.partition("\n")
        ident = key.removeprefix("merge.anygit-").removesuffix(".recursive")
        # Stale entries come from git config, not from the adapter registry.
        # Validate them before interpolating the id into a shell command.
        if valid_adapter_id(ident):
            rows[ident] = value
    return rows


def is_git_repo(path: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            cwd=path,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed") from exc
    return result.returncode == 0 and result.stdout.strip() == "true"


def git(cwd: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise GitError("git is not installed") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        message = f"git {' '.join(args)} failed"
        if detail:
            message = f"{message}: {detail}"
        raise GitError(message) from exc


def _is_regular(path: Path) -> bool:
    try:
        mode = path.lstat().st_mode
    except OSError:
        return False
    return stat.S_ISREG(mode)


def _relative_bytes(root: Path, file_path: Path) -> bytes:
    relative = os.path.relpath(os.fsencode(file_path), os.fsencode(root))
    return relative.replace(os.sep.encode("ascii"), b"/")


def _literal_attr_pattern(relative: bytes) -> str:
    """A quoted, root-anchored pattern that matches this path and nothing else.

    Glob characters are escaped for git's wildmatch, then the whole pattern
    is C-quoted so spaces and non-UTF-8 bytes stay one attribute token.
    """
    wild = bytearray(b"/")
    for byte in relative:
        if byte in b"*?[\\":
            wild.append(ord("\\"))
        wild.append(byte)
    return _c_quote(bytes(wild))


def _c_quote(data: bytes) -> str:
    parts = ['"']
    for byte in data:
        if byte in (ord("\\"), ord('"')):
            parts.append("\\")
            parts.append(chr(byte))
        elif byte == ord("\n"):
            parts.append("\\n")
        elif byte == ord("\t"):
            parts.append("\\t")
        elif byte == ord("\r"):
            parts.append("\\r")
        elif byte < 0x20 or byte >= 0x7F:
            parts.append(f"\\{byte:03o}")
        else:
            parts.append(chr(byte))
    parts.append('"')
    return "".join(parts)


def _pattern_token(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    pattern, _attrs = _split_attribute_line(stripped)
    if not pattern:
        return None
    return pattern


def _split_attribute_line(line: str) -> tuple[str, list[str]]:
    if line.startswith('"'):
        pattern, rest = _take_quoted_pattern(line)
        return pattern, _tokens(rest)
    tokens = _tokens(line)
    if not tokens:
        return "", []
    return tokens[0], tokens[1:]


def _take_quoted_pattern(line: str) -> tuple[str, str]:
    index = 1
    while index < len(line):
        if line[index] == "\\":
            index += 2
            continue
        if line[index] == '"':
            return line[: index + 1], line[index + 1 :]
        index += 1
    return line, ""


def _tokens(line: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    escaped = False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            current.append(char)
            escaped = True
            continue
        if char.isspace():
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(char)
    if escaped:
        current.append("\\")
    if current:
        tokens.append("".join(current))
    return tokens


def _apply_driver(line: str, driver: str) -> tuple[str, bool]:
    """Return the updated line and whether the user's driver was kept."""
    pattern, attrs = _split_attribute_line(line.strip())
    if _user_owns_driver(attrs, driver):
        return line, True
    attrs = _replace_attribute(attrs, "diff", driver)
    attrs = _replace_attribute(attrs, "merge", driver)
    return " ".join([pattern, *attrs]), False


def _user_owns_driver(attrs: list[str], driver: str) -> bool:
    """True when the line already sets ``diff=``, ``merge=``, or ``-merge``."""
    saw_diff = False
    saw_merge = False
    for attr in attrs:
        if attr == "-merge":
            return True
        if attr.startswith("diff="):
            saw_diff = True
            if attr[len("diff=") :] != driver:
                return True
        elif attr.startswith("merge="):
            saw_merge = True
            if attr[len("merge=") :] != driver:
                return True
    return saw_diff != saw_merge


def _replace_attribute(attrs: list[str], name: str, driver: str) -> list[str]:
    token = f"{name}={driver}"
    result: list[str] = []
    replaced = False
    for attr in attrs:
        if _attribute_name(attr) == name:
            if not replaced:
                result.append(token)
                replaced = True
            continue
        result.append(attr)
    if not replaced:
        result.append(token)
    return result


def _attribute_name(token: str) -> str:
    text = token
    if text.startswith("!"):
        text = text[1:]
    elif text.startswith("-"):
        text = text[1:]
    return text.split("=", 1)[0]


def _attribute_newline(raw: bytes) -> bytes:
    if raw and b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""):
        return b"\r\n"
    return b"\n"


def _atomic_write(path: Path, data: bytes) -> None:
    """Replace ``path`` only after ``data`` is complete on disk."""
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temporary:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
        if path.exists():
            os.chmod(temporary.name, stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary.name, path)
    except BaseException:
        Path(temporary.name).unlink(missing_ok=True)
        raise


def _warn(message: str) -> None:
    import sys

    print(f"anygit: {message}", file=sys.stderr)


def _error(message: str) -> None:
    import sys

    print(f"anygit: {message}", file=sys.stderr)
